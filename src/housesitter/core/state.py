"""One durable JSON document per module (core-internal).

``ctx.state.load()`` reads it, ``ctx.state.edit()`` rewrites it under an
exclusive lock. The file is ``state.json`` in the module's data directory,
mode 600; its name never matches a saved id, so retention leaves it
alone. Like the run history (``core/activity.py``), writers lock a
SEPARATE lock file (``.state.lock``) and replace the document atomically,
so readers take no lock and a crash leaves the old file whole. A damaged
file is an error, never silently replaced: the owner moves it aside to
start again. Everything here is core-internal; modules see only the
``sdk.State`` protocol.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import secrets
import stat
import threading
import time
import unicodedata
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from housesitter.core.store import data_root as _default_data_root

STATE_NAME = "state.json"
LOCK_NAME = ".state.lock"

# The document is at most this large, serialised.
MAX_STATE_BYTES = 4 * 1024 * 1024

# How long edit() waits for the lock, or until the command's deadline
# when that is sooner.
LOCK_WAIT_S = 5.0

# Poll interval while waiting for the lock.
_POLL_S = 0.02

# Fixed sentences: reasons never carry file contents or paths.
DAMAGED_REASON = "the state file is damaged; move it aside to start again"
LOCK_TIMEOUT_REASON = "timed out waiting for the state file lock"
LOCK_UNUSABLE_REASON = "the state lock file cannot be used"
_DATA_DIR_REASON = (
    "the data directory is missing, unwritable, or unsafe; run housesitter doctor"
)


class StateError(Exception):
    """State failed. ``code`` is ``timeout`` or ``config_invalid``;
    ``reason`` is a fixed sentence, never file contents."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(f"{code}: {reason}")
        self.code = code
        self.reason = reason


def _uid() -> int | None:
    try:
        return os.getuid()
    except AttributeError:  # pragma: no cover - non-POSIX platforms
        return None


def _check_dir(path: Path) -> None:
    """Refuse symlinks and foreign-owned directories."""
    try:
        st = os.lstat(path)
    except OSError:
        raise StateError("config_invalid", _DATA_DIR_REASON) from None
    if stat.S_ISLNK(st.st_mode):
        raise StateError("config_invalid", _DATA_DIR_REASON)
    uid = _uid()
    if uid is not None and st.st_uid != uid:
        raise StateError("config_invalid", _DATA_DIR_REASON)


def _check_doc(doc: Any) -> None:
    """Reject a document that would not survive a save and a load.

    Used on both sides. Non-finite floats are not JSON, lone surrogates
    cannot be UTF-8-encoded, and ``json.dumps`` would quietly turn a
    non-string key into a string. Anything else round-trips, including
    control characters, which stay the module's own business until it
    outputs them.
    """
    if isinstance(doc, float):
        if not math.isfinite(doc):
            raise StateError("config_invalid", DAMAGED_REASON)
        return
    if isinstance(doc, str):
        for char in doc:
            if unicodedata.category(char) == "Cs":
                raise StateError("config_invalid", DAMAGED_REASON)
        return
    if isinstance(doc, Mapping):
        for key, value in doc.items():
            if not isinstance(key, str):
                raise StateError("config_invalid", DAMAGED_REASON)
            _check_doc(key)
            _check_doc(value)
        return
    if isinstance(doc, (list, tuple)):
        for value in doc:
            _check_doc(value)


class ModuleState:
    """The concrete ``sdk.State``: one document per module id."""

    def __init__(
        self,
        module_id: str,
        *,
        env: Mapping[str, str] | None = None,
        data_root: Path | str | None = None,
        deadline: Callable[[], float] | None = None,
    ) -> None:
        if not isinstance(module_id, str) or re.fullmatch(r"[a-z][a-z0-9_]*", module_id) is None:
            raise ValueError(f"invalid module id: {module_id!r}")
        if data_root is not None:
            root = Path(data_root)
        else:
            root = _default_data_root(env)
        self._root = root
        self._dir = root / module_id
        # Seconds left before the command's deadline, or None to wait
        # out the full lock wait (reads and read-only wrappers).
        self._deadline = deadline
        # The thread ident holding this object's lock, or None. Only a
        # same-thread re-entry is refused up front (it could never
        # acquire); another thread waits on the lock file like any
        # other process.
        self._held_by: int | None = None

    @property
    def module_dir(self) -> Path:
        """The module's data directory (created on the first edit)."""
        return self._dir

    @property
    def held(self) -> bool:
        """Whether this object's lock is currently held.

        The context refuses HTTP while this is true: network reads
        belong before ``edit()``, never inside it.
        """
        return self._held_by is not None

    def _ensure_dir(self, *, create: bool) -> bool:
        """Check (and with ``create``, make) the data root and module dir.

        Mirrors the store: reads create nothing and chmod nothing, while
        the edit path creates missing directories and tightens too-wide
        modes to 700. Symlinked or foreign-owned directories raise
        ``config_invalid``.
        """
        root = self._root
        module_dir = self._dir
        try:
            if not os.path.lexists(root):
                if not create:
                    return False
                root.mkdir(parents=True, mode=0o700, exist_ok=True)
            _check_dir(root)
            if not os.path.lexists(module_dir):
                if not create:
                    return False
                module_dir.mkdir(mode=0o700, exist_ok=True)
            _check_dir(module_dir)
            if create:
                for path in (root, module_dir):
                    mode = stat.S_IMODE(os.lstat(path).st_mode)
                    if mode & ~0o700:
                        os.chmod(path, 0o700)
        except StateError:
            raise
        except OSError:
            raise StateError("config_invalid", _DATA_DIR_REASON) from None
        return True

    def _damaged(self) -> StateError:
        return StateError("config_invalid", DAMAGED_REASON)

    def _read(self) -> dict | None:
        """The current document, or None when no file is stored yet.

        Symlinks are refused, only regular owner-owned files without
        group or world permission bits are read, and anything else —
        damage, hostile shapes, an oversized file — is ``config_invalid``
        with the fixed damage sentence. Never blocks on a FIFO.
        """
        path = self._dir / STATE_NAME
        try:
            if not os.path.lexists(path):
                return None
        except OSError:
            raise self._damaged() from None
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            # Gone between the check and the open: no file, like missing.
            return None
        except OSError:
            # A symlink (ELOOP), a permission error, or anything else
            # that stops the open.
            raise self._damaged() from None
        try:
            try:
                st = os.fstat(fd)
            except OSError:
                raise self._damaged() from None
            if not stat.S_ISREG(st.st_mode):
                raise self._damaged()
            if st.st_mode & 0o077:
                raise self._damaged()
            uid = _uid()
            if uid is not None and st.st_uid != uid:
                raise self._damaged()
            pieces = []
            total = 0
            while True:
                try:
                    block = os.read(fd, 65536)
                except OSError:
                    raise self._damaged() from None
                if not block:
                    break
                pieces.append(block)
                total += len(block)
                if total > MAX_STATE_BYTES:
                    raise self._damaged()
            raw = b"".join(pieces)
        finally:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            doc = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise self._damaged() from None
        if not isinstance(doc, dict):
            raise self._damaged()
        try:
            _check_doc(doc)
        except StateError:
            raise
        except RecursionError:
            raise self._damaged() from None
        return doc

    def load(self) -> dict | None:
        """The current document, or None when there is no file yet."""
        if not self._ensure_dir(create=False):
            return None
        return self._read()

    def _remaining(self, start: float) -> float:
        """Seconds left to wait for the lock: at most 5 s, and never
        past the command's deadline."""
        elapsed = time.monotonic() - start
        remaining = LOCK_WAIT_S - elapsed
        if self._deadline is not None:
            left = self._deadline()
            if not left > 0:
                return 0.0
            remaining = min(remaining, left)
        return remaining

    def _acquire(self) -> int:
        """Open the lock file and hold an exclusive lock; return its fd.

        Waits at most 5 seconds, or until the command's deadline when
        that is sooner, then fails with ``timeout``. A lock file that
        cannot be used at all (a symlink, an unimportable ``fcntl``)
        fails with ``config_invalid`` instead.
        """
        try:
            fd = os.open(
                self._dir / LOCK_NAME,
                os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
                0o600,
            )
        except OSError:
            raise StateError("config_invalid", LOCK_UNUSABLE_REASON) from None
        try:
            import fcntl
        except ImportError:
            try:
                os.close(fd)
            except OSError:
                pass
            raise StateError("config_invalid", LOCK_UNUSABLE_REASON) from None
        start = time.monotonic()
        while True:
            if self._remaining(start) <= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
                raise StateError("timeout", LOCK_TIMEOUT_REASON)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                time.sleep(_POLL_S)
                continue
            except Exception:
                try:
                    os.close(fd)
                except OSError:
                    pass
                raise StateError(
                    "config_invalid", LOCK_UNUSABLE_REASON
                ) from None
            return fd

    @staticmethod
    def _release(fd: int) -> None:
        try:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_UN)
        except Exception:
            pass
        try:
            os.close(fd)
        except OSError:
            pass

    def _commit(self, doc: dict) -> None:
        """Serialise and atomically replace the state file.

        Anything the module built that is not a JSON object with string
        keys — unserialisable values, non-finite numbers, lone
        surrogates — is a ``ValueError``, as is a document over 4 MiB:
        a module bug, like an unsavable store object. The old file stays
        untouched. I/O failures are ``config_invalid``.
        """
        if not isinstance(doc, dict):
            raise ValueError("state must be a JSON object")
        try:
            _check_doc(doc)
            payload = json.dumps(
                doc, separators=(",", ":"), ensure_ascii=False,
                allow_nan=False,
            ).encode("utf-8")
        except (StateError, TypeError, ValueError, RecursionError):
            raise ValueError("state must be JSON-serialisable") from None
        if len(payload) > MAX_STATE_BYTES:
            raise ValueError("state exceeds the 4 MiB limit")
        tmp = self._dir / f".state-{os.getpid()}-{secrets.token_hex(4)}.tmp"
        try:
            fd = os.open(
                tmp,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                0o600,
            )
        except OSError:
            raise StateError("config_invalid", _DATA_DIR_REASON) from None
        try:
            try:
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
                os.replace(tmp, self._dir / STATE_NAME)
            except OSError:
                raise StateError("config_invalid", _DATA_DIR_REASON) from None
            try:
                dir_fd = os.open(self._dir, os.O_RDONLY | os.O_DIRECTORY)
            except OSError:
                pass
            else:
                try:
                    os.fsync(dir_fd)
                except OSError:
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
        self._clean_stale_tmps()

    def _clean_stale_tmps(self) -> None:
        """Remove our own temp files older than an hour, best effort."""
        cutoff = time.time() - 3600
        try:
            names = os.listdir(self._dir)
        except OSError:
            return
        for name in names:
            if not (name.startswith(".state-") and name.endswith(".tmp")):
                continue
            path = self._dir / name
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

    @contextlib.contextmanager
    def edit(self):
        """Lock, load, and yield the document for editing.

        Yields ``{}`` when no file is stored yet. The file is replaced
        atomically when the block ends without an error; an exception
        inside writes nothing. Re-entering from the same thread fails
        immediately: it could never acquire the lock it already holds.
        """
        if self._held_by == threading.get_ident():
            raise ValueError("state is already being edited")
        self._ensure_dir(create=True)
        fd = self._acquire()
        self._held_by = threading.get_ident()
        try:
            doc = self._read()
            if doc is None:
                doc = {}
            yield doc
            # Only a clean exit reaches the commit: an exception inside
            # the block skips it and the old file stays.
            self._commit(doc)
        finally:
            # Clear the marker first: once the lock is free, another
            # thread may take it and set its own.
            self._held_by = None
            self._release(fd)


class ReadOnlyState:
    """The state a read-only context sees: loads work, edits are refused.

    Doctor checks and the status page must never write: ``edit`` raises
    ``config_invalid`` before touching the disk, while ``load`` delegates
    to the real state (which creates nothing on reads).
    """

    held = False

    def __init__(self, inner: ModuleState, reason: str) -> None:
        self._inner = inner
        self._reason = reason

    def load(self) -> dict | None:
        return self._inner.load()

    def edit(self):
        raise StateError("config_invalid", self._reason)
