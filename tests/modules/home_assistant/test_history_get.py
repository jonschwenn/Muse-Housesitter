"""End-to-end tests for ``get`` on saved history results.

A real ``history`` (or ``snapshot``) is taken through
``runner.run_command`` against a loopback ScriptedServer, then read
back through ``housesitter.home_assistant.get`` in the same HOME.
Pins whole and section reads, refusal order, kind routing by id
prefix, strict revalidation of damaged saves, warning filtering
per kind, identifier omission, and large-result paging replayed
through ``more``.
"""

from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core.helpers import Canned, ScriptedServer, canned_handler  # noqa: E402
from housesitter.core import envelope, runner  # noqa: E402
from housesitter.core.registry import Registry  # noqa: E402
from housesitter.modules.home_assistant import HomeAssistant  # noqa: E402

TOKEN = "PLANTED-SECRET-ha-token-0123456789abcdef"
END = "2026-12-01T01:00:00Z"
START = "2026-12-01T00:00:00Z"
ID_A = "sensor.demo_room_temperature"
ID_B = "binary_sensor.demo_door"
NOT_FOUND_TEXT = "That saved result was not found."


def _json_body(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


def hist_path(start, ids, end=END):
    return (
        f"/api/history/period/{start}"
        f"?filter_entity_id={','.join(ids)}"
        f"&end_time={end}&minimal_response&no_attributes"
    )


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


def srow(entity_id="sensor.demo_a", state="1"):
    return {
        "entity_id": entity_id,
        "state": state,
        "attributes": {"friendly_name": "Demo A",
                         "unit_of_measurement": "°C"},
        "last_changed": "2026-12-01T00:10:00Z",
        "last_updated": "2026-12-01T00:10:00Z",
        "context": {"id": "ctx-example-1", "user_id": "user-example-1"},
    }


def _ts(sec):
    minutes, seconds = divmod(sec, 60)
    return f"2026-12-01T00:{minutes:02d}:{seconds:02d}Z"


def _large_payload(count=3000):
    series_a = []
    series_b = []
    for i in range(count // 2):
        series_a.append(hrow(f"a-{i:04d}", _ts(i),
                             ID_A if i == 0 else None))
        series_b.append(hrow(f"b-{i:04d}", _ts(i),
                             ID_B if i == 0 else None))
    return [series_a, series_b]


class HistHome:
    """One temp HOME + loopback server kept across history and get."""

    def __init__(self, tmp_path, identifiers="full", token=TOKEN):
        from housesitter.core import http as http_core

        self.routes: dict = {
            ("GET", "/api/config"): Canned(
                status=200,
                body=_json_body({"version": "2026.1.0",
                                   "time_zone": "Europe/Example_City"}),
            ),
            ("GET", "/api/states"): Canned(
                status=200, body=_json_body([srow()])),
        }
        self.server = ScriptedServer(canned_handler(self.routes))
        self.home = tempfile.mkdtemp(dir=tmp_path)
        self.token = token
        base_config = {
            "base_url": f"https://192.0.2.1:{self.server.port}",
            "token_secret": "ha_token",
            "tls": {},
            "request_timeout_s": 15,
        }
        secrets_dir = Path(self.home) / ".config" / "housesitter" / "secrets"
        secrets_dir.mkdir(parents=True, exist_ok=True)
        self.secret_path = secrets_dir / "ha_token"
        self.secret_path.write_text(token, encoding="utf-8")
        os.chmod(self.secret_path, 0o600)
        self.config_path = (
            Path(self.home) / ".config" / "housesitter" / "config.json")
        self.config_path.write_text(
            json.dumps({
                "housesitter": {"identifiers": identifiers},
                "modules": {"home_assistant": dict(
                    base_config, enabled=True)},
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

    def run_history(self, payload, ids, label=None):
        path = hist_path(START, ids)
        self.routes[("GET", path)] = Canned(
            status=200, body=_json_body(payload))
        params = {"entity_ids": list(ids), "hours": 1, "end_time": END}
        if label is not None:
            params["label"] = label
        outcome = self.run("housesitter.home_assistant.history", params)
        assert outcome.exit_code == 0, outcome.envelope
        return outcome

    def run_snapshot(self, label=None):
        params = {} if label is None else {"label": label}
        outcome = self.run("housesitter.home_assistant.snapshot", params)
        assert outcome.exit_code == 0, outcome.envelope
        return outcome

    def get_history(self, saved_id, **extra):
        params = {"id": saved_id}
        params.update(extra)
        return self.run("housesitter.home_assistant.get", params)

    def request_count(self):
        return len(self.server.requests)

    def module_dir(self):
        return (Path(self.home) / ".local" / "share" / "housesitter"
                / "home_assistant")

    def saved_path(self, saved_id):
        return self.module_dir() / (saved_id + ".json")

    def load_saved(self, saved_id):
        path = self.saved_path(saved_id)
        return json.loads(path.read_text(encoding="utf-8")), path

    def rewrite_config(self, **updates):
        doc = json.loads(self.config_path.read_text(encoding="utf-8"))
        doc["modules"]["home_assistant"].update(updates)
        self.config_path.write_text(json.dumps(doc), encoding="utf-8")

    def saved_file_names(self):
        root = self.module_dir()
        if not root.is_dir():
            return []
        return sorted(p.name for p in root.iterdir() if p.is_file())

    def close(self):
        self.server.close()


def _typical_payload():
    return [
        [
            hrow("21.5", "2026-12-01T00:05:00Z", ID_A),
            hrow("21.6", "2026-12-01T01:25:00+01:00", None),
            "junk-row",
            hrow(42, "2026-12-01T00:50:00.123456789Z", None),
        ],
        [
            hrow("off", "2026-12-01T00:10:00Z", ID_B),
            hrow("on", "2026-12-01T00:40:00.500000Z", None),
        ],
        "junk-series",
        [hrow("dupe", "2026-12-01T00:15:00Z", ID_A)],
    ]


def _expected_samples():
    return [
        {"entity_id": ID_A, "at": "2026-12-01T00:05:00Z", "state": "21.5"},
        {"entity_id": ID_B, "at": "2026-12-01T00:10:00Z", "state": "off"},
        {"entity_id": ID_A, "at": "2026-12-01T00:25:00Z", "state": "21.6"},
        {"entity_id": ID_B, "at": "2026-12-01T00:40:00.500000Z",
         "state": "on"},
        {"entity_id": ID_A, "at": "2026-12-01T00:50:00.123456Z",
         "state": None},
    ]


_EXPECTED_WARNINGS = [
    "invalid history rows skipped: 1",
    "invalid history series skipped: 2",
]


def _typical_home(tmp_path, identifiers="full"):
    home = HistHome(tmp_path, identifiers=identifiers)
    outcome = home.run_history(_typical_payload(), [ID_A, ID_B],
                               label="saved history")
    if identifiers == "full":
        assert outcome.envelope["data"]["samples"] == _expected_samples()
    assert outcome.envelope["warnings"] == _EXPECTED_WARNINGS
    return home, outcome


def assert_error(outcome, code, message=None):
    assert outcome.exit_code == 1, outcome.envelope
    assert outcome.envelope["ok"] is False
    assert outcome.envelope["error"]["code"] == code
    if message is not None:
        assert outcome.envelope["error"]["message"] == message
    assert not outcome.envelope.get("saved")


def assert_not_found(outcome):
    assert_error(outcome, "not_found", NOT_FOUND_TEXT)


# --- whole and section reads ---------------------------------------------------


def test_history_get_whole_read_round_trip(tmp_path):
    home, hist = _typical_home(tmp_path)
    try:
        saved_id = hist.envelope["saved"]
        assert saved_id.startswith("history_")
        saved, _path = home.load_saved(saved_id)
        requests_after = home.request_count()
        factory_after = len(home.factory_calls)
        files_after = home.saved_file_names()
        out = home.get_history(saved_id)
        assert out.exit_code == 0, out.envelope
        assert out.envelope["data"] == saved["data"]
        assert out.envelope["data"] == {
            "samples": _expected_samples(),
            "summary": {"samples_total": 5},
            "start_time": START,
            "end_time": END,
        }
        assert out.envelope["source"] == {}
        assert out.envelope["label"] == "saved history"
        assert out.envelope["collected_at"] == saved["collected_at"]
        assert out.envelope["warnings"] == _EXPECTED_WARNINGS
        assert out.envelope["truncated"] is False
        assert out.envelope["more"] is None
        assert not out.envelope.get("saved")
        for sample in out.envelope["data"]["samples"]:
            assert list(sample) == ["entity_id", "at", "state"]
        # Repeated entity ids are normal in history.
        assert [s["entity_id"] for s in out.envelope["data"]["samples"]] == [
            ID_A, ID_B, ID_A, ID_B, ID_A]
        assert home.request_count() == requests_after
        assert len(home.factory_calls) == factory_after
        assert home.saved_file_names() == files_after
    finally:
        home.close()


def test_history_get_section_reads_and_past_the_end(tmp_path):
    home, hist = _typical_home(tmp_path)
    try:
        saved_id = hist.envelope["saved"]
        saved, _path = home.load_saved(saved_id)
        requests_after = home.request_count()
        samples = _expected_samples()
        for offset in (0, 1, 4, 5, 99):
            out = home.get_history(saved_id, section="samples",
                                   offset=offset)
            assert out.exit_code == 0, out.envelope
            assert out.envelope["data"] == {"samples": samples[offset:]}
            assert out.envelope["source"] == {}
            assert out.envelope["label"] == "saved history"
            assert out.envelope["collected_at"] == saved["collected_at"]
            assert out.envelope["warnings"] == _EXPECTED_WARNINGS
            assert out.envelope["more"] is None
        # Section with no offset param at all reads from zero.
        out = home.get_history(saved_id, section="samples")
        assert out.exit_code == 0
        assert out.envelope["data"] == {"samples": samples}
        assert home.request_count() == requests_after
    finally:
        home.close()


def test_history_get_empty_result(tmp_path):
    home = HistHome(tmp_path)
    try:
        hist = home.run_history([], [ID_A])
        saved_id = hist.envelope["saved"]
        out = home.get_history(saved_id)
        assert out.exit_code == 0, out.envelope
        assert out.envelope["data"] == {
            "samples": [], "summary": {"samples_total": 0},
            "start_time": START, "end_time": END}
        assert out.envelope["source"] == {}
        assert "label" not in out.envelope or not out.envelope.get("label")
        page = home.get_history(saved_id, section="samples", offset=3)
        assert page.exit_code == 0
        assert page.envelope["data"] == {"samples": []}
    finally:
        home.close()


# --- refusal order, kind routing, no token ------------------------------------


def test_history_get_refusal_order_and_section_mismatches(tmp_path):
    home, hist = _typical_home(tmp_path)
    try:
        saved_id = hist.envelope["saved"]
        snap = home.run_snapshot(label="snap")
        snap_id = snap.envelope["saved"]
        requests_after = home.request_count()
        # Offset without a section: bad_params before loading, whatever
        # the id (good, missing, or nonsense).
        for bad in (saved_id, snap_id, "nonsense",
                    "history_20260101T000000Z_ab12",
                    "snapshot_20260101T000000Z_ab12"):
            out = home.get_history(bad, offset=1)
            assert_error(out, "bad_params")
            out = home.get_history(bad, offset=99)
            assert_error(out, "bad_params")
        # Offset zero without a section is the whole read.
        out = home.get_history(saved_id, offset=0)
        assert out.exit_code == 0
        # Wrong section for the kind, both ways, with and without offset.
        for params in ({"section": "entities"},
                       {"section": "entities", "offset": 0},
                       {"section": "entities", "offset": 2}):
            assert_error(home.get_history(saved_id, **params), "bad_params")
            assert_error(home.get_history(snap_id, section="samples",
                        offset=params.get("offset", 0)), "bad_params")
        # A missing save reports not_found before the section check.
        assert_not_found(home.get_history(
            "history_20260101T000000Z_ab12", section="entities"))
        assert_not_found(home.get_history(
            "snapshot_20260101T000000Z_ab12", section="samples"))
        assert home.request_count() == requests_after
    finally:
        home.close()


def test_history_get_kind_prefixes_and_missing_ids(tmp_path):
    home, hist = _typical_home(tmp_path)
    try:
        requests_after = home.request_count()
        for bad_id in ("nonsense", "", "history", "snapshot",
                       "historyx_20260101T000000Z_ab12",
                       "snapshotx_20260101T000000Z_ab12",
                       "HISTORY_20260101T000000Z_ab12",
                       "SNAPSHOT_20260101T000000Z_ab12",
                       "history_20260101T000000Z_ab12",
                       "snapshot_20260101T000000Z_ab12",
                       "history_not-a-store-id",
                       "snapshot_not-a-store-id"):
            assert_not_found(home.get_history(bad_id))
            assert_not_found(home.get_history(
                bad_id, section="samples", offset=0))
        assert home.request_count() == requests_after
    finally:
        home.close()


def test_history_get_save_copied_under_another_kind_name(tmp_path):
    home, hist = _typical_home(tmp_path)
    try:
        snap = home.run_snapshot(label="snap")
        snap_id = snap.envelope["saved"]
        hist_id = hist.envelope["saved"]
        hist_saved, _ = home.load_saved(hist_id)
        snap_saved, _ = home.load_saved(snap_id)
        # History content under a snapshot name (and vice versa) must
        # fail revalidation for the kind named by the prefix: routing
        # follows the prefix, never sniffed content.
        fake_snap = "snapshot_20260101T000000Z_ab12"
        fake_hist = "history_20260101T000000Z_cd34"
        home.saved_path(fake_snap).write_text(
            json.dumps(hist_saved), encoding="utf-8")
        home.saved_path(fake_hist).write_text(
            json.dumps(snap_saved), encoding="utf-8")
        assert_not_found(home.get_history(fake_snap))
        assert_not_found(home.get_history(fake_snap, section="entities"))
        assert_not_found(home.get_history(fake_hist))
        assert_not_found(home.get_history(fake_hist, section="samples"))
        # The same content under a same-kind name reads back fine.
        same_hist = "history_20260101T000000Z_ef56"
        home.saved_path(same_hist).write_text(
            json.dumps(hist_saved), encoding="utf-8")
        out = home.get_history(same_hist)
        assert out.exit_code == 0, out.envelope
        assert out.envelope["data"]["samples"] == _expected_samples()
    finally:
        home.close()


def test_history_get_needs_no_token_domains_or_tls(tmp_path):
    home, hist = _typical_home(tmp_path)
    try:
        saved_id = hist.envelope["saved"]
        requests_after = home.request_count()
        factory_after = len(home.factory_calls)
        home.secret_path.unlink()
        home.rewrite_config(domains="!!not-valid!!",
                            tls={"insecure": True})
        out = home.get_history(saved_id)
        assert out.exit_code == 0, out.envelope
        assert out.envelope["data"]["summary"] == {"samples_total": 5}
        page = home.get_history(saved_id, section="samples", offset=3)
        assert page.exit_code == 0, page.envelope
        assert len(page.envelope["data"]["samples"]) == 2
        assert home.request_count() == requests_after
        assert len(home.factory_calls) == factory_after
    finally:
        home.close()


# --- damaged saves ---------------------------------------------------------------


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

    def first_sample(saved):
        return saved["data"]["samples"][0]

    cases = {
        "data_missing": del_path("data"),
        "data_not_dict": set_path("data", value=[]),
        "samples_missing": del_path("data", "samples"),
        "samples_not_list": set_path("data", "samples", value={}),
        "samples_string": set_path("data", "samples", value="x"),
        "summary_missing": del_path("data", "summary"),
        "summary_not_dict": set_path("data", "summary", value=[]),
        "start_missing": del_path("data", "start_time"),
        "start_none": set_path("data", "start_time", value=None),
        "start_int": set_path("data", "start_time", value=42),
        "start_offset_form": set_path(
            "data", "start_time", value="2026-12-01T00:00:00+00:00"),
        "start_fraction_form": set_path(
            "data", "start_time", value="2026-12-01T00:00:00.500000Z"),
        "start_fraction_short": set_path(
            "data", "start_time", value="2026-12-01T00:00:00.5Z"),
        "start_unreal_day": set_path(
            "data", "start_time", value="2026-02-30T00:00:00Z"),
        "start_unreal_month": set_path(
            "data", "start_time", value="2026-13-01T00:00:00Z"),
        "start_unreal_hour": set_path(
            "data", "start_time", value="2026-12-01T24:00:00Z"),
        "start_unreal_second": set_path(
            "data", "start_time", value="2026-12-01T00:00:60Z"),
        "start_nondigit": set_path(
            "data", "start_time", value="２０２６-12-01T00:00:00Z"),
        "start_padded": set_path(
            "data", "start_time", value=" 2026-12-01T00:00:00Z"),
        "start_trailing_newline": set_path(
            "data", "start_time", value="2026-12-01T00:00:00Z\n"),
        "start_garbage": set_path("data", "start_time", value="not-a-time"),
        "start_equals_end": set_path("data", "start_time", value=END),
        "start_after_end": set_path(
            "data", "start_time", value="2026-12-01T02:00:00Z"),
        "end_missing": del_path("data", "end_time"),
        "end_none": set_path("data", "end_time", value=None),
        "end_int": set_path("data", "end_time", value=42),
        "end_offset_form": set_path(
            "data", "end_time", value="2026-12-01T01:00:00+00:00"),
        "end_fraction_form": set_path(
            "data", "end_time", value="2026-12-01T01:00:00.500000Z"),
        "end_unreal": set_path(
            "data", "end_time", value="2026-02-30T01:00:00Z"),
        "end_before_start": set_path(
            "data", "end_time", value="2026-11-30T23:59:59Z"),
        "source_missing": del_path("source"),
        "source_not_dict": set_path("source", value="x"),
        "source_none": set_path("source", value=None),
        "source_list": set_path("source", value=[]),
        "sample_not_dict": lambda s: s["data"]["samples"].append("junk"),
        "sample_list": lambda s: s["data"]["samples"].append([1]),
        "id_missing": lambda s: first_sample(s).pop("entity_id"),
        "id_none": lambda s: first_sample(s).update(entity_id=None),
        "id_int": lambda s: first_sample(s).update(entity_id=42),
        "id_empty": lambda s: first_sample(s).update(entity_id=""),
        "id_upper_domain": lambda s: first_sample(s).update(
            entity_id="Sensor.demo"),
        "id_upper_object": lambda s: first_sample(s).update(
            entity_id="sensor.Demo"),
        "id_no_dot": lambda s: first_sample(s).update(
            entity_id="sensor_demo"),
        "id_empty_object": lambda s: first_sample(s).update(
            entity_id="sensor."),
        "id_hyphen": lambda s: first_sample(s).update(
            entity_id="sensor.demo-x"),
        "id_leading_digit": lambda s: first_sample(s).update(
            entity_id="1sensor.demo"),
        "id_leading_dot": lambda s: first_sample(s).update(
            entity_id=".demo"),
        "id_over_128": lambda s: first_sample(s).update(
            entity_id="sensor." + "a" * 122),
        "at_missing": lambda s: first_sample(s).pop("at"),
        "at_none": lambda s: first_sample(s).update(at=None),
        "at_int": lambda s: first_sample(s).update(at=42),
        "at_offset_form": lambda s: first_sample(s).update(
            at="2026-12-01T00:05:00+00:00"),
        "at_fraction_nine": lambda s: first_sample(s).update(
            at="2026-12-01T00:05:00.123456789Z"),
        "at_fraction_short": lambda s: first_sample(s).update(
            at="2026-12-01T00:05:00.5Z"),
        "at_unreal": lambda s: first_sample(s).update(
            at="2026-02-30T00:05:00Z"),
        "at_garbage": lambda s: first_sample(s).update(at="not-a-time"),
        "at_padded": lambda s: first_sample(s).update(
            at=" 2026-12-01T00:05:00Z"),
        "state_int": lambda s: first_sample(s).update(state=42),
        "state_list": lambda s: first_sample(s).update(state=["x"]),
        "state_dict": lambda s: first_sample(s).update(state={"v": "x"}),
        "state_bool": lambda s: first_sample(s).update(state=True),
        "state_empty": lambda s: first_sample(s).update(state=""),
        "state_whitespace_only": lambda s: first_sample(s).update(
            state=" "),
        "state_padded": lambda s: first_sample(s).update(state=" x"),
        "state_trailing_space": lambda s: first_sample(s).update(
            state="x "),
        "state_double_space": lambda s: first_sample(s).update(
            state="a  b"),
        "state_tab": lambda s: first_sample(s).update(state="a\tb"),
        "state_newline": lambda s: first_sample(s).update(state="a\nb"),
        "state_control": lambda s: first_sample(s).update(state="a\x00b"),
        "state_bidi": lambda s: first_sample(s).update(state="a\u202eb"),
        "state_zero_width": lambda s: first_sample(s).update(
            state="a\u200bb"),
        "state_over_cap": lambda s: first_sample(s).update(
            state="s" * 129),
        "collected_missing": del_path("collected_at"),
        "collected_int": set_path("collected_at", value=42),
        "collected_shape": set_path(
            "collected_at", value="2026-01-01 00:00:00Z"),
        "collected_fraction": set_path(
            "collected_at", value="2026-01-01T00:00:00.5Z"),
        "collected_unreal": set_path(
            "collected_at", value="2026-02-30T00:00:00Z"),
        "collected_nondigit": set_path(
            "collected_at", value="２０２６-01-01T00:00:00Z"),
        "label_int": set_path("label", value=42),
        "label_list": set_path("label", value=["x"]),
        "label_over_200": set_path("label", value="L" * 201),
    }
    return cases


def test_history_get_every_damage_case_fails_whole_get(tmp_path):
    home, hist = _typical_home(tmp_path)
    try:
        saved_id = hist.envelope["saved"]
        original, path = home.load_saved(saved_id)
        for name, mutate in _damage_cases().items():
            saved = copy.deepcopy(original)
            mutate(saved)
            path.write_text(json.dumps(saved), encoding="utf-8")
            for params in ({"id": saved_id},
                           {"id": saved_id, "section": "samples",
                            "offset": 0},
                           {"id": saved_id, "section": "samples",
                            "offset": 2}):
                out = home.run("housesitter.home_assistant.get", params)
                assert out.exit_code == 1, (name, params, out.envelope)
                assert_not_found(out)
        # A non-dict saved root is damage too.
        path.write_text("[]", encoding="utf-8")
        assert_not_found(home.get_history(saved_id))
        # Damage is reported before the section-kind check.
        saved = copy.deepcopy(original)
        saved["data"]["samples"][0]["at"] = None
        path.write_text(json.dumps(saved), encoding="utf-8")
        assert_not_found(home.get_history(saved_id, section="entities"))
        # Restoring the file makes get succeed again.
        path.write_text(json.dumps(original), encoding="utf-8")
        out = home.get_history(saved_id)
        assert out.exit_code == 0, out.envelope
    finally:
        home.close()


def test_history_get_recomputed_totals_extra_keys_and_null_state(tmp_path):
    home, hist = _typical_home(tmp_path)
    try:
        saved_id = hist.envelope["saved"]
        saved, path = home.load_saved(saved_id)
        saved["data"]["summary"] = {
            "samples_total": 999, "entities_total": 5, "extra": "junk"}
        saved["data"]["extra_top"] = "junk"
        saved["extra_top"] = {"junk": True}
        saved["data"]["samples"][0]["extra_field"] = "evil"
        # History source contents are ignored; output source is {}.
        saved["source"] = {"ha_version": 42, "junk": "evil"}
        path.write_text(json.dumps(saved), encoding="utf-8")
        out = home.get_history(saved_id)
        assert out.exit_code == 0, out.envelope
        assert out.envelope["data"]["summary"] == {"samples_total": 5}
        assert set(out.envelope["data"]) == {
            "samples", "summary", "start_time", "end_time"}
        for sample in out.envelope["data"]["samples"]:
            assert list(sample) == ["entity_id", "at", "state"]
        assert out.envelope["source"] == {}
        text = envelope.serialize(out.envelope)
        assert "evil" not in text
        assert "junk" not in text

        # An empty summary dict is fine: the total is recomputed.
        saved["data"]["summary"] = {}
        path.write_text(json.dumps(saved), encoding="utf-8")
        out = home.get_history(saved_id)
        assert out.exit_code == 0
        assert out.envelope["data"]["summary"] == {"samples_total": 5}

        # Missing state and explicit null state both read back as None;
        # a 128-char entity id and a 128-char state are accepted.
        first = saved["data"]["samples"][0]
        del first["state"]
        saved["data"]["samples"][1]["state"] = None
        first["entity_id"] = "sensor." + "a" * 121
        assert len(first["entity_id"]) == 128
        saved["data"]["samples"][2]["state"] = "s" * 128
        path.write_text(json.dumps(saved), encoding="utf-8")
        out = home.get_history(saved_id)
        assert out.exit_code == 0, out.envelope
        samples = out.envelope["data"]["samples"]
        assert len(samples[0]["entity_id"]) == 128
        assert samples[0]["state"] is None
        assert samples[1]["state"] is None
        assert samples[2]["state"] == "s" * 128

        # Missing label and warnings pass through as absent/empty.
        del saved["label"]
        del saved["warnings"]
        saved["collected_at"] = "2026-01-02T03:04:05Z"
        path.write_text(json.dumps(saved), encoding="utf-8")
        out = home.get_history(saved_id)
        assert out.exit_code == 0, out.envelope
        assert out.envelope.get("label") is None
        assert out.envelope["collected_at"] == "2026-01-02T03:04:05Z"
        assert out.envelope["warnings"] == []
    finally:
        home.close()


# --- warning filters -------------------------------------------------------------


def test_history_get_warning_filtering(tmp_path):
    home, hist = _typical_home(tmp_path)
    try:
        saved_id = hist.envelope["saved"]
        saved, path = home.load_saved(saved_id)
        saved["warnings"] = [
            "invalid history rows skipped: 2",
            "bogus warning",
            "invalid state rows skipped: 9",
            "repeated state rows skipped: 1",
            "invalid history series skipped: 1",
            "invalid history rows skipped: 2",
            "invalid history rows skipped: 0",
            "invalid history rows skipped: 02",
            "invalid history rows skipped: 2 ",
            "invalid history rows skipped:2",
            "Invalid history rows skipped: 3",
            "invalid history rows skipped: 10",
            42,
            None,
            ["invalid history rows skipped: 9"],
            "invalid history series skipped: 10",
            "invalid history series skipped: 1",
        ]
        path.write_text(json.dumps(saved), encoding="utf-8")
        expected = [
            "invalid history rows skipped: 2",
            "invalid history series skipped: 1",
            "invalid history rows skipped: 10",
            "invalid history series skipped: 10",
        ]
        for params in ({"id": saved_id},
                       {"id": saved_id, "section": "samples", "offset": 0}):
            out = home.run("housesitter.home_assistant.get", params)
            assert out.exit_code == 0, out.envelope
            assert out.envelope["warnings"] == expected
        saved["warnings"] = "invalid history rows skipped: 4"
        path.write_text(json.dumps(saved), encoding="utf-8")
        out = home.get_history(saved_id)
        assert out.exit_code == 0
        assert out.envelope["warnings"] == []
    finally:
        home.close()


def test_history_get_repeats_plain_http_warning_and_drops_near_miss(
        tmp_path):
    http_warning = (
        "plain HTTP: the Home Assistant token and data cross the network "
        "unencrypted"
    )
    home, hist = _typical_home(tmp_path)
    try:
        saved_id = hist.envelope["saved"]
        saved, path = home.load_saved(saved_id)
        saved["warnings"] = [
            http_warning,
            http_warning + " ",
            http_warning.upper(),
            "bogus warning",
            "invalid history rows skipped: 2",
            http_warning,
        ]
        path.write_text(json.dumps(saved), encoding="utf-8")
        for params in ({"id": saved_id},
                       {"id": saved_id, "section": "samples",
                        "offset": 0}):
            out = home.run("housesitter.home_assistant.get", params)
            assert out.exit_code == 0, out.envelope
            assert out.envelope["warnings"] == [
                http_warning, "invalid history rows skipped: 2"]
    finally:
        home.close()


def test_snapshot_get_warning_filter_unchanged(tmp_path):
    home = HistHome(tmp_path)
    try:
        snap = home.run_snapshot(label="snap")
        snap_id = snap.envelope["saved"]
        saved, path = home.load_saved(snap_id)
        saved["warnings"] = [
            "invalid history rows skipped: 7",
            "invalid state rows skipped: 2",
            "repeated state rows skipped: 1",
            "invalid state rows skipped: 2",
            "invalid history series skipped: 3",
        ]
        path.write_text(json.dumps(saved), encoding="utf-8")
        out = home.get_history(snap_id)
        assert out.exit_code == 0, out.envelope
        assert out.envelope["warnings"] == [
            "invalid state rows skipped: 2",
            "repeated state rows skipped: 1",
        ]
        assert out.envelope["source"] == {
            "ha_version": "2026.1.0", "time_zone": "Europe/Example_City"}
        assert out.envelope["data"]["summary"] == {"entities_total": 1}
        assert_error(home.get_history(snap_id, section="samples"),
                     "bad_params")
    finally:
        home.close()


# --- identifiers -------------------------------------------------------------------


def test_identifiers_none_on_history_get_and_pages(tmp_path):
    home, hist = _typical_home(tmp_path, identifiers="none")
    try:
        for sample in hist.envelope["data"]["samples"]:
            assert "entity_id" not in sample
        saved_id = hist.envelope["saved"]
        # The saved copy keeps identifiers.
        assert ID_A in home.saved_path(saved_id).read_text(
            encoding="utf-8")
        for params in ({"id": saved_id},
                       {"id": saved_id, "section": "samples", "offset": 2}):
            out = home.run("housesitter.home_assistant.get", params)
            assert out.exit_code == 0, out.envelope
            text = envelope.serialize(out.envelope)
            assert ID_A not in text
            assert ID_B not in text
            for sample in out.envelope["data"]["samples"]:
                assert "entity_id" not in sample
    finally:
        home.close()


def _replay_more(home, first_outcome):
    """Follow ``more`` from a first page; return (samples, pages)."""
    seen = list(first_outcome.envelope["data"]["samples"])
    pages = [first_outcome]
    params = dict(first_outcome.envelope["more"]["params"])
    offsets = [params.get("offset")]
    for _ in range(60):
        page = home.run("housesitter.home_assistant.get", params)
        assert page.exit_code == 0, page.envelope
        assert envelope.measure(
            envelope.serialize(page.envelope)) <= envelope.BUDGET_BYTES
        assert page.envelope["data"]["samples"]
        pages.append(page)
        seen.extend(page.envelope["data"]["samples"])
        if page.envelope["more"] is None:
            break
        params = dict(page.envelope["more"]["params"])
        offsets.append(params.get("offset"))
    else:
        raise AssertionError("paging chain did not terminate")
    return seen, pages, offsets


def test_history_large_truncates_and_more_replays_every_sample(tmp_path):
    home = HistHome(tmp_path)
    try:
        hist = home.run_history(_large_payload(3000), [ID_A, ID_B])
        assert hist.envelope["truncated"] is True
        assert envelope.measure(
            envelope.serialize(hist.envelope)) <= envelope.BUDGET_BYTES
        more = hist.envelope["more"]
        assert more["command"] == "housesitter.home_assistant.get"
        assert more["params"]["section"] == "samples"
        assert more["params"]["id"] == hist.envelope["saved"]
        first_len = len(hist.envelope["data"]["samples"])
        assert more["params"]["offset"] == first_len
        assert more["remaining"] == {"samples": 3000 - first_len}
        saved_id = hist.envelope["saved"]
        saved, _path = home.load_saved(saved_id)
        assert len(saved["data"]["samples"]) == 3000
        assert saved["data"]["summary"] == {"samples_total": 3000}
        requests_after = home.request_count()
        seen, pages, offsets = _replay_more(home, hist)
        assert seen == saved["data"]["samples"]
        assert len(pages) >= 2
        # Section continuation offsets advance by each page's length.
        cumulative = first_len
        for page in pages[1:-1]:
            cumulative += len(page.envelope["data"]["samples"])
        expected_offsets = [first_len]
        running = first_len
        for page in pages[1:]:
            if page.envelope["more"] is not None:
                expected_offsets.append(
                    page.envelope["more"]["params"]["offset"])
                running = page.envelope["more"]["params"]["offset"]
        assert offsets[1:] == expected_offsets[1:]
        assert running + len(pages[-1].envelope["data"]["samples"]) == 3000
        assert cumulative == 3000 - len(pages[-1].envelope["data"]["samples"])
        # Every follow-up carries the saved id and the samples section.
        for page in pages[1:]:
            assert page.envelope["source"] == {}
            assert set(page.envelope["data"]) == {"samples"}
        assert home.request_count() == requests_after
    finally:
        home.close()


def test_history_get_whole_truncation_and_section_continuation(tmp_path):
    home = HistHome(tmp_path)
    try:
        hist = home.run_history(_large_payload(3000), [ID_A, ID_B])
        saved_id = hist.envelope["saved"]
        saved, _path = home.load_saved(saved_id)
        requests_after = home.request_count()
        # A whole get truncates like the collecting command did.
        full = home.get_history(saved_id)
        assert full.exit_code == 0, full.envelope
        assert full.envelope["truncated"] is True
        assert full.envelope["data"]["summary"] == {"samples_total": 3000}
        assert full.envelope["data"]["start_time"] == START
        assert full.envelope["data"]["end_time"] == END
        assert envelope.measure(
            envelope.serialize(full.envelope)) <= envelope.BUDGET_BYTES
        seen, _pages, _offsets = _replay_more(home, full)
        assert seen == saved["data"]["samples"]
        # A section read from a mid-list offset truncates and continues
        # from exactly that offset.
        start = 2500
        page = home.get_history(saved_id, section="samples", offset=start)
        assert page.exit_code == 0, page.envelope
        assert page.envelope["data"]["samples"] == (
            saved["data"]["samples"][start:start + len(
                page.envelope["data"]["samples"])])
        if page.envelope["truncated"]:
            assert page.envelope["more"]["params"]["offset"] == (
                start + len(page.envelope["data"]["samples"]))
            seen, _pages, _offsets = _replay_more(home, page)
            assert seen == saved["data"]["samples"][start:]
        assert home.request_count() == requests_after
    finally:
        home.close()


def test_identifiers_none_on_history_truncated_pages(tmp_path):
    home = HistHome(tmp_path, identifiers="none")
    try:
        hist = home.run_history(_large_payload(3000), [ID_A, ID_B])
        assert hist.envelope["truncated"] is True
        assert ID_A not in envelope.serialize(hist.envelope)
        page = home.run("housesitter.home_assistant.get",
                        dict(hist.envelope["more"]["params"]))
        assert page.exit_code == 0, page.envelope
        assert ID_A not in envelope.serialize(page.envelope)
        assert ID_B not in envelope.serialize(page.envelope)
        for sample in page.envelope["data"]["samples"]:
            assert "entity_id" not in sample
    finally:
        home.close()
