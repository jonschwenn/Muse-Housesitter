"""Timestamp normalisation for the home_assistant module (no I/O).

Implements the ``Timestamps`` section of the module spec
(docs/modules/home_assistant.md): only strict ASCII
``YYYY-MM-DDTHH:MM:SS[.fraction]`` with ``Z`` or a ``+HH:MM`` /
``-HH:MM`` offset is accepted, converted to UTC, and rewritten as
``YYYY-MM-DDTHH:MM:SSZ`` (with exactly six fraction digits when the
input had a fraction). Anything else is unusable and returns ``None``.
This function never raises, whatever it is given.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

# [0-9] rather than \d: only ASCII digits count. fullmatch anchors both
# ends, so nothing (not even a trailing newline) may surround the value.
_TIMESTAMP_RE = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})"
    r"T([0-9]{2}):([0-9]{2}):([0-9]{2})"
    r"(?:\.([0-9]{1,9}))?"
    r"(Z|[+-][0-9]{2}:[0-9]{2})"
)

# Shortest: 19 chars of date-time plus "Z". Longest: plus ".123456789"
# and a "+HH:MM" offset. Checking length first keeps huge hostile
# strings out of the regex entirely.
_MIN_LENGTH = 20
_MAX_LENGTH = 35


def normalise_timestamp(value: object) -> str | None:
    """Return ``value`` converted to UTC, or ``None`` if unusable.

    Accepts only an ASCII string ``YYYY-MM-DDTHH:MM:SS`` with an
    optional fraction of 1 to 9 digits, then ``Z`` or an offset
    ``+HH:MM`` / ``-HH:MM`` (hours 00-23, minutes 00-59). The date and
    time must be real, and the result must stay within years 1 to
    9999. The fraction is cut to six digits, never rounded, and padded
    with zeros when shorter. Never raises.
    """
    try:
        if not isinstance(value, str):
            return None
        # Plain-str copy: a str subclass is fine as input, and slicing
        # through str.__getitem__ avoids any overridden methods.
        text = str.__getitem__(value, slice(None))
        if not (_MIN_LENGTH <= len(text) <= _MAX_LENGTH):
            return None
        match = _TIMESTAMP_RE.fullmatch(text)
        if match is None:
            return None
        year_s, month_s, day_s, hour_s, minute_s, second_s, fraction, zone = (
            match.groups()
        )
        if zone == "Z":
            offset = timedelta(0)
        else:
            offset_hours = int(zone[1:3])
            offset_minutes = int(zone[4:6])
            if offset_hours > 23 or offset_minutes > 59:
                return None
            offset = timedelta(hours=offset_hours, minutes=offset_minutes)
            if zone[0] == "-":
                offset = -offset
        # datetime rejects unreal dates/times (month 13, 30 February,
        # hour 24, second 60, year 0) and astimezone raises
        # OverflowError outside years 1..9999; both become None below.
        moment = datetime(
            int(year_s),
            int(month_s),
            int(day_s),
            int(hour_s),
            int(minute_s),
            int(second_s),
            tzinfo=timezone(offset),
        ).astimezone(timezone.utc)
        result = (
            f"{moment.year:04d}-{moment.month:02d}-{moment.day:02d}"
            f"T{moment.hour:02d}:{moment.minute:02d}:{moment.second:02d}"
        )
        if fraction is not None:
            result += "." + fraction.ljust(6, "0")[:6]
        return result + "Z"
    except Exception:
        return None
