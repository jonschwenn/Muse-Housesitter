"""Tests for ``validate_entity_ids`` (home_assistant ``entity_ids`` parameter)."""

from __future__ import annotations

import importlib.util
import math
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
HUGE_INT = 10**10000


class StrSubclass(str):
    pass


class ListSubclass(list):
    pass


class TupleSubclass(tuple):
    pass


# --- Valid inputs -------------------------------------------------------


def test_single_valid_item():
    assert validate(["sensor.temperature"], DOMAINS) == ("sensor.temperature",)


def test_multiple_items_keep_given_order():
    value = ["binary_sensor.door", "sensor.temperature", "sensor.humidity"]
    result = validate(value, DOMAINS)
    assert result == ("binary_sensor.door", "sensor.temperature", "sensor.humidity")
    assert isinstance(result, tuple)


def test_minimal_entity_id():
    # One-letter domain and one-character object id.
    assert validate(["a.b"], ("a",)) == ("a.b",)


def test_object_id_may_start_with_digit_or_underscore():
    assert validate(["sensor.9lives"], DOMAINS) == ("sensor.9lives",)
    assert validate(["sensor._private"], DOMAINS) == ("sensor._private",)
    assert validate(["sensor.123"], DOMAINS) == ("sensor.123",)


def test_digits_and_underscores_inside_parts():
    assert validate(["sensor2.a_b_c_123"], ("sensor2",)) == ("sensor2.a_b_c_123",)
    assert validate(["a1_.x"], ("a1_",)) == ("a1_.x",)


def test_exactly_128_characters_is_valid():
    item = "sensor." + "a" * 121
    assert len(item) == 128
    assert validate([item], DOMAINS) == (item,)


def test_exactly_20_items_is_valid():
    value = [f"sensor.e{i}" for i in range(20)]
    assert validate(value, DOMAINS) == tuple(value)


def test_str_subclass_item_accepted_and_returned_plain():
    result = validate([StrSubclass("sensor.temperature")], DOMAINS)
    assert result == ("sensor.temperature",)
    assert type(result[0]) is str


def test_results_are_all_plain_str():
    result = validate([StrSubclass("sensor.a"), "sensor.b"], DOMAINS)
    assert result == ("sensor.a", "sensor.b")
    assert all(type(item) is str for item in result)


def test_list_subclass_value_accepted():
    assert validate(ListSubclass(["sensor.x"]), DOMAINS) == ("sensor.x",)


def test_tuple_subclass_domains_accepted():
    assert validate(["sensor.x"], TupleSubclass(("sensor",))) == ("sensor.x",)


def test_str_subclass_domain_element_accepted():
    assert validate(["sensor.x"], (StrSubclass("sensor"),)) == ("sensor.x",)


def test_duplicate_domain_names_accepted():
    assert validate(["sensor.x"], ("sensor", "sensor")) == ("sensor.x",)


# --- Invalid containers ---------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        None,
        "sensor.x",
        b"sensor.x",
        ("sensor.x",),
        {"sensor.x"},
        {"sensor": "x"},
        42,
        0,
        True,
        3.5,
        math.inf,
        -math.inf,
        math.nan,
        pytest.param(HUGE_INT, id="huge-int"),
        object(),
    ],
)
def test_non_list_value_rejected(value):
    assert validate(value, DOMAINS) is None


def test_empty_list_rejected():
    assert validate([], DOMAINS) is None


def test_21_items_rejected():
    value = [f"sensor.e{i}" for i in range(21)]
    assert validate(value, DOMAINS) is None


def test_very_long_list_rejected():
    value = [f"sensor.e{i}" for i in range(1000)]
    assert validate(value, DOMAINS) is None


# --- Invalid items --------------------------------------------------------


@pytest.mark.parametrize(
    "item",
    [
        None,
        42,
        0,
        True,
        3.5,
        math.inf,
        -math.inf,
        math.nan,
        pytest.param(HUGE_INT, id="huge-int"),
        b"sensor.x",
        ["sensor.x"],
        ("sensor.x",),
        {"sensor.x"},
        {"x": 1},
        object(),
    ],
)
def test_non_str_item_rejected(item):
    assert validate([item], DOMAINS) is None


@pytest.mark.parametrize(
    "item",
    [
        "",
        "sensorx",
        "sensor.a.b",
        ".temperature",
        "sensor.",
        ".",
        "Sensor.x",
        "SENSOR.x",
        "sensor.Temperature",
        "sensor.X",
        "sensor.my-temp",
        "sensor.my temp",
        " sensor.x",
        "sensor.x ",
        "sensor.x\n",
        "sensor.x\t",
        "sensor.x\r\n",
        "sensor.\nx",
        "sen sor.x",
        "sensor.x,sensor.y",
        "sensor.x+y",
        "sensor.x*",
        "9sensor.x",
        "_sensor.x",
        "sensor.x!",
        "sensor..x",
        "..x",
        "sensor.x.",
    ],
)
def test_malformed_item_rejected(item):
    assert validate([item], DOMAINS) is None


def test_hyphenated_domain_rejected_by_pattern():
    # Even when the hyphenated name is configured as a domain.
    assert validate(["my-sensor.x"], ("my-sensor",)) is None


@pytest.mark.parametrize(
    "item",
    [
        pytest.param("sensor.x" + chr(0), id="nul-suffix"),
        pytest.param("sen" + chr(0) + "sor.x", id="nul-middle"),
        pytest.param("sensor.x" + chr(1), id="control-suffix"),
        pytest.param(chr(0x1F) + "sensor.x", id="control-prefix"),
        pytest.param("sensor." + chr(0x7F), id="del-suffix"),
        pytest.param("sensor." + chr(0xD800), id="lone-high-surrogate"),
        pytest.param(chr(0xDFFF) + "ensor.x", id="lone-low-surrogate-prefix"),
        pytest.param("sensor.x" + chr(0xDC00), id="lone-low-surrogate-suffix"),
        pytest.param("sensor." + chr(0xE9), id="non-ascii-object"),
        pytest.param(chr(0xE9) + "nsor.x", id="non-ascii-domain"),
        pytest.param("sensor." + chr(0xFF41), id="fullwidth-letter-object"),
        pytest.param(chr(0xFF53) + "ensor.x", id="fullwidth-letter-domain"),
        pytest.param("sensor." + chr(0xFF11), id="fullwidth-digit-object"),
        pytest.param("sensor" + chr(0xFF0E) + "x", id="fullwidth-dot"),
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
    assert validate(["sensor.a", 42, "sensor.c"], DOMAINS) is None


# --- Duplicates -----------------------------------------------------------


def test_adjacent_duplicate_rejected():
    assert validate(["sensor.x", "sensor.x"], DOMAINS) is None


def test_non_adjacent_duplicate_rejected():
    assert validate(["sensor.x", "sensor.y", "sensor.x"], DOMAINS) is None


def test_subclass_duplicate_of_plain_rejected():
    value = [StrSubclass("sensor.x"), "sensor.x"]
    assert validate(value, DOMAINS) is None


# --- Domain matching --------------------------------------------------------


def test_unconfigured_domain_rejected():
    assert validate(["light.kitchen"], DOMAINS) is None
    assert validate(["sensor.x"], ("binary_sensor",)) is None


def test_domain_prefix_of_configured_rejected():
    assert validate(["sensors.x"], ("sensor",)) is None
    assert validate(["sensor.x"], ("sensors",)) is None
    assert validate(["binary.x"], ("binary_sensor",)) is None
    assert validate(["binary_sensorx.y"], DOMAINS) is None
    assert validate(["sensorx.y"], DOMAINS) is None


def test_prefix_domains_both_configured_accepted():
    assert validate(["sensor.x"], ("sensor", "sensors")) == ("sensor.x",)
    assert validate(["sensors.x"], ("sensor", "sensors")) == ("sensors.x",)
    assert validate(["binary_sensor.door"], DOMAINS) == ("binary_sensor.door",)


# --- Invalid domains --------------------------------------------------------


@pytest.mark.parametrize(
    "domains",
    [
        None,
        "sensor",
        ["sensor"],
        {"sensor"},
        {"sensor": 1},
        b"sensor",
        42,
        True,
        3.5,
        math.inf,
        math.nan,
        pytest.param(HUGE_INT, id="huge-int"),
        object(),
    ],
)
def test_non_tuple_domains_rejected(domains):
    assert validate(["sensor.x"], domains) is None


@pytest.mark.parametrize(
    "domains",
    [
        ("sensor", 42),
        (None,),
        (b"sensor",),
        (["sensor"],),
        (True,),
        (3.5,),
        (math.inf,),
        (math.nan,),
        pytest.param((HUGE_INT,), id="huge-int-tuple"),
    ],
)
def test_tuple_with_non_str_domain_rejected(domains):
    assert validate(["sensor.x"], domains) is None


def test_empty_domains_rejected():
    assert validate(["sensor.x"], ()) is None


def test_empty_and_spaced_domain_names_never_match():
    assert validate(["sensor.x"], ("",)) is None
    assert validate(["sensor.x"], (" sensor",)) is None
    assert validate(["sensor.x"], ("sensor ",)) is None
    assert validate(["sensor.x"], ("Sensor",)) is None


# --- Never raises, never modifies -------------------------------------------


class RaisingStr(str):
    def __str__(self):
        raise RuntimeError("boom")

    def __len__(self):
        raise RuntimeError("boom")


class RaisingList(list):
    def __iter__(self):
        raise RuntimeError("boom")


class SpoofedStr:
    __class__ = str


def test_hostile_str_subclass_does_not_raise():
    # The underlying value is copied to a plain str before any use.
    assert validate([RaisingStr("sensor.x")], DOMAINS) == ("sensor.x",)


def test_hostile_list_subclass_does_not_raise():
    assert validate(RaisingList(["sensor.x"]), DOMAINS) is None


def test_spoofed_str_item_does_not_raise():
    assert validate([SpoofedStr()], DOMAINS) is None


def test_recursive_list_does_not_raise():
    value = []
    value.append(value)
    assert validate(value, DOMAINS) is None


@pytest.mark.parametrize(
    ("value", "domains"),
    [
        (object(), object()),
        (None, None),
        ([object()], (object(),)),
        (math.nan, math.nan),
        pytest.param(HUGE_INT, HUGE_INT, id="huge-ints"),
    ],
)
def test_arbitrary_objects_do_not_raise(value, domains):
    assert validate(value, domains) is None


def test_input_list_not_modified_on_success():
    value = ["sensor.b", "sensor.a"]
    snapshot = list(value)
    assert validate(value, DOMAINS) == ("sensor.b", "sensor.a")
    assert value == snapshot


def test_input_list_not_modified_on_failure():
    value = ["sensor.b", "not valid!", "sensor.a"]
    snapshot = list(value)
    assert validate(value, DOMAINS) is None
    assert value == snapshot
