"""Tests for home_assistant.timestamps.normalise_timestamp.

Pins the ``Timestamps`` section of docs/modules/home_assistant.md
field by field: valid conversions (including day, month and year
boundaries), every rejection rule, and hostile inputs. The module
under test is loaded by file path because its directory is
deliberately not a package (no __init__.py).
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
MODULE_PATH = ROOT / "src" / "housesitter" / "modules" / "home_assistant" / "timestamps.py"

_spec = importlib.util.spec_from_file_location("home_assistant_timestamps", MODULE_PATH)
timestamps = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(timestamps)
normalise_timestamp = timestamps.normalise_timestamp


VALID_CASES = [
    # Already UTC, no fraction: unchanged apart from the rewrite.
    ("2026-01-15T12:30:45Z", "2026-01-15T12:30:45Z"),
    ("2026-01-15T00:00:00Z", "2026-01-15T00:00:00Z"),
    ("2026-01-15T23:59:59Z", "2026-01-15T23:59:59Z"),
    # Zero offsets, either sign, are UTC.
    ("2026-01-15T12:30:45+00:00", "2026-01-15T12:30:45Z"),
    ("2026-01-15T12:30:45-00:00", "2026-01-15T12:30:45Z"),
    # Plain offset conversion, both directions.
    ("2026-01-15T12:00:00+05:30", "2026-01-15T06:30:00Z"),
    ("2026-01-15T12:00:00-05:00", "2026-01-15T17:00:00Z"),
    ("2026-01-15T12:00:00+14:00", "2026-01-14T22:00:00Z"),
    ("2026-01-15T12:00:00-12:00", "2026-01-16T00:00:00Z"),
    # Largest real offsets.
    ("2026-01-15T00:00:00+23:59", "2026-01-14T00:01:00Z"),
    ("2026-01-15T00:00:00-23:59", "2026-01-15T23:59:00Z"),
    ("2026-01-15T00:00:00+00:01", "2026-01-14T23:59:00Z"),
    ("2026-01-15T00:00:00-00:01", "2026-01-15T00:01:00Z"),
    # Day boundaries, both directions.
    ("2026-01-15T01:00:00+05:00", "2026-01-14T20:00:00Z"),
    ("2026-01-15T23:00:00-05:00", "2026-01-16T04:00:00Z"),
    # Month boundaries, both directions.
    ("2026-01-31T23:30:00-01:00", "2026-02-01T00:30:00Z"),
    ("2026-05-01T00:30:00+01:00", "2026-04-30T23:30:00Z"),
    ("2026-03-31T23:59:00-00:01", "2026-04-01T00:00:00Z"),
    # Year boundaries, both directions.
    ("2026-01-01T00:30:00+01:00", "2025-12-31T23:30:00Z"),
    ("2025-12-31T23:30:00-01:00", "2026-01-01T00:30:00Z"),
    # Leap days: 2024 and 2000 are leap years (2000 divisible by 400).
    ("2024-02-29T12:00:00Z", "2024-02-29T12:00:00Z"),
    ("2000-02-29T12:00:00Z", "2000-02-29T12:00:00Z"),
    ("2024-03-01T00:30:00+01:00", "2024-02-29T23:30:00Z"),
    ("2000-02-28T23:30:00-01:00", "2000-02-29T00:30:00Z"),
    # Non-leap February ends on the 28th.
    ("2023-03-01T00:30:00+01:00", "2023-02-28T23:30:00Z"),
    ("2023-02-28T23:30:00-01:00", "2023-03-01T00:30:00Z"),
    # Ends of the representable range, staying inside it.
    ("0001-01-01T00:00:00Z", "0001-01-01T00:00:00Z"),
    ("0001-01-01T01:00:00+01:00", "0001-01-01T00:00:00Z"),
    ("9999-12-31T23:59:59Z", "9999-12-31T23:59:59Z"),
    ("9999-12-31T22:59:59-01:00", "9999-12-31T23:59:59Z"),
    # Fractions: padded to six digits, never rounded.
    ("2026-01-15T12:30:45.1Z", "2026-01-15T12:30:45.100000Z"),
    ("2026-01-15T12:30:45.12Z", "2026-01-15T12:30:45.120000Z"),
    ("2026-01-15T12:30:45.123Z", "2026-01-15T12:30:45.123000Z"),
    ("2026-01-15T12:30:45.12345Z", "2026-01-15T12:30:45.123450Z"),
    ("2026-01-15T12:30:45.123456Z", "2026-01-15T12:30:45.123456Z"),
    ("2026-01-15T12:30:45.1234567Z", "2026-01-15T12:30:45.123456Z"),
    ("2026-01-15T12:30:45.123456789Z", "2026-01-15T12:30:45.123456Z"),
    ("2026-01-15T12:30:45.9999999Z", "2026-01-15T12:30:45.999999Z"),
    ("2026-01-15T12:30:45.999999999Z", "2026-01-15T12:30:45.999999Z"),
    # A fraction of all zeros still yields six zero digits.
    ("2026-01-15T12:30:45.0Z", "2026-01-15T12:30:45.000000Z"),
    ("2026-01-15T12:30:45.000000000Z", "2026-01-15T12:30:45.000000Z"),
    ("2026-01-15T12:30:45.0000001Z", "2026-01-15T12:30:45.000000Z"),
    # Fractions survive offset conversion (and boundary crossings).
    ("2026-06-15T12:00:00.123456789+05:30", "2026-06-15T06:30:00.123456Z"),
    ("2026-01-01T00:30:00.5+01:00", "2025-12-31T23:30:00.500000Z"),
    ("9999-12-31T23:59:59.999999999Z", "9999-12-31T23:59:59.999999Z"),
]


@pytest.mark.parametrize("value,expected", VALID_CASES)
def test_valid_timestamps_convert_to_utc(value, expected):
    result = normalise_timestamp(value)
    assert result == expected
    assert type(result) is str


INVALID_CASES = [
    "",
    "2026-01-15",
    "12:30:45Z",
    "2026-01-15T12:30:45",  # no zone at all
    "2026-01-15 12:30:45Z",  # space instead of T
    "2026-01-15t12:30:45Z",  # lowercase t
    "2026-01-15T12:30:45z",  # lowercase z
    "2026-01-15T12:30:45+05:00Z",  # zone given twice
    "2026-01-15T12:30:45ZZ",
    "2026-01-15T12:30:45+0500",  # offset colon missing
    "2026-01-15T12:30:45+05",  # offset minutes missing
    "2026-01-15T12:30:45+5:00",  # offset hour one digit
    "2026-01-15T12:30:45+05:0",  # offset minute one digit
    "2026-01-15T12:30:45+005:00",  # offset hour three digits
    "2026-01-15T12:30:45+05:00:00",  # offset seconds not allowed
    "2026-01-15T12:30:45UTC",
    "2026-01-15T12:30:45GMT",
    "2026/01/15T12:30:45Z",
    "2026-01-15T12-30-45Z",
    "2026-1-15T12:30:45Z",  # month one digit
    "2026-01-5T12:30:45Z",  # day one digit
    "26-01-15T12:30:45Z",  # two-digit year
    "02026-01-15T12:30:45Z",  # five-digit year
    "+2026-01-15T12:30:45Z",
    "2026-01-15T1:30:45Z",  # hour one digit
    "2026-01-15T12:3:45Z",  # minute one digit
    "2026-01-15T12:30:5Z",  # second one digit
    "2026-01-15T12:30Z",  # seconds missing
    "2026-01-15T12:30:45.Z",  # dot with no fraction digits
    "2026-01-15T12:30:45.+05:00",
    "2026-01-15T12:30:45.1234567890Z",  # ten fraction digits
    "2026-01-15T12:30:45,123Z",  # comma fraction separator
    "2026-01-15T12:30:45.12aZ",
    "2026-01-15T12:30:45.1.2Z",
    "2026-01-15T12:30:45Z.123",  # fraction after the zone
    # Unreal dates and times.
    "2026-00-15T12:30:45Z",  # month 00
    "2026-13-15T12:30:45Z",  # month 13
    "2026-01-00T12:30:45Z",  # day 00
    "2026-01-32T12:30:45Z",  # day 32
    "2026-04-31T12:30:45Z",  # April has 30 days
    "2026-06-31T12:30:45Z",
    "2026-02-30T12:30:45Z",
    "2023-02-29T12:30:45Z",  # 2023 is not a leap year
    "1900-02-29T12:30:45Z",  # century year not divisible by 400
    "2100-02-29T12:30:45Z",
    "2026-01-15T24:00:00Z",  # hour 24
    "2026-01-15T25:00:00Z",
    "2026-01-15T12:60:00Z",  # minute 60
    "2026-01-15T12:30:60Z",  # leap seconds are not accepted
    "2016-12-31T23:59:60Z",  # a real leap second, still rejected
    "2026-01-15T12:30:61Z",
    # Unreal offsets.
    "2026-01-15T12:30:45+24:00",
    "2026-01-15T12:30:45-24:00",
    "2026-01-15T12:30:45+99:99",
    "2026-01-15T12:30:45+23:60",
    "2026-01-15T12:30:45+00:60",
    # Year 0000 is not a real year here (resolution of an ambiguity:
    # the calendar starts at year 1, so even an offset that would push
    # a year-0000 date into year 1 is rejected).
    "0000-01-01T00:00:00Z",
    "0000-12-31T23:00:00-02:00",
    "0000-02-29T12:30:45Z",
    # Conversion pushes the result outside years 1..9999.
    "9999-12-31T23:00:00-01:00",
    "9999-12-31T23:59:59-00:01",
    "9999-12-31T23:59:59.5-00:01",
    "0001-01-01T00:00:00+00:01",
    "0001-01-01T00:30:00+01:00",
    # Anything around the timestamp, even whitespace or a newline.
    " 2026-01-15T12:30:45Z",
    "2026-01-15T12:30:45Z ",
    "2026-01-15T12:30:45Z\n",
    "\n2026-01-15T12:30:45Z",
    "\t2026-01-15T12:30:45Z",
    "2026-01-15T12:30:45Z\r\n",
    "2026-01-15T12:30:45Z\x00",
    "\x00" + "2026-01-15T12:30:45Z",
    "2026-01-15T12:30:45\x00Z",
    "2026-01-15T12:30:45\x01Z",
    "2026-01-15T12:30:45\x1fZ",
    "2026-01-15T12:30:45\x7fZ",
    "2026-01-15T12:30:45\u00a0Z",  # non-breaking space
    # Lone surrogates, leading, inside, and trailing.
    "\ud800" + "2026-01-15T12:30:45Z",
    "2026-01-15T12:30:4\udfffZ",
    "2026-01-15T12:30:45Z\ud800",
    "2026-01-15T12:30:45.\ud800Z",
    # Non-ASCII digits and look-alike characters.
    "\u0662\u0660\u0662\u0666-\u0660\u0661-\u0661\u0665"
    "T\u0661\u0662:\u0663\u0660:\u0664\u0665Z",  # Arabic-Indic digits
    "2026-01-15T12:30:4\uff15Z",  # fullwidth digit five
    "2026-01-15T12:30:45\u221205:00",  # Unicode minus sign in offset
    "2026-01-15\u201012:30:45Z",  # figure dash instead of T
]


@pytest.mark.parametrize("value", INVALID_CASES)
def test_invalid_timestamps_return_none(value):
    assert normalise_timestamp(value) is None


NON_STRING_CASES = [
    pytest.param(None, id="none"),
    pytest.param(b"2026-01-15T12:30:45Z", id="bytes"),
    pytest.param(bytearray(b"2026-01-15T12:30:45Z"), id="bytearray"),
    pytest.param(20260115, id="int"),
    pytest.param(0, id="zero"),
    pytest.param(-1, id="negative-int"),
    pytest.param(10**10000, id="huge-int"),
    pytest.param(12.5, id="float"),
    pytest.param(float("inf"), id="inf"),
    pytest.param(float("-inf"), id="minus-inf"),
    pytest.param(float("nan"), id="nan"),
    pytest.param(True, id="true"),
    pytest.param(False, id="false"),
    pytest.param(["2026-01-15T12:30:45Z"], id="list"),
    pytest.param({"ts": "2026-01-15T12:30:45Z"}, id="dict"),
    pytest.param(("2026-01-15T12:30:45Z",), id="tuple"),
    pytest.param({"2026-01-15T12:30:45Z"}, id="set"),
    pytest.param(object(), id="object"),
]


@pytest.mark.parametrize("value", NON_STRING_CASES)
def test_non_string_inputs_return_none(value):
    assert normalise_timestamp(value) is None


class _Exploding:
    """Non-string whose text conversions raise; must never be called."""

    def __str__(self):
        raise AssertionError("__str__ called")

    def __repr__(self):
        raise AssertionError("__repr__ called")


def test_exploding_non_string_returns_none_without_raising():
    assert normalise_timestamp(_Exploding()) is None


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("x" * 200_000, id="huge-garbage"),
        pytest.param("2026-01-15T12:30:45Z" + "x" * 200_000, id="valid-prefix-huge"),
        pytest.param("2026-01-15T12:30:45Z" * 10_000, id="repeated-valid"),
        pytest.param("9" * 1_000_000, id="huge-digits"),
        pytest.param("\x00" * 100_000, id="huge-nuls"),
    ],
)
def test_huge_strings_return_none(value):
    assert normalise_timestamp(value) is None


class _Text(str):
    """A plain str subclass: accepted, but the result is a plain str."""


def test_str_subclass_is_accepted_and_returns_plain_str():
    result = normalise_timestamp(_Text("2026-01-15T12:30:45.5+01:00"))
    assert result == "2026-01-15T11:30:45.500000Z"
    assert type(result) is str


def test_str_subclass_with_invalid_content_returns_none():
    assert normalise_timestamp(_Text("not a timestamp")) is None
    assert normalise_timestamp(_Text("2026-01-15T12:30:60Z")) is None


def test_result_has_no_fraction_when_input_had_none():
    result = normalise_timestamp("2026-01-15T12:30:45+05:00")
    assert result == "2026-01-15T07:30:45Z"
    assert "." not in result


def test_never_raises_on_hostile_mix():
    hostile = [
        None,
        b"\xff\xfe",
        float("nan"),
        10**5000,
        "\ud800\udfff",
        "2026-01-15T12:30:45Z" + "\ud800" * 100,
        ["2026-01-15T12:30:45Z"],
        _Exploding(),
        _Text("2026-13-45T99:99:99.9999999999+99:99"),
    ]
    for value in hostile:
        assert normalise_timestamp(value) is None


