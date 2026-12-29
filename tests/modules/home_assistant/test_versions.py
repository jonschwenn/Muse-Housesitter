"""End-to-end tests for ``home_assistant.versions`` and its ``get`` reads.

Driven through the public commands (``run_case`` / ``SavedHome``
from test_module) against spec section 9, asserting full normalised
output. Each section-9 rule has a case that fails if that rule alone
is broken differently.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from test_module import (
    TOKEN,
    HomeAssistant,
    SavedHome,
    _config_body,
    _routes,
    _row,
    assert_error,
    assert_no_token,
    data_dir_files,
    envelope,
    request_targets,
    run_case,
    saved_files,
)

from housesitter import sdk

VERSIONS = "housesitter.home_assistant.versions"
GET = "housesitter.home_assistant.get"
CORE = {"title": "Home Assistant Core", "version": "2026.1.0", "count": 1}
MISSING = object()
FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "home_assistant"


def urow(entity_id, title=MISSING, version=MISSING, friendly="Demo Update",
         attributes=MISSING):
    """An update row; title/version omitted when left as MISSING."""
    if attributes is MISSING:
        attributes = {"friendly_name": friendly}
        if title is not MISSING:
            attributes["title"] = title
        if version is not MISSING:
            attributes["installed_version"] = version
    return _row(entity_id, "off", friendly, attributes=attributes)


def arow(entity_id, friendly=MISSING, attributes=MISSING, domain_attrs=None):
    """A device_tracker/media_player row."""
    if attributes is MISSING:
        attributes = {}
        if friendly is not MISSING:
            attributes["friendly_name"] = friendly
        if domain_attrs:
            attributes.update(domain_attrs)
    return _row(entity_id, "home", None, attributes=attributes)


def run_versions(tmp_path, rows, config_obj=None, **kw):
    cfg = _config_body() if config_obj is None else config_obj
    return run_case(tmp_path, _routes(config_obj=cfg, states_obj=rows),
                    full_name=VERSIONS, **kw)


def vdata(rows_out, signs, not_listed):
    return {
        "versions": rows_out,
        "apple_signs": signs,
        "summary": {"update_entities_not_listed": not_listed},
    }


def core_only(version="2026.1.0"):
    return vdata(
        [{"title": "Home Assistant Core", "version": version, "count": 1}],
        [], 0)


def saved_versions_home(tmp_path, rows, config_obj=None):
    cfg = _config_body() if config_obj is None else config_obj
    home = SavedHome(tmp_path, _routes(config_obj=cfg, states_obj=rows))
    out = home.run(VERSIONS, {})
    assert out.exit_code == 0, out.envelope
    return home, out


# --- collection: typical, Core, grouping ------------------------------------


def test_versions_typical_exact_output_and_save(tmp_path):
    rows = [
        urow("update.home_assistant_supervisor_update",
             "Home Assistant Supervisor", "2026.01.0", "Supervisor",
             attributes={"friendly_name": "Supervisor",
                         "title": "Home Assistant Supervisor",
                         "installed_version": "2026.01.0",
                         "latest_version": "PLANTED-SECRET-latest-1",
                         "release_summary": "PLANTED-SECRET-notes-1"}),
        urow("update.esphome_update", "ESPHome", "2026.2.0"),
        urow("update.esphome_mirror_update", "ESPHome", "2026.2.0"),
        urow("update.home_assistant_operating_system_update",
             "Home Assistant Operating System", "16.2"),
        urow("update.demo_core_update", "Home Assistant Core", "9.9.9"),
        urow("update.demo_untitled_update"),
        urow("update.demo_no_version_update", "Demo No Version"),
        _row("sensor.demo_room", "21.5", "Demo Room"),
        _row("light.demo_lamp", "on", "Demo Lamp"),
    ]
    outcome, info = run_case(
        tmp_path, _routes(config_obj=_config_body(components=["sensor"]),
                          states_obj=rows),
        full_name=VERSIONS)
    assert outcome.exit_code == 0, outcome.envelope
    expected = vdata([
        {"title": "ESPHome", "version": "2026.2.0", "count": 2},
        CORE,
        {"title": "Home Assistant Operating System",
         "version": "16.2", "count": 1},
        {"title": "Home Assistant Supervisor",
         "version": "2026.01.0", "count": 1},
    ], [], 2)
    assert outcome.envelope["data"] == expected
    assert outcome.envelope["source"] == {}
    assert outcome.envelope["schema"] == "housesitter.home_assistant.versions/1"
    assert outcome.envelope["warnings"] == []
    assert outcome.envelope["saved"].startswith("versions_")
    assert info["saved_obj"]["data"] == expected
    assert info["saved_obj"]["source"] == {}
    assert request_targets(info) == [("GET", "/api/config"),
                                     ("GET", "/api/states")]
    for text in (envelope.serialize(outcome.envelope),
                 json.dumps(info["saved_obj"])):
        assert "PLANTED-SECRET-latest" not in text
        assert "PLANTED-SECRET-notes" not in text
        assert "update.esphome_update" not in text
        assert "sensor.demo_room" not in text
    assert_no_token(outcome, info)


@pytest.mark.parametrize("version,cleaned", [
    (MISSING, None), (None, None), (42, None), (True, None), (1.5, None),
    ("", None), (" \u200b ", None), (TOKEN, None),
    ("v" * 100, "v" * 64), (" 2026.1.0 ", "2026.1.0"),
    ("2026\u200b.1\u202e", "2026.1"), ("9" * 63 + " " + "8" * 10, "9" * 63),
])
def test_versions_core_row_unusable_version_is_null(tmp_path, version, cleaned):
    cfg = _config_body()
    if version is MISSING:
        del cfg["version"]
    else:
        cfg["version"] = version
    outcome, info = run_case(
        tmp_path, _routes(config_obj=cfg, states_obj=[]), full_name=VERSIONS)
    assert outcome.exit_code == 0, outcome.envelope
    assert outcome.envelope["data"] == core_only(cleaned)
    assert_no_token(outcome, info)


def test_versions_grouping_sorting_and_counts(tmp_path):
    rows = [
        urow("update.a_one", "banana", "2.0"),
        urow("update.a_two", "banana", "10.0"),
        urow("update.a_three", "banana", "2.0"),
        urow("update.b_one", "Apple", "1.0"),
        urow("update.c_one", "10 Demo", "1.0"),
        urow("update.d_one", "Demo\u200b App", "3.0"),
        urow("update.d_two", "Demo App", "3.0"),
        urow("update.e_one", "X" * 70, "4.0"),
        urow("update.e_two", "X" * 64 + "Y" * 6, "4.0"),
    ]
    outcome, _info = run_versions(tmp_path, rows)
    assert outcome.exit_code == 0, outcome.envelope
    assert outcome.envelope["data"] == vdata([
        {"title": "10 Demo", "version": "1.0", "count": 1},
        {"title": "Apple", "version": "1.0", "count": 1},
        {"title": "Demo App", "version": "3.0", "count": 2},
        CORE,
        {"title": "X" * 64, "version": "4.0", "count": 2},
        {"title": "banana", "version": "10.0", "count": 1},
        {"title": "banana", "version": "2.0", "count": 2},
    ], [], 0)


def test_versions_cap_trims_again_and_overlong(tmp_path):
    rows = [
        urow("update.long_one", "A" * 63 + " " + "B" * 10, "1" * 63 + " " + "2" * 10),
        # Groups with the row above only if the trim comes first.
        urow("update.long_same", "A" * 63, "1" * 63),
        urow("update.long_two", "T" * 5000, "V" * 5000),
    ]
    outcome, _info = run_versions(tmp_path, rows)
    assert outcome.exit_code == 0, outcome.envelope
    assert outcome.envelope["data"] == vdata([
        {"title": "A" * 63, "version": "1" * 63, "count": 2},
        CORE,
        {"title": "T" * 64, "version": "V" * 64, "count": 1},
    ], [], 0)


@pytest.mark.parametrize("title,version", [
    (MISSING, "1.0"), ("Demo", MISSING), (MISSING, MISSING),
    ("", "1.0"), (" \u200b ", "1.0"), ("Demo", ""),
    (42, "1.0"), ("Demo", 42), (True, "1.0"), ("Demo", 1.5),
    (["Demo"], "1.0"), ({"x": 1}, "1.0"), ("Demo", [1]),
    (float("inf"), "1.0"), ("Demo", float("nan")),
    (10 ** 40, "1.0"), ("Demo", 10 ** 40),
    (TOKEN, "1.0"), ("Demo", TOKEN),
    ("pre " + TOKEN + " post", "1.0"),
    (TOKEN[:10] + "\u200b" + TOKEN[10:], "1.0"),
    ("Demo", "v\u0007" + TOKEN),
])
def test_versions_unusable_title_or_version_left_out(tmp_path, title, version):
    outcome, info = run_versions(
        tmp_path, [urow("update.demo_one", title, version)])
    assert outcome.exit_code == 0, outcome.envelope
    assert outcome.envelope["data"] == vdata([CORE], [], 1)
    assert outcome.envelope["warnings"] == []
    assert_no_token(outcome, info)


@pytest.mark.parametrize("attributes", [None, "junk", 42, [], True])
def test_versions_update_without_usable_attributes_left_out(tmp_path, attributes):
    outcome, _info = run_versions(
        tmp_path, [urow("update.demo_one", attributes=attributes)])
    assert outcome.exit_code == 0, outcome.envelope
    assert outcome.envelope["data"] == vdata([CORE], [], 1)
    assert outcome.envelope["warnings"] == []


def test_versions_core_titled_entity_dropped_not_counted(tmp_path):
    rows = [
        urow("update.fake_core", "Home Assistant Core", "9.9.9"),
        urow("update.fake_core_cleaned", "Home Assistant \u200bCore", "8.8.8"),
        urow("update.lower_core", "home assistant core", "7.7.7"),
        urow("update.core_no_version", "Home Assistant Core"),
    ]
    outcome, _info = run_versions(tmp_path, rows)
    assert outcome.exit_code == 0, outcome.envelope
    assert outcome.envelope["data"] == vdata([
        CORE,
        {"title": "home assistant core", "version": "7.7.7", "count": 1},
    ], [], 0)


# --- collection: row validity, duplicates, domains, warnings ----------------


@pytest.mark.parametrize("bad_row", [
    "junk", 42, None, ["update.demo_one"],
    {"state": "off"},
    {"entity_id": "Update.Demo_One", "state": "off", "attributes": {}},
    {"entity_id": "update.demo one", "state": "off", "attributes": {}},
    {"entity_id": "update.de\u200bmo", "state": "off", "attributes": {}},
    {"entity_id": "update." + "x" * 130, "state": "off", "attributes": {}},
    {"entity_id": 42, "state": "off", "attributes": {}},
    {"entity_id": "up" + TOKEN + "date.demo", "state": "off",
     "attributes": {}},
])
def test_versions_invalid_rows_counted_not_left_out(tmp_path, bad_row):
    outcome, _info = run_versions(tmp_path, [bad_row])
    assert outcome.exit_code == 0, outcome.envelope
    assert outcome.envelope["data"] == core_only()
    assert outcome.envelope["warnings"] == ["invalid state rows skipped: 1"]


def test_versions_first_valid_row_wins_even_when_unusable(tmp_path):
    rows = [
        urow("update.demo_one"),
        urow("update.demo_one", "Demo App", "1.0"),
        arow("device_tracker.demo_phone", "Calm Phone"),
        arow("device_tracker.demo_phone", "My iPhone"),
    ]
    outcome, _info = run_versions(tmp_path, rows)
    assert outcome.exit_code == 0, outcome.envelope
    assert outcome.envelope["data"] == vdata([CORE], [], 1)
    assert outcome.envelope["warnings"] == [
        "repeated state rows skipped: 2"]


def test_versions_valid_rows_outside_scope_skipped_silently(tmp_path):
    rows = [
        _row("sensor.demo_iphone", "21", "My iPhone"),
        _row("binary_sensor.demo_door", "off", "iPad Dock"),
        _row("mobile_app.demo_iphone", "home", "My iPhone"),
        urow("update.demo_app", "Demo App", "1.0", friendly="My iPhone"),
    ]
    outcome, _info = run_versions(tmp_path, rows)
    assert outcome.exit_code == 0, outcome.envelope
    assert outcome.envelope["data"] == vdata([
        {"title": "Demo App", "version": "1.0", "count": 1}, CORE], [], 0)
    assert outcome.envelope["warnings"] == []


def test_versions_reads_outside_configured_domains(tmp_path):
    rows = [
        urow("update.demo_app", "Demo App", "1.0"),
        arow("device_tracker.demo_iphone", "Demo Phone"),
        _row("sensor.demo_room", "21", "Room"),
    ]
    for domains in (None, "sensor", "binary_sensor", "sensor,update"):
        kw = {} if domains is None else {"config": {"domains": domains}}
        outcome, _info = run_versions(tmp_path, rows, **kw)
        assert outcome.exit_code == 0, outcome.envelope
        assert outcome.envelope["data"] == vdata([
            {"title": "Demo App", "version": "1.0", "count": 1}, CORE],
            ["device_name"], 0)


@pytest.mark.parametrize("domains", ["", "sensor,,light", "Sensor",
                                     "sensor,sensor", "bad domain",
                                     "a" * 65, 42])
def test_versions_invalid_domains_config_invalid(tmp_path, domains):
    outcome, info = run_versions(
        tmp_path, [], config={"domains": domains})
    assert_error(outcome, "config_invalid")
    assert info["requests"] == []


@pytest.mark.parametrize("extra", [{}, {"allow_http": True}],
                         ids=["missing", "true"])
@pytest.mark.parametrize("base_url, port", [
    ("http://192.0.2.1", 80),
    ("http://192.0.2.1:8123", 8123),
])
def test_versions_over_http_no_plain_http_warning(
        tmp_path, extra, base_url, port):
    rows = ["junk", urow("update.demo_app", "Demo App", "1.0"),
            urow("update.demo_app", "Demo App", "1.0")]
    outcome, info = run_versions(
        tmp_path, rows, config={"base_url": base_url, **extra})
    assert outcome.exit_code == 0, outcome.envelope
    assert outcome.envelope["warnings"] == [
        "invalid state rows skipped: 1",
        "repeated state rows skipped: 1"]
    assert info["saved_obj"]["warnings"] == outcome.envelope["warnings"]
    assert info["factory_calls"] == [
        {"scheme": "http", "host": "192.0.2.1", "port": port}]


# --- Apple signs -------------------------------------------------------------


@pytest.mark.parametrize("components,signs", [
    (["apple_tv"], ["integration"]), (["icloud"], ["integration"]),
    ([42, None, "icloud"], ["integration"]),
    (["sensor", "apple_tv", "update"], ["integration"]),
    (["APPLE_TV"], []), (["apple_tv "], []), ([" apple_tv"], []),
    (["appletv"], []), (["mobile_app"], []), ([["apple_tv"]], []), ([], []),
    ("apple_tv", []), ({"apple_tv": True}, []), (42, []), (None, []),
    (True, []),
])
def test_versions_integration_sign_components(tmp_path, components, signs):
    cfg = _config_body()
    if components is None:
        cfg.pop("components", None)
    else:
        cfg["components"] = components
    outcome, _info = run_case(
        tmp_path, _routes(config_obj=cfg, states_obj=[]), full_name=VERSIONS)
    assert outcome.exit_code == 0, outcome.envelope
    assert outcome.envelope["data"]["apple_signs"] == signs


@pytest.mark.parametrize("name", [
    "My iPhone", "iPad", "an iPod touch", "iMac", "MacBook",
    "MacBookPro", "MacBookAir", "HomePod", "AppleTV", "Apple TV",
    "Apple-TV", "Apple_TV", "Apple Watch", "Apple-Watch",
    "Apple_Watch", "IPHONE", "Demo-iPhone15", "my_iphone_2",
    "\u00e9iPhone", "iPhone\u00e9", "apple  tv", "apple\twatch",
    "i\u200bPhone", "x" * 300 + " iPhone",
])
def test_versions_device_name_words_match(tmp_path, name):
    outcome, _info = run_versions(
        tmp_path, [arow("device_tracker.demo_thing", name)])
    assert outcome.exit_code == 0, outcome.envelope
    assert outcome.envelope["data"]["apple_signs"] == ["device_name"]


@pytest.mark.parametrize("name", [
    "ipaddress", "xiphone", "iphonex", "macbookpros", "imacs",
    "preHomePod", "homepods", "appletvs", "apple watches",
    "Demo Phone", "iPhone\u0007x", "", "  ", 42, None, ["iPhone"], {"x": "iPhone"},
])
def test_versions_device_name_near_misses_do_not_match(tmp_path, name):
    outcome, _info = run_versions(
        tmp_path, [arow("media_player.demo_thing", name)])
    assert outcome.exit_code == 0, outcome.envelope
    assert outcome.envelope["data"]["apple_signs"] == []


@pytest.mark.parametrize("entity_id", [
    "device_tracker.demo_iphone", "device_tracker.apple_tv_player",
    "media_player.my_macbookpro", "media_player.homepod_mini",
])
def test_versions_device_name_in_entity_id(tmp_path, entity_id):
    outcome, _info = run_versions(
        tmp_path, [arow(entity_id, attributes={"friendly_name": "Plain"})])
    assert outcome.exit_code == 0, outcome.envelope
    assert outcome.envelope["data"]["apple_signs"] == ["device_name"]


def test_versions_apple_token_names_skipped_but_id_still_checked(tmp_path):
    rows = [
        arow("device_tracker.demo_thing", f"{TOKEN} iPhone"),
        arow("device_tracker.other_thing",
             TOKEN[:10] + "\u200b" + TOKEN[10:] + " iPhone"),
    ]
    outcome, _info = run_versions(tmp_path, rows)
    assert outcome.envelope["data"]["apple_signs"] == []
    rows.append(arow("device_tracker.demo_iphone", TOKEN))
    outcome, _info = run_versions(tmp_path, rows)
    assert outcome.envelope["data"]["apple_signs"] == ["device_name"]


def test_versions_apple_signs_ordered_and_deduplicated(tmp_path):
    rows = [
        arow("device_tracker.demo_phone", "My iPhone"),
        arow("media_player.demo_tv", "Apple TV"),
    ]
    outcome, _info = run_versions(
        tmp_path, rows, config_obj=_config_body(components=["icloud"]))
    assert outcome.exit_code == 0, outcome.envelope
    assert outcome.envelope["data"]["apple_signs"] == [
        "integration", "device_name"]


def test_versions_unusable_attributes_entity_id_still_checked(tmp_path):
    rows = [
        {"entity_id": "media_player.demo_homepod", "state": "idle",
         "attributes": "junk"},
        {"entity_id": "device_tracker.demo_thing", "state": "home"},
    ]
    outcome, _info = run_versions(tmp_path, rows)
    assert outcome.exit_code == 0, outcome.envelope
    assert outcome.envelope["data"] == vdata([CORE], ["device_name"], 0)
    assert outcome.envelope["warnings"] == []


# --- privacy, declarations, paths -------------------------------------------


def test_versions_privacy_plants_never_leak(tmp_path):
    mac = "02:00:00:aa:bb:cc"
    ip = "192.0.2.44"
    planted = [mac, ip, "secret-hostname-example", "device_tracker.demo_iphone",
               "update.demo_app", "media_player.demo_tv", TOKEN]
    rows = [
        urow("update.demo_app", "Demo App", "1.0",
             friendly=f"Phone {mac} {ip} secret-hostname-example",
             attributes={"friendly_name": f"Phone {mac}",
                         "title": "Demo App", "installed_version": "1.0",
                         "latest_version": mac, "release_notes": ip,
                         "entity_picture": TOKEN}),
        arow("device_tracker.demo_iphone", f"{mac} {ip} iPhone"),
        arow("media_player.demo_tv", f"TV {ip}", attributes={
            "friendly_name": f"TV {ip}", "entity_id": "media_player.x",
            "source": mac}),
        _row("sensor.demo_room", "21", f"Room {mac} {ip}"),
    ]
    cfg = _config_body(components=["icloud"], location_name=mac,
                       internal_url=f"https://{ip}/?x={TOKEN}")
    outcome, info = run_case(
        tmp_path, _routes(config_obj=cfg, states_obj=rows),
        full_name=VERSIONS)
    assert outcome.exit_code == 0, outcome.envelope
    haystack = "\n".join([
        envelope.serialize(outcome.envelope), info["log_stream"],
        "\n".join(info["log_records"]), data_dir_files(info)])
    for secret in planted:
        if secret == "device_tracker.demo_iphone":
            continue  # appears only if some other field copied it; see below
        assert secret not in haystack, secret
    assert "device_tracker.demo_iphone" not in haystack
    assert outcome.envelope["data"]["apple_signs"] == [
        "integration", "device_name"]
    assert_no_token(outcome, info)


def test_versions_custom_title_with_address_is_returned(tmp_path):
    title = "Demo 02:00:00:aa:bb:cc 192.0.2.44"
    outcome, info = run_versions(
        tmp_path, [urow("update.demo_app", title, "1.0")])
    assert outcome.exit_code == 0, outcome.envelope
    assert {"title": title, "version": "1.0", "count": 1} in (
        outcome.envelope["data"]["versions"])
    assert title in json.dumps(info["saved_obj"])


def test_versions_declaration_is_exact():
    by_name = {c.name: c for c in HomeAssistant.commands}
    cmd = by_name["versions"]
    assert cmd.handler == "versions"
    assert cmd.timeout_ms == 60_000
    assert cmd.collects is True
    assert cmd.schema_version == 1
    assert set(cmd.required) == set()
    assert set(cmd.optional) == set()
    from housesitter import sdk
    f = sdk.Field
    assert tuple(cmd.fields) == (
        f("data.summary", "object", nullable=False),
        f("data.summary.update_entities_not_listed", "integer",
          nullable=False),
        f("data.versions", "array", nullable=False),
        f("data.versions[].title", "string", nullable=False,
          untrusted=True, max_len=64),
        f("data.versions[].version", "string", untrusted=True, max_len=64),
        f("data.versions[].count", "integer", nullable=False),
        f("data.apple_signs", "array", nullable=False),
        f("data.apple_signs[]", "string", nullable=False),
    )
    assert "read-only" in cmd.description.lower()


def test_versions_any_param_rejected(tmp_path):
    outcome, info = run_versions(tmp_path, [], params={"label": "x"})
    assert_error(outcome, "bad_params")
    assert info["requests"] == []
    assert saved_files(info) == []


@pytest.mark.parametrize("routes_kw,code,expected_requests", [
    ({"config_status": 401}, "upstream_auth", 1),
    ({"config_status": 403}, "upstream_auth", 1),
    ({"states_status": 403}, "upstream_auth", 2),
    ({"config_status": 500}, "upstream_unexpected", 1),
    ({"states_status": 500}, "upstream_unexpected", 2),
    ({"config_status": 201}, "upstream_unexpected", 1),
    ({"config_body": b"not json"}, "upstream_unexpected", 1),
    ({"states_body": b"{broken"}, "upstream_unexpected", 2),
    ({"config_obj": []}, "upstream_unexpected", 1),
    ({"states_obj": {}}, "upstream_unexpected", 2),
])
def test_versions_upstream_failures(tmp_path, routes_kw, code,
                                     expected_requests):
    outcome, info = run_case(tmp_path, _routes(**routes_kw),
                             full_name=VERSIONS)
    assert_error(outcome, code)
    assert len(info["requests"]) == expected_requests
    assert saved_files(info) == []


def test_versions_drops_cookies_between_reads(tmp_path):
    routes = _routes(states_obj=[],
                     config_headers={"Set-Cookie": "demo=crumb"})
    outcome, info = run_case(tmp_path, routes, full_name=VERSIONS)
    assert outcome.exit_code == 0, outcome.envelope
    assert len(info["requests"]) == 2
    for request in info["requests"]:
        assert "cookie" not in {name.lower() for name in request.headers}


def test_versions_over_31mib_is_refused_directly():
    # Through the runner the 8 MiB body cap binds first, as for snapshot.
    rows = [urow(f"update.demo_{i}", f"{i:064d}", f"{i:064d}")
            for i in range(200_000)]

    class Response:
        status = 200

        def __init__(self, payload):
            self.json = lambda: payload

    class Session:
        def get(self, path, headers=None):
            return Response(_config_body() if path == "/api/config" else rows)

        def clear_auth(self):
            pass

        def close(self):
            pass

    class Ctx:
        config = {"base_url": "https://192.0.2.1:8123",
                  "token_secret": "ha_token", "tls": {},
                  "request_timeout_s": 15, "domains": "sensor"}

        def secret(self, name):
            return TOKEN

        def http(self, base_url, tls=None, timeout_s=None):
            return Session()

    with pytest.raises(sdk.CommandError) as caught:
        HomeAssistant().versions(Ctx(), {})
    assert caught.value.code == "upstream_unexpected"


@pytest.mark.parametrize("config,code,message", [
    ({"tls": {"insecure": True}}, "config_invalid",
     "TLS verification must not be disabled."),
    ({"base_url": "http://192.0.2.1:8123", "allow_http": False},
     "config_invalid",
     "This config only allows HTTPS. Use an HTTPS address, or remove "
     "allow_http to use plain HTTP."),
    ({"base_url": "http://192.0.2.1:8123",
      "tls": {"ca_file": "/nonexistent/ca.pem"}},
     "config_invalid", "TLS settings need an HTTPS address."),
    ({"base_url": "http://192.0.2.1:8123", "allow_http": True,
      "tls": {"server_hostname": ""}},
     "config_invalid", "TLS settings need an HTTPS address."),
    ({"base_url": "http://192.0.2.1:8123", "allow_http": True,
      "tls": {"fingerprint_sha256": "ab" * 32}},
     "config_invalid", "TLS settings need an HTTPS address."),
    ({"domains": "bad domain"}, "config_invalid",
     "The domains setting is not valid."),
])
def test_versions_preparation_refusals_before_requests(
        tmp_path, config, code, message):
    outcome, info = run_case(tmp_path, _routes(), full_name=VERSIONS,
                             config=config)
    assert_error(outcome, code)
    assert outcome.envelope["error"]["message"] == message
    assert info["requests"] == []
    assert info["factory_calls"] == []


def test_versions_http_false_and_insecure_refused_before_token(tmp_path):
    # No token file: allow_http false still wins over the token read,
    # TLS settings and bad domains; insecure wins over allow_http false.
    outcome, info = run_case(
        tmp_path, _routes(), full_name=VERSIONS, write_secret=False,
        config={"base_url": "http://192.0.2.1:8123", "allow_http": False,
                "tls": {"ca_file": "/nonexistent/ca.pem"},
                "domains": "bad domain"})
    assert_error(outcome, "config_invalid")
    assert outcome.envelope["error"]["message"] == (
        "This config only allows HTTPS. Use an HTTPS address, or remove "
        "allow_http to use plain HTTP.")
    assert info["requests"] == [] and info["factory_calls"] == []
    outcome, info = run_case(
        tmp_path, _routes(), full_name=VERSIONS, write_secret=False,
        config={"base_url": "http://192.0.2.1:8123", "allow_http": False,
                "tls": {"insecure": True}})
    assert_error(outcome, "config_invalid")
    assert outcome.envelope["error"]["message"] == (
        "TLS verification must not be disabled.")
    assert info["requests"] == [] and info["factory_calls"] == []


@pytest.mark.parametrize("extra", [{}, {"allow_http": True},
                                   {"allow_http": False}],
                         ids=["missing", "true", "false"])
def test_versions_https_with_any_allow_http_no_warning(tmp_path, extra):
    outcome, info = run_versions(tmp_path, [], config=dict(extra))
    assert outcome.exit_code == 0, outcome.envelope
    assert outcome.envelope["warnings"] == []
    assert info["saved_obj"]["warnings"] == []
    assert info["factory_calls"][0]["scheme"] == "https"


def test_snapshot_unchanged_by_versions_rows(tmp_path):
    rows = [
        _row("sensor.demo_room", "21.5", "Demo Room"),
        urow("update.demo_app", "Demo App", "1.0"),
        arow("device_tracker.demo_iphone", "My iPhone"),
        arow("media_player.demo_tv", "Apple TV"),
    ]
    outcome, _info = run_case(tmp_path, _routes(states_obj=rows))
    assert outcome.exit_code == 0, outcome.envelope
    assert [e["entity_id"] for e in outcome.envelope["data"]["entities"]] == [
        "sensor.demo_room"]
    assert outcome.envelope["data"]["summary"] == {"entities_total": 1}
    assert outcome.envelope["schema"] == (
        "housesitter.home_assistant.snapshot/1")


def test_versions_fixture_typical_exact(tmp_path):
    cfg = json.loads((FIXTURES / "typical_config.json").read_text())
    rows = json.loads((FIXTURES / "typical_states.json").read_text())
    outcome, _info = run_case(
        tmp_path, _routes(config_obj=cfg, states_obj=rows), full_name=VERSIONS)
    assert outcome.exit_code == 0, outcome.envelope
    assert outcome.envelope["data"] == vdata([
        {"title": "ESPHome", "version": "2026.2.0", "count": 1},
        CORE,
        {"title": "Home Assistant Operating System",
         "version": "16.2", "count": 1},
        {"title": "Home Assistant Supervisor",
         "version": "2026.01.0", "count": 1},
    ], ["integration", "device_name"], 2)
    assert outcome.envelope["warnings"] == []


def test_versions_fixture_hostile_exact(tmp_path):
    cfg = json.loads((FIXTURES / "hostile_config.json").read_text())
    rows = json.loads((FIXTURES / "hostile_states.json").read_text())
    outcome, info = run_case(
        tmp_path, _routes(config_obj=cfg, states_obj=rows),
        full_name=VERSIONS, token="PLANTED-SECRET-ha-token-1")
    assert outcome.exit_code == 0, outcome.envelope
    assert outcome.envelope["data"] == vdata([
        {"title": "Demo App", "version": "3.0", "count": 1},
        {"title": "Demo Dup", "version": "4.0", "count": 1},
        {"title": "Home Assistant Core", "version": "v" * 64, "count": 1},
        {"title": "L" * 64, "version": "2.0" + "x" * 61, "count": 1},
    ], ["device_name"], 5)
    assert outcome.envelope["warnings"] == [
        "invalid state rows skipped: 5",
        "repeated state rows skipped: 1"]
    assert_no_token(outcome, info, token="PLANTED-SECRET-ha-token-1")


# --- get: round trips, refusal order, filtering ------------------------------


def _versions_rows():
    return [
        urow("update.zeta_app", "Zeta", "1.0"),
        urow("update.alpha_app", "Alpha", "2.0"),
        urow("update.demo_untitled"),
        "junk",
    ]


def test_versions_get_round_trip_whole_and_sections(tmp_path):
    home, out = saved_versions_home(tmp_path, _versions_rows())
    try:
        saved_id = out.envelope["saved"]
        saved, _path = home.load_saved(saved_id)
        requests_after = home.request_count()
        full = home.run(GET, {"id": saved_id})
        assert full.exit_code == 0, full.envelope
        assert full.envelope["data"] == saved["data"]
        assert full.envelope["source"] == {}
        assert full.envelope.get("label") is None
        assert full.envelope["collected_at"] == saved["collected_at"]
        assert full.envelope["warnings"] == [
            "invalid state rows skipped: 1"]
        assert full.envelope["schema"] == "housesitter.home_assistant.get/1"
        rows = saved["data"]["versions"]
        for offset in (0, 1, 2, 3, 99):
            page = home.run(GET, {"id": saved_id, "section": "versions",
                                  "offset": offset})
            assert page.exit_code == 0, page.envelope
            assert page.envelope["data"] == {"versions": rows[offset:]}
            assert page.envelope["source"] == {}
            assert page.envelope["warnings"] == [
                "invalid state rows skipped: 1"]
        assert home.request_count() == requests_after
    finally:
        home.close()


def test_versions_get_refusal_order_and_kinds(tmp_path):
    home, out = saved_versions_home(tmp_path, _versions_rows())
    try:
        saved_id = out.envelope["saved"]
        for params in ({"id": saved_id, "offset": 1},
                       {"id": "nonsense", "offset": 1},
                       {"id": "versions_20260101T000000Z_abcd",
                        "offset": 2}):
            assert_error(home.run(GET, params), "bad_params")
        for section in ("entities", "samples"):
            for offset in (0, 3):
                assert_error(home.run(GET, {
                    "id": saved_id, "section": section, "offset": offset}),
                    "bad_params")
        for bad_id in ("nonsense", "", "versions", "version_x",
                       "versionsx_20260101T000000Z_abcd",
                       "VERSIONS_20260101T000000Z_abcd",
                       "versions_20260101T000000Z_abcd"):
            assert_error(home.run(GET, {"id": bad_id}), "not_found")
        # A snapshot id with the versions section is the wrong kind.
        snap = home.run("housesitter.home_assistant.snapshot", {})
        snap_id = snap.envelope["saved"]
        assert_error(home.run(GET, {
            "id": snap_id, "section": "versions"}), "bad_params")
    finally:
        home.close()


def _rewrite(saved, path):
    path.write_text(json.dumps(saved), encoding="utf-8")


def test_versions_get_damage_checked_before_section(tmp_path):
    home, out = saved_versions_home(tmp_path, _versions_rows())
    try:
        saved_id = out.envelope["saved"]
        saved, path = home.load_saved(saved_id)
        saved["data"]["versions"][0]["count"] = 0
        _rewrite(saved, path)
        assert_error(home.run(GET, {
            "id": saved_id, "section": "entities", "offset": 2}), "not_found")
        assert_error(home.run(GET, {"id": saved_id, "section": "versions"}),
                     "not_found")
    finally:
        home.close()


def test_versions_get_save_copied_under_snapshot_name(tmp_path):
    home, out = saved_versions_home(tmp_path, _versions_rows())
    try:
        saved_id = out.envelope["saved"]
        fake = "snapshot_" + saved_id[len("versions_"):]
        home.saved_path(saved_id).rename(home.saved_path(fake))
        assert_error(home.run(GET, {"id": fake}), "not_found")
    finally:
        home.close()


def test_versions_get_needs_no_token_domains_or_tls(tmp_path):
    home, out = saved_versions_home(tmp_path, _versions_rows())
    try:
        saved_id = out.envelope["saved"]
        requests_after = home.request_count()
        home.secret_path.unlink()
        home.rewrite_config(token_secret="missing_token",
                            domains="bad domain",
                            tls={"insecure": True})
        got = home.run(GET, {"id": saved_id})
        assert got.exit_code == 0, got.envelope
        assert got.envelope["data"]["summary"] == {
            "update_entities_not_listed": 1}
        assert home.request_count() == requests_after
    finally:
        home.close()


def test_versions_get_extra_keys_dropped_order_kept(tmp_path):
    home, out = saved_versions_home(tmp_path, _versions_rows())
    try:
        saved_id = out.envelope["saved"]
        saved, path = home.load_saved(saved_id)
        saved["extra_top"] = "evil"
        saved["source"] = {"ha_version": "9.9", "evil": "x"}
        saved["data"]["extra"] = "evil"
        saved["data"]["summary"]["extra"] = "evil"
        saved["data"]["versions"][0]["extra_field"] = "evil"
        saved["data"]["versions"].reverse()
        saved["data"]["apple_signs"] = ["device_name", "integration"]
        _rewrite(saved, path)
        got = home.run(GET, {"id": saved_id})
        assert got.exit_code == 0, got.envelope
        assert got.envelope["source"] == {}
        clean_rows = [
            {"title": r["title"], "version": r["version"],
             "count": r["count"]} for r in saved["data"]["versions"]]
        assert got.envelope["data"] == {
            "versions": clean_rows,
            "apple_signs": ["device_name", "integration"],
            "summary": {"update_entities_not_listed": 1}}
        assert "evil" not in json.dumps(got.envelope)
    finally:
        home.close()


def test_versions_get_missing_core_version_key_reads_null(tmp_path):
    home, out = saved_versions_home(tmp_path, _versions_rows())
    try:
        saved_id = out.envelope["saved"]
        saved, path = home.load_saved(saved_id)
        for row in saved["data"]["versions"]:
            if row["title"] == "Home Assistant Core":
                del row["version"]
        _rewrite(saved, path)
        got = home.run(GET, {"id": saved_id})
        assert got.exit_code == 0, got.envelope
        core = [r for r in got.envelope["data"]["versions"]
                if r["title"] == "Home Assistant Core"][0]
        assert core == {"title": "Home Assistant Core",
                        "version": None, "count": 1}
    finally:
        home.close()


def test_versions_get_warning_filtering(tmp_path):
    home, out = saved_versions_home(tmp_path, _versions_rows())
    try:
        saved_id = out.envelope["saved"]
        saved, path = home.load_saved(saved_id)
        http = ("plain HTTP: the Home Assistant token and data cross "
                "the network unencrypted")
        assert http not in saved["warnings"]
        saved["warnings"] = [
            "invalid state rows skipped: 2",
            http,
            "invalid state rows skipped: 2",
            http + " ",
            "plain HTTP: something else entirely",
            "invalid state rows skipped: 0",
            "invalid history rows skipped: 1",
            "repeated state rows skipped: x",
            "repeated state rows skipped: 3",
            TOKEN,
            42,
            None,
        ]
        _rewrite(saved, path)
        for params in ({"id": saved_id},
                       {"id": saved_id, "section": "versions"}):
            got = home.run(GET, params)
            assert got.exit_code == 0, got.envelope
            assert got.envelope["warnings"] == [
                "invalid state rows skipped: 2", http,
                "repeated state rows skipped: 3"]
        saved["warnings"] = "not-a-list"
        _rewrite(saved, path)
        got = home.run(GET, {"id": saved_id})
        assert got.exit_code == 0, got.envelope
        assert got.envelope["warnings"] == []
    finally:
        home.close()


# --- get: damaged saves -------------------------------------------------------


def _row_named(saved, title):
    return next(r for r in saved["data"]["versions"]
                if r["title"] == title)


def _set(path, value):
    def mutate(saved):
        target = saved
        for key in path[:-1]:
            target = target[key]
        if value is MISSING:
            target.pop(path[-1], None)
        else:
            target[path[-1]] = value
    return mutate


def _damage_cases():
    alpha = ("data", "versions", 0)
    core = ("data", "versions", 1)
    cases = [
        ("data-not-dict", _set(("data",), [])),
        ("data-missing", _set(("data",), MISSING)),
        ("versions-not-list", _set(("data", "versions"), {})),
        ("versions-missing", _set(("data", "versions"), MISSING)),
        ("signs-not-list", _set(("data", "apple_signs"), "integration")),
        ("signs-missing", _set(("data", "apple_signs"), MISSING)),
        ("summary-not-dict", _set(("data", "summary"), [])),
        ("summary-missing", _set(("data", "summary"), MISSING)),
        ("source-not-dict", _set(("source",), [])),
        ("source-missing", _set(("source",), MISSING)),
        ("source-null", _set(("source",), None)),
        ("row-not-dict",
         lambda s: s["data"]["versions"].__setitem__(0, "junk")),
        ("title-missing", _set(alpha + ("title",), MISSING)),
        ("title-null", _set(alpha + ("title",), None)),
        ("title-int", _set(alpha + ("title",), 42)),
        ("title-blank", _set(alpha + ("title",), "")),
        ("title-unclean-space", _set(alpha + ("title",), " Alpha")),
        ("title-double-space", _set(alpha + ("title",), "Al  pha")),
        ("title-control", _set(alpha + ("title",), "Al\u200bpha")),
        ("title-overlong", _set(alpha + ("title",), "x" * 65)),
        ("title-bool", _set(alpha + ("title",), True)),
        ("version-null-noncore", _set(alpha + ("version",), None)),
        ("version-missing-noncore", _set(alpha + ("version",), MISSING)),
        ("version-int", _set(alpha + ("version",), 42)),
        ("version-bool", _set(alpha + ("version",), True)),
        ("version-float", _set(alpha + ("version",), 1.5)),
        ("version-unclean", _set(alpha + ("version",), "1.0 ")),
        ("version-control", _set(alpha + ("version",), "1\u200b.0")),
        ("version-overlong", _set(alpha + ("version",), "x" * 65)),
        ("core-version-int", _set(core + ("version",), 42)),
        ("count-missing", _set(alpha + ("count",), MISSING)),
        ("count-zero", _set(alpha + ("count",), 0)),
        ("count-negative", _set(alpha + ("count",), -1)),
        ("count-bool", _set(alpha + ("count",), True)),
        ("count-float", _set(alpha + ("count",), 1.0)),
        ("count-string", _set(alpha + ("count",), "1")),
        ("count-null", _set(alpha + ("count",), None)),
        ("core-count-two", _set(core + ("count",), 2)),
        ("not-listed-missing",
         _set(("data", "summary", "update_entities_not_listed"), MISSING)),
        ("not-listed-negative",
         _set(("data", "summary", "update_entities_not_listed"), -1)),
        ("not-listed-bool",
         _set(("data", "summary", "update_entities_not_listed"), True)),
        ("not-listed-float",
         _set(("data", "summary", "update_entities_not_listed"), 1.0)),
        ("not-listed-string",
         _set(("data", "summary", "update_entities_not_listed"), "1")),
        ("sign-unknown", _set(("data", "apple_signs"), ["manufacturer"])),
        ("sign-case", _set(("data", "apple_signs"), ["Integration"])),
        ("sign-repeated",
         _set(("data", "apple_signs"), ["integration", "integration"])),
        ("sign-int", _set(("data", "apple_signs"), [42])),
        ("sign-null", _set(("data", "apple_signs"), [None])),
        ("collected-missing", _set(("collected_at",), MISSING)),
        ("collected-junk", _set(("collected_at",), "yesterday")),
        ("collected-fake-date",
         _set(("collected_at",), "2026-02-30T00:00:00Z")),
        ("collected-fraction",
         _set(("collected_at",), "2026-01-15T12:00:00.5Z")),
        ("collected-offset",
         _set(("collected_at",), "2026-01-15T12:00:00+01:00")),
        ("label-int", _set(("label",), 42)),
        ("label-list", _set(("label",), ["x"])),
        ("label-overlong", _set(("label",), "x" * 201)),
    ]

    def no_core(saved):
        saved["data"]["versions"] = [
            r for r in saved["data"]["versions"]
            if r["title"] != "Home Assistant Core"]

    def two_cores(saved):
        saved["data"]["versions"].append({
            "title": "Home Assistant Core", "version": "0.0.1",
            "count": 1})

    def duplicate_pair(saved):
        saved["data"]["versions"].append(
            dict(_row_named(saved, "Alpha")))

    def duplicate_pair_other_count(saved):
        row = dict(_row_named(saved, "Alpha"))
        row["count"] = 9
        saved["data"]["versions"].append(row)

    cases += [
        ("no-core-row", no_core),
        ("two-core-rows", two_cores),
        ("duplicate-pair", duplicate_pair),
        ("duplicate-pair-other-count", duplicate_pair_other_count),
    ]
    return cases


@pytest.mark.parametrize("name,mutate", _damage_cases(),
                         ids=[name for name, _fn in _damage_cases()])
def test_versions_get_every_damage_case_fails_whole_get(tmp_path, name,
                                                         mutate):
    home, out = saved_versions_home(tmp_path, _versions_rows())
    try:
        saved_id = out.envelope["saved"]
        original, path = home.load_saved(saved_id)
        damaged = copy.deepcopy(original)
        mutate(damaged)
        _rewrite(damaged, path)
        assert_error(home.run(GET, {"id": saved_id}), "not_found")
        assert_error(home.run(GET, {"id": saved_id, "section": "versions",
                                    "offset": 1}), "not_found")
    finally:
        home.close()


def test_versions_get_non_object_save_fails(tmp_path):
    home, out = saved_versions_home(tmp_path, _versions_rows())
    try:
        saved_id = out.envelope["saved"]
        _saved, path = home.load_saved(saved_id)
        for payload in ([], "junk", 42, None):
            path.write_text(json.dumps(payload), encoding="utf-8")
            assert_error(home.run(GET, {"id": saved_id}), "not_found")
    finally:
        home.close()


def test_versions_get_valid_saved_variations(tmp_path):
    home, out = saved_versions_home(tmp_path, _versions_rows())
    try:
        saved_id = out.envelope["saved"]
        saved, path = home.load_saved(saved_id)
        saved["data"]["summary"]["update_entities_not_listed"] = 999
        saved["label"] = "x" * 200
        _rewrite(saved, path)
        got = home.run(GET, {"id": saved_id})
        assert got.exit_code == 0, got.envelope
        assert got.envelope["data"]["summary"] == {
            "update_entities_not_listed": 999}
        assert got.envelope["label"] == "x" * 200
        del saved["label"]
        _rewrite(saved, path)
        got = home.run(GET, {"id": saved_id})
        assert got.exit_code == 0, got.envelope
        assert got.envelope.get("label") is None
    finally:
        home.close()


# --- paging --------------------------------------------------------------------


def test_versions_paging_follows_at_least_three_pages(tmp_path):
    rows = [
        urow(f"update.demo_app_{i:04d}",
             f"Demo Application Number {i:04d} With Descriptive Text",
             "1.0.0")
        for i in range(4000)
    ]
    home, out = saved_versions_home(tmp_path, rows)
    try:
        saved_id = out.envelope["saved"]
        saved, _path = home.load_saved(saved_id)
        assert out.envelope["truncated"] is True
        collected = list(out.envelope["data"]["versions"])
        pages = 1
        params = dict(out.envelope["more"]["params"])
        assert params["section"] == "versions"
        while params is not None:
            page = home.run(GET, params)
            assert page.exit_code == 0, page.envelope
            assert page.envelope["source"] == {}
            assert set(page.envelope["data"]) == {"versions"}
            collected += page.envelope["data"]["versions"]
            pages += 1
            more = page.envelope["more"]
            params = dict(more["params"]) if more else None
        assert pages >= 4, pages
        assert collected == saved["data"]["versions"]
        assert len(collected) == 4001
    finally:
        home.close()
