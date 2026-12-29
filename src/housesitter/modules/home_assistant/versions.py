"""Pure shaping and saved-file checking for ``home_assistant.versions``.

Implements sections 9.2 to 9.5 of the module spec
(docs/modules/home_assistant.md). No I/O and no Context: collection
shaping maps the config and states bodies to the documented output,
and the saved check re-validates the ``data`` of a ``versions`` save.
Collection never raises (``None`` for an unusable root), the saved
check raises ``ValueError``. Neither modifies its input.
"""

from __future__ import annotations

import re

from housesitter.modules.home_assistant import states as states_helper

_ENTITY_ID_RE = re.compile(r"[a-z][a-z0-9_]*\.[a-z0-9_]+")
_MAX_ENTITY_ID_LENGTH = 128
_MAX_TEXT_LENGTH = 64

_CORE_TITLE = "Home Assistant Core"
_IN_SCOPE_DOMAINS = ("update", "device_tracker", "media_player")
_APPLE_DOMAINS = ("device_tracker", "media_player")
_APPLE_SIGNS = ("integration", "device_name")
_INTEGRATION_COMPONENTS = ("apple_tv", "icloud")

# Apple device words (spec section 9.4). The words with a space may
# also use ``-`` or ``_`` as the separator, so every spelling is listed.
_APPLE_DEVICE_WORDS = (
    "iphone",
    "ipad",
    "ipod",
    "imac",
    "macbookpro",
    "macbookair",
    "macbook",
    "homepod",
    "appletv",
    "apple tv",
    "apple-tv",
    "apple_tv",
    "apple watch",
    "apple-watch",
    "apple_watch",
)

def _get(mapping: object, key: str) -> object:
    """``mapping.get(key)`` on a dict, bypassing subclass overrides."""
    if not isinstance(mapping, dict):
        return None
    return dict.get(mapping, key)


def _clean_capped(value: object, token: str) -> str | None:
    """Clean one title/version field and cap it at 64 characters.

    Cleaning and the token check follow section 4.0 (see
    ``states._clean_text``); the cap then cuts at 64 characters and
    the ends are trimmed again. A missing, non-string, blank or
    token-bearing value becomes ``None``.
    """
    cleaned = states_helper._clean_text(value, token)
    if cleaned is None:
        return None
    capped = cleaned[:_MAX_TEXT_LENGTH].strip()
    return capped if capped else None


def _is_ascii_letter(char: str) -> bool:
    return "A" <= char <= "Z" or "a" <= char <= "z"


def _contains_word(text: str, words: tuple) -> bool:
    """True when a word occurs with no ASCII letter beside it.

    Matching ignores ASCII case only. The character on each side of
    the match must not be an ASCII letter, or be the end of the text;
    digits, ``_``, accents and symbols do not block a match.
    """
    lowered = "".join(
        chr(ord(char) + 32) if "A" <= char <= "Z" else char
        for char in text
    )
    for word in words:
        pos = lowered.find(word)
        while pos != -1:
            end = pos + len(word)
            before_ok = pos == 0 or not _is_ascii_letter(text[pos - 1])
            after_ok = end == len(text) or not _is_ascii_letter(text[end])
            if before_ok and after_ok:
                return True
            pos = lowered.find(word, pos + 1)
    return False


def _has_integration_sign(config: object) -> bool:
    """True when ``components`` lists ``apple_tv`` or ``icloud`` exactly."""
    try:
        components = _get(config, "components")
        if not isinstance(components, list):
            return False
        for item in components:
            plain = states_helper._plain_str(item)
            if plain is not None and plain in _INTEGRATION_COMPONENTS:
                return True
        return False
    except Exception:
        return False


def build_versions(config: object, payload: object, token: object) -> dict | None:
    """Shape one ``versions`` collection from config and states bodies.

    Returns ``{"versions": [...], "apple_signs": [...],
    "invalid_rows": int, "duplicate_rows": int,
    "update_entities_not_listed": int}``, or ``None`` when a root has
    the wrong type. Rows are processed in the order HA sent them
    (spec section 9.3); the version rows come back sorted by title,
    then version, by code point. Never raises, never modifies input.
    """
    try:
        if not isinstance(config, dict) or type(payload) is not list:
            return None
        plain_token = states_helper._plain_token(token)
        invalid_rows = 0
        duplicate_rows = 0
        not_listed = 0
        device_name = False
        counts: dict = {}
        seen: set = set()
        for row in payload:
            try:
                if not isinstance(row, dict):
                    invalid_rows += 1
                    continue
                entity_id = states_helper._plain_str(_get(row, "entity_id"))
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
                if domain not in _IN_SCOPE_DOMAINS:
                    continue
                if entity_id in seen:
                    duplicate_rows += 1
                    continue
                seen.add(entity_id)
                attributes = _get(row, "attributes")
                if not isinstance(attributes, dict):
                    attributes = {}
                if domain in _APPLE_DOMAINS and not device_name:
                    if _contains_word(entity_id, _APPLE_DEVICE_WORDS):
                        device_name = True
                    else:
                        # Uncapped, and None when it holds the token.
                        name = states_helper._clean_text(
                            _get(attributes, "friendly_name"), plain_token
                        )
                        device_name = name is not None and _contains_word(
                            name, _APPLE_DEVICE_WORDS
                        )
                if domain != "update":
                    continue
                title = _clean_capped(
                    _get(attributes, "title"), plain_token
                )
                if title == _CORE_TITLE:
                    continue
                version = _clean_capped(
                    _get(attributes, "installed_version"), plain_token
                )
                if title is None or version is None:
                    not_listed += 1
                    continue
                key = (title, version)
                counts[key] = counts.get(key, 0) + 1
            except Exception:
                invalid_rows += 1
        rows = [
            {"title": _CORE_TITLE,
             "version": _clean_capped(_get(config, "version"), plain_token),
             "count": 1},
        ]
        for (title, version), count in counts.items():
            rows.append(
                {"title": title, "version": version, "count": count}
            )
        rows.sort(
            key=lambda record: (record["title"], record["version"] or "")
        )
        signs = []
        if _has_integration_sign(config):
            signs.append("integration")
        if device_name:
            signs.append("device_name")
        return {
            "versions": rows,
            "apple_signs": signs,
            "invalid_rows": invalid_rows,
            "duplicate_rows": duplicate_rows,
            "update_entities_not_listed": not_listed,
        }
    except Exception:
        return None


def _damaged() -> ValueError:
    return ValueError("damaged")


def _saved_text_ok(value: object) -> bool:
    """True when cleaning a saved title/version leaves it unchanged."""
    if not isinstance(value, str) or not value or len(value) > _MAX_TEXT_LENGTH:
        return False
    return states_helper._clean_text(value, "") == value


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate_saved_data(data: object) -> dict:
    """Re-check the ``data`` of a saved ``versions`` result, or raise.

    Returns the three documented ``data`` fields with fresh rows in
    saved order. Extra keys are ignored and never returned. Any
    damage raises ``ValueError``.
    """
    try:
        if not isinstance(data, dict):
            raise _damaged()
        summary = dict.get(data, "summary")
        if not isinstance(summary, dict):
            raise _damaged()
        not_listed = dict.get(summary, "update_entities_not_listed")
        if not _is_int(not_listed) or not_listed < 0:
            raise _damaged()
        raw_rows = dict.get(data, "versions")
        if not isinstance(raw_rows, list):
            raise _damaged()
        rows: list = []
        pairs: set = set()
        core_rows = 0
        for row in raw_rows:
            if not isinstance(row, dict):
                raise _damaged()
            title = dict.get(row, "title")
            if not _saved_text_ok(title):
                raise _damaged()
            version = dict.get(row, "version")
            if version is not None and not _saved_text_ok(version):
                raise _damaged()
            count = dict.get(row, "count")
            if not _is_int(count) or count < 1:
                raise _damaged()
            if title == _CORE_TITLE:
                core_rows += 1
                if count != 1:
                    raise _damaged()
            elif version is None:
                raise _damaged()
            pair = (title, version)
            if pair in pairs:
                raise _damaged()
            pairs.add(pair)
            rows.append(
                {"title": title, "version": version, "count": count}
            )
        if core_rows != 1:
            raise _damaged()
        raw_signs = dict.get(data, "apple_signs")
        if not isinstance(raw_signs, list):
            raise _damaged()
        signs: list = []
        seen_signs: set = set()
        for sign in raw_signs:
            if not isinstance(sign, str) or sign not in _APPLE_SIGNS:
                raise _damaged()
            if sign in seen_signs:
                raise _damaged()
            seen_signs.add(sign)
            signs.append(sign)
        return {
            "versions": rows,
            "apple_signs": signs,
            "summary": {"update_entities_not_listed": not_listed},
        }
    except ValueError:
        raise
    except Exception:
        raise _damaged() from None
