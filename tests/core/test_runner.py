"""Pin the invoke pipeline: params, context, handlers, policy, budget."""

from __future__ import annotations

import io
import json
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from housesitter import __version__, sdk
from housesitter.core import runner
from housesitter.core.config import Config, ModuleConfig
from housesitter.core.http import NotAllowed, UpstreamError
from housesitter.core.registry import Registry
from housesitter.core.store import StoreError

FIXED_NOW = datetime(2026, 11, 4, 15, 15, 0, tzinfo=timezone.utc)

PROBE_COMMAND = sdk.Command(
    name="probe",
    handler="probe",
    description="Probe the demo sensor.",
    required={"count": sdk.Param("integer", "How many.", minimum=1, maximum=10)},
    optional={
        "label": sdk.Param("string", "Note.", max_len=10),
        "mode": sdk.Param("string", "Mode.", enum=("a", "b"), default="a"),
        "flag": sdk.Param("boolean", "Flag."),
        "ratio": sdk.Param("number", "Ratio."),
        "tags": sdk.Param("array", "Tags."),
        "opts": sdk.Param("object", "Opts."),
    },
    fields=(sdk.Field("data.echo", "string"),),
)


def echo_handler(self, ctx, params):
    return sdk.Result(data={"echo": json.dumps(params, sort_keys=True)})


def make_probe_module(handler=echo_handler, module_id="demo_sensor"):
    return type(
        f"ProbeModule_{module_id}",
        (sdk.Module,),
        {
            "id": module_id,
            "title": "Demo sensor",
            "version": "0.1.0",
            "config": {},
            "http_allow": (),
            "commands": (PROBE_COMMAND,),
            "probe": handler,
        },
    )


def make_config(tmp_path: Path, module_id: str, **overrides) -> Config:
    settings = {
        "identifiers": "full",
        "retention": 500,
        "modules": {module_id: ModuleConfig(enabled=True, retention=500, settings={})},
    }
    settings.update(overrides)
    return Config(
        path=tmp_path / "config.json",
        secrets_dir=tmp_path / "secrets",
        identifiers=settings["identifiers"],
        retention=settings["retention"],
        modules=settings["modules"],
    )


def run(
    module_cls,
    full_name,
    raw,
    tmp_path: Path,
    *,
    config=None,
    identifiers="full",
    **kwargs,
):
    registry = Registry.from_classes([module_cls])
    if config is None:
        config = make_config(tmp_path, module_cls.id, identifiers=identifiers)
    stream = io.StringIO()
    outcome = runner.run_command(
        full_name,
        raw,
        registry=registry,
        env={"HOME": str(tmp_path)},
        config=config,
        now=lambda: FIXED_NOW,
        log_stream=stream,
        **kwargs,
    )
    return outcome, stream.getvalue()


def failed(outcome, code, module="demo_sensor"):
    assert outcome.exit_code == 1
    assert outcome.envelope["ok"] is False
    assert outcome.envelope["error"]["code"] == code
    assert outcome.error_module == module
    assert outcome.error_code == code
    line = runner.format_error_line(outcome)
    assert line.startswith(f"housesitter: {module}: {code}: ")
    assert len(line) < 400
    return line


def echo_data(outcome):
    assert outcome.exit_code == 0
    return json.loads(outcome.envelope["data"]["echo"])


class TestResolve:
    def test_unknown_command_is_not_found(self, tmp_path):
        outcome, _ = run(make_probe_module(), "housesitter.nope.snapshot", None, tmp_path)
        failed(outcome, "not_found", module="housesitter")
        assert "housesitter.nope.snapshot" in outcome.error_reason

    def test_disabled_module_is_config_invalid(self, tmp_path):
        module_cls = make_probe_module()
        config = make_config(
            tmp_path,
            module_cls.id,
            modules={module_cls.id: ModuleConfig(enabled=False, retention=500)},
        )
        outcome, _ = run(
            module_cls, "housesitter.demo_sensor.probe", {"count": 1}, tmp_path,
            config=config,
        )
        line = failed(outcome, "config_invalid")
        assert "is not enabled in the config" in line

    def test_config_load_failure_names_key(self, tmp_path):
        module_cls = make_probe_module()
        bad_home = tmp_path / "badhome"
        config_dir = bad_home / ".config" / "housesitter"
        config_dir.mkdir(parents=True)
        (config_dir / "config.json").write_text("{not json")
        registry = Registry.from_classes([module_cls])
        outcome = runner.run_command(
            "housesitter.demo_sensor.probe",
            {"count": 1},
            registry=registry,
            env={"HOME": str(bad_home)},
            config=None,
            now=lambda: FIXED_NOW,
            log_stream=io.StringIO(),
        )
        line = failed(outcome, "config_invalid")
        assert "not valid JSON" in line
        assert "{" not in outcome.error_reason


class TestParams:
    @pytest.mark.parametrize(
        "raw, fragment",
        [
            ({"count": 1, "bogus": 2}, "unknown parameter; accepted: "),
            ({}, "is a required parameter"),
            ({"count": None}, "is a required parameter"),
            ({"count": True}, "must be integer"),
            ({"count": 1.5}, "must be integer"),
            ({"count": 0}, "below the minimum"),
            ({"count": 11}, "above the maximum"),
            ({"count": 1, "mode": "z"}, "not one of"),
            ({"count": 1, "label": "x" * 11}, "longer than allowed"),
            ({"count": 1, "flag": "yes"}, "must be boolean"),
            ({"count": 1, "ratio": "x"}, "must be number"),
            ({"count": 1, "tags": "x"}, "must be array"),
            ({"count": 1, "opts": [1]}, "must be object"),
            ("[1]", "must be a JSON object"),
            ("xxx", "not valid JSON"),
            ("x" * (1024 * 1024 + 1), "too large"),
        ],
    )
    def test_bad_params(self, tmp_path, raw, fragment):
        outcome, _ = run(make_probe_module(), "housesitter.demo_sensor.probe", raw, tmp_path)
        line = failed(outcome, "bad_params")
        assert fragment in line

    @pytest.mark.parametrize(
        "key", ["x PLANTED-SECRET-key\x1b[0m", "planted_secret_2026", "bogus"]
    )
    def test_unknown_key_never_echoed(self, tmp_path, key):
        outcome, _ = run(
            make_probe_module(), "housesitter.demo_sensor.probe",
            {"count": 1, key: 2}, tmp_path,
        )
        line = failed(outcome, "bad_params")
        assert key not in line
        assert key not in json.dumps(outcome.envelope, ensure_ascii=False)
        assert key not in outcome.error_reason

    def test_nan_is_not_a_number(self, tmp_path):
        outcome, _ = run(
            make_probe_module(), "housesitter.demo_sensor.probe",
            '{"count": 1, "ratio": NaN}', tmp_path,
        )
        failed(outcome, "bad_params")

    def test_infinite_is_not_an_integer(self, tmp_path):
        outcome, _ = run(
            make_probe_module(), "housesitter.demo_sensor.probe",
            '{"count": 1e400}', tmp_path,
        )
        failed(outcome, "bad_params")

    def test_null_optional_is_absent_and_defaults_fill(self, tmp_path):
        outcome, _ = run(
            make_probe_module(), "housesitter.demo_sensor.probe",
            {"count": 2, "label": None}, tmp_path,
        )
        assert echo_data(outcome) == {"count": 2, "mode": "a"}

    def test_empty_input_means_no_params(self, tmp_path):
        for raw in (None, b"", b"  \n"):
            outcome, _ = run(
                make_probe_module(), "housesitter.demo_sensor.probe", raw, tmp_path
            )
            line = failed(outcome, "bad_params")
            assert "is a required parameter" in line

    def test_valid_types_pass(self, tmp_path):
        outcome, _ = run(
            make_probe_module(), "housesitter.demo_sensor.probe",
            {"count": 3, "flag": False, "ratio": 1.5, "tags": [1], "opts": {"a": 1}},
            tmp_path,
        )
        data = echo_data(outcome)
        assert data["count"] == 3
        assert data["flag"] is False
        assert data["tags"] == [1]

    def test_error_reasons_never_carry_values(self, tmp_path):
        outcome, _ = run(
            make_probe_module(), "housesitter.demo_sensor.probe",
            {"count": "PLANTED-SECRET-value-1"}, tmp_path,
        )
        line = failed(outcome, "bad_params")
        assert "PLANTED-SECRET-value-1" not in line
        assert "PLANTED-SECRET-value-1" not in json.dumps(outcome.envelope)


class TestDeadline:
    def test_ctx_deadline_matches_self_deadline(self, tmp_path):
        seen: dict = {}

        def handler(self, ctx, params):
            seen["deadline"] = ctx.deadline
            return sdk.Result(data={"echo": "ok"})

        outcome, _ = run(
            make_probe_module(handler), "housesitter.demo_sensor.probe",
            {"count": 1}, tmp_path, deadline_override_s=10,
        )
        assert outcome.exit_code == 0
        assert 5 < seen["deadline"] <= 10

    def test_handler_timeout(self, tmp_path):
        def handler(self, ctx, params):
            time.sleep(5)
            return sdk.Result(data={"echo": "late"})

        outcome, logs = run(
            make_probe_module(handler), "housesitter.demo_sensor.probe",
            {"count": 1}, tmp_path, deadline_override_s=0.2,
        )
        assert outcome.exit_code == 1
        assert outcome.error_code == "timeout"
        assert outcome.error_reason == "the command did not finish within its time limit"
        assert outcome.worker_alive is True
        assert outcome.envelope["error"]["code"] == "timeout"

    def test_late_worker_log_never_reaches_stderr(self, tmp_path, monkeypatch):
        import logging as logging_mod
        import sys as sys_mod
        import threading as threading_mod

        # Late worker records must not fall through to logging.lastResort
        # after the timeout path detaches the runner's stderr handler: the
        # CLI prints the error line after run_command returns, so anything
        # reaching stderr later would land after it.
        buf = io.StringIO()
        monkeypatch.setattr(sys_mod, "stderr", buf)
        root = logging_mod.getLogger()
        saved_handlers = list(root.handlers)
        root.handlers[:] = []
        done = threading_mod.Event()
        try:
            def handler(self, ctx, params):
                try:
                    time.sleep(0.6)
                    ctx.log.warning("late-example-message")
                    return sdk.Result(data={"echo": "late"})
                finally:
                    done.set()

            outcome, logs = run(
                make_probe_module(handler), "housesitter.demo_sensor.probe",
                {"count": 1}, tmp_path, deadline_override_s=0.2,
            )
            assert outcome.exit_code == 1
            assert outcome.error_code == "timeout"
            assert done.wait(timeout=10)
            assert "late-example-message" not in logs
            assert buf.getvalue() == ""
        finally:
            root.handlers[:] = saved_handlers


class TestHandlerErrors:
    def test_command_error(self, tmp_path):
        def handler(self, ctx, params):
            raise sdk.CommandError("upstream_auth", "The login was refused.")

        outcome, _ = run(make_probe_module(handler), "housesitter.demo_sensor.probe",
                          {"count": 1}, tmp_path)
        line = failed(outcome, "upstream_auth")
        assert "The login was refused." in line

    def test_upstream_error_keeps_author_message(self, tmp_path):
        def handler(self, ctx, params):
            raise UpstreamError("upstream_unreachable", "The sensor is offline.")

        outcome, _ = run(make_probe_module(handler), "housesitter.demo_sensor.probe",
                          {"count": 1}, tmp_path)
        line = failed(outcome, "upstream_unreachable")
        assert "The sensor is offline." in line

    def test_not_allowed(self, tmp_path):
        def handler(self, ctx, params):
            raise NotAllowed("not allowed: GET /evil-example")

        outcome, _ = run(make_probe_module(handler), "housesitter.demo_sensor.probe",
                          {"count": 1}, tmp_path)
        line = failed(outcome, "not_allowed")
        assert "allow-list" in line
        assert "/evil-example" not in line

    def test_store_error_keeps_code(self, tmp_path):
        def handler(self, ctx, params):
            raise StoreError("secret_unreadable", "cannot read it")

        outcome, _ = run(make_probe_module(handler), "housesitter.demo_sensor.probe",
                          {"count": 1}, tmp_path)
        failed(outcome, "secret_unreadable")

    def test_unexpected_errors_hide_details(self, tmp_path):
        secret = "PLANTED-SECRET-abc123"
        message = f"boom {secret} from unit 'evil-instrument-example'"
        logs: list = []

        def handler(self, ctx, params):
            ctx.log.warning("about to fail")
            raise ValueError(message)

        module_cls = make_probe_module(handler)
        registry = Registry.from_classes([module_cls])
        config = make_config(tmp_path, module_cls.id)
        stream = io.StringIO()
        outcome = runner.run_command(
            "housesitter.demo_sensor.probe", {"count": 1}, registry=registry,
            env={"HOME": str(tmp_path)}, config=config, now=lambda: FIXED_NOW,
            log_stream=stream,
        )
        line = failed(outcome, "upstream_unexpected")
        assert line.endswith("the module failed unexpectedly")
        assert secret not in json.dumps(outcome.envelope)
        assert secret not in stream.getvalue()
        assert "evil-instrument-example" not in stream.getvalue()
        assert logs == []

    def test_non_result_is_unexpected(self, tmp_path):
        def handler(self, ctx, params):
            return {"echo": "not a Result"}

        outcome, _ = run(make_probe_module(handler), "housesitter.demo_sensor.probe",
                          {"count": 1}, tmp_path)
        failed(outcome, "upstream_unexpected")

    def test_save_failure_maps_code(self, tmp_path, monkeypatch):
        def handler(self, ctx, params):
            return sdk.Result(data={"echo": "ok"}, save="snapshot")

        def boom(self, kind, obj, label=None):
            raise StoreError("config_invalid", "nope")

        from housesitter.core.store import FileStore

        monkeypatch.setattr(FileStore, "save", boom)
        outcome, _ = run(make_probe_module(handler), "housesitter.demo_sensor.probe",
                          {"count": 1}, tmp_path)
        failed(outcome, "config_invalid")


class TestSanitiseAndPolicy:
    COMMAND = sdk.Command(
        name="snapshot",
        handler="snapshot",
        description="Read demo sensors.",
        fields=(
            sdk.Field("data.mac", "string", identifier=True),
            sdk.Field("data.name", "string", untrusted=True),
            sdk.Field("data.count", "integer"),
            sdk.Field("data.note", "string", nullable=True),
            sdk.Field("data.aps[].mac", "string", identifier=True),
            sdk.Field("data.aps[].signal_dbm", "number"),
            sdk.Field("data.meta", "object"),
            sdk.Field("data.meta.inner", "integer"),
            sdk.Field("data.meta.ratio", "number"),
            sdk.Field("data.meta.flags", "array"),
            sdk.Field("source.site", "string"),
        ),
    )

    PAYLOAD = {
        "mac": "02:00:00:00:00:01",
        "name": "bedroom\u0000sensor\u202e-example",
        "count": 3,
        "note": None,
        "aps": [
            {"mac": "02:00:00:00:00:02", "signal_dbm": -70, "extra": "dropped"},
        ],
        "extra_top": "dropped",
        "meta": {"inner": 1, "flags": [True, None], "ratio": 1.5},
    }

    def make_module(self, payload=None, **result_kwargs):
        data = dict(self.PAYLOAD) if payload is None else payload

        def handler(self, ctx, params):
            return sdk.Result(data=data, source={"site": "default-example"},
                              **result_kwargs)

        return type(
            "PolicyModule", (sdk.Module,),
            {
                "id": "demo_sensor", "title": "Demo", "version": "0.1.0",
                "config": {}, "http_allow": (), "commands": (self.COMMAND,),
                "snapshot": handler,
            },
        )

    def test_full_identifiers_keep_everything_declared(self, tmp_path):
        outcome, _ = run(
            self.make_module(save="snapshot"), "housesitter.demo_sensor.snapshot",
            {}, tmp_path,
        )
        assert outcome.exit_code == 0
        data = outcome.envelope["data"]
        assert data["mac"] == "02:00:00:00:00:01"
        assert data["name"] == "bedroomsensor-example"
        assert data["aps"] == [{"mac": "02:00:00:00:00:02", "signal_dbm": -70}]
        assert "extra_top" not in data
        assert data["meta"] == {"inner": 1, "flags": [True, None], "ratio": 1.5}
        assert data["note"] is None
        assert outcome.envelope["source"] == {"site": "default-example"}

    def test_none_identifiers_strip_but_save_keeps(self, tmp_path):
        outcome, _ = run(
            self.make_module(save="snapshot"), "housesitter.demo_sensor.snapshot",
            {}, tmp_path, identifiers="none",
        )
        assert outcome.exit_code == 0
        data = outcome.envelope["data"]
        assert "mac" not in data
        assert data["aps"] == [{"signal_dbm": -70}]
        assert data["meta"] == {"inner": 1, "flags": [True, None], "ratio": 1.5}
        from housesitter.core.store import FileStore

        store = FileStore("demo_sensor", env={"HOME": str(tmp_path)})
        saved = store.load(outcome.envelope["saved"])
        assert saved["data"]["mac"] == "02:00:00:00:00:01"
        assert saved["data"]["aps"][0]["mac"] == "02:00:00:00:00:02"
        assert saved["data"]["extra_top"] == "dropped"
        assert saved["data"]["name"] == "bedroomsensor-example"

    def test_save_content_and_saved_id(self, tmp_path):
        outcome, _ = run(
            self.make_module(save="snapshot", label="before"),
            "housesitter.demo_sensor.snapshot", {}, tmp_path,
        )
        assert outcome.exit_code == 0
        saved_id = outcome.envelope["saved"]
        import re

        assert re.fullmatch(
            r"snapshot_\d{8}T\d{6}Z_[0-9a-f]{4}", saved_id
        )
        from housesitter.core.store import FileStore

        store = FileStore("demo_sensor", env={"HOME": str(tmp_path)})
        saved = store.load(saved_id)
        assert saved["schema"] == "housesitter.demo_sensor.snapshot/1"
        assert saved["module"] == "demo_sensor"
        assert saved["module_version"] == "0.1.0"
        assert saved["housesitter_version"] == __version__
        assert saved["collected_at"] == "2026-11-04T15:15:00Z"
        assert saved["label"] == "before"
        assert saved["data"]["mac"] == "02:00:00:00:00:01"

    def test_type_mismatch_names_path(self, tmp_path):
        payload = dict(self.PAYLOAD, count="three")
        outcome, _ = run(
            self.make_module(payload), "housesitter.demo_sensor.snapshot", {}, tmp_path
        )
        line = failed(outcome, "upstream_unexpected")
        assert "(data.count)" in line

    def test_container_mismatch_names_path(self, tmp_path):
        payload = dict(self.PAYLOAD, aps="nope")
        outcome, _ = run(
            self.make_module(payload), "housesitter.demo_sensor.snapshot", {}, tmp_path
        )
        line = failed(outcome, "upstream_unexpected")
        assert "data.aps" in line

    def test_null_container_kept(self, tmp_path):
        payload = dict(self.PAYLOAD, aps=None)
        outcome, _ = run(
            self.make_module(payload), "housesitter.demo_sensor.snapshot", {}, tmp_path
        )
        assert outcome.exit_code == 0
        assert outcome.envelope["data"]["aps"] is None

    def test_non_nullable_null_rejected(self, tmp_path):
        command = sdk.Command(
            name="snapshot",
            handler="snapshot",
            description="Read demo sensors.",
            fields=(sdk.Field("data.count", "integer", nullable=False),),
        )

        def handler(self, ctx, params):
            return sdk.Result(data={"count": None})

        module_cls = type(
            "StrictModule", (sdk.Module,),
            {
                "id": "demo_sensor", "title": "Demo", "version": "0.1.0",
                "config": {}, "http_allow": (), "commands": (command,),
                "snapshot": handler,
            },
        )
        outcome, _ = run(module_cls, "housesitter.demo_sensor.snapshot", {}, tmp_path)
        line = failed(outcome, "upstream_unexpected")
        assert "(data.count)" in line


LONG_LABEL = "l" * 500


class TestEnvelopeDetails:
    def test_label_capped_at_200(self, tmp_path):
        def handler(self, ctx, params):
            return sdk.Result(data={"echo": "ok"}, label=LONG_LABEL)

        outcome, _ = run(make_probe_module(handler), "housesitter.demo_sensor.probe",
                          {"count": 1}, tmp_path)
        assert outcome.exit_code == 0
        assert len(outcome.envelope["label"]) == 200

    def test_blank_label_omitted(self, tmp_path):
        def handler(self, ctx, params):
            return sdk.Result(data={"echo": "ok"}, label="\u0000\u0001")

        outcome, _ = run(make_probe_module(handler), "housesitter.demo_sensor.probe",
                          {"count": 1}, tmp_path)
        assert outcome.exit_code == 0
        assert "label" not in outcome.envelope

    def test_collected_at_defaults_to_now(self, tmp_path):
        outcome, _ = run(
            make_probe_module(), "housesitter.demo_sensor.probe", {"count": 1}, tmp_path
        )
        assert outcome.envelope["collected_at"] == "2026-11-04T15:15:00Z"

    def test_result_collected_at_used(self, tmp_path):
        seen = datetime(2026, 11, 5, 6, 7, 8, tzinfo=timezone.utc)

        def handler(self, ctx, params):
            return sdk.Result(data={"echo": "ok"}, collected_at=seen)

        outcome, _ = run(make_probe_module(handler), "housesitter.demo_sensor.probe",
                          {"count": 1}, tmp_path)
        assert outcome.envelope["collected_at"] == "2026-11-05T06:07:08Z"

    def test_warnings_capped_with_overflow_line(self, tmp_path):
        def handler(self, ctx, params):
            ctx.warnings.append("ctx-note")
            ctx.warnings.append("ctx-note")
            return sdk.Result(
                data={"echo": "ok"}, warnings=[f"w{n}" for n in range(25)]
            )

        outcome, _ = run(make_probe_module(handler), "housesitter.demo_sensor.probe",
                          {"count": 1}, tmp_path)
        warnings = outcome.envelope["warnings"]
        assert len(warnings) == 20
        assert warnings[:19] == [f"w{n}" for n in range(19)]
        assert warnings[-1] == "7 more warnings omitted"

    def test_warnings_deduped_and_cleaned(self, tmp_path):
        def handler(self, ctx, params):
            ctx.warnings.append(7)
            return sdk.Result(
                data={"echo": "ok"},
                warnings=["a", "a", "\u0000", "b" * 300],
            )

        outcome, _ = run(make_probe_module(handler), "housesitter.demo_sensor.probe",
                          {"count": 1}, tmp_path)
        warnings = outcome.envelope["warnings"]
        assert warnings[0] == "a"
        assert warnings.count("a") == 1
        assert len(warnings[1]) == 200
        assert all(isinstance(item, str) for item in warnings)

    def test_log_lines_follow_format_and_cap(self, tmp_path):
        def handler(self, ctx, params):
            ctx.log.warning("hello %s", "there")
            ctx.log.warning("noisy\t\x00%s", "x" * 500)
            return sdk.Result(data={"echo": "ok"})

        outcome, logs = run(make_probe_module(handler), "housesitter.demo_sensor.probe",
                             {"count": 1}, tmp_path)
        assert outcome.exit_code == 0
        assert logs == "".join(line + "\n" for line in outcome.log_lines)
        assert outcome.log_lines[0] == "housesitter: demo_sensor: log: hello there"
        assert outcome.log_lines[1].startswith("housesitter: demo_sensor: log: noisy x")
        assert len(outcome.log_lines[1]) <= 400
        assert "\t" not in outcome.log_lines[1]


PAGED_COMMAND = sdk.Command(
    name="get",
    handler="get",
    description="Page demo readings.",
    optional={
        "section": sdk.Param("string", "Which list to continue."),
        "offset": sdk.Param("integer", "Where to continue."),
        "id": sdk.Param("string", "Saved result id."),
    },
    fields=(
        sdk.Field("data.items[]", "integer"),
        sdk.Field("data.note", "string", nullable=True),
    ),
)


def make_paged_module(items, note="n", paging_lists=("items",), save="snapshot",
                      compact=None, start=None, paging_params=None,
                      paging_command="get"):
    def handler(self, ctx, params):
        return sdk.Result(
            data={"items": items, "note": note},
            compact=compact,
            paging=sdk.Paging(
                command=paging_command, lists=paging_lists,
                params=dict(paging_params) if paging_params is not None
                else {"kind": "full"},
                start=start or {},
            ),
            save=save,
        )

    return type(
        "PagedModule", (sdk.Module,),
        {
            "id": "demo_sensor", "title": "Demo", "version": "0.1.0",
            "config": {}, "http_allow": (), "commands": (PAGED_COMMAND,),
            "get": handler,
        },
    )


class TestBudget:
    def full_name(self):
        return "housesitter.demo_sensor.get"

    def test_small_result_fits_whole(self, tmp_path):
        outcome, _ = run(make_paged_module([1, 2, 3]), self.full_name(), {}, tmp_path)
        assert outcome.exit_code == 0
        assert outcome.envelope["truncated"] is False
        assert outcome.envelope["more"] is None
        assert outcome.envelope["data"] == {"items": [1, 2, 3], "note": "n"}

    def test_compact_used_when_full_too_big(self, tmp_path):
        big = list(range(30000))
        outcome, _ = run(
            make_paged_module(big, compact={"items": [1, 2]}),
            self.full_name(), {}, tmp_path,
        )
        assert outcome.exit_code == 0
        assert outcome.envelope["truncated"] is False
        assert outcome.envelope["data"] == {"items": [1, 2]}

    def test_truncation_pages_first_list(self, tmp_path):
        big = list(range(30000))
        start = {"items": 50}
        outcome, _ = run(
            make_paged_module(big, compact={"items": big}, start=start),
            self.full_name(), {}, tmp_path,
        )
        assert outcome.exit_code == 0
        assert outcome.envelope["truncated"] is True
        data = outcome.envelope["data"]
        kept = len(data["items"])
        assert 0 < kept < len(big)
        assert data["items"] == big[:kept]
        more = outcome.envelope["more"]
        assert more["command"] == "housesitter.demo_sensor.get"
        assert more["params"]["section"] == "items"
        assert more["params"]["offset"] == 50 + kept
        assert more["remaining"] == {"items": len(big) - kept}
        assert "remaining" not in more["params"]
        assert more["params"]["id"] == outcome.envelope["saved"]
        assert more["params"]["kind"] == "full"
        from housesitter.core import envelope as envelope_mod

        assert envelope_mod.measure(
            envelope_mod.serialize(outcome.envelope)
        ) <= envelope_mod.BUDGET_BYTES

    def test_truncation_moves_to_next_list(self, tmp_path):
        command = sdk.Command(
            name="get", handler="get", description="Page.",
            optional={
                "section": sdk.Param("string", "Which list to continue."),
                "offset": sdk.Param("integer", "Where to continue."),
                "id": sdk.Param("string", "Saved result id."),
            },
            fields=(sdk.Field("data.a[]", "integer"), sdk.Field("data.b[]", "integer")),
        )

        def handler(self, ctx, params):
            return sdk.Result(
                data={"a": [1], "b": list(range(30000))},
                paging=sdk.Paging(command="get", lists=("a", "b")),
                save="snapshot",
            )

        module_cls = type(
            "TwoListModule", (sdk.Module,),
            {
                "id": "demo_sensor", "title": "Demo", "version": "0.1.0",
                "config": {}, "http_allow": (), "commands": (command,),
                "get": handler,
            },
        )
        outcome, _ = run(module_cls, self.full_name(), {}, tmp_path)
        assert outcome.exit_code == 0
        assert outcome.envelope["truncated"] is True
        more = outcome.envelope["more"]
        assert more["params"]["section"] == "a"
        assert outcome.envelope["data"]["a"] == []
        assert more["remaining"]["a"] == 1
        assert more["remaining"]["b"] > 0
        assert more["params"]["offset"] == 0

    def test_too_big_without_paging(self, tmp_path):
        module_cls = make_paged_module(list(range(30000)))
        # Drop paging by rebuilding without it.
        def handler(self, ctx, params):
            return sdk.Result(data={"items": list(range(30000)), "note": "n"})

        module_cls = type(
            "NoPageModule", (sdk.Module,),
            {
                "id": "demo_sensor", "title": "Demo", "version": "0.1.0",
                "config": {}, "http_allow": (), "commands": (PAGED_COMMAND,),
                "get": handler,
            },
        )
        outcome, _ = run(module_cls, self.full_name(), {}, tmp_path)
        line = failed(outcome, "upstream_unexpected")
        assert "too large for the output limit" in line

    def test_non_ascii_measured_by_sdk_formula(self, tmp_path):
        from housesitter.core import envelope as envelope_mod

        note = "\u00e9" * 30000

        def handler(self, ctx, params):
            return sdk.Result(
                data={"items": [1], "note": note},
                compact={"items": [1], "note": "small caf\u00e9"},
            )

        module_cls = type(
            "UnicodeModule", (sdk.Module,),
            {
                "id": "demo_sensor", "title": "Demo", "version": "0.1.0",
                "config": {}, "http_allow": (), "commands": (PAGED_COMMAND,),
                "get": handler,
            },
        )
        outcome, _ = run(module_cls, self.full_name(), {}, tmp_path)
        assert outcome.exit_code == 0
        assert outcome.envelope["data"] == {"items": [1], "note": "small caf\u00e9"}
        # The raw output keeps non-ASCII characters unescaped ...
        text = envelope_mod.serialize(outcome.envelope)
        assert "caf\u00e9" in text
        assert envelope_mod.measure(text) <= envelope_mod.BUDGET_BYTES
        # ... while the full form only fits by the naive length: the SDK's
        # escaped measure is what rejects it.
        full_env = envelope_mod.build_ok(
            schema="housesitter.demo_sensor.get/1",
            module="demo_sensor",
            module_version="0.1.0",
            housesitter_version=__version__,
            collected_at="2026-11-04T15:15:00Z",
            source={},
            data={"items": [1], "note": note},
            warnings=[],
            truncated=False,
            saved=None,
            more=None,
        )
        full_text = envelope_mod.serialize(full_env)
        assert len(full_text) < envelope_mod.BUDGET_BYTES
        assert envelope_mod.measure(full_text) > envelope_mod.BUDGET_BYTES

    def test_no_save_uses_paging_params_id(self, tmp_path):
        big = list(range(30000))
        outcome, _ = run(
            make_paged_module(
                big, compact={"items": big}, save=None,
                paging_params={"kind": "full", "id": "snapshot_replay"},
            ),
            self.full_name(), {}, tmp_path,
        )
        assert outcome.exit_code == 0
        assert outcome.envelope["saved"] is None
        assert (
            outcome.envelope["more"]["params"]["id"] == "snapshot_replay"
        )

    def test_truncation_without_fetchable_paging_fails(self, tmp_path):
        big = list(range(30000))
        outcome, _ = run(
            make_paged_module(big, compact={"items": big}, save=None),
            self.full_name(), {}, tmp_path,
        )
        line = failed(outcome, "upstream_unexpected")
        assert (
            "the module's paging cannot fetch the rest of this result"
            in line
        )

    def test_unknown_paging_command_fails(self, tmp_path):
        big = list(range(30000))
        outcome, _ = run(
            make_paged_module(big, paging_command="missing"),
            self.full_name(), {}, tmp_path,
        )
        line = failed(outcome, "upstream_unexpected")
        assert (
            "the module's paging cannot fetch the rest of this result"
            in line
        )

    def test_paging_command_with_wrong_param_types_fails(self, tmp_path):
        command = sdk.Command(
            name="get", handler="get", description="Page.",
            optional={
                "section": sdk.Param("string", "Which list."),
                "offset": sdk.Param("string", "Where to continue."),
                "id": sdk.Param("string", "Saved result id."),
            },
            fields=(sdk.Field("data.items[]", "integer"),),
        )

        def handler(self, ctx, params):
            return sdk.Result(
                data={"items": list(range(30000))},
                paging=sdk.Paging(command="get", lists=("items",)),
                save="snapshot",
            )

        module_cls = type(
            "MistypedModule", (sdk.Module,),
            {
                "id": "demo_sensor", "title": "Demo", "version": "0.1.0",
                "config": {}, "http_allow": (), "commands": (command,),
                "get": handler,
            },
        )
        outcome, _ = run(module_cls, self.full_name(), {}, tmp_path)
        line = failed(outcome, "upstream_unexpected")
        assert (
            "the module's paging cannot fetch the rest of this result"
            in line
        )

    def test_paging_command_without_paging_params_fails(self, tmp_path):
        command = sdk.Command(
            name="get", handler="get", description="Page.",
            fields=(sdk.Field("data.items[]", "integer"),),
        )

        def handler(self, ctx, params):
            return sdk.Result(
                data={"items": list(range(30000))},
                paging=sdk.Paging(command="get", lists=("items",)),
                save="snapshot",
            )

        module_cls = type(
            "UnpageableModule", (sdk.Module,),
            {
                "id": "demo_sensor", "title": "Demo", "version": "0.1.0",
                "config": {}, "http_allow": (), "commands": (command,),
                "get": handler,
            },
        )
        outcome, _ = run(module_cls, self.full_name(), {}, tmp_path)
        line = failed(outcome, "upstream_unexpected")
        assert (
            "the module's paging cannot fetch the rest of this result"
            in line
        )

    def test_nan_in_paging_params_is_not_valid_json(self, tmp_path):
        # Paging params carry no field declarations, so a non-finite float
        # is the one route that reaches the envelope unserialisable.
        big = list(range(30000))
        outcome, _ = run(
            make_paged_module(
                big, compact={"items": big},
                paging_params={"kind": "full", "n": float("nan")},
            ),
            self.full_name(), {}, tmp_path,
        )
        line = failed(outcome, "upstream_unexpected")
        assert "the result is not valid JSON" in line


class TestCorePaging:
    """Core commands page through ``housesitter.<command>`` and CORE_COMMANDS."""

    def test_core_truncation_points_at_core_command(self, tmp_path, monkeypatch):
        from housesitter.core import builtins as builtins_mod

        items = list(range(30000))
        monkeypatch.setitem(
            builtins_mod.CORE_COMMANDS,
            "describe",
            sdk.Command(
                name="describe",
                handler="describe",
                description="List installed Housesitter modules.",
                optional={
                    "section": sdk.Param("string", "Which list to continue."),
                    "offset": sdk.Param("integer", "Where to continue."),
                    "id": sdk.Param("string", "Saved result id."),
                },
                fields=(sdk.Field("data.items[]", "integer"),),
            ),
        )

        def fake_describe(self, ctx, params):
            return sdk.Result(
                data={"items": items},
                paging=sdk.Paging(command="describe", lists=("items",)),
                save="snapshot",
            )

        monkeypatch.setattr(
            builtins_mod.CoreCommands, "describe", fake_describe
        )
        outcome, _ = run(
            make_probe_module(), "housesitter.describe", {}, tmp_path
        )
        assert outcome.exit_code == 0
        assert outcome.envelope["truncated"] is True
        more = outcome.envelope["more"]
        assert more["command"] == "housesitter.describe"
        assert more["params"]["section"] == "items"
        assert more["params"]["id"] == outcome.envelope["saved"]

    def test_core_unknown_paging_command_fails(self, tmp_path, monkeypatch):
        from housesitter.core import builtins as builtins_mod

        monkeypatch.setitem(
            builtins_mod.CORE_COMMANDS,
            "describe",
            sdk.Command(
                name="describe",
                handler="describe",
                description="List installed Housesitter modules.",
                optional={
                    "section": sdk.Param("string", "Which list to continue."),
                    "offset": sdk.Param("integer", "Where to continue."),
                    "id": sdk.Param("string", "Saved result id."),
                },
                fields=(sdk.Field("data.items[]", "integer"),),
            ),
        )

        def fake_describe(self, ctx, params):
            return sdk.Result(
                data={"items": list(range(30000))},
                paging=sdk.Paging(command="missing", lists=("items",)),
                save="snapshot",
            )

        monkeypatch.setattr(
            builtins_mod.CoreCommands, "describe", fake_describe
        )
        outcome, _ = run(
            make_probe_module(), "housesitter.describe", {}, tmp_path
        )
        line = failed(outcome, "upstream_unexpected", module="housesitter")
        assert (
            "the module's paging cannot fetch the rest of this result"
            in line
        )


class TestPagingReplay:
    """A paging command must fetch the rest, round after round."""

    def make_module(self, lines_a, lines_b=None):
        fields = [sdk.Field("data.a[]", "string", untrusted=True)]
        if lines_b is not None:
            fields.append(sdk.Field("data.b[]", "string", untrusted=True))
        snapshot_fields = tuple(fields)
        get_command = sdk.Command(
            name="get",
            handler="get",
            description="Page demo readings.",
            required={
                "section": sdk.Param("string", "Which list to continue."),
                "offset": sdk.Param("integer", "Where to continue."),
                "id": sdk.Param("string", "Saved result id."),
            },
            fields=snapshot_fields,
        )

        def snapshot_one(self, ctx, params):
            return sdk.Result(
                data={"a": lines_a},
                paging=sdk.Paging(command="get", lists=("a",)),
                save="snapshot",
            )

        def snapshot_two(self, ctx, params):
            return sdk.Result(
                data={"a": lines_a, "b": lines_b},
                paging=sdk.Paging(command="get", lists=("a", "b")),
                save="snapshot",
            )

        def get(self, ctx, params):
            saved = ctx.store.load(params["id"])
            section = params["section"]
            offset = params["offset"]
            rest = saved["data"][section][offset:]
            return sdk.Result(
                data={section: rest},
                paging=sdk.Paging(
                    command="get", lists=(section,),
                    params={"id": params["id"]},
                    start={section: offset},
                ),
            )

        commands = (
            sdk.Command(
                name="snapshot_one", handler="snapshot_one",
                description="Read demo sensors.", fields=snapshot_fields,
            ),
            sdk.Command(
                name="snapshot_two", handler="snapshot_two",
                description="Read demo sensors.", fields=snapshot_fields,
            ),
            get_command,
        )
        return type(
            "ReplayModule", (sdk.Module,),
            {
                "id": "demo_sensor", "title": "Demo", "version": "0.1.0",
                "config": {}, "http_allow": (), "commands": commands,
                "snapshot_one": snapshot_one,
                "snapshot_two": snapshot_two,
                "get": get,
            },
        )

    def replay(self, module_cls, outcome, tmp_path, first_section):
        seen: dict = {}
        section = first_section
        while outcome.envelope["truncated"]:
            more = outcome.envelope["more"]
            assert (
                more["command"] == "housesitter.demo_sensor.get"
            )
            params = dict(more["params"])
            section = params["section"]
            outcome, _ = run(
                module_cls, more["command"], params, tmp_path
            )
            assert outcome.exit_code == 0
            seen.setdefault(section, []).extend(
                outcome.envelope["data"][section]
            )
        return seen

    def test_single_non_ascii_list_replays_exactly(self, tmp_path):
        lines = [f"résumé-{index:05d}-example" for index in range(6000)]
        module_cls = self.make_module(lines)
        outcome, _ = run(
            module_cls, "housesitter.demo_sensor.snapshot_one", {},
            tmp_path,
        )
        assert outcome.exit_code == 0
        assert outcome.envelope["truncated"] is True
        first = list(outcome.envelope["data"]["a"])
        replayed = self.replay(module_cls, outcome, tmp_path, "a")
        assert first + replayed["a"] == lines

    def test_two_lists_replay_exactly(self, tmp_path):
        lines_a = [f"alpha-{index:05d}-example" for index in range(6000)]
        lines_b = [f"ßeta-{index:05d}-example" for index in range(6000)]
        module_cls = self.make_module(lines_a, lines_b)
        outcome, _ = run(
            module_cls, "housesitter.demo_sensor.snapshot_two", {},
            tmp_path,
        )
        assert outcome.exit_code == 0
        assert outcome.envelope["truncated"] is True
        more = outcome.envelope["more"]
        assert set(more["remaining"]) == {"a", "b"}
        first_a = list(outcome.envelope["data"]["a"])
        first_b = list(outcome.envelope["data"]["b"])
        saved_id = outcome.envelope["saved"]
        replayed = self.replay(module_cls, outcome, tmp_path, "a")
        assert first_a + replayed.get("a", []) == lines_a
        # The snapshot kept the head of b; fetch its tail directly.
        tail, _ = run(
            module_cls, "housesitter.demo_sensor.get",
            {"section": "b", "offset": len(first_b), "id": saved_id},
            tmp_path,
        )
        assert tail.exit_code == 0
        rest = list(tail.envelope["data"]["b"])
        while tail.envelope["truncated"]:
            more_b = tail.envelope["more"]
            tail, _ = run(
                module_cls, more_b["command"], dict(more_b["params"]),
                tmp_path,
            )
            assert tail.exit_code == 0
            rest.extend(tail.envelope["data"]["b"])
        assert first_b + rest == lines_b


class TestSelfReplayJsonEquality:
    """The self-replay guard compares JSON calls, not Python values.

    Tuples serialise as JSON arrays, so ``(1,)`` replays ``[1]``; ``True``
    and ``1`` are equal in Python but serialise differently, so they are
    different calls. Dict key order never matters on either side.
    """

    COMMAND = sdk.Command(
        name="get",
        handler="get",
        description="Page demo readings.",
        required={
            "section": sdk.Param("string", "Which list to continue."),
            "offset": sdk.Param("integer", "Where to continue."),
            "id": sdk.Param("string", "Saved result id."),
        },
        optional={"opts": sdk.Param("object", "Options.")},
        fields=(sdk.Field("data.items[]", "string"),),
    )

    BIG = "a" * 95000

    def make_module(self, paging_params):
        big = self.BIG

        def handler(self, ctx, params):
            return sdk.Result(
                data={"items": [big]},
                paging=sdk.Paging(
                    command="get", lists=("items",), params=paging_params,
                ),
                save=None,
            )

        return type(
            "SelfReplayModule", (sdk.Module,),
            {
                "id": "demo_sensor", "title": "Demo", "version": "0.1.0",
                "config": {}, "http_allow": (), "commands": (self.COMMAND,),
                "get": handler,
            },
        )

    def run_get(self, module_cls, opts, tmp_path):
        return run(
            module_cls, "housesitter.demo_sensor.get",
            {"id": "probe-id-example", "section": "items",
             "offset": 0, "opts": opts},
            tmp_path,
        )

    def test_tuple_param_replays_list_param(self, tmp_path):
        # Paging.params carries a tuple where the invocation carries the
        # same JSON array: the replayed call is identical, so the single
        # oversized item fails instead of paging forever.
        module_cls = self.make_module(
            {"id": "probe-id-example", "opts": {"values": (1,)}}
        )
        outcome, _ = self.run_get(module_cls, {"values": [1]}, tmp_path)
        line = failed(outcome, "upstream_unexpected")
        assert "one item in items is larger than the output limit" in line

    def test_bool_param_is_not_number_param(self, tmp_path):
        # True and 1 are equal in Python but different JSON calls, so the
        # replay is a different call and truncation succeeds.
        module_cls = self.make_module(
            {"id": "probe-id-example", "opts": {"mode": 1}}
        )
        outcome, _ = self.run_get(module_cls, {"mode": True}, tmp_path)
        assert outcome.exit_code == 0
        assert outcome.envelope["truncated"] is True
        assert outcome.envelope["data"] == {"items": []}
        more = outcome.envelope["more"]
        assert more["command"] == "housesitter.demo_sensor.get"
        assert more["params"]["section"] == "items"
        assert more["params"]["offset"] == 0
        assert more["params"]["opts"] == {"mode": 1}

    def test_key_order_alone_is_still_the_same_call(self, tmp_path):
        # Insertion order differs between the paging params and the
        # validated invocation params, but the JSON call is identical.
        module_cls = self.make_module(
            {"opts": {"values": [1]}, "id": "probe-id-example"}
        )
        outcome, _ = self.run_get(module_cls, {"values": [1]}, tmp_path)
        line = failed(outcome, "upstream_unexpected")
        assert "one item in items is larger than the output limit" in line

    def test_mixed_key_types_replay_string_keys(self, tmp_path):
        # The envelope serialises integer keys as strings, so paging
        # params with an int key replay an invocation with the same
        # string key; sorting the raw Python keys would raise
        # TypeError and miss the replay.
        module_cls = self.make_module(
            {"id": "probe-id-example", "opts": {1: "a", "x": "b"}}
        )
        outcome, _ = self.run_get(module_cls, {"1": "a", "x": "b"}, tmp_path)
        line = failed(outcome, "upstream_unexpected")
        assert "one item in items is larger than the output limit" in line

    def test_integer_keys_sort_as_strings(self, tmp_path):
        # Numeric key order differs from string key order (2 > 10
        # numerically, but "10" < "2" as strings); the replay must
        # compare the coerced string order the envelope carries.
        module_cls = self.make_module(
            {"id": "probe-id-example", "opts": {2: "b", 10: "a"}}
        )
        outcome, _ = self.run_get(module_cls, {"2": "b", "10": "a"}, tmp_path)
        line = failed(outcome, "upstream_unexpected")
        assert "one item in items is larger than the output limit" in line


class TestSelfReplayWireNormalisation:
    """Replay params are normalised through wire JSON before validation.

    Values the envelope serialiser turns into an identical call (a
    non-string dict key, a tuple where the invocation carries an array)
    must still count as a replay: validating the raw Python values
    first would reject them and let the guard step aside.
    """

    BIG = "a" * 95000

    def make_module(self, command, paging_params):
        big = self.BIG

        def handler(self, ctx, params):
            return sdk.Result(
                data={"items": [big]},
                paging=sdk.Paging(
                    command="get", lists=("items",),
                    params=paging_params,
                ),
                save=None,
            )

        return type(
            "WireReplayModule", (sdk.Module,),
            {
                "id": "demo_sensor", "title": "Demo", "version": "0.1.0",
                "config": {}, "http_allow": (), "commands": (command,),
                "get": handler,
            },
        )

    def test_bool_key_replays_string_key(self, tmp_path):
        # Paging.params carries a bool key where the invocation carries
        # the same wire string key: on the wire both are "true", so the
        # single oversized item fails instead of paging forever.
        command = sdk.Command(
            name="get",
            handler="get",
            description="Page demo readings.",
            required={
                "section": sdk.Param("string", "Which list to continue."),
                "offset": sdk.Param("integer", "Where to continue."),
                "id": sdk.Param("string", "Saved result id."),
            },
            optional={"true": sdk.Param("string", "An option named true.")},
            fields=(sdk.Field("data.items[]", "string"),),
        )
        module_cls = self.make_module(
            command, {"id": "probe-id-example", True: "on"}
        )
        outcome, _ = run(
            module_cls, "housesitter.demo_sensor.get",
            {"id": "probe-id-example", "section": "items",
             "offset": 0, "true": "on"},
            tmp_path,
        )
        line = failed(outcome, "upstream_unexpected")
        assert "one item in items is larger than the output limit" in line

    def test_tuple_value_replays_array_enum(self, tmp_path):
        # Paging.params carries a tuple where the invocation carries the
        # same JSON array, and the array param's enum holds that array:
        # the replay validates after wire normalisation, so the single
        # oversized item fails instead of paging forever.
        command = sdk.Command(
            name="get",
            handler="get",
            description="Page demo readings.",
            required={
                "section": sdk.Param("string", "Which list to continue."),
                "offset": sdk.Param("integer", "Where to continue."),
                "id": sdk.Param("string", "Saved result id."),
            },
            optional={"opts": sdk.Param("array", "Options.", enum=([1],))},
            fields=(sdk.Field("data.items[]", "string"),),
        )
        module_cls = self.make_module(
            command, {"id": "probe-id-example", "opts": (1,)}
        )
        outcome, _ = run(
            module_cls, "housesitter.demo_sensor.get",
            {"id": "probe-id-example", "section": "items",
             "offset": 0, "opts": [1]},
            tmp_path,
        )
        line = failed(outcome, "upstream_unexpected")
        assert "one item in items is larger than the output limit" in line


class TestOpaqueArrays:
    """Opaque leaves exist only as arrays of plain scalars and nested arrays."""

    COMMAND = sdk.Command(
        name="snapshot",
        handler="snapshot",
        description="Read demo sensors.",
        fields=(sdk.Field("data.tags", "array"),),
    )

    def make_module(self, payload):
        def handler(self, ctx, params):
            return sdk.Result(data=payload)

        return type(
            "OpaqueModule", (sdk.Module,),
            {
                "id": "demo_sensor", "title": "Demo", "version": "0.1.0",
                "config": {}, "http_allow": (), "commands": (self.COMMAND,),
                "snapshot": handler,
            },
        )

    def test_scalar_only_leaves_kept(self, tmp_path):
        payload = {"tags": [1, True, None, [2, [3]]]}
        outcome, _ = run(
            self.make_module(payload), "housesitter.demo_sensor.snapshot",
            {}, tmp_path,
        )
        assert outcome.exit_code == 0
        assert outcome.envelope["data"] == payload

    def test_string_item_rejected(self, tmp_path):
        payload = {"tags": ["nope-example"]}
        outcome, _ = run(
            self.make_module(payload), "housesitter.demo_sensor.snapshot",
            {}, tmp_path,
        )
        line = failed(outcome, "upstream_unexpected")
        assert "(data.tags)" in line

    def test_object_item_rejected(self, tmp_path):
        payload = {"tags": [{"a": 1}]}
        outcome, _ = run(
            self.make_module(payload), "housesitter.demo_sensor.snapshot",
            {}, tmp_path,
        )
        line = failed(outcome, "upstream_unexpected")
        assert "(data.tags)" in line

    def test_nan_item_rejected(self, tmp_path):
        payload = {"tags": [float("nan")]}
        outcome, _ = run(
            self.make_module(payload), "housesitter.demo_sensor.snapshot",
            {}, tmp_path,
        )
        line = failed(outcome, "upstream_unexpected")
        assert "(data.tags)" in line

    def test_infinite_item_rejected(self, tmp_path):
        payload = {"tags": [float("inf")]}
        outcome, _ = run(
            self.make_module(payload), "housesitter.demo_sensor.snapshot",
            {}, tmp_path,
        )
        line = failed(outcome, "upstream_unexpected")
        assert "(data.tags)" in line

    def test_opaque_object_leaf_rejected_at_definition(self, tmp_path):
        with pytest.raises(ValueError):
            sdk.Command(
                name="snapshot",
                handler="snapshot",
                description="Read demo sensors.",
                fields=(sdk.Field("data.meta", "object"),),
            )

    def test_nan_in_saved_result_is_field_mismatch(self, tmp_path):
        # Projection (ARCHITECTURE step 6) runs before the save (step
        # 8): NaN in an opaque array is a field mismatch naming the
        # path, and nothing is saved.
        def handler(self, ctx, params):
            return sdk.Result(
                data={"tags": [float("nan")]}, save="snapshot"
            )

        module_cls = type(
            "OpaqueSaveModule", (sdk.Module,),
            {
                "id": "demo_sensor", "title": "Demo", "version": "0.1.0",
                "config": {}, "http_allow": (), "commands": (self.COMMAND,),
                "snapshot": handler,
            },
        )
        outcome, _ = run(
            module_cls, "housesitter.demo_sensor.snapshot", {}, tmp_path
        )
        line = failed(outcome, "upstream_unexpected")
        assert (
            "module output does not match its declared fields (data.tags)"
            in line
        )
        assert stored_files(tmp_path) == []


class TestItemStringLists:
    def make_module(self, fields, payload, identifiers="full"):
        command = sdk.Command(
            name="snapshot",
            handler="snapshot",
            description="Read demo sensors.",
            fields=fields,
        )

        def handler(self, ctx, params):
            return sdk.Result(data=payload)

        return type(
            "ItemListModule", (sdk.Module,),
            {
                "id": "demo_sensor", "title": "Demo", "version": "0.1.0",
                "config": {}, "http_allow": (), "commands": (command,),
                "snapshot": handler,
            },
        )

    def run_snapshot(self, fields, payload, tmp_path, identifiers="full"):
        return run(
            self.make_module(fields, payload),
            "housesitter.demo_sensor.snapshot", {}, tmp_path,
            identifiers=identifiers,
        )

    def test_untrusted_items_sanitised(self, tmp_path):
        fields = (sdk.Field("data.tags[]", "string", untrusted=True, max_len=8),)
        payload = {"tags": ["ok-example", "bad\x00thing", "toolonggggggg"]}
        outcome, _ = self.run_snapshot(fields, payload, tmp_path)
        assert outcome.exit_code == 0
        assert outcome.envelope["data"] == {
            "tags": ["ok-examp", "badthing", "toolongg"]
        }

    def test_identifier_items_kept_when_full(self, tmp_path):
        fields = (sdk.Field("data.tags[]", "string", identifier=True),)
        payload = {"tags": ["02:00:00:00:00:01"]}
        outcome, _ = self.run_snapshot(fields, payload, tmp_path)
        assert outcome.exit_code == 0
        assert outcome.envelope["data"] == payload

    def test_identifier_items_remove_list_when_none(self, tmp_path):
        fields = (sdk.Field("data.tags[]", "string", identifier=True),)
        payload = {"tags": ["02:00:00:00:00:01"]}
        outcome, _ = self.run_snapshot(
            fields, payload, tmp_path, identifiers="none"
        )
        assert outcome.exit_code == 0
        assert outcome.envelope["data"] == {}

    def test_declared_list_and_items_together(self, tmp_path):
        fields = (
            sdk.Field("data.tags", "array", identifier=True),
            sdk.Field("data.tags[]", "string"),
        )
        payload = {"tags": ["a-example", "b-example"]}
        outcome, _ = self.run_snapshot(fields, payload, tmp_path)
        assert outcome.exit_code == 0
        assert outcome.envelope["data"] == payload
        outcome, _ = self.run_snapshot(
            fields, payload, tmp_path, identifiers="none"
        )
        assert outcome.exit_code == 0
        assert outcome.envelope["data"] == {}


class TestFieldTreeNullability:
    def run_snapshot(self, fields, payload, tmp_path):
        command = sdk.Command(
            name="snapshot",
            handler="snapshot",
            description="Read demo sensors.",
            fields=fields,
        )

        def handler(self, ctx, params):
            return sdk.Result(data=payload)

        module_cls = type(
            "NullModule", (sdk.Module,),
            {
                "id": "demo_sensor", "title": "Demo", "version": "0.1.0",
                "config": {}, "http_allow": (), "commands": (command,),
                "snapshot": handler,
            },
        )
        return run(
            module_cls, "housesitter.demo_sensor.snapshot", {}, tmp_path
        )

    def test_non_nullable_list_null_rejected(self, tmp_path):
        fields = (
            sdk.Field("data.aps", "array", nullable=False),
            sdk.Field("data.aps[].x", "string"),
        )
        outcome, _ = self.run_snapshot(fields, {"aps": None}, tmp_path)
        line = failed(outcome, "upstream_unexpected")
        assert "(data.aps)" in line

    def test_non_nullable_object_null_rejected(self, tmp_path):
        fields = (
            sdk.Field("data.meta", "object", nullable=False),
            sdk.Field("data.meta.a", "string"),
        )
        outcome, _ = self.run_snapshot(fields, {"meta": None}, tmp_path)
        line = failed(outcome, "upstream_unexpected")
        assert "(data.meta)" in line

    def test_nullable_containers_accept_null(self, tmp_path):
        fields = (
            sdk.Field("data.aps", "array"),
            sdk.Field("data.aps[].x", "string"),
            sdk.Field("data.meta", "object"),
            sdk.Field("data.meta.a", "string"),
        )
        outcome, _ = self.run_snapshot(
            fields, {"aps": None, "meta": None}, tmp_path
        )
        assert outcome.exit_code == 0
        assert outcome.envelope["data"] == {"aps": None, "meta": None}


class TestNullIdentifiersOmitted:
    """``identifiers: none`` leaves identifier keys out even when null."""

    @pytest.mark.parametrize(
        "fields, data",
        [
            ((sdk.Field("data.mac", "string", identifier=True),), {"mac": None}),
            (
                (
                    sdk.Field("data.aps", "array", identifier=True),
                    sdk.Field("data.aps[].x", "integer"),
                ),
                {"aps": None},
            ),
            (
                (
                    sdk.Field("data.o", "object", identifier=True),
                    sdk.Field("data.o.x", "integer"),
                ),
                {"o": None},
            ),
            (
                (sdk.Field("data.ips[]", "string", identifier=True),),
                {"ips": None},
            ),
        ],
    )
    def test_null_identifier_key_is_dropped(self, fields, data):
        tree = runner._build_tree(list(fields))
        assert runner._project_node(tree, data, "data", True) == {}
        # With identifiers=full the null is kept as declared.
        assert runner._project_node(tree, data, "data", False) == data


class TestNestedNonFiniteParams:
    """Non-finite numbers are refused inside object and array params too."""

    @pytest.mark.parametrize(
        "param, value",
        [
            (sdk.Param("object", "Options."), {"x": float("nan")}),
            (sdk.Param("array", "Values."), [1, [float("inf")]]),
        ],
    )
    def test_nested_non_finite_is_bad_params(self, param, value):
        command = sdk.Command(
            "probe", handler="probe", description="Probe.", optional={"p": param}
        )
        with pytest.raises(sdk.CommandError) as excinfo:
            runner.validate_params(command, {"p": value})
        assert excinfo.value.code == "bad_params"

    def test_nested_non_finite_default_rejected(self):
        with pytest.raises(ValueError):
            sdk.Param("array", "Values.", default=[float("nan")])


class _FactoryClient:
    """Minimal stand-in for an HTTP client, recording how it was built."""

    def __init__(self, scheme, host, port, **kwargs):
        self.scheme = scheme
        self.host = host
        self.port = port
        self.kwargs = kwargs
        self.calls = []

    def request(self, method, target, headers=None, body=None, deadline_s=None):
        self.calls.append((method, target))
        from housesitter.core import http as http_core

        return http_core.Response(status=200, headers={}, body=b"{}")

    def clear_auth(self):
        pass

    def close(self):
        pass


def _http_probe_module():
    def probe(self, ctx, params):
        with ctx.http("http://127.0.0.1:9") as session:
            session.get("/api/x-example")
        return sdk.Result(data={"echo": "ok"})

    return type(
        "ProbeHttpModule",
        (sdk.Module,),
        {
            "id": "demo_sensor",
            "title": "Demo sensor",
            "version": "0.1.0",
            "config": {},
            "http_allow": (sdk.Allow("GET", r"/api/x-example"),),
            "commands": (PROBE_COMMAND,),
            "probe": probe,
        },
    )


class TestClientFactory:
    """``run_command`` passes ``client_factory`` through to the context."""

    def test_factory_receives_binding(self, tmp_path):
        created = []

        def factory(scheme, host, port, **kwargs):
            client = _FactoryClient(scheme, host, port, **kwargs)
            created.append(client)
            return client

        module_cls = _http_probe_module()
        outcome, _ = run(
            module_cls,
            "housesitter.demo_sensor.probe",
            {"count": 1},
            tmp_path,
            client_factory=factory,
        )
        assert outcome.exit_code == 0
        assert len(created) == 1
        client = created[0]
        assert (client.scheme, client.host, client.port) == ("http", "127.0.0.1", 9)
        assert [entry.method for entry in client.kwargs["allow"]] == ["GET"]
        assert client.kwargs["default_timeout_s"] == 15
        assert client.calls == [("GET", "/api/x-example")]

    def test_default_factory_is_http_client(self, tmp_path):
        from housesitter.core import context as context_mod
        from housesitter.core import http as http_core

        module_cls = make_probe_module()
        ctx = context_mod.ModuleContext(
            module_cls(),
            {},
            secrets_dir=tmp_path / "secrets",
            deadline_monotonic=100.0,
            store=None,
            client_factory=None,
        )
        assert ctx._client_factory is http_core.Client


def stored_files(tmp_path):
    """Every file under the test HOME's module data root."""
    root = tmp_path / ".local" / "share" / "housesitter"
    if not root.exists():
        return []
    return sorted(p for p in root.rglob("*") if p.is_file())


class TestFitBeforeSave:
    """The fit (full -> compact -> paging) is decided before saving.

    ARCHITECTURE section 5: projection and fitting failures leave no
    saved file; a page that cannot be paged, or a continuation that
    makes no progress, fails with its own message.
    """

    GET_COMMAND = sdk.Command(
        name="get",
        handler="get",
        description="Page demo readings.",
        optional={
            "section": sdk.Param("string", "Which list to continue."),
            "offset": sdk.Param("integer", "Where to continue."),
            "id": sdk.Param("string", "Saved result id."),
        },
        fields=(
            sdk.Field("data.items[]", "integer"),
            sdk.Field("data.note", "string", nullable=True),
        ),
    )

    STRING_COMMAND = sdk.Command(
        name="get",
        handler="get",
        description="Page demo lines.",
        optional={
            "section": sdk.Param("string", "Which list to continue."),
            "offset": sdk.Param("integer", "Where to continue."),
            "id": sdk.Param("string", "Saved result id."),
        },
        fields=(sdk.Field("data.items[]", "string"),),
    )

    def make_module(self, command, data, paging, save):
        def handler(self, ctx, params):
            return sdk.Result(data=data, paging=paging, save=save)

        return type(
            "FitModule", (sdk.Module,),
            {
                "id": "demo_sensor", "title": "Demo", "version": "0.1.0",
                "config": {}, "http_allow": (), "commands": (command,),
                "get": handler,
            },
        )

    def smallest_size(self, data, lists=("items",)):
        """Independently measure the all-emptied envelope (stand-in id)."""
        from housesitter.core import envelope as envelope_mod

        standin = "snapshot_00000000T000000Z_0000"
        emptied = dict(data)
        for name in lists:
            emptied[name] = []
        more = {
            "command": "housesitter.demo_sensor.get",
            "params": {
                "kind": "full", "id": standin,
                "section": lists[0], "offset": 0,
            },
            "remaining": {
                name: len(data[name]) for name in lists if data[name]
            },
        }
        expected = envelope_mod.build_ok(
            schema="housesitter.demo_sensor.get/1",
            module="demo_sensor",
            module_version="0.1.0",
            housesitter_version=__version__,
            collected_at="2026-11-04T15:15:00Z",
            source={},
            data=emptied,
            warnings=[],
            truncated=True,
            saved=standin,
            more=more,
        )
        return standin, envelope_mod.measure(envelope_mod.serialize(expected))

    def test_too_large_even_with_paging_saves_nothing(self, tmp_path):
        from housesitter.core import envelope as envelope_mod

        items = list(range(200))
        note = "n" * 100000
        module_cls = self.make_module(
            self.GET_COMMAND,
            {"items": items, "note": note},
            sdk.Paging(
                command="get", lists=("items",), params={"kind": "full"}
            ),
            save="snapshot",
        )
        outcome, _ = run(
            module_cls, "housesitter.demo_sensor.get", {}, tmp_path
        )
        _, size = self.smallest_size({"items": items, "note": note})
        assert size > envelope_mod.BUDGET_BYTES
        line = failed(outcome, "upstream_unexpected")
        assert outcome.error_reason == (
            "the result is too large even with paging: "
            f"the part that cannot be paged is {size} bytes; "
            f"the output limit is {envelope_mod.BUDGET_BYTES} bytes"
        )
        assert "90112" in line
        assert stored_files(tmp_path) == []

    def test_too_large_even_with_paging_measures_compact(self, tmp_path):
        from housesitter.core import envelope as envelope_mod

        items = list(range(200))
        full = {"items": items, "note": "n" * 100000}
        compact = {"items": items, "note": "c" * 95000}

        def handler(self, ctx, params):
            return sdk.Result(
                data=full,
                compact=compact,
                paging=sdk.Paging(
                    command="get", lists=("items",),
                    params={"kind": "full"},
                ),
                save="snapshot",
            )

        module_cls = type(
            "CompactFitModule", (sdk.Module,),
            {
                "id": "demo_sensor", "title": "Demo", "version": "0.1.0",
                "config": {}, "http_allow": (), "commands": (self.GET_COMMAND,),
                "get": handler,
            },
        )
        outcome, _ = run(
            module_cls, "housesitter.demo_sensor.get", {}, tmp_path
        )
        _, size_full = self.smallest_size(full)
        _, size_compact = self.smallest_size(compact)
        assert size_compact > envelope_mod.BUDGET_BYTES
        assert size_compact < size_full
        line = failed(outcome, "upstream_unexpected")
        assert outcome.error_reason == (
            "the result is too large even with paging: "
            f"the part that cannot be paged is {size_compact} bytes; "
            f"the output limit is {envelope_mod.BUDGET_BYTES} bytes"
        )
        assert str(size_full) not in line
        assert stored_files(tmp_path) == []

    def test_too_large_without_paging_saves_nothing(self, tmp_path):
        module_cls = self.make_module(
            self.GET_COMMAND,
            {"items": list(range(30000)), "note": "n" * 100000},
            None,
            save="snapshot",
        )
        outcome, _ = run(
            module_cls, "housesitter.demo_sensor.get", {}, tmp_path
        )
        line = failed(outcome, "upstream_unexpected")
        assert outcome.error_reason == "the result is too large for the output limit"
        assert "paging" not in line
        assert stored_files(tmp_path) == []

    @pytest.mark.parametrize("start", [{"items": 0}, {"items": 7}])
    def test_no_progress_continuation_fails(self, tmp_path, start):
        big = "s" * 95000
        module_cls = self.make_module(
            self.STRING_COMMAND,
            {"items": [big]},
            sdk.Paging(
                command="get",
                lists=("items",),
                params={"id": "snapshot_20261104T151500Z_ab12"},
                start=start,
            ),
            save=None,
        )
        outcome, _ = run(
            module_cls, "housesitter.demo_sensor.get", {}, tmp_path
        )
        line = failed(outcome, "upstream_unexpected")
        assert line.endswith("one item in items is larger than the output limit")
        assert outcome.error_reason == (
            "one item in items is larger than the output limit"
        )
        assert outcome.envelope["ok"] is False

    def test_first_page_may_keep_zero_items(self, tmp_path):
        big = "s" * 95000
        module_cls = self.make_module(
            self.STRING_COMMAND,
            {"items": [big]},
            sdk.Paging(
                command="get", lists=("items",), params={"kind": "full"}
            ),
            save="snapshot",
        )
        outcome, _ = run(
            module_cls, "housesitter.demo_sensor.get", {}, tmp_path
        )
        assert outcome.exit_code == 0
        assert outcome.envelope["truncated"] is True
        assert outcome.envelope["data"] == {"items": []}
        more = outcome.envelope["more"]
        assert more["params"]["section"] == "items"
        assert more["params"]["offset"] == 0
        assert more["remaining"] == {"items": 1}
        assert more["params"]["id"] == outcome.envelope["saved"]

    def test_continuation_with_progress_still_works(self, tmp_path):
        items = [f"line-{index:05d}-example" for index in range(6000)]
        module_cls = self.make_module(
            self.STRING_COMMAND,
            {"items": items},
            sdk.Paging(
                command="get",
                lists=("items",),
                params={"kind": "full"},
                start={"items": 100},
            ),
            save="snapshot",
        )
        outcome, _ = run(
            module_cls, "housesitter.demo_sensor.get", {}, tmp_path
        )
        assert outcome.exit_code == 0
        assert outcome.envelope["truncated"] is True
        kept = len(outcome.envelope["data"]["items"])
        assert 0 < kept < len(items)
        assert outcome.envelope["data"]["items"] == items[:kept]
        more = outcome.envelope["more"]
        assert more["params"]["offset"] == 100 + kept
        assert more["params"]["id"] == outcome.envelope["saved"]

    def test_unfetchable_paging_saves_nothing(self, tmp_path):
        module_cls = self.make_module(
            self.GET_COMMAND,
            {"items": list(range(30000)), "note": "n"},
            sdk.Paging(command="missing", lists=("items",)),
            save="snapshot",
        )
        outcome, _ = run(
            module_cls, "housesitter.demo_sensor.get", {}, tmp_path
        )
        line = failed(outcome, "upstream_unexpected")
        assert (
            "the module's paging cannot fetch the rest of this result"
            in line
        )
        assert stored_files(tmp_path) == []

    def test_field_mismatch_saves_nothing(self, tmp_path):
        command = sdk.Command(
            name="get",
            handler="get",
            description="Page demo readings.",
            fields=(sdk.Field("data.count", "integer"),),
        )
        module_cls = self.make_module(
            command,
            {"count": "three"},
            sdk.Paging(command="get", lists=("items",)),
            save="snapshot",
        )
        outcome, _ = run(
            module_cls, "housesitter.demo_sensor.get", {}, tmp_path
        )
        line = failed(outcome, "upstream_unexpected")
        assert (
            "module output does not match its declared fields (data.count)"
            in line
        )
        assert stored_files(tmp_path) == []

    def test_truncated_save_keeps_full_result(self, tmp_path):
        from housesitter.core.store import FileStore

        big = list(range(30000))
        outcome, _ = run(
            make_paged_module(big), "housesitter.demo_sensor.get", {},
            tmp_path,
        )
        assert outcome.exit_code == 0
        assert outcome.envelope["truncated"] is True
        kept = outcome.envelope["data"]["items"]
        assert 0 < len(kept) < len(big)
        assert kept == big[: len(kept)]
        assert outcome.envelope["more"]["params"]["id"] == (
            outcome.envelope["saved"]
        )
        store = FileStore("demo_sensor", env={"HOME": str(tmp_path)})
        saved = store.load(outcome.envelope["saved"])
        assert saved["data"]["items"] == big
        assert saved["data"]["note"] == "n"

    def test_no_progress_after_empty_leading_list_fails(self, tmp_path):
        # Deep review: an empty first list must not become the section
        # ``more`` names; the first list actually cut is ``items``.
        command = sdk.Command(
            name="get",
            handler="get",
            description="Page demo lines.",
            optional={
                "section": sdk.Param("string", "Which list to continue."),
                "offset": sdk.Param("integer", "Where to continue."),
                "id": sdk.Param("string", "Saved result id."),
            },
            fields=(
                sdk.Field("data.empty[]", "string"),
                sdk.Field("data.items[]", "string"),
            ),
        )
        module_cls = self.make_module(
            command,
            {"empty": [], "items": ["s" * 95000]},
            sdk.Paging(
                command="get",
                lists=("empty", "items"),
                params={"id": "snapshot_20261104T151500Z_ab12"},
                start={"empty": 0, "items": 0},
            ),
            save=None,
        )
        outcome, _ = run(
            module_cls, "housesitter.demo_sensor.get", {}, tmp_path
        )
        failed(outcome, "upstream_unexpected")
        assert outcome.error_reason == (
            "one item in items is larger than the output limit"
        )

    def test_unserialisable_paging_params_fail_cleanly(self, tmp_path):
        # Deep review: a non-JSON value in Paging.params must become an
        # error outcome, not an exception escaping run_command.
        module_cls = self.make_module(
            self.GET_COMMAND,
            {"items": list(range(30000)), "note": "n"},
            sdk.Paging(
                command="get", lists=("items",),
                params={"kind": {1}},
            ),
            save="snapshot",
        )
        outcome, _ = run(
            module_cls, "housesitter.demo_sensor.get", {}, tmp_path
        )
        failed(outcome, "upstream_unexpected")
        assert outcome.error_reason == "the result is not valid JSON"
        assert stored_files(tmp_path) == []

    def test_first_page_skips_empty_leading_list(self, tmp_path):
        # Gate 2: on a first page an empty first list must not be named
        # in ``more``; the cut list ``b`` is.
        command = sdk.Command(
            name="get",
            handler="get",
            description="Page demo readings.",
            optional={
                "section": sdk.Param("string", "Which list to continue."),
                "offset": sdk.Param("integer", "Where to continue."),
                "id": sdk.Param("string", "Saved result id."),
            },
            fields=(
                sdk.Field("data.a[]", "integer"),
                sdk.Field("data.b[]", "integer"),
            ),
        )
        big = list(range(30000))
        module_cls = self.make_module(
            command,
            {"a": [], "b": big},
            sdk.Paging(command="get", lists=("a", "b")),
            save="snapshot",
        )
        outcome, _ = run(
            module_cls, "housesitter.demo_sensor.get", {}, tmp_path
        )
        assert outcome.exit_code == 0
        kept = len(outcome.envelope["data"]["b"])
        assert 0 < kept < len(big)
        more = outcome.envelope["more"]
        assert more["params"]["section"] == "b"
        assert more["params"]["offset"] == kept
        assert more["remaining"] == {"b": len(big) - kept}

    def test_standin_id_matches_real_id_size(self, tmp_path):
        # Gate 2: the dry run is only exact if the stand-in id measures
        # exactly like the id the store really returns.
        from housesitter.core import envelope as envelope_mod
        from housesitter.core.store import FileStore

        store = FileStore("demo_sensor", env={"HOME": str(tmp_path)})
        for kind in ("snapshot", "k", "a" * 32):
            real = store.save(kind, {"data": {}})
            standin = f"{kind}_00000000T000000Z_0000"
            assert sdk._STORE_ID_RE.fullmatch(real)
            assert sdk._STORE_ID_RE.fullmatch(standin)
            assert len(real) == len(standin)
            assert envelope_mod.measure(real) == envelope_mod.measure(standin)

    @pytest.mark.parametrize("items", [None, 5])
    def test_too_big_with_absent_paging_lists_saves_nothing(
        self, tmp_path, items
    ):
        # Gate 2: paging declared, but no declared list is present as a
        # list: the generic too-large failure, and nothing saved.
        data = {"note": "n" * 100000}
        if items is not None:
            data["items"] = items
        command = sdk.Command(
            name="get",
            handler="get",
            description="Page demo readings.",
            optional={
                "section": sdk.Param("string", "Which list to continue."),
                "offset": sdk.Param("integer", "Where to continue."),
                "id": sdk.Param("string", "Saved result id."),
            },
            fields=(
                sdk.Field("data.note", "string"),
                sdk.Field("data.items", "integer", nullable=True),
            ),
        )
        module_cls = self.make_module(
            command, data,
            sdk.Paging(command="get", lists=("items",)),
            save="snapshot",
        )
        outcome, _ = run(
            module_cls, "housesitter.demo_sensor.get", {}, tmp_path
        )
        failed(outcome, "upstream_unexpected")
        assert outcome.error_reason == (
            "the result is too large for the output limit"
        )
        assert stored_files(tmp_path) == []


def _deep_list(depth, leaf=0):
    """A list nested ``depth`` levels deep, built iteratively."""
    value = leaf
    for _ in range(depth):
        value = [value]
    return value


def _deep_dict(depth, leaf=0):
    """A dict nested ``depth`` levels deep, built iteratively."""
    value = leaf
    for _ in range(depth):
        value = {"k": value}
    return value


class TestDeepNesting:
    """Values nested past the recursion limit fail cleanly (issue #75).

    ``run_command`` must return an error ``Outcome``, never let
    ``RecursionError`` escape: module-written ``Paging.params`` become
    ``upstream_unexpected`` ("the result is not valid JSON"), and
    caller-supplied params become ``bad_params`` ("params are nested
    too deeply") without running the handler. Recursion limits differ
    between Python versions, so only depth 200,000 pins the failure;
    at borderline depths the tests pin only that an ``Outcome`` comes
    back and nothing is half-saved.
    """

    GET_COMMAND = sdk.Command(
        name="get",
        handler="get",
        description="Page demo readings.",
        optional={
            "section": sdk.Param("string", "Which list to continue."),
            "offset": sdk.Param("integer", "Where to continue."),
            "id": sdk.Param("string", "Saved result id."),
            "deep_list": sdk.Param("array", "Nested list to replay."),
            "deep_dict": sdk.Param("object", "Nested object to replay."),
        },
        fields=(
            sdk.Field("data.items[]", "integer"),
            sdk.Field("data.note", "string", nullable=True),
        ),
    )

    def make_module(self, data, paging, save):
        def handler(self, ctx, params):
            return sdk.Result(data=data, paging=paging, save=save)

        return type(
            "DeepModule", (sdk.Module,),
            {
                "id": "demo_sensor", "title": "Demo", "version": "0.1.0",
                "config": {}, "http_allow": (),
                "commands": (self.GET_COMMAND,),
                "get": handler,
            },
        )

    def run_paged(self, tmp_path, deep, save):
        module_cls = self.make_module(
            {"items": list(range(30000)), "note": "n"},
            sdk.Paging(
                command="get", lists=("items",),
                params={
                    "id": "x",
                    "deep_list" if isinstance(deep, list) else "deep_dict": deep,
                },
            ),
            save,
        )
        return run(module_cls, "housesitter.demo_sensor.get", {}, tmp_path)

    def make_truncating_module(self):
        """30,000 integers with shallow paging params, unsaved.

        Truncation reaches the self-replay check (the guard only
        applies to unsaved results), and the replay params validate,
        so a forced RecursionError in the check is the only failure.
        """
        return self.make_module(
            {"items": list(range(30000)), "note": "n"},
            sdk.Paging(command="get", lists=("items",), params={"id": "x"}),
            save=None,
        )

    @pytest.mark.parametrize("shape", ["list", "dict"])
    @pytest.mark.parametrize("save", [None, "snapshot"])
    def test_deeply_nested_paging_params_fail_cleanly(
        self, tmp_path, shape, save
    ):
        # Depth 200,000 is past the recursion limit on every supported
        # Python, so the clean error is pinned, not just no-crash.
        if shape == "list":
            deep = _deep_list(200000)
        else:
            deep = _deep_dict(200000)
        outcome, _ = self.run_paged(tmp_path, deep, save)
        failed(outcome, "upstream_unexpected")
        assert outcome.error_reason == "the result is not valid JSON"
        assert stored_files(tmp_path) == []

    @pytest.mark.parametrize("depth", [1200, 5000])
    @pytest.mark.parametrize("shape", ["list", "dict"])
    @pytest.mark.parametrize("save", [None, "snapshot"])
    def test_borderline_paging_params_never_raise(
        self, tmp_path, depth, shape, save
    ):
        # Newer Pythons may legitimately serialise these depths, so this
        # pins only that an Outcome comes back: exit 0 with a page, or
        # the clean error with nothing saved.
        if shape == "list":
            deep = _deep_list(depth)
        else:
            deep = _deep_dict(depth)
        outcome, _ = self.run_paged(tmp_path, deep, save)
        assert outcome.exit_code in (0, 1)
        if outcome.exit_code == 1:
            failed(outcome, "upstream_unexpected")
            assert outcome.error_reason == "the result is not valid JSON"
            assert stored_files(tmp_path) == []
        else:
            assert outcome.envelope["ok"] is True
            assert outcome.envelope["truncated"] is True

    @pytest.mark.parametrize("shape", ["list", "dict"])
    @pytest.mark.parametrize("save", [None, "snapshot"])
    def test_shallow_paging_params_still_page(self, tmp_path, shape, save):
        # Depth 200 stays servable on every supported Python.
        if shape == "list":
            deep = _deep_list(200)
        else:
            deep = _deep_dict(200)
        outcome, _ = self.run_paged(tmp_path, deep, save)
        assert outcome.exit_code == 0
        assert outcome.envelope["truncated"] is True
        # The follow-up call Muse would make is accepted as well.
        accepted = runner.validate_params(
            self.GET_COMMAND, outcome.envelope["more"]["params"]
        )
        assert accepted["section"] == "items"

    def test_replay_check_fails_cleanly_without_mocks(self, tmp_path):
        # At the default recursion limit, some depths serialise but
        # overflow in the replay check's param validation. Which depths
        # depends on the Python version and the stack, so this walks
        # across them: each gives a page or the clean error, never an
        # exception. The mocked tests below pin each handler exactly.
        for depth in range(200, 1001, 100):
            outcome, _ = self.run_paged(tmp_path, _deep_list(depth), None)
            if outcome.exit_code == 0:
                assert outcome.envelope["truncated"] is True
                continue
            failed(outcome, "upstream_unexpected")
            assert outcome.error_reason == "the result is not valid JSON"
        assert stored_files(tmp_path) == []

    def check_caller_too_deep(self, tmp_path, raw):
        """Run probe params that must fail before the handler runs."""
        calls = []

        def handler(self, ctx, params):
            calls.append(params)
            return echo_handler(self, ctx, params)

        outcome, stderr_text = run(
            make_probe_module(handler),
            "housesitter.demo_sensor.probe", raw, tmp_path,
        )
        failed(outcome, "bad_params")
        assert outcome.error_reason == "params are nested too deeply"
        assert calls == []
        dumped = json.dumps(outcome.envelope, ensure_ascii=False)
        assert "nest-marker-1" not in dumped
        assert "nest-marker-1" not in stderr_text

    @pytest.mark.parametrize("as_bytes", [False, True])
    def test_deeply_nested_caller_params_text_fail_cleanly(
        self, tmp_path, as_bytes
    ):
        # 200,000 levels is past the JSON decoder's limit on every
        # supported Python. The handler must not run, and the reason
        # names the problem without echoing the value.
        raw = (
            '{"count": 1, "tags": '
            + "[" * 200000 + '"nest-marker-1"' + "]" * 200000 + "}"
        )
        if as_bytes:
            raw = raw.encode("utf-8")
        self.check_caller_too_deep(tmp_path, raw)

    @pytest.mark.parametrize("shape", ["list", "dict"])
    def test_deeply_nested_caller_params_dict_fail_cleanly(
        self, tmp_path, shape
    ):
        # A dict passed directly skips the decoder but still blows up
        # in validation (sdk._has_non_finite walks values recursively)
        # or the pre-handler copy.
        if shape == "list":
            raw = {"count": 1, "tags": _deep_list(200000, "nest-marker-1")}
        else:
            raw = {"count": 1, "opts": _deep_dict(200000, "nest-marker-1")}
        self.check_caller_too_deep(tmp_path, raw)

    def test_self_referencing_caller_params_fail_cleanly(self, tmp_path):
        # Circular, not merely deep: no depth limit can save this, so it
        # pins the RecursionError mapping itself. The handler must not run.
        cyclic: list = []
        cyclic.append(cyclic)
        calls = []

        def handler(self, ctx, params):
            calls.append(params)
            return echo_handler(self, ctx, params)

        outcome, _ = run(
            make_probe_module(handler),
            "housesitter.demo_sensor.probe",
            {"count": 1, "tags": cyclic}, tmp_path,
        )
        failed(outcome, "bad_params")
        assert outcome.error_reason == "params are nested too deeply"
        assert calls == []

    def test_moderately_nested_caller_params_still_work(self, tmp_path):
        outcome, _ = run(
            make_probe_module(), "housesitter.demo_sensor.probe",
            {"count": 1, "tags": _deep_list(200)}, tmp_path,
        )
        assert outcome.exit_code == 0
        assert echo_data(outcome)["count"] == 1

    def test_replay_wire_recursion_fails_cleanly(self, tmp_path, monkeypatch):
        # The self-replay check (the D39 endless-paging guard) must map
        # RecursionError to the same clean error as unserialisable
        # paging params: returning False would silently switch the guard
        # off. The size fit serialises the same params first, so no input
        # overflows here alone on every Python: force it with a mock.
        def boom(value):
            raise RecursionError("forced for the replay check")

        monkeypatch.setattr(runner, "_normalise_json_keys", boom)
        outcome, _ = run(
            self.make_truncating_module(),
            "housesitter.demo_sensor.get", {}, tmp_path,
        )
        failed(outcome, "upstream_unexpected")
        assert outcome.error_reason == "the result is not valid JSON"
        assert stored_files(tmp_path) == []

    def test_replay_validation_recursion_fails_cleanly(
        self, tmp_path, monkeypatch
    ):
        # Same as above, but the RecursionError comes from validating
        # the replay params (sdk._has_non_finite walks them
        # recursively). Replay params always carry section/offset; the
        # caller's params here do not, so only the replay call raises.
        real_validate = runner.validate_params

        def validate_replay(command, raw):
            if "section" in raw:
                raise RecursionError("forced for the replay check")
            return real_validate(command, raw)

        monkeypatch.setattr(runner, "validate_params", validate_replay)
        outcome, _ = run(
            self.make_truncating_module(),
            "housesitter.demo_sensor.get", {}, tmp_path,
        )
        failed(outcome, "upstream_unexpected")
        assert outcome.error_reason == "the result is not valid JSON"
        assert stored_files(tmp_path) == []

    def test_replay_comparison_recursion_fails_cleanly(
        self, tmp_path, monkeypatch
    ):
        # Same as above, but wire normalisation and validation succeed
        # and the RecursionError comes from the canonical-JSON
        # comparison: only the first normalisation (the wire side) runs
        # for real.
        real_normalise = runner._normalise_json_keys
        state = {"calls": 0}

        def normalise_once(value):
            state["calls"] += 1
            if state["calls"] > 1:
                raise RecursionError("forced for the replay check")
            return real_normalise(value)

        monkeypatch.setattr(runner, "_normalise_json_keys", normalise_once)
        outcome, _ = run(
            self.make_truncating_module(),
            "housesitter.demo_sensor.get", {}, tmp_path,
        )
        failed(outcome, "upstream_unexpected")
        assert outcome.error_reason == "the result is not valid JSON"
        assert stored_files(tmp_path) == []


class TestSelfReplayingMore:
    """A ``more`` equal to the call that produced it must fail, not loop.

    A paging command that omits ``start`` and whose first remaining item
    alone exceeds the budget keeps zero items and returns a ``more``
    identical to the current call; replaying it would loop forever, so
    the run fails with the no-progress error instead.
    """

    SELF_COMMAND = sdk.Command(
        name="get",
        handler="get",
        description="Page demo readings.",
        optional={
            "id": sdk.Param("string", "Saved result id."),
            "section": sdk.Param("string", "Which list to continue."),
            "offset": sdk.Param("integer", "Where to continue.", default=0),
        },
        fields=(sdk.Field("data.items[]", "string"),),
    )

    def make_module(self):
        big = "s" * 95000

        def handler(self, ctx, params):
            return sdk.Result(
                data={"items": [big]},
                paging=sdk.Paging(
                    command="get", lists=("items",),
                    params={"id": params["id"]},
                ),
            )

        return type(
            "SelfPagingModule", (sdk.Module,),
            {
                "id": "demo_sensor", "title": "Demo", "version": "0.1.0",
                "config": {}, "http_allow": (), "commands": (self.SELF_COMMAND,),
                "get": handler,
            },
        )

    @pytest.mark.parametrize(
        "raw",
        [
            {
                "id": "snapshot_20261104T151500Z_ab12",
                "section": "items", "offset": 0,
            },
            {"id": "snapshot_20261104T151500Z_ab12", "section": "items"},
        ],
    )
    def test_self_replaying_more_fails(self, tmp_path, raw):
        outcome, _ = run(
            self.make_module(), "housesitter.demo_sensor.get", raw, tmp_path
        )
        line = failed(outcome, "upstream_unexpected")
        assert outcome.error_reason == (
            "one item in items is larger than the output limit"
        )
        assert line.endswith("one item in items is larger than the output limit")

    def make_mutating_module(self, mutate):
        command = self.SELF_COMMAND

        def handler(self, ctx, params):
            mutate(params)
            return sdk.Result(
                data={"items": ["s" * 95000]},
                paging=sdk.Paging(
                    command="get", lists=("items",),
                    params={"id": params["id"]},
                ),
            )

        return type(
            "MutatingPagingModule", (sdk.Module,),
            {
                "id": "demo_sensor", "title": "Demo", "version": "0.1.0",
                "config": {}, "http_allow": (), "commands": (command,),
                "get": handler,
            },
        )

    def test_handler_popping_section_still_fails(self, tmp_path):
        # The handler removes ``section`` from the params dict it was
        # given. The guard must compare against a copy taken before the
        # call, so the replay is still detected.
        module = self.make_mutating_module(lambda p: p.pop("section", None))
        outcome, _ = run(
            module, "housesitter.demo_sensor.get",
            {
                "id": "snapshot_20261104T151500Z_ab12",
                "section": "items", "offset": 0,
            },
            tmp_path,
        )
        line = failed(outcome, "upstream_unexpected")
        assert outcome.error_reason == (
            "one item in items is larger than the output limit"
        )
        assert line.endswith("one item in items is larger than the output limit")

    def test_handler_adding_key_still_fails(self, tmp_path):
        # The handler adds a key the call never carried. The guard must
        # compare against a copy taken before the call, so the replay is
        # still detected.
        def mutate(params):
            params["zzz"] = "injected"

        module = self.make_mutating_module(mutate)
        outcome, _ = run(
            module, "housesitter.demo_sensor.get",
            {
                "id": "snapshot_20261104T151500Z_ab12",
                "section": "items", "offset": 0,
            },
            tmp_path,
        )
        line = failed(outcome, "upstream_unexpected")
        assert outcome.error_reason == (
            "one item in items is larger than the output limit"
        )
        assert line.endswith("one item in items is larger than the output limit")

    NESTED_COMMAND = sdk.Command(
        name="get",
        handler="get",
        description="Page demo readings.",
        optional={
            "id": sdk.Param("string", "Saved result id."),
            "section": sdk.Param("string", "Which list to continue."),
            "offset": sdk.Param("integer", "Where to continue.", default=0),
            "opts": sdk.Param("object", "Options."),
        },
        fields=(sdk.Field("data.items[]", "string"),),
    )

    def test_handler_mutating_nested_value_still_fails(self, tmp_path):
        # The handler mutates a nested value in place. A shallow copy
        # would share that object and miss the replay; only a deep copy
        # taken before the call keeps the guard working.
        def handler(self, ctx, params):
            params["opts"]["level"] = 999
            return sdk.Result(
                data={"items": ["s" * 95000]},
                paging=sdk.Paging(
                    command="get", lists=("items",),
                    params={"id": params["id"], "opts": {"level": 0}},
                ),
            )

        module = type(
            "NestedMutatingPagingModule", (sdk.Module,),
            {
                "id": "demo_sensor", "title": "Demo", "version": "0.1.0",
                "config": {}, "http_allow": (),
                "commands": (self.NESTED_COMMAND,),
                "get": handler,
            },
        )
        outcome, _ = run(
            module, "housesitter.demo_sensor.get",
            {
                "id": "snapshot_20261104T151500Z_ab12",
                "section": "items", "offset": 0,
                "opts": {"level": 0},
            },
            tmp_path,
        )
        line = failed(outcome, "upstream_unexpected")
        assert outcome.error_reason == (
            "one item in items is larger than the output limit"
        )
        assert line.endswith("one item in items is larger than the output limit")

    def test_first_page_without_section_still_pages(self, tmp_path):
        # The current call carries no ``section`` (it has no default), so
        # the returned ``more`` differs from the call: truncation succeeds.
        outcome, _ = run(
            self.make_module(), "housesitter.demo_sensor.get",
            {"id": "snapshot_20261104T151500Z_ab12"}, tmp_path,
        )
        assert outcome.exit_code == 0
        assert outcome.envelope["truncated"] is True
        assert outcome.envelope["data"] == {"items": []}
        more = outcome.envelope["more"]
        assert more["command"] == "housesitter.demo_sensor.get"
        assert more["params"]["section"] == "items"
        assert more["params"]["offset"] == 0
        assert more["remaining"] == {"items": 1}


class TestRepeatPageReason:
    """When the self-replay page kept items, the failure says so.

    Zero kept items means the first remaining item alone exceeds the
    budget (``one item in <section> is larger than the output limit``).
    One or more kept items means truncation found a page whose ``more``
    replays the call that produced it, so replaying would fetch the same
    page forever: ``upstream_unexpected`` with exactly
    "the module's paging would repeat the same page".
    """

    ITEM = "x" * 20000

    COMMAND = sdk.Command(
        name="get",
        handler="get",
        description="Page demo readings.",
        optional={
            "id": sdk.Param("string", "Saved result id."),
            "section": sdk.Param("string", "Which list to continue."),
            "offset": sdk.Param("integer", "Where to continue.", default=0),
        },
        fields=(sdk.Field("data.items[]", "string"),),
    )

    def make_module(self, save=None):
        items = [self.ITEM] * 10

        def handler(self, ctx, params):
            return sdk.Result(
                data={"items": list(items)},
                paging=sdk.Paging(
                    command="get", lists=("items",),
                    params={"id": params["id"]},
                ),
                save=save,
            )

        return type(
            "RepeatPagingModule", (sdk.Module,),
            {
                "id": "demo_sensor", "title": "Demo", "version": "0.1.0",
                "config": {}, "http_allow": (),
                "commands": (self.COMMAND,),
                "get": handler,
            },
        )

    def test_repeat_page_reason(self, tmp_path):
        module = self.make_module()
        first, _ = run(
            module, "housesitter.demo_sensor.get",
            {"id": "snapshot_20261104T151500Z_ab12"}, tmp_path,
        )
        assert first.exit_code == 0
        kept = len(first.envelope["data"]["items"])
        assert kept == 4
        outcome, _ = run(
            module, "housesitter.demo_sensor.get",
            {
                "id": "snapshot_20261104T151500Z_ab12",
                "section": "items", "offset": kept,
            },
            tmp_path,
        )
        line = failed(outcome, "upstream_unexpected")
        assert outcome.error_reason == (
            "the module's paging would repeat the same page"
        )
        assert line.endswith("the module's paging would repeat the same page")

    def test_save_disables_self_replay_guard(self, tmp_path):
        # With Result.save set the self-replay guard does not apply:
        # ``more`` names the newly saved id, which cannot equal the id
        # of any existing file (the link never overwrites), so the
        # follow-up is a different call. Even when the invocation id has
        # the stand-in shape, the run succeeds and ``more`` names the
        # real saved id, which loads.
        from housesitter.core.store import FileStore

        module = self.make_module(save="snapshot")
        standin = "snapshot_00000000T000000Z_0000"
        outcome, _ = run(
            module, "housesitter.demo_sensor.get",
            {"id": standin, "section": "items", "offset": 4},
            tmp_path,
        )
        assert outcome.exit_code == 0
        assert outcome.envelope["truncated"] is True
        saved_id = outcome.envelope["saved"]
        assert outcome.envelope["more"]["params"]["id"] == saved_id
        assert saved_id != standin
        store = FileStore("demo_sensor", env={"HOME": str(tmp_path)})
        assert store.load(saved_id)["data"]["items"] == [self.ITEM] * 10

    def test_save_still_fails_before_saving_on_zero_progress(self, tmp_path):
        # The start-entry zero-progress check is unchanged: with save
        # set, a continuation that keeps zero items of its start section
        # fails before anything is saved, so no file is left behind.
        big = "s" * 95000

        def handler(self, ctx, params):
            return sdk.Result(
                data={"items": [big]},
                paging=sdk.Paging(
                    command="get", lists=("items",),
                    params={"id": params["id"]},
                    start={"items": 0},
                ),
                save="snapshot",
            )

        module_cls = type(
            "ZeroProgressSaveModule", (sdk.Module,),
            {
                "id": "demo_sensor", "title": "Demo", "version": "0.1.0",
                "config": {}, "http_allow": (), "commands": (self.COMMAND,),
                "get": handler,
            },
        )
        outcome, _ = run(
            module_cls, "housesitter.demo_sensor.get",
            {"id": "snapshot_20261104T151500Z_ab12"}, tmp_path,
        )
        line = failed(outcome, "upstream_unexpected")
        assert outcome.error_reason == (
            "one item in items is larger than the output limit"
        )
        assert line.endswith("one item in items is larger than the output limit")
        assert stored_files(tmp_path) == []

    def test_invalid_replay_params_guard_does_not_apply(self, tmp_path):
        # The paging ``params`` carry a key the paging command does not
        # declare, so the replay params do not validate and the guard
        # does not apply (replay validity stays unchecked, as documented).
        # The outcome is whatever it was before the guard: the looser
        # fetchability check passes, so the empty first page succeeds.
        def handler(self, ctx, params):
            return sdk.Result(
                data={"items": ["s" * 95000]},
                paging=sdk.Paging(
                    command="get", lists=("items",),
                    params={"id": params["id"], "bogus": "x"},
                ),
            )

        module = type(
            "BogusPagingModule", (sdk.Module,),
            {
                "id": "demo_sensor", "title": "Demo", "version": "0.1.0",
                "config": {}, "http_allow": (),
                "commands": (self.COMMAND,),
                "get": handler,
            },
        )
        outcome, _ = run(
            module, "housesitter.demo_sensor.get",
            {
                "id": "snapshot_20261104T151500Z_ab12",
                "section": "items", "offset": 0,
            },
            tmp_path,
        )
        assert outcome.exit_code == 0
        assert outcome.envelope["truncated"] is True
        assert outcome.envelope["data"] == {"items": []}
        more = outcome.envelope["more"]
        assert more["command"] == "housesitter.demo_sensor.get"
        assert more["params"]["section"] == "items"
        assert more["params"]["offset"] == 0
        assert more["params"]["bogus"] == "x"
        assert more["remaining"] == {"items": 1}
