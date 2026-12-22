"""Pin the collection run history (docs/TRANSPARENCY.md, "Run history").

Histories here are invented inline: short hex run ids, fixed UTC
timestamps, and store-shaped saved ids. Nothing here touches the
network, the SDK, or real house data.
"""

from __future__ import annotations

import json
import multiprocessing
import os
import stat
from datetime import datetime, timedelta, timezone

import pytest

from housesitter.core import activity

START = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)
COMMAND = "housesitter.tiny.snapshot"
SAVED = "snapshot_20261221T120000Z_ab12"


def _mod_dir(tmp_path):
    return tmp_path / "data" / "tiny"


def _start(directory, run_id="abc123", at=START, timeout_ms=10_000):
    assert activity.record_start(
        directory,
        run_id=run_id,
        command=COMMAND,
        started_at=at,
        timeout_ms=timeout_ms,
    )
    return run_id


def _finish_ok(directory, run_id, at=None, **fields):
    assert activity.record_finish(
        directory,
        run_id=run_id,
        finished_at=START + timedelta(seconds=2) if at is None else at,
        outcome="ok",
        **fields,
    )


def _entry(**overrides):
    entry = {
        "run_id": "abc123",
        "command": COMMAND,
        "started_at": "2026-12-21T12:00:00Z",
        "finished_at": None,
        "timeout_ms": 10_000,
        "outcome": None,
        "error_code": None,
        "saved": None,
        "returned_bytes": None,
        "truncated": None,
    }
    entry.update(overrides)
    return entry


def _write(directory, obj=None, raw=None):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "activity.json"
    if raw is not None:
        path.write_bytes(raw)
    else:
        path.write_text(json.dumps(obj))
    return path


class TestStamps:
    def test_format_round_trip(self):
        moment = datetime(2026, 12, 21, 12, 0, 5, tzinfo=timezone.utc)
        assert activity.format_stamp(moment) == "2026-12-21T12:00:05Z"
        assert activity.parse_stamp("2026-12-21T12:00:05Z") == moment

    def test_format_converts_to_utc(self):
        eastern = timezone(timedelta(hours=-5))
        moment = datetime(2026, 12, 21, 7, 0, 0, tzinfo=eastern)
        assert activity.format_stamp(moment) == "2026-12-21T12:00:00Z"

    @pytest.mark.parametrize(
        "text",
        [
            "2026-12-21T12:00:00+00:00",
            "2026-12-21T12:00:00.000Z",
            "2026-12-21 12:00:00Z",
            "2026-12-21T12:00:00",
            "2026-12-21T12:00Z",
            "2026-1-1T1:1:1Z",
            "2026-13-21T12:00:00Z",
            "2026-12-32T12:00:00Z",
            "2026-02-30T12:00:00Z",
            "2026-12-21T24:00:00Z",
            "2026-12-21T12:00:60Z",
            "0000-12-21T12:00:00Z",
            "",
            "not a stamp",
            None,
            123,
        ],
    )
    def test_strict_shapes_rejected(self, text):
        assert activity.parse_stamp(text) is None

    def test_leap_second_shape_without_leap_second(self):
        # Well-formed but not a real moment.
        assert activity.parse_stamp("2026-06-30T23:59:60Z") is None


class TestStates:
    def test_finished_states_win(self):
        assert (
            activity.state_of(_entry(outcome="ok"), START) == "ok"
        )
        assert (
            activity.state_of(
                _entry(
                    outcome="error",
                    finished_at="2026-12-21T12:00:01Z",
                    error_code="timeout",
                ),
                START,
            )
            == "error"
        )

    def test_running_within_timeout_plus_grace(self):
        run = _entry()
        assert activity.state_of(run, START) == "running"
        # Timeout 10s + 30s grace: exactly 40s still runs.
        assert (
            activity.state_of(run, START + timedelta(seconds=40))
            == "running"
        )
        assert (
            activity.state_of(run, START + timedelta(seconds=41))
            == "did_not_finish"
        )

    def test_future_start_did_not_finish(self):
        run = _entry()
        assert (
            activity.state_of(run, START - timedelta(seconds=1))
            == "did_not_finish"
        )

    def test_malformed_entries_did_not_finish(self):
        assert activity.state_of({}, START) == "did_not_finish"
        assert activity.state_of(None, START) == "did_not_finish"
        assert activity.state_of([], START) == "did_not_finish"
        assert (
            activity.state_of(
                _entry(started_at="bogus"), START
            )
            == "did_not_finish"
        )
        assert (
            activity.state_of(
                _entry(timeout_ms=True), START
            )
            == "did_not_finish"
        )
        assert (
            activity.state_of(_entry(), datetime(2026, 12, 21, 12, 0, 0))
            == "did_not_finish"
        )

    def test_bogus_outcome_did_not_finish(self):
        run = _entry()
        run["outcome"] = "bogus"
        assert activity.state_of(run, START) == "did_not_finish"


class TestRecordAndLoad:
    def test_missing_file_means_no_history(self, tmp_path):
        assert activity.load(_mod_dir(tmp_path)) == ("missing", [])

    def test_start_then_finish_round_trip(self, tmp_path):
        directory = _mod_dir(tmp_path)
        _start(directory)
        status, runs = activity.load(directory)
        assert status == "ok"
        assert runs == [
            {
                "run_id": "abc123",
                "command": COMMAND,
                "started_at": "2026-12-21T12:00:00Z",
                "finished_at": None,
                "timeout_ms": 10_000,
                "outcome": None,
                "error_code": None,
                "saved": None,
                "returned_bytes": None,
                "truncated": None,
            }
        ]
        assert activity.record_finish(
            directory,
            run_id="abc123",
            finished_at=START + timedelta(seconds=2),
            outcome="ok",
            saved=SAVED,
            returned_bytes=49_152,
            truncated=True,
        )
        status, runs = activity.load(directory)
        assert status == "ok"
        assert runs == [
            {
                "run_id": "abc123",
                "command": COMMAND,
                "started_at": "2026-12-21T12:00:00Z",
                "finished_at": "2026-12-21T12:00:02Z",
                "timeout_ms": 10_000,
                "outcome": "ok",
                "error_code": None,
                "saved": SAVED,
                "returned_bytes": 49_152,
                "truncated": True,
            }
        ]

    def test_file_holds_schema_and_compact_json(self, tmp_path):
        directory = _mod_dir(tmp_path)
        _start(directory)
        raw = (directory / "activity.json").read_bytes()
        assert b'"schema":"housesitter.activity/1"' in raw
        assert b": " not in raw

    def test_error_finish_fields(self, tmp_path):
        directory = _mod_dir(tmp_path)
        _start(directory)
        assert activity.record_finish(
            directory,
            run_id="abc123",
            finished_at=START + timedelta(seconds=1),
            outcome="error",
            error_code="upstream_auth",
        )
        _status, runs = activity.load(directory)
        assert runs[0]["outcome"] == "error"
        assert runs[0]["error_code"] == "upstream_auth"
        assert runs[0]["saved"] is None
        assert runs[0]["returned_bytes"] is None
        assert runs[0]["truncated"] is None

    def test_history_file_is_mode_600(self, tmp_path):
        directory = _mod_dir(tmp_path)
        _start(directory)
        mode = stat.S_IMODE(
            os.lstat(directory / "activity.json").st_mode
        )
        assert mode == 0o600

    def test_history_file_is_mode_600_under_open_umask(self, tmp_path):
        old = os.umask(0)
        try:
            directory = _mod_dir(tmp_path)
            _start(directory)
            mode = stat.S_IMODE(
                os.lstat(directory / "activity.json").st_mode
            )
            assert mode == 0o600
        finally:
            os.umask(old)

    def test_finish_needs_exact_finish_shape(self, tmp_path):
        directory = _mod_dir(tmp_path)
        _start(directory)
        before = (directory / "activity.json").read_bytes()
        # Error without a code, ok with a code, unknown code: all refused.
        assert (
            activity.record_finish(
                directory,
                run_id="abc123",
                finished_at=START,
                outcome="error",
            )
            is False
        )
        assert (
            activity.record_finish(
                directory,
                run_id="abc123",
                finished_at=START,
                outcome="ok",
                error_code="timeout",
            )
            is False
        )
        assert (
            activity.record_finish(
                directory,
                run_id="abc123",
                finished_at=START,
                outcome="error",
                error_code="bogus",
            )
            is False
        )
        assert (directory / "activity.json").read_bytes() == before

    def test_load_never_raises(self, tmp_path):
        assert activity.load(None) == ("unreadable", [])
        assert activity.load(123) == ("unreadable", [])
        assert activity.load(object()) == ("unreadable", [])

    def test_lock_file_is_separate(self, tmp_path):
        directory = _mod_dir(tmp_path)
        _start(directory)
        names = sorted(os.listdir(directory))
        assert names == [".activity.lock", "activity.json"]


class TestValidation:
    def test_top_level_shapes_rejected(self, tmp_path):
        directory = _mod_dir(tmp_path)
        bad = [
            {"schema": "housesitter.activity/1"},  # runs missing
            {"runs": []},  # schema missing
            {
                "schema": "housesitter.activity/1",
                "runs": [],
                "extra": 1,
            },  # extra key
            {"schema": "housesitter.activity/2", "runs": []},  # schema
            {"schema": "housesitter.activity/1", "runs": {}},  # not list
            [],  # not a dict
            "x",  # not a dict
        ]
        for obj in bad:
            _write(directory, obj=obj)
            assert activity.load(directory) == ("unreadable", []), obj

    def test_entry_key_set_is_exact(self, tmp_path):
        directory = _mod_dir(tmp_path)
        entry = _entry()
        del entry["saved"]
        _write(directory, obj={"schema": activity.SCHEMA, "runs": [entry]})
        assert activity.load(directory)[0] == "unreadable"
        entry = _entry(extra=1)
        _write(directory, obj={"schema": activity.SCHEMA, "runs": [entry]})
        assert activity.load(directory)[0] == "unreadable"

    @pytest.mark.parametrize(
        "field,value",
        [
            ("run_id", "ABC123"),  # uppercase hex
            ("run_id", "zz"),
            ("run_id", ""),
            ("run_id", "a" * 65),  # too long
            ("run_id", 123),
            ("command", "snapshot"),  # not dotted
            ("command", "Housesitter.tiny.snapshot"),  # uppercase
            ("command", "x." + "y" * 63),  # too long
            ("command", None),
            ("started_at", "2026-12-21T12:00:00+00:00"),
            ("started_at", "2026-02-30T12:00:00Z"),
            ("started_at", None),
            ("timeout_ms", True),  # bool is not an int
            ("timeout_ms", 4_999),
            ("timeout_ms", 600_001),
            ("timeout_ms", "10000"),
            ("outcome", "bogus"),
            ("outcome", True),
            ("saved", "snapshot_20261221T120000_ab12"),  # bad shape
            ("saved", "../activity"),
            ("saved", 5),
            ("returned_bytes", True),
            ("returned_bytes", -1),
            ("returned_bytes", 10**9 + 1),
            ("returned_bytes", "5"),
            ("truncated", "yes"),
            ("truncated", 1),
        ],
    )
    def test_field_types_and_ranges(self, tmp_path, field, value):
        directory = _mod_dir(tmp_path)
        _write(
            directory,
            obj={
                "schema": activity.SCHEMA,
                "runs": [_entry(**{field: value})],
            },
        )
        assert activity.load(directory)[0] == "unreadable", (field, value)

    def test_finished_at_set_iff_outcome_set(self, tmp_path):
        directory = _mod_dir(tmp_path)
        # Finished stamp without an outcome.
        _write(
            directory,
            obj={
                "schema": activity.SCHEMA,
                "runs": [_entry(finished_at="2026-12-21T12:00:01Z")],
            },
        )
        assert activity.load(directory)[0] == "unreadable"
        # Outcome without a finished stamp.
        _write(
            directory,
            obj={
                "schema": activity.SCHEMA,
                "runs": [_entry(outcome="ok")],
            },
        )
        assert activity.load(directory)[0] == "unreadable"
        # Bad finished stamp.
        _write(
            directory,
            obj={
                "schema": activity.SCHEMA,
                "runs": [
                    _entry(
                        finished_at="bogus",
                        outcome="ok",
                    )
                ],
            },
        )
        assert activity.load(directory)[0] == "unreadable"

    def test_error_code_set_iff_outcome_error(self, tmp_path):
        directory = _mod_dir(tmp_path)
        _write(
            directory,
            obj={
                "schema": activity.SCHEMA,
                "runs": [
                    _entry(
                        finished_at="2026-12-21T12:00:01Z",
                        outcome="ok",
                        error_code="timeout",
                    )
                ],
            },
        )
        assert activity.load(directory)[0] == "unreadable"
        _write(
            directory,
            obj={
                "schema": activity.SCHEMA,
                "runs": [
                    _entry(
                        finished_at="2026-12-21T12:00:01Z",
                        outcome="error",
                    )
                ],
            },
        )
        assert activity.load(directory)[0] == "unreadable"

    def test_one_bad_entry_fails_the_file(self, tmp_path):
        directory = _mod_dir(tmp_path)
        _write(
            directory,
            obj={
                "schema": activity.SCHEMA,
                "runs": [_entry(), {"oops": True}],
            },
        )
        assert activity.load(directory) == ("unreadable", [])

    def test_timeout_boundaries_accepted(self, tmp_path):
        directory = _mod_dir(tmp_path)
        for timeout_ms in (5_000, 600_000):
            path = directory / "activity.json"
            if path.exists():
                path.unlink()
            assert activity.record_start(
                directory,
                run_id="abc123",
                command=COMMAND,
                started_at=START,
                timeout_ms=timeout_ms,
            )
            assert activity.load(directory)[0] == "ok"

    def test_returned_bytes_boundaries_accepted(self, tmp_path):
        directory = _mod_dir(tmp_path)
        _start(directory)
        assert activity.record_finish(
            directory,
            run_id="abc123",
            finished_at=START,
            outcome="ok",
            returned_bytes=10**9,
            truncated=False,
        )
        _status, runs = activity.load(directory)
        assert runs[0]["returned_bytes"] == 10**9


class TestHostileFiles:
    def test_corrupt_json_unreadable(self, tmp_path):
        path = _write(_mod_dir(tmp_path), raw=b"{not json")
        assert activity.load(path.parent) == ("unreadable", [])

    def test_non_utf8_unreadable(self, tmp_path):
        path = _write(_mod_dir(tmp_path), raw=b"\xff\xfe{\xff")
        assert activity.load(path.parent) == ("unreadable", [])

    def test_oversized_file_unreadable(self, tmp_path):
        obj = {"schema": activity.SCHEMA, "runs": []}
        raw = json.dumps(obj).encode()
        raw += b" " * (activity.MAX_HISTORY_BYTES + 1 - len(raw))
        assert len(raw) == activity.MAX_HISTORY_BYTES + 1
        path = _write(_mod_dir(tmp_path), raw=raw)
        assert activity.load(path.parent) == ("unreadable", [])

    def test_file_at_exact_cap_parses(self, tmp_path):
        obj = {"schema": activity.SCHEMA, "runs": []}
        raw = json.dumps(obj).encode()
        raw += b" " * (activity.MAX_HISTORY_BYTES - len(raw))
        assert len(raw) == activity.MAX_HISTORY_BYTES
        path = _write(_mod_dir(tmp_path), raw=raw)
        assert activity.load(path.parent) == ("ok", [])

    def test_deeply_nested_file_unreadable(self, tmp_path):
        path = _write(
            _mod_dir(tmp_path), raw=b'{"a":' * 100_000 + b"1" + b"}" * 100_000
        )
        assert activity.load(path.parent) == ("unreadable", [])

    def test_nesting_under_cap_unreadable(self, tmp_path):
        # 5000 levels fit under 64 KiB but exhaust the JSON parser.
        raw = b'{"a":' * 5000 + b"1" + b"}" * 5000
        assert len(raw) < activity.MAX_HISTORY_BYTES
        path = _write(_mod_dir(tmp_path), raw=raw)
        assert activity.load(path.parent) == ("unreadable", [])

    def test_directory_in_place_unreadable(self, tmp_path):
        directory = _mod_dir(tmp_path)
        directory.mkdir(parents=True)
        (directory / "activity.json").mkdir()
        assert activity.load(directory) == ("unreadable", [])

    def test_symlink_in_place_unreadable(self, tmp_path):
        directory = _mod_dir(tmp_path)
        directory.mkdir(parents=True)
        target = directory / "target.json"
        target.write_text("{}")
        (directory / "activity.json").symlink_to(target)
        assert activity.load(directory) == ("unreadable", [])

    def test_symlinked_module_dir_unreadable(self, tmp_path):
        real = tmp_path / "real"
        real.mkdir()
        _write(real, obj={"schema": activity.SCHEMA, "runs": []})
        link = _mod_dir(tmp_path)
        link.parent.mkdir(parents=True)
        link.symlink_to(real, target_is_directory=True)
        assert activity.load(link) == ("unreadable", [])

    def test_nonfinite_timeout_unreadable(self, tmp_path):
        raw = (
            b'{"schema": "housesitter.activity/1", "runs": ['
            + json.dumps(_entry()).encode().replace(b"10000", b"Infinity")
            + b"]}"
        )
        path = _write(_mod_dir(tmp_path), raw=raw)
        assert activity.load(path.parent) == ("unreadable", [])

    def test_huge_number_unreadable(self, tmp_path):
        raw = (
            b'{"schema": "housesitter.activity/1", "runs": ['
            + json.dumps(_entry()).encode().replace(b"10000", b"1" + b"0" * 400)
            + b"]}"
        )
        path = _write(_mod_dir(tmp_path), raw=raw)
        assert activity.load(path.parent) == ("unreadable", [])


def _start_many(directory, count, first=0):
    for index in range(first, first + count):
        activity.record_start(
            directory,
            run_id=f"{index:08x}",
            command=COMMAND,
            started_at=START + timedelta(seconds=index),
            timeout_ms=5_000,
        )


class TestCapAndOrder:
    def test_keeps_newest_fifty(self, tmp_path):
        directory = _mod_dir(tmp_path)
        _start_many(directory, 55)
        status, runs = activity.load(directory)
        assert status == "ok"
        assert len(runs) == 50
        assert runs[0]["run_id"] == f"{5:08x}"
        assert runs[-1]["run_id"] == f"{54:08x}"
        # File order is append order.
        stamps = [run["started_at"] for run in runs]
        assert stamps == sorted(stamps)

    def test_same_second_starts_both_kept(self, tmp_path):
        directory = _mod_dir(tmp_path)
        _start(directory, run_id="aaaa", at=START)
        _start(directory, run_id="bbbb", at=START)
        _status, runs = activity.load(directory)
        assert [run["run_id"] for run in runs] == ["aaaa", "bbbb"]

    def test_last_success_is_file_order_newest(self, tmp_path):
        directory = _mod_dir(tmp_path)
        # The clock moved back: the later entry started earlier.
        _start(directory, run_id="aaaa", at=START + timedelta(hours=1))
        _finish_ok(directory, "aaaa")
        _start(directory, run_id="bbbb", at=START)
        _finish_ok(directory, "bbbb")
        _status, runs = activity.load(directory)
        assert activity.last_success(runs)["run_id"] == "bbbb"

    def test_last_success_skips_errors_and_unfinished(self, tmp_path):
        directory = _mod_dir(tmp_path)
        _start(directory, run_id="aaaa", at=START)
        _finish_ok(directory, "aaaa")
        _start(directory, run_id="bbbb", at=START + timedelta(seconds=1))
        assert activity.record_finish(
            directory,
            run_id="bbbb",
            finished_at=START + timedelta(seconds=2),
            outcome="error",
            error_code="timeout",
        )
        _start(directory, run_id="cccc", at=START + timedelta(seconds=3))
        _status, runs = activity.load(directory)
        assert activity.last_success(runs)["run_id"] == "aaaa"

    def test_last_success_none_without_ok(self):
        assert activity.last_success([]) is None
        assert activity.last_success(None) is None
        assert (
            activity.last_success([_entry(outcome=None)]) is None
        )

    def test_last_success_counts_pruned_saves(self):
        # The saved file is gone (or null); the success still counts.
        run = _entry(
            outcome="ok",
            finished_at="2026-12-21T12:00:01Z",
            saved="snapshot_20200101T000000Z_0000",
        )
        assert activity.last_success([run]) == run
        assert activity.last_success([_entry(
            outcome="ok", finished_at="2026-12-21T12:00:01Z"
        )]) is not None


class TestDamagedFiles:
    def test_start_replaces_unreadable(self, tmp_path):
        directory = _mod_dir(tmp_path)
        _write(directory, raw=b"{corrupt")
        assert activity.load(directory)[0] == "unreadable"
        _start(directory, run_id="abc123")
        status, runs = activity.load(directory)
        assert status == "ok"
        assert [run["run_id"] for run in runs] == ["abc123"]

    def test_start_replaces_symlink_without_following_it(self, tmp_path):
        directory = _mod_dir(tmp_path)
        directory.mkdir(parents=True)
        target = directory / "target.json"
        target.write_text("{}")
        link = directory / "activity.json"
        link.symlink_to(target)
        assert activity.load(directory)[0] == "unreadable"
        _start(directory, run_id="abc123")
        # The link itself is replaced by a regular file; the target is
        # untouched and no write ever went through the link.
        assert not link.is_symlink()
        assert target.read_text() == "{}"
        status, runs = activity.load(directory)
        assert status == "ok"
        assert [run["run_id"] for run in runs] == ["abc123"]

    def test_finish_leaves_unreadable_alone(self, tmp_path):
        directory = _mod_dir(tmp_path)
        path = _write(directory, raw=b"{corrupt")
        before = path.read_bytes()
        assert (
            activity.record_finish(
                directory,
                run_id="abc123",
                finished_at=START,
                outcome="ok",
            )
            is False
        )
        assert path.read_bytes() == before

    def test_finish_of_unknown_id_leaves_file_alone(self, tmp_path):
        directory = _mod_dir(tmp_path)
        _start(directory, run_id="abc123")
        path = directory / "activity.json"
        before = path.read_bytes()
        assert (
            activity.record_finish(
                directory,
                run_id="deadbeef",
                finished_at=START,
                outcome="ok",
            )
            is False
        )
        assert path.read_bytes() == before

    def test_finish_leaves_missing_file_missing(self, tmp_path):
        directory = _mod_dir(tmp_path)
        assert (
            activity.record_finish(
                directory,
                run_id="abc123",
                finished_at=START,
                outcome="ok",
            )
            is False
        )
        assert not (directory / "activity.json").exists()
        # Not even the directory is created by a finish.
        assert not directory.exists()

    def test_finish_after_age_out_leaves_file_alone(self, tmp_path):
        directory = _mod_dir(tmp_path)
        _start_many(directory, 51)
        path = directory / "activity.json"
        before = path.read_bytes()
        assert (
            activity.record_finish(
                directory,
                run_id=f"{0:08x}",
                finished_at=START,
                outcome="ok",
            )
            is False
        )
        assert path.read_bytes() == before

    def test_aged_out_finish_updates_survivor(self, tmp_path):
        directory = _mod_dir(tmp_path)
        _start_many(directory, 51)
        assert activity.record_finish(
            directory,
            run_id=f"{50:08x}",
            finished_at=START,
            outcome="ok",
            returned_bytes=7,
            truncated=False,
        )
        _status, runs = activity.load(directory)
        assert len(runs) == 50
        assert runs[-1]["outcome"] == "ok"


class TestWriteFailures:
    def test_unwritable_parent_start_fails_clean(self, tmp_path):
        parent = tmp_path / "data"
        parent.mkdir(parents=True)
        directory = parent / "tiny"
        os.chmod(parent, 0o555)
        try:
            assert (
                activity.record_start(
                    directory,
                    run_id="abc123",
                    command=COMMAND,
                    started_at=START,
                    timeout_ms=5_000,
                )
                is False
            )
            assert not directory.exists()
        finally:
            os.chmod(parent, 0o755)

    def test_wide_module_dir_is_tightened(self, tmp_path):
        # A too-wide but owned directory heals to 700, mirroring the
        # store, and the start is recorded.
        directory = _mod_dir(tmp_path)
        directory.mkdir(parents=True)
        os.chmod(directory, 0o755)
        assert (
            activity.record_start(
                directory,
                run_id="abc123",
                command=COMMAND,
                started_at=START,
                timeout_ms=5_000,
            )
            is True
        )
        assert stat.S_IMODE(os.lstat(directory).st_mode) == 0o700

    def test_history_path_as_directory_fails_clean(self, tmp_path):
        directory = _mod_dir(tmp_path)
        directory.mkdir(parents=True)
        (directory / "activity.json").mkdir()
        assert (
            activity.record_start(
                directory,
                run_id="abc123",
                command=COMMAND,
                started_at=START,
                timeout_ms=5_000,
            )
            is False
        )
        assert (
            activity.record_finish(
                directory,
                run_id="abc123",
                finished_at=START,
                outcome="ok",
            )
            is False
        )
        # The directory is untouched; no empty file left behind.
        assert (directory / "activity.json").is_dir()

    def test_lock_path_as_directory_fails_clean(self, tmp_path):
        directory = _mod_dir(tmp_path)
        directory.mkdir(parents=True)
        (directory / ".activity.lock").mkdir()
        assert (
            activity.record_start(
                directory,
                run_id="abc123",
                command=COMMAND,
                started_at=START,
                timeout_ms=5_000,
            )
            is False
        )
        assert not (directory / "activity.json").exists()

    def test_invalid_start_args_fail(self, tmp_path):
        directory = _mod_dir(tmp_path)
        naive = datetime(2026, 12, 21, 12, 0, 0)
        assert (
            activity.record_start(
                directory,
                run_id="ZZZ",
                command=COMMAND,
                started_at=START,
                timeout_ms=5_000,
            )
            is False
        )
        assert (
            activity.record_start(
                directory,
                run_id="abc123",
                command="bogus",
                started_at=START,
                timeout_ms=5_000,
            )
            is False
        )
        assert (
            activity.record_start(
                directory,
                run_id="abc123",
                command=COMMAND,
                started_at=naive,
                timeout_ms=5_000,
            )
            is False
        )
        assert (
            activity.record_start(
                directory,
                run_id="abc123",
                command=COMMAND,
                started_at=START,
                timeout_ms=True,
            )
            is False
        )
        assert not (directory / "activity.json").exists()

    def test_stale_tmps_cleaned(self, tmp_path):
        directory = _mod_dir(tmp_path)
        directory.mkdir(parents=True)
        stale = directory / ".activity-1-deadbeef.tmp"
        stale.write_bytes(b"{}")
        old = START.timestamp() - 7200
        os.utime(stale, (old, old))
        fresh = directory / ".activity-1-cafebabe.tmp"
        fresh.write_bytes(b"{}")
        _start(directory)
        assert not stale.exists()
        assert fresh.exists()

    def test_store_prune_ignores_history(self, tmp_path):
        from housesitter.core.store import FileStore

        env = {"HOME": str(tmp_path)}
        store = FileStore("tiny", env=env, retention=1)
        directory = store.module_dir
        _start(directory)
        for index in range(3):
            store.save(
                "snapshot",
                {
                    "schema": f"housesitter.tiny.snapshot/{index}",
                    "module": "tiny",
                    "module_version": "0.1.0",
                    "housesitter_version": "0",
                    "collected_at": "2026-12-21T12:00:00Z",
                    "label": None,
                    "source": {},
                    "data": {"n": index},
                    "warnings": [],
                },
            )
        # Retention pruned the snapshots (same-stamp saves may leave
        # retention + 1 behind) but never the history file.
        assert (directory / "activity.json").exists()
        assert store.list("snapshot", limit=100).total in (1, 2)


def _hold_lock(directory, ready, release):
    locked = activity._acquire(directory)
    assert locked is not None
    ready.set()
    release.wait(timeout=10)
    locked.release()


class TestLocking:
    def test_start_waits_for_lock_then_writes(self, tmp_path):
        import threading

        directory = _mod_dir(tmp_path)
        directory.mkdir(parents=True)
        ready = threading.Event()
        release = threading.Event()
        holder = threading.Thread(
            target=_hold_lock, args=(directory, ready, release)
        )
        holder.start()
        assert ready.wait(timeout=10)
        try:
            outcomes = []
            worker = threading.Thread(
                target=lambda: outcomes.append(
                    activity.record_start(
                        directory,
                        run_id="abc123",
                        command=COMMAND,
                        started_at=START,
                        timeout_ms=5_000,
                    )
                )
            )
            worker.start()
            worker.join(timeout=1)
            assert worker.is_alive()  # still waiting on the lock
            release.set()
            worker.join(timeout=10)
            assert outcomes == [True]
        finally:
            release.set()
            holder.join(timeout=10)
        assert activity.load(directory)[0] == "ok"

    def test_lock_timeout_gives_up(self, tmp_path, monkeypatch):
        directory = _mod_dir(tmp_path)
        directory.mkdir(parents=True)
        monkeypatch.setattr(activity, "LOCK_WAIT_S", 0.1)
        locked = activity._acquire(directory)
        assert locked is not None
        try:
            assert (
                activity.record_start(
                    directory,
                    run_id="abc123",
                    command=COMMAND,
                    started_at=START,
                    timeout_ms=5_000,
                )
                is False
            )
            assert not (directory / "activity.json").exists()
        finally:
            locked.release()


def _mp_worker(directory, proc, count, base_iso):
    from datetime import datetime

    base = datetime.fromisoformat(base_iso)
    for index in range(count):
        run_id = f"{proc:02x}{index:06x}"
        ok = activity.record_start(
            directory,
            run_id=run_id,
            command=COMMAND,
            started_at=base + timedelta(seconds=proc * 100 + index),
            timeout_ms=5_000,
        )
        assert ok, (proc, index)
        ok = activity.record_finish(
            directory,
            run_id=run_id,
            finished_at=base + timedelta(seconds=proc * 100 + index + 1),
            outcome="ok",
            returned_bytes=proc,
            truncated=False,
        )
        assert ok, (proc, index)


class TestProblems:
    DOCTOR = "housesitter.doctor"
    FINISHED = "2026-12-21T12:00:02Z"

    def _doctor_ok(self, **overrides):
        entry = _entry(
            command=self.DOCTOR,
            finished_at=self.FINISHED,
            outcome="ok",
            returned_bytes=128,
            truncated=False,
        )
        entry.update(overrides)
        return entry

    def test_ok_doctor_entry_with_problems_reads(self, tmp_path):
        directory = _mod_dir(tmp_path)
        _write(
            directory,
            obj={
                "schema": activity.SCHEMA,
                "runs": [self._doctor_ok(problems=3)],
            },
        )
        status, runs = activity.load(directory)
        assert status == "ok"
        assert runs[0]["problems"] == 3

    def test_zero_problems_reads(self, tmp_path):
        directory = _mod_dir(tmp_path)
        _write(
            directory,
            obj={
                "schema": activity.SCHEMA,
                "runs": [self._doctor_ok(problems=0)],
            },
        )
        status, runs = activity.load(directory)
        assert status == "ok"
        assert runs[0]["problems"] == 0

    def test_missing_problems_ok_on_doctor_entries(self, tmp_path):
        directory = _mod_dir(tmp_path)
        running = _entry(command=self.DOCTOR)
        finished = self._doctor_ok()
        assert "problems" not in running
        assert "problems" not in finished
        _write(
            directory,
            obj={"schema": activity.SCHEMA, "runs": [running, finished]},
        )
        status, runs = activity.load(directory)
        assert status == "ok"
        assert "problems" not in runs[0]
        assert "problems" not in runs[1]

    @pytest.mark.parametrize(
        "value",
        ["3", 3.0, True, False, None, [3], {"n": 3}, -1, 1_000_001],
    )
    def test_bad_problems_value_fails_the_file(self, tmp_path, value):
        directory = _mod_dir(tmp_path)
        _write(
            directory,
            obj={
                "schema": activity.SCHEMA,
                "runs": [self._doctor_ok(problems=value)],
            },
        )
        assert activity.load(directory) == ("unreadable", []), value

    def test_problems_on_module_record_fails_the_file(self, tmp_path):
        directory = _mod_dir(tmp_path)
        entry = self._doctor_ok(command=COMMAND, problems=2)
        _write(
            directory,
            obj={"schema": activity.SCHEMA, "runs": [entry]},
        )
        assert activity.load(directory)[0] == "unreadable"

    def test_problems_on_doctor_error_fails_the_file(self, tmp_path):
        directory = _mod_dir(tmp_path)
        entry = _entry(
            command=self.DOCTOR,
            finished_at=self.FINISHED,
            outcome="error",
            error_code="timeout",
            problems=1,
        )
        _write(
            directory,
            obj={"schema": activity.SCHEMA, "runs": [entry]},
        )
        assert activity.load(directory)[0] == "unreadable"

    def test_problems_on_unfinished_doctor_fails_the_file(
        self, tmp_path
    ):
        directory = _mod_dir(tmp_path)
        entry = _entry(command=self.DOCTOR, problems=1)
        _write(
            directory,
            obj={"schema": activity.SCHEMA, "runs": [entry]},
        )
        assert activity.load(directory)[0] == "unreadable"

    def test_finish_with_problems_round_trip(self, tmp_path):
        directory = _mod_dir(tmp_path)
        assert activity.record_start(
            directory,
            run_id="abc123",
            command=self.DOCTOR,
            started_at=START,
            timeout_ms=60_000,
        )
        assert activity.record_finish(
            directory,
            run_id="abc123",
            finished_at=START + timedelta(seconds=2),
            outcome="ok",
            returned_bytes=128,
            truncated=False,
            problems=4,
        )
        status, runs = activity.load(directory)
        assert status == "ok"
        assert runs[0]["problems"] == 4

    def test_finish_without_problems_leaves_key_absent(
        self, tmp_path
    ):
        directory = _mod_dir(tmp_path)
        _start(directory)
        _finish_ok(directory, "abc123")
        status, runs = activity.load(directory)
        assert status == "ok"
        assert "problems" not in runs[0]

    @pytest.mark.parametrize(
        "value", ["3", 3.0, True, -1, 1_000_001]
    )
    def test_finish_with_bad_problems_writes_nothing(
        self, tmp_path, value
    ):
        directory = _mod_dir(tmp_path)
        assert activity.record_start(
            directory,
            run_id="abc123",
            command=self.DOCTOR,
            started_at=START,
            timeout_ms=60_000,
        )
        assert (
            activity.record_finish(
                directory,
                run_id="abc123",
                finished_at=START + timedelta(seconds=2),
                outcome="ok",
                returned_bytes=128,
                truncated=False,
                problems=value,
            )
            is False
        )
        status, runs = activity.load(directory)
        assert status == "ok"
        assert runs[0]["outcome"] is None
        assert "problems" not in runs[0]

    def test_finish_with_problems_on_module_entry_writes_nothing(
        self, tmp_path
    ):
        directory = _mod_dir(tmp_path)
        _start(directory)
        assert (
            activity.record_finish(
                directory,
                run_id="abc123",
                finished_at=START + timedelta(seconds=2),
                outcome="ok",
                returned_bytes=128,
                truncated=False,
                problems=2,
            )
            is False
        )
        status, runs = activity.load(directory)
        assert status == "ok"
        assert runs[0]["outcome"] is None

    def test_finish_with_problems_on_error_writes_nothing(
        self, tmp_path
    ):
        directory = _mod_dir(tmp_path)
        assert activity.record_start(
            directory,
            run_id="abc123",
            command=self.DOCTOR,
            started_at=START,
            timeout_ms=60_000,
        )
        assert (
            activity.record_finish(
                directory,
                run_id="abc123",
                finished_at=START + timedelta(seconds=2),
                outcome="error",
                error_code="timeout",
                problems=2,
            )
            is False
        )
        status, runs = activity.load(directory)
        assert status == "ok"
        assert runs[0]["outcome"] is None


class TestMultiprocess:
    def test_overlapping_processes_lose_no_entry(self, tmp_path):
        directory = _mod_dir(tmp_path)
        procs = [
            multiprocessing.Process(
                target=_mp_worker,
                args=(str(directory), proc, 8, START.isoformat()),
            )
            for proc in range(4)
        ]
        for proc in procs:
            proc.start()
        for proc in procs:
            proc.join(timeout=120)
            assert proc.exitcode == 0
        status, runs = activity.load(directory)
        assert status == "ok"
        assert len(runs) == 32
        assert {run["run_id"] for run in runs} == {
            f"{proc:02x}{index:06x}"
            for proc in range(4)
            for index in range(8)
        }
        assert {run["outcome"] for run in runs} == {"ok"}
