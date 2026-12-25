"""Behaviour tests for the Home Assistant ``domains`` parser."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
MODULE_PATH = ROOT / "src" / "housesitter" / "modules" / "home_assistant" / "domains.py"

SPEC = importlib.util.spec_from_file_location("home_assistant_domains", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
domains_module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(domains_module)
parse_domains = domains_module.parse_domains


def names(count: int) -> tuple[str, ...]:
    return tuple(f"d{i}" for i in range(count))


def joined(count: int) -> str:
    return ",".join(names(count))


@pytest.mark.parametrize(
    "value,expected",
    [
        ("sensor", ("sensor",)),
        ("sensor,binary_sensor", ("sensor", "binary_sensor")),
        ("a", ("a",)),
        ("a" * 64, ("a" * 64,)),
    ],
)
def test_valid_names(value, expected):
    result = parse_domains(value)
    assert result == expected
    assert type(result) is tuple
    assert all(type(item) is str for item in result)


@pytest.mark.parametrize(
    "value,expected",
    [
        (" sensor ", ("sensor",)),
        ("\tsensor\t,\tbinary_sensor\t", ("sensor", "binary_sensor")),
    ],
)
def test_spaces_and_tabs_trimmed(value, expected):
    assert parse_domains(value) == expected


def test_32_parts_accepted():
    assert parse_domains(joined(32)) == names(32)


def test_33_parts_rejected():
    assert parse_domains(joined(33)) is None


@pytest.mark.parametrize(
    "value",
    [
        "",
        "sensor,",
        "sensor,,weather",
    ],
)
def test_empty_or_missing_parts_rejected(value):
    assert parse_domains(value) is None


def test_repeated_parts_rejected():
    assert parse_domains("sensor,sensor") is None


@pytest.mark.parametrize("length", [65, 100_000])
def test_overlong_names_rejected(length):
    assert parse_domains("a" * length) is None


@pytest.mark.parametrize(
    "value",
    [
        "Sensor",
        "senSor",
        "1sensor",
        "_sensor",
        "binary-sensor",
        "sensor.example",
        "sen sor",
        "sensor@weather",
    ],
)
def test_malformed_names_rejected(value):
    assert parse_domains(value) is None


def test_one_bad_part_rejects_whole_value():
    assert parse_domains("sensor,1weather") is None


@pytest.mark.parametrize(
    "value",
    [
        "sensor\n",
        "sensor\x00",
        "sensor\u200b",
        "s\u00e9nsor",
        "sensor\ud800",
    ],
)
def test_whitespace_control_and_non_ascii_rejected(value):
    assert parse_domains(value) is None


@pytest.mark.parametrize(
    "value",
    [
        None,
        pytest.param(10**10000, id="huge-int"),
        float("nan"),
    ],
)
def test_non_string_huge_and_nonfinite_return_none(value):
    assert parse_domains(value) is None


def test_huge_part_count_rejected():
    value = ",".join(f"d{i}" for i in range(10_000))
    assert parse_domains(value) is None
