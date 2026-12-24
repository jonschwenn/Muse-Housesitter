"""Validation of the ``entity_ids`` parameter for the history command.

The parameter arrives parsed from JSON, so its members are plain JSON
types. ``validate_entity_ids`` checks the shape exactly and returns
``None`` for anything else. It never raises and never modifies its input.
"""

from __future__ import annotations

import re

_ENTITY_ID_RE = re.compile(r"[a-z][a-z0-9_]*\.[a-z0-9_]+")
_MAX_ITEMS = 20
_MAX_LENGTH = 128


def validate_entity_ids(value: object, domains: object) -> tuple[str, ...] | None:
    """Return validated entity ids as a tuple of plain ``str``, else ``None``.

    ``value`` must be a list of 1 to 20 unique entity id strings. Each item
    is at most 128 characters and must fully match
    ``[a-z][a-z0-9_]*\\.[a-z0-9_]+`` using ASCII letters and digits only:
    exactly one dot, no trimming. The part before the dot must equal one
    of ``domains``, which must be a tuple of ``str``.
    """
    try:
        if not isinstance(domains, tuple):
            return None
        allowed: set[str] = set()
        for domain in domains:
            if not isinstance(domain, str):
                return None
            # Copy to a plain str so no subclass code runs below.
            allowed.add(str.__str__(domain))
        if not isinstance(value, list):
            return None
        if not 1 <= len(value) <= _MAX_ITEMS:
            return None
        seen: set[str] = set()
        result: list[str] = []
        for item in value:
            if not isinstance(item, str):
                return None
            text = str.__str__(item)
            if len(text) > _MAX_LENGTH:
                return None
            if _ENTITY_ID_RE.fullmatch(text) is None:
                return None
            domain, _, _object_id = text.partition(".")
            if domain not in allowed:
                return None
            if text in seen:
                return None
            seen.add(text)
            result.append(text)
        return tuple(result)
    except Exception:
        return None
