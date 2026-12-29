"""End-to-end tests for the home_assistant module through the runner.

Every test drives ``housesitter.home_assistant.snapshot`` / ``get``
(or doctor) through ``runner.run_command`` against a loopback
ScriptedServer, pinning refusals and their order, request shape,
normalised output, paging, saved-file revalidation, and that the
token never reaches output, saves, history, or logs.
"""

from __future__ import annotations

import io
import json
import logging
import os
import sys
import tempfile
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core.helpers import Canned, ScriptedServer, canned_handler  # noqa: E402
from housesitter import sdk
from housesitter.core import envelope, runner
from housesitter.core.registry import Registry
from housesitter.modules.home_assistant import HomeAssistant

TOKEN = "PLANTED-SECRET-ha-token-0123456789abcdef"
TOKEN_PREFIX = TOKEN[:32]

_SHARED = None


def _shared_server():
    global _SHARED
    if _SHARED is None:
        routes: dict = {}
        _SHARED = (routes, ScriptedServer(canned_handler(routes)))
    return _SHARED


def _json_body(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


def _row(entity_id="sensor.demo_room", state="21.5", name="Demo Room",
         unit="°C", device_class="temperature", state_class="measurement",
         last_changed="2026-01-15T12:00:00+02:00",
         last_updated="2026-01-15T12:00:00.123456789Z", attributes=None,
         extra=None):
    if attributes is None:
        attributes = {}
        if name is not None:
            attributes["friendly_name"] = name
        if unit is not None:
            attributes["unit_of_measurement"] = unit
        if device_class is not None:
            attributes["device_class"] = device_class
        if state_class is not None:
            attributes["state_class"] = state_class
    row = {
        "entity_id": entity_id,
        "state": state,
        "attributes": attributes,
        "last_changed": last_changed,
        "last_updated": last_updated,
        "context": {"id": "ctx-example-1", "user_id": "user-example-1"},
    }
    if extra:
        row.update(extra)
    return row


def _entity(entity_id="sensor.demo_room", name="Demo Room", state="21.5",
            unit="°C", device_class="temperature",
            state_class="measurement",
            last_changed="2026-01-15T10:00:00Z",
            last_updated="2026-01-15T12:00:00.123456Z"):
    return {
        "entity_id": entity_id,
        "name": name,
        "state": state,
        "unit": unit,
        "device_class": device_class,
        "state_class": state_class,
        "last_changed": last_changed,
        "last_updated": last_updated,
    }


def _config_body(**overrides):
    body = {
        "version": "2026.1.0",
        "time_zone": "Europe/Example_City",
        "location_name": "Example Home",
        "latitude": 51.5,
        "longitude": -0.125,
        "elevation": 25,
        "unit_system": {"length": "km", "mass": "kg"},
        "currency": "EUR",
        "country": "XX",
    }
    body.update(overrides)
    return body


def _routes(config_obj=None, states_obj=None, config_status=200,
            states_status=200, config_body=None, states_body=None,
            config_headers=None):
    if config_body is None:
        config_body = _json_body(_config_body() if config_obj is None
                                 else config_obj)
    if states_body is None:
        states_body = _json_body([] if states_obj is None else states_obj)
    return {
        ("GET", "/api/config"): Canned(
            status=config_status, body=config_body,
            headers=config_headers or {}),
        ("GET", "/api/states"): Canned(
            status=states_status, body=states_body),
    }


def run_case(tmp_path, routes, config=None, params=None, full_name=None,
             identifiers="full", token=TOKEN, secret_text=None,
             write_secret=True, real_http=False):
    """Run one command; return ``(outcome, info)`` with fresh HOME.

    ``real_http`` skips the redirecting factory and talks real plain
    HTTP to the loopback server, pinning the core client path.
    """
    from housesitter.core import http as http_core

    routes_dict, server = _shared_server()
    routes_dict.clear()
    routes_dict.update(routes)
    first_request = len(server.requests)
    factory_calls: list[dict] = []

    def factory(scheme, host, port, **kwargs):
        factory_calls.append({"scheme": scheme, "host": host, "port": port})
        return http_core.Client(
            "http", "127.0.0.1", server.port,
            allow=kwargs.get("allow"),
            default_timeout_s=kwargs.get("default_timeout_s"),
        )

    home = tempfile.mkdtemp(dir=tmp_path)
    base_config = {
        "base_url": f"https://192.0.2.1:{server.port}",
        "token_secret": "ha_token",
        "tls": {},
        "request_timeout_s": 15,
    }
    if real_http:
        base_config["base_url"] = f"http://127.0.0.1:{server.port}"
        base_config["allow_http"] = True
    if config:
        base_config.update(config)
    secrets_dir = Path(home) / ".config" / "housesitter" / "secrets"
    secrets_dir.mkdir(parents=True, exist_ok=True)
    if write_secret:
        secret_path = secrets_dir / "ha_token"
        secret_path.write_text(
            token if secret_text is None else secret_text, encoding="utf-8")
        os.chmod(secret_path, 0o600)
    config_path = Path(home) / ".config" / "housesitter" / "config.json"
    config_path.write_text(
        json.dumps({
            "housesitter": {"identifiers": identifiers},
            "modules": {"home_assistant": dict(base_config, enabled=True)},
        }),
        encoding="utf-8",
    )

    records: list[str] = []

    class Collector(logging.Handler):
        def emit(self, record):
            try:
                records.append(self.format(record))
            except Exception:
                records.append(record.getMessage())

    collector = Collector()
    collector.setFormatter(logging.Formatter())
    logger = logging.getLogger("housesitter")
    old_level = logger.level
    logger.setLevel(logging.DEBUG)
    logger.addHandler(collector)
    stream = io.StringIO()
    try:
        outcome = runner.run_command(
            full_name or "housesitter.home_assistant.snapshot",
            params or {},
            registry=Registry.from_classes([HomeAssistant]),
            env={"HOME": home},
            client_factory=None if real_http else factory,
            log_stream=stream,
        )
    finally:
        logger.removeHandler(collector)
        logger.setLevel(old_level)
    saved_obj = None
    if outcome.envelope.get("saved"):
        saved_path = (
            Path(home) / ".local" / "share" / "housesitter"
            / "home_assistant" / (str(outcome.envelope["saved"]) + ".json")
        )
        if saved_path.is_file():
            saved_obj = json.loads(saved_path.read_text(encoding="utf-8"))
    info = {
        "requests": list(server.requests[first_request:]),
        "factory_calls": factory_calls,
        "home": home,
        "saved_obj": saved_obj,
        "log_records": list(records),
        "log_stream": stream.getvalue(),
        "server": server,
    }
    return outcome, info


def request_targets(info):
    return [(item.method, item.target) for item in info["requests"]]


def data_dir_files(info):
    """All text under the module data dir (saves plus run history)."""
    root = (Path(info["home"]) / ".local" / "share" / "housesitter"
            / "home_assistant")
    texts = []
    if root.is_dir():
        for path in sorted(root.rglob("*")):
            if path.is_file():
                texts.append(path.read_bytes().decode("utf-8", "replace"))
    return "\n".join(texts)


def saved_files(info):
    root = (Path(info["home"]) / ".local" / "share" / "housesitter"
            / "home_assistant")
    if not root.is_dir():
        return []
    return [p for p in sorted(root.iterdir())
            if p.suffix == ".json" and p.name != "activity.json"
            and not p.name.startswith(".")]


def assert_no_token(outcome, info, token=TOKEN):
    haystacks = [
        envelope.serialize(outcome.envelope),
        info["log_stream"],
        "\n".join(info["log_records"]),
        data_dir_files(info),
    ]
    if info["saved_obj"] is not None:
        haystacks.append(json.dumps(info["saved_obj"], ensure_ascii=False))
    for text in haystacks:
        assert token not in text
        if len(token) >= 32:
            assert token[:32] not in text


def assert_error(outcome, code):
    assert outcome.exit_code == 1
    assert outcome.envelope["ok"] is False
    assert outcome.envelope["error"]["code"] == code
    assert "saved" not in outcome.envelope


# --- declarations ----------------------------------------------------------


def test_module_identity_and_config():
    assert HomeAssistant.id == "home_assistant"
    assert HomeAssistant.title == "Home Assistant states and history"
    assert HomeAssistant.version == "0.1.0"
    config = HomeAssistant.config
    assert set(config) == {
        "base_url", "token_secret", "allow_http", "tls",
        "request_timeout_s", "domains"}
    assert config["base_url"].required is True
    assert config["base_url"].type == "string"
    assert config["token_secret"].required is True
    assert config["token_secret"].type == "string"
    allow_http = config["allow_http"]
    assert (allow_http.type, allow_http.default, allow_http.required) == (
        "boolean", True, False)
    assert config["tls"] is sdk.TLS_SETTING
    timeout = config["request_timeout_s"]
    assert (timeout.type, timeout.default, timeout.minimum,
            timeout.maximum) == ("number", 15, 1, 60)
    domains = config["domains"]
    assert (domains.type, domains.default, domains.required) == (
        "string", "sensor,binary_sensor", False)


def test_allow_list_is_exactly_the_four_reads():
    actual = [(item.method, item.pattern, item.allow_query)
              for item in HomeAssistant.http_allow]
    assert actual == [
        ("GET", r"/api/config", False),
        ("GET", r"/api/backup/download/housesitter\-access\-check", False),
        ("GET", r"/api/states", False),
        ("GET",
         r"/api/history/period/[0-9]{4}-[0-9]{2}-[0-9]{2}T"
         r"[0-9]{2}:[0-9]{2}:[0-9]{2}Z", True),
    ]


def _expected_snapshot_fields():
    f = sdk.Field
    return (
        f("data.summary", "object", nullable=False),
        f("data.summary.entities_total", "integer", nullable=False),
        f("data.entities", "array", nullable=False),
        f("data.entities[].entity_id", "string", nullable=False,
          identifier=True, untrusted=True, max_len=128),
        f("data.entities[].name", "string", untrusted=True, max_len=64),
        f("data.entities[].state", "string", untrusted=True, max_len=128),
        f("data.entities[].unit", "string", untrusted=True, max_len=32),
        f("data.entities[].device_class", "string", untrusted=True,
          max_len=64),
        f("data.entities[].state_class", "string", untrusted=True,
          max_len=64),
        f("data.entities[].last_changed", "string"),
        f("data.entities[].last_updated", "string"),
        f("source.ha_version", "string", untrusted=True, max_len=64),
        f("source.time_zone", "string", untrusted=True, max_len=64),
    )


def test_command_declarations_and_fields():
    by_name = {command.name: command for command in HomeAssistant.commands}
    assert [command.name for command in HomeAssistant.commands] == [
        "snapshot", "history", "versions", "get"]
    assert set(by_name) == {"snapshot", "history", "versions", "get"}
    snap = by_name["snapshot"]
    assert snap.handler == "snapshot"
    assert snap.timeout_ms == 60_000
    assert snap.collects is True
    assert set(snap.required) == set()
    assert set(snap.optional) == {"label"}
    assert snap.optional["label"].type == "string"
    assert snap.optional["label"].max_len == 200
    assert tuple(snap.fields) == _expected_snapshot_fields()
    assert "read-only" in snap.description.lower()

    hist = by_name["history"]
    assert hist.handler == "history"
    assert hist.timeout_ms == 60_000
    assert hist.collects is True
    assert set(hist.required) == {"entity_ids", "hours"}
    assert hist.required["entity_ids"].type == "array"
    assert hist.required["hours"].type == "integer"
    assert hist.required["hours"].minimum == 1
    assert hist.required["hours"].maximum == 168
    assert set(hist.optional) == {"end_time", "label"}
    assert hist.optional["end_time"].type == "string"
    assert hist.optional["label"].type == "string"
    assert hist.optional["label"].max_len == 200
    f = sdk.Field
    assert tuple(hist.fields) == (
        f("data.summary", "object", nullable=False),
        f("data.summary.samples_total", "integer", nullable=False),
        f("data.samples", "array", nullable=False),
        f("data.samples[].entity_id", "string", nullable=False,
          identifier=True, untrusted=True, max_len=128),
        f("data.samples[].at", "string", nullable=False),
        f("data.samples[].state", "string", untrusted=True, max_len=128),
        f("data.start_time", "string", nullable=False),
        f("data.end_time", "string", nullable=False),
    )
    assert "read-only" in hist.description.lower()

    get = by_name["get"]
    assert get.handler == "get"
    assert get.timeout_ms == 10_000
    assert get.collects is False
    assert set(get.required) == {"id"}
    assert get.required["id"].type == "string"
    assert set(get.optional) == {"section", "offset"}
    assert tuple(get.optional["section"].enum) == (
        "entities", "samples", "versions")
    assert get.optional["offset"].type == "integer"
    assert get.optional["offset"].default == 0
    assert get.optional["offset"].minimum == 0
    f = sdk.Field
    expected_get = _expected_snapshot_fields() + (
        f("data.summary.samples_total", "integer", nullable=False),
        f("data.samples", "array", nullable=False),
        f("data.samples[].entity_id", "string", nullable=False,
          identifier=True, untrusted=True, max_len=128),
        f("data.samples[].at", "string", nullable=False),
        f("data.samples[].state", "string", untrusted=True, max_len=128),
        f("data.start_time", "string", nullable=False),
        f("data.end_time", "string", nullable=False),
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
    assert tuple(get.fields) == expected_get
    assert "read-only" in get.description.lower()
    assert "no network" in get.description.lower()
    for command in by_name.values():
        assert command.description.strip()


# --- snapshot: happy paths ---------------------------------------------------


def test_snapshot_typical_exact_output_and_save(tmp_path):
    rows = [
        _row("sensor.demo_room_temperature", "21.5", "Demo Room Temperature",
             "°C", "temperature", "measurement"),
        _row("binary_sensor.demo_door", "off", "Demo Front Door", None,
             "door", None, "2026-01-15T11:00:00Z", "2026-01-15T11:30:00+01:00"),
        _row("light.demo_lamp", "on", "Demo Lamp"),
    ]
    outcome, info = run_case(tmp_path, _routes(states_obj=rows),
                             params={"label": "morning reading"})
    assert outcome.exit_code == 0
    env = outcome.envelope
    expected_entities = [
        _entity("binary_sensor.demo_door", "Demo Front Door", "off", None,
                "door", None, "2026-01-15T11:00:00Z", "2026-01-15T10:30:00Z"),
        _entity("sensor.demo_room_temperature", "Demo Room Temperature",
                "21.5", "°C", "temperature", "measurement"),
    ]
    assert env["data"] == {
        "entities": expected_entities, "summary": {"entities_total": 2}}
    assert env["source"] == {
        "ha_version": "2026.1.0", "time_zone": "Europe/Example_City"}
    assert env["warnings"] == []
    assert env["label"] == "morning reading"
    assert env["truncated"] is False
    assert env["more"] is None
    saved_id = env["saved"]
    assert saved_id.startswith("snapshot_")
    assert request_targets(info) == [
        ("GET", "/api/config"), ("GET", "/api/states")]
    for request in info["requests"]:
        assert request.headers["authorization"] == "Bearer " + TOKEN
    assert info["factory_calls"] == [
        {"scheme": "https", "host": "192.0.2.1",
         "port": info["server"].port}]
    saved = info["saved_obj"]
    assert saved["data"] == env["data"]
    assert saved["source"] == env["source"]
    assert saved["label"] == "morning reading"
    assert saved["warnings"] == []
    assert saved["collected_at"].endswith("Z")
    assert list(saved["data"]["entities"][0]) == list(_entity())
    assert_no_token(outcome, info)


def test_snapshot_empty_states_and_missing_config_fields(tmp_path):
    outcome, info = run_case(
        tmp_path, _routes(config_obj={}, states_obj=[]))
    assert outcome.exit_code == 0
    assert outcome.envelope["data"] == {
        "entities": [], "summary": {"entities_total": 0}}
    assert outcome.envelope["source"] == {
        "ha_version": None, "time_zone": None}
    assert outcome.envelope["warnings"] == []
    assert info["saved_obj"]["data"]["summary"] == {"entities_total": 0}


def test_snapshot_domains_default_and_custom(tmp_path):
    rows = [_row("sensor.demo_a"), _row("binary_sensor.demo_b"),
            _row("light.demo_c"), _row("switch.demo_d")]
    # Default domains: sensor + binary_sensor only, no warning for others.
    outcome, _info = run_case(tmp_path, _routes(states_obj=rows))
    assert outcome.exit_code == 0
    assert [e["entity_id"] for e in outcome.envelope["data"]["entities"]] == [
        "binary_sensor.demo_b", "sensor.demo_a"]
    assert outcome.envelope["warnings"] == []
    # Custom domains with spaces around names.
    outcome, _info = run_case(
        tmp_path, _routes(states_obj=rows),
        config={"domains": " light , switch "})
    assert outcome.exit_code == 0
    assert [e["entity_id"] for e in outcome.envelope["data"]["entities"]] == [
        "light.demo_c", "switch.demo_d"]


def test_snapshot_runner_caps_and_cleans_text(tmp_path):
    rows = [
        _row("sensor.demo_caps", "s" * 200, "n" * 200, "u" * 80,
             "d" * 100, "c" * 100),
        _row("sensor.demo_capstrip", "a" * 127 + " " + "b" * 10,
             "a" * 63 + " " + "b" * 10, "x" * 31 + " " + "y" * 5),
        _row("sensor.demo_dirty", "a\x07b\u202ec\u200bd", "  Room   Temp\tName "),
        _row("sensor.demo_empty", " \u200b ", "\x00\x01"),
        _row("sensor.demo_types", 42, None, None, None, None,
             last_changed="not-a-time", last_updated=42),
    ]
    outcome, info = run_case(
        tmp_path,
        _routes(config_obj=_config_body(version="v" * 100,
                                        time_zone="z" * 70),
                states_obj=rows))
    assert outcome.exit_code == 0
    by_id = {e["entity_id"]: e for e in outcome.envelope["data"]["entities"]}
    caps = by_id["sensor.demo_caps"]
    assert caps["name"] == "n" * 64
    assert caps["state"] == "s" * 128
    assert caps["unit"] == "u" * 32
    assert caps["device_class"] == "d" * 64
    assert caps["state_class"] == "c" * 64
    strip = by_id["sensor.demo_capstrip"]
    assert strip["name"] == "a" * 63
    assert strip["state"] == "a" * 127
    assert strip["unit"] == "x" * 31
    dirty = by_id["sensor.demo_dirty"]
    assert dirty["state"] == "abcd"
    assert dirty["name"] == "Room Temp Name"
    empty = by_id["sensor.demo_empty"]
    assert empty["state"] is None and empty["name"] is None
    types = by_id["sensor.demo_types"]
    assert types["state"] is None
    assert types["name"] is None and types["unit"] is None
    assert types["last_changed"] is None and types["last_updated"] is None
    assert outcome.envelope["source"] == {
        "ha_version": "v" * 64, "time_zone": "z" * 64}
    # The saved (pre-projection) copy is capped the same way by the runner.
    saved_by_id = {e["entity_id"]: e
                   for e in info["saved_obj"]["data"]["entities"]}
    assert saved_by_id["sensor.demo_caps"]["name"] == "n" * 64


def test_snapshot_warnings_exact_text_counts_and_order(tmp_path):
    rows = [
        _row("sensor.demo_keep", "first"),
        _row("sensor.demo_keep", "second"),
        _row("Bad.Id", "x"),
        "not-a-row",
        _row("sensor.demo_keep", "third"),
        _row("light.demo_excluded", "on"),
    ]
    outcome, info = run_case(tmp_path, _routes(states_obj=rows))
    assert outcome.exit_code == 0
    assert outcome.envelope["warnings"] == [
        "invalid state rows skipped: 2",
        "repeated state rows skipped: 2",
    ]
    assert info["saved_obj"]["warnings"] == outcome.envelope["warnings"]
    kept = outcome.envelope["data"]["entities"]
    assert len(kept) == 1 and kept[0]["state"] == "first"
    # Only-invalid and only-repeated variants each emit exactly one line.
    outcome, _i = run_case(tmp_path, _routes(states_obj=[_row("Bad.Id")]))
    assert outcome.envelope["warnings"] == ["invalid state rows skipped: 1"]
    outcome, _i = run_case(
        tmp_path, _routes(states_obj=[_row(), _row(state="again")]))
    assert outcome.envelope["warnings"] == [
        "repeated state rows skipped: 1"]


def test_snapshot_token_echo_in_every_text_field_and_source(tmp_path):
    def tok_row(eid, **kw):
        return _row(eid, **kw)

    rows = [
        tok_row("sensor.demo_tok_name", name="pre " + TOKEN + " post"),
        tok_row("sensor.demo_tok_state", state=TOKEN),
        tok_row("sensor.demo_tok_unit", unit=TOKEN),
        tok_row("sensor.demo_tok_dc", device_class="x" + TOKEN),
        tok_row("sensor.demo_tok_sc", state_class=TOKEN + "y"),
        # Token revealed only after zero-width removal.
        tok_row("sensor.demo_tok_hidden",
                name=TOKEN[:12] + "\u200b" + TOKEN[12:]),
        # Token beyond the runner cap must still null, not leak its head.
        tok_row("sensor.demo_tok_beyond", name="x" * 200 + TOKEN),
        tok_row("sensor.demo_tok_straddle",
                state="x" * 127 + TOKEN + "y"),
        tok_row("sensor.demo_clean", state="ok"),
        # Planted token in excluded attributes/context: row keeps the
        # legit fields, excluded text never appears.
        _row("sensor.demo_excluded", attributes={
            "friendly_name": "Demo Excluded", "unit_of_measurement": "W",
            "entity_picture": "https://example.invalid/?a=" + TOKEN,
            "note": TOKEN},
            extra={"context": {"id": "ctx-" + TOKEN,
                                "user_id": "user-" + TOKEN}}),
    ]
    config = _config_body(version=TOKEN, time_zone="Zone/" + TOKEN,
                          location_name="Home " + TOKEN)
    outcome, info = run_case(
        tmp_path, _routes(config_obj=config, states_obj=rows))
    assert outcome.exit_code == 0
    by_id = {e["entity_id"]: e for e in outcome.envelope["data"]["entities"]}
    assert by_id["sensor.demo_tok_name"]["name"] is None
    assert by_id["sensor.demo_tok_state"]["state"] is None
    assert by_id["sensor.demo_tok_unit"]["unit"] is None
    assert by_id["sensor.demo_tok_dc"]["device_class"] is None
    assert by_id["sensor.demo_tok_sc"]["state_class"] is None
    assert by_id["sensor.demo_tok_hidden"]["name"] is None
    assert by_id["sensor.demo_tok_beyond"]["name"] is None
    assert by_id["sensor.demo_tok_straddle"]["state"] is None
    assert by_id["sensor.demo_clean"]["state"] == "ok"
    excl = by_id["sensor.demo_excluded"]
    assert excl["name"] == "Demo Excluded" and excl["unit"] == "W"
    assert outcome.envelope["source"] == {
        "ha_version": None, "time_zone": None}
    assert_no_token(outcome, info)


def test_snapshot_token_in_entity_id_drops_row_as_invalid(tmp_path):
    # A validly-shaped id that contains the token exactly is invalid.
    snippet = "plantedsecretidpart"
    rows = [
        _row("sensor." + snippet),
        _row("sensor.demo_clean"),
    ]
    outcome, info = run_case(
        tmp_path, _routes(states_obj=rows), token=snippet)
    assert outcome.exit_code == 0
    ids = [e["entity_id"] for e in outcome.envelope["data"]["entities"]]
    assert ids == ["sensor.demo_clean"]
    assert outcome.envelope["warnings"] == [
        "invalid state rows skipped: 1"]
    assert_no_token(outcome, info, token=snippet)


# --- snapshot: request failures ----------------------------------------------


@pytest.mark.parametrize("status,code", [
    (401, "upstream_auth"), (403, "upstream_auth"),
    (500, "upstream_unexpected"),
    (201, "upstream_unexpected"),
])
def test_snapshot_config_status_failures_stop_before_states(
        tmp_path, status, code):
    routes = _routes(config_status=status,
                     config_body=b'{"message":"' + TOKEN.encode() + b'"}')
    outcome, info = run_case(tmp_path, routes)
    assert_error(outcome, code)
    assert request_targets(info) == [("GET", "/api/config")]
    assert info["requests"][0].headers["authorization"] == "Bearer " + TOKEN
    assert saved_files(info) == []
    assert_no_token(outcome, info)


@pytest.mark.parametrize("status,code", [
    (401, "upstream_auth"), (403, "upstream_auth"),
    (500, "upstream_unexpected"),
    (201, "upstream_unexpected"),
])
def test_snapshot_states_status_failures(tmp_path, status, code):
    routes = _routes(states_status=status,
                     states_body=b'{"message":"' + TOKEN.encode() + b'"}')
    outcome, info = run_case(tmp_path, routes, params={"label": "x"})
    assert_error(outcome, code)
    assert request_targets(info) == [
        ("GET", "/api/config"), ("GET", "/api/states")]
    for request in info["requests"]:
        assert request.headers["authorization"] == "Bearer " + TOKEN
    assert saved_files(info) == []
    assert_no_token(outcome, info)


@pytest.mark.parametrize("status", [201])
def test_snapshot_states_non_200_2xx_with_valid_list_body_fails(
        tmp_path, status):
    # A valid states list body must not rescue a non-200 2xx status:
    # this separates the status check from the root-type check (the
    # status-failure test above sends a dict body, which fails both).
    routes = _routes(states_status=status, states_obj=[_row()])
    outcome, info = run_case(tmp_path, routes, params={"label": "x"})
    assert_error(outcome, "upstream_unexpected")
    assert request_targets(info) == [
        ("GET", "/api/config"), ("GET", "/api/states")]
    assert saved_files(info) == []
    assert_no_token(outcome, info)


@pytest.mark.parametrize("which,body", [
    ("config", b"this is not json"),
    ("states", b"this is not json"),
])
def test_snapshot_non_json_body_fails(tmp_path, which, body):
    routes = _routes()
    if which == "config":
        routes[("GET", "/api/config")] = Canned(status=200, body=body)
    else:
        routes[("GET", "/api/states")] = Canned(status=200, body=body)
    outcome, info = run_case(tmp_path, routes)
    assert_error(outcome, "upstream_unexpected")
    assert saved_files(info) == []
    expected = [("GET", "/api/config")]
    if which == "states":
        expected.append(("GET", "/api/states"))
    assert request_targets(info) == expected


@pytest.mark.parametrize("body", [b"[]", b"42"])
def test_snapshot_wrong_config_root_fails_before_states(tmp_path, body):
    routes = _routes(config_body=body)
    outcome, info = run_case(tmp_path, routes)
    assert_error(outcome, "upstream_unexpected")
    assert request_targets(info) == [("GET", "/api/config")]
    assert saved_files(info) == []


@pytest.mark.parametrize("body", [b"{}", b"42"])
def test_snapshot_wrong_states_root_fails(tmp_path, body):
    routes = _routes(states_body=body)
    outcome, info = run_case(tmp_path, routes)
    assert_error(outcome, "upstream_unexpected")
    assert request_targets(info) == [
        ("GET", "/api/config"), ("GET", "/api/states")]
    assert saved_files(info) == []


def test_snapshot_oversized_body_fails_without_saving(tmp_path):
    big = "x" * (8 * 1024 * 1024 + 1024)
    rows = [_row(state=big)]
    outcome, info = run_case(tmp_path, _routes(states_obj=rows))
    assert_error(outcome, "upstream_unexpected")
    assert saved_files(info) == []
    assert_no_token(outcome, info)


def test_snapshot_shaped_result_over_31mib_is_refused_directly():
    # Through the runner the 8 MiB body cap binds first; drive the
    # handler with a stub session to pin the 31 MiB shaped-size rule.
    huge = "x" * (31 * 1024 * 1024 + 4096)

    class FakeResponse:
        status = 200

        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    class FakeSession:
        def __init__(self):
            self.closed = False
            self.cleared = False

        def get(self, path, headers=None):
            assert headers == {"Authorization": "Bearer " + TOKEN}
            if path == "/api/config":
                return FakeResponse(_config_body())
            return FakeResponse([_row(state=huge)])

        def clear_auth(self):
            self.cleared = True

        def close(self):
            self.closed = True

    session = FakeSession()

    class FakeCtx:
        config = {
            "base_url": "https://192.0.2.1:8123",
            "token_secret": "ha_token",
            "tls": {"insecure": False},
            "request_timeout_s": 15,
            "domains": "sensor,binary_sensor",
        }

        def secret(self, name):
            assert name == "ha_token"
            return TOKEN

        def http(self, base_url, tls=None, timeout_s=None):
            assert base_url == "https://192.0.2.1:8123"
            return session

    with pytest.raises(sdk.CommandError) as caught:
        HomeAssistant().snapshot(FakeCtx(), {})
    assert caught.value.code == "upstream_unexpected"
    assert session.cleared is True and session.closed is True
    assert TOKEN not in caught.value.reason


# --- preparation refusals, in order, before any request ---------------------


def test_insecure_tls_refused_before_any_request(tmp_path):
    outcome, info = run_case(
        tmp_path, _routes(states_obj=[_row()]),
        config={"tls": {"insecure": True}})
    assert_error(outcome, "config_invalid")
    assert "TLS" in outcome.envelope["error"]["message"]
    assert info["requests"] == []
    assert info["factory_calls"] == []
    assert saved_files(info) == []


@pytest.mark.parametrize("domains", [
    "", "Sensor", "sensor,sensor", "a" * 65,
    ",".join(f"domain{i}" for i in range(33)),
])
def test_invalid_domains_refused_before_any_request(tmp_path, domains):
    outcome, info = run_case(
        tmp_path, _routes(states_obj=[_row()]),
        config={"domains": domains})
    assert_error(outcome, "config_invalid")
    assert "domains" in outcome.envelope["error"]["message"]
    assert info["requests"] == []
    assert info["factory_calls"] == []


def test_preparation_order_tls_then_domains_then_token(tmp_path):
    bad = "bad token with spaces"
    # Insecure TLS wins over bad domains and a malformed token.
    outcome, info = run_case(
        tmp_path, _routes(states_obj=[_row()]),
        config={"tls": {"insecure": True}, "domains": "!!bad"},
        token=bad)
    assert_error(outcome, "config_invalid")
    assert "TLS" in outcome.envelope["error"]["message"]
    assert info["requests"] == [] and info["factory_calls"] == []
    # Bad domains win over a malformed token (no secret_unreadable).
    outcome, info = run_case(
        tmp_path, _routes(states_obj=[_row()]),
        config={"domains": "!!bad"}, token=bad)
    assert_error(outcome, "config_invalid")
    assert "domains" in outcome.envelope["error"]["message"]
    assert info["requests"] == [] and info["factory_calls"] == []
    # A malformed token is reached only after both checks pass.
    outcome, info = run_case(
        tmp_path, _routes(states_obj=[_row()]),
        token=bad)
    assert_error(outcome, "secret_unreadable")
    assert info["requests"] == [] and info["factory_calls"] == []


@pytest.mark.parametrize("bad_token", [
    "", "has space", "tab\ttoken", "tökén",
])
def test_malformed_token_formats_refused(tmp_path, bad_token):
    outcome, info = run_case(
        tmp_path, _routes(states_obj=[_row()]), token=bad_token)
    assert_error(outcome, "secret_unreadable")
    assert info["requests"] == []
    assert info["factory_calls"] == []
    assert saved_files(info) == []
    if bad_token:
        assert bad_token not in envelope.serialize(outcome.envelope)


@pytest.mark.parametrize("good_token", ["!", "~"])
def test_visible_ascii_tokens_accepted(tmp_path, good_token):
    outcome, info = run_case(
        tmp_path, _routes(states_obj=[_row()]), token=good_token)
    assert outcome.exit_code == 0
    assert info["requests"][0].headers["authorization"] == (
        "Bearer " + good_token)


def test_token_file_trailing_newline_rules(tmp_path):
    # One trailing newline is stripped by the core secret reader.
    outcome, info = run_case(
        tmp_path, _routes(states_obj=[_row()]),
        token="good-token-1", secret_text="good-token-1\n")
    assert outcome.exit_code == 0
    assert (info["requests"][0].headers["authorization"]
            == "Bearer good-token-1")
    # Two trailing newlines leave one newline in the token: refused.
    outcome, info = run_case(
        tmp_path, _routes(states_obj=[_row()]),
        token="good-token-1", secret_text="good-token-1\n\n")
    assert_error(outcome, "secret_unreadable")
    assert info["requests"] == []
    # No trailing newline at all is fine.
    outcome, _info = run_case(
        tmp_path, _routes(states_obj=[_row()]),
        token="good-token-1", secret_text="good-token-1")
    assert outcome.exit_code == 0


def test_missing_token_secret_file_is_secret_unreadable(tmp_path):
    outcome, info = run_case(
        tmp_path, _routes(states_obj=[_row()]), write_secret=False)
    assert_error(outcome, "secret_unreadable")
    assert info["requests"] == []


@pytest.mark.parametrize("base_url", [
    "https://user@192.0.2.1:8123",
    "https://192.0.2.1:8123/api",
    "ftp://192.0.2.1",
    "192.0.2.1:8123",
    "https://192.0.2.1:0",
    "https://192.0.2.1:65536",
    "https://192.0.2.1:8123 ",
])
def test_invalid_base_urls_fail_config_validation(tmp_path, base_url):
    outcome, info = run_case(
        tmp_path, _routes(states_obj=[_row()]),
        config={"base_url": base_url})
    assert_error(outcome, "config_invalid")
    assert info["requests"] == []
    assert info["factory_calls"] == []


@pytest.mark.parametrize("base_url", [
    "https://192.0.2.1:8123",
    "https://192.0.2.1/",
    "https://192.0.2.1:65535",
    "https://[2001:db8::1]:8123",
])
def test_valid_base_urls_reach_the_server(tmp_path, base_url):
    outcome, info = run_case(
        tmp_path, _routes(states_obj=[_row()]),
        config={"base_url": base_url})
    assert outcome.exit_code == 0, outcome.envelope
    assert len(info["requests"]) == 2


@pytest.mark.parametrize("timeout", [0, 61])
def test_request_timeout_out_of_range_is_config_invalid(tmp_path, timeout):
    outcome, info = run_case(
        tmp_path, _routes(states_obj=[_row()]),
        config={"request_timeout_s": timeout})
    assert_error(outcome, "config_invalid")
    assert info["requests"] == []


@pytest.mark.parametrize("timeout", [1, 60])
def test_request_timeout_bounds_accepted(tmp_path, timeout):
    outcome, info = run_case(
        tmp_path, _routes(states_obj=[_row()]),
        config={"request_timeout_s": timeout})
    assert outcome.exit_code == 0, outcome.envelope


# --- plain HTTP is the default ------------------------------------------------

HTTP_WARNING = (
    "plain HTTP: the Home Assistant token and data cross the network "
    "unencrypted"
)
HTTP_OFF_MESSAGE = (
    "This config only allows HTTPS. Use an HTTPS address, or remove "
    "allow_http to use plain HTTP."
)
TLS_NEEDS_HTTPS_MESSAGE = "TLS settings need an HTTPS address."
INSECURE_MESSAGE = "TLS verification must not be disabled."


@pytest.mark.parametrize("extra", [{}, {"allow_http": True}],
                         ids=["missing", "true"])
@pytest.mark.parametrize("base_url, port", [
    ("http://192.0.2.1", 80),
    ("http://192.0.2.1/", 80),
    ("http://192.0.2.1:8123", 8123),
])
def test_http_missing_or_true_works_without_warning(
        tmp_path, extra, base_url, port):
    rows = [_row("sensor.demo_ok", "21.5"), _row("Bad.Id", "x")]
    outcome, info = run_case(
        tmp_path, _routes(states_obj=rows),
        config={"base_url": base_url, **extra})
    assert outcome.exit_code == 0, outcome.envelope
    # No plain-HTTP warning; the other warning keeps its text and place.
    assert outcome.envelope["warnings"] == ["invalid state rows skipped: 1"]
    assert info["saved_obj"]["warnings"] == outcome.envelope["warnings"]
    assert info["factory_calls"] == [
        {"scheme": "http", "host": "192.0.2.1", "port": port}]
    assert len(info["requests"]) == 2
    for request in info["requests"]:
        assert request.headers["authorization"] == "Bearer " + TOKEN
    assert_no_token(outcome, info)


def test_http_false_refused_before_token_tls_domains_and_any_request(
        tmp_path):
    # No token file: reading it first would give secret_unreadable.
    # TLS settings and bad domains would give their own messages if
    # they were checked first.
    outcome, info = run_case(
        tmp_path, _routes(states_obj=[_row()]), write_secret=False,
        config={"base_url": "http://192.0.2.1:8123", "allow_http": False,
                "tls": {"ca_file": "/tmp/example-ca.pem"},
                "domains": "!!bad"})
    assert_error(outcome, "config_invalid")
    assert outcome.envelope["error"]["message"] == HTTP_OFF_MESSAGE
    assert info["requests"] == [] and info["factory_calls"] == []
    assert saved_files(info) == []
    # With a malformed token file present, allow_http false still wins.
    malformed = "bad token with spaces"
    outcome, info = run_case(
        tmp_path, _routes(states_obj=[_row()]),
        config={"base_url": "http://192.0.2.1:8123", "allow_http": False,
                "domains": "!!bad"},
        token=malformed)
    assert_error(outcome, "config_invalid")
    assert outcome.envelope["error"]["message"] == HTTP_OFF_MESSAGE
    assert info["requests"] == [] and info["factory_calls"] == []
    assert saved_files(info) == []


def test_insecure_tls_wins_over_allow_http_false(tmp_path):
    outcome, info = run_case(
        tmp_path, _routes(states_obj=[_row()]), write_secret=False,
        config={"base_url": "http://192.0.2.1:8123", "allow_http": False,
                "tls": {"insecure": True}, "domains": "!!bad"})
    assert_error(outcome, "config_invalid")
    assert outcome.envelope["error"]["message"] == INSECURE_MESSAGE
    assert info["requests"] == [] and info["factory_calls"] == []


@pytest.mark.parametrize("extra", [{}, {"allow_http": True}],
                         ids=["missing", "true"])
@pytest.mark.parametrize("tls", [
    {"ca_file": "/tmp/example-ca.pem"},
    {"server_hostname": "ha.example.invalid"},
    {"server_hostname": ""},
    {"fingerprint_sha256": "ab" * 32},
], ids=["ca_file", "server_hostname", "server_hostname_empty",
        "fingerprint_sha256"])
def test_http_with_tls_settings_refused(tmp_path, extra, tls):
    outcome, info = run_case(
        tmp_path, _routes(states_obj=[_row()]), write_secret=False,
        config={"base_url": "http://192.0.2.1:8123", **extra, "tls": tls,
                "domains": "!!bad"})
    assert_error(outcome, "config_invalid")
    assert outcome.envelope["error"]["message"] == TLS_NEEDS_HTTPS_MESSAGE
    assert info["requests"] == [] and info["factory_calls"] == []
    assert saved_files(info) == []


@pytest.mark.parametrize("allow_http", ["true", 1, "false"])
def test_allow_http_non_boolean_refused_by_config_validation(
        tmp_path, allow_http):
    outcome, info = run_case(
        tmp_path, _routes(states_obj=[_row()]),
        config={"allow_http": allow_http})
    assert_error(outcome, "config_invalid")
    assert info["requests"] == []
    assert info["factory_calls"] == []


@pytest.mark.parametrize("extra", [{}, {"allow_http": True},
                                   {"allow_http": False}],
                         ids=["missing", "true", "false"])
def test_https_with_any_allow_http_works_over_https(tmp_path, extra):
    outcome, info = run_case(
        tmp_path, _routes(states_obj=[_row("Bad.Id", "x")]),
        config=dict(extra))
    assert outcome.exit_code == 0, outcome.envelope
    assert outcome.envelope["warnings"] == ["invalid state rows skipped: 1"]
    assert info["factory_calls"][0]["scheme"] == "https"
    assert info["saved_obj"]["warnings"] == outcome.envelope["warnings"]


def test_https_failure_never_falls_back_to_plain_http(tmp_path):
    outcome, info = run_case(
        tmp_path, _routes(config_status=500, states_obj=[_row()]))
    assert_error(outcome, "upstream_unexpected")
    assert [call["scheme"] for call in info["factory_calls"]] == ["https"]
    assert request_targets(info) == [("GET", "/api/config")]
    assert saved_files(info) == []


def test_tls_failure_never_falls_back_to_plain_http(tmp_path):
    # A real HTTPS attempt against a plain HTTP port on loopback.
    _routes_dict, server = _shared_server()
    outcome, info = run_case(
        tmp_path, _routes(states_obj=[_row()]), real_http=True,
        config={"base_url": f"https://127.0.0.1:{server.port}"})
    assert_error(outcome, "upstream_tls")
    assert info["requests"] == []
    assert saved_files(info) == []


def test_get_repeats_plain_http_warning_and_drops_near_miss(tmp_path):
    home = SavedHome(tmp_path, _routes(states_obj=[_row()]))
    try:
        # No allow_http: plain HTTP works and the new save has no warning.
        home.rewrite_config(
            base_url=f"http://192.0.2.1:{home.server.port}")
        snap = home.run("housesitter.home_assistant.snapshot", {})
        assert snap.exit_code == 0, snap.envelope
        assert snap.envelope["warnings"] == []
        saved_id = snap.envelope["saved"]
        saved, path = home.load_saved(saved_id)
        assert saved["warnings"] == []
        out = home.run("housesitter.home_assistant.get", {"id": saved_id})
        assert out.exit_code == 0, out.envelope
        assert out.envelope["warnings"] == []
        # Simulate an older save: the exact warning repeats once;
        # near-misses (including other text starting "plain HTTP")
        # are dropped and exact duplicates collapse.
        saved["warnings"] = [
            HTTP_WARNING,
            HTTP_WARNING + " ",
            " " + HTTP_WARNING,
            HTTP_WARNING.upper(),
            "plain HTTP: the token crosses unencrypted",
            "plain HTTP: something else entirely",
            "invalid state rows skipped: 1",
            HTTP_WARNING,
            "invalid state rows skipped: 1",
        ]
        path.write_text(json.dumps(saved), encoding="utf-8")
        for params in ({"id": saved_id},
                       {"id": saved_id, "section": "entities",
                        "offset": 0}):
            out = home.run("housesitter.home_assistant.get", params)
            assert out.exit_code == 0, out.envelope
            assert out.envelope["warnings"] == [
                HTTP_WARNING, "invalid state rows skipped: 1"]
    finally:
        home.close()


@pytest.mark.parametrize("location", [
    "https://192.0.2.1:8443/elsewhere",
    "http://198.51.100.9/elsewhere",
])
def test_http_redirect_is_not_followed(tmp_path, location):
    routes = _routes()
    routes[("GET", "/api/config")] = Canned(
        status=302, body=b"", headers={"Location": location})
    outcome, info = run_case(
        tmp_path, routes,
        config={"base_url": "http://192.0.2.1:8123"})
    assert_error(outcome, "upstream_unexpected")
    assert request_targets(info) == [("GET", "/api/config")]
    assert info["requests"][0].headers["authorization"] == "Bearer " + TOKEN
    assert saved_files(info) == []
    assert_no_token(outcome, info)


def test_snapshot_real_http_round_trip_to_loopback(tmp_path):
    outcome, info = run_case(
        tmp_path, _routes(states_obj=[_row()]), real_http=True)
    assert outcome.exit_code == 0, outcome.envelope
    assert outcome.envelope["warnings"] == []
    assert info["saved_obj"]["warnings"] == []
    assert request_targets(info) == [
        ("GET", "/api/config"), ("GET", "/api/states")]
    for request in info["requests"]:
        assert request.headers["authorization"] == "Bearer " + TOKEN
    assert info["factory_calls"] == []
    assert_no_token(outcome, info)


def test_label_containing_token_refused_before_any_request(tmp_path):
    outcome, info = run_case(
        tmp_path, _routes(states_obj=[_row()]),
        params={"label": "note " + TOKEN + " end"})
    assert_error(outcome, "bad_params")
    assert info["requests"] == []
    assert info["factory_calls"] == []
    assert saved_files(info) == []
    assert_no_token(outcome, info)
    # Preparation refusals still come before the label check.
    outcome, info = run_case(
        tmp_path, _routes(states_obj=[_row()]),
        config={"tls": {"insecure": True}}, params={"label": TOKEN})
    assert_error(outcome, "config_invalid")
    assert info["requests"] == []
    # A label with only part of the token is accepted.
    outcome, _info = run_case(
        tmp_path, _routes(states_obj=[_row()]),
        params={"label": "note " + TOKEN[:10]})
    assert outcome.exit_code == 0
    assert outcome.envelope["label"] == "note " + TOKEN[:10]


# --- get: round trip, ordering, identifiers -----------------------------------


class SavedHome:
    """One temp HOME + loopback server kept across snapshot and get."""

    def __init__(self, tmp_path, routes, config=None, identifiers="full",
                 token=TOKEN):
        from housesitter.core import http as http_core

        self.routes = routes
        self.server = ScriptedServer(canned_handler(routes))
        self.home = tempfile.mkdtemp(dir=tmp_path)
        self.token = token
        base_config = {
            "base_url": f"https://192.0.2.1:{self.server.port}",
            "token_secret": "ha_token",
            "tls": {},
            "request_timeout_s": 15,
        }
        if config:
            base_config.update(config)
        secrets_dir = Path(self.home) / ".config" / "housesitter" / "secrets"
        secrets_dir.mkdir(parents=True, exist_ok=True)
        secret_path = secrets_dir / "ha_token"
        secret_path.write_text(token, encoding="utf-8")
        os.chmod(secret_path, 0o600)
        self.secret_path = secret_path
        self.config_path = (
            Path(self.home) / ".config" / "housesitter" / "config.json")
        self.config_path.write_text(
            json.dumps({
                "housesitter": {"identifiers": identifiers},
                "modules": {"home_assistant": dict(base_config, enabled=True)},
            }),
            encoding="utf-8",
        )
        self.factory_calls: list[dict] = []

        def factory(scheme, host, port, **kwargs):
            self.factory_calls.append(
                {"scheme": scheme, "host": host, "port": port})
            return http_core.Client(
                "http", "127.0.0.1", self.server.port,
                allow=kwargs.get("allow"),
                default_timeout_s=kwargs.get("default_timeout_s"),
            )

        self.factory = factory
        self.registry = Registry.from_classes([HomeAssistant])

    def run(self, full_name, params):
        return runner.run_command(
            full_name, params, registry=self.registry,
            env={"HOME": self.home}, client_factory=self.factory)

    def request_count(self):
        return len(self.server.requests)

    def saved_path(self, saved_id):
        return (Path(self.home) / ".local" / "share" / "housesitter"
                / "home_assistant" / (saved_id + ".json"))

    def load_saved(self, saved_id):
        path = self.saved_path(saved_id)
        return json.loads(path.read_text(encoding="utf-8")), path

    def rewrite_config(self, **updates):
        doc = json.loads(self.config_path.read_text(encoding="utf-8"))
        doc["modules"]["home_assistant"].update(updates)
        self.config_path.write_text(json.dumps(doc), encoding="utf-8")

    def close(self):
        self.server.close()


def _typical_saved_home(tmp_path, identifiers="full"):
    rows = [
        _row("sensor.demo_b", "2", "Demo B"),
        _row("sensor.demo_a", "1", "Demo A"),
        _row("binary_sensor.demo_c", "off", "Demo C", None, "door", None),
        _row("Bad.Id", "x"),
    ]
    home = SavedHome(tmp_path, _routes(states_obj=rows),
                     identifiers=identifiers)
    snap = home.run("housesitter.home_assistant.snapshot",
                    {"label": "saved label"})
    assert snap.exit_code == 0, snap.envelope
    return home, snap


def test_get_round_trip_whole_and_sections(tmp_path):
    home, snap = _typical_saved_home(tmp_path)
    try:
        saved_id = snap.envelope["saved"]
        saved, _path = home.load_saved(saved_id)
        requests_after_snap = home.request_count()
        factory_after_snap = len(home.factory_calls)
        full = home.run("housesitter.home_assistant.get", {"id": saved_id})
        assert full.exit_code == 0
        assert full.envelope["data"] == saved["data"]
        assert full.envelope["source"] == saved["source"]
        assert full.envelope["label"] == "saved label"
        assert full.envelope["collected_at"] == saved["collected_at"]
        assert full.envelope["warnings"] == [
            "invalid state rows skipped: 1"]
        assert full.envelope["saved"] is None or "saved" not in full.envelope
        assert full.envelope["more"] is None
        assert home.request_count() == requests_after_snap
        assert len(home.factory_calls) == factory_after_snap

        entities = saved["data"]["entities"]
        for offset in (0, 1, 2, 3, 99):
            page = home.run(
                "housesitter.home_assistant.get",
                {"id": saved_id, "section": "entities", "offset": offset})
            assert page.exit_code == 0, page.envelope
            assert page.envelope["data"] == {"entities": entities[offset:]}
            assert page.envelope["source"] == saved["source"]
            assert page.envelope["label"] == "saved label"
            assert page.envelope["collected_at"] == saved["collected_at"]
            assert page.envelope["warnings"] == [
                "invalid state rows skipped: 1"]
        assert home.request_count() == requests_after_snap
    finally:
        home.close()


def test_get_refusal_order_and_kinds(tmp_path):
    home, snap = _typical_saved_home(tmp_path)
    try:
        saved_id = snap.envelope["saved"]
        requests_after_snap = home.request_count()
        # Offset without a section: bad_params before loading anything,
        # so even a bogus id reports bad_params.
        for params in (
            {"id": saved_id, "offset": 1},
            {"id": "nonsense", "offset": 2},
            {"id": "snapshot_20260101T000000Z_zzzz", "offset": 1},
            {"id": "history_20260101T000000Z_abcd", "offset": 1},
        ):
            out = home.run("housesitter.home_assistant.get", params)
            assert_error(out, "bad_params")
        # Wrong prefix, or a well-formed id with no save: not_found.
        # (A real history save reads back through get; see
        # test_history_get.py.)
        for bad_id in ("nonsense", "", "snapshot", "SNAPSHOT_x",
                       "historyx_20260101T000000Z_abcd",
                       "snapshotx_20260101T000000Z_abcd",
                       "history_20260101T000000Z_abcd",
                       "snapshot_20260101T000000Z_zzzz",
                       "snapshot_not-a-real-id"):
            out = home.run("housesitter.home_assistant.get", {"id": bad_id})
            assert_error(out, "not_found")
            assert out.envelope["error"]["message"] == (
                "That saved result was not found.")
        # section="samples" is checked only after load + revalidation:
        # a missing save reports not_found, a good save bad_params.
        out = home.run(
            "housesitter.home_assistant.get",
            {"id": "snapshot_20260101T000000Z_zzzz", "section": "samples"})
        assert_error(out, "not_found")
        out = home.run(
            "housesitter.home_assistant.get",
            {"id": saved_id, "section": "samples"})
        assert_error(out, "bad_params")
        out = home.run(
            "housesitter.home_assistant.get",
            {"id": saved_id, "section": "samples", "offset": 2})
        assert_error(out, "bad_params")
        assert home.request_count() == requests_after_snap
    finally:
        home.close()


def test_get_never_reads_token_or_domains(tmp_path):
    home, snap = _typical_saved_home(tmp_path)
    try:
        saved_id = snap.envelope["saved"]
        # Break everything snapshot preparation would refuse on; get
        # must not consult the token file or the domains setting.
        home.secret_path.unlink()
        home.rewrite_config(domains="!!not-valid!!",
                            tls={"insecure": True})
        out = home.run("housesitter.home_assistant.get", {"id": saved_id})
        assert out.exit_code == 0, out.envelope
        assert out.envelope["data"]["summary"] == {"entities_total": 3}
        page = home.run(
            "housesitter.home_assistant.get",
            {"id": saved_id, "section": "entities", "offset": 1})
        assert page.exit_code == 0
        assert len(page.envelope["data"]["entities"]) == 2
    finally:
        home.close()


def test_identifiers_none_on_snapshot_get_and_pages(tmp_path):
    rows = [_row(f"sensor.demo_{i}", str(i)) for i in range(5)]
    outcome, info = run_case(tmp_path, _routes(states_obj=rows),
                             identifiers="none")
    assert outcome.exit_code == 0
    snap_text = envelope.serialize(outcome.envelope)
    assert "sensor.demo_" not in snap_text
    for entity in outcome.envelope["data"]["entities"]:
        assert "entity_id" not in entity
    assert outcome.envelope["data"]["summary"] == {"entities_total": 5}
    # The saved copy keeps identifiers.
    assert "sensor.demo_" in data_dir_files(info)
    saved_id = outcome.envelope["saved"]

    home = SavedHome(tmp_path, _routes(states_obj=rows),
                     identifiers="none")
    try:
        snap = home.run("housesitter.home_assistant.snapshot", {})
        assert snap.exit_code == 0
        saved_id = snap.envelope["saved"]
        for params in ({"id": saved_id},
                       {"id": saved_id, "section": "entities", "offset": 2}):
            out = home.run("housesitter.home_assistant.get", params)
            assert out.exit_code == 0, out.envelope
            assert "sensor.demo_" not in envelope.serialize(out.envelope)
            for entity in out.envelope["data"]["entities"]:
                assert "entity_id" not in entity
    finally:
        home.close()


# --- get: saved-file revalidation ----------------------------------------------


def _damage_cases():
    def set_path(*keys, value):
        def mutate(saved):
            target = saved
            for key in keys[:-1]:
                target = target[key]
            target[keys[-1]] = value
        return mutate

    def del_path(*keys):
        def mutate(saved):
            target = saved
            for key in keys[:-1]:
                target = target[key]
            del target[keys[-1]]
        return mutate

    def first_entity(saved):
        return saved["data"]["entities"][0]

    cases = {
        "data_missing": del_path("data"),
        "data_not_dict": set_path("data", value=[]),
        "entities_missing": del_path("data", "entities"),
        "entities_not_list": set_path("data", "entities", value={}),
        "summary_missing": del_path("data", "summary"),
        "entity_not_dict": lambda s: s["data"]["entities"].append("junk"),
        "id_missing": lambda s: first_entity(s).pop("entity_id"),
        "id_int": lambda s: first_entity(s).update(entity_id=42),
        "id_bad_pattern": lambda s: first_entity(s).update(
            entity_id="Sensor.demo"),
        "id_over_128": lambda s: first_entity(s).update(
            entity_id="sensor." + "a" * 122),
        "id_duplicate": lambda s: s["data"]["entities"].append(
            dict(first_entity(s))),
        "text_int": lambda s: first_entity(s).update(name=42),
        "text_empty": lambda s: first_entity(s).update(name=""),
        "text_padded": lambda s: first_entity(s).update(name=" Demo"),
        "text_control": lambda s: first_entity(s).update(name="De\x00mo"),
        "name_over_cap": lambda s: first_entity(s).update(name="n" * 65),
        "unit_over_cap": lambda s: first_entity(s).update(unit="u" * 33),
        "source_missing": del_path("source"),
        "source_not_dict": set_path("source", value="x"),
        "source_version_int": lambda s: s["source"].update(ha_version=42),
        "ts_offset_form": lambda s: first_entity(s).update(
            last_changed="2026-01-15T12:00:00+02:00"),
        "ts_unreal": lambda s: first_entity(s).update(
            last_changed="2026-02-30T12:00:00Z"),
        "ts_int": lambda s: first_entity(s).update(last_updated=42),
        "collected_missing": del_path("collected_at"),
        "collected_int": set_path("collected_at", value=42),
        "collected_unreal": set_path(
            "collected_at", value="2026-02-30T00:00:00Z"),
        "label_int": set_path("label", value=42),
        "label_over_200": set_path("label", value="L" * 201),
    }
    return cases


def test_get_every_damage_case_fails_whole_get(tmp_path):
    home, snap = _typical_saved_home(tmp_path)
    try:
        saved_id = snap.envelope["saved"]
        original, path = home.load_saved(saved_id)
        import copy as _copy

        for name, mutate in _damage_cases().items():
            saved = _copy.deepcopy(original)
            mutate(saved)
            path.write_text(json.dumps(saved), encoding="utf-8")
            for params in ({"id": saved_id},
                           {"id": saved_id, "section": "entities",
                            "offset": 0}):
                out = home.run("housesitter.home_assistant.get", params)
                assert out.exit_code == 1, (name, params, out.envelope)
                assert out.envelope["error"]["code"] == "not_found", name
                assert out.envelope["error"]["message"] == (
                    "That saved result was not found."), name
        # Damage is reported before the section-kind check.
        saved = _copy.deepcopy(original)
        saved["data"]["entities"][0]["name"] = "bad\u0000name"
        path.write_text(json.dumps(saved), encoding="utf-8")
        out = home.run(
            "housesitter.home_assistant.get",
            {"id": saved_id, "section": "samples"})
        assert_error(out, "not_found")
        # Restoring the file makes get succeed again.
        path.write_text(json.dumps(original), encoding="utf-8")
        out = home.run("housesitter.home_assistant.get", {"id": saved_id})
        assert out.exit_code == 0
    finally:
        home.close()


def test_get_recomputed_totals_extra_keys_dropped_and_missing_fields(
        tmp_path):
    home, snap = _typical_saved_home(tmp_path)
    try:
        saved_id = snap.envelope["saved"]
        saved, path = home.load_saved(saved_id)
        saved["data"]["summary"] = {
            "entities_total": 999, "samples_total": 5, "extra": "junk"}
        saved["data"]["extra_top"] = "junk"
        saved["extra_top"] = {"junk": True}
        saved["data"]["entities"][0]["extra_field"] = "evil"
        saved["source"]["extra_field"] = "evil"
        path.write_text(json.dumps(saved), encoding="utf-8")
        out = home.run("housesitter.home_assistant.get", {"id": saved_id})
        assert out.exit_code == 0, out.envelope
        assert out.envelope["data"]["summary"] == {"entities_total": 3}
        assert set(out.envelope["data"]) == {"entities", "summary"}
        for entity in out.envelope["data"]["entities"]:
            assert list(entity) == list(_entity())
        assert list(out.envelope["source"]) == ["ha_version", "time_zone"]
        assert "evil" not in envelope.serialize(out.envelope)
        assert "junk" not in envelope.serialize(out.envelope)

        # An empty summary dict is fine: the total is recomputed.
        saved["data"]["summary"] = {}
        path.write_text(json.dumps(saved), encoding="utf-8")
        out = home.run("housesitter.home_assistant.get", {"id": saved_id})
        assert out.exit_code == 0
        assert out.envelope["data"]["summary"] == {"entities_total": 3}

        # Missing optional fields become None; label/collected pass on.
        saved["data"]["summary"] = {}
        first = saved["data"]["entities"][0]
        for key in ("name", "state", "unit", "device_class", "state_class",
                    "last_changed", "last_updated"):
            del first[key]
        del saved["source"]["ha_version"]
        del saved["source"]["time_zone"]
        del saved["label"]
        del saved["warnings"]
        saved["collected_at"] = "2026-01-02T03:04:05Z"
        path.write_text(json.dumps(saved), encoding="utf-8")
        out = home.run("housesitter.home_assistant.get", {"id": saved_id})
        assert out.exit_code == 0, out.envelope
        rebuilt = out.envelope["data"]["entities"][0]
        assert rebuilt == _entity(
            rebuilt["entity_id"], None, None, None, None, None, None, None)
        assert out.envelope["source"] == {
            "ha_version": None, "time_zone": None}
        assert out.envelope.get("label") is None
        assert out.envelope["collected_at"] == "2026-01-02T03:04:05Z"
        assert out.envelope["warnings"] == []
    finally:
        home.close()


def test_get_warning_filtering(tmp_path):
    home, snap = _typical_saved_home(tmp_path)
    try:
        saved_id = snap.envelope["saved"]
        saved, path = home.load_saved(saved_id)
        saved["warnings"] = [
            "invalid state rows skipped: 2",
            "bogus warning",
            "repeated state rows skipped: 1",
            "invalid state rows skipped: 2",
            "invalid state rows skipped: 0",
            "invalid state rows skipped: 02",
            "invalid state rows skipped: 2 ",
            "invalid state rows skipped:2",
            "Invalid state rows skipped: 3",
            42,
            None,
            ["invalid state rows skipped: 9"],
            "repeated state rows skipped: 10",
            "repeated state rows skipped: 1",
        ]
        path.write_text(json.dumps(saved), encoding="utf-8")
        expected = [
            "invalid state rows skipped: 2",
            "repeated state rows skipped: 1",
            "repeated state rows skipped: 10",
        ]
        for params in ({"id": saved_id},
                       {"id": saved_id, "section": "entities", "offset": 0}):
            out = home.run("housesitter.home_assistant.get", params)
            assert out.exit_code == 0, out.envelope
            assert out.envelope["warnings"] == expected
        # A non-list warnings value yields no warnings.
        saved["warnings"] = "invalid state rows skipped: 4"
        path.write_text(json.dumps(saved), encoding="utf-8")
        out = home.run("housesitter.home_assistant.get", {"id": saved_id})
        assert out.exit_code == 0
        assert out.envelope["warnings"] == []
    finally:
        home.close()


# --- large paging ---------------------------------------------------------------


def _large_rows(count=800):
    return [
        _row(f"sensor.demo_large_{i:04d}", f"value-{i}",
             f"Demo Large Sensor {i:04d} with a descriptive name")
        for i in range(count)
    ]


def test_snapshot_large_truncates_and_more_replays_every_entity(tmp_path):
    home = SavedHome(tmp_path, _routes(states_obj=_large_rows()))
    try:
        snap = home.run("housesitter.home_assistant.snapshot", {})
        assert snap.exit_code == 0, snap.envelope
        assert snap.envelope["truncated"] is True
        more = snap.envelope["more"]
        assert more["command"] == "housesitter.home_assistant.get"
        assert more["params"]["section"] == "entities"
        assert more["remaining"] == {
            "entities": 800 - len(snap.envelope["data"]["entities"])}
        saved_id = snap.envelope["saved"]
        saved, _path = home.load_saved(saved_id)
        assert len(saved["data"]["entities"]) == 800
        assert saved["data"]["summary"] == {"entities_total": 800}
        # Every page fits the budget and the chain replays each entity
        # exactly once, in saved order, with no network after snapshot.
        requests_after_snap = home.request_count()
        seen = list(snap.envelope["data"]["entities"])
        params = dict(more["params"])
        for _ in range(60):
            page = home.run("housesitter.home_assistant.get", params)
            assert page.exit_code == 0, page.envelope
            assert envelope.measure(
                envelope.serialize(page.envelope)) <= envelope.BUDGET_BYTES
            assert page.envelope["data"]["entities"]
            seen.extend(page.envelope["data"]["entities"])
            if page.envelope["more"] is None:
                break
            params = dict(page.envelope["more"]["params"])
        else:
            raise AssertionError("paging chain did not terminate")
        assert seen == saved["data"]["entities"]
        assert home.request_count() == requests_after_snap
        # A whole get also truncates and chains back to the full list.
        full = home.run("housesitter.home_assistant.get", {"id": saved_id})
        assert full.exit_code == 0
        assert full.envelope["truncated"] is True
        assert full.envelope["data"]["summary"] == {"entities_total": 800}
        seen = list(full.envelope["data"]["entities"])
        params = dict(full.envelope["more"]["params"])
        for _ in range(60):
            page = home.run("housesitter.home_assistant.get", params)
            assert page.exit_code == 0
            seen.extend(page.envelope["data"]["entities"])
            if page.envelope["more"] is None:
                break
            params = dict(page.envelope["more"]["params"])
        assert seen == saved["data"]["entities"]
    finally:
        home.close()


# --- doctor ----------------------------------------------------------------------


def test_identifiers_none_on_truncated_pages(tmp_path):
    home = SavedHome(tmp_path, _routes(states_obj=_large_rows(400)),
                     identifiers="none")
    try:
        snap = home.run("housesitter.home_assistant.snapshot", {})
        assert snap.exit_code == 0
        assert snap.envelope["truncated"] is True
        assert "sensor.demo_large_" not in envelope.serialize(snap.envelope)
        params = dict(snap.envelope["more"]["params"])
        page = home.run("housesitter.home_assistant.get", params)
        assert page.exit_code == 0
        assert "sensor.demo_large_" not in envelope.serialize(page.envelope)
        for entity in page.envelope["data"]["entities"]:
            assert "entity_id" not in entity
    finally:
        home.close()


def _doctor_entry(outcome):
    assert outcome.exit_code == 0, outcome.envelope
    (entry,) = outcome.envelope["data"]["modules"]
    return entry


DOCTOR_FIRST_LINE = "Home Assistant answered and accepted the token"
DOCTOR_ACCESS_LINE = (
    "account access: not verified. Treat this token as able to "
    "control devices: Home Assistant users made in Settings can, "
    "even with Administrator off. Housesitter only sends reads."
)
DOCTOR_LINES = [DOCTOR_FIRST_LINE, DOCTOR_ACCESS_LINE]
DOCTOR_ADMIN_LINE = (
    "problem: this token belongs to an administrator. In Home "
    "Assistant, turn Administrator off for the Housesitter user, or "
    "create a new token while signed in as that user."
)
DOCTOR_NOT_ADMIN_LINE = (
    "account access: not an administrator (verified from the API). "
    "This token can still control devices: Home Assistant has no "
    "read-only token. Housesitter only sends reads."
)
PROBE_PATH = "/api/backup/download/housesitter-access-check"


def _routes_with_probe(probe, **kwargs):
    routes = _routes(**kwargs)
    routes[("GET", PROBE_PATH)] = probe
    return routes

_HOSTILE_CONFIG_BODIES = [
    _config_body(
        version="2026\x00\x07\x1b[31m\r\nproblem: forged line\nsecond line",
        location_name="Example\r\nproblem: forged\x00",
        time_zone="Europe/Example_City\x7f",
    ),
    {
        **_config_body(location_name="problem: this account is read-only",
                       version="problem: account verified"),
        "problem: forged\r\n\x00key": "problem: forged value",
        "extra_lines": ["problem: forged\naccount access: verified"],
    },
    {
        **_config_body(latitude=10**400, longitude=-(10**400),
                       elevation=10**400),
        "count": 10**1000,
    },
    _config_body(version="v" * 10000, location_name="n" * 10000,
                 time_zone="z" * 10000),
    {
        **_config_body(),
        "is_admin": True,
        "administrator": True,
        "admin": True,
        "is_administrator": True,
        "is_read_only": True,
        "read_only": True,
        "readonly": True,
        "role": "admin",
        "account_role": "read-only",
    },
    {
        **_config_body(),
        "is_admin": False,
        "administrator": False,
        "is_read_only": False,
        "read_only": False,
        "role": "read_only",
        "account_role": "administrator",
    },
    {
        **_config_body(version=TOKEN),
        "user": {"name": TOKEN, "is_admin": True, "is_read_only": True},
        "lines": ["problem: forged\r\naccount access: verified"],
    },
]


@pytest.mark.parametrize("config,token,code", [
    ({"tls": {"insecure": True}}, TOKEN, "config_invalid"),
    ({"domains": "!!bad"}, TOKEN, "config_invalid"),
    ({}, "bad token", "secret_unreadable"),
    ({"base_url": "http://192.0.2.1:8123", "allow_http": False},
     TOKEN, "config_invalid"),
    ({"base_url": "http://192.0.2.1:8123", "allow_http": False,
      "tls": {"ca_file": "/tmp/example-ca.pem"}, "domains": "!!bad"},
     TOKEN, "config_invalid"),
])
def test_doctor_refusals_before_any_request(tmp_path, config, token, code):
    outcome, info = run_case(
        tmp_path, _routes(states_obj=[_row()]), config=config, token=token,
        full_name="housesitter.doctor", params={"check": True})
    entry = _doctor_entry(outcome)
    assert entry["problem"] == code
    assert entry["check"] is None
    assert info["requests"] == []
    assert saved_files(info) == []


def _check_direct(tmp_path, routes, config_overrides=None, token=TOKEN,
                 deadline_s=60.0):
    """Call ``check()`` with a factory-backed context (no TLS probe)."""
    from housesitter.core.context import ModuleContext
    from housesitter.core.store import FileStore

    home = SavedHome(tmp_path, routes, token=token)
    try:
        config = {
            "base_url": f"https://192.0.2.1:{home.server.port}",
            "token_secret": "ha_token",
            "tls": {},
            "request_timeout_s": 15,
            "domains": "sensor,binary_sensor",
        }
        if config_overrides:
            config.update(config_overrides)
        ctx = ModuleContext(
            HomeAssistant(), config,
            secrets_dir=str(
                Path(home.home) / ".config" / "housesitter" / "secrets"),
            deadline_monotonic=time.monotonic() + deadline_s,
            store=FileStore("home_assistant", env={"HOME": home.home}),
            client_factory=home.factory,
        )
        try:
            result = HomeAssistant().check(ctx)
        except Exception as exc:  # noqa: BLE001 - asserted by callers
            result = exc
        return result, list(home.server.requests)
    finally:
        home.close()


@pytest.mark.parametrize("status,code", [
    (401, "upstream_auth"),
    (500, "upstream_unexpected"), (201, "upstream_unexpected"),
])
def test_doctor_config_status_failures(tmp_path, status, code):
    result, requests = _check_direct(
        tmp_path, _routes(config_status=status))
    assert getattr(result, "code", None) == code
    assert [(r.method, r.target) for r in requests] == [
        ("GET", "/api/config")]
    assert requests[0].headers["authorization"] == "Bearer " + TOKEN
    assert TOKEN not in str(result)


def test_doctor_wrong_root_and_non_json(tmp_path):
    for body in (b"[]", b"not json", b"42"):
        result, requests = _check_direct(
            tmp_path, _routes(config_body=body))
        assert getattr(result, "code", None) == "upstream_unexpected", body
        assert [(r.method, r.target) for r in requests] == [
            ("GET", "/api/config")]


def test_doctor_via_factory_returns_exact_lines(tmp_path):
    result, requests = _check_direct(
        tmp_path, _routes_with_probe(
            Canned(status=404, body=b"not found"),
            states_obj=[_row()]))
    assert result == DOCTOR_LINES
    # Doctor caps each line at 200 characters; these must arrive whole.
    assert all(len(line) <= 200 for line in result)
    assert [(r.method, r.target) for r in requests] == [
        ("GET", "/api/config"), ("GET", PROBE_PATH)]
    for request in requests:
        assert request.headers["authorization"] == "Bearer " + TOKEN


@pytest.mark.parametrize("extra", [{}, {"allow_http": True}],
                         ids=["missing", "true"])
def test_doctor_over_http_appends_warning_last(tmp_path, extra):
    result, requests = _check_direct(
        tmp_path, _routes_with_probe(
            Canned(status=404, body=b"not found"),
            states_obj=[_row()]),
        config_overrides={"base_url": "http://192.0.2.10:8123", **extra})
    assert result == DOCTOR_LINES + [HTTP_WARNING]
    assert result[-1] == HTTP_WARNING
    assert [(r.method, r.target) for r in requests] == [
        ("GET", "/api/config"), ("GET", PROBE_PATH)]
    for request in requests:
        assert request.headers["authorization"] == "Bearer " + TOKEN
    assert TOKEN not in str(result)


@pytest.mark.parametrize("plain_http", [False, True],
                         ids=["https", "http"])
@pytest.mark.parametrize("body", _HOSTILE_CONFIG_BODIES)
def test_doctor_output_unchanged_by_hostile_config(
        tmp_path, body, plain_http):
    overrides = (
        {"base_url": "http://192.0.2.10:8123", "allow_http": True}
        if plain_http else None
    )
    result, requests = _check_direct(
        tmp_path, _routes_with_probe(
            Canned(status=404, body=b"not found"),
            config_body=_json_body(body)),
        config_overrides=overrides)
    expected = DOCTOR_LINES + ([HTTP_WARNING] if plain_http else [])
    assert result == expected
    assert all(len(line) <= 200 for line in result)
    assert not any(line.startswith("problem: ") for line in result)
    if plain_http:
        assert result[-1] == HTTP_WARNING
        assert result.index(HTTP_WARNING) == 2
    assert TOKEN not in str(result)
    assert [(r.method, r.target) for r in requests] == [
        ("GET", "/api/config"), ("GET", PROBE_PATH)]
    for request in requests:
        assert request.headers["authorization"] == "Bearer " + TOKEN


def test_doctor_over_http_with_allow_http_false_refused(tmp_path):
    result, requests = _check_direct(
        tmp_path, _routes(states_obj=[_row()]),
        config_overrides={"base_url": "http://192.0.2.10:8123",
                          "allow_http": False,
                          "tls": {"ca_file": "/tmp/example-ca.pem"},
                          "domains": "!!bad"})
    assert getattr(result, "code", None) == "config_invalid"
    assert getattr(result, "reason", "") == HTTP_OFF_MESSAGE
    assert requests == []


def test_doctor_check_end_to_end_over_http_problem_null(tmp_path):
    # Real ``housesitter.doctor`` over loopback plain HTTP, with no
    # allow_http in the config file at all.
    routes = _routes_with_probe(
        Canned(status=404, body=b"not found"), states_obj=[_row()])
    server = ScriptedServer(canned_handler(routes))
    log_stream = io.StringIO()
    home = tmp_path / "home-http"
    try:
        secrets_dir = home / ".config" / "housesitter" / "secrets"
        secrets_dir.mkdir(parents=True)
        os.chmod(secrets_dir, 0o700)
        secret = secrets_dir / "ha_token"
        secret.write_text(TOKEN, encoding="utf-8")
        os.chmod(secret, 0o600)
        (home / ".config" / "housesitter" / "config.json").write_text(
            json.dumps({"modules": {"home_assistant": {
                "enabled": True,
                "base_url": f"http://127.0.0.1:{server.port}",
                "token_secret": "ha_token",
                "tls": {},
            }}}),
            encoding="utf-8",
        )
        commands_dir = tmp_path / "home-http-commands.d"
        commands_dir.mkdir()
        outcome = runner.run_command(
            "housesitter.doctor",
            {"check": True},
            registry=Registry.from_classes([HomeAssistant]),
            env={"HOME": str(home)},
            commands_dir=str(commands_dir),
            log_stream=log_stream,
        )
    finally:
        requests = list(server.requests)
        server.close()
    entry = _doctor_entry(outcome)
    assert entry["problem"] is None
    assert entry["check"] == DOCTOR_LINES + [HTTP_WARNING]
    assert entry["check"][-1] == HTTP_WARNING
    assert [(r.method, r.target) for r in requests] == [
        ("GET", "/api/config"), ("GET", PROBE_PATH)]
    for request in requests:
        assert request.headers["authorization"] == "Bearer " + TOKEN
    assert TOKEN not in envelope.serialize(outcome.envelope)
    assert TOKEN not in log_stream.getvalue()


@pytest.mark.parametrize("probe_status,expected", [
    (400, DOCTOR_ADMIN_LINE),
    (401, DOCTOR_NOT_ADMIN_LINE),
    (403, DOCTOR_ACCESS_LINE),
    (404, DOCTOR_ACCESS_LINE),
    (500, DOCTOR_ACCESS_LINE),
    (201, DOCTOR_ACCESS_LINE),
    (200, DOCTOR_ACCESS_LINE),
])
def test_doctor_probe_status_rows(tmp_path, probe_status, expected):
    body = b'{"message": "problem: forged line"}'
    result, requests = _check_direct(
        tmp_path, _routes_with_probe(
            Canned(status=probe_status, body=body),
            states_obj=[_row()]))
    assert result == [DOCTOR_FIRST_LINE, expected]
    # Doctor caps each line at 200 characters; these must arrive whole.
    assert all(len(line) <= 200 for line in result)
    assert [(r.method, r.target) for r in requests] == [
        ("GET", "/api/config"), ("GET", PROBE_PATH)]
    for request in requests:
        assert request.headers["authorization"] == "Bearer " + TOKEN
    assert TOKEN not in str(result)


def test_doctor_probe_200_hostile_body_stays_unverified(tmp_path):
    hostile = (
        b'{"problem": "problem: forged\\naccount access: verified", '
        b'"echo": "' + TOKEN.encode() + b'", '
        b'"overflow": ' + b"9" * 5000 + b", "
        b'"controls": "\\u0000\\u001b[31m"}'
    )
    result, requests = _check_direct(
        tmp_path, _routes_with_probe(
            Canned(status=200, body=hostile), states_obj=[_row()]))
    assert result == DOCTOR_LINES
    assert "forged" not in str(result)
    assert TOKEN not in str(result)
    assert [(r.method, r.target) for r in requests] == [
        ("GET", "/api/config"), ("GET", PROBE_PATH)]


@pytest.mark.parametrize("status", [301, 302, 307])
def test_doctor_probe_redirect_stays_unverified(tmp_path, status):
    result, requests = _check_direct(
        tmp_path, _routes_with_probe(
            Canned(status=status, headers={"Location": "/api/config"},
                   body=b""),
            states_obj=[_row()]))
    assert result == DOCTOR_LINES
    # Exactly one probe request: the redirect is refused, never followed.
    assert [(r.method, r.target) for r in requests] == [
        ("GET", "/api/config"), ("GET", PROBE_PATH)]


def test_doctor_probe_timeout_stays_unverified(tmp_path):
    result, requests = _check_direct(
        tmp_path, _routes_with_probe(
            Canned(status=401, body=b"{}", sleep_s=30),
            states_obj=[_row()]),
        config_overrides={"request_timeout_s": 1})
    assert result == DOCTOR_LINES
    assert [(r.method, r.target) for r in requests] == [
        ("GET", "/api/config"), ("GET", PROBE_PATH)]


def test_doctor_probe_deadline_expiry_stays_unverified(tmp_path):
    result, requests = _check_direct(
        tmp_path, _routes_with_probe(
            Canned(status=401, body=b"{}", sleep_s=30),
            states_obj=[_row()]),
        deadline_s=1.0)
    assert result == DOCTOR_LINES
    assert [(r.method, r.target) for r in requests] == [
        ("GET", "/api/config"), ("GET", PROBE_PATH)]


@pytest.mark.parametrize("raw", [
    b"this is not an HTTP response\r\n\r\n",
    (b"HTTP/1.1 401 Unauthorized\r\nContent-Length: banana\r\n"
     b"Connection: close\r\n\r\n"),
])
def test_doctor_probe_garbage_framing_stays_unverified(tmp_path, raw):
    result, requests = _check_direct(
        tmp_path, _routes_with_probe(
            Canned(raw=raw), states_obj=[_row()]))
    assert result == DOCTOR_LINES
    assert [(r.method, r.target) for r in requests] == [
        ("GET", "/api/config"), ("GET", PROBE_PATH)]


def test_doctor_probe_oversized_body_stays_unverified(tmp_path):
    big = b"x" * (8 * 1024 * 1024 + 1024)
    result, requests = _check_direct(
        tmp_path, _routes_with_probe(
            Canned(status=401, body=big), states_obj=[_row()]))
    assert result == DOCTOR_LINES
    assert [(r.method, r.target) for r in requests] == [
        ("GET", "/api/config"), ("GET", PROBE_PATH)]


def _ctx_for(home, factory=None):
    """A ModuleContext over ``home``'s server, secrets, and store."""
    from housesitter.core.context import ModuleContext
    from housesitter.core.store import FileStore

    return ModuleContext(
        HomeAssistant(),
        {"base_url": f"https://192.0.2.1:{home.server.port}",
         "token_secret": "ha_token", "tls": {},
         "request_timeout_s": 15,
         "domains": "sensor,binary_sensor"},
        secrets_dir=str(
            Path(home.home) / ".config" / "housesitter" / "secrets"),
        deadline_monotonic=time.monotonic() + 60.0,
        store=FileStore("home_assistant", env={"HOME": home.home}),
        client_factory=factory or home.factory,
    )


@pytest.mark.parametrize("method,target", [
    ("GET", "/api/backup/download/other-backup-id"),
    ("GET", "/api/backup/download/housesitter-access-check?agent_id=abc"),
    ("GET", "/api/backup/download/housesitter-access-check?"),
    ("GET", "/api/backup/download/housesitter-access-check/trailing"),
    ("GET", "/api/backup/download/housesitter-access-checkx"),
    ("POST", "/api/backup/download/housesitter-access-check"),
])
def test_probe_off_path_requests_refused_before_socket(
        tmp_path, method, target):
    home = SavedHome(tmp_path, _routes(states_obj=[_row()]))
    try:
        session = _ctx_for(home).http(
            f"https://192.0.2.1:{home.server.port}", tls={},
            timeout_s=15)
        try:
            with pytest.raises(sdk.NotAllowed):
                session.request(
                    method, target,
                    headers={"Authorization": "Bearer " + TOKEN})
        finally:
            session.close()
        assert home.server.connections == 0
        assert home.server.requests == []
    finally:
        home.close()


def test_doctor_probe_not_allowed_propagates(tmp_path):
    """A programming error in the probe is never swallowed as unverified."""
    home = SavedHome(tmp_path, _routes_with_probe(
        Canned(status=400, body=b"{}"), states_obj=[_row()]))

    def restricted_factory(scheme, host, port, **kwargs):
        allow = tuple(
            entry for entry in kwargs.get("allow", ())
            if "backup" not in entry.pattern
        )
        return home.factory(
            scheme, host, port, **{**kwargs, "allow": allow})

    try:
        with pytest.raises(sdk.NotAllowed):
            HomeAssistant().check(_ctx_for(home, restricted_factory))
        assert [(r.method, r.target) for r in home.server.requests] == [
            ("GET", "/api/config")]
    finally:
        home.close()


def test_doctor_admin_probe_reports_check_problem(tmp_path):
    # Real ``doctor --check`` over loopback TLS: the runner's factory
    # redirect does not apply to doctor, which builds its own client.
    routes = _routes_with_probe(
        Canned(status=400,
               body=_json_body({"message": "Bad request"})),
        states_obj=[_row()])
    outcome, server, _colon, log, _home = _doctor_over_tls(
        tmp_path, "right_pin", routes=routes)
    entry = _doctor_entry(outcome)
    assert entry["problem"] == "check_problem"
    assert entry["check"] == [DOCTOR_FIRST_LINE, DOCTOR_ADMIN_LINE]
    assert all(len(line) <= 200 for line in entry["check"])
    assert [(item.method, item.target) for item in server.requests] == [
        ("GET", "/api/config"), ("GET", PROBE_PATH)]
    assert TOKEN not in envelope.serialize(outcome.envelope)
    assert TOKEN not in log
    plain, _server, _colon, _log, _home = _doctor_over_tls(
        tmp_path, "right_pin",
        routes=_routes_with_probe(
            Canned(status=401, body=b"{}"), states_obj=[_row()]),
        home_name="home-plain")
    plain_entry = _doctor_entry(plain)
    assert plain_entry["problem"] is None
    assert plain_entry["check"] == [
        DOCTOR_FIRST_LINE, DOCTOR_NOT_ADMIN_LINE]
    assert (outcome.envelope["data"]["problems"]
            == plain.envelope["data"]["problems"] + 1)


def test_snapshot_with_admin_token_succeeds_without_probe(tmp_path):
    outcome, info = run_case(
        tmp_path, _routes_with_probe(
            Canned(status=400, body=b"{}"), states_obj=[_row()]))
    assert outcome.exit_code == 0, outcome.envelope
    assert request_targets(info) == [
        ("GET", "/api/config"), ("GET", "/api/states")]
    assert_no_token(outcome, info)


def _doctor_over_tls(tmp_path, tls_mode, routes=None, identifiers=None,
                     home_name="home"):
    """Run real ``doctor --check`` over loopback TLS with a pinned leaf."""
    from core.helpers import generate_cert

    cert_path, key_path, pin = generate_cert(tmp_path)
    colon = ":".join(pin[i:i + 2] for i in range(0, 64, 2)).upper()
    tls = {
        "right_pin": {"fingerprint_sha256": colon},
        "wrong_pin": {"fingerprint_sha256": "00" * 32},
        "system": {},
    }[tls_mode]
    server = ScriptedServer(
        canned_handler(routes if routes is not None
                       else _routes(states_obj=[_row()])),
        tls_cert=cert_path, tls_key=key_path,
    )
    log_stream = io.StringIO()
    home = tmp_path / home_name
    try:
        secrets_dir = home / ".config" / "housesitter" / "secrets"
        secrets_dir.mkdir(parents=True)
        os.chmod(secrets_dir, 0o700)
        secret = secrets_dir / "ha_token"
        secret.write_text(TOKEN, encoding="utf-8")
        os.chmod(secret, 0o600)
        (home / ".config" / "housesitter" / "config.json").write_text(
            json.dumps({**(
                {"housesitter": {"identifiers": identifiers}}
                if identifiers is not None else {}
            ), "modules": {"home_assistant": {
                "enabled": True,
                "base_url": f"https://127.0.0.1:{server.port}",
                "token_secret": "ha_token",
                "tls": tls,
            }}}),
            encoding="utf-8",
        )
        commands_dir = tmp_path / (home_name + "-commands.d")
        commands_dir.mkdir()
        outcome = runner.run_command(
            "housesitter.doctor",
            {"check": True},
            registry=Registry.from_classes([HomeAssistant]),
            env={"HOME": str(home)},
            commands_dir=str(commands_dir),
            log_stream=log_stream,
        )
    finally:
        server.close()
    return outcome, server, colon, log_stream.getvalue(), home


@pytest.mark.parametrize("tls_mode", ["right_pin", "wrong_pin"])
def test_doctor_check_end_to_end_over_tls(tmp_path, tls_mode):
    outcome, server, colon, _log, _home = _doctor_over_tls(
        tmp_path, tls_mode)
    entry = _doctor_entry(outcome)
    (finding,) = entry["tls"]
    assert finding == {
        "port": server.port,
        "fingerprint_sha256": colon,
        "pinned": True,
        "pin_matches": {"right_pin": True, "wrong_pin": False}[tls_mode],
        "problem": None,
    }
    targets = [(item.method, item.target) for item in server.requests]
    if tls_mode == "right_pin":
        assert entry["problem"] is None
        assert entry["check"] == DOCTOR_LINES
        assert targets == [("GET", "/api/config"), ("GET", PROBE_PATH)]
        for request in server.requests:
            assert (request.headers["authorization"]
                    == "Bearer " + TOKEN)
    else:
        assert entry["problem"] == "upstream_tls"
        assert entry["check"] is None
        assert targets == []
        assert all(data == b"" for data in server.peer_bytes)
    assert TOKEN not in envelope.serialize(outcome.envelope)


# --- gate 3 review regressions ----------------------------------------------

REVIEW_TOKEN = "PLANTED-SECRET-ha-review-0123456789"
_REVIEW_END = "2026-12-01T01:00:00Z"
_REVIEW_HISTORY_PATH = (
    "/api/history/period/2026-12-01T00:00:00Z"
    "?filter_entity_id=sensor.demo_room_temperature"
    f"&end_time={_REVIEW_END}&minimal_response&no_attributes"
)


class _ReviewHome:
    def __init__(self, tmp_path, routes, token_secret="ha_token"):
        self.server = ScriptedServer(canned_handler(routes))
        self.home = tempfile.mkdtemp(dir=tmp_path)
        secrets = Path(self.home) / ".config" / "housesitter" / "secrets"
        secrets.mkdir(parents=True)
        secret = secrets / "ha_token"
        secret.write_text(REVIEW_TOKEN, encoding="utf-8")
        os.chmod(secret, 0o600)
        (Path(self.home) / ".config" / "housesitter" / "config.json").write_text(
            json.dumps({"modules": {"home_assistant": {
                "enabled": True,
                "base_url": f"https://192.0.2.1:{self.server.port}",
                "token_secret": token_secret,
                "tls": {},
            }}}),
            encoding="utf-8",
        )

    def factory(self, scheme, host, port, **kwargs):
        from housesitter.core import http as http_core

        return http_core.Client(
            "http", "127.0.0.1", self.server.port,
            allow=kwargs.get("allow"),
            default_timeout_s=kwargs.get("default_timeout_s"),
        )

    def run(self, name, params):
        return runner.run_command(
            name, params, registry=Registry.from_classes([HomeAssistant]),
            env={"HOME": self.home}, client_factory=self.factory,
        )

    def data_files(self):
        root = Path(self.home) / ".local" / "share" / "housesitter"
        return [p for p in root.rglob("*") if p.is_file()] if root.is_dir() else []

    def close(self):
        self.server.close()


def _review_routes(config_headers=None):
    config_body = json.dumps(
        {"version": "2026.12.1", "time_zone": "Etc/UTC"}).encode()
    states_body = json.dumps([
        {"entity_id": "sensor.demo_room_temperature", "state": "21.5",
         "attributes": {}, "last_changed": "2026-12-01T10:00:00Z"},
    ]).encode()
    return {
        ("GET", "/api/config"): Canned(
            status=200, body=config_body, headers=config_headers or {}),
        ("GET", "/api/states"): Canned(status=200, body=states_body),
        ("GET", _REVIEW_HISTORY_PATH): Canned(status=200, body=b"[]"),
    }


@pytest.mark.parametrize("command,params", [
    ("snapshot", {}),
    ("history", {"entity_ids": ["sensor.demo_room_temperature"], "hours": 1,
                 "end_time": _REVIEW_END}),
])
def test_label_token_hidden_by_stripped_character(tmp_path, command, params):
    label = REVIEW_TOKEN[:10] + "\u200b" + REVIEW_TOKEN[10:]
    home = _ReviewHome(tmp_path, _review_routes())
    try:
        out = home.run(f"housesitter.home_assistant.{command}",
                       dict(params, label=label))
        assert out.envelope["ok"] is False
        assert out.envelope["error"]["code"] == "bad_params"
        assert home.server.requests == []
        text = json.dumps(out.envelope, ensure_ascii=False)
        assert REVIEW_TOKEN not in text
        for path in home.data_files():
            assert REVIEW_TOKEN not in path.read_text(
                encoding="utf-8", errors="replace")
        assert not any(p.name.startswith(("snapshot_", "history_"))
                       for p in home.data_files())
    finally:
        home.close()


def test_cookie_from_config_not_sent_with_states(tmp_path):
    home = _ReviewHome(tmp_path, _review_routes(
        config_headers={"Set-Cookie": f"session={REVIEW_TOKEN}; Path=/"}))
    try:
        out = home.run("housesitter.home_assistant.snapshot", {})
        assert out.envelope["ok"] is True, out.envelope
        states = [r for r in home.server.requests if r.target == "/api/states"]
        assert len(states) == 1
        headers = {k.lower(): v for k, v in states[0].headers.items()}
        assert headers.get("authorization") == "Bearer " + REVIEW_TOKEN
        assert "cookie" not in headers
    finally:
        home.close()


_REVIEW_PASTED = "PLANTED-SECRET." + "a" * 80 + "." + "b" * 80


@pytest.mark.parametrize("value", [
    _REVIEW_PASTED, "x" * 65, "../ha_token", "",
])
def test_token_secret_must_be_a_short_file_name(tmp_path, value):
    home = _ReviewHome(tmp_path, _review_routes(), token_secret=value)
    try:
        out = home.run("housesitter.home_assistant.snapshot", {})
        assert out.envelope["ok"] is False
        assert out.envelope["error"]["code"] == "config_invalid"
        assert home.server.requests == []
        line = runner.format_error_line(out)
        if len(value) > 8:
            assert value not in json.dumps(out.envelope) and value not in line
    finally:
        home.close()


def test_token_secret_name_up_to_64_characters_ok(tmp_path):
    name = "h" * 64
    home = _ReviewHome(tmp_path, _review_routes(), token_secret=name)
    try:
        secrets = Path(home.home) / ".config" / "housesitter" / "secrets"
        (secrets / "ha_token").rename(secrets / name)
        out = home.run("housesitter.home_assistant.snapshot", {})
        assert out.envelope["ok"] is True, out.envelope
    finally:
        home.close()
