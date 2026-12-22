"""Pure history request building and response normalisation.

Implements sections 2.3, 3 (history), 4.0, 4.2 and 4.4 of the
module spec (docs/modules/home_assistant.md). Both functions are
pure (no I/O), never raise, never modify their input, and return
fresh objects. Upstream state text is cleaned and checked against
the access token exactly as in the states normaliser.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timedelta, timezone

from housesitter.modules.home_assistant.timestamps import normalise_timestamp

_ENTITY_ID_RE = re.compile(r"[a-z][a-z0-9_]*\.[a-z0-9_]+")
_END_TIME_RE = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})Z"
)
_WS_RE = re.compile(r"\s+")

_MAX_ENTITY_ID_LENGTH = 128
_STATE_CAP = 128
_REMOVED_CATEGORIES = ("Cc", "Cf", "Cs")

_MISSING = object()


def _plain_str(value: object) -> str | None:
    """Return ``value`` as a plain ``str`` copy, or ``None`` if not a str.

    Slicing through ``str.__getitem__`` copies the underlying
    characters, so no overridden ``__str__``, ``__len__`` or
    ``__eq__`` on a subclass runs and the result is always plain.
    """
    if not isinstance(value, str):
        return None
    return str.__getitem__(value, slice(None))


def _plain_token(token: object) -> str:
    """Return the token as a plain str (``""`` when unusable)."""
    plain = _plain_str(token)
    return plain if plain is not None else ""


def _get(mapping: dict, key: str) -> object:
    """``mapping.get(key)`` via the base dict, bypassing subclass overrides."""
    return dict.get(mapping, key)


def _get_present(mapping: dict, key: str) -> object:
    """Like ``_get`` but returns the ``_MISSING`` sentinel when absent."""
    return dict.get(mapping, key, _MISSING)


def _clean_text(value: object, cap: int, token: str) -> str | None:
    """Clean one untrusted text field per spec section 4.0, or ``None``.

    Same rule as the states normaliser: non-strings become ``None``;
    the token is looked for in the raw value and again in the cleaned
    text; whitespace runs collapse to one space, Cc/Cf/Cs characters
    are removed, whitespace collapses again and the ends are stripped.
    The cleaned text is returned uncapped (the runner caps at each
    field's ``max_len``); an empty result is ``None``.
    """
    try:
        raw = _plain_str(value)
        if raw is None:
            return None
        if token and token in raw:
            return None
        collapsed = _WS_RE.sub(" ", raw)
        cleaned = "".join(
            char
            for char in collapsed
            if unicodedata.category(char) not in _REMOVED_CATEGORIES
        )
        cleaned = _WS_RE.sub(" ", cleaned).strip()
        if token and token in cleaned:
            return None
        return cleaned if cleaned else None
    except Exception:
        return None


def _format_utc(moment: datetime) -> str:
    return (
        f"{moment.year:04d}-{moment.month:02d}-{moment.day:02d}"
        f"T{moment.hour:02d}:{moment.minute:02d}:{moment.second:02d}Z"
    )


def history_request(
    entity_ids: object, hours: object, end_time: object, now: object
) -> dict | None:
    """Build the one history request path and window, or ``None``.

    ``entity_ids`` must be a non-empty tuple of exactly ``str``
    items, ``hours`` an ``int`` (not bool) from 1 through 168, and
    ``end_time`` either ``None`` (then ``now`` must be a
    timezone-aware datetime, converted to UTC and rounded down to
    the second) or a string in exact ``YYYY-MM-DDTHH:MM:SSZ`` form
    naming a real UTC time. The start is ``end - hours``; a start
    before year 1 gives ``None``. Returns exactly
    ``{"path": ..., "start_time": ..., "end_time": ...}`` in that
    key order. Never raises and never modifies its input.
    """
    try:
        if type(entity_ids) is not tuple or len(entity_ids) == 0:
            return None
        for item in entity_ids:
            if type(item) is not str:
                return None
        if type(hours) is not int or not 1 <= hours <= 168:
            return None
        if end_time is None:
            if not isinstance(now, datetime):
                return None
            if now.tzinfo is None or now.utcoffset() is None:
                return None
            end = now.astimezone(timezone.utc).replace(microsecond=0)
        else:
            text = _plain_str(end_time)
            if text is None or len(text) != 20:
                return None
            match = _END_TIME_RE.fullmatch(text)
            if match is None:
                return None
            year_s, month_s, day_s, hour_s, minute_s, second_s = match.groups()
            end = datetime(
                int(year_s),
                int(month_s),
                int(day_s),
                int(hour_s),
                int(minute_s),
                int(second_s),
                tzinfo=timezone.utc,
            )
        start = end - timedelta(hours=hours)
        end_text = _format_utc(end)
        start_text = _format_utc(start)
        path = (
            f"/api/history/period/{start_text}"
            f"?filter_entity_id={','.join(entity_ids)}"
            f"&end_time={end_text}&minimal_response&no_attributes"
        )
        return {"path": path, "start_time": start_text, "end_time": end_text}
    except Exception:
        return None


def _requested_set(requested_ids: object) -> set[str]:
    """The requested ids as a set of plain strs (empty if unusable)."""
    requested: set[str] = set()
    try:
        if isinstance(requested_ids, tuple):
            items = tuple.__getitem__(requested_ids, slice(None))
        elif isinstance(requested_ids, list):
            items = list.__getitem__(requested_ids, slice(None))
        else:
            return requested
        for item in items:
            plain = _plain_str(item)
            if plain is not None:
                requested.add(plain)
    except Exception:
        return set()
    return requested


def _instant_key(at: str) -> tuple[str, int]:
    """Sort key comparing a normalised timestamp as an instant.

    Normalised times are ``YYYY-MM-DDTHH:MM:SSZ`` with an optional
    six-digit fraction, so the 19-character base compares
    lexicographically and the fraction is a microsecond count
    (zero when absent). This orders ``...:00Z`` before
    ``...:00.500000Z``, unlike the raw text.
    """
    if len(at) > 20:
        return (at[:19], int(at[20:26]))
    return (at[:19], 0)


def normalise_history(
    payload: object, requested_ids: object, token: object
) -> dict | None:
    """Normalise the parsed JSON body of HA's history response.

    Returns ``{"samples": [...], "invalid_rows": int,
    "invalid_series": int}`` (in that key order), or ``None`` when
    ``payload`` is not exactly a list. Series are read in HA's
    order; the first row of a series names the entity. Samples are
    sorted by instant, then entity id by code point, preserving
    upstream order for exact ties. Never raises and never modifies
    ``payload``.
    """
    try:
        if type(payload) is not list:
            return None
        plain_token = _plain_token(token)
        requested = _requested_set(requested_ids)
        samples: list[dict] = []
        invalid_rows = 0
        invalid_series = 0
        used: set[str] = set()
        for series in payload:
            try:
                if not isinstance(series, list):
                    invalid_series += 1
                    continue
                series_length = list.__len__(series)
                if series_length == 0:
                    continue
                first = list.__getitem__(series, 0)
                if not isinstance(first, dict):
                    invalid_series += 1
                    continue
                series_id = _plain_str(_get(first, "entity_id"))
                if (
                    series_id is None
                    or len(series_id) > _MAX_ENTITY_ID_LENGTH
                    or _ENTITY_ID_RE.fullmatch(series_id) is None
                    or (plain_token and plain_token in series_id)
                ):
                    invalid_series += 1
                    continue
                if series_id not in requested:
                    continue
                if series_id in used:
                    invalid_series += 1
                    continue
                used.add(series_id)
                for index in range(series_length):
                    try:
                        row = list.__getitem__(series, index)
                        if not isinstance(row, dict):
                            invalid_rows += 1
                            continue
                        row_id = _get_present(row, "entity_id")
                        if row_id is not _MISSING:
                            plain_row_id = _plain_str(row_id)
                            if plain_row_id is None or plain_row_id != series_id:
                                invalid_rows += 1
                                continue
                        at = normalise_timestamp(_get(row, "last_changed"))
                        if at is None:
                            at = normalise_timestamp(_get(row, "last_updated"))
                        if at is None:
                            invalid_rows += 1
                            continue
                        samples.append(
                            {
                                "entity_id": series_id,
                                "at": at,
                                "state": _clean_text(
                                    _get(row, "state"), _STATE_CAP, plain_token
                                ),
                            }
                        )
                    except Exception:
                        invalid_rows += 1
            except Exception:
                invalid_series += 1
        samples.sort(
            key=lambda sample: (
                _instant_key(sample["at"]),
                sample["entity_id"],
            )
        )
        return {
            "samples": samples,
            "invalid_rows": invalid_rows,
            "invalid_series": invalid_series,
        }
    except Exception:
        return None
