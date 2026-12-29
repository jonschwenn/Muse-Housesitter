"""Read other modules' installed versions for one handler (core-internal).

A module with the ``reads_installed`` opt-in may call ``ctx.installed()``
to learn what versions other enabled modules reported. Core reads the
newest ``versions`` save of each other enabled module that has a
``versions`` command, copies four row fields (``title``, ``model``,
``version``, ``count``) and nothing else, cleans the text as for
untrusted fields, and hands over frozen dataclasses. Modules still never
import or call each other: this reads local files only, never runs a
command or contacts a system.

Anything unexpected about a save — a missing file, damage, a hostile
shape — becomes a ``problem`` entry (``missing`` or ``unreadable``),
never partial rows.
"""

from __future__ import annotations

from typing import Any

from housesitter import sdk
from housesitter.core import activity as _activity
from housesitter.core import envelope as _envelope
from housesitter.core.store import FileStore

# At most this many rows; more makes the save unreadable.
MAX_ROWS = 500


class _Unreadable(Exception):
    """The newest save is damaged or hostile: report, don't return it."""


def _clean_text(value: Any) -> str:
    """Clean one title/model/version string as for untrusted fields."""
    return _envelope.sanitize_text(value, 64)


def _clean_row(row: Any) -> sdk.InstalledVersion:
    """One cleaned row, or :class:`_Unreadable`.

    ``title`` and ``count`` are required; ``version`` may be null but
    must be present; ``model`` may be missing (older saves have no
    model) and then reads as null. Extra keys are ignored and never
    returned, so identifiers smuggled into them stay out.
    """
    if not isinstance(row, dict):
        raise _Unreadable
    try:
        title = row["title"]
    except KeyError:
        raise _Unreadable from None
    if not isinstance(title, str):
        raise _Unreadable
    model: Any = row.get("model")
    if model is not None and not isinstance(model, str):
        raise _Unreadable
    try:
        version = row["version"]
    except KeyError:
        raise _Unreadable from None
    if version is not None and not isinstance(version, str):
        raise _Unreadable
    try:
        count = row["count"]
    except KeyError:
        raise _Unreadable from None
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise _Unreadable
    return sdk.InstalledVersion(
        title=_clean_text(title),
        model=_clean_text(model) if model is not None else None,
        version=_clean_text(version) if version is not None else None,
        count=count,
    )


def _read_one(module_id: str, env: Any) -> sdk.InstalledVersions:
    """One module's newest ``versions`` save, or its problem entry."""
    store = FileStore(module_id, env=env)
    try:
        page = store.list("versions", limit=1)
    except Exception:
        # An unsafe directory reads as unreadable, like a damaged file:
        # the reading module gets a problem entry either way.
        return sdk.InstalledVersions(module_id, None, (), "unreadable")
    if page.total == 0 or not page.items:
        return sdk.InstalledVersions(module_id, None, (), "missing")
    try:
        saved = store.load(page.items[0].id)
    except Exception:
        # Damaged, symlinked, or unreadable: no fallback to an older
        # save. RecursionError from hostile nesting lands here too.
        return sdk.InstalledVersions(module_id, None, (), "unreadable")
    try:
        if not isinstance(saved, dict):
            raise _Unreadable
        data = saved.get("data")
        if not isinstance(data, dict):
            raise _Unreadable
        rows = data.get("versions")
        if not isinstance(rows, list) or len(rows) > MAX_ROWS:
            raise _Unreadable
        # The runner always stamps its saves; without a real stamp the
        # save is damaged (staleness could not be told from it).
        collected_at = _activity.parse_stamp(saved.get("collected_at"))
        if collected_at is None:
            raise _Unreadable
        cleaned = [_clean_row(row) for row in rows]
    except _Unreadable:
        return sdk.InstalledVersions(module_id, None, (), "unreadable")
    except (RecursionError, ValueError):
        return sdk.InstalledVersions(module_id, None, (), "unreadable")
    return sdk.InstalledVersions(module_id, collected_at, tuple(cleaned), None)


def read_installed(
    module_id: str, registry: Any, config: Any, env: Any
) -> tuple:
    """One ``InstalledVersions`` per other enabled ``versions`` module.

    Ordered by module id, as the registry holds them. Reads local files
    only. A damaged save becomes a ``problem`` entry; a wiring failure
    raises, because an empty answer would look like nothing is enabled.
    """
    return tuple(
        _read_one(entry.id, env)
        for entry in registry.modules
        if entry.id != module_id
        and config.module(entry.id).enabled
        and any(command.name == "versions" for command in entry.cls.commands)
    )


def reader_for(
    module_id: str, registry: Any, config: Any, env: Any
):
    """A zero-argument reader closing over this run's wiring."""

    def read() -> tuple:
        return read_installed(module_id, registry, config, env)

    return read
