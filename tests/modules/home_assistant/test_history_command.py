"""End-to-end tests for the home_assistant ``history`` command.

Every test drives ``housesitter.home_assistant.history`` through
``runner.run_command`` against a loopback ScriptedServer (plus two
direct-handler tests for the tuple conversion and the shaped-size
rule the 8 MiB body cap would otherwise mask), pinning the exact
request path and query, refusal order with zero requests, exact
normalised output, warnings, saves, and that the token never reaches
output, saves, run history, or logs.
"""

from __future__ import annotations

import io
import json
import logging
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core.helpers import Canned, ScriptedServer, canned_handler  # noqa: E402
from housesitter import sdk  # noqa: E402
from housesitter.core import envelope, runner  # noqa: E402
from housesitter.core.registry import Registry  # noqa: E402
from housesitter.modules.home_assistant import HomeAssistant  # noqa: E402

TOKEN = "PLANTED-SECRET-ha-token-0123456789abcdef"
END = "2026-12-01T01:00:00Z"
ID_A = "sensor.demo_a"
ID_B = "binary_sensor.demo_b"

_SHARED = None


def _shared_server():
    global _SHARED
    if _SHARED is None:
        routes: dict = {}
        _SHARED = (routes, ScriptedServer(canned_handler(routes)))
    return _SHARED


def _json_body(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


def hist_path(start, ids, end=END):
    return (
        f"/api/history/period/{start}"
        f"?filter_entity_id={','.join(ids)}"
        f"&end_time={end}&minimal_response&no_attributes"
    )


def hist_routes(payload, status=200, body=None, path=None, headers=None):
    if path is None:
        path = hist_path("2026-12-01T00:00:00Z", [ID_A])
    if body is None:
        body = _json_body(payload)
    return {
        ("GET", path): Canned(status=status, body=body,
                              headers=headers or {}),
    }


def hrow(state="21.5", at="2026-12-01T00:10:00Z", entity_id=ID_A, **kw):
    row = {
        "state": state,
        "last_changed": at,
        "last_updated": at,
        "attributes": {"friendly_name": "Demo", "unit_of_measurement": "°C"},
        "context": {"id": "ctx-example-1", "user_id": "user-example-1"},
    }
    if entity_id is not None:
        row["entity_id"] = entity_id
    row.update(kw)
    return row


def run_case(tmp_path, routes, config=None, params=None, identifiers="full",
             token=TOKEN, now_value=None):
    """Run history once in a fresh HOME; return ``(outcome, info)``."""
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
    if config:
        base_config.update(config)
    secrets_dir = Path(home) / ".config" / "housesitter" / "secrets"
    secrets_dir.mkdir(parents=True, exist_ok=True)
    secret_path = secrets_dir / "ha_token"
    secret_path.write_text(token, encoding="utf-8")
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
            "housesitter.home_assistant.history",
            params or {},
            registry=Registry.from_classes([HomeAssistant]),
            env={"HOME": home},
            client_factory=factory,
            log_stream=stream,
            now=(lambda: now_value) if now_value is not None else None,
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
    return [p.name for p in sorted(root.iterdir())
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


def assert_refused(outcome, info, code):
    """Refusal shape plus the proof nothing was sent or saved."""
    assert outcome.exit_code == 1
    assert outcome.envelope["ok"] is False
    assert outcome.envelope["error"]["code"] == code
    assert "saved" not in outcome.envelope
    assert info["requests"] == []
    assert info["factory_calls"] == []
    assert saved_files(info) == []


def error_message(outcome):
    return outcome.envelope["error"]["message"]


# --- declaration --------------------------------------------------------------


def test_history_declaration_is_exact():
    assert [c.name for c in HomeAssistant.commands] == [
        "snapshot", "history", "get"]
    by_name = {c.name: c for c in HomeAssistant.commands}
    hist = by_name["history"]
    assert hist.handler == "history"
    assert hist.timeout_ms == 60_000
    assert hist.collects is True
    assert list(hist.required) == ["entity_ids", "hours"]
    assert hist.required["entity_ids"].type == "array"
    assert hist.required["entity_ids"].description.strip()
    hours = hist.required["hours"]
    assert hours.type == "integer"
    assert hours.minimum == 1 and hours.maximum == 168
    assert list(hist.optional) == ["end_time", "label"]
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


# --- happy paths ---------------------------------------------------------------


def test_history_typical_exact_output_path_auth_and_save(tmp_path):
    ids = ["sensor.demo_room_temperature", "binary_sensor.demo_door"]
    path = hist_path("2026-12-01T00:00:00Z", ids)
    payload = [
        [
            hrow("21.5", "2026-12-01T00:05:00Z", ids[0]),
            # Minimal later row: no entity_id, offset time converts to UTC.
            hrow("21.6", "2026-12-01T01:25:00+01:00", None),
            # Unusable last_changed falls back to last_updated.
            hrow("21.4", "2026-12-01T00:45:00Z", None,
                 last_changed="not-a-time"),
        ],
        [
            hrow("off", "2026-12-01T00:10:00Z", ids[1]),
            hrow("on", "2026-12-01T00:40:00.500000Z", None),
            # Wrong-type state becomes null; fraction is cut, not rounded.
            hrow(42, "2026-12-01T00:50:00.123456789Z", None),
        ],
    ]
    outcome, info = run_case(
        tmp_path, hist_routes(payload, path=path),
        params={"entity_ids": ids, "hours": 1, "end_time": END,
                "label": "morning history"})
    assert outcome.exit_code == 0, outcome.envelope
    env = outcome.envelope
    expected_samples = [
        {"entity_id": ids[0], "at": "2026-12-01T00:05:00Z", "state": "21.5"},
        {"entity_id": ids[1], "at": "2026-12-01T00:10:00Z", "state": "off"},
        {"entity_id": ids[0], "at": "2026-12-01T00:25:00Z", "state": "21.6"},
        {"entity_id": ids[1], "at": "2026-12-01T00:40:00.500000Z",
         "state": "on"},
        {"entity_id": ids[0], "at": "2026-12-01T00:45:00Z", "state": "21.4"},
        {"entity_id": ids[1], "at": "2026-12-01T00:50:00.123456Z",
         "state": None},
    ]
    assert env["data"] == {
        "samples": expected_samples,
        "summary": {"samples_total": 6},
        "start_time": "2026-12-01T00:00:00Z",
        "end_time": END,
    }
    for sample in env["data"]["samples"]:
        assert list(sample) == ["entity_id", "at", "state"]
    assert env["source"] == {}
    assert env["warnings"] == []
    assert env["label"] == "morning history"
    assert env["truncated"] is False
    assert env["more"] is None
    assert env["saved"].startswith("history_")
    assert request_targets(info) == [("GET", path)]
    assert info["requests"][0].headers["authorization"] == (
        "Bearer " + TOKEN)
    assert info["factory_calls"] == [
        {"scheme": "https", "host": "192.0.2.1",
         "port": info["server"].port}]
    saved = info["saved_obj"]
    assert saved["data"] == env["data"]
    assert saved["source"] == {}
    assert saved["label"] == "morning history"
    assert saved["warnings"] == []
    assert saved["collected_at"].endswith("Z")
    assert_no_token(outcome, info)


def test_history_empty_payload(tmp_path):
    outcome, info = run_case(
        tmp_path, hist_routes([]),
        params={"entity_ids": [ID_A], "hours": 1, "end_time": END})
    assert outcome.exit_code == 0, outcome.envelope
    assert outcome.envelope["data"] == {
        "samples": [],
        "summary": {"samples_total": 0},
        "start_time": "2026-12-01T00:00:00Z",
        "end_time": END,
    }
    assert outcome.envelope["source"] == {}
    assert "label" not in outcome.envelope
    assert info["saved_obj"]["label"] is None
    assert outcome.envelope["saved"].startswith("history_")
    assert info["saved_obj"]["data"]["summary"] == {"samples_total": 0}
    assert_no_token(outcome, info)


def test_history_default_end_time_from_now_rounded_down(tmp_path):
    now = datetime(2026, 12, 1, 12, 0, 0, 999999, tzinfo=timezone.utc)
    path = hist_path("2026-12-01T10:00:00Z", [ID_A],
                     end="2026-12-01T12:00:00Z")
    outcome, info = run_case(
        tmp_path, hist_routes([], path=path),
        params={"entity_ids": [ID_A], "hours": 2}, now_value=now)
    assert outcome.exit_code == 0, outcome.envelope
    assert request_targets(info) == [("GET", path)]
    assert outcome.envelope["data"]["start_time"] == "2026-12-01T10:00:00Z"
    assert outcome.envelope["data"]["end_time"] == "2026-12-01T12:00:00Z"


def test_history_default_end_time_converts_now_zone(tmp_path):
    zone = timezone(timedelta(hours=5, minutes=30))
    now = datetime(2026, 12, 1, 17, 30, 0, 123456, tzinfo=zone)
    path = hist_path("2026-12-01T11:00:00Z", [ID_A],
                     end="2026-12-01T12:00:00Z")
    outcome, info = run_case(
        tmp_path, hist_routes([], path=path),
        params={"entity_ids": [ID_A], "hours": 1}, now_value=now)
    assert outcome.exit_code == 0, outcome.envelope
    assert request_targets(info) == [("GET", path)]


@pytest.mark.parametrize("hours,start", [
    (1, "2026-12-01T00:00:00Z"),
    (168, "2026-11-24T01:00:00Z"),
])
def test_history_hours_bounds_pin_the_path(tmp_path, hours, start):
    ids = [ID_B, ID_A]  # filter order follows the caller's order
    path = hist_path(start, ids)
    outcome, info = run_case(
        tmp_path, hist_routes([], path=path),
        params={"entity_ids": ids, "hours": hours, "end_time": END})
    assert outcome.exit_code == 0, outcome.envelope
    assert request_targets(info) == [("GET", path)]
    assert outcome.envelope["data"]["start_time"] == start


def test_history_sort_by_instant_then_id_with_stable_ties(tmp_path):
    ids = [ID_A, "sensor.demo_b"]
    path = hist_path("2026-12-01T00:00:00Z", ids)
    payload = [
        [
            hrow("b-first", "2026-12-01T00:10:00Z", "sensor.demo_b"),
            hrow("b-early", "2026-12-01T00:05:00Z", None),
        ],
        [
            hrow("a-tie-1", "2026-12-01T00:10:00Z", ID_A),
            hrow("a-frac", "2026-12-01T00:10:00.500000Z", None),
            hrow("a-tie-2", "2026-12-01T00:10:00Z", None),
        ],
    ]
    outcome, _info = run_case(
        tmp_path, hist_routes(payload, path=path),
        params={"entity_ids": ids, "hours": 1, "end_time": END})
    assert outcome.exit_code == 0, outcome.envelope
    got = [(s["at"], s["entity_id"], s["state"])
           for s in outcome.envelope["data"]["samples"]]
    assert got == [
        ("2026-12-01T00:05:00Z", "sensor.demo_b", "b-early"),
        ("2026-12-01T00:10:00Z", ID_A, "a-tie-1"),
        ("2026-12-01T00:10:00Z", ID_A, "a-tie-2"),
        ("2026-12-01T00:10:00Z", "sensor.demo_b", "b-first"),
        ("2026-12-01T00:10:00.500000Z", ID_A, "a-frac"),
    ]


# --- warnings, dropped series, hostile text ------------------------------------


def test_history_warnings_exact_text_counts_and_order(tmp_path):
    payload = [
        [
            hrow("keep", "2026-12-01T00:10:00Z", ID_A),
            "not-a-row",
            hrow("other-id", "2026-12-01T00:11:00Z", "sensor.demo_other"),
            hrow("no-time", "2026-12-01T00:12:00Z", None,
                 last_changed="junk", last_updated=42),
        ],
        "not-a-series",
        [42],
        [hrow("no-id", "2026-12-01T00:13:00Z", None)],
        [hrow("bad-id", "2026-12-01T00:14:00Z", "Bad.Id")],
        [hrow("dupe", "2026-12-01T00:15:00Z", ID_A)],
    ]
    outcome, info = run_case(
        tmp_path, hist_routes(payload),
        params={"entity_ids": [ID_A], "hours": 1, "end_time": END})
    assert outcome.exit_code == 0, outcome.envelope
    assert outcome.envelope["warnings"] == [
        "invalid history rows skipped: 3",
        "invalid history series skipped: 5",
    ]
    assert info["saved_obj"]["warnings"] == outcome.envelope["warnings"]
    samples = outcome.envelope["data"]["samples"]
    assert [(s["entity_id"], s["state"]) for s in samples] == [(ID_A, "keep")]
    # Only-rows and only-series variants each emit exactly one line.
    outcome, _i = run_case(
        tmp_path, hist_routes([[hrow("x", "2026-12-01T00:10:00Z", ID_A),
                                "junk"]]),
        params={"entity_ids": [ID_A], "hours": 1, "end_time": END})
    assert outcome.envelope["warnings"] == ["invalid history rows skipped: 1"]
    outcome, _i = run_case(
        tmp_path, hist_routes(["junk-series"]),
        params={"entity_ids": [ID_A], "hours": 1, "end_time": END})
    assert outcome.envelope["warnings"] == [
        "invalid history series skipped: 1"]


def test_history_unrequested_series_dropped_silently(tmp_path):
    payload = [
        [hrow("wanted", "2026-12-01T00:10:00Z", ID_A)],
        [hrow("unwanted", "2026-12-01T00:09:00Z", "sensor.demo_unrequested"),
         hrow("unwanted-2", "2026-12-01T00:11:00Z", None)],
        [],
    ]
    outcome, info = run_case(
        tmp_path, hist_routes(payload),
        params={"entity_ids": [ID_A], "hours": 1, "end_time": END})
    assert outcome.exit_code == 0, outcome.envelope
    assert outcome.envelope["warnings"] == []
    assert [s["state"] for s in outcome.envelope["data"]["samples"]] == [
        "wanted"]
    assert "unwanted" not in data_dir_files(info)


def test_history_hostile_state_and_token_echo(tmp_path):
    payload = [
        [
            hrow(TOKEN, "2026-12-01T00:01:00Z", ID_A),
            hrow("pre " + TOKEN + " post", "2026-12-01T00:02:00Z", None),
            hrow(TOKEN[:12] + "\u200b" + TOKEN[12:],
                 "2026-12-01T00:03:00Z", None),
            hrow("x" * 200 + TOKEN, "2026-12-01T00:04:00Z", None),
            hrow("s" * 200, "2026-12-01T00:05:00Z", None),
            hrow("a\x07b\u202ec\u200bd", "2026-12-01T00:06:00Z", None),
            hrow("ok", "2026-12-01T00:07:00Z", None,
                 attributes={"note": TOKEN,
                             "entity_picture": "https://example.invalid/?a=" + TOKEN},
                 context={"id": "ctx-" + TOKEN, "user_id": "user-" + TOKEN}),
        ],
    ]
    outcome, info = run_case(
        tmp_path, hist_routes(payload),
        params={"entity_ids": [ID_A], "hours": 1, "end_time": END})
    assert outcome.exit_code == 0, outcome.envelope
    states = [s["state"] for s in outcome.envelope["data"]["samples"]]
    assert states == [None, None, None, None, "s" * 128, "abcd", "ok"]
    assert_no_token(outcome, info)


def test_history_identifiers_none_omits_entity_id_from_output(tmp_path):
    payload = [[hrow("1", "2026-12-01T00:10:00Z", ID_A),
                hrow("2", "2026-12-01T00:20:00Z", None)]]
    outcome, info = run_case(
        tmp_path, hist_routes(payload), identifiers="none",
        params={"entity_ids": [ID_A], "hours": 1, "end_time": END})
    assert outcome.exit_code == 0, outcome.envelope
    assert ID_A not in envelope.serialize(outcome.envelope)
    for sample in outcome.envelope["data"]["samples"]:
        assert "entity_id" not in sample
    assert outcome.envelope["data"]["summary"] == {"samples_total": 2}
    # The saved copy keeps identifiers.
    assert info["saved_obj"]["data"]["samples"][0]["entity_id"] == ID_A


def test_history_twenty_ids_and_max_length_id_accepted(tmp_path):
    ids = [f"sensor.demo_{i:02d}" for i in range(19)]
    ids.append("sensor." + "x" * 121)  # exactly 128 characters
    assert len(ids[-1]) == 128
    path = hist_path("2026-12-01T00:00:00Z", ids)
    outcome, info = run_case(
        tmp_path, hist_routes([], path=path),
        params={"entity_ids": ids, "hours": 1, "end_time": END})
    assert outcome.exit_code == 0, outcome.envelope
    assert request_targets(info) == [("GET", path)]


# --- parameter refusals, all before any request --------------------------------


def _hist_params(**overrides):
    params = {"entity_ids": [ID_A], "hours": 1, "end_time": END}
    params.update(overrides)
    return params


BAD_ENTITY_IDS = [
    pytest.param([], id="empty"),
    pytest.param([f"sensor.demo_{i:02d}" for i in range(21)], id="21-ids"),
    pytest.param([ID_A, ID_A], id="duplicate"),
    pytest.param(["Sensor.demo_a"], id="uppercase-domain"),
    pytest.param(["sensor.Demo_a"], id="uppercase-object"),
    pytest.param(["sensor"], id="no-dot"),
    pytest.param(["sensor."], id="empty-object-part"),
    pytest.param([".demo_a"], id="empty-domain-part"),
    pytest.param(["sensor.demo-a"], id="hyphen"),
    pytest.param(["sensor.demo a"], id="space-inside"),
    pytest.param([" sensor.demo_a"], id="leading-space"),
    pytest.param(["sensor.demo_a "], id="trailing-space"),
    pytest.param(["sensor.demo_a\n"], id="trailing-newline"),
    pytest.param(["sensor..demo_a"], id="double-dot"),
    pytest.param(["sensor.demo.a"], id="two-dots"),
    pytest.param(["9sensor.demo_a"], id="digit-domain-start"),
    pytest.param(["sensor." + "x" * 122], id="129-chars"),
    pytest.param(["light.demo_a"], id="out-of-domain"),
    pytest.param([ID_A, "light.demo_a"], id="second-out-of-domain"),
    pytest.param([123], id="int-item"),
    pytest.param([None], id="none-item"),
    pytest.param([True], id="bool-item"),
    pytest.param([1.5], id="float-item"),
    pytest.param([["sensor.demo_a"]], id="list-item"),
    pytest.param([{"id": "sensor.demo_a"}], id="dict-item"),
    pytest.param("sensor.demo_a", id="string-not-array"),
    pytest.param(42, id="int-not-array"),
    pytest.param(True, id="bool-not-array"),
    pytest.param({"id": "sensor.demo_a"}, id="dict-not-array"),
    pytest.param(None, id="none-not-array"),
]


@pytest.mark.parametrize("entity_ids", BAD_ENTITY_IDS)
def test_history_bad_entity_ids_refused_without_request(tmp_path, entity_ids):
    outcome, info = run_case(
        tmp_path, hist_routes([]),
        params=_hist_params(entity_ids=entity_ids))
    assert_refused(outcome, info, "bad_params")


def test_history_out_of_domain_against_custom_domains(tmp_path):
    # binary_sensor is not in this custom domain list.
    outcome, info = run_case(
        tmp_path, hist_routes([]), config={"domains": "sensor"},
        params=_hist_params(entity_ids=[ID_A, ID_B]))
    assert_refused(outcome, info, "bad_params")


@pytest.mark.parametrize("hours", [
    pytest.param(0, id="zero"),
    pytest.param(-1, id="negative"),
    pytest.param(169, id="over-max"),
    pytest.param(1000, id="thousand"),
    pytest.param("24", id="string"),
    pytest.param(True, id="bool"),
    pytest.param(1.5, id="fraction"),
    pytest.param([1], id="list"),
    pytest.param(None, id="none"),
    pytest.param({"h": 1}, id="dict"),
])
def test_history_bad_hours_refused_without_request(tmp_path, hours):
    outcome, info = run_case(
        tmp_path, hist_routes([]), params=_hist_params(hours=hours))
    assert_refused(outcome, info, "bad_params")


BAD_END_TIMES = [
    "",
    "2026-12-01",
    "2026-12-01T01:00:00",
    "2026-12-01T01:00:00+00:00",
    "2026-12-01T01:00:00.0Z",
    "2026-12-01t01:00:00Z",
    "2026-12-01T01:00:00z",
    "2026-12-01 01:00:00Z",
    "2026-12-01T01:00Z",
    "2026-12-01T01:00:00Z ",
    " 2026-12-01T01:00:00Z",
    "2026-12-01T01:00:00Z\n",
    "2026-12-01T01:00:00Zextra",
    "2026-13-01T01:00:00Z",
    "2026-00-01T01:00:00Z",
    "2026-12-32T01:00:00Z",
    "2026-04-31T01:00:00Z",
    "2026-02-30T01:00:00Z",
    "2023-02-29T01:00:00Z",
    "1900-02-29T01:00:00Z",
    "2026-12-01T24:00:00Z",
    "2026-12-01T01:60:00Z",
    "2026-12-01T01:00:60Z",
    "0000-12-01T01:00:00Z",
    "26-12-01T01:00:00Z",
    "2026-12-01T01:00:00\u2212",
]


@pytest.mark.parametrize("end_time", BAD_END_TIMES)
def test_history_bad_end_time_forms_refused(tmp_path, end_time):
    outcome, info = run_case(
        tmp_path, hist_routes([]), params=_hist_params(end_time=end_time))
    assert_refused(outcome, info, "bad_params")


@pytest.mark.parametrize("end_time", [
    pytest.param(42, id="int"),
    pytest.param(True, id="bool"),
    pytest.param(1.5, id="float"),
    pytest.param([END], id="list"),
    pytest.param({"at": END}, id="dict"),
])
def test_history_bad_end_time_types_refused(tmp_path, end_time):
    outcome, info = run_case(
        tmp_path, hist_routes([]), params=_hist_params(end_time=end_time))
    assert_refused(outcome, info, "bad_params")


@pytest.mark.parametrize("params", [
    pytest.param(
        {"entity_ids": [ID_A], "hours": 1,
         "end_time": "0001-01-01T00:00:00Z"}, id="underflow-1h"),
    pytest.param(
        {"entity_ids": [ID_A], "hours": 2,
         "end_time": "0001-01-01T01:00:00Z"}, id="underflow-2h"),
    pytest.param(
        {"entity_ids": [ID_A], "hours": 168,
         "end_time": "0001-01-01T00:00:00Z"}, id="underflow-168h"),
])
def test_history_start_before_year_1_refused(tmp_path, params):
    outcome, info = run_case(tmp_path, hist_routes([]), params=params)
    assert_refused(outcome, info, "bad_params")


def test_history_start_exactly_at_year_1_accepted(tmp_path):
    path = hist_path("0001-01-01T00:00:00Z", [ID_A],
                     end="0001-01-01T01:00:00Z")
    outcome, info = run_case(
        tmp_path, hist_routes([], path=path),
        params={"entity_ids": [ID_A], "hours": 1,
                "end_time": "0001-01-01T01:00:00Z"})
    assert outcome.exit_code == 0, outcome.envelope
    assert request_targets(info) == [("GET", path)]


@pytest.mark.parametrize("params", [
    pytest.param({}, id="both-missing"),
    pytest.param({"entity_ids": [ID_A]}, id="hours-missing"),
    pytest.param({"hours": 1}, id="entity-ids-missing"),
])
def test_history_missing_required_params_refused(tmp_path, params):
    outcome, info = run_case(tmp_path, hist_routes([]), params=params)
    assert_refused(outcome, info, "bad_params")


# --- label/token refusal order ---------------------------------------------------


@pytest.mark.parametrize("label", [
    pytest.param(TOKEN, id="exact"),
    pytest.param("pre " + TOKEN + " post", id="embedded"),
    pytest.param(TOKEN + "x", id="prefixed"),
])
def test_history_label_containing_token_refused(tmp_path, label):
    outcome, info = run_case(
        tmp_path, hist_routes([]), params=_hist_params(label=label))
    assert_refused(outcome, info, "bad_params")
    assert "label" in error_message(outcome).lower()
    assert_no_token(outcome, info)
    # A label with only part of the token is accepted once reached.
    outcome, _i = run_case(
        tmp_path, hist_routes([]),
        params=_hist_params(label="note " + TOKEN[:10]))
    assert outcome.exit_code == 0, outcome.envelope
    assert outcome.envelope["label"] == "note " + TOKEN[:10]


def test_history_label_check_precedes_entity_id_check(tmp_path):
    outcome, info = run_case(
        tmp_path, hist_routes([]),
        params=_hist_params(entity_ids=[], label=TOKEN))
    assert_refused(outcome, info, "bad_params")
    assert "label" in error_message(outcome).lower()


def test_history_id_containing_lowercase_token_refused(tmp_path):
    planted = "plantedlowertokenpart"
    for entity_id in ("sensor." + planted, "sensor.x" + planted + "y"):
        outcome, info = run_case(
            tmp_path, hist_routes([]), token=planted,
            params=_hist_params(entity_ids=[entity_id]))
        assert_refused(outcome, info, "bad_params")
        assert planted not in envelope.serialize(outcome.envelope)
    # The same shape without the token is accepted.
    outcome, info = run_case(
        tmp_path,
        hist_routes([], path=hist_path(
            "2026-12-01T00:00:00Z", ["sensor.plantedlowertokenpar"])),
        token=planted,
        params=_hist_params(entity_ids=["sensor.plantedlowertokenpar"]))
    assert outcome.exit_code == 0, outcome.envelope


def test_history_preparation_precedes_every_param_check(tmp_path):
    # Insecure TLS wins over a token label and bad ids.
    outcome, info = run_case(
        tmp_path, hist_routes([]),
        config={"tls": {"insecure": True}},
        params=_hist_params(entity_ids=[], label=TOKEN))
    assert_refused(outcome, info, "config_invalid")
    assert "TLS" in error_message(outcome)
    # Bad domains win over bad entity ids (handler-level param checks;
    # runner-enforced bounds like hours are checked by the runner first).
    outcome, info = run_case(
        tmp_path, hist_routes([]), config={"domains": "!!bad"},
        params=_hist_params(entity_ids=[]))
    assert_refused(outcome, info, "config_invalid")
    assert "domains" in error_message(outcome)
    # A malformed token wins over the label check (format comes first).
    bad = "bad token with spaces"
    outcome, info = run_case(
        tmp_path, hist_routes([]), token=bad,
        params=_hist_params(label=bad))
    assert_refused(outcome, info, "secret_unreadable")


def test_history_entity_id_check_precedes_window_check(tmp_path):
    outcome, info = run_case(
        tmp_path, hist_routes([]),
        params=_hist_params(entity_ids=["light.demo_a"],
                            end_time="not-a-time"))
    assert_refused(outcome, info, "bad_params")
    assert "entity_ids" in error_message(outcome)


# --- upstream failures ------------------------------------------------------------


@pytest.mark.parametrize("status,code", [
    (401, "upstream_auth"), (403, "upstream_auth"),
    (404, "upstream_unexpected"), (500, "upstream_unexpected"),
    (201, "upstream_unexpected"), (204, "upstream_unexpected"),
    (302, "upstream_unexpected"),
])
def test_history_status_failures(tmp_path, status, code):
    headers = {"Location": "/elsewhere"} if status == 302 else {}
    body = b'{"message":"' + TOKEN.encode() + b'"}'
    routes = hist_routes([], status=status, body=body, headers=headers)
    outcome, info = run_case(
        tmp_path, routes, params=_hist_params(label="x"))
    assert outcome.exit_code == 1
    assert outcome.envelope["error"]["code"] == code
    assert "saved" not in outcome.envelope
    assert request_targets(info) == [
        ("GET", hist_path("2026-12-01T00:00:00Z", [ID_A]))]
    assert info["requests"][0].headers["authorization"] == (
        "Bearer " + TOKEN)
    assert saved_files(info) == []
    assert_no_token(outcome, info)


@pytest.mark.parametrize("status", [201, 202])
def test_history_non_200_2xx_with_valid_list_body_fails(tmp_path, status):
    # A valid history list body must not rescue a non-200 2xx status:
    # this separates the status check from the root-type check.
    payload = [[hrow("21.5", "2026-12-01T00:10:00Z", ID_A)]]
    routes = hist_routes(payload, status=status)
    outcome, info = run_case(
        tmp_path, routes, params=_hist_params(label="x"))
    assert outcome.exit_code == 1
    assert outcome.envelope["error"]["code"] == "upstream_unexpected"
    assert "saved" not in outcome.envelope
    assert request_targets(info) == [
        ("GET", hist_path("2026-12-01T00:00:00Z", [ID_A]))]
    assert saved_files(info) == []
    assert_no_token(outcome, info)


@pytest.mark.parametrize("body", [b"this is not json", b"{broken", b""])
def test_history_non_json_body_fails(tmp_path, body):
    outcome, info = run_case(
        tmp_path, hist_routes([], body=body), params=_hist_params())
    assert outcome.exit_code == 1
    assert outcome.envelope["error"]["code"] == "upstream_unexpected"
    assert len(info["requests"]) == 1
    assert saved_files(info) == []


@pytest.mark.parametrize("body", [b"{}", b'"text"', b"42", b"null", b"true"])
def test_history_wrong_root_fails(tmp_path, body):
    outcome, info = run_case(
        tmp_path, hist_routes([], body=body), params=_hist_params())
    assert outcome.exit_code == 1
    assert outcome.envelope["error"]["code"] == "upstream_unexpected"
    assert len(info["requests"]) == 1
    assert saved_files(info) == []


def test_history_oversized_body_fails_without_saving(tmp_path):
    big = "x" * (8 * 1024 * 1024 + 1024)
    payload = [[hrow(big, "2026-12-01T00:10:00Z", ID_A)]]
    outcome, info = run_case(
        tmp_path, hist_routes(payload), params=_hist_params())
    assert outcome.exit_code == 1
    assert outcome.envelope["error"]["code"] == "upstream_unexpected"
    assert len(info["requests"]) == 1
    assert saved_files(info) == []
    assert_no_token(outcome, info)


# --- direct handler: tuple conversion and the shaped-size rule ------------------


class _FakeResponse:
    status = 200

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class _FakeSession:
    def __init__(self, payload):
        self.payload = payload
        self.paths = []
        self.headers = None
        self.cleared = False
        self.closed = False

    def get(self, path, headers=None):
        self.paths.append(path)
        self.headers = headers
        return _FakeResponse(self.payload)

    def clear_auth(self):
        self.cleared = True

    def close(self):
        self.closed = True


class _FakeCtx:
    def __init__(self, session):
        self.session = session
        self.config = {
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
        return self.session

    def now(self):
        return datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)


def test_history_tuple_entity_ids_become_a_list_directly():
    payload = [[hrow("1", "2026-12-01T00:10:00Z", ID_A)]]
    session = _FakeSession(payload)
    result = HomeAssistant().history(
        _FakeCtx(session),
        {"entity_ids": (ID_B, ID_A), "hours": 1, "end_time": END})
    assert session.paths == [
        hist_path("2026-12-01T00:00:00Z", [ID_B, ID_A])]
    assert session.headers == {"Authorization": "Bearer " + TOKEN}
    assert session.cleared is True and session.closed is True
    assert result.data["summary"] == {"samples_total": 1}
    assert result.source == {}
    assert result.save == "history"
    assert result.paging.command == "get"
    assert tuple(result.paging.lists) == ("samples",)
    assert tuple(result.warnings) == ()


def test_history_shaped_result_over_31mib_is_refused_directly():
    # Through the runner the 8 MiB body cap binds first; drive the
    # handler with a stub session to pin the shaped-size rule.
    huge = "x" * (31 * 1024 * 1024 + 4096)
    payload = [[hrow(huge, "2026-12-01T00:10:00Z", ID_A)]]
    session = _FakeSession(payload)
    with pytest.raises(sdk.CommandError) as caught:
        HomeAssistant().history(
            _FakeCtx(session),
            {"entity_ids": [ID_A], "hours": 1, "end_time": END})
    assert caught.value.code == "upstream_unexpected"
    assert session.cleared is True and session.closed is True
    assert TOKEN not in caught.value.reason


# --- snapshot and history saves side by side --------------------------------------


def test_snapshot_and_history_saves_side_by_side(tmp_path):
    from housesitter.core import http as http_core

    config_body = _json_body({
        "version": "2026.1.0", "time_zone": "Europe/Example_City"})
    states_body = _json_body([{
        "entity_id": ID_A, "state": "21.5",
        "attributes": {"friendly_name": "Demo A"},
        "last_changed": "2026-12-01T00:10:00Z",
        "last_updated": "2026-12-01T00:10:00Z",
        "context": {"id": "ctx-example-1", "user_id": "user-example-1"},
    }])
    hist = hist_path("2026-12-01T00:00:00Z", [ID_A])
    routes = {
        ("GET", "/api/config"): Canned(status=200, body=config_body),
        ("GET", "/api/states"): Canned(status=200, body=states_body),
        ("GET", hist): Canned(
            status=200,
            body=_json_body([[hrow("21.5", "2026-12-01T00:10:00Z", ID_A)]])),
    }
    server = ScriptedServer(canned_handler(routes))
    home = tempfile.mkdtemp(dir=tmp_path)
    try:
        secrets_dir = Path(home) / ".config" / "housesitter" / "secrets"
        secrets_dir.mkdir(parents=True, exist_ok=True)
        secret_path = secrets_dir / "ha_token"
        secret_path.write_text(TOKEN, encoding="utf-8")
        os.chmod(secret_path, 0o600)
        (Path(home) / ".config" / "housesitter" / "config.json").write_text(
            json.dumps({
                "housesitter": {"identifiers": "full"},
                "modules": {"home_assistant": {
                    "base_url": f"https://192.0.2.1:{server.port}",
                    "token_secret": "ha_token", "tls": {},
                    "request_timeout_s": 15, "enabled": True}},
            }), encoding="utf-8")

        def factory(scheme, host, port, **kwargs):
            return http_core.Client(
                "http", "127.0.0.1", server.port,
                allow=kwargs.get("allow"),
                default_timeout_s=kwargs.get("default_timeout_s"))

        registry = Registry.from_classes([HomeAssistant])

        def run(full_name, params):
            return runner.run_command(
                full_name, params, registry=registry,
                env={"HOME": home}, client_factory=factory,
                log_stream=io.StringIO())

        snap = run("housesitter.home_assistant.snapshot", {})
        assert snap.exit_code == 0, snap.envelope
        hist_out = run(
            "housesitter.home_assistant.history",
            {"entity_ids": [ID_A], "hours": 1, "end_time": END})
        assert hist_out.exit_code == 0, hist_out.envelope
        snap_id = snap.envelope["saved"]
        hist_id = hist_out.envelope["saved"]
        assert snap_id.startswith("snapshot_")
        assert hist_id.startswith("history_")
        data_dir = (Path(home) / ".local" / "share" / "housesitter"
                    / "home_assistant")
        snap_saved = json.loads((data_dir / (snap_id + ".json"))
                                .read_text(encoding="utf-8"))
        hist_saved = json.loads((data_dir / (hist_id + ".json"))
                                .read_text(encoding="utf-8"))
        assert snap_saved["data"]["summary"] == {"entities_total": 1}
        assert "entities" in snap_saved["data"]
        assert hist_saved["data"]["summary"] == {"samples_total": 1}
        assert "samples" in hist_saved["data"]
        names = sorted(p.name for p in data_dir.iterdir()
                       if p.suffix == ".json"
                       and p.name != "activity.json")
        assert names == sorted([snap_id + ".json", hist_id + ".json"])
    finally:
        server.close()


# --- plain HTTP opt-in ------------------------------------------------------------

HTTP_WARNING = (
    "plain HTTP: the Home Assistant token and data cross the network "
    "unencrypted"
)
HTTP_OFF_MESSAGE = (
    "Plain HTTP is off. Use an HTTPS address, or set allow_http to true "
    "to accept the risk."
)


def test_history_over_http_warns_first_and_saves(tmp_path):
    payload = [[hrow("21.5", "2026-12-01T00:10:00Z", ID_A), "junk-row"]]
    outcome, info = run_case(
        tmp_path, hist_routes(payload),
        config={"base_url": "http://192.0.2.1:8123",
                "allow_http": True},
        params=_hist_params())
    assert outcome.exit_code == 0, outcome.envelope
    assert outcome.envelope["data"]["summary"] == {"samples_total": 1}
    assert outcome.envelope["warnings"] == [
        HTTP_WARNING, "invalid history rows skipped: 1"]
    assert info["factory_calls"] == [
        {"scheme": "http", "host": "192.0.2.1", "port": 8123}]
    assert info["requests"][0].headers["authorization"] == (
        "Bearer " + TOKEN)
    assert info["saved_obj"]["warnings"] == outcome.envelope["warnings"]
    assert_no_token(outcome, info)


def test_history_http_without_opt_in_refused(tmp_path):
    outcome, info = run_case(
        tmp_path, hist_routes([]),
        config={"base_url": "http://192.0.2.1:8123"},
        params=_hist_params())
    assert_refused(outcome, info, "config_invalid")
    assert error_message(outcome) == HTTP_OFF_MESSAGE
    assert_no_token(outcome, info)


def test_history_http_opt_in_with_tls_settings_refused(tmp_path):
    outcome, info = run_case(
        tmp_path, hist_routes([]),
        config={"base_url": "http://192.0.2.1:8123",
                "allow_http": True,
                "tls": {"server_hostname": "ha.example.invalid"}},
        params=_hist_params())
    assert_refused(outcome, info, "config_invalid")
    assert error_message(outcome) == "TLS settings need an HTTPS address."


def test_history_https_ignores_allow_http_opt_in(tmp_path):
    outcome, info = run_case(
        tmp_path, hist_routes([]),
        config={"allow_http": True},
        params=_hist_params())
    assert outcome.exit_code == 0, outcome.envelope
    assert outcome.envelope["warnings"] == []
    assert info["factory_calls"][0]["scheme"] == "https"
