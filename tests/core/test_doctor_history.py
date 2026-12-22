"""Pin doctor-check run history in the runner (docs/TRANSPARENCY.md).

``housesitter.doctor`` with ``check`` contacts upstream, so the runner
records it in the core history; plain ``doctor`` stays local and
records nothing. A tiny test module stands in for real systems: no
network, no upstream fixtures, invented data only.
"""

from __future__ import annotations

import io
import json
import os
import re
import stat
from datetime import datetime, timezone
from pathlib import Path

from housesitter import sdk
from housesitter.core import activity, envelope, runner
from housesitter.core.builtins import CoreCommands
from housesitter.core.cli import main as cli_main
from housesitter.core.config import load_config
from housesitter.core.registry import Registry

START = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)
STAMP = "2026-12-21T12:00:00Z"
WARNING = "Run history could not be written."


class DocMod(sdk.Module):
    id = "docmod"
    title = "Doc Mod"
    version = "0.1.0"
    commands = (
        sdk.Command(
            name="snapshot",
            handler="snapshot",
            description="Collect a reading.",
            fields=(sdk.Field("data.value_c", "number"),),
            collects=True,
        ),
    )

    def snapshot(self, ctx, params):
        return sdk.Result(data={"value_c": 21}, save="snapshot")

    def check(self, ctx):
        return ["demo controller reachable"]


class SickMod(sdk.Module):
    id = "sickmod"
    title = "Sick Mod"
    version = "0.1.0"
    commands = (
        sdk.Command(
            name="snapshot",
            handler="snapshot",
            description="Collect a reading.",
            collects=True,
        ),
    )

    def snapshot(self, ctx, params):
        return sdk.Result(data={})

    def check(self, ctx):
        return ["problem: the demo controller refused the login"]


def _home(tmp_path, config_obj=None):
    home = tmp_path / "home"
    config_dir = home / ".config" / "housesitter"
    config_dir.mkdir(parents=True)
    if config_obj is None:
        config_obj = {"modules": {"docmod": {"enabled": True}}}
    (config_dir / "config.json").write_text(json.dumps(config_obj))
    return home


def _run(home, full_name, raw, classes=(DocMod,), **kwargs):
    registry = Registry.from_classes(list(classes))
    env = {"HOME": str(home)}
    kwargs.setdefault("now", lambda: START)
    stream = kwargs.pop("log_stream", io.StringIO())
    outcome = runner.run_command(
        full_name, raw, registry=registry, env=env, log_stream=stream,
        **kwargs,
    )
    return outcome, stream.getvalue()


def _core_history(home):
    return activity.load(
        home / ".local" / "share" / "housesitter" / "housesitter"
    )


def _module_history(home, module_id="docmod"):
    return activity.load(
        home / ".local" / "share" / "housesitter" / module_id
    )


def _no_history(home):
    data = home / ".local" / "share" / "housesitter"
    assert not data.exists() or list(data.rglob("activity.json")) == []


class TestDoctorRecording:
    def test_check_records_start_and_finish(self, tmp_path):
        home = _home(tmp_path)
        outcome, _log = _run(home, "housesitter.doctor", {"check": True})
        assert outcome.exit_code == 0
        assert WARNING not in outcome.envelope["warnings"]
        status, runs = _core_history(home)
        assert status == "ok"
        assert len(runs) == 1
        run = runs[0]
        assert re.fullmatch(r"[0-9a-f]{8}", run["run_id"]) is not None
        assert run["command"] == "housesitter.doctor"
        assert run["started_at"] == STAMP
        assert run["finished_at"] == STAMP
        assert run["timeout_ms"] == 60_000
        assert run["outcome"] == "ok"
        assert run["error_code"] is None
        assert run["saved"] is None
        assert run["returned_bytes"] == len(
            envelope.serialize(outcome.envelope).encode("utf-8")
        )
        assert run["truncated"] is False
        assert run["problems"] == outcome.envelope["data"]["problems"]
        assert isinstance(run["problems"], int)

    def test_check_via_json_string_records(self, tmp_path):
        home = _home(tmp_path)
        outcome, _log = _run(
            home, "housesitter.doctor", '{"check": true}'
        )
        assert outcome.exit_code == 0
        status, runs = _core_history(home)
        assert status == "ok"
        assert len(runs) == 1
        assert runs[0]["outcome"] == "ok"

    def test_plain_doctor_records_nothing(self, tmp_path):
        for index, raw in enumerate(
            [None, {}, {"check": False}, {"check": None}, b"", ""]
        ):
            home = _home(tmp_path / f"case{index}")
            outcome, _log = _run(home, "housesitter.doctor", raw)
            assert outcome.exit_code == 0
            _no_history(home)

    def test_bad_params_record_nothing(self, tmp_path):
        for index, raw in enumerate(
            [
                {"check": "yes"},
                {"check": 1},
                {"bogus": 1},
                "[1, 2]",
                "not json",
            ]
        ):
            home = _home(tmp_path / f"case{index}")
            outcome, _log = _run(home, "housesitter.doctor", raw)
            assert outcome.exit_code == 1
            assert outcome.error_code == "bad_params"
            _no_history(home)

    def test_module_check_failure_still_ok_with_problems(
        self, tmp_path
    ):
        home = _home(
            tmp_path, {"modules": {"sickmod": {"enabled": True}}}
        )
        outcome, _log = _run(
            home, "housesitter.doctor", {"check": True},
            classes=(SickMod,),
        )
        # An upstream failure inside one module's check is a finding,
        # not a doctor failure: the envelope stays ok and counts it.
        assert outcome.exit_code == 0
        (finding,) = outcome.envelope["data"]["modules"]
        assert finding["problem"] == "check_problem"
        assert outcome.envelope["data"]["problems"] >= 1
        status, runs = _core_history(home)
        assert status == "ok"
        assert runs[0]["outcome"] == "ok"
        assert (
            runs[0]["problems"]
            == outcome.envelope["data"]["problems"]
        )

    def test_doctor_error_records_error_without_problems(
        self, tmp_path, monkeypatch
    ):
        def _boom(self, ctx, params):
            raise RuntimeError("boom")

        monkeypatch.setattr(CoreCommands, "doctor", _boom)
        home = _home(tmp_path)
        outcome, _log = _run(home, "housesitter.doctor", {"check": True})
        assert outcome.exit_code == 1
        assert outcome.error_code == "upstream_unexpected"
        status, runs = _core_history(home)
        assert status == "ok"
        assert len(runs) == 1
        run = runs[0]
        assert run["command"] == "housesitter.doctor"
        assert run["outcome"] == "error"
        assert run["error_code"] == "upstream_unexpected"
        assert run["finished_at"] == STAMP
        assert "problems" not in run
        assert run["saved"] is None
        assert run["returned_bytes"] is None
        assert run["truncated"] is None

    def test_plain_doctor_error_records_nothing(
        self, tmp_path, monkeypatch
    ):
        def _boom(self, ctx, params):
            raise RuntimeError("boom")

        monkeypatch.setattr(CoreCommands, "doctor", _boom)
        home = _home(tmp_path)
        outcome, _log = _run(home, "housesitter.doctor", None)
        assert outcome.exit_code == 1
        _no_history(home)

    def test_invalid_config_records_nothing(self, tmp_path):
        # Like a collecting run, an invalid config prevents the start
        # record: the runner returns before any history decision.
        home = _home(
            tmp_path,
            {"modules": {"docmod": {"enabled": True, "retention": "x"}}},
        )
        outcome, _log = _run(home, "housesitter.doctor", {"check": True})
        assert outcome.exit_code == 1
        assert outcome.error_code == "config_invalid"
        _no_history(home)

    def test_module_history_untouched_by_doctor(self, tmp_path):
        home = _home(tmp_path)
        outcome, _log = _run(home, "housesitter.docmod.snapshot", {})
        assert outcome.exit_code == 0
        outcome, _log = _run(home, "housesitter.doctor", {"check": True})
        assert outcome.exit_code == 0
        status, runs = _module_history(home)
        assert status == "ok"
        assert len(runs) == 1
        assert runs[0]["command"] == "housesitter.docmod.snapshot"
        assert "problems" not in runs[0]
        status, runs = _core_history(home)
        assert status == "ok"
        assert len(runs) == 1
        assert runs[0]["command"] == "housesitter.doctor"

    def test_fresh_home_reports_data_dir_absent(self, tmp_path):
        # Recording the start creates the data root before the handler
        # inspects it; the finding still reports the pre-run state.
        home = _home(tmp_path)
        assert not (home / ".local").exists()
        outcome, _log = _run(home, "housesitter.doctor", {"check": True})
        assert outcome.exit_code == 0
        assert outcome.envelope["data"]["data_dir"] == {
            "path": "~/.local/share/housesitter",
            "ok": True,
            "problem": None,
            "exists": False,
        }
        status, runs = _core_history(home)
        assert status == "ok"
        assert len(runs) == 1

    def test_existing_data_dir_reports_present(self, tmp_path):
        home = _home(tmp_path)
        root = home / ".local" / "share" / "housesitter"
        root.mkdir(parents=True)
        root.chmod(0o700)
        outcome, _log = _run(home, "housesitter.doctor", {"check": True})
        assert outcome.exit_code == 0
        assert outcome.envelope["data"]["data_dir"]["exists"] is True

    def test_core_history_keeps_newest_fifty(self, tmp_path):
        home = _home(tmp_path)
        for _ in range(51):
            outcome, _log = _run(
                home, "housesitter.doctor", {"check": True}
            )
            assert outcome.exit_code == 0
        status, runs = _core_history(home)
        assert status == "ok"
        assert len(runs) == 50
        assert len({run["run_id"] for run in runs}) == 50


class TestDoctorHistoryFailure:
    def _break_history(self, home):
        core_dir = home / ".local" / "share" / "housesitter" / "housesitter"
        core_dir.mkdir(parents=True)
        (core_dir / "activity.json").mkdir()

    def test_failed_start_warns_inside_success_envelope(
        self, tmp_path
    ):
        home = _home(tmp_path)
        self._break_history(home)
        outcome, _log = _run(home, "housesitter.doctor", {"check": True})
        assert outcome.exit_code == 0
        assert WARNING in outcome.envelope["warnings"]
        printed = envelope.serialize(outcome.envelope).encode("utf-8")
        assert len(printed) <= envelope.BUDGET_BYTES

    def test_failed_start_logs_before_error_outcome(
        self, tmp_path, monkeypatch
    ):
        def _boom(self, ctx, params):
            raise RuntimeError("boom")

        monkeypatch.setattr(CoreCommands, "doctor", _boom)
        home = _home(tmp_path)
        self._break_history(home)
        outcome, log = _run(home, "housesitter.doctor", {"check": True})
        assert outcome.exit_code == 1
        assert log.splitlines() == [WARNING]

    def test_failed_start_warns_on_broken_module_dir(
        self, tmp_path
    ):
        # A broken module history does not warn on a doctor check: the
        # two files are independent.
        home = _home(tmp_path)
        module_dir = home / ".local" / "share" / "housesitter" / "docmod"
        module_dir.mkdir(parents=True)
        (module_dir / "activity.json").mkdir()
        outcome, _log = _run(home, "housesitter.doctor", {"check": True})
        assert outcome.exit_code == 0
        assert WARNING not in outcome.envelope["warnings"]
        status, runs = _core_history(home)
        assert status == "ok"
        assert len(runs) == 1


class TestDoctorCli:
    def _cli(self, home, argv, **kwargs):
        registry = Registry.from_classes([DocMod])
        env = {"HOME": str(home)}
        config = load_config(registry, env=env)
        out, err = io.StringIO(), io.StringIO()
        code = cli_main(
            argv,
            env=env,
            stdin=io.BytesIO(b""),
            stdout=out,
            stderr=err,
            _exit=lambda _code: None,
            registry=registry,
            config=config,
            **kwargs,
        )
        return code, out.getvalue(), err.getvalue()

    def test_doctor_check_records(self, tmp_path):
        home = _home(tmp_path)
        code, out, err = self._cli(home, ["doctor", "--check"])
        assert code == 0
        assert err == ""
        body = json.loads(out)
        assert body["ok"] is True
        status, runs = _core_history(home)
        assert status == "ok"
        assert len(runs) == 1
        assert runs[0]["command"] == "housesitter.doctor"
        assert runs[0]["outcome"] == "ok"
        assert runs[0]["problems"] == body["data"]["problems"]

    def test_invoke_doctor_check_records(self, tmp_path):
        home = _home(tmp_path)
        code, out, _err = self._cli(
            home,
            ["invoke", "housesitter.doctor", "--params", '{"check": true}'],
        )
        assert code == 0
        body = json.loads(out)
        assert body["ok"] is True
        status, runs = _core_history(home)
        assert status == "ok"
        assert len(runs) == 1
        assert runs[0]["problems"] == body["data"]["problems"]

    def test_plain_doctor_records_nothing(self, tmp_path):
        home = _home(tmp_path)
        code, _out, _err = self._cli(home, ["doctor"])
        assert code == 0
        _no_history(home)

    def test_invoke_check_false_records_nothing(self, tmp_path):
        home = _home(tmp_path)
        code, _out, _err = self._cli(
            home,
            [
                "invoke",
                "housesitter.doctor",
                "--params",
                '{"check": false}',
            ],
        )
        assert code == 0
        _no_history(home)

    def test_cli_error_line_stays_last(self, tmp_path, monkeypatch):
        def _boom(self, ctx, params):
            raise RuntimeError("boom")

        monkeypatch.setattr(CoreCommands, "doctor", _boom)
        home = _home(tmp_path)
        core_dir = home / ".local" / "share" / "housesitter" / "housesitter"
        core_dir.mkdir(parents=True)
        (core_dir / "activity.json").mkdir()
        code, out, err = self._cli(home, ["doctor", "--check"])
        assert code == 1
        lines = err.splitlines()
        assert WARNING in lines
        assert lines[-1].startswith("housesitter: housesitter: ")
        assert json.loads(out)["error"]["code"] == "upstream_unexpected"


class TestDoctorPreRunDataDir:
    """The data-dir finding reports the run's pre-run state.

    The check's own start creates the data root on a fresh system
    before the handler inspects it. The runner tells the handler what
    the run found before the start, so the finding reads exactly as
    without history, whatever the directory looks like mid-run.
    """

    ABSENT = {
        "path": "~/.local/share/housesitter",
        "ok": True,
        "problem": None,
        "exists": False,
    }

    def test_fresh_check_matches_plain_doctor(self, tmp_path):
        home_check = _home(tmp_path / "check")
        home_plain = _home(tmp_path / "plain")
        checked, _log = _run(
            home_check, "housesitter.doctor", {"check": True}
        )
        plain, _log = _run(home_plain, "housesitter.doctor", None)
        assert checked.exit_code == 0
        assert plain.exit_code == 0
        assert checked.envelope["data"]["data_dir"] == self.ABSENT
        assert plain.envelope["data"]["data_dir"] == self.ABSENT
        assert (
            checked.envelope["data"]["problems"]
            == plain.envelope["data"]["problems"]
        )

    def test_later_plain_doctor_reports_created_root(self, tmp_path):
        home = _home(tmp_path)
        checked, _log = _run(home, "housesitter.doctor", {"check": True})
        assert checked.exit_code == 0
        assert checked.envelope["data"]["data_dir"] == self.ABSENT
        plain, _log = _run(home, "housesitter.doctor", None)
        assert plain.exit_code == 0
        assert plain.envelope["data"]["data_dir"] == {
            "path": "~/.local/share/housesitter",
            "ok": True,
            "problem": None,
            "exists": True,
        }
        # Plain doctor records nothing: the check's entry stands alone.
        status, runs = _core_history(home)
        assert status == "ok"
        assert len(runs) == 1
        assert runs[0]["command"] == "housesitter.doctor"

    def test_preexisting_file_at_root_reports_problem(self, tmp_path):
        # A root the run did not create is inspected as found: this one
        # is a file, which the history write cannot repair.
        home = _home(tmp_path)
        root = home / ".local" / "share" / "housesitter"
        root.parent.mkdir(parents=True)
        root.write_text("not a directory")
        outcome, _log = _run(home, "housesitter.doctor", {"check": True})
        assert outcome.exit_code == 0
        assert outcome.envelope["data"]["data_dir"] == {
            "path": "~/.local/share/housesitter",
            "ok": False,
            "problem": "data directory is not a directory",
            "exists": True,
        }
        assert WARNING in outcome.envelope["warnings"]

    def test_concurrent_creation_reports_pre_run_absent(
        self, tmp_path, monkeypatch
    ):
        # Something else creates (or breaks) the root after the
        # snapshot but before the check: the finding still reports the
        # pre-run state, not the mid-run shape.
        home = _home(tmp_path)
        real_start = activity.record_start

        def _interfering_start(directory, **kwargs):
            ok = real_start(directory, **kwargs)
            os.chmod(Path(directory).parent, 0o755)
            return ok

        monkeypatch.setattr(activity, "record_start", _interfering_start)
        outcome, _log = _run(home, "housesitter.doctor", {"check": True})
        assert outcome.exit_code == 0
        assert outcome.envelope["data"]["data_dir"] == self.ABSENT

    def test_unusual_umask_reports_pre_run_absent(self, tmp_path):
        # Under umask 0277 the start creates the root as 0500, which
        # the write path only narrows and never widens; the check
        # still reports the pre-run state, with no self-caused problem.
        # No history assertion: under this umask the shared lock file
        # lands without owner-write and the finish write is dropped,
        # exactly as for a module collection.
        home = _home(tmp_path / "masked")
        twin = _home(tmp_path / "twin")
        (home / ".local" / "share").mkdir(parents=True)
        old = os.umask(0o277)
        try:
            outcome, _log = _run(
                home, "housesitter.doctor", {"check": True}
            )
        finally:
            os.umask(old)
        assert outcome.exit_code == 0
        assert outcome.envelope["data"]["data_dir"] == self.ABSENT
        root = home / ".local" / "share" / "housesitter"
        assert stat.S_IMODE(os.lstat(root).st_mode) == 0o500
        assert WARNING in outcome.envelope["warnings"]
        expected, _log = _run(twin, "housesitter.doctor", {"check": True})
        assert (
            outcome.envelope["data"]["problems"]
            == expected.envelope["data"]["problems"]
        )

    def test_data_root_existed_false_reports_absent(self, tmp_path):
        # The handler-level contract: told the root is new to this run,
        # doctor reports it absent without inspecting the directory,
        # while default callers still see what is there.
        home = _home(tmp_path, {"modules": {}})
        root = home / ".local" / "share" / "housesitter"
        root.mkdir(parents=True)
        root.chmod(0o755)
        registry = Registry.from_classes([])
        env = {"HOME": str(home)}
        config = load_config(registry, env=env)
        impl = CoreCommands(registry, config, env, data_root_existed=False)
        assert impl.doctor(None, {}).data["data_dir"] == self.ABSENT
        assert stat.S_IMODE(os.lstat(root).st_mode) == 0o755
        plain = CoreCommands(registry, config, env)
        assert plain.doctor(None, {}).data["data_dir"] == {
            "path": "~/.local/share/housesitter",
            "ok": False,
            "problem": "data directory must have mode 700",
            "exists": True,
        }
