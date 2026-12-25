"""Tests for ``validate_entity_ids`` (home_assistant ``entity_ids`` parameter)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_PATH = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "housesitter"
    / "modules"
    / "home_assistant"
    / "entity_ids.py"
)
_SPEC = importlib.util.spec_from_file_location("home_assistant_entity_ids", _PATH)
_MODULE = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MODULE)
validate = _MODULE.validate_entity_ids

DOMAINS = ("sensor", "binary_sensor")


def test_single_valid_item():
    assert validate(["sensor.temperature"], DOMAINS) == ("sensor.temperature",)


def test_multiple_items_keep_given_order():
    value = ["binary_sensor.door", "sensor.temperature"]
    assert validate(value, DOMAINS) == tuple(value)


def test_minimal_and_digit_underscore_shapes():
    assert validate(["a.b"], ("a",)) == ("a.b",)
    assert validate(["sensor.9lives"], DOMAINS) == ("sensor.9lives",)
    assert validate(["sensor._private"], DOMAINS) == ("sensor._private",)


def test_exactly_128_characters_is_valid():
    item = "sensor." + "a" * 121
    assert len(item) == 128
    assert validate([item], DOMAINS) == (item,)


def test_exactly_20_items_is_valid():
    value = [f"sensor.e{i}" for i in range(20)]
    assert validate(value, DOMAINS) == tuple(value)


def test_duplicate_domain_names_accepted():
    assert validate(["sensor.x"], ("sensor", "sensor")) == ("sensor.x",)


@pytest.mark.parametrize(
    "value",
    [
        "sensor.x",
        ("sensor.x",),
        pytest.param(10**10000, id="huge-int"),
    ],
)
def test_non_list_value_rejected(value):
    assert validate(value, DOMAINS) is None


def test_empty_list_rejected():
    assert validate([], DOMAINS) is None


def test_21_items_rejected():
    value = [f"sensor.e{i}" for i in range(21)]
    assert validate(value, DOMAINS) is None


@pytest.mark.parametrize("item", [42, None])
def test_non_str_item_rejected(item):
    assert validate([item], DOMAINS) is None


@pytest.mark.parametrize(
    "item",
    [
        "sensorx",
        "sensor.a.b",
        "Sensor.x",
        "sensor.X",
        "sensor.my-temp",
        "sensor.x ",
        "9sensor.x",
        "_sensor.x",
    ],
)
def test_malformed_item_rejected(item):
    assert validate([item], DOMAINS) is None


@pytest.mark.parametrize(
    "item",
    [
        "sensor.x\x00",
        "sensor.\u00e9",
    ],
)
def test_control_and_non_ascii_item_rejected(item):
    assert validate([item], DOMAINS) is None


def test_129_characters_rejected():
    item = "sensor." + "a" * 122
    assert len(item) == 129
    assert validate([item], DOMAINS) is None


def test_extremely_long_item_rejected():
    assert validate(["sensor." + "a" * 100000], DOMAINS) is None


def test_one_bad_item_among_good_rejected():
    assert validate(["sensor.a", "sensor.b!", "sensor.c"], DOMAINS) is None


def test_adjacent_duplicate_rejected():
    assert validate(["sensor.x", "sensor.x"], DOMAINS) is None


def test_non_adjacent_duplicate_rejected():
    assert validate(["sensor.x", "sensor.y", "sensor.x"], DOMAINS) is None


def test_unconfigured_domain_rejected():
    assert validate(["light.kitchen"], DOMAINS) is None


def test_domain_prefix_rejected():
    assert validate(["sensors.x"], ("sensor",)) is None
    assert validate(["sensor.x"], ("sensors",)) is None


def test_prefix_domains_both_configured_accepted():
    assert validate(["sensor.x"], ("sensor", "sensors")) == ("sensor.x",)
    assert validate(["sensors.x"], ("sensor", "sensors")) == ("sensors.x",)


def test_non_tuple_domains_rejected():
    assert validate(["sensor.x"], ["sensor"]) is None


def test_tuple_with_non_str_domain_rejected():
    assert validate(["sensor.x"], ("sensor", 42)) is None


def test_empty_domains_rejected():
    assert validate(["sensor.x"], ()) is None


def test_empty_and_spaced_domain_names_never_match():
    assert validate(["sensor.x"], ("",)) is None
    assert validate(["sensor.x"], (" sensor",)) is None


def test_input_list_not_modified():
    value = ["sensor.b", "sensor.a"]
    snapshot = list(value)
    assert validate(value, DOMAINS) == ("sensor.b", "sensor.a")
    assert value == snapshot
