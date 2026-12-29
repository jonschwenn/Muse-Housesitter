"""Pin ctx.state: locking, atomic replace, damage, caps, read-only views."""

from __future__ import annotations

import json
import multiprocessing
import os
import signal
import stat
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from housesitter import sdk
from housesitter.core.http import NotAllowed
from housesitter.core.registry import Registry
from housesitter.core.runner import run_command
from housesitter.core.state import (
    DAMAGED_REASON,
    MAX_STATE_BYTES,
    ModuleState,
    ReadOnlyState,
    StateError,
)

from .helpers import Canned, ScriptedServer, canned_handler


def make_state(home: Path, module_id: str = "demo_sensor", **kwargs) -> ModuleState:
    return ModuleState(module_id, env={"HOME": str(home)}, **kwargs)


def module_dir(home: Path, module_id: str = "demo_sensor") -> Path:
    return home / ".local" / "share" / "housesitter" / module_id


def write_raw_state(home: Path, raw: bytes, module_id: str = "demo_sensor") -> Path:
    directory = module_dir(home, module_id)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "state.json"
    path.write_bytes(raw)
    os.chmod(path, 0o600)
    return path


def shrinking_deadline(seconds: float):
    """A deadline callable with `seconds` left, shrinking in real time."""
    end = time.monotonic() + seconds
    return lambda: max(0.0, end - time.monotonic())


class TestLoadEdit:
    def test_load_missing_is_none_and_creates_nothing(self, tmp_path):
        assert make_state(tmp_path).load() is None
        assert not (tmp_path / ".local").exists()

    def test_load_empty_dir_is_none(self, tmp_path):
        module_dir(tmp_path).mkdir(parents=True)
        assert make_state(tmp_path).load() is None

    def test_edit_round_trip(self, tmp_path):
        state = make_state(tmp_path)
        with state.edit() as doc:
            assert doc == {}
            doc["n"] = 1
            doc["nested"] = {"a": [1, "two", None, True]}
        assert state.load() == {"n": 1, "nested": {"a": [1, "two", None, True]}}
        with state.edit() as doc:
            assert doc == {"n": 1, "nested": {"a": [1, "two", None, True]}}
            doc["n"] = 2
        assert state.load()["n"] == 2

    def test_edit_creates_dirs_mode_700(self, tmp_path):
        state = make_state(tmp_path)
        with state.edit() as doc:
            doc["n"] = 1
        assert stat.S_IMODE(os.lstat(state.module_dir).st_mode) == 0o700
        assert stat.S_IMODE(os.lstat(state.module_dir.parent).st_mode) == 0o700

    def test_state_file_is_mode_600(self, tmp_path):
        state = make_state(tmp_path)
        with state.edit() as doc:
            doc["n"] = 1
        path = module_dir(tmp_path) / "state.json"
        assert stat.S_IMODE(os.lstat(path).st_mode) == 0o600
        lock = module_dir(tmp_path) / ".state.lock"
        assert stat.S_IMODE(os.lstat(lock).st_mode) & 0o077 == 0

    def test_bad_module_id_refused(self, tmp_path):
        with pytest.raises(ValueError):
            make_state(tmp_path, module_id="../evil")

    def test_mutation_after_block_does_not_persist(self, tmp_path):
        state = make_state(tmp_path)
        with state.edit() as doc:
            doc["a"] = 1
        doc["b"] = 2
        assert state.load() == {"a": 1}

    def test_held_flag_lifecycle(self, tmp_path):
        state = make_state(tmp_path)
        assert state.held is False
        with state.edit():
            assert state.held is True
        assert state.held is False

    def test_exception_inside_block_writes_nothing(self, tmp_path):
        state = make_state(tmp_path)
        with state.edit() as doc:
            doc["n"] = 1
        with pytest.raises(RuntimeError, match="boom"):
            with state.edit() as doc:
                doc["n"] = 2
                raise RuntimeError("boom")
        assert state.load() == {"n": 1}
        # The lock was released: editing again works.
        assert state.held is False
        with state.edit() as doc:
            doc["n"] = 3
        assert state.load() == {"n": 3}

    def test_nested_edit_fails_immediately(self, tmp_path):
        state = make_state(tmp_path)
        start = time.monotonic()
        with state.edit():
            with pytest.raises(ValueError, match="already being edited"):
                with state.edit():
                    pass  # pragma: no cover
        assert time.monotonic() - start < 2

    def test_retention_ignores_state_files(self, tmp_path):
        from housesitter.core.store import FileStore

        store = FileStore("demo_sensor", env={"HOME": str(tmp_path)}, retention=1)
        state = make_state(tmp_path)
        with state.edit() as doc:
            doc["k"] = "v"
        for n in range(3):
            store.save("snapshot", {"n": n})
        assert state.load() == {"k": "v"}
        assert (module_dir(tmp_path) / "state.json").exists()
        assert (module_dir(tmp_path) / ".state.lock").exists()


class TestDamage:
    @pytest.mark.parametrize("raw", [b"", b"{damaged", b"[1, 2]", b"42", b"null"])
    def test_damaged_files_are_config_invalid(self, tmp_path, raw):
        write_raw_state(tmp_path, raw)
        state = make_state(tmp_path)
        with pytest.raises(StateError) as load_exc:
            state.load()
        assert load_exc.value.code == "config_invalid"
        assert load_exc.value.reason == DAMAGED_REASON
        with pytest.raises(StateError) as edit_exc:
            with state.edit():
                pass  # pragma: no cover
        assert edit_exc.value.code == "config_invalid"
        assert edit_exc.value.reason == DAMAGED_REASON

    def test_damage_reason_carries_no_file_contents(self, tmp_path):
        write_raw_state(tmp_path, b'{"note": "state-contents-marker-zz"')
        state = make_state(tmp_path)
        with pytest.raises(StateError) as exc:
            state.load()
        assert "state-contents-marker-zz" not in str(exc.value)
        assert exc.value.reason == DAMAGED_REASON

    def test_state_file_as_directory(self, tmp_path):
        directory = module_dir(tmp_path)
        directory.mkdir(parents=True)
        (directory / "state.json").mkdir()
        state = make_state(tmp_path)
        with pytest.raises(StateError) as exc:
            state.load()
        assert exc.value.code == "config_invalid"
        with pytest.raises(StateError):
            with state.edit():
                pass  # pragma: no cover

    def test_state_file_as_symlink(self, tmp_path):
        target = tmp_path / "target.json"
        target.write_text('{"n": 1}')
        directory = module_dir(tmp_path)
        directory.mkdir(parents=True)
        (directory / "state.json").symlink_to(target)
        state = make_state(tmp_path)
        with pytest.raises(StateError) as exc:
            state.load()
        assert exc.value.code == "config_invalid"
        with pytest.raises(StateError):
            with state.edit():
                pass  # pragma: no cover

    def test_state_file_as_fifo_does_not_hang(self, tmp_path):
        directory = module_dir(tmp_path)
        directory.mkdir(parents=True)
        os.mkfifo(directory / "state.json")
        state = make_state(tmp_path)
        with pytest.raises(StateError) as exc:
            state.load()
        assert exc.value.code == "config_invalid"
        with pytest.raises(StateError):
            with state.edit():
                pass  # pragma: no cover

    @pytest.mark.parametrize("mode", [0o644, 0o640, 0o606])
    def test_wide_permissions_are_damage(self, tmp_path, mode):
        path = write_raw_state(tmp_path, b'{"n": 1}')
        os.chmod(path, mode)
        state = make_state(tmp_path)
        with pytest.raises(StateError) as exc:
            state.load()
        assert exc.value.code == "config_invalid"
        with pytest.raises(StateError):
            with state.edit():
                pass  # pragma: no cover

    def test_symlinked_module_dir_is_damage(self, tmp_path):
        root = tmp_path / ".local" / "share" / "housesitter"
        root.mkdir(parents=True)
        (tmp_path / "real").mkdir()
        (root / "demo_sensor").symlink_to(tmp_path / "real")
        state = make_state(tmp_path)
        with pytest.raises(StateError) as exc:
            state.load()
        assert exc.value.code == "config_invalid"

    def test_non_finite_floats_in_file_are_damage(self, tmp_path):
        write_raw_state(
            tmp_path, b'{"n": NaN, "deep": {"list": [Infinity]}}'
        )
        state = make_state(tmp_path)
        with pytest.raises(StateError) as exc:
            state.load()
        assert exc.value.code == "config_invalid"

    def test_lone_surrogate_in_file_is_damage(self, tmp_path):
        write_raw_state(tmp_path, b'{"x": "\\udc00"}')
        state = make_state(tmp_path)
        with pytest.raises(StateError) as exc:
            state.load()
        assert exc.value.code == "config_invalid"

    def test_lone_surrogate_key_in_file_is_damage(self, tmp_path):
        write_raw_state(tmp_path, b'{"a":{"\\ud800":1}}')
        with pytest.raises(StateError) as caught:
            make_state(tmp_path).load()
        assert caught.value.reason == DAMAGED_REASON

    def test_deeply_nested_file_is_damage(self, tmp_path):
        nested = b"[" * 6000 + b"]" * 6000
        write_raw_state(tmp_path, b'{"a": ' + nested + b"}")
        state = make_state(tmp_path)
        with pytest.raises(StateError) as exc:
            state.load()
        assert exc.value.code == "config_invalid"

    def test_oversized_file_is_damage(self, tmp_path):
        raw = json.dumps({"k": "x" * (MAX_STATE_BYTES + 1)}).encode("utf-8")
        assert len(raw) > MAX_STATE_BYTES
        write_raw_state(tmp_path, raw)
        state = make_state(tmp_path)
        with pytest.raises(StateError) as exc:
            state.load()
        assert exc.value.code == "config_invalid"

    def test_file_exactly_at_cap_loads(self, tmp_path):
        pad = MAX_STATE_BYTES - len(b'{"k": ""}')
        raw = json.dumps({"k": "x" * pad}).encode("utf-8")
        assert len(raw) == MAX_STATE_BYTES
        write_raw_state(tmp_path, raw)
        assert make_state(tmp_path).load() == {"k": "x" * pad}


class TestCommitValidation:
    def _edit(self, state, mutate):
        with state.edit() as doc:
            mutate(doc)

    @pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
    def test_non_finite_values_refused(self, tmp_path, bad):
        state = make_state(tmp_path)
        with state.edit() as doc:
            doc["n"] = 1
        with pytest.raises(ValueError):
            self._edit(state, lambda doc: doc.update({"x": bad}))
        assert state.load() == {"n": 1}

    @pytest.mark.parametrize("key", [1, 1.5, None, True, (1, 2)])
    def test_non_string_keys_refused(self, tmp_path, key):
        state = make_state(tmp_path)
        with state.edit() as doc:
            doc["n"] = 1
        with pytest.raises(ValueError):
            self._edit(state, lambda doc: doc.update({key: "v"}))
        assert state.load() == {"n": 1}

    @pytest.mark.parametrize("key", [1, True, None])
    def test_nested_non_string_keys_refused(self, tmp_path, key):
        # json.dumps would quietly turn these into strings.
        state = make_state(tmp_path)
        with pytest.raises(ValueError):
            with state.edit() as doc:
                doc["rows"] = [{key: "x"}]
        assert state.load() is None

    def test_unserialisable_values_refused(self, tmp_path):
        state = make_state(tmp_path)
        with state.edit() as doc:
            doc["n"] = 1
        with pytest.raises(ValueError):
            self._edit(state, lambda doc: doc.update({"o": object()}))
        with pytest.raises(ValueError):
            self._edit(state, lambda doc: doc.update({"s": {"a", "b"}}))
        assert state.load() == {"n": 1}

    def test_lone_surrogate_refused(self, tmp_path):
        state = make_state(tmp_path)
        with state.edit() as doc:
            doc["n"] = 1
        with pytest.raises(ValueError):
            self._edit(state, lambda doc: doc.update({"x": "\udc00"}))
        assert state.load() == {"n": 1}

    def test_deeply_nested_document_refused(self, tmp_path):
        state = make_state(tmp_path)
        nested: object = []
        for _ in range(6000):
            nested = [nested]
        with pytest.raises(ValueError):
            self._edit(state, lambda doc: doc.update({"a": nested}))
        assert state.load() is None

    def _compact_len(self, doc) -> int:
        return len(
            json.dumps(doc, separators=(",", ":")).encode("utf-8")
        )

    def test_document_exactly_at_cap_is_allowed(self, tmp_path):
        state = make_state(tmp_path)
        pad = MAX_STATE_BYTES - self._compact_len({"k": ""})
        with state.edit() as doc:
            doc["k"] = "x" * pad
        loaded = state.load()
        assert loaded == {"k": "x" * pad}
        raw = (module_dir(tmp_path) / "state.json").read_bytes()
        assert len(raw) == MAX_STATE_BYTES

    def test_document_one_byte_over_cap_is_refused(self, tmp_path):
        state = make_state(tmp_path)
        with state.edit() as doc:
            doc["n"] = 1
        pad = MAX_STATE_BYTES - self._compact_len({"k": ""}) + 1
        with pytest.raises(ValueError):
            with state.edit() as doc:
                doc.clear()
                doc["k"] = "x" * pad
        assert state.load() == {"n": 1}


def _hold_lock(home: str, entered: threading.Event, release: threading.Event):
    state = ModuleState("demo_sensor", env={"HOME": home})
    with state.edit():
        entered.set()
        assert release.wait(timeout=30)


class TestLocking:
    def _hold_in_thread(self, tmp_path):
        entered = threading.Event()
        release = threading.Event()
        thread = threading.Thread(
            target=_hold_lock, args=(str(tmp_path), entered, release),
            daemon=True,
        )
        thread.start()
        assert entered.wait(timeout=30)
        return thread, release

    def test_held_lock_times_out(self, tmp_path):
        thread, release = self._hold_in_thread(tmp_path)
        try:
            waiter = make_state(tmp_path, deadline=shrinking_deadline(0.5))
            start = time.monotonic()
            with pytest.raises(StateError) as exc:
                with waiter.edit():
                    pass  # pragma: no cover
            assert exc.value.code == "timeout"
            assert time.monotonic() - start < 4
        finally:
            release.set()
            thread.join(timeout=30)

    def test_holder_outliving_deadline_does_not_hang(self, tmp_path):
        # A worker holds the lock past the waiter's deadline: the waiter
        # fails at its deadline instead of hanging on the worker.
        entered = threading.Event()
        release = threading.Event()
        worker = threading.Thread(
            target=_hold_lock, args=(str(tmp_path), entered, release),
            daemon=True,
        )
        worker.start()
        assert entered.wait(timeout=30)
        try:
            waiter = make_state(tmp_path, deadline=shrinking_deadline(0.5))
            start = time.monotonic()
            with pytest.raises(StateError) as exc:
                with waiter.edit():
                    pass  # pragma: no cover
            assert exc.value.code == "timeout"
            assert time.monotonic() - start < 2.5
            assert worker.is_alive()
        finally:
            release.set()
            worker.join(timeout=30)

    def test_released_lock_is_acquired(self, tmp_path):
        thread, release = self._hold_in_thread(tmp_path)
        waiter = make_state(tmp_path, deadline=shrinking_deadline(10))
        release.set()
        thread.join(timeout=30)
        with waiter.edit() as doc:
            doc["n"] = 1
        assert waiter.load() == {"n": 1}

    def test_expired_deadline_fails_without_waiting(self, tmp_path):
        waiter = make_state(tmp_path, deadline=lambda: 0.0)
        start = time.monotonic()
        with pytest.raises(StateError) as exc:
            with waiter.edit():
                pass  # pragma: no cover
        assert exc.value.code == "timeout"
        assert time.monotonic() - start < 2

    def test_default_wait_is_about_five_seconds(self, tmp_path):
        thread, release = self._hold_in_thread(tmp_path)
        try:
            waiter = make_state(tmp_path)
            start = time.monotonic()
            with pytest.raises(StateError) as exc:
                with waiter.edit():
                    pass  # pragma: no cover
            assert exc.value.code == "timeout"
            assert 4.0 <= time.monotonic() - start < 12
        finally:
            release.set()
            thread.join(timeout=30)

    def test_symlinked_lock_file_is_config_invalid(self, tmp_path):
        state = make_state(tmp_path)
        with state.edit() as doc:
            doc["n"] = 1
        lock = module_dir(tmp_path) / ".state.lock"
        lock.unlink()
        lock.symlink_to(tmp_path / "target.lock")
        with pytest.raises(StateError) as exc:
            with state.edit():
                pass  # pragma: no cover
        assert exc.value.code == "config_invalid"
        # Loads take no lock, so they still work.
        assert state.load() == {"n": 1}

    def test_other_thread_waits_on_same_object(self, tmp_path):
        # Another thread on the same object is not a nested edit: it
        # waits for the lock like any other process.
        state = make_state(tmp_path)
        with state.edit():
            result: list = []

            def other() -> None:
                with state.edit() as doc:
                    doc["n"] = 1
                result.append("ok")

            thread = threading.Thread(target=other, daemon=True)
            thread.start()
            time.sleep(0.2)
            assert result == []
            assert state.held is True
        thread.join(timeout=30)
        assert result == ["ok"]
        assert state.load() == {"n": 1}


def test_held_survives_handover_to_another_thread(tmp_path, monkeypatch):
    # The next thread can take the lock the moment it is released. The
    # first thread must not then clear the second one's marker, or HTTP
    # would be allowed inside its edit().
    state = make_state(tmp_path)
    release = state._release
    entered, finish = threading.Event(), threading.Event()
    seen = []

    def second() -> None:
        with state.edit():
            entered.set()
            finish.wait(5)
            seen.append(state.held)

    def slow_release(fd: int) -> None:
        release(fd)
        if threading.current_thread() is not worker:
            assert entered.wait(5)

    worker = threading.Thread(target=second)
    monkeypatch.setattr(state, "_release", slow_release)
    with state.edit():
        worker.start()
    finish.set()
    worker.join(5)
    assert seen == [True]


def _mp_state_worker(home: str, module_id: str, count: int) -> None:
    state = ModuleState(module_id, env={"HOME": home})
    for _ in range(count):
        with state.edit() as doc:
            doc["n"] = doc.get("n", 0) + 1


def test_overlapping_processes_lose_no_update(tmp_path):
    procs = [
        multiprocessing.Process(
            target=_mp_state_worker, args=(str(tmp_path), "demo_sensor", 25)
        )
        for _ in range(2)
    ]
    for proc in procs:
        proc.start()
    for proc in procs:
        proc.join(timeout=120)
        assert proc.exitcode == 0
    assert make_state(tmp_path).load() == {"n": 50}


def _mp_kill_worker(home: str, module_id: str, sentinel: str) -> None:
    import time as _time

    state = ModuleState(module_id, env={"HOME": home})
    with state.edit() as doc:
        doc["killed"] = True
        Path(sentinel).write_text("holding")
        _time.sleep(30)


def test_killed_process_leaves_old_file_whole(tmp_path):
    state = make_state(tmp_path)
    with state.edit() as doc:
        doc["n"] = 1
    sentinel = tmp_path / "sentinel"
    proc = multiprocessing.Process(
        target=_mp_kill_worker,
        args=(str(tmp_path), "demo_sensor", str(sentinel)),
    )
    proc.start()
    try:
        deadline = time.monotonic() + 30
        while not sentinel.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert sentinel.exists()
        os.kill(proc.pid, signal.SIGKILL)
        proc.join(timeout=30)
        assert proc.exitcode == -signal.SIGKILL
    finally:
        if proc.is_alive():
            proc.terminate()
            proc.join(timeout=30)
    assert state.load() == {"n": 1}
    # The kernel released the lock: editing works again.
    with state.edit() as doc:
        doc["n"] = 2
    assert state.load() == {"n": 2}


class TestReadOnlyState:
    def test_loads_but_never_edits(self, tmp_path):
        inner = make_state(tmp_path)
        with inner.edit() as doc:
            doc["n"] = 1
        view = ReadOnlyState(inner, "doctor checks are read-only")
        assert view.load() == {"n": 1}
        assert view.held is False
        with pytest.raises(StateError) as exc:
            view.edit()
        assert exc.value.code == "config_invalid"
        assert exc.value.reason == "doctor checks are read-only"
        assert inner.load() == {"n": 1}

    def test_missing_file_loads_none(self, tmp_path):
        view = ReadOnlyState(make_state(tmp_path), "the status page is read-only")
        assert view.load() is None
        assert not (tmp_path / ".local").exists()


def _state_module(name="demo_sensor", **overrides):
    attrs = {
        "id": name,
        "title": "Demo sensor",
        "version": "0.1.0",
        "config": {},
        "http_allow": (sdk.Allow("GET", r"/api/status-example"),),
        "commands": (
            sdk.Command(
                name="snapshot",
                handler="snapshot",
                description="Read demo sensors.",
                fields=(sdk.Field("data.seen", "integer"),),
            ),
        ),
        "snapshot": lambda self, ctx, params: sdk.Result(data={"seen": 1}),
    }
    attrs.update(overrides)
    return type(f"Module_{name}", (sdk.Module,), attrs)


def _write_config(home: Path, modules: dict) -> None:
    config_dir = home / ".config" / "housesitter"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "config.json").write_text(json.dumps({"modules": modules}))


class TestContextWiring:
    def _context(self, tmp_path, module_cls, **kwargs):
        from housesitter.core.context import ModuleContext

        return ModuleContext(
            module_cls(),
            {},
            secrets_dir=tmp_path / "secrets",
            deadline_monotonic=time.monotonic() + 60,
            state=make_state(tmp_path),
            **kwargs,
        )

    def test_no_state_stub(self, tmp_path):
        from housesitter.core.context import ModuleContext

        ctx = ModuleContext(
            _state_module()(),
            {},
            secrets_dir=tmp_path / "secrets",
            deadline_monotonic=time.monotonic() + 60,
        )
        assert ctx.state.held is False
        with pytest.raises(NotImplementedError):
            ctx.state.load()
        with pytest.raises(NotImplementedError):
            with ctx.state.edit():
                pass  # pragma: no cover

    def test_http_refused_while_state_held(self, tmp_path):
        module_cls = _state_module()
        ctx = self._context(tmp_path, module_cls)
        server = ScriptedServer(
            canned_handler({("GET", "/api/status-example"): Canned(body=b"{}")})
        )
        try:
            base = f"http://127.0.0.1:{server.port}"
            session = ctx.http(base)
            with ctx.state.edit() as doc:
                doc["n"] = 1
                # A session opened before the block is refused too.
                with pytest.raises(NotAllowed):
                    session.get("/api/status-example")
                with pytest.raises(NotAllowed):
                    ctx.http(base)
            assert server.connections == 0
            assert session.get("/api/status-example").status == 200
        finally:
            server.close()

    def test_runner_wires_state(self, tmp_path):
        def snapshot(self, ctx, params):
            with ctx.state.edit() as doc:
                doc["runs"] = doc.get("runs", 0) + 1
                seen = doc["runs"]
            return sdk.Result(data={"seen": seen})

        module_cls = _state_module(snapshot=snapshot)
        registry = Registry.from_classes([module_cls])
        home = tmp_path / "home"
        _write_config(home, {"demo_sensor": {}})
        env = {"HOME": str(home)}
        first = run_command(
            "housesitter.demo_sensor.snapshot", {}, registry=registry, env=env
        )
        assert first.exit_code == 0
        assert first.envelope["data"] == {"seen": 1}
        second = run_command(
            "housesitter.demo_sensor.snapshot", {}, registry=registry, env=env
        )
        assert second.envelope["data"] == {"seen": 2}

    def test_runner_maps_state_timeout(self, tmp_path):
        def snapshot(self, ctx, params):
            with ctx.state.edit():
                pass  # pragma: no cover - never acquired
            return sdk.Result(data={"seen": 1})  # pragma: no cover

        module_cls = _state_module(snapshot=snapshot)
        registry = Registry.from_classes([module_cls])
        home = tmp_path / "home"
        _write_config(home, {"demo_sensor": {}})
        env = {"HOME": str(home)}
        entered = threading.Event()
        release = threading.Event()
        holder = ModuleState("demo_sensor", env=env)

        def hold() -> None:
            with holder.edit():
                entered.set()
                assert release.wait(timeout=30)

        thread = threading.Thread(target=hold, daemon=True)
        thread.start()
        assert entered.wait(timeout=30)
        try:
            outcome = run_command(
                "housesitter.demo_sensor.snapshot", {},
                registry=registry, env=env, deadline_override_s=0.5,
            )
        finally:
            release.set()
            thread.join(timeout=30)
        assert outcome.exit_code == 1
        assert outcome.envelope["error"]["code"] == "timeout"

    def test_runner_maps_state_damage(self, tmp_path):
        def snapshot(self, ctx, params):
            ctx.state.load()
            return sdk.Result(data={"seen": 1})  # pragma: no cover

        module_cls = _state_module(snapshot=snapshot)
        registry = Registry.from_classes([module_cls])
        home = tmp_path / "home"
        _write_config(home, {"demo_sensor": {}})
        write_raw_state(home, b"{damaged")
        outcome = run_command(
            "housesitter.demo_sensor.snapshot", {},
            registry=registry, env={"HOME": str(home)},
        )
        assert outcome.exit_code == 1
        assert outcome.envelope["error"]["code"] == "config_invalid"


class TestDoctorWiring:
    def _doctor(self, home, registry):
        return run_command(
            "housesitter.doctor", {"check": True},
            registry=registry, env={"HOME": str(home)},
        )

    def test_check_reads_state(self, tmp_path):
        def check(self, ctx):
            doc = ctx.state.load()
            return [f"state keys: {len(doc)}"]

        module_cls = _state_module(check=check)
        registry = Registry.from_classes([module_cls])
        home = tmp_path / "home"
        _write_config(home, {"demo_sensor": {}})
        state = ModuleState("demo_sensor", env={"HOME": str(home)})
        with state.edit() as doc:
            doc.update({"a": 1, "b": 2})
        outcome = self._doctor(home, registry)
        assert outcome.exit_code == 0
        (finding,) = outcome.envelope["data"]["modules"]
        assert finding["check"] == ["state keys: 2"]
        assert finding["problem"] is None

    def test_check_cannot_edit_state(self, tmp_path):
        def check(self, ctx):
            with ctx.state.edit() as doc:
                doc["x"] = 1  # pragma: no cover - refused first
            return []  # pragma: no cover

        module_cls = _state_module(check=check)
        registry = Registry.from_classes([module_cls])
        home = tmp_path / "home"
        _write_config(home, {"demo_sensor": {}})
        outcome = self._doctor(home, registry)
        assert outcome.exit_code == 0
        (finding,) = outcome.envelope["data"]["modules"]
        assert finding["problem"] == "config_invalid"


class TestStatusWiring:
    def _module(self, get_handler):
        return _state_module(
            commands=(
                sdk.Command(
                    name="snapshot",
                    handler="snapshot",
                    description="Read demo sensors.",
                    fields=(sdk.Field("data.note", "string"),),
                    collects=True,
                ),
                sdk.Command(
                    name="get",
                    handler="get",
                    description="Read a saved reading.",
                    required={
                        "id": sdk.Param("string", "Saved id."),
                        "section": sdk.Param("string", "Section."),
                        "offset": sdk.Param("integer", "Offset."),
                    },
                    fields=(sdk.Field("data.note", "string"),),
                ),
            ),
            snapshot=lambda self, ctx, params: sdk.Result(
                data={"note": "saved"}, save="snapshot"
            ),
            get=get_handler,
        )

    def _saved_id(self, home, registry):
        outcome = run_command(
            "housesitter.demo_sensor.snapshot", {},
            registry=registry, env={"HOME": str(home)},
        )
        assert outcome.exit_code == 0
        return outcome.envelope["saved"]

    def test_detail_page_reads_state(self, tmp_path):
        from housesitter.core import status as status_mod
        from housesitter.core.config import load_config

        def get(self, ctx, params):
            obj = ctx.store.load(params["id"])
            greeting = (ctx.state.load() or {}).get("greeting", "none")
            return sdk.Result(data={"note": f"{obj['data']['note']} {greeting}"})

        module_cls = self._module(get)
        registry = Registry.from_classes([module_cls])
        home = tmp_path / "home"
        _write_config(home, {"demo_sensor": {}})
        env = {"HOME": str(home)}
        state = ModuleState("demo_sensor", env=env)
        with state.edit() as doc:
            doc["greeting"] = "hello-state"
        saved_id = self._saved_id(home, registry)
        config = load_config(registry, env=env)
        now = datetime(2026, 11, 4, 15, 15, 0, tzinfo=timezone.utc)
        code, html = status_mod.render(
            registry, config, env, f"/status/demo_sensor/{saved_id}", now
        )
        assert code == 200
        assert "hello-state" in html

    def test_detail_page_cannot_edit_state(self, tmp_path):
        from housesitter.core import status as status_mod
        from housesitter.core.config import load_config

        def get(self, ctx, params):
            with ctx.state.edit() as doc:
                doc["x"] = 1  # pragma: no cover - refused first
            return sdk.Result(data={"note": "x"})  # pragma: no cover

        module_cls = self._module(get)
        registry = Registry.from_classes([module_cls])
        home = tmp_path / "home"
        _write_config(home, {"demo_sensor": {}})
        env = {"HOME": str(home)}
        saved_id = self._saved_id(home, registry)
        config = load_config(registry, env=env)
        now = datetime(2026, 11, 4, 15, 15, 0, tzinfo=timezone.utc)
        code, _html = status_mod.render(
            registry, config, env, f"/status/demo_sensor/{saved_id}", now
        )
        assert code == 500
