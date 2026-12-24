"""Behaviour tests for the Home Assistant ``domains`` parser."""

from __future__ import annotations

import importlib.util
import math
from decimal import Decimal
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


def padded_name(index: int, length: int = 64) -> str:
    head = f"a{index:02d}"
    return head + "b" * (length - len(head))


class StrSubclass(str):
    pass


class FakeStr:
    """Not a ``str`` instance, even though it stringifies like one."""

    def __str__(self) -> str:
        return "sensor"


class ExplodingSplit(StrSubclass):
    def split(self, *args: object, **kwargs: object) -> object:
        raise RuntimeError("boom")


class ExplodingCount(StrSubclass):
    def count(self, *args: object, **kwargs: object) -> object:
        raise RuntimeError("boom")


# --- valid values -------------------------------------------------------


@pytest.mark.parametrize(
    "value,expected",
    [
        ("sensor", ("sensor",)),
        ("a", ("a",)),
        ("z", ("z",)),
        ("sensor,binary_sensor", ("sensor", "binary_sensor")),
        ("zeta,alpha,middle", ("zeta", "alpha", "middle")),
        ("a0", ("a0",)),
        ("a_1", ("a_1",)),
        ("sensor_2", ("sensor_2",)),
        ("a__b", ("a__b",)),
        ("sensor_", ("sensor_",)),
        ("a9_", ("a9_",)),
        ("sensor123", ("sensor123",)),
        ("s" + "e" * 62, ("s" + "e" * 62,)),
        ("a" * 63, ("a" * 63,)),
        ("a" * 64, ("a" * 64,)),
        ("a" + "0" * 63, ("a" + "0" * 63,)),
        ("a" + "_" * 63, ("a" + "_" * 63,)),
    ],
)
def test_valid_single_and_multiple(value, expected):
    result = parse_domains(value)
    assert result == expected
    assert type(result) is tuple
    assert all(type(item) is str for item in result)


@pytest.mark.parametrize("letter", "abcdefghijklmnopqrstuvwxyz")
def test_every_lowercase_ascii_initial(letter):
    assert parse_domains(letter) == (letter,)
    assert parse_domains(letter + "9_x") == (letter + "9_x",)


@pytest.mark.parametrize(
    "value,expected",
    [
        (" sensor", ("sensor",)),
        ("sensor ", ("sensor",)),
        ("\tsensor\t", ("sensor",)),
        (" \t sensor \t ", ("sensor",)),
        ("  sensor  ,  binary_sensor  ", ("sensor", "binary_sensor")),
        ("\tsensor\t,\tbinary_sensor\t", ("sensor", "binary_sensor")),
        (" \t sensor \t , \t weather \t ", ("sensor", "weather")),
        ("sensor ,weather", ("sensor", "weather")),
        ("sensor, weather", ("sensor", "weather")),
    ],
)
def test_only_spaces_and_tabs_are_trimmed_from_part_ends(value, expected):
    assert parse_domains(value) == expected


@pytest.mark.parametrize("count", [1, 2, 3, 31, 32])
def test_part_counts_up_to_32_are_accepted(count):
    assert parse_domains(joined(count)) == names(count)


def test_32_parts_each_at_maximum_length():
    expected = tuple(padded_name(i) for i in range(32))
    assert all(len(item) == 64 for item in expected)
    assert parse_domains(",".join(expected)) == expected


def test_32_parts_with_spaces_and_tabs_around_each():
    expected = names(32)
    value = ",".join(f" \t{name}\t " for name in expected)
    assert parse_domains(value) == expected


def test_max_length_after_trimming():
    assert parse_domains("  " + "a" * 64 + "\t") == ("a" * 64,)
    assert parse_domains("\t" + "a" * 64 + "  ") == ("a" * 64,)


def test_str_subclass_is_accepted_and_plain_strs_returned():
    result = parse_domains(StrSubclass(" sensor , binary_sensor "))
    assert result == ("sensor", "binary_sensor")
    assert type(result) is tuple
    assert all(type(item) is str for item in result)


def test_str_subclass_single_name():
    result = parse_domains(StrSubclass("sensor"))
    assert result == ("sensor",)
    assert type(result[0]) is str


def test_huge_surrounding_spaces_and_tabs_stay_valid():
    # The spec bounds the names and their count, not the padding.
    value = " " * 100_000 + "sensor" + "\t" * 100_000
    assert parse_domains(value) == ("sensor",)
    value = "\t" * 50_000 + " sensor , weather " + " " * 50_000
    assert parse_domains(value) == ("sensor", "weather")


# --- empty, missing, and repeated parts ---------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "",
        " ",
        "\t",
        "  \t  ",
        "\t \t",
        ",",
        ",,",
        " , ",
        "sensor,",
        ",sensor",
        "sensor,,weather",
        "sensor, ,weather",
        "sensor,\t,weather",
        "sensor,weather,",
        ",sensor,weather",
        " ,sensor",
        "sensor, ",
        "sensor,\t",
    ],
)
def test_empty_or_missing_parts_are_rejected(value):
    assert parse_domains(value) is None


@pytest.mark.parametrize(
    "value",
    [
        "sensor,sensor",
        "sensor, sensor",
        " sensor ,sensor ",
        "\tsensor\t,\tsensor\t",
        "a,b,a",
        "a,b,c,a",
        "sensor,weather,sensor",
        "a,a,a",
    ],
)
def test_repeated_parts_are_rejected(value):
    assert parse_domains(value) is None


@pytest.mark.parametrize("count", [33, 34, 100])
def test_more_than_32_distinct_parts_are_rejected(count):
    assert parse_domains(joined(count)) is None


def test_33_parts_rejected_even_when_each_is_valid_and_distinct():
    value = joined(33)
    assert len(value.split(",")) == 33
    assert parse_domains(value) is None


def test_invalid_last_part_among_32_is_rejected():
    parts = list(names(31)) + ["Bad"]
    assert parse_domains(",".join(parts)) is None
    parts = list(names(32))
    parts[-1] = "a" * 65
    assert parse_domains(",".join(parts)) is None


# --- name shape ----------------------------------------------------------


@pytest.mark.parametrize("length", [65, 66, 100, 1000])
def test_overlong_names_are_rejected(length):
    assert parse_domains("a" * length) is None
    assert parse_domains("a" + "b" * (length - 1)) is None
    assert parse_domains("a" + "0" * (length - 1)) is None
    assert parse_domains(" " + "a" * length + " ") is None


@pytest.mark.parametrize(
    "value",
    [
        "Sensor",
        "SENSOR",
        "sensor,Weather",
        "aB",
        "AB",
        "sensorSensor",
        "1sensor",
        "9",
        "0abc",
        "9sensor,weather",
        "_sensor",
        "_",
        "__",
        "binary-sensor",
        "-sensor",
        "sensor-",
        "sensor.example",
        ".sensor",
        "sensor.",
        "sensor/weather",
        "sensor;weather",
        "sen sor",
        "sen\tsor",
        "sensor weather",
        "sensor+weather",
        "sensor@weather",
        "sensor$weather",
        "sensor%weather",
        "sensor#weather",
        "sensor!weather",
        "sensor?weather",
        "sensor*weather",
        "sensor(weather)",
        "sensor[weather]",
        "sensor{weather}",
        "sensor'weather",
        'sensor"weather',
        "sensor\\weather",
        "sensor|weather",
        "sensor~weather",
        "sensor`weather",
        "sensor^weather",
        "sensor&weather",
        "sensor=weather",
        "sensor<weather>",
    ],
)
def test_malformed_names_are_rejected(value):
    assert parse_domains(value) is None


@pytest.mark.parametrize(
    "value",
    [
        "sensor,1weather",
        "sensor,_weather",
        "sensor,Weather",
        "sensor,binary-sensor",
        "sensor,weather.",
        "sensor,wei ther",
    ],
)
def test_one_bad_part_rejects_the_whole_value(value):
    assert parse_domains(value) is None


# --- whitespace other than space and tab, and control characters --------


@pytest.mark.parametrize(
    "value",
    [
        "\nsensor",
        "sensor\n",
        "\rsensor",
        "sensor\r",
        "\r\nsensor",
        "sensor\r\n",
        "\vsensor",
        "sensor\v",
        "\fsensor",
        "sensor\f",
        "sensor,\nweather",
        "sensor\n,weather",
        "sensor,\rweather",
        "\nsensor\n",
        " \nsensor",
        "sensor\n ",
        "sen\nsor",
        "sen\rsor",
        "sen\vsor",
        "sen\fsor",
    ],
)
def test_other_ascii_whitespace_is_not_trimmed(value):
    assert parse_domains(value) is None


@pytest.mark.parametrize("code", [cp for cp in range(0x20) if cp not in (0x09, 0x20)])
def test_control_characters_at_part_start_are_rejected(code):
    assert parse_domains(chr(code) + "sensor") is None


@pytest.mark.parametrize("code", [cp for cp in range(0x20) if cp not in (0x09, 0x20)])
def test_control_characters_inside_a_name_are_rejected(code):
    assert parse_domains("sen" + chr(code) + "sor") is None


@pytest.mark.parametrize(
    "value",
    [
        "sensor\x00",
        "\x00sensor",
        "sen\x00sor",
        "sensor,\x00weather",
        "sensor\x7f",
        "\x7fsensor",
        "sen\x7fsor",
        "sensor\x01",
        "\x1bsensor",
        "sen\x1bsor",
        "\x1csensor",
        "sensor\x1f",
    ],
)
def test_nul_del_and_other_controls_are_rejected(value):
    assert parse_domains(value) is None


def test_space_and_tab_inside_but_not_at_ends_are_rejected():
    assert parse_domains("sen sor") is None
    assert parse_domains("sen\tsor") is None
    assert parse_domains("sensor ,wei ther") is None


@pytest.mark.parametrize(
    "space",
    [
        "\xa0",
        " ",
        " ",
        " ",
        " ",
        " ",
        " ",
        " ",
        " ",
        " ",
        " ",
        " ",
        " ",
        " ",
        "　",
        "",
        "​",
        "﻿",
    ],
)
def test_unicode_spaces_and_zero_width_characters_are_rejected(space):
    assert parse_domains(space + "sensor") is None
    assert parse_domains("sensor" + space) is None
    assert parse_domains("sen" + space + "sor") is None
    assert parse_domains("sensor," + space + "weather") is None


# --- non-ASCII and hostile characters ------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "sénsor",
        "éensor",
        "sensoré",
        "αsensor",
        "sensorα",
        "сенсор",
        "sensor\u0301",
        "sensor\U0001f600",
        "\U0001f600",
        "传感器",
        "sensor\u0661",
        "sensor\u06f1",
        "sensor\u0967",
        "a\uff10",
        "sensor\uff11",
        "\uff53ensor",
        "ｓｅｎｓｏｒ",
        "ｓensor",
        "sensor\uff3f",
        "\u212asensor",
        "sensor\u212a",
        "ſensor",
        "sensorſ",
        "ßsensor",
        "ﬀsensor",
        "\u0130sensor",
        "sensor\u0131",
    ],
)
def test_non_ascii_letters_and_digits_are_rejected(value):
    assert parse_domains(value) is None


@pytest.mark.parametrize(
    "value",
    [
        "\ud800sensor",
        "sensor\udfff",
        "sen\ud800sor",
        "sensor,\udc00weather",
        "\udc00",
        "\ud800\udc00",
        "sensor\ud800",
        "\ud83d\ude00",
    ],
)
def test_lone_surrogates_are_rejected_without_raising(value):
    assert parse_domains(value) is None


# --- non-string inputs ----------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        None,
        True,
        False,
        0,
        1,
        -1,
        42,
        3.14,
        -2.5,
        0.0,
        complex(1, 2),
        b"sensor",
        b"sensor,binary_sensor",
        bytearray(b"sensor"),
        ["sensor"],
        ["sensor", "binary_sensor"],
        ("sensor",),
        ("sensor", "binary_sensor"),
        {"sensor"},
        {"sensor": 1},
        frozenset({"sensor"}),
        FakeStr(),
        object(),
    ],
)
def test_non_string_inputs_return_none(value):
    assert parse_domains(value) is None


@pytest.mark.parametrize(
    "value",
    [
        math.inf,
        -math.inf,
        math.nan,
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
        10**100,
        pytest.param(10**10000, id="huge-positive-int"),
        pytest.param(-(10**10000), id="huge-negative-int"),
    ],
)
def test_huge_and_nonfinite_numbers_return_none(value):
    assert parse_domains(value) is None


def test_non_finite_numbers_are_not_treated_as_names():
    assert parse_domains(float("inf")) is None
    assert parse_domains(float("-inf")) is None
    assert parse_domains(float("nan")) is None


def test_misbehaving_str_subclass_never_raises():
    assert parse_domains(ExplodingSplit("sensor")) is None
    assert parse_domains(ExplodingCount("sensor")) is None


def test_empty_list_and_tuple_inputs_return_none():
    assert parse_domains([]) is None
    assert parse_domains(()) is None
    assert parse_domains([""]) is None


# --- huge inputs -----------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "a" * 100_000,
        "a" * 1_000_000,
        "sensor" + "a" * 100_000,
        "a" * 100_000 + ",sensor",
        "," * 100_000,
        "sensor," * 20_000,
        ",".join("sensor" for _ in range(100_000)),
        " " * 100_000,
        "\t" * 100_000,
        "\n" * 100_000 + "sensor",
        "\x00" * 100_000,
        "sensor," + "a" * 100_000,
        "a" * 65 + ",sensor",
    ],
)
def test_huge_strings_are_rejected(value):
    assert parse_domains(value) is None


def test_huge_part_count_of_distinct_names_is_rejected():
    value = ",".join(f"d{i}" for i in range(10_000))
    assert parse_domains(value) is None


def test_huge_valid_prefix_with_huge_invalid_tail_is_rejected():
    assert parse_domains("sensor,weather," + "x" * 100_000) is None
    assert parse_domains("sensor" + " " * 100_000 + "x" * 100_000) is None


def test_result_for_valid_input_is_a_new_tuple_each_call():
    first = parse_domains("sensor,weather")
    second = parse_domains("sensor,weather")
    assert first == second == ("sensor", "weather")
    assert type(first) is tuple and type(second) is tuple
