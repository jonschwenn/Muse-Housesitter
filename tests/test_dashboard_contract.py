"""The dashboard view-model contract (docs/DASHBOARD.md).

Pins the exact keys of every object in housesitter.dashboard/1, checks the
committed fixtures against it and against their generator, and smoke-tests
the development server.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import threading
import urllib.error
import urllib.request
from datetime import datetime, timezone
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

import dashboard_seed as seed
from housesitter.core.dashboard import clear_cache
from housesitter.modules.unifi_wifi import normalise

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures" / "dashboard"
START = datetime(2026, 11, 1, 12, 0, 0, tzinfo=timezone.utc)


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


make_fixtures = load_script("make_dashboard_fixtures")
dev_dashboard = load_script("dev_dashboard")

# Exact key sets, one per object type. Must match the tables in docs/DASHBOARD.md.
KEYS = {
    "view": {"schema", "generated_at", "housesitter_version", "house_label", "modules",
             "muse_note", "unifi_wifi"},
    "module": {"id", "title", "version", "status", "last_success_at", "last_attempt_at",
               "last_error"},
    "error": {"code", "message"},
    "note": {"text", "written_at", "about"},
    "note_about": {"latest_id", "previous_id"},
    "unifi_wifi": {"snapshots", "latest", "previous"},
    "snapshots": {"total", "recent"},
    "history": {"id", "collected_at", "label", "ap_count", "client_count", "clients_by_band"},
    "snapshot": {"id", "collected_at", "label", "source", "warnings", "summary", "aps",
                 "clients", "no_ap_clients"},
    "source": {"kind", "flavor", "controller_version", "site"},
    "summary": {"ap_count", "ap_online_count", "client_count", "no_ap_client_count",
                "clients_by_band", "clients_by_ap", "clients_by_ssid"},
    "band_count": {"band", "count"},
    "ap_count": {"ap_id", "ap_name", "count"},
    "ssid_count": {"ssid", "count"},
    "ap": {"id", "name", "model", "firmware", "online", "uptime_s", "client_count",
           "satisfaction_pct", "uplink_type", "uplink_speed_mbps", "radios",
           "uptime_ratio_to_peers", "bands"},
    "radio": {"band", "channel", "channel_setting", "width_mhz", "tx_power_dbm",
              "tx_power_mode", "channel_utilization_pct", "self_rx_pct", "self_tx_pct",
              "client_count", "satisfaction_pct", "tx_retry_pct_cumulative", "state",
              "channel_reported"},
    "band_record": {"band", "radio_count", "state", "channel", "channel_setting",
                    "width_mhz", "tx_power_dbm",
                    "tx_power_mode", "channel_utilization_pct", "other_airtime_pct",
                    "neighbour_scan", "client_count", "client_count_reported",
                    "signal_clients_with_data", "signal_median_dbm", "rate_basis",
                    "tx_rate_clients_with_data", "tx_rate_median_mbps",
                    "rx_rate_clients_with_data", "rx_rate_median_mbps",
                    "retry_clients_with_data", "tx_retry_pct_recent_median"},
    "client": {"id", "ip", "name", "vendor", "private_mac", "ssid", "ap_id", "ap_name",
               "band", "channel", "wifi_standard", "wifi_standard_raw", "signal_dbm",
               "noise_dbm", "tx_rate_mbps", "rx_rate_mbps", "satisfaction_pct",
               "tx_retry_pct_cumulative", "tx_retry_pct_recent", "connected_s", "idle_s",
               "guest"},
    "no_ap_client": {"id", "ip", "name", "vendor", "private_mac", "ssid", "is_wired"},
}
STATUSES = {"ok", "error", "never"}
BANDS = {"2.4GHz", "5GHz", "6GHz", "unknown"}


def keys(obj, kind):
    assert isinstance(obj, dict), kind
    assert set(obj) == KEYS[kind], (kind, set(obj) ^ KEYS[kind])


def check_snapshot(snap, realistic=True):
    keys(snap, "snapshot")
    keys(snap["source"], "source")
    keys(snap["summary"], "summary")
    for entry in snap["summary"]["clients_by_band"]:
        keys(entry, "band_count")
        assert entry["band"] in BANDS
    for entry in snap["summary"]["clients_by_ap"]:
        keys(entry, "ap_count")
    for entry in snap["summary"]["clients_by_ssid"]:
        keys(entry, "ssid_count")
    for ap in snap["aps"]:
        keys(ap, "ap")
        for radio in ap["radios"]:
            keys(radio, "radio")
            assert radio["band"] in BANDS
        for record in ap["bands"]:
            keys(record, "band_record")
            assert record["band"] in BANDS
        bands = [record["band"] for record in ap["bands"]]
        assert len(bands) == len(set(bands)), "one record per AP per band"
    aps = {ap["id"]: ap for ap in snap["aps"]}
    for client in snap["clients"]:
        keys(client, "client")
        assert client["band"] in BANDS
        assert client["ap_id"] is None or client["ap_id"] in aps
        # Unplaced clients have no AP name, except when identifiers are
        # hidden (D24): then ap_id is null for every client, and ap_name
        # still names the AP.
        if client["ap_id"] is None and not ids_hidden(snap):
            assert client["ap_name"] is None
    for no_ap in snap["no_ap_clients"]:
        keys(no_ap, "no_ap_client")
        assert isinstance(no_ap["vendor"], str) and no_ap["vendor"]
    ids = [c["id"] for c in snap["clients"]]
    if ids_hidden(snap):
        # identifiers: "none" (D24): every identifier is null, so ids can't
        # be unique and per-AP counts can't be matched by ap_id.
        assert all(c["ip"] is None and c["ap_id"] is None for c in snap["clients"])
        assert all(e["ap_id"] is None for e in snap["summary"]["clients_by_ap"])
        assert all(c["id"] is None and c["ip"] is None for c in snap["no_ap_clients"])
        return
    assert len(ids) == len(set(ids)), "client ids must be unique within a snapshot"
    check_no_ap_invariants(snap)
    check_summary(snap, aps)
    if realistic:
        check_controller_counts(snap, aps)


def ids_hidden(snap):
    """True when the view was built with identifiers: "none" (D24)."""
    return all(c["id"] is None for c in snap["clients"]) and all(
        a["id"] is None for a in snap["aps"]
    ) and all(
        c["id"] is None for c in snap["no_ap_clients"]
    ) and bool(snap["aps"] or snap["clients"] or snap["no_ap_clients"])


def check_no_ap_invariants(snap):
    """DASHBOARD.md §4.4: no-AP ids are unique, never in clients, and the
    summary count covers the whole list including beyond-cap records."""
    no_ap_ids = [c["id"] for c in snap["no_ap_clients"]]
    assert len(no_ap_ids) == len(set(no_ap_ids)), "no-AP ids must be unique"
    client_ids = {c["id"] for c in snap["clients"]}
    assert not (set(no_ap_ids) & client_ids), "no-AP ids never appear in clients"
    count = snap["summary"]["no_ap_client_count"]
    assert isinstance(count, int) and not isinstance(count, bool)
    assert count >= len(no_ap_ids)


def check_summary(snap, aps):
    """Contract: summary counts are derived from the lists, so they always agree."""
    clients = snap["clients"]
    summary = snap["summary"]
    assert summary["client_count"] == len(clients)
    assert summary["ap_count"] == len(aps)
    assert summary["ap_online_count"] == sum(1 for a in aps.values() if a["online"])
    by_band = {e["band"]: e["count"] for e in summary["clients_by_band"]}
    assert set(by_band) == BANDS
    for band in BANDS:
        assert by_band[band] == sum(1 for c in clients if c["band"] == band)
    for entry in summary["clients_by_ap"]:
        assert entry["count"] == sum(1 for c in clients if c["ap_id"] == entry["ap_id"])
    placed = sum(e["count"] for e in summary["clients_by_ap"])
    assert placed == sum(1 for c in clients if c["ap_id"] is not None)


def check_controller_counts(snap, aps):
    """Fixture realism, not a contract guarantee: AP and radio client_count come
    from the controller and can disagree with clients on real data (the edge
    fixture shows that). The other fixtures keep them consistent."""
    clients = snap["clients"]
    for ap_id, ap in aps.items():
        mine = [c for c in clients if c["ap_id"] == ap_id]
        assert ap["client_count"] == (len(mine) if ap["online"] else None)
        if not ap["online"]:
            assert not mine
        for radio in ap["radios"]:
            on_radio = [c for c in mine if c["band"] == radio["band"]]
            if radio["client_count"] is not None:  # null: stats unavailable (offline AP)
                assert radio["client_count"] == len(on_radio), (ap["name"], radio["band"])
            for c in on_radio:
                assert c["channel"] == radio["channel"], (c["name"], radio["band"])
        for c in mine:
            assert c["ap_name"] == ap["name"]
            if c["band"] != "unknown":
                assert any(r["band"] == c["band"] for r in ap["radios"]), c["name"]


def check_view(view, realistic=True):
    keys(view, "view")
    assert view["schema"] == "housesitter.dashboard/1"
    for module in view["modules"]:
        keys(module, "module")
        assert module["status"] in STATUSES
        if module["last_error"] is not None:
            keys(module["last_error"], "error")
    if view["muse_note"] is not None:
        note = view["muse_note"]
        keys(note, "note")
        assert isinstance(note["text"], str) and 1 <= len(note["text"]) <= 2000
        assert isinstance(note["written_at"], str)
        keys(note["about"], "note_about")
        for value in note["about"].values():
            assert value is None or (
                isinstance(value, str) and value.startswith("snapshot_")
            )
    unifi = view["unifi_wifi"]
    if unifi is None:
        return
    keys(unifi, "unifi_wifi")
    keys(unifi["snapshots"], "snapshots")
    recent = unifi["snapshots"]["recent"]
    for entry in recent:
        keys(entry, "history")
    times = [e["collected_at"] for e in recent]
    assert times == sorted(times, reverse=True) and len(set(times)) == len(times), "newest first"
    assert len(recent) <= 50 and unifi["snapshots"]["total"] >= len(recent)
    assert unifi["latest"] is not None, "unifi_wifi is null when there is no snapshot"
    assert recent[0]["id"] == unifi["latest"]["id"]
    # previous is the second-newest snapshot, and exists exactly when there are two.
    if unifi["snapshots"]["total"] >= 2:
        assert unifi["previous"] is not None and recent[1]["id"] == unifi["previous"]["id"]
    else:
        assert unifi["previous"] is None
    for which in ("latest", "previous"):
        if unifi[which] is not None:
            check_snapshot(unifi[which], realistic=realistic)


@pytest.mark.parametrize("name", sorted(make_fixtures.FIXTURES))
def test_fixture_matches_the_contract(name):
    view = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    check_view(view, realistic=(name != "edge"))


# Deliberately fractional, to exercise the page's display rounding (issue #41).
# The module only returns integers here, so these two radios differ from it.
# The edge fixture's Living Room radios carry fractional utilization just
# either side of a reference-range boundary, to test the page's display
# rounding (issue #41). The module discards fractional percentages, so
# exactly these two readings differ: (fixture, AP, band, key) -> value.
DISPLAY_ONLY = {
    ("edge", "Living Room", "2.4GHz", "channel_utilization_pct"): 39.96,
    ("edge", "Living Room", "5GHz", "channel_utilization_pct"): 70.04,
}


@pytest.mark.parametrize("name", ["typical", "error", "large", "hostile", "edge"])
def test_fixture_aps_are_what_the_module_would_return(name):
    """Radios, ratios and bands survive the module's saved-record validation."""
    unifi = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))["unifi_wifi"]
    for snap in (unifi["latest"], unifi["previous"]):
        if snap is None:
            continue
        aps = normalise.revalidate_aps(snap["aps"])[0]
        clients = normalise.revalidate_clients(snap["clients"], aps)[0]
        derived = {ap["id"]: ap for ap in normalise.with_derived(aps, clients)}
        seen = set()
        assert len(derived) == len(snap["aps"])
        for ap in snap["aps"]:
            expected = derived[ap["id"]]
            assert ap["bands"] == expected["bands"], ap["name"]
            assert ap["uptime_ratio_to_peers"] == expected["uptime_ratio_to_peers"]
            for got, want in zip(ap["radios"], expected["radios"]):
                for key, value in got.items():
                    where = (name, ap["name"], got["band"], key)
                    if where in DISPLAY_ONLY:
                        assert (value, want[key]) == (DISPLAY_ONLY[where], None), where
                        seen.add(where)
                    else:
                        assert value == want[key], where
        # Every exception is used, in each snapshot, and only where pinned.
        assert seen == {where for where in DISPLAY_ONLY if where[0] == name}


# Worked by hand from normalise._revalidate_radio: the report must be a
# whole number up to 2**53 (an integral float counts, a boolean never);
# without one, the channel falls back to a numeric setting.
@pytest.mark.parametrize("reported, setting, kept, channel", [
    (None, "36", None, 36),
    (None, "auto", None, None),
    (None, None, None, None),
    (6, None, 6, 6),
    (6, "-1", 6, 6),
    (6, "9007199254740993", 6, 6),
    (6.0, "6", 6, 6),
    (6.5, "36", None, 36),
    (2**53 + 1, "36", None, 36),
    (True, "1", None, 1),
])
def test_generator_follows_the_channel_rules(reported, setting, kept, channel):
    radio = make_fixtures.radio("5GHz", reported, 80, 10, 1.0)
    radio["channel_setting"] = setting
    house = make_fixtures.ap(1, "A", "U6LR", [radio])
    make_fixtures.derive([house], [])
    assert (radio["channel_reported"], radio["channel"]) == (kept, channel)


def _one_client_band(reading):
    """Derive one 5 GHz AP with a single client carrying `reading`."""
    radio = make_fixtures.radio("5GHz", 36, 80, 10, 1.0)
    house = make_fixtures.ap(1, "A", "U6LR", [radio])
    client = {"id": make_fixtures.client_mac(1, False), "ap_id": house["id"],
              "band": "5GHz", "channel": 36, "signal_dbm": None,
              "tx_retry_pct_recent": None, "tx_rate_mbps": None, "rx_rate_mbps": None}
    client.update(reading)
    make_fixtures.derive([house], [client])
    (band,) = house["bands"]
    return band


# Worked by hand from normalise's saved-record rules: signal is any whole
# number up to 2**53 (an integral float counts), recent retry a whole 0..100
# percent, rates any finite number up to 2**53; booleans never count.
@pytest.mark.parametrize("signal, retry, signal_median, retry_median", [
    (-60.0, 10.0, -60.0, 10.0),
    (-60, 101, -60.0, None),
    (-60, -1, -60.0, None),
    (-60.5, 10.5, None, None),
    (True, True, None, None),
    (2**53 + 1, 100, None, 100.0),
    (float("nan"), float("inf"), None, None),
])
def test_generator_counts_only_what_the_module_keeps(signal, retry, signal_median, retry_median):
    band = _one_client_band({"signal_dbm": signal, "tx_retry_pct_recent": retry})
    assert (band["signal_clients_with_data"], band["signal_median_dbm"]) == (
        int(signal_median is not None), signal_median)
    assert (band["retry_clients_with_data"], band["tx_retry_pct_recent_median"]) == (
        int(retry_median is not None), retry_median)


@pytest.mark.parametrize("rate, median", [
    (300, 300.0), (12.5, 12.5), (True, None), (float("inf"), None), (2**53 + 1, None),
])
def test_generator_rates_follow_the_module(rate, median):
    band = _one_client_band({"tx_rate_mbps": rate, "rx_rate_mbps": rate})
    assert (band["tx_rate_clients_with_data"], band["tx_rate_median_mbps"]) == (
        int(median is not None), median)
    assert (band["rx_rate_clients_with_data"], band["rx_rate_median_mbps"]) == (
        int(median is not None), median)


# Airtime parts are whole 0..100 percentages; other airtime is the
# utilization left after this radio's own receive and transmit, if not
# negative.
@pytest.mark.parametrize("util, self_rx, self_tx, shown, other", [
    (50.0, 10, 5, 50, 35),
    (50, 10.0, 5.0, 50, 35),
    (101, 10, 5, None, None),
    (50, True, 5, 50, None),
    (50.5, 10, 5, None, None),
    (10, 6, 5, 10, None),
])
def test_generator_airtime_follows_the_module(util, self_rx, self_tx, shown, other):
    radio = make_fixtures.radio("5GHz", 36, 80, 10, 1.0)
    radio.update(channel_utilization_pct=util, self_rx_pct=self_rx, self_tx_pct=self_tx)
    house = make_fixtures.ap(1, "A", "U6LR", [radio])
    make_fixtures.derive([house], [])
    (band,) = house["bands"]
    assert (band["channel_utilization_pct"], band["other_airtime_pct"]) == (shown, other)
    # The radio keeps the same checked value (only the two named edge
    # readings keep their display values).
    assert radio["channel_utilization_pct"] == shown


def test_generator_band_radio_numbers_follow_the_module():
    radio = make_fixtures.radio("5GHz", 36, 80, 10, 1.0)
    radio.update(width_mhz=80.5, tx_power_dbm=True, client_count=True)
    house = make_fixtures.ap(1, "A", "U6LR", [radio])
    make_fixtures.derive([house], [])
    (band,) = house["bands"]
    fields = ("width_mhz", "tx_power_dbm", "client_count")
    assert [radio[k] for k in fields] == [None, None, None]
    assert (band["width_mhz"], band["tx_power_dbm"], band["client_count_reported"]) == (
        None, None, None)
    radio.update(width_mhz=80.0, tx_power_dbm=23.0, client_count=4.0)
    make_fixtures.derive([house], [])
    (band,) = house["bands"]
    assert [radio[k] for k in fields] == [80, 23, 4]
    assert (band["width_mhz"], band["tx_power_dbm"], band["client_count_reported"]) == (
        80, 23, 4)


# Worked by hand from normalise: state is 1-16 of A-Z or "_"; a setting is
# a number or 1-16 letters and digits; power modes are a fixed set.
@pytest.mark.parametrize("state, setting, mode, kept", [
    ("run", "bad!", "boost", (None, None, None)),
    ("RUN", "auto", "high", ("RUN", "auto", "high")),
    ("RUN_1", "a" * 17, "Auto", (None, None, None)),
    (7, 36, True, (None, None, None)),
])
def test_generator_radio_words_follow_the_module(state, setting, mode, kept):
    radio = make_fixtures.radio("5GHz", 36, 80, 10, 1.0)
    radio.update(state=state, channel_setting=setting, tx_power_mode=mode)
    house = make_fixtures.ap(1, "A", "U6LR", [radio])
    make_fixtures.derive([house], [])
    (band,) = house["bands"]
    assert (radio["state"], radio["channel_setting"], radio["tx_power_mode"]) == kept
    assert (band["state"], band["channel_setting"], band["tx_power_mode"]) == kept


def test_generator_online_must_be_true():
    # Only a literal True is online, so 1 leaves two usable APs, too few
    # peers for anyone: every ratio is null.
    house = [make_fixtures.ap(n, f"AP {n}", "U6LR", []) for n in range(1, 4)]
    for ap, uptime, online in zip(house, [10, 20, 30], [1, True, True]):
        ap.update(uptime_s=uptime, online=online)
    make_fixtures.derive(house, [])
    assert [ap["online"] for ap in house] == [False, True, True]
    assert [ap["uptime_ratio_to_peers"] for ap in house] == [None, None, None]


def _small_house():
    radio = make_fixtures.radio("5GHz", 36, 80, 10, 1.0)
    house = make_fixtures.ap(1, "A", "U6LR", [radio])
    guest = make_fixtures.client(1, "Phone", "Acme", "home-example", house, "5GHz", "ax",
                                 -60, 400.0, 400.0, 90, 2.0)
    return house, guest


def _snap(aps, clients):
    return make_fixtures.snapshot("snapshot_x", "2026-11-06T15:00:00Z", None, aps, clients)


@pytest.mark.parametrize("change", [
    {"ap_id": "00:00:5E:00:53:01"},  # the module lowercases; fixtures write it lowercase
    {"ap_id": "00:00:5e:00:53:7f"},  # an AP the snapshot doesn't have
    {"id": "bad"},  # the module drops the client; fixtures never need one
])
def test_generator_refuses_clients_it_does_not_model(change):
    house, guest = _small_house()
    guest.update(change)
    with pytest.raises(ValueError):
        make_fixtures.derive([house], [guest])


def test_generator_refuses_aps_it_does_not_model():
    # A repeated AP id: the module refuses the saved snapshot outright.
    house = [make_fixtures.ap(n, f"AP {n}", "U6LR", []) for n in (1, 1, 2)]
    with pytest.raises(ValueError):
        make_fixtures.derive(house, [])
    # Two radios on one band: a client record can't say which one served it.
    radios = [make_fixtures.radio("5GHz", 36, 80, 10, 1.0) for _ in range(2)]
    with pytest.raises(ValueError):
        make_fixtures.derive([make_fixtures.ap(1, "A", "U6LR", radios)], [])


def test_generator_checks_a_boolean_client_channel():
    # The module keeps no channel for True, so it can't match radio 1.
    radio = make_fixtures.radio("2.4GHz", 1, 20, 10, 1.0)
    house = make_fixtures.ap(1, "A", "U6LR", [radio])
    guest = make_fixtures.client(1, "Phone", "Acme", "home-example", house, "2.4GHz", "ax",
                                 -60, 100.0, 100.0, 90, 2.0)
    guest["channel"] = True
    with pytest.raises(AssertionError):
        _snap([house], [guest])
    assert guest["channel"] is None


def test_generator_no_ap_vendor_is_never_empty():
    device = make_fixtures.no_ap_client(1, "Printer", "", None, False)
    assert device["vendor"] == "unknown"


def test_generator_cleans_inputs_before_checking_them():
    # A client on an unrecognised band and no channel lands on "unknown":
    # one band record with the client and no radio.
    house, guest = _small_house()
    guest.update(band="other", channel=None)
    snap = _snap([house], [guest])
    (ap,) = snap["aps"]
    assert [(b["band"], b["radio_count"], b["client_count"]) for b in ap["bands"]] == [
        ("5GHz", 1, 0), ("unknown", 0, 1)]
    # online=1 is offline, so the AP's client count is null, not 0.
    house, _ = _small_house()
    house["online"] = 1
    (ap,) = _snap([house], [])["aps"]
    assert (ap["online"], ap["client_count"]) == (False, None)


def test_generator_checks_client_channels_against_the_derived_channel():
    # The radio's channel falls back to its setting (40) once it has no
    # report, so a client built on 36 no longer matches it.
    house, guest = _small_house()
    house["radios"][0].update(channel_reported=None, channel_setting="40")
    with pytest.raises(AssertionError):
        _snap([house], [guest])


def test_generator_maps_an_unknown_band():
    radio = make_fixtures.radio("5GHz", 36, 80, 10, 1.0)
    radio["band"] = "other"
    house = make_fixtures.ap(1, "A", "U6LR", [radio])
    make_fixtures.derive([house], [])
    assert radio["band"] == "unknown"
    assert [(b["band"], b["radio_count"]) for b in house["bands"]] == [("unknown", 1)]


@pytest.mark.parametrize("uptimes, ratios", [
    # 1/40 = 0.025 exactly, which rounds half to even: 0.02, not 0.03. The
    # others' peers are [1, 40], median 20.5: 40/20.5 = 1.951... -> 1.95.
    ([1.0, 40, 40], [0.02, 1.95, 1.95]),
    # 1.5 s is not a whole uptime, so that AP has no ratio and is no peer.
    ([1.5, 10, 20, 30], [None, 0.4, 1.0, 2.0]),
    ([-1, 10, 20], [None, None, None]),
    ([10, 20, 30, -1], [0.4, 1.0, 2.0, None]),
    ([0, 0, 0], [None, None, None]),
    ([10, 20], [None, None]),
])
def test_generator_follows_the_uptime_rules(uptimes, ratios):
    house = [make_fixtures.ap(n, f"AP {n}", "U6LR", []) for n in range(1, len(uptimes) + 1)]
    for ap, uptime in zip(house, uptimes):
        ap["uptime_s"] = uptime
    make_fixtures.derive(house, [])
    assert [ap["uptime_ratio_to_peers"] for ap in house] == ratios


def test_edge_fixture_has_null_uptime_ratios():
    unifi = json.loads((FIXTURES / "edge.json").read_text(encoding="utf-8"))["unifi_wifi"]
    for snap in (unifi["latest"], unifi["previous"]):
        assert {ap["uptime_ratio_to_peers"] is None for ap in snap["aps"]} == {True}
    typical = json.loads((FIXTURES / "typical.json").read_text(encoding="utf-8"))
    assert all(ap["uptime_ratio_to_peers"] is not None
               for ap in typical["unifi_wifi"]["latest"]["aps"])


def test_fixtures_are_up_to_date_with_their_generator():
    for name, text in make_fixtures.render_all().items():
        committed = (FIXTURES / f"{name}.json").read_text(encoding="utf-8")
        assert committed == text, f"run scripts/make_dashboard_fixtures.py ({name} is stale)"


def test_typical_fixture_tells_the_reference_story():
    view = json.loads((FIXTURES / "typical.json").read_text(encoding="utf-8"))
    by_name = {
        which: {c["name"]: c for c in view["unifi_wifi"][which]["clients"]}
        for which in ("previous", "latest")
    }
    for speaker in ("Kitchen Speaker", "Living Room Speaker", "Bedroom Speaker"):
        assert by_name["previous"][speaker]["band"] == "2.4GHz"
        assert by_name["latest"][speaker]["band"] == "5GHz"
        assert by_name["latest"][speaker]["ssid"] == "iot-example"
    assert by_name["latest"]["Patio Speaker"]["signal_dbm"] <= -75
    assert by_name["previous"]["Patio Speaker"]["signal_dbm"] <= -75
    assert by_name["latest"]["Den Speaker"]["band"] == "2.4GHz"


@pytest.fixture
def server(tmp_path):
    (tmp_path / "index.html").write_text("<p>hello</p>")
    (tmp_path / ".secret").write_text("nope")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / ".hidden").write_text("nope")
    handler = partial(dev_dashboard.Handler, directory=str(tmp_path))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(
        target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def live_web(tmp_path_factory):
    """A static tree for the real server: an index, a dotfile, a
    subdir, and a DESIGN.md that must never serve."""
    root = tmp_path_factory.mktemp("live-web")
    (root / "index.html").write_text("<p>hello</p>", encoding="utf-8")
    (root / ".secret").write_text("nope", encoding="utf-8")
    (root / "DESIGN.md").write_text("design notes", encoding="utf-8")
    (root / "sub").mkdir()
    (root / "sub" / ".hidden").write_text("nope", encoding="utf-8")
    return root


@pytest.fixture
def live(tmp_path_factory, live_web):
    """The REAL dashboard server over two saved snapshots."""
    home = tmp_path_factory.mktemp("live-home")
    seed.seed_snapshots(home, count=2, start=START)
    server, _thread, url = seed.start_server(
        home, web_directory=live_web
    )
    yield url
    seed.stop_server(server)


@pytest.fixture(params=["dev", "live"])
def either(request):
    """Each security probe runs against the dev server and the real one.

    Resolved lazily so a case only starts the server it probes.
    """
    return request.getfixturevalue(
        "server" if request.param == "dev" else "live"
    )


@pytest.fixture(autouse=True)
def _clear_dashboard_cache():
    clear_cache()
    yield
    clear_cache()


def get(url, method="GET"):
    req = urllib.request.Request(url, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def test_every_documented_state_has_a_fixture():
    states = {
        name: json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
        for name in make_fixtures.FIXTURES
    }
    assert states["empty"]["modules"][0]["status"] == "never"
    assert states["empty"]["unifi_wifi"] is None
    assert states["error"]["modules"][0]["status"] == "error"
    assert states["error"]["unifi_wifi"]["latest"] is not None
    assert states["failed"]["modules"][0]["status"] == "error"
    assert states["failed"]["unifi_wifi"] is None
    assert states["hostile"]["unifi_wifi"]["previous"] is not None
    assert len(states["large"]["unifi_wifi"]["latest"]["clients"]) == 600
    assert states["typical"]["unifi_wifi"]["snapshots"]["total"] > 50
    edge = states["edge"]["unifi_wifi"]
    for snap in (edge["latest"], edge["previous"]):
        assert any(c["band"] == "unknown" for c in snap["clients"])
        assert any(c["signal_dbm"] is None for c in snap["clients"])
        assert any(c["ap_id"] is None for c in snap["clients"])
        assert any(a["name"] is None for a in snap["aps"])
        assert any(r["client_count"] is None for a in snap["aps"] for r in a["radios"])
        assert len(snap["no_ap_clients"]) == 2
        assert snap["summary"]["no_ap_client_count"] == 2
    typical = states["typical"]["unifi_wifi"]["latest"]
    assert len(typical["no_ap_clients"]) == 1
    assert typical["summary"]["no_ap_client_count"] == 1
    with pytest.raises(AssertionError):
        check_controller_counts(edge["latest"], {a["id"]: a for a in edge["latest"]["aps"]})
    offline = [a for a in states["large"]["unifi_wifi"]["latest"]["aps"] if not a["online"]]
    assert offline and all(
        r["channel_utilization_pct"] is None for a in offline for r in a["radios"]
    )


def test_dev_server_serves_fixtures_and_static_files(server):
    status, headers, body = get(server + "/api/dashboard?fixture=empty")
    assert status == 200
    assert headers["Content-Type"].startswith("application/json")
    check_view(json.loads(body))
    status, headers, body = get(server + "/")
    assert status == 200 and b"hello" in body
    assert "script-src 'self'" in headers["Content-Security-Policy"]


@pytest.mark.parametrize("fixture", ["nope", "../typical", "TYPICAL", "%2e%2e%2ftypical"])
def test_dev_server_rejects_unknown_fixtures(server, fixture):
    assert get(server + "/api/dashboard?fixture=" + fixture)[0] == 404


@pytest.mark.parametrize(
    "method", ["POST", "PUT", "DELETE", "PATCH", "OPTIONS", "TRACE", "PROPFIND"]
)
def test_servers_are_read_only(either, method):
    assert get(either + "/api/dashboard", method=method)[0] == 405


def test_servers_answer_head_for_the_api(either):
    status, headers, body = get(either + "/api/dashboard", method="HEAD")
    assert status == 200 and body == b""
    assert int(headers["Content-Length"]) > 0


def test_servers_send_the_documented_csp(either):
    csp = get(either + "/")[1]["Content-Security-Policy"]
    assert csp == dev_dashboard.CSP, "the real server must send the same CSP"
    for directive in ("script-src 'self'", "form-action 'none'", "frame-ancestors 'none'",
                      "require-trusted-types-for 'script'"):
        assert directive in csp
    doc = (ROOT / "docs" / "DASHBOARD.md").read_text(encoding="utf-8")
    assert " ".join(doc.split()).count(csp) == 1, "DASHBOARD.md §5 must quote the same CSP"


@pytest.mark.parametrize("host", ["evil.example", "evil.example:8080", "127.0.0.1.evil.example"])
def test_servers_refuse_foreign_host_headers(either, host):
    import http.client

    hostport = either.removeprefix("http://")
    conn = http.client.HTTPConnection(hostport, timeout=5)
    conn.putrequest("GET", "/api/dashboard", skip_host=True)
    conn.putheader("Host", host)
    conn.endheaders()
    assert conn.getresponse().status == 421
    conn.close()


@pytest.mark.parametrize("path", ["/sub/", "/.secret", "/%2esecret", "/sub/.hidden", "/DESIGN.md"])
def test_servers_hide_listings_and_dotfiles(either, path):
    assert get(either + path)[0] == 404


# --- the real server over saved snapshots -------------------------------------


@contextlib.contextmanager
def live_server(home, web=None):
    """Start the REAL dashboard server over ``home``; yield its base URL."""
    server, _thread, url = seed.start_server(home, web_directory=web)
    try:
        yield url
    finally:
        seed.stop_server(server)


def fetch_view(url):
    status, headers, body = get(url + "/api/dashboard")
    assert status == 200
    assert headers["Content-Type"] == "application/json; charset=utf-8"
    return json.loads(body)


@pytest.mark.parametrize("path", ["/%2e%2e/", "/..%2f", "/web/../pyproject.toml"])
def test_live_rejects_encoded_traversal(live, path):
    assert get(live + path)[0] == 404


def test_live_error_responses_carry_security_headers(live):
    marker = "MARKER-never-echo-12345"
    wanted = ("Cache-Control", "X-Content-Type-Options",
              "Content-Security-Policy", "Referrer-Policy")
    for probe in (f"/{marker}", "/api/dashboard", "/"):
        status, headers, body = get(live + probe, method="POST")
        assert status == 405
        for name in wanted:
            assert name in headers, (probe, name)
        assert marker.encode() not in body
    status, headers, body = get(live + f"/{marker}")
    assert status == 404
    for name in wanted:
        assert name in headers, name
    assert marker.encode() not in body
    assert body == b"not found"
    import http.client

    hostport = live.removeprefix("http://")
    conn = http.client.HTTPConnection(hostport, timeout=5)
    conn.putrequest("GET", "/api/dashboard", skip_host=True)
    conn.putheader("Host", "evil.example")
    conn.endheaders()
    resp = conn.getresponse()
    assert resp.status == 421
    lowered = {key.lower(): value for key, value in resp.getheaders()}
    assert lowered.get("cache-control") == "no-store"
    assert "content-security-policy" in lowered
    assert b"evil.example" not in resp.read()
    conn.close()


def test_live_unavailable_store_is_503_with_headers(tmp_path, live_web):
    home = tmp_path
    seed.write_test_config(home, server_port=1)
    root = home / ".local" / "share" / "housesitter"
    root.mkdir(parents=True)
    target = home / "elsewhere"
    target.mkdir()
    root.rename(home / ".local" / "share" / "housesitter-real")
    os.symlink(target, root)
    try:
        with live_server(home, web=live_web) as url:
            status, headers, body = get(url + "/api/dashboard")
    finally:
        os.unlink(root)
    assert status == 503
    assert json.loads(body) == {"error": "dashboard data unavailable"}
    for name in ("Cache-Control", "X-Content-Type-Options",
                 "Content-Security-Policy", "Referrer-Policy"):
        assert name in headers, name
