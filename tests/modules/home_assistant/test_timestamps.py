"""Tests for home_assistant.timestamps.normalise_timestamp."""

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
    ("2026-01-15T12:30:45Z", "2026-01-15T12:30:45Z"),
    ("2026-01-15T12:30:45+00:00", "2026-01-15T12:30:45Z"),
    ("2026-01-15T12:30:45-00:00", "2026-01-15T12:30:45Z"),
    ("2026-01-15T12:00:00+05:30", "2026-01-15T06:30:00Z"),
    ("2026-01-15T12:00:00-05:00", "2026-01-15T17:00:00Z"),
    ("2026-01-15T00:00:00+23:59", "2026-01-14T00:01:00Z"),
    ("2026-01-15T00:00:00-23:59", "2026-01-15T23:59:00Z"),
    ("2026-01-15T01:00:00+05:00", "2026-01-14T20:00:00Z"),
    ("2026-01-15T23:00:00-05:00", "2026-01-16T04:00:00Z"),
    ("2026-01-01T00:30:00+01:00", "2025-12-31T23:30:00Z"),
    ("2025-12-31T23:30:00-01:00", "2026-01-01T00:30:00Z"),
    ("2024-02-29T12:00:00Z", "2024-02-29T12:00:00Z"),
    ("0001-01-01T00:00:00Z", "0001-01-01T00:00:00Z"),
    ("9999-12-31T23:59:59Z", "9999-12-31T23:59:59Z"),
    ("2026-01-15T12:30:45.1Z", "2026-01-15T12:30:45.100000Z"),
    ("2026-01-15T12:30:45.123456789Z", "2026-01-15T12:30:45.123456Z"),
    ("2026-01-15T12:30:45.999999999Z", "2026-01-15T12:30:45.999999Z"),
    ("2026-01-01T00:30:00.5+01:00", "2025-12-31T23:30:00.500000Z"),
]


@pytest.mark.parametrize("value,expected", VALID_CASES)
def test_valid_timestamps_convert_to_utc(value, expected):
    result = normalise_timestamp(value)
    assert result == expected
    assert type(result) is str


INVALID_CASES = [
    "2026-01-15T12:30:45",
    "2026-01-15T12:30:45.1234567890Z",
    "2026-13-15T12:30:45Z",
    "2023-02-29T12:30:45Z",
    "2026-01-15T24:00:00Z",
    "2026-01-15T12:30:45+24:00",
    "2026-01-15T12:30:45+00:60",
    "0000-01-01T00:00:00Z",
    "9999-12-31T23:00:00-01:00",
    "0001-01-01T00:00:00+00:01",
    " 2026-01-15T12:30:45Z",
    "2026-01-15T12:30:45\x00Z",
    "2026-01-15T12:30:4\udfffZ",
    "2026-01-15T12:30:4\uff15Z",
]


@pytest.mark.parametrize("value", INVALID_CASES)
def test_invalid_timestamps_return_none(value):
    assert normalise_timestamp(value) is None


@pytest.mark.parametrize(
    "value",
    [
        20260115,
        pytest.param(10**10000, id="huge-int"),
        float("nan"),
    ],
)
def test_non_string_inputs_return_none(value):
    assert normalise_timestamp(value) is None


def test_huge_string_returns_none():
    assert normalise_timestamp("x" * 200_000) is None
