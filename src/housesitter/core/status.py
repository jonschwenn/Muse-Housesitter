"""The read-only transparency page (docs/TRANSPARENCY.md).

Server-rendered HTML for ``GET``/``HEAD`` ``/`` (the overview, also at
``/status`` for old bookmarks) and ``/status/<module>/<saved id>``
(one saved result). The overview shows current problems, configured
systems, recent runs, doctor checks, and the last success per enabled
module; the detail page shows one validated saved result as indented
JSON. No JavaScript, one stylesheet (``web/status.css``), and every
value HTML-escaped.

Like the status server, this module never contacts upstream systems,
never triggers collection, and never writes: it only reads local files.
Reads take no lock and create nothing, not even the history lock file.
"""

from __future__ import annotations

import html
import json
import os
import re
import stat
import time
import unicodedata
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from housesitter import __version__, sdk
from housesitter.core import activity as _activity
from housesitter.core import build as _build
from housesitter.core import installed as _installed
from housesitter.core import runner as _runner
from housesitter.core import state as _state_mod
from housesitter.core.config import ConfigError
from housesitter.core.context import ModuleContext
from housesitter.core.envelope import sanitize_label
from housesitter.core.store import FileStore, StoreError, data_root

# Sent with the new pages, including their errors (TRANSPARENCY.md).
STATUS_CSP = (
    "default-src 'none'; style-src 'self'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'none'"
)

# One fixed plain sentence per stable error code. The page reports these
# observations without guessing causes. Mirrored in TRANSPARENCY.md.
ERROR_SENTENCES = {
    "config_invalid": "Housesitter could not use its configuration.",
    "secret_unreadable": "Housesitter could not read a secret file.",
    "upstream_auth": "The controller refused the login.",
    "upstream_unreachable": "Housesitter could not reach the controller.",
    "upstream_tls": "The secure connection to the controller failed.",
    "upstream_unexpected": "The collection failed unexpectedly.",
    "not_allowed": "Housesitter refused a request outside its allow-list.",
    "timeout": "The collection did not finish within its time limit.",
    "bad_params": "The collection was called with invalid parameters.",
    "not_found": "The requested command or saved result was not found.",
}

# Fixed problem lines (TRANSPARENCY.md, "Overview"). Module problems are
# prefixed with the module title where known.
_PROBLEM_CONFIG = "Current configuration could not be loaded."
_PROBLEM_FAILED = "The last finished collection failed."
_PROBLEM_UNFINISHED = "The last collection did not finish."
_PROBLEM_SAVED = "Saved results could not be read."
_PROBLEM_HISTORY = "Run history could not be read."
_PROBLEM_STALE = "No successful collection in the last {}."
_PROBLEM_DOCTOR_FOUND = "The last doctor check found problems."
_PROBLEM_DOCTOR_FAILED = "The last doctor check failed."
_PROBLEM_NONE = "No problems found in the checks this page makes."

_NO_HISTORY = "No history is available."
_NO_DOCTOR = "No doctor checks recorded."
_PROBLEMS_UNKNOWN = "Problems unknown"
_NO_SUCCESS = "No recorded success."
_NO_RUN_RECORD = "No run record available."
_NO_FOLLOW_UP = "No follow-up page."
_FIRST_PART = "first part returned"

_REFUSES_OTHER = "Housesitter refuses any other request."
_ONLY_ACTIONS = "Reads and sign-in/sign-out are the only permitted actions."
_PATH_CHECKS = (
    "An allow-list entry can still be refused by the HTTP client's path checks."
)

_DETAIL_COPY = (
    "This is the full saved result under your current settings. "
    "Housesitter may have returned only the first part to Muse and given "
    "it a <code>get</code> command for the rest. Housesitter records what "
    "it returned. It cannot confirm that Muse read it. The same command "
    "run by Jon in a terminal looks identical in the history."
)

_MODULE_ID_RE = re.compile(r"[a-z][a-z0-9_]*")
_STORE_ID_RE = sdk._STORE_ID_RE

# A pattern fragment matching the configured site name, as opposed to a
# literal path. Only this shape is explained; anything else is shown as
# declared.
_SITE_FRAGMENT = "[A-Za-z0-9_-]{1,64}"


def _clean_text(value: Any) -> str:
    """Single-line display text: no control, formatting, or surrogates."""
    text = value if isinstance(value, str) else str(value)
    return "".join(
        char
        for char in text
        if unicodedata.category(char) not in ("Cc", "Cf", "Cs")
    )


def _t(value: Any) -> str:
    """Escape one value for HTML text or an attribute."""
    return html.escape(_clean_text(value), quote=True)


def _strip_surrogates_and_format(value: Any) -> Any:
    """Drop surrogates and format chars in a JSON-shaped object.

    Lone surrogates would break UTF-8 encoding; format characters
    (category Cf: bidi overrides, zero-width marks) would let saved
    text change how the surrounding page renders. Control characters
    stay: the JSON encoder escapes them, so they cannot affect it.
    """
    if isinstance(value, str):
        return "".join(
            char
            for char in value
            if unicodedata.category(char) not in ("Cf", "Cs")
        )
    if isinstance(value, dict):
        return {
            key: _strip_surrogates_and_format(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_strip_surrogates_and_format(item) for item in value]
    return value


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def format_moment(moment: datetime) -> str:
    """A UTC moment as ``2026-12-21 15:00:05 UTC`` (hand-padded)."""
    moment = moment.astimezone(timezone.utc)
    return (
        f"{moment.year:04d}-{moment.month:02d}-{moment.day:02d} "
        f"{moment.hour:02d}:{moment.minute:02d}:{moment.second:02d} UTC"
    )


def format_build_time(now: datetime) -> str:
    """The overview header's build time, as in the spec's example."""
    moment = now.astimezone(timezone.utc)
    months = (
        "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep",
        "Oct", "Nov", "Dec",
    )
    return (
        f"{moment.day} {months[moment.month - 1]} {moment.year} at "
        f"{moment.hour:02d}:{moment.minute:02d} UTC"
    )


def format_age(now: datetime, moment: datetime) -> str:
    """A finished age such as ``5 minutes ago``; future reads as future."""
    delta = (now - moment).total_seconds()
    if delta < 0:
        return "in the future"
    seconds = int(delta)
    if seconds < 60:
        return _plural(seconds, "second") + " ago"
    minutes = seconds // 60
    if minutes < 60:
        return _plural(minutes, "minute") + " ago"
    hours = minutes // 60
    if hours < 48:
        text = _plural(hours, "hour")
        rest = minutes % 60
        if rest:
            text += " " + _plural(rest, "minute")
        return text + " ago"
    days = hours // 24
    text = _plural(days, "day")
    rest = hours % 24
    if rest:
        text += " " + _plural(rest, "hour")
    return text + " ago"


def format_hours(value: float) -> str:
    """A stale threshold such as ``24`` or ``0.5`` (never ``24.0``)."""
    if float(value).is_integer():
        return str(int(value))
    return f"{value:g}"


def build_stamp_line() -> str:
    """The overview header's build line, next to the build time.

    Names the installed version and the commit it came from, or
    ``commit unknown`` without a stamp. The commit is the validated
    stamp's first 12 hex digits; callers escape the line as usual.
    """
    stamp = _build.read_build()
    if stamp is None:
        commit_text = "commit unknown"
    else:
        commit_text = f"commit {stamp['commit'][:12]}"
        if stamp["dirty"]:
            commit_text += " (modified)"
    return f"Housesitter {__version__}, {commit_text}"


def _shell(title: str, body: str, *, refresh: bool = False) -> str:
    meta = (
        '\n    <meta http-equiv="refresh" content="60">' if refresh else ""
    )
    return (
        "<!doctype html>\n"
        '<html lang="en">\n'
        "  <head>\n"
        '    <meta charset="utf-8">\n'
        '    <meta name="viewport" '
        'content="width=device-width,initial-scale=1">'
        + meta
        + "\n"
        f"    <title>{title}</title>\n"
        '    <link rel="icon" href="data:,">\n'
        '    <link rel="stylesheet" href="/status.css">\n'
        "  </head>\n"
        "  <body>\n"
        f"{body}\n"
        "  </body>\n"
        "</html>\n"
    )


def _back_link() -> str:
    return '<p><a href="/">Back to Housesitter status</a></p>'


def not_found_page() -> tuple:
    """The fixed 404: constant bytes, nothing from the request."""
    body = (
        "    <h1>Not found</h1>\n"
        "    <p>There is no saved result at this address.</p>\n"
        "    " + _back_link()
    )
    return (404, _shell("Not found", body))


def unreadable_page() -> tuple:
    """The fixed error page for a present but unreadable result."""
    body = (
        "    <h1>Something went wrong</h1>\n"
        "    <p>This saved result could not be read.</p>\n"
        "    " + _back_link()
    )
    return (500, _shell("Something went wrong", body))


def config_problem_page() -> tuple:
    """The detail shell when the config cannot be loaded (still 200)."""
    body = (
        "    <h1>Saved result</h1>\n"
        f"    <p>{_t(_PROBLEM_CONFIG)} "
        f"<code>({_t('config_invalid')})</code></p>\n"
        "    " + _back_link()
    )
    return (200, _shell("Saved result", body))


def _refuse_upstream(*args: Any, **kwargs: Any) -> Any:
    """A client factory that never opens a socket: the page reads saved
    results only, so any upstream call is a wiring bug."""
    raise RuntimeError("the status page never contacts upstream systems")


class _ReadOnlyStore:
    """A store wrapper whose reads work and whose saves refuse."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def save(self, kind: str, obj: dict, label: str | None = None) -> str:
        raise StoreError("config_invalid", "the status page is read-only")

    def list(self, kind: str, offset: int = 0, limit: int = 20) -> Any:
        return self._inner.list(kind, offset=offset, limit=limit)

    def load(self, id: str) -> dict:
        return self._inner.load(id)


class _StatusContext:
    """The detail page's handler context: reads saved data only.

    Delegates identity, config, logging, clock, warnings, and store
    reads to a real context, but refuses network access, secret reads,
    and saves. Listing and loading never create directories or change
    modes; the server never writes regardless of permissions.
    """

    def __init__(self, inner: ModuleContext, store: Any, state: Any) -> None:
        self._inner = inner
        self._store = _ReadOnlyStore(store)
        self._state = _state_mod.ReadOnlyState(
            state, "the status page is read-only"
        )

    @property
    def module_id(self) -> str:
        return self._inner.module_id

    @property
    def config(self) -> Any:
        return self._inner.config

    @property
    def store(self) -> Any:
        return self._store

    @property
    def state(self) -> Any:
        return self._state

    @property
    def log(self) -> Any:
        return self._inner.log

    @property
    def deadline(self) -> float:
        return self._inner.deadline

    @property
    def warnings(self) -> list:
        return self._inner.warnings

    def now(self) -> datetime:
        return self._inner.now()

    def secret(self, name: str) -> str:
        raise RuntimeError("the status page never reads secrets")

    def installed(self) -> tuple:
        # Local files only, like the store reads above.
        return self._inner.installed()

    def http(
        self, base_url: str, *, tls: Any = None, timeout_s: float | None = None
    ) -> Any:
        raise RuntimeError("the status page never contacts upstream systems")


def _status_context(
    registry: Any, config: Any, env: Any, module_id: str, now: datetime
) -> tuple:
    """A read-only context plus store for one module's ``get`` handler."""
    registered = registry.get_module(module_id)
    instance = registered.cls()
    data_store = FileStore(
        module_id, env=env, retention=config.module(module_id).retention
    )
    module_state = _state_mod.ModuleState(module_id, env=env)
    inner = ModuleContext(
        instance,
        dict(config.module(module_id).settings),
        secrets_dir=config.secrets_dir,
        deadline_monotonic=time.monotonic() + 9,
        now=lambda: now,
        store=data_store,
        client_factory=_refuse_upstream,
        installed_reader=_installed.reader_for(
            module_id, registry, config, env
        ),
    )
    return _StatusContext(inner, data_store, module_state), instance


def _get_command(registry: Any, module_id: str) -> Any | None:
    """The module's ``get`` registration, or None when it has none."""
    try:
        return registry.get_command(f"housesitter.{module_id}.get")
    except KeyError:
        return None


class _SavedMissing(Exception):
    """The saved file is not there (404)."""


class _SavedUnreadable(Exception):
    """The saved file is there but cannot be read or validated."""


def _run_get(
    registry: Any, config: Any, env: Any, module_id: str, saved_id: str,
    now: datetime,
) -> Any:
    """Validate one saved result through the module's own ``get``.

    Applies current output validation and the identifier policy, with
    identifiers omitted under ``identifiers: none`` as ``get`` does for
    CLI output (not nulled). Raises :class:`_SavedMissing` when the file
    is gone and :class:`_SavedUnreadable` for anything else.
    """
    get_registered = _get_command(registry, module_id)
    if get_registered is None:
        raise _SavedMissing
    try:
        module_dir = data_root(env) / module_id
    except Exception:
        raise _SavedUnreadable from None
    # The store deliberately reports a missing, corrupt, or unreadable
    # file as not_found alike, so the page checks for a regular file
    # first: only a file that is really gone gets a 404.
    if not _saved_exists(module_dir, saved_id):
        raise _SavedMissing
    try:
        ctx, instance = _status_context(registry, config, env, module_id, now)
    except Exception:
        raise _SavedUnreadable from None
    try:
        handler = getattr(instance, get_registered.command.handler, None)
        if not callable(handler):
            raise _SavedUnreadable
        result = handler(ctx, {"id": saved_id})
        if not isinstance(result, sdk.Result):
            raise _SavedUnreadable
        return _runner.prepare_output(
            result,
            get_registered.command,
            identifiers=config.identifiers,
            extra_warnings=ctx.warnings,
            default_now=ctx.now(),
        )
    except (_SavedMissing, _SavedUnreadable):
        raise
    except Exception:
        # A prune between the existence check and the handler's own
        # load still 404s; anything else on a present file is a 500.
        if not _saved_exists(module_dir, saved_id):
            raise _SavedMissing from None
        raise _SavedUnreadable from None


def _saved_ids(module_dir: Any) -> list:
    """Every store-shaped saved id, newest file first (never raises)."""
    try:
        names = os.listdir(module_dir)
    except OSError:
        return []
    found = [
        name[:-5]
        for name in names
        if name.endswith(".json")
        and _STORE_ID_RE.fullmatch(name[:-5]) is not None
    ]
    # The timestamp sits two groups from the end whatever underscores
    # the kind holds; the id breaks same-second ties.
    found.sort(key=lambda stem: (stem.split("_")[-2], stem), reverse=True)
    return found


def _saved_exists(module_dir: Any, saved_id: str) -> bool:
    """True when a regular saved file is still stored (never raises)."""
    try:
        return stat.S_ISREG(
            os.lstat(os.path.join(str(module_dir), saved_id + ".json")).st_mode
        )
    except OSError:
        return False


def _scan_saves(
    registry: Any, config: Any, env: Any, module_id: str, now: datetime,
    referenced: Any = (),
) -> tuple:
    """``(total, unreadable, newest)`` without parsing every save.

    Only the newest saved file (for the unreadable problem line and
    provenance) plus files the history's runs reference (to decide
    whether each still exists or is readable) are loaded; the rest are
    only listed, so a full retention of saves costs one listing plus a
    few reads per request. ``newest`` is ``(saved id, collected_at,
    age-moment)`` for the newest file when it reads, else None. Never
    raises.
    """
    try:
        module_dir = data_root(env) / module_id
    except Exception:
        return (0, 0, None)
    ids = _saved_ids(module_dir)
    newest_id = ids[0] if ids else None
    wanted: list = [newest_id] if newest_id is not None else []
    seen = set(wanted)
    try:
        refs = list(referenced or ())
    except TypeError:
        refs = []
    for saved_id in refs:
        if not isinstance(saved_id, str) or saved_id in seen:
            continue
        seen.add(saved_id)
        wanted.append(saved_id)
    unreadable = 0
    newest: tuple | None = None
    for saved_id in wanted:
        # A referenced file that was pruned is gone, not unreadable:
        # skip it without running get.
        if not _saved_exists(module_dir, saved_id):
            continue
        try:
            prepared = _run_get(
                registry, config, env, module_id, saved_id, now
            )
        except _SavedMissing:
            # Pruned between the check and the load: just gone.
            continue
        except _SavedUnreadable:
            unreadable += 1
            continue
        except Exception:
            unreadable += 1
            continue
        collected = prepared.collected_at
        moment = _activity.parse_stamp(collected)
        if moment is None:  # pragma: no cover - prepare_output formats it
            unreadable += 1
            continue
        if saved_id == newest_id:
            newest = (saved_id, collected, moment)
    return (len(ids), unreadable, newest)


def _history_of(env: Any, module_id: str) -> tuple:
    """One module's ``(status, runs)`` history (never raises)."""
    try:
        return _activity.load(data_root(env) / module_id)
    except Exception:
        return ("unreadable", [])


def _doctor_history_of(env: Any) -> tuple:
    """The core ``(status, runs)`` doctor-check history (never raises)."""
    try:
        return _activity.load(data_root(env) / "housesitter")
    except Exception:
        return ("unreadable", [])


def _newest_finished(runs: list) -> dict | None:
    """The newest entry in file order with an outcome set, or None."""
    for entry in reversed(runs):
        if isinstance(entry, dict) and entry.get("outcome") is not None:
            return entry
    return None


def _failure_problem_entry(runs: list) -> dict | None:
    """The finished error behind the failure line, or None.

    The line shows whenever any finished error entry is later than
    the newest success either by position in the file or by
    finished_at: overlapping runs can finish out of order, and the
    clock can move back. With no success at all, any finished error
    counts. Returns the newest such failure by position, which keeps
    the old newest-finished rule whenever the two orders agree.
    """
    failures = [
        (pos, entry)
        for pos, entry in enumerate(runs)
        if isinstance(entry, dict) and entry.get("outcome") == "error"
    ]
    if not failures:
        return None
    successes = [
        (pos, entry)
        for pos, entry in enumerate(runs)
        if isinstance(entry, dict) and entry.get("outcome") == "ok"
    ]
    if not successes:
        return failures[-1][1]
    newest_success_pos = max(pos for pos, _entry in successes)
    success_times = []
    for _pos, entry in successes:
        moment = _activity.parse_stamp(entry.get("finished_at"))
        if moment is not None:
            success_times.append(moment)
    newest_success_fin = max(success_times) if success_times else None
    candidates = []
    for pos, entry in failures:
        if pos > newest_success_pos:
            candidates.append((pos, entry))
            continue
        if newest_success_fin is not None:
            finished = _activity.parse_stamp(entry.get("finished_at"))
            if finished is not None and finished > newest_success_fin:
                candidates.append((pos, entry))
    if not candidates:
        return None
    return max(candidates)[1]


def _host_port(settings: Any) -> tuple:
    """``(host, port)`` from a module's ``base_url``, or ``(None, None)``.

    The port defaults by scheme when omitted. Userinfo never shows: the
    hostname excludes it, and unparseable values show nothing.
    """
    try:
        if not isinstance(settings, dict):
            settings = dict(settings)
        base_url = settings.get("base_url")
        if not isinstance(base_url, str) or not base_url:
            return (None, None)
        parts = urlsplit(base_url)
        host = parts.hostname
        if not host:
            return (None, None)
        try:
            port = parts.port
        except ValueError:
            return (None, None)
        if port is None:
            port = 443 if parts.scheme == "https" else 80
        return (host, port)
    except Exception:
        return (None, None)


def _allow_use(entry: Any) -> str:
    """One allow-list entry's marked use: sign-in, sign-out, or a read.

    Sign-in is a POST to a login path; sign-out is a POST to a logout
    path or the classic GET logout; a ``self`` read and the Home
    Assistant backup access-check probe serve only ``doctor --check``.
    Anything else is a plain read.
    """
    try:
        method = entry.method
        pattern = entry.pattern
    except AttributeError:
        return "read"
    if method == "POST" and pattern.endswith("/login"):
        return "sign-in"
    if method == "POST" and pattern.endswith("/logout"):
        return "sign-out"
    if method == "GET" and pattern == "/logout":
        return "sign-out"
    if pattern.endswith("/self"):
        return "read (doctor --check only)"
    # The Home Assistant module's access-check probe: match this exact
    # regex-escaped pattern only (note the escaped hyphens), not backup
    # paths in general. Core must not import the module for it.
    if (
        method == "GET"
        and pattern == r"/api/backup/download/housesitter\-access\-check"
    ):
        return "read (doctor --check only)"
    if pattern == "/":
        return "read (requests to / are refused by the path checks)"
    return "read"


def _problems_for_module(
    title: str, history: tuple, scan: tuple, stale_hours: float | None,
    now: datetime,
) -> list:
    """``(prefix, line, code)`` problems for one enabled module, in the
    spec table's order. Never raises."""
    try:
        status, runs = history
        _total, unreadable, newest_save = scan
        found = []
        if status == "ok" and runs:
            failed = _failure_problem_entry(runs)
            if failed is not None:
                found.append((title, _PROBLEM_FAILED, failed.get("error_code")))
            newest = runs[-1]
            if (
                newest.get("outcome") is None
                and _activity.state_of(newest, now) == "did_not_finish"
            ):
                found.append((title, _PROBLEM_UNFINISHED, "run_unfinished"))
        if unreadable:
            found.append((title, _PROBLEM_SAVED, "saved_unreadable"))
        if status == "unreadable":
            found.append((title, _PROBLEM_HISTORY, "history_unreadable"))
        # Staleness uses the newer of the last recorded success's
        # finish and the newest readable save's observation time, so an
        # upgrade with saves but no history yet still gets a verdict.
        # An unreadable history gives no verdict at all.
        if stale_hours is not None and status != "unreadable":
            candidates = []
            if status == "ok" and runs:
                success = _activity.last_success(runs)
                if success is not None:
                    moment = _activity.parse_stamp(
                        success.get("finished_at")
                    )
                    if moment is not None:
                        candidates.append(moment)
            if newest_save is not None:
                candidates.append(newest_save[2])
            if candidates:
                moment = max(candidates)
                if moment <= now:
                    age_hours = (now - moment).total_seconds() / 3600
                    if age_hours > stale_hours:
                        unit = (
                            "hour" if stale_hours == 1 else "hours"
                        )
                        found.append((
                            title,
                            _PROBLEM_STALE.format(
                                f"{format_hours(stale_hours)} {unit}"
                            ),
                            "collection_stale",
                        ))
        return found
    except Exception:
        return []


def _doctor_problems(history: tuple) -> list:
    """``(prefix, line, code)`` problems for doctor checks. Never raises.

    Only the newest finished check counts: a failure reports the run's
    own error code, and a check that found problems reports the page's
    ``doctor_problems`` code. A missing or unreadable history, an
    unfinished newest check, and a clean newest check report nothing
    here; the Doctor checks section below still shows what it holds.
    """
    try:
        status, runs = history
        if status != "ok" or not runs:
            return []
        finished = _newest_finished(runs)
        if finished is None:
            return []
        if finished.get("outcome") == "error":
            return [("", _PROBLEM_DOCTOR_FAILED, finished.get("error_code"))]
        problems = finished.get("problems")
        if (
            isinstance(problems, int)
            and not isinstance(problems, bool)
            and problems > 0
        ):
            return [("", _PROBLEM_DOCTOR_FOUND, "doctor_problems")]
        return []
    except Exception:
        return []


def _problems_html(problems: list) -> str:
    lines = ["    <section>", "      <h2>Current problems</h2>"]
    if not problems:
        lines.append(f"      <p>{_t(_PROBLEM_NONE)}</p>")
    else:
        lines.append("      <ul>")
        for prefix, line, code in problems:
            if prefix:
                shown = f"{_t(prefix)}: {_t(line)}"
            else:
                shown = _t(line)
            lines.append(
                f"        <li>{shown} <code>({_t(code)})</code></li>"
            )
        lines.append("      </ul>")
    lines.append("    </section>")
    return "\n".join(lines)


def _systems_html(registry: Any, config: Any) -> str:
    lines = ["    <section>", "      <h2>Systems</h2>"]
    for entry in registry.modules:
        try:
            enabled = bool(config.module(entry.id).enabled)
        except Exception:
            enabled = False
        if not enabled:
            lines.append(
                f"      <h3>{_t(entry.cls.title)} "
                f"({_t(entry.id)}): disabled</h3>"
            )
            continue
        lines.append(
            f"      <h3>{_t(entry.cls.title)} "
            f"{_t(entry.cls.version)}</h3>"
        )
        try:
            settings = config.module(entry.id).settings
        except Exception:
            settings = {}
        host, port = _host_port(settings)
        if host is None:
            lines.append("      <p>No base URL configured.</p>")
        else:
            lines.append(f"      <p>{_t(host)} port {_t(port)}</p>")
        allow = list(getattr(entry.cls, "http_allow", ()))
        if allow:
            lines.append(
                '      <table>\n'
                '        <tr><th>Method</th><th>Host</th>'
                '<th>Path pattern</th><th>Use</th></tr>'
            )
            for rule in allow:
                try:
                    method = rule.method
                    pattern = rule.pattern
                    host = rule.host
                except AttributeError:
                    continue
                if host is None:
                    host_cell = "—"
                else:
                    host_cell = f"<code>{_t(host)}</code>"
                lines.append(
                    f"        <tr><td>{_t(method)}</td>"
                    f"<td>{host_cell}</td>"
                    f"<td><code>{_t(pattern)}</code></td>"
                    f"<td>{_t(_allow_use(rule))}</td></tr>"
                )
            lines.append("      </table>")
        try:
            site = dict(settings).get("site") if settings else None
        except Exception:
            site = None
        if site is not None and any(
            _SITE_FRAGMENT in getattr(rule, "pattern", "")
            for rule in allow
        ):
            lines.append(
                f"      <p>In these patterns, "
                f"<code>{_t(_SITE_FRAGMENT)}</code> matches the "
                f"configured site (currently “{_t(site)}”).</p>"
            )
        lines.append(f"      <p>{_t(_REFUSES_OTHER)}</p>")
        lines.append(f"      <p>{_t(_ONLY_ACTIONS)}</p>")
        lines.append(f"      <p>{_t(_PATH_CHECKS)}</p>")
        lines.append(
            "      <p>The page cannot verify the upstream account’s role. "
            "<code>housesitter doctor --check</code> reports what it can "
            "check about the account and says what it cannot.</p>"
        )
    lines.append("    </section>")
    return "\n".join(lines)


def _outcome_cell(run: dict) -> tuple:
    """``(outcome text, details text)`` for one history row."""
    outcome = run.get("outcome")
    if outcome == "ok":
        size = run.get("returned_bytes")
        if isinstance(size, int) and not isinstance(size, bool):
            size_text = f"{size:,} bytes"
        else:
            size_text = "unknown size"
        if run.get("truncated") is True:
            return ("OK", f"{size_text}, {_FIRST_PART}")
        return ("OK", f"{size_text}, {_NO_FOLLOW_UP}")
    if outcome == "error":
        code = run.get("error_code")
        sentence = ERROR_SENTENCES.get(code, "")
        return (f"Failed ({code})", sentence)
    # Unfinished rows are resolved by the caller, which knows now.
    return ("", "")


def _recent_runs_html(
    registry: Any, config: Any, env: Any, now: datetime,
    histories: dict,
) -> str:
    lines = ["    <section>", "      <h2>Recent runs</h2>"]
    lines.append(
        f"      <p>“{_t(_NO_FOLLOW_UP)}” means the envelope carried no "
        "follow-up page. It does not establish that the envelope "
        "contained every saved field.</p>"
    )
    for entry in registry.modules:
        try:
            enabled = bool(config.module(entry.id).enabled)
        except Exception:
            enabled = False
        if not enabled:
            continue
        lines.append(f"      <h3>{_t(entry.cls.title)}</h3>")
        status, runs = histories.get(entry.id, ("missing", []))
        if status == "missing" or not runs:
            lines.append(f"      <p>{_t(_NO_HISTORY)}</p>")
            continue
        if status == "unreadable":
            lines.append(f"      <p>{_t(_PROBLEM_HISTORY)}</p>")
            continue
        try:
            module_dir = data_root(env) / entry.id
        except Exception:
            module_dir = None
        lines.append(
            "      <table>\n"
            "        <tr><th>Started</th><th>Command</th><th>Outcome</th>"
            "<th>Return</th><th>Saved</th></tr>"
        )
        for run in reversed(runs):
            started = _activity.parse_stamp(run.get("started_at"))
            started_text = (
                format_moment(started) if started is not None else "—"
            )
            state = _activity.state_of(run, now)
            if state in ("ok", "error"):
                outcome_text, details_text = _outcome_cell(run)
            elif state == "running":
                outcome_text, details_text = ("Running", "")
            else:
                outcome_text, details_text = ("Did not finish", "")
            saved = run.get("saved")
            if not saved:
                saved_cell = ""
            elif module_dir is not None and _saved_exists(module_dir, saved):
                saved_cell = (
                    f'<a href="/status/{_t(entry.id)}/{_t(saved)}">'
                    "Saved result</a>"
                )
            else:
                saved_cell = "Saved file no longer stored."
            lines.append(
                f"        <tr><td>{_t(started_text)}</td>"
                f"<td><code>{_t(run.get('command'))}</code></td>"
                f"<td>{_t(outcome_text)}</td>"
                f"<td>{_t(details_text)}</td>"
                f"<td>{saved_cell}</td></tr>"
            )
        lines.append("      </table>")
    lines.append("    </section>")
    return "\n".join(lines)


def _doctor_outcome_cell(run: dict) -> tuple:
    """``(outcome text, details text)`` for one doctor-check row."""
    if run.get("outcome") == "ok":
        problems = run.get("problems")
        if (
            isinstance(problems, int)
            and not isinstance(problems, bool)
            and problems >= 0
        ):
            if problems == 0:
                details = "No problems"
            else:
                details = _plural(problems, "problem")
        else:
            details = _PROBLEMS_UNKNOWN
        return ("OK", details)
    if run.get("outcome") == "error":
        code = run.get("error_code")
        sentence = ERROR_SENTENCES.get(code, "")
        return (f"Failed ({code})", sentence)
    # Unfinished rows are resolved by the caller, which knows now.
    return ("", "")


def _doctor_checks_html(history: tuple, now: datetime) -> str:
    lines = ["    <section>", "      <h2>Doctor checks</h2>"]
    status, runs = history
    # Unreadable first: it carries no runs, and unlike a module history
    # (whose unreadable state also shows as a problem line) the section
    # is the only place that says so.
    if status == "unreadable":
        lines.append(f"      <p>{_t(_PROBLEM_HISTORY)}</p>")
    elif status == "missing" or not runs:
        lines.append(f"      <p>{_t(_NO_DOCTOR)}</p>")
    else:
        lines.append(
            "      <table>\n"
            "        <tr><th>Started</th><th>Outcome</th>"
            "<th>Details</th></tr>"
        )
        for run in reversed(runs):
            started = _activity.parse_stamp(run.get("started_at"))
            started_text = (
                format_moment(started) if started is not None else "—"
            )
            state = _activity.state_of(run, now)
            if state in ("ok", "error"):
                outcome_text, details_text = _doctor_outcome_cell(run)
            elif state == "running":
                outcome_text, details_text = ("Running", "")
            else:
                outcome_text, details_text = ("Did not finish", "")
            lines.append(
                f"        <tr><td>{_t(started_text)}</td>"
                f"<td>{_t(outcome_text)}</td>"
                f"<td>{_t(details_text)}</td></tr>"
            )
        lines.append("      </table>")
    lines.append("    </section>")
    return "\n".join(lines)


def _attempt_cell(run: dict | None, now: datetime) -> str:
    """One “last attempt” cell: time, age, and outcome, or no record."""
    if run is None:
        return _t(_NO_RUN_RECORD)
    started = _activity.parse_stamp(run.get("started_at"))
    if started is None:
        return _t(_NO_RUN_RECORD)
    state = _activity.state_of(run, now)
    if state == "ok":
        outcome = "OK"
    elif state == "error":
        outcome = f"Failed ({run.get('error_code')})"
    elif state == "running":
        outcome = "running"
    else:
        outcome = "did not finish"
    return (
        f"{_t(format_moment(started))}, "
        f"{_t(format_age(now, started))}, {_t(outcome)}"
    )


def _success_cell(
    success: dict | None, now: datetime, newest_save: tuple | None
) -> str:
    """One “last success” cell, with the legacy-save fallback.

    The success time is when the run finished; a success always has a
    finished stamp, falling back to its start only defensively.
    """
    if success is not None:
        moment = _activity.parse_stamp(
            success.get("finished_at") or success.get("started_at")
        )
        if moment is not None:
            return (
                f"{_t(format_moment(moment))}, "
                f"{_t(format_age(now, moment))}"
            )
    if newest_save is None:
        return _t(_NO_SUCCESS)
    saved_id, collected, moment = newest_save
    return (
        f"{_t(_NO_SUCCESS)} Newest readable save "
        f"<code>{_t(saved_id)}</code>, observed "
        f"{_t(format_moment(moment))} "
        f"({_t(format_age(now, moment))})."
    )


def _last_success_html(
    registry: Any, config: Any, now: datetime, histories: dict,
    scans: dict,
) -> str:
    lines = ["    <section>", "      <h2>Last success</h2>"]
    for entry in registry.modules:
        try:
            enabled = bool(config.module(entry.id).enabled)
        except Exception:
            enabled = False
        if not enabled:
            continue
        lines.append(f"      <h3>{_t(entry.cls.title)}</h3>")
        status, runs = histories.get(entry.id, ("missing", []))
        if status != "ok" or not runs:
            attempt: dict | None = None
            success = None
            finished = None
        else:
            attempt = runs[-1]
            success = _activity.last_success(runs)
            finished = _newest_finished(runs)
        _total, _unreadable, newest = scans.get(entry.id, (0, 0, None))
        lines.append(
            "      <table>\n"
            "        <tr><th>Last attempt</th><th>Last success</th></tr>\n"
            f"        <tr><td>{_attempt_cell(attempt, now)}</td>"
            f"<td>{_success_cell(success, now, newest)}</td></tr>\n"
            "      </table>"
        )
        if (
            attempt is not None
            and _activity.state_of(attempt, now) == "running"
            and finished is not None
        ):
            moment = _activity.parse_stamp(
                finished.get("finished_at") or finished.get("started_at")
            )
            if moment is not None:
                if finished.get("outcome") == "ok":
                    outcome = "OK"
                else:
                    outcome = f"Failed ({finished.get('error_code')})"
                lines.append(
                    f"      <p>Newest finished: "
                    f"{_t(format_moment(moment))}, "
                    f"{_t(format_age(now, moment))}, {_t(outcome)}.</p>"
                )
    lines.append("    </section>")
    return "\n".join(lines)


def _house_label(config: Any) -> str | None:
    """The owner-chosen house label for the overview heading, if set.

    Read per request like the other page settings. Owner-chosen but
    still untrusted text: sanitised (controls stripped, whitespace
    collapsed) and capped by config validation at 64 characters. Empty
    after sanitising reads as unset. Never raises.
    """
    try:
        raw = config.dashboard.house_label
    except Exception:
        return None
    try:
        label = sanitize_label(raw)
    except Exception:
        return None
    return label or None


def build_overview(
    registry: Any, config: Any, env: Any, now: datetime
) -> str:
    """The ``/`` overview page (also served at ``/status``).

    ``config`` is the validated config or the :class:`ConfigError` the
    per-request load raised; a config failure still renders a 200 page
    that shows the config problem.
    """
    if isinstance(config, ConfigError):
        body = (
            "    <h1>Housesitter status</h1>\n"
            f"    <p>Built {_t(format_build_time(now))}</p>\n"
            f"    <p>{_t(build_stamp_line())}</p>\n"
            + _problems_html([("", _PROBLEM_CONFIG, "config_invalid")])
            + "\n"
            "    <section>\n"
            "      <h2>Systems</h2>\n"
            "      <p>Unavailable while the configuration cannot be "
            "loaded.</p>\n"
            "    </section>\n"
            "    <section>\n"
            "      <h2>Recent runs</h2>\n"
            "      <p>Unavailable while the configuration cannot be "
            "loaded.</p>\n"
            "    </section>\n"
            "    <section>\n"
            "      <h2>Doctor checks</h2>\n"
            "      <p>Unavailable while the configuration cannot be "
            "loaded.</p>\n"
            "    </section>\n"
            "    <section>\n"
            "      <h2>Last success</h2>\n"
            "      <p>Unavailable while the configuration cannot be "
            "loaded.</p>\n"
            "    </section>"
        )
        return _shell("Housesitter status", body, refresh=True)
    histories: dict = {}
    scans: dict = {}
    problems: list = []
    try:
        stale_hours = config.dashboard.stale_after_hours
    except Exception:
        stale_hours = None
    for entry in registry.modules:
        try:
            enabled = bool(config.module(entry.id).enabled)
        except Exception:
            enabled = False
        if not enabled:
            continue
        history = _history_of(env, entry.id)
        histories[entry.id] = history
        _hist_status, hist_runs = history
        referenced = [
            run.get("saved")
            for run in hist_runs
            if isinstance(run, dict) and run.get("saved")
        ]
        scan = _scan_saves(
            registry, config, env, entry.id, now, referenced
        )
        scans[entry.id] = scan
        problems.extend(_problems_for_module(
            entry.cls.title, history, scan, stale_hours, now
        ))
    try:
        doctor_history = _doctor_history_of(env)
    except Exception:
        doctor_history = ("unreadable", [])
    problems.extend(_doctor_problems(doctor_history))
    label = _house_label(config)
    heading = (
        "Housesitter status"
        if label is None
        else f"Housesitter status: {label}"
    )
    title = _t(heading)
    body = (
        f"    <h1>{title}</h1>\n"
        f"    <p>Built {_t(format_build_time(now))}</p>\n"
        f"    <p>{_t(build_stamp_line())}</p>\n"
        + _problems_html(problems)
        + "\n"
        + _systems_html(registry, config)
        + "\n"
        + _recent_runs_html(registry, config, env, now, histories)
        + "\n"
        + _doctor_checks_html(doctor_history, now)
        + "\n"
        + _last_success_html(registry, config, now, histories, scans)
    )
    return _shell(title, body, refresh=True)


def build_result(
    registry: Any, config: Any, env: Any, module_id: str, saved_id: str,
    now: datetime,
) -> tuple:
    """The ``/status/<module>/<saved id>`` detail page.

    Both segments are validated before any file access; unknown
    modules, disabled modules, modules without ``get``, and missing or
    pruned files get the fixed 404, while a present but unreadable file
    gets the fixed error page. ``config`` may be a :class:`ConfigError`,
    which still renders a 200 page showing the config problem.
    """
    if isinstance(config, ConfigError):
        return config_problem_page()
    if (
        not isinstance(module_id, str)
        or _MODULE_ID_RE.fullmatch(module_id) is None
        or not isinstance(saved_id, str)
        or _STORE_ID_RE.fullmatch(saved_id) is None
    ):
        return not_found_page()
    try:
        registered = registry.get_module(module_id)
    except KeyError:
        return not_found_page()
    except Exception:
        return not_found_page()
    try:
        enabled = bool(config.module(module_id).enabled)
    except Exception:
        enabled = False
    if not enabled or _get_command(registry, module_id) is None:
        return not_found_page()
    try:
        prepared = _run_get(
            registry, config, env, module_id, saved_id, now
        )
    except _SavedMissing:
        return not_found_page()
    except Exception:
        return unreadable_page()
    shown = {
        "collected_at": prepared.collected_at,
        "label": prepared.label,
        "source": prepared.source,
        "data": prepared.data,
        "warnings": prepared.warnings,
    }
    try:
        text = json.dumps(
            _strip_surrogates_and_format(shown),
            indent=2,
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError):
        return unreadable_page()
    body = (
        "    <h1>Saved result</h1>\n"
        f"    <p>{_t(registered.cls.title)} "
        f"<code>{_t(saved_id)}</code></p>\n"
        f"    <pre>{html.escape(text, quote=True)}</pre>\n"
        f"    <p>{_DETAIL_COPY}</p>\n"
        "    " + _back_link()
    )
    return (200, _shell(f"Saved result {_t(saved_id)}", body))


def is_status_path(path: str) -> bool:
    """True for ``/status`` and anything under ``/status/``."""
    return path == "/status" or path.startswith("/status/")


def render(
    registry: Any, config: Any, env: Any, path: str, now: datetime
) -> tuple:
    """Render one status route: ``(code, html)``. Never raises."""
    try:
        if path == "/" or path == "/status":
            return (200, build_overview(registry, config, env, now))
        if not path.startswith("/status/"):
            return not_found_page()
        if "%" in path or "\\" in path or "\x00" in path or ".." in path:
            return not_found_page()
        parts = path.split("/")
        if len(parts) != 4 or not parts[2] or not parts[3]:
            return not_found_page()
        _head, _status, module_id, saved_id = parts
        return build_result(
            registry, config, env, module_id, saved_id, now
        )
    except Exception:
        return unreadable_page()
