"""Pin run-history recording in the runner (docs/TRANSPARENCY.md).

A tiny test module stands in for real collectors: no network, no
upstream fixtures, invented data only. History assertions pin every
recorded field.
"""

from __future__ import annotations

import io
import json
import re
import time
from datetime import datetime, timezone

from housesitter import sdk
from housesitter.core import activity, envelope, runner
from housesitter.core.cli import main as cli_main
from housesitter.core.config import load_config
from housesitter.core.registry import Registry
from housesitter.modules.unifi_wifi import UniFiWifi

START = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)
STAMP = "2026-12-21T12:00:00Z"
WARNING = "Run history could not be written."

_BIG_FIELDS = tuple(
    sdk.Field(f"data.f{index:02d}", "string") for index in range(25)
)

# Padding for the "tight" command, sized by its test.
_tight_pad = "x" * 100


class Hist(sdk.Module):
    id = "hist"
    title = "Hist"
    version = "0.1.0"
    commands = (
        sdk.Command(
            name="snapshot",
            handler="snapshot",
            description="Collect a reading.",
            fields=(sdk.Field("data.value_c", "number"),),
            collects=True,
        ),
        sdk.Command(
            name="peek",
            handler="peek",
            description="Peek without collecting.",
            fields=(sdk.Field("data.value_c", "number"),),
        ),
        sdk.Command(
            name="get",
            handler="get",
            description="Read a saved reading.",
            required={"id": sdk.Param("string", "Saved id.")},
            fields=(sdk.Field("data.value_c", "number"),),
        ),
        sdk.Command(
            name="fail",
            handler="fail",
            description="Fail a collection.",
            collects=True,
        ),
        sdk.Command(
            name="slow",
            handler="slow",
            description="Outlast its deadline.",
            timeout_ms=6_000,
            collects=True,
        ),
        sdk.Command(
            name="huge",
            handler="huge",
            description="Return more than fits.",
            fields=_BIG_FIELDS,
            collects=True,
        ),
        sdk.Command(
            name="badsave",
            handler="badsave",
            description="Save under a bad kind.",
            collects=True,
        ),
        sdk.Command(
            name="tight",
            handler="tight",
            description="Return a result sized near the budget.",
            fields=(sdk.Field("data.pad", "string"),),
            collects=True,
        ),
    )

    def snapshot(self, ctx, params):
        return sdk.Result(data={"value_c": 21}, save="snapshot")

    def peek(self, ctx, params):
        return sdk.Result(data={"value_c": 21})

    def get(self, ctx, params):
        try:
            obj = ctx.store.load(params["id"])
        except Exception as exc:
            code = getattr(exc, "code", "not_found")
            raise sdk.CommandError(
                code, "Cannot load that saved reading."
            ) from None
        return sdk.Result(
            data=obj["data"],
            source=obj["source"],
            label=obj["label"],
            collected_at=obj["collected_at"],
            warnings=obj["warnings"],
        )

    def fail(self, ctx, params):
        raise sdk.CommandError("upstream_tls", "boom")

    def slow(self, ctx, params):
        time.sleep(5)
        return sdk.Result(data={"value_c": 21})

    def huge(self, ctx, params):
        return sdk.Result(
            data={f"f{index:02d}": "x" * 4096 for index in range(25)},
            save="snapshot",
        )

    def badsave(self, ctx, params):
        ctx.store.save("BAD KIND", {})
        return sdk.Result(data={"value_c": 21})

    def tight(self, ctx, params):
        return sdk.Result(
            data={"pad": _tight_pad}, compact={"pad": "small"}
        )


class BoomInit(sdk.Module):
    id = "boom"
    title = "Boom"
    version = "0.1.0"
    commands = (
        sdk.Command(
            name="snapshot",
            handler="snapshot",
            description="Collect a reading.",
            collects=True,
        ),
    )

    def __init__(self):
        raise RuntimeError("boom")

    def snapshot(self, ctx, params):
        return sdk.Result(data={})


def _home(tmp_path, config_obj=None):
    home = tmp_path / "home"
    config_dir = home / ".config" / "housesitter"
    config_dir.mkdir(parents=True)
    if config_obj is None:
        config_obj = {"modules": {"hist": {"enabled": True}}}
    (config_dir / "config.json").write_text(json.dumps(config_obj))
    return home


def _run(home, full_name, raw, **kwargs):
    registry = Registry.from_classes([Hist])
    env = {"HOME": str(home)}
    kwargs.setdefault("now", lambda: START)
    stream = kwargs.pop("log_stream", io.StringIO())
    outcome = runner.run_command(
        full_name, raw, registry=registry, env=env, log_stream=stream,
        **kwargs,
    )
    return outcome, stream.getvalue()


def _history(home):
    status, runs = activity.load(
        home / ".local" / "share" / "housesitter" / "hist"
    )
    return status, runs


class TestRecording:
    def test_success_records_start_and_finish(self, tmp_path):
        home = _home(tmp_path)
        outcome, _log = _run(home, "housesitter.hist.snapshot", {})
        assert outcome.exit_code == 0
        assert WARNING not in outcome.envelope["warnings"]
        status, runs = _history(home)
        assert status == "ok"
        assert len(runs) == 1
        run = runs[0]
        assert re.fullmatch(r"[0-9a-f]{8}", run["run_id"]) is not None
        assert run["command"] == "housesitter.hist.snapshot"
        assert run["started_at"] == STAMP
        assert run["finished_at"] == STAMP
        assert run["timeout_ms"] == 30_000
        assert run["outcome"] == "ok"
        assert run["error_code"] is None
        assert run["saved"] == outcome.envelope["saved"]
        assert run["saved"] is not None
        assert run["returned_bytes"] == len(
            envelope.serialize(outcome.envelope).encode("utf-8")
        )
        assert run["truncated"] is False

    def test_run_ids_differ_per_run(self, tmp_path):
        home = _home(tmp_path)
        _run(home, "housesitter.hist.snapshot", {})
        _run(home, "housesitter.hist.snapshot", {})
        _status, runs = _history(home)
        assert len(runs) == 2
        assert runs[0]["run_id"] != runs[1]["run_id"]

    def test_bad_params_records_finished_error(self, tmp_path):
        home = _home(tmp_path)
        outcome, _log = _run(
            home, "housesitter.hist.snapshot", {"bogus": 1}
        )
        assert outcome.exit_code == 1
        assert outcome.error_code == "bad_params"
        _status, runs = _history(home)
        assert len(runs) == 1
        run = runs[0]
        assert run["outcome"] == "error"
        assert run["error_code"] == "bad_params"
        assert run["finished_at"] == STAMP
        assert run["saved"] is None
        assert run["returned_bytes"] is None
        assert run["truncated"] is None

    def test_handler_error_records_its_code(self, tmp_path):
        home = _home(tmp_path)
        outcome, _log = _run(home, "housesitter.hist.fail", {})
        assert outcome.exit_code == 1
        assert outcome.error_code == "upstream_tls"
        _status, runs = _history(home)
        assert runs[0]["outcome"] == "error"
        assert runs[0]["error_code"] == "upstream_tls"

    def test_timeout_records_timeout(self, tmp_path):
        home = _home(tmp_path)
        outcome, _log = _run(
            home, "housesitter.hist.slow", {}, deadline_override_s=0.05
        )
        assert outcome.exit_code == 1
        assert outcome.error_code == "timeout"
        _status, runs = _history(home)
        assert len(runs) == 1
        assert runs[0]["outcome"] == "error"
        assert runs[0]["error_code"] == "timeout"
        assert runs[0]["timeout_ms"] == 6_000

    def test_fit_failure_records_error(self, tmp_path):
        home = _home(tmp_path)
        outcome, _log = _run(home, "housesitter.hist.huge", {})
        assert outcome.exit_code == 1
        assert outcome.error_code == "upstream_unexpected"
        _status, runs = _history(home)
        assert runs[0]["outcome"] == "error"
        assert runs[0]["error_code"] == "upstream_unexpected"
        assert runs[0]["saved"] is None

    def test_handler_store_fault_records_error(self, tmp_path):
        home = _home(tmp_path)
        outcome, _log = _run(home, "housesitter.hist.badsave", {})
        assert outcome.exit_code == 1
        assert outcome.error_code == "upstream_unexpected"
        _status, runs = _history(home)
        assert runs[0]["outcome"] == "error"

    def test_module_init_failure_records_finished_error(self, tmp_path):
        home = _home(tmp_path, {"modules": {"boom": {"enabled": True}}})
        registry = Registry.from_classes([BoomInit])
        env = {"HOME": str(home)}
        outcome = runner.run_command(
            "housesitter.boom.snapshot", {},
            registry=registry, env=env, now=lambda: START,
            log_stream=io.StringIO(),
        )
        assert outcome.exit_code == 1
        assert outcome.error_code == "upstream_unexpected"
        status, runs = activity.load(
            home / ".local" / "share" / "housesitter" / "boom"
        )
        assert status == "ok"
        assert len(runs) == 1
        assert runs[0]["outcome"] == "error"
        assert runs[0]["error_code"] == "upstream_unexpected"
        assert runs[0]["finished_at"] == STAMP

    def test_no_history_for_core_get_or_plain_read(self, tmp_path):
        home = _home(tmp_path)
        outcome, _log = _run(home, "housesitter.hist.snapshot", {})
        assert outcome.exit_code == 0
        _run(home, "housesitter.describe", {})
        _run(home, "housesitter.hist.peek", {})
        _run(
            home,
            "housesitter.hist.get",
            {"id": outcome.envelope["saved"]},
        )
        data = home / ".local" / "share" / "housesitter"
        assert list(data.rglob("activity.json")) == [
            data / "hist" / "activity.json"
        ]
        _status, runs = _history(home)
        assert len(runs) == 1

    def test_invalid_config_prevents_start_record(self, tmp_path):
        home = _home(
            tmp_path,
            {"modules": {"hist": {"enabled": True, "retention": "x"}}},
        )
        outcome, _log = _run(home, "housesitter.hist.snapshot", {})
        assert outcome.exit_code == 1
        assert outcome.error_code == "config_invalid"
        data = home / ".local" / "share" / "housesitter"
        assert not data.exists() or list(data.rglob("activity.json")) == []

    def test_collects_declarations(self):
        by_name = {command.name: command for command in UniFiWifi.commands}
        assert by_name["snapshot"].collects is True
        assert by_name["get"].collects is False


class TestHistoryFailure:
    def _break_history(self, home):
        module_dir = (
            home / ".local" / "share" / "housesitter" / "hist"
        )
        module_dir.mkdir(parents=True)
        (module_dir / "activity.json").mkdir()

    def test_failed_start_warns_inside_success_envelope(
        self, tmp_path
    ):
        home = _home(tmp_path)
        self._break_history(home)
        outcome, _log = _run(home, "housesitter.hist.snapshot", {})
        assert outcome.exit_code == 0
        assert WARNING in outcome.envelope["warnings"]
        # The warning joined before size fitting: the printed envelope
        # still fits the budget.
        printed = envelope.serialize(outcome.envelope).encode("utf-8")
        assert len(printed) <= envelope.BUDGET_BYTES
        # The history path is untouched: still a directory, no file.
        assert (
            home / ".local" / "share" / "housesitter" / "hist"
            / "activity.json"
        ).is_dir()

    def test_failed_start_pushes_tight_result_to_compact(
        self, tmp_path
    ):
        global _tight_pad
        # Size the pad so the envelope fits the budget only without
        # the history warning: one byte of headroom.
        probe_home = _home(tmp_path / "probe")
        _tight_pad = "x" * 100
        outcome, _log = _run(probe_home, "housesitter.hist.tight", {})
        assert outcome.exit_code == 0
        # Sizes in the fit's own units: padding chars add one each.
        base = envelope.measure(envelope.serialize(outcome.envelope))
        size = 100 + (envelope.BUDGET_BYTES - base) - 1
        assert size > 100
        _tight_pad = "x" * size
        try:
            home = _home(tmp_path)
            outcome, _log = _run(home, "housesitter.hist.tight", {})
            assert outcome.exit_code == 0
            assert outcome.envelope["data"] == {"pad": _tight_pad}
            assert outcome.envelope["truncated"] is False
            assert WARNING not in outcome.envelope["warnings"]
            full_size = envelope.measure(
                envelope.serialize(outcome.envelope)
            )
            # Tight: the headroom is smaller than the warning itself,
            # and the warning costs more than its length in measure
            # units (framing plus escaping), so the full form cannot
            # fit it and the broken-history run must use compact form.
            assert envelope.BUDGET_BYTES - full_size < len(WARNING)
            broken = _home(tmp_path / "broken")
            self._break_history(broken)
            outcome, _log = _run(broken, "housesitter.hist.tight", {})
            assert outcome.exit_code == 0
            assert WARNING in outcome.envelope["warnings"]
            assert outcome.envelope["data"] == {"pad": "small"}
            printed = envelope.serialize(outcome.envelope).encode("utf-8")
            assert len(printed) <= envelope.BUDGET_BYTES
        finally:
            _tight_pad = "x" * 100

    def test_failed_start_logs_before_error_outcome(
        self, tmp_path
    ):
        home = _home(tmp_path)
        self._break_history(home)
        outcome, log = _run(
            home, "housesitter.hist.snapshot", {"bogus": 1}
        )
        assert outcome.exit_code == 1
        assert log.splitlines() == [WARNING]

    def test_cli_error_line_stays_last(self, tmp_path):
        home = _home(tmp_path)
        self._break_history(home)
        registry = Registry.from_classes([Hist])
        env = {"HOME": str(home)}
        config = load_config(registry, env=env)
        out, err = io.StringIO(), io.StringIO()
        code = cli_main(
            ["invoke", "housesitter.hist.snapshot", "--params", '{"b": 1}'],
            env=env,
            stdin=io.BytesIO(b""),
            stdout=out,
            stderr=err,
            _exit=lambda _code: None,
            registry=registry,
            config=config,
        )
        assert code == 1
        lines = err.getvalue().splitlines()
        assert WARNING in lines
        assert lines[-1] == (
            "housesitter: hist: bad_params: unknown parameter; "
            "this command takes none"
        )
        assert json.loads(out.getvalue())["error"]["code"] == "bad_params"
