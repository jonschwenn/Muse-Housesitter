"""Parsing for the Home Assistant module's ``domains`` setting."""

from __future__ import annotations

_MAX_PARTS = 32
_MAX_NAME_LENGTH = 64


def _is_valid_name(name: str) -> bool:
    if not name:
        return False
    if not "a" <= name[0] <= "z":
        return False
    for char in name[1:]:
        if not ("a" <= char <= "z" or "0" <= char <= "9" or char == "_"):
            return False
    return True


def parse_domains(value: object) -> tuple[str, ...] | None:
    """Return the domain names in ``value``, or ``None`` if it is invalid.

    ``value`` must be one string of comma-separated names. Spaces and tabs
    around each name are ignored; no other whitespace is. Each name must be
    1 to 64 characters: a lower-case ASCII letter followed by lower-case
    ASCII letters, digits, or underscores. At most 32 distinct names are
    accepted. This function never raises.
    """
    try:
        if not isinstance(value, str):
            return None
        # Reject an excess of parts before splitting, so a huge string
        # with many commas costs one linear scan rather than a huge list.
        if value.count(",") >= _MAX_PARTS:
            return None
        raw_parts = value.split(",")
        if len(raw_parts) > _MAX_PARTS:
            return None
        names: list[str] = []
        seen: set[str] = set()
        for raw_part in raw_parts:
            part = raw_part.strip(" \t")
            if not isinstance(part, str):
                return None
            if type(part) is not str:
                part = str(part)
                if type(part) is not str:
                    return None
            if not 1 <= len(part) <= _MAX_NAME_LENGTH:
                return None
            if not _is_valid_name(part):
                return None
            if part in seen:
                return None
            seen.add(part)
            names.append(part)
        return tuple(names)
    except Exception:
        return None
