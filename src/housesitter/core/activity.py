"""Collection run history (docs/TRANSPARENCY.md, "Run history").

Each module keeps ``activity.json`` in its data directory: the last 50
collection starts in append order, each later updated in place with its
finish. The core keeps one more, in the ``housesitter`` directory, for
``housesitter.doctor`` runs made with ``check``. The runner writes
them; the transparency page reads them. History holds no secrets,
parameters, upstream text, or readings: only run ids, command names,
timestamps, the timeout, the outcome, the stable error code, the
returned envelope's size facts, and (on finished ok doctor checks) the
reported problems count.

Writes lock a SEPARATE lock file (``.activity.lock``), never the history
file itself, which is replaced atomically with ``os.replace``. Readers
take no lock and see the old or the new complete file. Every public
function here catches its own failures and never raises: a history
problem must never fail a collection or a page render.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import stat
import time
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from housesitter.core.envelope import ERROR_CODES

SCHEMA = "housesitter.activity/1"

HISTORY_NAME = "activity.json"
LOCK_NAME = ".activity.lock"

# The file holds the newest 50 starts, trimmed after each append. History
# ids never match the store's saved-id pattern, so snapshot retention
# neither counts nor prunes this file.
MAX_RUNS = 50

# Files over this are unreadable, never parsed.
MAX_HISTORY_BYTES = 64 * 1024

# How long a writer waits for the lock before giving up.
LOCK_WAIT_S = 2.0

# An unfinished start shows "running" until its own timeout plus this.
UNFINISHED_GRACE_S = 30.0

_TOP_KEYS = frozenset({"schema", "runs"})
_RUN_KEYS = frozenset(
    {
        "run_id",
        "command",
        "started_at",
        "finished_at",
        "timeout_ms",
        "outcome",
        "error_code",
        "saved",
        "returned_bytes",
        "truncated",
    }
)

_RUN_ID_RE = re.compile(r"[0-9a-f]{1,64}")
_COMMAND_RE = re.compile(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+")
_STAMP_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
_STORE_ID_RE = re.compile(r"[a-z][a-z0-9_]{0,31}_\d{8}T\d{6}Z_[0-9a-f]{4}")

_MIN_TIMEOUT_MS = 5_000
_MAX_TIMEOUT_MS = 600_000
_MAX_RETURNED_BYTES = 10**9

# The full core command name whose check runs the core history holds.
_DOCTOR_COMMAND = "housesitter.doctor"

# A doctor check counts its findings; the bound only refuses hostile or
# corrupt files. Real counts stay in the tens.
_MAX_PROBLEMS = 1_000_000


def new_run_id() -> str:
    """A random id matching one run's start write to its finish."""
    return secrets.token_hex(4)


def format_stamp(value: datetime) -> str:
    """Format an aware datetime as strict UTC ``YYYY-MM-DDTHH:MM:SSZ``."""
    moment = value.astimezone(timezone.utc)
    # Fixed-width by hand: strftime does not zero-pad years below 1000.
    return (
        f"{moment.year:04d}-{moment.month:02d}-{moment.day:02d}"
        f"T{moment.hour:02d}:{moment.minute:02d}:{moment.second:02d}Z"
    )


def parse_stamp(text: Any) -> datetime | None:
    """Parse a strict UTC stamp, or None when it is not a real moment."""
    if not isinstance(text, str) or _STAMP_RE.fullmatch(text) is None:
        return None
    try:
        moment = datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None
    return moment.replace(tzinfo=timezone.utc)


def _uid() -> int | None:
    try:
        return os.getuid()
    except AttributeError:  # pragma: no cover - non-POSIX platforms
        return None


def _validate_run(entry: Any) -> dict | None:
    """One history entry, or None when its shape, types, or ranges fail.

    ``problems`` is the one optional key: an integer count the writer
    sets only on finished ok doctor checks. A null, a wrong type, a
    value out of range, or the key on any other record fails the file.
    """
    if not isinstance(entry, dict):
        return None
    keys = set(entry)
    if keys != _RUN_KEYS and keys != _RUN_KEYS | {"problems"}:
        return None
    run_id = entry["run_id"]
    if not isinstance(run_id, str) or _RUN_ID_RE.fullmatch(run_id) is None:
        return None
    command = entry["command"]
    if (
        not isinstance(command, str)
        or len(command) > 64
        or _COMMAND_RE.fullmatch(command) is None
    ):
        return None
    if parse_stamp(entry["started_at"]) is None:
        return None
    finished_at = entry["finished_at"]
    if finished_at is not None and parse_stamp(finished_at) is None:
        return None
    timeout_ms = entry["timeout_ms"]
    if (
        not isinstance(timeout_ms, int)
        or isinstance(timeout_ms, bool)
        or not _MIN_TIMEOUT_MS <= timeout_ms <= _MAX_TIMEOUT_MS
    ):
        return None
    outcome = entry["outcome"]
    if outcome not in ("ok", "error", None):
        return None
    # A finish timestamp exists exactly when the outcome does.
    if (finished_at is not None) != (outcome is not None):
        return None
    error_code = entry["error_code"]
    if outcome == "error":
        if error_code not in ERROR_CODES:
            return None
    elif error_code is not None:
        return None
    saved = entry["saved"]
    if saved is not None and (
        not isinstance(saved, str) or _STORE_ID_RE.fullmatch(saved) is None
    ):
        return None
    returned_bytes = entry["returned_bytes"]
    if returned_bytes is not None and (
        not isinstance(returned_bytes, int)
        or isinstance(returned_bytes, bool)
        or not 0 <= returned_bytes <= _MAX_RETURNED_BYTES
    ):
        return None
    truncated = entry["truncated"]
    if truncated is not None and not isinstance(truncated, bool):
        return None
    if "problems" in entry:
        problems = entry["problems"]
        if (
            not isinstance(problems, int)
            or isinstance(problems, bool)
            or not 0 <= problems <= _MAX_PROBLEMS
        ):
            return None
        # The count belongs only on a finished ok doctor check: the key
        # stays absent on running and error entries and on every module
        # record, so those still read exactly as before.
        if command != _DOCTOR_COMMAND or outcome != "ok":
            return None
    cleaned = {
        "run_id": run_id,
        "command": command,
        "started_at": entry["started_at"],
        "finished_at": finished_at,
        "timeout_ms": timeout_ms,
        "outcome": outcome,
        "error_code": error_code,
        "saved": saved,
        "returned_bytes": returned_bytes,
        "truncated": truncated,
    }
    if "problems" in entry:
        cleaned["problems"] = entry["problems"]
    return cleaned


def _validate_top(obj: Any) -> list | None:
    """The validated runs, oldest start first, or None when unreadable."""
    if not isinstance(obj, dict) or set(obj) != _TOP_KEYS:
        return None
    if obj["schema"] != SCHEMA:
        return None
    runs = obj["runs"]
    if not isinstance(runs, list):
        return None
    cleaned = []
    for entry in runs:
        valid = _validate_run(entry)
        if valid is None:
            return None
        cleaned.append(valid)
    return cleaned


def _dir_ok(path: Path) -> bool:
    """True when an existing module dir is safe to use.

    Symlinked and foreign-owned directories are refused, mirroring the
    store: a history file reached through one is not trusted.
    """
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return False
    uid = _uid()
    if uid is not None and st.st_uid != uid:
        return False
    return True


def _read_bytes(path: Path) -> bytes | None:
    """Read the history file, capped, never following a symlink.

    Returns None when the file is missing (callers check that first),
    a directory or symlink, unreadable, or over the size cap.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        try:
            st = os.fstat(fd)
        except OSError:
            return None
        if not stat.S_ISREG(st.st_mode):
            return None
        uid = _uid()
        if uid is not None and st.st_uid != uid:
            return None
        pieces = []
        total = 0
        while True:
            try:
                block = os.read(fd, 65536)
            except OSError:
                return None
            if not block:
                break
            pieces.append(block)
            total += len(block)
            if total > MAX_HISTORY_BYTES:
                return None
        return b"".join(pieces)
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def load(module_dir: Path | str) -> tuple:
    """Read one module's history: ``(status, runs)``.

    ``status`` is ``"ok"``, ``"missing"`` (no file, so no history is
    available), or ``"unreadable"`` (corrupt, oversized, hostile, or
    unsafe). ``runs`` is the validated list, oldest start first, and is
    empty unless the status is ``"ok"``. Never raises, never locks, and
    never writes: creating the lock must not create ``activity.json``.
    """
    try:
        directory = Path(module_dir)
        path = directory / HISTORY_NAME
        try:
            missing = not os.path.lexists(path)
        except OSError:
            return ("unreadable", [])
        if missing:
            return ("missing", [])
        if not _dir_ok(directory.parent) or not _dir_ok(directory):
            return ("unreadable", [])
        raw = _read_bytes(path)
        if raw is None:
            return ("unreadable", [])
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return ("unreadable", [])
        try:
            obj = json.loads(text)
        except (ValueError, RecursionError):
            return ("unreadable", [])
        runs = _validate_top(obj)
        if runs is None:
            return ("unreadable", [])
        return ("ok", runs)
    except Exception:
        return ("unreadable", [])


def state_of(run: Mapping[str, Any] | Any, now: datetime) -> str:
    """One entry's display state: ``ok``, ``error``, ``running``, or
    ``did_not_finish``.

    A set outcome wins. Otherwise the start is running only while the
    clock reads between the start and its own timeout plus a grace
    period; a start in the future, or one that long ago, did not
    finish. Never raises: a malformed entry reads as ``did_not_finish``.
    """
    try:
        if not isinstance(run, Mapping):
            return "did_not_finish"
        outcome = run.get("outcome")
        if outcome in ("ok", "error"):
            return outcome
        if outcome is not None:
            return "did_not_finish"
        started = parse_stamp(run.get("started_at"))
        timeout_ms = run.get("timeout_ms")
        if (
            started is None
            or not isinstance(timeout_ms, int)
            or isinstance(timeout_ms, bool)
        ):
            return "did_not_finish"
        if now.tzinfo is None or now.utcoffset() is None:
            return "did_not_finish"
        delta = (now.astimezone(timezone.utc) - started).total_seconds()
        if 0 <= delta <= timeout_ms / 1000 + UNFINISHED_GRACE_S:
            return "running"
        return "did_not_finish"
    except Exception:
        return "did_not_finish"


def last_success(runs: list) -> dict | None:
    """The newest entry in FILE order with outcome ``ok``.

    File order wins over timestamps: the clock can move back, and two
    starts can share a second. A success counts even when its saved
    file is gone or ``saved`` is null. Never raises.
    """
    try:
        for entry in reversed(runs or []):
            if isinstance(entry, dict) and entry.get("outcome") == "ok":
                return entry
        return None
    except Exception:
        return None


class _LockedFile:
    """An open lock file held across one read-modify-write cycle."""

    def __init__(self, fd: int) -> None:
        self._fd = fd

    def release(self) -> None:
        try:
            import fcntl

            fcntl.flock(self._fd, fcntl.LOCK_UN)
        except Exception:
            pass
        try:
            os.close(self._fd)
        except OSError:
            pass


def _acquire(directory: Path) -> _LockedFile | None:
    """Hold an exclusive lock on the separate lock file, bounded wait."""
    try:
        import fcntl
    except ImportError:
        return None
    try:
        fd = os.open(
            directory / LOCK_NAME,
            os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
            0o600,
        )
    except OSError:
        return None
    deadline = time.monotonic() + LOCK_WAIT_S
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            if time.monotonic() >= deadline:
                try:
                    os.close(fd)
                except OSError:
                    pass
                return None
            time.sleep(0.02)
            continue
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            return None
        return _LockedFile(fd)


def _ensure_dir(directory: Path, *, create: bool) -> bool:
    """Check (and with ``create``, make) the data root and module dir.

    Mirrors the store: symlinked and foreign-owned directories are
    refused, and too-wide modes are tightened to 700 on the write path
    only. Reads never chmod anything.
    """
    root = directory.parent
    try:
        if not os.path.lexists(root):
            if not create:
                return False
            root.mkdir(parents=True, mode=0o700, exist_ok=True)
        if not _dir_ok(root):
            return False
        if not os.path.lexists(directory):
            if not create:
                return False
            directory.mkdir(mode=0o700, exist_ok=True)
        if not _dir_ok(directory):
            return False
        for path in (root, directory):
            mode = stat.S_IMODE(os.lstat(path).st_mode)
            if mode & ~0o700:
                os.chmod(path, 0o700)
    except OSError:
        return False
    return True


def _write_runs(directory: Path, runs: list) -> bool:
    """Validate and atomically replace the history file with ``runs``."""
    if _validate_top({"schema": SCHEMA, "runs": runs}) is None:
        return False
    try:
        payload = json.dumps(
            {"schema": SCHEMA, "runs": runs},
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError):
        return False
    if len(payload) > MAX_HISTORY_BYTES:
        return False
    tmp = directory / f".activity-{os.getpid()}-{secrets.token_hex(4)}.tmp"
    try:
        fd = os.open(
            tmp,
            os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
            0o600,
        )
    except OSError:
        return False
    try:
        try:
            # Mode 600 whatever the umask: the open mode above is masked.
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as handle:
                fd = -1
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
        finally:
            if fd != -1:
                try:
                    os.close(fd)
                except OSError:
                    pass
        try:
            os.replace(tmp, directory / HISTORY_NAME)
        except OSError:
            return False
        try:
            dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        except OSError:
            pass
        else:
            try:
                os.fsync(dir_fd)
            except OSError:
                # Some filesystems refuse directory fsyncs; the replace
                # itself already succeeded.
                pass
            finally:
                try:
                    os.close(dir_fd)
                except OSError:
                    pass
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    _clean_stale_tmps(directory)
    return True


def _clean_stale_tmps(directory: Path) -> None:
    """Remove our own temp files older than an hour, best effort."""
    cutoff = time.time() - 3600
    try:
        names = os.listdir(directory)
    except OSError:
        return
    for name in names:
        if not (
            name.startswith(".activity-") and name.endswith(".tmp")
        ):
            continue
        path = directory / name
        try:
            st = os.lstat(path)
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        try:
            if st.st_mtime < cutoff:
                os.unlink(path)
        except OSError:
            continue


def _valid_run_id(run_id: Any) -> bool:
    return (
        isinstance(run_id, str) and _RUN_ID_RE.fullmatch(run_id) is not None
    )


def record_start(
    module_dir: Path | str,
    *,
    run_id: str,
    command: str,
    started_at: datetime,
    timeout_ms: int,
) -> bool:
    """Append one start, keeping the newest 50. True when written.

    An unreadable file is replaced with a new one holding just this
    start. Never raises and never leaves an empty history file behind:
    failures return False so the caller can warn and continue.
    """
    try:
        directory = Path(module_dir)
        if not _valid_run_id(run_id):
            return False
        if (
            not isinstance(command, str)
            or len(command) > 64
            or _COMMAND_RE.fullmatch(command) is None
        ):
            return False
        if (
            not isinstance(started_at, datetime)
            or started_at.tzinfo is None
            or started_at.utcoffset() is None
        ):
            return False
        if (
            not isinstance(timeout_ms, int)
            or isinstance(timeout_ms, bool)
            or not _MIN_TIMEOUT_MS <= timeout_ms <= _MAX_TIMEOUT_MS
        ):
            return False
        if not _ensure_dir(directory, create=True):
            return False
        locked = _acquire(directory)
        if locked is None:
            return False
        try:
            status, runs = load(directory)
            start = {
                "run_id": run_id,
                "command": command,
                "started_at": format_stamp(started_at),
                "finished_at": None,
                "timeout_ms": timeout_ms,
                "outcome": None,
                "error_code": None,
                "saved": None,
                "returned_bytes": None,
                "truncated": None,
            }
            if status == "unreadable":
                # The damaged file's runs are lost; the new file holds
                # just this start.
                fresh = [start]
            else:
                fresh = list(runs) + [start]
                # Trim AFTER the append: exactly the newest 50 starts.
                fresh = fresh[-MAX_RUNS:]
            return _write_runs(directory, fresh)
        finally:
            locked.release()
    except Exception:
        return False


def record_finish(
    module_dir: Path | str,
    *,
    run_id: str,
    finished_at: datetime,
    outcome: str,
    error_code: str | None = None,
    saved: str | None = None,
    returned_bytes: int | None = None,
    truncated: bool | None = None,
    problems: int | None = None,
) -> bool:
    """Update one start with its finish, in place. True when written.

    ``problems`` sets the optional findings count, and only belongs on
    a finished ok doctor check; None leaves the key absent, as on
    every other record. When the run id aged out of the file, or the
    file is unreadable, the file is left alone: no append, no rewrite.
    Never raises.
    """
    try:
        directory = Path(module_dir)
        if not _valid_run_id(run_id):
            return False
        if outcome not in ("ok", "error"):
            return False
        if (
            not isinstance(finished_at, datetime)
            or finished_at.tzinfo is None
            or finished_at.utcoffset() is None
        ):
            return False
        if outcome == "error":
            if error_code not in ERROR_CODES:
                return False
        elif error_code is not None:
            return False
        if saved is not None and (
            not isinstance(saved, str)
            or _STORE_ID_RE.fullmatch(saved) is None
        ):
            return False
        if returned_bytes is not None and (
            not isinstance(returned_bytes, int)
            or isinstance(returned_bytes, bool)
            or not 0 <= returned_bytes <= _MAX_RETURNED_BYTES
        ):
            return False
        if truncated is not None and not isinstance(truncated, bool):
            return False
        if problems is not None and (
            not isinstance(problems, int)
            or isinstance(problems, bool)
            or not 0 <= problems <= _MAX_PROBLEMS
        ):
            return False
        # A finish never creates anything: without the directories
        # already there, the start was never recorded either.
        if not _ensure_dir(directory, create=False):
            return False
        locked = _acquire(directory)
        if locked is None:
            return False
        try:
            status, runs = load(directory)
            if status != "ok":
                # Missing or unreadable: a finish never creates or
                # replaces the file.
                return False
            index = None
            for pos, entry in enumerate(runs):
                if entry.get("run_id") == run_id:
                    index = pos
            if index is None:
                return False
            updated = dict(runs[index])
            updated["finished_at"] = format_stamp(finished_at)
            updated["outcome"] = outcome
            updated["error_code"] = error_code
            updated["saved"] = saved
            updated["returned_bytes"] = returned_bytes
            updated["truncated"] = truncated
            if problems is not None:
                updated["problems"] = problems
            fresh = list(runs)
            fresh[index] = updated
            return _write_runs(directory, fresh)
        finally:
            locked.release()
    except Exception:
        return False
