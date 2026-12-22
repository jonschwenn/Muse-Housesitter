"""Pure normalisation of Home Assistant states and source config.

Implements sections 4.0, 4.1, 4.4 and 4.5 of the module spec
(docs/modules/home_assistant.md). Both functions are pure (no I/O),
never raise, never modify their input, and return fresh objects.
Untrusted upstream text is length-capped, cleaned of controls,
format and surrogate characters, and checked against the access
token (exact, case-sensitive substring) before and after cleaning,
so no field can carry the token or any part of it past the cap.
"""

from __future__ import annotations

import re
import unicodedata

from housesitter.modules.home_assistant.timestamps import normalise_timestamp

_ENTITY_ID_RE = re.compile(r"[a-z][a-z0-9_]*\.[a-z0-9_]+")
_WS_RE = re.compile(r"\s+")

_MAX_ENTITY_ID_LENGTH = 128

_NAME_CAP = 64
_STATE_CAP = 128
_UNIT_CAP = 32
_DEVICE_CLASS_CAP = 64
_STATE_CLASS_CAP = 64
_SOURCE_CAP = 64

_REMOVED_CATEGORIES = ("Cc", "Cf", "Cs")


def _plain_str(value: object) -> str | None:
    """Return ``value`` as a plain ``str`` copy, or ``None`` if not a str.

    A str subclass is fine: slicing through ``str.__getitem__`` copies
    the underlying characters, so no overridden ``__str__``, ``__len__``
    or similar method runs and the result is always a plain ``str``.
    """
    if not isinstance(value, str):
        return None
    return str.__getitem__(value, slice(None))


def _plain_token(token: object) -> str:
    """Return the token as a plain str (``""`` when unusable).

    Callers pass a non-empty str; the guards here simply keep the
    functions true to "never raise" if they are handed anything else.
    An empty token disables the substring checks (``""`` is a substring
    of every string, so checking with it would blank every field).
    """
    plain = _plain_str(token)
    return plain if plain is not None else ""


def _get(mapping: dict, key: str) -> object:
    """``mapping.get(key)`` via the base dict, bypassing subclass overrides."""
    return dict.get(mapping, key)


def _clean_text(value: object, cap: int, token: str) -> str | None:
    """Clean one untrusted text field per spec section 4.0, or ``None``.

    Non-strings become ``None``. The token is looked for in the raw
    value and again in the cleaned text; whitespace runs collapse to
    one space, Cc/Cf/Cs characters are removed, whitespace collapses
    again and the ends are stripped. The cleaned text is returned
    uncapped (the runner caps at each field's ``max_len``); an empty
    result is ``None``.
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


def _allowed_domains(domains: object) -> set[str]:
    """The configured domains as a set of plain strs (empty if unusable)."""
    allowed: set[str] = set()
    try:
        if isinstance(domains, (tuple, list)):
            for domain in domains:
                plain = _plain_str(domain)
                if plain is not None:
                    allowed.add(plain)
    except Exception:
        return set()
    return allowed


def normalise_states(
    payload: object, domains: object, token: object
) -> dict | None:
    """Normalise the body of HA's ``GET /api/states``.

    Returns ``{"entities": [...], "invalid_rows": int,
    "duplicate_rows": int}`` (in that key order), or ``None`` when
    ``payload`` is not exactly a list. Rows are kept in HA's order
    for de-duplication (the first kept row for an entity id wins),
    then entities are sorted by entity id in code-point order.
    Never raises and never modifies ``payload``.
    """
    try:
        if type(payload) is not list:
            return None
        plain_token = _plain_token(token)
        allowed = _allowed_domains(domains)
        entities: list[dict] = []
        seen: set[str] = set()
        invalid_rows = 0
        duplicate_rows = 0
        for row in payload:
            try:
                if not isinstance(row, dict):
                    invalid_rows += 1
                    continue
                entity_id = _plain_str(_get(row, "entity_id"))
                if (
                    entity_id is None
                    or len(entity_id) > _MAX_ENTITY_ID_LENGTH
                    or _ENTITY_ID_RE.fullmatch(entity_id) is None
                ):
                    invalid_rows += 1
                    continue
                if plain_token and plain_token in entity_id:
                    invalid_rows += 1
                    continue
                domain = entity_id.partition(".")[0]
                if domain not in allowed:
                    continue
                if entity_id in seen:
                    duplicate_rows += 1
                    continue
                attributes = _get(row, "attributes")
                if not isinstance(attributes, dict):
                    attributes = {}
                record = {
                    "entity_id": entity_id,
                    "name": _clean_text(
                        _get(attributes, "friendly_name"), _NAME_CAP, plain_token
                    ),
                    "state": _clean_text(_get(row, "state"), _STATE_CAP, plain_token),
                    "unit": _clean_text(
                        _get(attributes, "unit_of_measurement"),
                        _UNIT_CAP,
                        plain_token,
                    ),
                    "device_class": _clean_text(
                        _get(attributes, "device_class"),
                        _DEVICE_CLASS_CAP,
                        plain_token,
                    ),
                    "state_class": _clean_text(
                        _get(attributes, "state_class"),
                        _STATE_CLASS_CAP,
                        plain_token,
                    ),
                    "last_changed": normalise_timestamp(_get(row, "last_changed")),
                    "last_updated": normalise_timestamp(_get(row, "last_updated")),
                }
                seen.add(entity_id)
                entities.append(record)
            except Exception:
                invalid_rows += 1
        entities.sort(key=lambda record: record["entity_id"])
        return {
            "entities": entities,
            "invalid_rows": invalid_rows,
            "duplicate_rows": duplicate_rows,
        }
    except Exception:
        return None


def normalise_source(config: object, token: object) -> dict | None:
    """Normalise the body of HA's ``GET /api/config`` to the source block.

    Returns exactly ``{"ha_version": ..., "time_zone": ...}`` (in that
    key order), each cleaned like the entity text fields with a cap
    of 64, or ``None`` when ``config`` is not a dict. Everything else
    in the config (location name, coordinates, unit system, ...) is
    left out. Never raises and never modifies ``config``.
    """
    try:
        if not isinstance(config, dict):
            return None
        plain_token = _plain_token(token)
        return {
            "ha_version": _clean_text(_get(config, "version"), _SOURCE_CAP, plain_token),
            "time_zone": _clean_text(
                _get(config, "time_zone"), _SOURCE_CAP, plain_token
            ),
        }
    except Exception:
        return None
