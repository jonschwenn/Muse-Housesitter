"""Per-band AP records, uptime peers, and radio flags (spec §4.1, §4.1.1).

Driven through the public command surface against the invented
``house7`` fixture set: 7 APs, 14 radios, 45 WiFi clients plus one
no-AP device, recent retry data for 18 clients, one radio off its
configured channel, and one AP with about double its peers' uptime.
Expected values are literals worked out by hand from the raw fixtures.
"""

from __future__ import annotations

import json
import re

import pytest

from core.helpers import Canned
from housesitter.core import runner
from housesitter.core.registry import Registry
from housesitter.modules.unifi_wifi import UniFiWifi, normalise
from modules.unifi_wifi.test_unifi_wifi import (
    SavedHome,
    _declared_type_problems,
    _tamper_saved,
    fixture_bytes,
    logout_requests,
    oracle_aps,
    run_case,
    typical_routes,
)

_PREFIX = "/proxy/network/api/s/default/stat/"

HALL = "02:00:00:00:07:01"
KITCHEN = "02:00:00:00:07:02"
DEN = "02:00:00:00:07:03"
OFFICE = "02:00:00:00:07:04"
BEDROOM = "02:00:00:00:07:05"
GARAGE = "02:00:00:00:07:06"
STUDIO = "02:00:00:00:07:07"

# D55: radio copies and constants dropped from bands[] in schema /2.
_REMOVED_BAND_FIELDS = frozenset({
    "state", "channel", "channel_setting", "width_mhz", "tx_power_dbm",
    "tx_power_mode", "channel_utilization_pct", "neighbour_scan",
    "rate_basis",
})
_KEPT_BAND_FIELDS = frozenset({
    "band", "radio_count", "other_airtime_pct", "client_count",
    "client_count_reported", "signal_clients_with_data",
    "signal_median_dbm", "tx_rate_clients_with_data",
    "tx_rate_median_mbps", "rx_rate_clients_with_data",
    "rx_rate_median_mbps", "retry_clients_with_data",
    "tx_retry_pct_recent_median",
})


def house7_routes(device=None, sta=None):
    routes = typical_routes("unifi_os")
    routes[("GET", _PREFIX + "sysinfo")] = Canned(
        status=200, body=fixture_bytes("house7_sysinfo.json"))
    routes[("GET", _PREFIX + "device")] = Canned(
        status=200,
        body=(json.dumps(device).encode("utf-8") if device is not None
              else fixture_bytes("house7_device.json")))
    routes[("GET", _PREFIX + "sta")] = Canned(
        status=200,
        body=(json.dumps(sta).encode("utf-8") if sta is not None
              else fixture_bytes("house7_sta.json")))
    return routes


def raw(name):
    return json.loads(fixture_bytes(name))


def bands_of(data):
    return {(ap["id"], band["band"]): band
            for ap in data["aps"] for band in ap["bands"]}


@pytest.fixture(scope="module")
def house7(tmp_path_factory):
    outcome, info = run_case(
        tmp_path_factory.mktemp("house7"), house7_routes())
    assert outcome.exit_code == 0, outcome.envelope
    return outcome.envelope, info


def test_house7_matches_the_baseline_shape(house7):
    env, info = house7
    data = env["data"]
    assert env["warnings"] == []
    assert env["source"]["controller_version"] == "10.6.109"
    assert len(data["aps"]) == 7
    assert sum(len(ap["radios"]) for ap in data["aps"]) == 14
    assert data["summary"]["client_count"] == 45
    assert data["summary"]["no_ap_client_count"] == 1
    assert len(data["no_ap_clients"]) == 1
    assert {r["state"] for ap in data["aps"] for r in ap["radios"]} == {"RUN"}
    bands = list(bands_of(data).values())
    assert len(bands) == 14
    assert sum(b["client_count"] for b in bands) == 45
    assert sum(b["retry_clients_with_data"] for b in bands) == 18
    assert sum(
        1 for c in data["clients"] if c["tx_retry_pct_recent"] is not None
    ) == 18
    assert env["schema"] == "housesitter.unifi_wifi.snapshot/2"
    assert all(set(b) == _KEPT_BAND_FIELDS for b in bands)
    assert _declared_type_problems(env) == []
    assert len(logout_requests(info)) == 1


def test_house7_every_band_matches_the_spec_oracle(house7):
    env, _info = house7
    data = env["data"]
    assert data["aps"] == oracle_aps(data["aps"], data["clients"])


def test_house7_band_records_pinned_by_hand(house7):
    # Values worked out by hand from tests/fixtures/unifi_wifi/house7_*.json.
    bands = bands_of(house7[0]["data"])
    assert bands[(KITCHEN, "5GHz")] == {
        "band": "5GHz",
        "radio_count": 1,
        "other_airtime_pct": 28,          # 36 - 3 - 5
        "client_count": 4,
        "client_count_reported": 4,
        "signal_clients_with_data": 4,
        "signal_median_dbm": -63.5,       # -77, -67, -60, -53
        "tx_rate_clients_with_data": 4,
        "tx_rate_median_mbps": 417.8,     # 398.3, 411.3, 424.3, 425.3
        "rx_rate_clients_with_data": 4,
        "rx_rate_median_mbps": 395.3,     # 381.3, 387.3, 403.3, 425.3
        "retry_clients_with_data": 2,
        "tx_retry_pct_recent_median": 9.0,  # 15, 3
    }
    # A radio with no clients: counts are 0 and medians null.
    assert bands[(GARAGE, "5GHz")] == {
        "band": "5GHz",
        "radio_count": 1,
        "other_airtime_pct": 42,
        "client_count": 0,
        "client_count_reported": 0,
        "signal_clients_with_data": 0,
        "signal_median_dbm": None,
        "tx_rate_clients_with_data": 0,
        "tx_rate_median_mbps": None,
        "rx_rate_clients_with_data": 0,
        "rx_rate_median_mbps": None,
        "retry_clients_with_data": 0,
        "tx_retry_pct_recent_median": None,
    }


def test_house7_has_one_radio_off_its_channel_setting(house7):
    # Muse compares these two fields itself (D45: no flag).
    pairs = {(ap["id"], r["band"]): (r["channel_reported"], r["channel_setting"])
             for ap in house7[0]["data"]["aps"] for r in ap["radios"]}
    assert [key for key, (seen, setting) in pairs.items()
            if setting not in (None, "auto") and seen != int(setting)] == [
        (KITCHEN, "5GHz")]
    assert pairs[(DEN, "2.4GHz")][1] == "auto"
    assert pairs[(DEN, "5GHz")][1] == "auto"
    assert "channel_differs_from_setting" not in json.dumps(house7[0])


# (signal, tx Mbps, rx Mbps, recent retry) medians and other airtime, worked
# out by hand from the raw fixture readings (rates there are kbps). An even
# count takes the mean of the middle two, shown in the comment.
HOUSE7_MEDIANS = {
    (HALL, "2.4GHz"): (-62.0, 46.2, 50.2, 6.0, 17),      # 23-2-4
    (HALL, "5GHz"): (-66.0, 409.3, 399.3, 9.0, 26),      # 33-3-4
    # -63,-56; 36.2,49.2; 48.2,54.2; 12,17; 26-2-5
    (KITCHEN, "2.4GHz"): (-59.5, 42.7, 51.2, 14.5, 19),
    # -67,-60; 411.3,424.3; 387.3,403.3; 3,15; 36-3-5
    (KITCHEN, "5GHz"): (-63.5, 417.8, 395.3, 9.0, 28),
    # -74,-50; 38.2,51.2; 36.2,58.2; 29-2-3
    (DEN, "2.4GHz"): (-62.0, 44.7, 47.2, None, 24),
    # -71,-64; 413.3,426.3; 391.3,413.3; 11,16; 39-3-3
    (DEN, "5GHz"): (-67.5, 419.8, 402.3, 13.5, 33),
    # -61,-54; 40.2,53.2; 24.2,46.2; 32-2-4
    (OFFICE, "2.4GHz"): (-57.5, 46.7, 35.2, 14.0, 26),
    (OFFICE, "5GHz"): (-65.0, 416.3, 401.3, 9.5, 35),    # 7,12; 42-3-4
    (BEDROOM, "2.4GHz"): (-55.0, 56.2, 50.2, 15.0, 28),  # 35-2-5
    (BEDROOM, "5GHz"): (-69.0, 418.3, 405.3, 7.0, 37),   # 1,13; 45-3-5
    (GARAGE, "2.4GHz"): (-59.0, 58.2, 38.2, 11.0, 33),   # 38-2-3
    (GARAGE, "5GHz"): (None, None, None, None, 42),      # 48-3-3
    (STUDIO, "5GHz"): (-63.0, 407.3, 409.3, None, 35),   # 41-2-4
    # -77,-53; 1175.9,1188.9; 1170.9,1192.9; 51-3-4
    (STUDIO, "6GHz"): (-65.0, 1182.4, 1181.9, 17.0, 44),
}


def test_house7_every_median_pinned_by_hand(house7):
    got = {key: (b["signal_median_dbm"], b["tx_rate_median_mbps"],
                 b["rx_rate_median_mbps"], b["tx_retry_pct_recent_median"],
                 b["other_airtime_pct"])
           for key, b in bands_of(house7[0]["data"]).items()}
    assert got == HOUSE7_MEDIANS


def test_house7_reported_and_configured_channels_by_hand(house7):
    got = {(ap["id"], r["band"]): (r["channel_setting"], r["channel_reported"],
                                   r["channel"])
           for ap in house7[0]["data"]["aps"] for r in ap["radios"]}
    assert got == {
        (HALL, "2.4GHz"): ("1", 1, 1), (HALL, "5GHz"): ("36", 36, 36),
        (KITCHEN, "2.4GHz"): ("6", 6, 6),
        (KITCHEN, "5GHz"): ("52", 149, 149),
        (DEN, "2.4GHz"): ("auto", 11, 11), (DEN, "5GHz"): ("auto", 44, 44),
        (OFFICE, "2.4GHz"): ("11", 11, 11),
        (OFFICE, "5GHz"): ("149", 149, 149),
        (BEDROOM, "2.4GHz"): ("1", 1, 1), (BEDROOM, "5GHz"): ("40", 40, 40),
        (GARAGE, "2.4GHz"): ("6", 6, 6), (GARAGE, "5GHz"): ("157", 157, 157),
        (STUDIO, "5GHz"): ("48", 48, 48), (STUDIO, "6GHz"): ("37", 37, 37),
    }


def test_house7_uptime_ratio_shows_the_double_uptime_ap(house7):
    ratios = {ap["id"]: ap["uptime_ratio_to_peers"]
              for ap in house7[0]["data"]["aps"]}
    # Bedroom: 2419200 s over peers' middle pair 1209600, 1210000
    # (median 1209800 s) = 1.9997. The rest are within 0.4% of their peers.
    assert ratios == {HALL: 1.0, KITCHEN: 1.0, DEN: 1.0, OFFICE: 1.0,
                      BEDROOM: 2.0, GARAGE: 1.0, STUDIO: 1.0}


def test_no_uptime_verdict_is_output(house7):
    # D45: the ratio is a measurement; deciding what is far is Muse's job.
    assert "uptime_far_from_peers" not in json.dumps(house7[0])


def test_house7_retry_coverage_per_band(house7):
    # Muse compares these two counts itself (D45: no flag).
    counts = {key: (band["retry_clients_with_data"], band["client_count"])
             for key, band in bands_of(house7[0]["data"]).items()}
    assert counts == {
        (HALL, "2.4GHz"): (1, 3),
        (HALL, "5GHz"): (3, 5),
        (KITCHEN, "2.4GHz"): (2, 4),
        (KITCHEN, "5GHz"): (2, 4),
        (DEN, "2.4GHz"): (0, 2),
        (DEN, "5GHz"): (2, 4),
        (OFFICE, "2.4GHz"): (1, 2),
        (OFFICE, "5GHz"): (2, 5),
        (BEDROOM, "2.4GHz"): (1, 3),
        (BEDROOM, "5GHz"): (2, 3),
        (GARAGE, "2.4GHz"): (1, 5),
        (GARAGE, "5GHz"): (0, 0),
        (STUDIO, "5GHz"): (0, 3),
        (STUDIO, "6GHz"): (1, 2),
    }


def test_band_records_hold_no_client_identifiers(house7):
    env, _info = house7
    data = env["data"]
    text = json.dumps([ap["bands"] for ap in data["aps"]])
    for client in data["clients"] + data["no_ap_clients"]:
        for key in ("id", "ip", "name"):
            if client.get(key):
                assert client[key] not in text
    assert not re.search(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}", text)
    assert not re.search(r"\d+\.\d+\.\d+\.\d+", text)


def test_identifiers_none_keeps_bands_without_ids(tmp_path):
    outcome, _info = run_case(tmp_path, house7_routes(), identifiers="none")
    assert outcome.exit_code == 0
    aps = outcome.envelope["data"]["aps"]
    assert all("id" not in ap for ap in aps)
    assert sum(len(ap["bands"]) for ap in aps) == 14


def test_get_recomputes_bands_whole_and_by_section(tmp_path):
    home = SavedHome(tmp_path, house7_routes())
    try:
        snap = home.run("housesitter.unifi_wifi.snapshot", {})
        assert snap.exit_code == 0
        saved_id = snap.envelope["saved"]
        whole = home.run("housesitter.unifi_wifi.get", {"id": saved_id})
        assert whole.exit_code == 0
        assert whole.envelope["data"] == snap.envelope["data"]
        section = home.run(
            "housesitter.unifi_wifi.get", {"id": saved_id, "section": "aps"})
        assert section.exit_code == 0
        assert section.envelope["data"]["aps"] == snap.envelope["data"]["aps"]
        # A later page still compares uptime against every AP and
        # summarises the whole client list.
        later = home.run(
            "housesitter.unifi_wifi.get",
            {"id": saved_id, "section": "aps", "offset": 3})
        assert later.envelope["data"]["aps"] == (
            snap.envelope["data"]["aps"][3:])
    finally:
        home.close()


def test_get_ignores_forged_derived_values(tmp_path):
    home = SavedHome(tmp_path, house7_routes())
    try:
        snap = home.run("housesitter.unifi_wifi.snapshot", {})
        saved_id = snap.envelope["saved"]
        saved, path = _tamper_saved(home, saved_id)
        aps = {ap["id"]: ap for ap in saved["data"]["aps"]}
        aps[HALL]["uptime_ratio_to_peers"] = 9.9
        aps[HALL]["bands"][0]["signal_median_dbm"] = -10
        aps[HALL]["bands"].append({"band": "6GHz", "client_count": 99})
        # An extra saved key is dropped, not passed through.
        aps[HALL]["radios"][0]["channel_differs_from_setting"] = True
        path.write_text(json.dumps(saved), encoding="utf-8")
        whole = home.run("housesitter.unifi_wifi.get", {"id": saved_id})
        assert whole.exit_code == 0, whole.envelope
        got = {ap["id"]: ap for ap in whole.envelope["data"]["aps"]}
        expected = {ap["id"]: ap for ap in snap.envelope["data"]["aps"]}
        assert got[HALL] == expected[HALL]
        assert got == expected
        # The AP section, paged to start at the tampered AP, agrees.
        index = [ap["id"] for ap in snap.envelope["data"]["aps"]].index(HALL)
        page = home.run("housesitter.unifi_wifi.get",
                        {"id": saved_id, "section": "aps", "offset": index})
        assert page.exit_code == 0, page.envelope
        assert page.envelope["data"]["aps"][0] == expected[HALL]
    finally:
        home.close()


def test_get_reads_snapshot_saved_before_bands(tmp_path):
    home = SavedHome(tmp_path, house7_routes())
    try:
        snap = home.run("housesitter.unifi_wifi.snapshot", {})
        saved_id = snap.envelope["saved"]
        saved, path = _tamper_saved(home, saved_id)
        for ap in saved["data"]["aps"]:
            for key in ("bands", "uptime_ratio_to_peers"):
                ap.pop(key)
            for radio in ap["radios"]:
                radio.pop("state")
                radio.pop("channel_reported")
        path.write_text(json.dumps(saved), encoding="utf-8")
        whole = home.run("housesitter.unifi_wifi.get", {"id": saved_id})
        assert whole.exit_code == 0, whole.envelope
        aps = {ap["id"]: ap for ap in whole.envelope["data"]["aps"]}
        # Old snapshots get bands and uptime fields; radio fields read null.
        assert aps[BEDROOM]["uptime_ratio_to_peers"] == 2.0
        # The channel in use is still there; whether the radio reported it
        # is unknown.
        assert aps[KITCHEN]["radios"][1]["channel"] == 149
        assert aps[KITCHEN]["radios"][1]["channel_reported"] is None
        assert sum(len(ap["bands"]) for ap in aps.values()) == 14
        assert {r["state"] for ap in aps.values() for r in ap["radios"]} == {
            None}
    finally:
        home.close()


def test_snapshot_and_get_are_schema_2_and_declare_no_band_copies():
    commands = {command.name: command for command in UniFiWifi.commands}
    assert set(commands) == {"snapshot", "get", "versions"}
    assert commands["versions"].schema_version == 1
    for name in ("snapshot", "get"):
        command = commands[name]
        assert command.schema_version == 2
        paths = {field.path for field in command.fields}
        removed = {f"data.aps[].bands[].{name}"
                   for name in _REMOVED_BAND_FIELDS}
        kept = {f"data.aps[].bands[].{name}"
                for name in _KEPT_BAND_FIELDS}
        assert removed.isdisjoint(paths)
        assert kept <= paths
        # The radio's own values stay in radios[].
        assert "data.aps[].radios[].channel" in paths
        assert "data.aps[].radios[].state" in paths


def test_saved_file_and_get_have_no_band_copies(tmp_path):
    home = SavedHome(tmp_path, house7_routes())
    try:
        snap = home.run("housesitter.unifi_wifi.snapshot", {})
        assert snap.exit_code == 0, snap.envelope
        assert snap.envelope["schema"] == (
            "housesitter.unifi_wifi.snapshot/2")
        saved, _path = _tamper_saved(home, snap.envelope["saved"])
        for ap in saved["data"]["aps"]:
            for band in ap["bands"]:
                assert set(band) == _KEPT_BAND_FIELDS
        whole = home.run("housesitter.unifi_wifi.get",
                         {"id": snap.envelope["saved"]})
        assert whole.exit_code == 0, whole.envelope
        assert whole.envelope["schema"] == "housesitter.unifi_wifi.get/2"
        for ap in whole.envelope["data"]["aps"]:
            for band in ap["bands"]:
                assert set(band) == _KEPT_BAND_FIELDS
        section = home.run("housesitter.unifi_wifi.get", {
            "id": snap.envelope["saved"], "section": "aps"})
        assert section.exit_code == 0, section.envelope
        assert section.envelope["data"]["aps"] == (
            snap.envelope["data"]["aps"])
    finally:
        home.close()


def test_get_reads_a_schema_1_snapshot_with_the_old_band_fields(tmp_path):
    home = SavedHome(tmp_path, house7_routes())
    try:
        snap = home.run("housesitter.unifi_wifi.snapshot", {})
        assert snap.exit_code == 0, snap.envelope
        saved_id = snap.envelope["saved"]
        saved, path = _tamper_saved(home, saved_id)
        assert saved["schema"] == "housesitter.unifi_wifi.snapshot/2"
        saved["schema"] = "housesitter.unifi_wifi.snapshot/1"
        # The nine dropped fields, some forged hostile, plus forged kept
        # values: get rebuilds bands from radios and clients (spec §4.4).
        forged = {
            "state": "RUN\x00FORGED",
            "channel": 2**53 + 1,
            "channel_setting": "x" * 200,
            "width_mhz": "bogus",
            "tx_power_dbm": 10**400,
            "tx_power_mode": ["high"],
            "channel_utilization_pct": -1,
            "neighbour_scan": 123,
            "rate_basis": None,
        }
        for ap in saved["data"]["aps"]:
            for band in ap["bands"]:
                band.update(forged)
                band["client_count"] = 99
                band["other_airtime_pct"] = 99
                band["signal_median_dbm"] = -1
        path.write_text(json.dumps(saved), encoding="utf-8")
        whole = home.run("housesitter.unifi_wifi.get", {"id": saved_id})
        assert whole.exit_code == 0, whole.envelope
        assert whole.envelope["schema"] == "housesitter.unifi_wifi.get/2"
        assert whole.envelope["data"] == snap.envelope["data"]
        section = home.run("housesitter.unifi_wifi.get", {
            "id": saved_id, "section": "aps"})
        assert section.exit_code == 0, section.envelope
        assert section.envelope["data"]["aps"] == (
            snap.envelope["data"]["aps"])
        for ap in section.envelope["data"]["aps"]:
            for band in ap["bands"]:
                assert set(band) == _KEPT_BAND_FIELDS
    finally:
        home.close()


# --- Shapes the fixture house does not have --------------------------------

def _one_ap_house(radios, stats, clients, extra_aps=(), uptime=1000):
    device = {"meta": {"rc": "ok"}, "data": [{
        "mac": HALL, "name": "Hall", "type": "uap", "state": 1,
        "uptime": uptime, "radio_table": radios, "radio_table_stats": stats,
    }, *extra_aps]}
    sta = {"meta": {"rc": "ok"}, "data": [
        dict({"mac": f"02:00:00:00:27:{i + 1:02x}", "ap_mac": HALL},
             **client)
        for i, client in enumerate(clients)
    ]}
    return house7_routes(device=device, sta=sta)


def _run_bands(tmp_path, routes):
    outcome, _info = run_case(tmp_path, routes)
    assert outcome.exit_code == 0, outcome.envelope
    assert _declared_type_problems(outcome.envelope) == []
    data = outcome.envelope["data"]
    for ap in data["aps"]:
        for band in ap["bands"]:
            assert set(band) == _KEPT_BAND_FIELDS
    assert data["aps"] == oracle_aps(data["aps"], data["clients"])
    return data


def test_two_radios_on_one_band_count_and_leave_other_airtime_null(tmp_path):
    radios = [{"name": "a", "radio": "na", "channel": "36", "ht": "80"},
              {"name": "b", "radio": "na", "channel": "149", "ht": "80"}]
    # Radio a alone would give 40 and radio b alone 50; with two radios
    # on the band other_airtime_pct is not calculated.
    stats = [{"name": "a", "channel": 36, "num_sta": 1, "state": "RUN",
              "cu_total": 50, "cu_self_rx": 5, "cu_self_tx": 5},
             {"name": "b", "channel": 149, "num_sta": 2, "state": "RUN",
              "cu_total": 60, "cu_self_rx": 5, "cu_self_tx": 5}]
    clients = [{"radio": "na", "signal": -50}, {"radio": "na", "signal": -60},
               {"radio": "na", "signal": -70}]
    data = _run_bands(tmp_path, _one_ap_house(radios, stats, clients))
    [band] = data["aps"][0]["bands"]
    assert band["radio_count"] == 2
    assert band["other_airtime_pct"] is None
    assert band["client_count_reported"] == 3
    assert band["signal_median_dbm"] == -60.0
    # Every radio keeps its own channel and state.
    assert [r["channel"] for r in data["aps"][0]["radios"]] == [36, 149]
    assert [r["state"] for r in data["aps"][0]["radios"]] == ["RUN", "RUN"]


def test_clients_on_a_band_with_no_radio_get_a_record(tmp_path):
    radios = [{"name": "a", "radio": "ng", "channel": "6"}]
    stats = [{"name": "a", "channel": 6, "num_sta": 0}]
    clients = [{"radio": "zz", "signal": -40, "wifi_tx_retries_percentage": 4}]
    data = _run_bands(tmp_path, _one_ap_house(radios, stats, clients))
    bands = {b["band"]: b for b in data["aps"][0]["bands"]}
    assert list(bands) == ["2.4GHz", "unknown"]
    unknown = bands["unknown"]
    assert unknown["radio_count"] == 0
    assert unknown["other_airtime_pct"] is None
    assert unknown["client_count"] == 1
    assert unknown["client_count_reported"] is None
    assert unknown["tx_retry_pct_recent_median"] == 4.0


def test_other_airtime_is_null_when_parts_exceed_total(tmp_path):
    radios = [{"name": "a", "radio": "ng", "channel": "6"}]
    stats = [{"name": "a", "channel": 6, "cu_total": 10, "cu_self_rx": 8,
              "cu_self_tx": 5}]
    data = _run_bands(tmp_path, _one_ap_house(radios, stats, []))
    [band] = data["aps"][0]["bands"]
    # The total lives on the radio now; the negative remainder is null.
    assert data["aps"][0]["radios"][0]["channel_utilization_pct"] == 10
    assert band["other_airtime_pct"] is None


@pytest.mark.parametrize("stats,other", [
    ({"cu_total": 10, "cu_self_rx": 2, "cu_self_tx": 8}, 0),
    ({"cu_total": 10, "cu_self_rx": 2}, None),  # a part is missing
    ({"cu_self_rx": 2, "cu_self_tx": 8}, None),  # the total is missing
])
def test_other_airtime_zero_and_missing_parts(tmp_path, stats, other):
    radios = [{"name": "a", "radio": "ng", "channel": "6"}]
    data = _run_bands(tmp_path, _one_ap_house(
        radios, [dict({"name": "a", "channel": 6}, **stats)], []))
    [band] = data["aps"][0]["bands"]
    assert band["other_airtime_pct"] == other


def test_channel_falls_back_without_a_reported_channel(tmp_path):
    # No stats channel: the in-use channel falls back to the setting, and
    # channel_reported stays null so Muse can tell the two apart.
    radios = [{"name": "a", "radio": "ng", "channel": "6"}]
    stats = [{"name": "a"}]
    data = _run_bands(tmp_path, _one_ap_house(radios, stats, []))
    radio = data["aps"][0]["radios"][0]
    assert radio["channel"] == 6
    assert radio["channel_reported"] is None


def _saved_radio_after(tmp_path, stats, setting, **changes):
    """(whole, section) radio and band after tampering one saved radio."""
    radios = [{"name": "a", "radio": "ng", "channel": setting}]
    home = SavedHome(tmp_path, _one_ap_house(radios, stats, []))
    try:
        snap = home.run("housesitter.unifi_wifi.snapshot", {})
        saved, path = _tamper_saved(home, snap.envelope["saved"])
        saved["data"]["aps"][0]["radios"][0].update(changes)
        path.write_text(json.dumps(saved), encoding="utf-8")
        out = []
        for extra in ({}, {"section": "aps"}):
            got = home.run("housesitter.unifi_wifi.get",
                           dict(extra, id=snap.envelope["saved"]))
            assert got.exit_code == 0, got.envelope
            ap = got.envelope["data"]["aps"][0]
            assert _REMOVED_BAND_FIELDS.isdisjoint(ap["bands"][0])
            out.append((ap["radios"][0], ap["bands"][0]))
        return out
    finally:
        home.close()


@pytest.mark.parametrize("setting,kept", [
    (" 52 ", None), ("52\n", None), ("5e1", "5e1"), ("52.0", None),
    ("0x34", "0x34"), ("\u0665\u0662", None), (52, None), (None, None),
    ("auto", "auto"),
    ("9" * 16, "9" * 16),  # past 2**53: kept as text
])
def test_odd_saved_setting_leaves_the_reported_channel(tmp_path, setting, kept):
    stats = [{"name": "a", "channel": 11}]
    for radio, _band in _saved_radio_after(
            tmp_path, stats, "6", channel_setting=setting):
        assert (radio["channel_reported"], radio["channel"]) == (11, 11)
        # Re-checked with the saved-setting pattern, never trimmed (§4.1).
        assert radio["channel_setting"] == kept


@pytest.mark.parametrize("reported", ["bogus", True, 2**53 + 1, 1.5, "NaN"])
def test_unreadable_saved_reported_channel_gives_null(tmp_path, reported):
    stats = [{"name": "a", "channel": 11}]
    for radio, _band in _saved_radio_after(
            tmp_path, stats, "6", channel_reported=reported):
        assert radio["channel_reported"] is None
        # Falls back to the numeric setting, as at collection (§4.1).
        assert radio["channel"] == 6


def test_saved_channel_cannot_contradict_the_reported_channel(tmp_path):
    stats = [{"name": "a", "channel": 6}]
    for radio, _band in _saved_radio_after(tmp_path, stats, "6", channel=149):
        assert radio["channel"] == 6


@pytest.mark.parametrize("setting,shown", [
    (" 52 ", "52"), (52, "52"), ("11", "11"), (11.0, "11"), ("auto", "auto"),
    ("", None), (True, None), (None, None), (-1, "-1"),
    ("9" * 16, "9" * 16),  # past 2**53: shown as text
])
def test_channel_setting_at_collection(tmp_path, setting, shown):
    radios = [{"name": "a", "radio": "ng", "channel": setting}]
    stats = [{"name": "a", "channel": 11}]
    data = _run_bands(tmp_path, _one_ap_house(radios, stats, []))
    radio = data["aps"][0]["radios"][0]
    assert radio["channel_setting"] == shown
    assert radio["channel_reported"] == 11


@pytest.mark.parametrize("state", [
    "run", "RUN\n", "R" * 17, "RUN ", "R‮UN", "", "ÄRUN", 1, None, ["RUN"],
])
def test_odd_radio_state_reads_null(tmp_path, state):
    radios = [{"name": "a", "radio": "ng", "channel": "6"}]
    stats = [{"name": "a", "channel": 6, "state": state}]
    data = _run_bands(tmp_path, _one_ap_house(radios, stats, []))
    assert data["aps"][0]["radios"][0]["state"] is None


def _peer(index, uptime, state=1):
    return {"mac": f"02:00:00:00:37:{index:02x}", "name": f"Peer {index}",
            "type": "uap", "state": state, "uptime": uptime}


@pytest.mark.parametrize("own,peers,ratio", [
    (1000, [], None),
    (1000, [1000], None),                      # one peer
    (1000, [0, 0], None),                      # peer median 0
    (0, [100, 300], 0.0),
    (0, [0, 0], None),
    (None, [100, 300], None),
    (1000, [1000, None], None),                # a missing uptime is no peer
    (1500, [1000, 1000], 1.5),
    (1000, [1500, 1500], 0.67),
    (1000, [2000, 1000], 0.67),                # median 1500
    (1000, [1500, 500], 1.0),
    # Odd and even peer counts, with the AP lowest, middle, and highest.
    (300, [100, 400, 200], 1.5),               # median 200
    (100, [200, 400], 0.33),                   # median 300
    (200, [200, 100], 1.33),                   # median 150
    (900, [200, 400], 3.0),
    (100, [200, 300, 400, 500], 0.29),         # median 350
    (300, [100, 200, 400, 500], 1.0),          # median 300
    (500, [100, 200, 300, 400], 2.0),          # median 250
    (100, [200, 300, 400], 0.33),              # median 300
    (400, [100, 200, 300], 2.0),               # median 200
    # Negative uptimes are unusable for the AP itself and as peers.
    (-5, [100, 300], None),
    (100, [-100, 150], None),                  # one usable peer
    (100, [-100, -100, 150], None),
    (100, [-100, 50, 150], 1.0),               # usable 50, 150: median 100
    # The middle pair 2**52, 2**52 + 1 has a median ending in .5. The exact
    # ratio is just under 1.375, so 1.37; losing the half gives 1.375 -> 1.38.
    (11 * 2**49, [2**52, 2**52 + 1], 1.37),
    (6755399441055744, [4503599627370496, 4503599627370497], 1.5),
    (2**53, [1, 1], 9007199254740992.0),
])
def test_uptime_ratio_by_hand(tmp_path, own, peers, ratio):
    radios = [{"name": "a", "radio": "ng", "channel": "6"}]
    extra = [_peer(i + 1, value) for i, value in enumerate(peers)]
    data = _run_bands(
        tmp_path, _one_ap_house(radios, [], [], extra, uptime=own))
    hall = next(ap for ap in data["aps"] if ap["name"] == "Hall")
    assert hall["uptime_ratio_to_peers"] == ratio


def test_offline_aps_are_not_compared_or_peers(tmp_path):
    radios = [{"name": "a", "radio": "ng", "channel": "6"}]
    extra = [_peer(1, 1000), _peer(2, 1000, state=0), _peer(3, 500)]
    data = _run_bands(tmp_path, _one_ap_house(radios, [], [], extra))
    ratios = {ap["name"]: ap["uptime_ratio_to_peers"] for ap in data["aps"]}
    # Hall 1000 over 1000, 500 (750); Peer 3: 500 over 1000, 1000.
    assert ratios == {"Hall": 1.33, "Peer 1": 1.33, "Peer 2": None,
                      "Peer 3": 0.5}


def test_huge_client_values_do_not_break_medians(tmp_path):
    radios = [{"name": "a", "radio": "ng", "channel": "6"}]
    clients = [
        {"radio": "ng", "signal": 2**53, "tx_rate": 2**53, "rx_rate": -(2**53),
         "wifi_tx_retries_percentage": 100},
        {"radio": "ng", "signal": -(2**53), "tx_rate": "1e308",
         "rx_rate": float("1e15"), "wifi_tx_retries_percentage": "NaN"},
        {"radio": "ng", "signal": "Infinity", "tx_rate": 10**400,
         "rx_rate": "-0", "wifi_tx_retries_percentage": 101},
    ]
    data = _run_bands(tmp_path, _one_ap_house(radios, [], clients))
    [band] = data["aps"][0]["bands"]
    assert band["client_count"] == 3
    assert band["signal_clients_with_data"] == 2
    assert band["signal_median_dbm"] == 0.0
    assert band["retry_clients_with_data"] == 1


def test_snapshot_round_trip_sweep_still_reads_back(tmp_path):
    # The typical house: whole get returns the same derived fields.
    home = SavedHome(tmp_path, typical_routes("unifi_os"))
    try:
        snap = home.run("housesitter.unifi_wifi.snapshot", {})
        readback = runner.run_command(
            "housesitter.unifi_wifi.get", {"id": snap.envelope["saved"]},
            registry=Registry.from_classes([UniFiWifi]),
            env={"HOME": home.home},
        )
        assert readback.envelope["data"]["aps"] == snap.envelope["data"]["aps"]
    finally:
        home.close()


def test_uptime_ratios_do_not_resort_peers_for_every_ap():
    # Work, not wall time: comparisons must not grow with the square of the
    # AP count (4,000 APs took about a second when every AP re-sorted).
    compared = [0]

    class Counted(int):
        def __lt__(self, other):
            compared[0] += 1
            return int(self) < int(other)

    count = 2000
    aps = [{"id": f"ap{i}", "online": True, "uptime_s": Counted((i * 7919) % count),
            "radios": []} for i in range(count)]
    out = normalise.with_derived(aps, [])
    assert len(out) == count
    assert compared[0] < count * 40


def test_fallback_channel_is_rederived_from_the_saved_setting(tmp_path):
    # No reported channel: only the numeric setting can fill ``channel``.
    for radio, _band in _saved_radio_after(
            tmp_path, [{"name": "a"}], "6", channel=149):
        assert radio["channel_reported"] is None
        assert radio["channel"] == 6


def test_fallback_channel_is_null_when_the_setting_is_a_word(tmp_path):
    for radio, _band in _saved_radio_after(
            tmp_path, [{"name": "a"}], "auto", channel=149):
        assert radio["channel"] is None


@pytest.mark.parametrize("spelling", [
    "02:00:00:00:37:ab", "02:00:00:00:37:AB"])
@pytest.mark.parametrize("params", [
    {}, {"section": "aps"}, {"section": "aps", "offset": 2},
    {"section": "clients"},
])
def test_duplicate_saved_ap_is_a_damaged_snapshot(tmp_path, spelling, params):
    radios = [{"name": "a", "radio": "ng", "channel": "6"}]
    home = SavedHome(tmp_path, _one_ap_house(
        radios, [], [{"radio": "ng"}, {"radio": "ng"}], [_peer(0xab, 1000)]))
    try:
        snap = home.run("housesitter.unifi_wifi.snapshot", {})
        saved, path = _tamper_saved(home, snap.envelope["saved"])
        copy = next(a for a in saved["data"]["aps"] if a["id"] != HALL)
        saved["data"]["aps"].append(dict(copy, id=spelling))
        path.write_text(json.dumps(saved), encoding="utf-8")
        got = home.run("housesitter.unifi_wifi.get",
                       dict(params, id=snap.envelope["saved"]))
        assert got.exit_code != 0
        assert got.envelope["error"]["code"] == "upstream_unexpected"
        assert got.envelope["error"]["message"] == (
            "That saved snapshot is damaged.")
    finally:
        home.close()


def test_band_median_is_rounded_once(tmp_path):
    # 100.3 and just under 101.2 Mbps: the midpoint is just under 100.75,
    # so 100.7. A float mean rounds it up to 100.75 first, giving 100.8.
    radios = [{"name": "a", "radio": "ng", "channel": "6"}]
    clients = [{"radio": "ng", "tx_rate": 100300},
               {"radio": "ng", "tx_rate": 101199.99999999999}]
    home = SavedHome(tmp_path, _one_ap_house(radios, [], clients))
    try:
        snap = home.run("housesitter.unifi_wifi.snapshot", {})
        got = home.run("housesitter.unifi_wifi.get",
                       {"id": snap.envelope["saved"]})
        for outcome in (snap, got):
            [band] = outcome.envelope["data"]["aps"][0]["bands"]
            assert band["tx_rate_median_mbps"] == 100.7
    finally:
        home.close()
