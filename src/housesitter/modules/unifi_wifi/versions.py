"""Pure shaping and saved-file checking for ``unifi_wifi.versions``.

No I/O and no Context: collection shaping maps the three stat replies
to the documented ``versions`` output (spec section 8), and the saved
check re-validates a ``versions`` save exactly as collection produces
it. Any damage in a saved file raises ``ValueError`` carrying
``DAMAGED_RESULT``; the command wiring turns that into the fixed
``upstream_unexpected`` error.
"""

from __future__ import annotations

import unicodedata
from datetime import datetime, timezone
from typing import Any

from housesitter.modules.unifi_wifi import normalise

#: Fixed reason for a saved versions result that fails re-validation.
DAMAGED_RESULT = "That saved result is damaged."

_TITLES = ("UniFi Network", "UniFi OS", "UniFi device")
_APPLE_SIGNS = ("manufacturer", "device_name")

# Apple device words (spec section 8.4). The last two words contain a
# space in the spec; the separator may also be ``-`` or ``_``, so every
# separator spelling is listed here.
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


def _strict(value: Any) -> Any:
    """A model/version word in the section 4.0 pattern, else None.

    The value is never trimmed, converted, or repaired: anything that
    does not match the pattern exactly becomes None at collection.
    """
    return normalise._strict_word(value, normalise._MODEL_RE)


def _first_sysinfo(sysinfo: Any) -> dict:
    """The first sysinfo record when it is an object, else {}."""
    if isinstance(sysinfo, list) and sysinfo and isinstance(sysinfo[0], dict):
        return sysinfo[0]
    return {}


def _clean_for_match(text: str) -> str:
    """Text with Unicode control (Cc) and formatting (Cf) removed."""
    return "".join(
        char
        for char in text
        if unicodedata.category(char) not in ("Cc", "Cf")
    )


def _is_ascii_letter(char: str) -> bool:
    return "A" <= char <= "Z" or "a" <= char <= "z"


def _contains_word(cleaned: str, words: Any) -> bool:
    """True when a word occurs with no ASCII letter beside it.

    Matching ignores ASCII case only. The character on each side of
    the match (in the cleaned text) must not be an ASCII letter, or
    be the end of the text; digits, ``_``, accents, and symbols do
    not block a match.
    """
    lowered = "".join(
        chr(ord(char) + 32) if "A" <= char <= "Z" else char
        for char in cleaned
    )
    for word in words:
        pos = lowered.find(word)
        while pos != -1:
            end = pos + len(word)
            before_ok = pos == 0 or not _is_ascii_letter(cleaned[pos - 1])
            after_ok = end == len(cleaned) or not _is_ascii_letter(
                cleaned[end]
            )
            if before_ok and after_ok:
                return True
            pos = lowered.find(word, pos + 1)
    return False


def _apple_signs(stations: Any) -> list:
    """Apple signs in every sta object record (spec section 8.4)."""
    manufacturer = False
    device_name = False
    if isinstance(stations, list):
        for record in stations:
            if not isinstance(record, dict):
                continue
            if record.get("is_guest") is True:
                continue
            if not manufacturer:
                oui = record.get("oui")
                if isinstance(oui, str) and _contains_word(
                    _clean_for_match(oui), ("apple",)
                ):
                    manufacturer = True
            if not device_name:
                for field_name in ("name", "hostname"):
                    value = record.get(field_name)
                    if isinstance(value, str) and _contains_word(
                        _clean_for_match(value), _APPLE_DEVICE_WORDS
                    ):
                        device_name = True
                        break
            if manufacturer and device_name:
                break
    signs = []
    if manufacturer:
        signs.append("manufacturer")
    if device_name:
        signs.append("device_name")
    return signs


def build_versions(sysinfo: Any, devices: Any, stations: Any, flavor: Any):
    """``(data, warnings, controller_version)`` for one collection.

    ``data`` carries the version rows (Network first, UniFi OS second
    for the ``unifi_os`` flavour, then devices by model and version
    with nulls last) and the Apple signs. Unreadable device records,
    records without a valid MAC, and repeated MACs are skipped with
    one counted warning.
    """
    first = _first_sysinfo(sysinfo)
    network_version = _strict(first.get("version"))
    rows = [
        {
            "title": "UniFi Network",
            "model": None,
            "version": network_version,
            "count": 1,
        }
    ]
    if flavor == "unifi_os":
        rows.append(
            {
                "title": "UniFi OS",
                "model": _strict(first.get("ubnt_device_type")),
                "version": _strict(first.get("console_display_version")),
                "count": 1,
            }
        )
    counts: dict = {}
    seen_macs: set = set()
    skipped = 0
    if isinstance(devices, list):
        for record in devices:
            if not isinstance(record, dict):
                skipped += 1
                continue
            mac = normalise._normalise_mac(record.get("mac"))
            if mac is None or mac in seen_macs:
                skipped += 1
                continue
            seen_macs.add(mac)
            key = (
                _strict(record.get("model")),
                _strict(record.get("version")),
            )
            counts[key] = counts.get(key, 0) + 1
    for (model, version), count in sorted(
        counts.items(),
        key=lambda item: (
            item[0][0] is None,
            item[0][0] or "",
            item[0][1] is None,
            item[0][1] or "",
        ),
    ):
        rows.append(
            {
                "title": "UniFi device",
                "model": model,
                "version": version,
                "count": count,
            }
        )
    warnings = []
    if skipped:
        warnings.append(normalise._device_skipped_warning(skipped))
    data = {"versions": rows, "apple_signs": _apple_signs(stations)}
    return data, warnings, network_version


def _damaged() -> ValueError:
    return ValueError(DAMAGED_RESULT)


def _parse_collected_at(value: Any) -> Any:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc)


def _validate_source(saved: Any) -> dict:
    """The cleaned source, with an invalid controller_version refused.

    ``normalise.revalidate_source`` nulls a bad controller_version for
    snapshots; a versions save must instead hold what collection
    produces (null or a pattern word), so anything else is damage.
    """
    try:
        source = normalise.revalidate_source(saved.get("source"))
    except ValueError:
        raise _damaged() from None
    raw = saved.get("source")
    if isinstance(raw, dict) and "controller_version" in raw:
        value = raw["controller_version"]
        if value is not None and _strict(value) is None:
            raise _damaged()
    return source


def _validate_rows(rows: Any, source: dict) -> list:
    """Cleaned version rows in saved order, or damage."""
    if not isinstance(rows, list):
        raise _damaged()
    network = 0
    os_rows = 0
    device_keys: set = set()
    clean = []
    for row in rows:
        if not isinstance(row, dict):
            raise _damaged()
        if not {"title", "model", "version", "count"} <= set(row):
            raise _damaged()
        title = row["title"]
        model = row["model"]
        version = row["version"]
        count = row["count"]
        if title not in _TITLES:
            raise _damaged()
        for value in (model, version):
            if value is not None and _strict(value) is None:
                raise _damaged()
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise _damaged()
        if title == "UniFi Network":
            network += 1
            if model is not None or count != 1:
                raise _damaged()
            if version != source["controller_version"]:
                raise _damaged()
        elif title == "UniFi OS":
            os_rows += 1
            if count != 1:
                raise _damaged()
        else:
            key = (model, version)
            if key in device_keys:
                raise _damaged()
            device_keys.add(key)
        clean.append(
            {
                "title": title,
                "model": model,
                "version": version,
                "count": count,
            }
        )
    if network != 1:
        raise _damaged()
    if source["flavor"] == "unifi_os":
        if os_rows != 1:
            raise _damaged()
    elif os_rows:
        raise _damaged()
    return clean


def _validate_apple_signs(signs: Any) -> list:
    if not isinstance(signs, list):
        raise _damaged()
    seen: set = set()
    for sign in signs:
        if not isinstance(sign, str) or sign not in _APPLE_SIGNS:
            raise _damaged()
        if sign in seen:
            raise _damaged()
        seen.add(sign)
    return list(signs)


def validate_saved_versions(saved: Any) -> dict:
    """Re-check a saved versions result whole, or raise damage.

    Returns the cleaned ``data``, ``source``, restated ``warnings``,
    ``label``, and ``collected_at``. Extra keys anywhere are ignored
    and never returned; rows stay in saved order.
    """
    if not isinstance(saved, dict):
        raise _damaged()
    data = saved.get("data")
    if not isinstance(data, dict):
        raise _damaged()
    if "versions" not in data or "apple_signs" not in data:
        raise _damaged()
    source = _validate_source(saved)
    collected_at = _parse_collected_at(saved.get("collected_at"))
    if collected_at is None:
        raise _damaged()
    label = saved.get("label")
    if label is not None and not isinstance(label, str):
        raise _damaged()
    try:
        warnings, _ssid_omitted, _no_ap_omitted = (
            normalise.restated_warnings(saved)
        )
    except ValueError:
        raise _damaged() from None
    clean_data = {
        "versions": _validate_rows(data.get("versions"), source),
        "apple_signs": _validate_apple_signs(data.get("apple_signs")),
    }
    return {
        "data": clean_data,
        "source": source,
        "warnings": warnings,
        "label": label,
        "collected_at": collected_at,
    }
