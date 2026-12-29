"""Tests for security_watch.versions (spec section 5.1)."""

import copy

import pytest

from housesitter.modules.security_watch import versions

parse_version = versions.parse_version
parse_fixed = versions.parse_fixed
in_range = versions.in_range
compare_ranges = versions.compare_ranges
compare_below = versions.compare_below
compare_cve = versions.compare_cve

HUGE = "9" * 100000


@pytest.mark.parametrize(
    "text,expected",
    [
        ("2026.06", (2026, 6, 0, 0)),
        ("2026.6.0", (2026, 6, 0, 0)),
        ("1.2", (1, 2, 0, 0)),
        ("1.2.3", (1, 2, 3, 0)),
        ("5.1.19.30835", (5, 1, 19, 30835)),
        ("05.01.002", (5, 1, 2, 0)),
        ("0.0", (0, 0, 0, 0)),
        ("0.0.0.1024", (0, 0, 0, 1024)),
        ("999999999.999999999", (999999999, 999999999, 0, 0)),
        ("1024.2.3.4", (1024, 2, 3, 4)),
    ],
)
def test_parse_version_valid(text, expected):
    assert parse_version(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        None,
        123,
        1.5,
        True,
        b"1.2",
        ["1.2"],
        ("1", "2"),
        "",
        "1",
        "0",
        "1.2.3.4.5",
        ".",
        "1.",
        ".1",
        "1..2",
        "1.2.",
        " 1.2",
        "1.2 ",
        "1.2\n",
        "1.2\r\n",
        "\t1.2",
        "1.2a",
        "2026.6.0b1",
        "1.-2",
        "1.+2",
        "1. 2",
        "1 .2",
        "1234567890.1",
        "1.1234567890",
        "١.٢",
        "１.２",
        "1.2\x00",
        "1.\x1f2",
        "‮1.2",
        HUGE + ".1",
        "1." + HUGE,
        "2025-09-05",
        "1,2",
    ],
)
def test_parse_version_invalid(text):
    assert parse_version(text) is None


@pytest.mark.parametrize(
    "text,expected",
    [
        ("5.1.20", "5.1.20"),
        ("05.1.20", "05.1.20"),
        (">= 05.1.20", "05.1.20"),
        ("5.1", "5.1"),
        (">= 5.1.20", "5.1.20"),
        (">=5.1.20", "5.1.20"),
        ("  >= 5.1.20  ", "5.1.20"),
        ("\t5.1.20 and newer\n", "5.1.20"),
        ("5.1.20 and newer", "5.1.20"),
        ("5.1.20 and later", "5.1.20"),
        ("5.1.20 or newer", "5.1.20"),
        ("5.1.20 or later", "5.1.20"),
        (" 5.1.20 ", "5.1.20"),
    ],
)
def test_parse_fixed_valid(text, expected):
    assert parse_fixed(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        None,
        123,
        True,
        b"5.1.20",
        "",
        "   ",
        "> 5.1.20",
        ">5.1.20",
        ">= 5.1.20 and newer",
        ">= 5.1.20 and later",
        "5.1.20 and",
        "and newer",
        "5.1.20 newer",
        "5.1.20 and older",
        "5.1.20 or older",
        "5.1.20 & newer",
        "N/A",
        "2025-09-05",
        "<= 5.1.20",
        "<=5.1.20",
        "== 5.1.20",
        "=5.1.20",
        "5.1.20and newer",
        "5.1.20 and newer extra",
        "5 and newer",
        ">= 5",
        ">= ",
        "5.1.20.b1 and newer",
        HUGE,
        ">= " + HUGE,
        "٥.١.٢٠ and newer",
        "5.1.20\x00 and newer",
    ],
)
def test_parse_fixed_invalid(text):
    assert parse_fixed(text) is None


@pytest.mark.parametrize(
    "installed,text,expected",
    [
        ("5.1.20", "< 5.1.21", True),
        ("5.1.20", "<5.1.20", False),
        ("5.1.20", "< 5.1.19", False),
        ("5.1.20", "<= 5.1.20", True),
        ("5.1.20", "<=5.1.19", False),
        ("5.1.20", "<= 5.1.21", True),
        ("5.1.20", "≤5.1.20", True),
        ("5.1.20", "≤ 5.1.19", False),
        ("5.1.20", "≤ 5.1.21", True),
        ("5.1.20", "> 5.1.19", True),
        ("5.1.20", ">5.1.20", False),
        ("5.1.20", "> 5.1.21", False),
        ("5.1.20", ">= 5.1.20", True),
        ("5.1.20", ">=5.1.21", False),
        ("5.1.20", ">= 5.1.19", True),
        ("5.1.20", "= 5.1.20", True),
        ("5.1.20", "=5.1.19", False),
        ("5.1.20", "= 5.1.21", False),
        ("5.1.20", "5.1.20", True),
        ("5.1.20", "5.1.19", False),
        ("1024.1.2", "1024.1.2.0", True),
        ("2026.06", "=2026.6.0", True),
        ("5.1.20", "  < 5.1.21  ", True),
        ("5.1.20", "\n<5.1.21\n", True),
        ("5.1.20", ">= 5.0.0, < 5.1.21", True),
        ("5.1.20", ">=5.1.20,<5.1.21", True),
        ("5.1.20", ">=5.1.21,<6.0.0", False),
        ("5.1.20", ">=1.0.0,<5.1.20", False),
        ("5.1.20", ">=1.0.0,<=5.1.20", True),
        ("5.1.20", " >5.1.19 , < 5.1.21 ", True),
        ("5.1.20", "5.0.0 to 5.1.20", True),
        ("5.1.20", "5.1.20 to 6.0.0", True),
        ("5.1.20", "5.0.0 to 5.1.19", False),
        ("5.1.20", "5.1.21 to 6.0.0", False),
        ("5.1.20", "5.0.0  to   6.0.0", True),
        ("5.1.20", "5.0.0\tto\t6.0.0", True),
        ("5.1.20", "6.0.0 to 5.0.0", False),
        ("5.1.20", ">5.1.19,<5.1.21,<=5.1.20", True),
        ("5.1.20", ">5.1.19,<5.1.21,<=5.1.19", False),
        ("1024.2.3.4", ">=1024.2.3.4", True),
        ("1024.2.3.4", "=1024.2.3.4", True),
    ],
)
def test_in_range_readable(installed, text, expected):
    assert in_range(installed, text) is expected


@pytest.mark.parametrize(
    "installed,text",
    [
        ("5.1.20", None),
        ("5.1.20", 123),
        ("5.1.20", b"<5.1.21"),
        ("5.1.20", ""),
        ("5.1.20", "   "),
        ("5.1.20", "N/A"),
        ("5.1.20", "2025.1.4<"),
        ("5.1.20", "< September 5, 2023"),
        ("5.1.20", "< "),
        ("5.1.20", "<5"),
        ("5.1.20", "<5.1.20b1"),
        ("5.1.20", "==5.1.20"),
        ("5.1.20", "=<5.1.20"),
        ("5.1.20", "=>5.1.20"),
        ("5.1.20", "<>5.1.20"),
        ("5.1.20", "< =5.1.20"),
        ("5.1.20", "!<5.1.20"),
        ("5.1.20", "≤≤5.1.20"),
        ("5.1.20", "5.1.20, < 6.0.0"),
        ("5.1.20", "<6.0.0,5.1.20"),
        ("5.1.20", "<6.0.0,"),
        ("5.1.20", ",<6.0.0"),
        ("5.1.20", "<6.0.0,,>1.0.0"),
        ("5.1.20", ","),
        ("5.1.20", "< 6.0.0 and > 1.0.0"),
        ("5.1.20", "<6.0.0 || >1.0.0"),
        ("5.1.20", "≥ 1.0.0"),
        ("5.1.20", "≥1.0.0"),
        ("5.1.20", "5.0.0to6.0.0"),
        ("5.1.20", "5.0.0 to6.0.0"),
        ("5.1.20", "5.0.0to 6.0.0"),
        ("5.1.20", "5.0.0 TO 6.0.0"),
        ("5.1.20", "5.0.0 to 6.0.0 to 7.0.0"),
        ("5.1.20", "to 6.0.0"),
        ("5.1.20", "5.0.0 to"),
        ("5.1.20", "<" + HUGE),
        ("5.1.20", "<5.0.0 " + "a" * 100000),
        ("5.1.20", "<5.1.20\x00"),
        ("5.1.20", "<٥.1.20"),
        ("5", "<6.0.0"),
        (None, "<6.0.0"),
        (123, "<6.0.0"),
        ("5.1.20\n", "<6.0.0"),
        ("٥.١.٢٠", "<6.0.0"),
        ("5.1.20 ", "<6.0.0"),
    ],
)
def test_in_range_unreadable(installed, text):
    assert in_range(installed, text) is None


@pytest.mark.parametrize(
    "installed,ranges,expected",
    [
        ("5.1.20", [("garbage", "5.1.20")], ("not_affected", None)),
        ("5.1.21", [("garbage", "5.1.20")], ("not_affected", None)),
        ("5.1.20", [("garbage", ">= 5.1.20")], ("not_affected", None)),
        ("5.1.20", [("garbage", "5.1.20 and newer")], ("not_affected", None)),
        ("5.1.21", [(">=5.0.0", "5.1.20")], ("not_affected", None)),
        ("5.1.20", [("<=5.1.20", "5.1.20")], ("not_affected", None)),
        ("5.1.19", [("garbage", "5.1.20")], ("unknown", "5.1.20")),
        ("5.1.19", [("<5.1.20", "5.1.20")], ("affected", "5.1.20")),
        ("5.1.19", [("<9.9.9", ">= 5.1.20")], ("affected", "5.1.20")),
        ("5.1.19", [("<9.9.9", "5.1.20 and later")], ("affected", "5.1.20")),
        ("5.1.19", [("<9.9.9", "N/A")], ("affected", None)),
        ("5.1.19", [("<5.0.0", "9.9.9")], ("not_affected", None)),
        ("5.1.19", [(">6.0.0", "9.9.9")], ("not_affected", None)),
        ("5.1.19", [("garbage", "N/A")], ("unknown", None)),
        ("5.1.19", [], ("unknown", None)),
        ("5.1.19", None, ("unknown", None)),
        ("5.1.19", "junk", ("unknown", None)),
        ("5.1.19", 123, ("unknown", None)),
        ("5.1.19", [None], ("unknown", None)),
        ("5.1.19", [("only-one",)], ("unknown", None)),
        ("5.1.19", [(None, None)], ("unknown", None)),
        ("5.1.19", [(123, 456)], ("unknown", None)),
        ("bogus", [("<1.0.0", "9.9.9"), ("x", "5.0.0"), ("x", "N/A")],
         ("unknown", "5.0.0")),
        (None, [("x", "6.0.0"), ("x", "5.0.0")], ("unknown", "5.0.0")),
        ("5.1.20\n", [("x", "6.0.0")], ("unknown", "6.0.0")),
        ("bogus", [("x", "N/A")], ("unknown", None)),
        ("bogus", [], ("unknown", None)),
        ("5.1.19", [("garbage", "5.1.20"), ("<9.9.9", "6.0.0")],
         ("affected", "6.0.0")),
        ("5.1.19", [("<5.0.0", "9.9.9"), ("garbage", "5.1.20")],
         ("unknown", "5.1.20")),
        ("5.1.19", [("<9.9.9", "6.0.0"), ("<9.9.9", "5.1.20")],
         ("affected", "5.1.20")),
        ("5.1.19", [("<9.9.9", "5.1.20"), ("<9.9.9", "6.0.0")],
         ("affected", "5.1.20")),
        ("5.1.19", [("<9.9.9", "6.0.0"), ("<5.1.20", "5.0.0")],
         ("affected", "6.0.0")),
        ("5.1.19", [("garbage", "6.0.0"), ("garbage", "5.1.20")],
         ("unknown", "5.1.20")),
        ("5.1.19", [("<5.0.0", "5.1.20"), (">6.0.0", "9.9.9")],
         ("not_affected", None)),
        ("5.1.19", [("<9.9.9", "6.0.0"), ("garbage", "5.1.20")],
         ("affected", "6.0.0")),
    ],
)
def test_compare_ranges(installed, ranges, expected):
    assert compare_ranges(installed, ranges) == expected


def test_compare_ranges_does_not_mutate_input():
    ranges = [("<9.9.9", "6.0.0"), ("garbage", "5.1.20")]
    snapshot = copy.deepcopy(ranges)
    compare_ranges("5.1.19", ranges)
    assert ranges == snapshot


@pytest.mark.parametrize(
    "installed,fixed,expected",
    [
        ("5.1.19", "5.1.20", ("affected", "5.1.20")),
        ("5.1.20", "5.1.20", ("not_affected", None)),
        ("5.1.21", "5.1.20", ("not_affected", None)),
        ("5.1.19", " 5.1.20 ", ("affected", "5.1.20")),
        ("5.1.19", ">= 5.1.20", ("affected", "5.1.20")),
        ("5.1.19", "5.1.20 and newer", ("affected", "5.1.20")),
        ("5.1.19", "N/A", ("unknown", None)),
        ("5.1.19", None, ("unknown", None)),
        ("5.1.19", 123, ("unknown", None)),
        ("5.1.19", ">5.1.20", ("unknown", None)),
        ("5.1.19", "5", ("unknown", None)),
        ("bogus", "5.1.20", ("unknown", "5.1.20")),
        (None, "5.1.20", ("unknown", "5.1.20")),
        ("bogus", "N/A", ("unknown", None)),
        ("999999999.1", "999999999.2", ("affected", "999999999.2")),
    ],
)
def test_compare_below(installed, fixed, expected):
    assert compare_below(installed, fixed) == expected


def _entry(**kwargs):
    entry = {"status": "affected"}
    entry.update(kwargs)
    return entry


@pytest.mark.parametrize(
    "installed,entries,expected",
    [
        ("5.1.19", [], ("unknown", None)),
        ("5.1.19", None, ("unknown", None)),
        ("5.1.19", "junk", ("unknown", None)),
        ("5.1.19", [None, "x", 123], ("unknown", None)),
        ("5.1.19", [{"version": "0", "lessThan": "5.1.20"}], ("unknown", None)),
        ("5.1.19", [_entry(version="0", lessThan="5.1.20", status="unaffected")],
         ("unknown", None)),
        ("5.1.19", [_entry(version="0", lessThan="5.1.20", status="Affected")],
         ("unknown", None)),
        ("5.1.19", [_entry(version="0", lessThan="5.1.20", status="affected ")],
         ("unknown", None)),
        ("5.1.19", [_entry(version="0", lessThan="5.1.20")],
         ("affected", "5.1.20")),
        ("5.1.20", [_entry(version="0", lessThan="5.1.20")],
         ("not_affected", None)),
        ("5.1.21", [_entry(version="0", lessThan="5.1.20")],
         ("not_affected", None)),
        ("0.1", [_entry(version="0", lessThan="5.1.20")],
         ("affected", "5.1.20")),
        ("5.1.0", [_entry(version="5.1.0", lessThan="5.1.20")],
         ("affected", "5.1.20")),
        ("5.0.9", [_entry(version="5.1.0", lessThan="5.1.20")],
         ("not_affected", None)),
        ("5.1.20", [_entry(version="5.1.0", lessThan="5.1.20")],
         ("not_affected", None)),
        ("5.1.20", [_entry(version="0", lessThanOrEqual="5.1.20")],
         ("affected", None)),
        ("5.1.19", [_entry(version="0", lessThanOrEqual="5.1.20")],
         ("affected", None)),
        ("5.1.21", [_entry(version="0", lessThanOrEqual="5.1.20")],
         ("not_affected", None)),
        ("5.1.20", [_entry(version="5.1.0", lessThanOrEqual="5.1.20")],
         ("affected", None)),
        ("5.1.21", [_entry(version="5.1.0", lessThanOrEqual="5.1.20")],
         ("not_affected", None)),
        ("5.0.9", [_entry(version="5.1.0", lessThanOrEqual="5.1.20")],
         ("not_affected", None)),
        ("5.1.20", [_entry(version="bogus", lessThan="5.1.20")],
         ("not_affected", None)),
        ("5.1.21", [_entry(version="bogus", lessThan="5.1.20")],
         ("not_affected", None)),
        ("5.1.19", [_entry(version="bogus", lessThan="5.1.20")],
         ("unknown", "5.1.20")),
        ("5.1.21", [_entry(lessThan="5.1.20")], ("not_affected", None)),
        ("5.1.19", [_entry(lessThan="5.1.20")], ("unknown", "5.1.20")),
        ("5.1.19", [_entry(version="00", lessThan="5.1.20")],
         ("unknown", "5.1.20")),
        ("5.1.19", [_entry(version=" 0", lessThan="5.1.20")],
         ("unknown", "5.1.20")),
        ("5.1.19", [_entry(version="n/a", lessThan="5.1.20")],
         ("unknown", "5.1.20")),
        ("5.1.19", [_entry(version="*", lessThan="5.1.20")],
         ("unknown", "5.1.20")),
        ("5.1.19", [_entry(version=0, lessThan="5.1.20")],
         ("unknown", "5.1.20")),
        ("5.1.19", [_entry(version="0", lessThan="bogus")], ("unknown", None)),
        ("5.1.19", [_entry(version="0", lessThanOrEqual="bogus")],
         ("unknown", None)),
        ("5.1.19", [_entry(version="5.0.0", lessThan="5.1.20b1")],
         ("unknown", None)),
        ("5.1.19", [_entry(version="0", lessThan="5.1.20",
                            lessThanOrEqual="5.1.21")],
         ("unknown", "5.1.20")),
        ("5.1.20", [_entry(version="0", lessThan="5.1.20",
                            lessThanOrEqual="5.1.21")],
         ("not_affected", None)),
        ("5.1.19", [_entry(version="0", lessThan="bogus",
                            lessThanOrEqual="5.1.21")],
         ("unknown", None)),
        ("5.1.19", [_entry(version="<5.1.20")], ("affected", None)),
        ("5.1.20", [_entry(version="<5.1.20")], ("not_affected", None)),
        ("5.1.20", [_entry(version=">=5.0.0,<=5.1.20")], ("affected", None)),
        ("5.1.20", [_entry(version="4.0.0 to 6.0.0")], ("affected", None)),
        ("5.1.20", [_entry(version="5.1.20")], ("affected", None)),
        ("5.1.19", [_entry(version="5.1.20")], ("not_affected", None)),
        ("5.1.19", [_entry(version="0")], ("unknown", None)),
        ("5.1.19", [_entry(version="bogus")], ("unknown", None)),
        ("5.1.19", [_entry()], ("unknown", None)),
        ("5.1.19", [_entry(version=123, lessThan=456)], ("unknown", None)),
        ("5.1.19", [_entry(version=["0"], lessThan={"x": 1})],
         ("unknown", None)),
        ("5.1.19", [_entry(version="0", lessThan=HUGE)], ("unknown", None)),
        ("0.0.1", [_entry(version="0.0", lessThan="5.1.20")],
         ("affected", "5.1.20")),
    ],
)
def test_compare_cve_single_entry(installed, entries, expected):
    assert compare_cve(installed, entries) == expected


def _same(fix):
    return _entry(version=fix, lessThan=fix)


@pytest.mark.parametrize(
    "installed,entries,expected",
    [
        ("9.1.119", [_same("9.1.120")], ("affected", "9.1.120")),
        ("9.1.120", [_same("9.1.120")], ("not_affected", None)),
        ("9.1.121", [_same("9.1.120")], ("not_affected", None)),
        ("9.0.999", [_same("9.1.120")], ("affected", "9.1.120")),
        ("9.2.0", [_same("9.1.120")], ("not_affected", None)),
        ("9.2.86", [_same("9.2.87"), _same("9.2.87")], ("affected", "9.2.87")),
        ("9.2.87", [_same("9.2.87"), _same("9.2.87")], ("not_affected", None)),
        ("8.9.9", [_same("9.0.118"), _same("10.1.89"), _same("10.2.97")],
         ("affected", "9.0.118")),
        ("9.0.117", [_same("9.0.118"), _same("10.1.89"), _same("10.2.97")],
         ("affected", "9.0.118")),
        ("9.0.118", [_same("9.0.118"), _same("10.1.89"), _same("10.2.97")],
         ("not_affected", None)),
        ("9.0.200", [_same("9.0.118"), _same("10.1.89"), _same("10.2.97")],
         ("not_affected", None)),
        ("9.1.0", [_same("9.0.118"), _same("10.1.89"), _same("10.2.97")],
         ("unknown", "10.1.89")),
        ("10.1.88", [_same("9.0.118"), _same("10.1.89"), _same("10.2.97")],
         ("affected", "10.1.89")),
        ("10.1.89", [_same("9.0.118"), _same("10.1.89"), _same("10.2.97")],
         ("not_affected", None)),
        ("10.1.90", [_same("9.0.118"), _same("10.1.89"), _same("10.2.97")],
         ("not_affected", None)),
        ("10.2.96", [_same("9.0.118"), _same("10.1.89"), _same("10.2.97")],
         ("affected", "10.2.97")),
        ("10.2.97", [_same("9.0.118"), _same("10.1.89"), _same("10.2.97")],
         ("not_affected", None)),
        ("10.3.0", [_same("9.0.118"), _same("10.1.89"), _same("10.2.97")],
         ("not_affected", None)),
        ("10.1.100", [_same("10.1.89"), _same("10.1.120")],
         ("affected", "10.1.120")),
        ("10.1.89", [_same("10.1.89"), _same("10.1.120")],
         ("affected", "10.1.120")),
        ("10.1.120", [_same("10.1.89"), _same("10.1.120")],
         ("not_affected", None)),
        ("9.0.999.1024",
         [_entry(version="9.1.120.1024", lessThan="09.1.120.1024")],
         ("affected", "09.1.120.1024")),
        ("9.0.0", [_entry(version="09.1.120", lessThan="9.1.120")],
         ("affected", "9.1.120")),
    ],
)
def test_compare_cve_same_start_and_end(installed, entries, expected):
    assert compare_cve(installed, entries) == expected


def test_compare_cve_same_line_below_both_is_affected():
    relation, _fixed = compare_cve(
        "10.1.50", [_same("10.1.89"), _same("10.1.120")]
    )
    assert relation == "affected"


@pytest.mark.parametrize(
    "installed,entries,expected",
    [
        ("5.1.19", [_entry(version="bogus", lessThan="5.1.20"),
                    _entry(version="0", lessThan="6.0.0")],
         ("affected", "6.0.0")),
        ("5.1.19", [_entry(version="0", lessThan="5.1.0"),
                    _entry(version="bogus", lessThan="5.1.20")],
         ("unknown", "5.1.20")),
        ("5.1.19", [_entry(version="6.0.0", lessThan="9.9.9"),
                    _entry(version="7.0.0", lessThan="9.9.9")],
         ("not_affected", None)),
        ("5.1.19", [_entry(version="0", lessThan="6.0.0"),
                    _entry(version="0", lessThan="5.1.20")],
         ("affected", "5.1.20")),
        ("5.1.19", [_entry(version="0", lessThanOrEqual="9.9.9"),
                    _entry(version="0", lessThan="6.0.0")],
         ("affected", "6.0.0")),
        ("5.1.19", [_entry(version="0", lessThanOrEqual="9.9.9")],
         ("affected", None)),
        ("9.1.0", [_same("9.0.118"), _same("10.1.89"),
                    _entry(version="0", lessThan="12.0.0")],
         ("affected", "12.0.0")),
        ("8.9.9", [_same("9.0.118"), _same("10.1.89"),
                    _entry(version="bogus", lessThan="8.9.10")],
         ("affected", "9.0.118")),
        ("10.3.0", [_same("10.2.97"), _entry(version="bogus", lessThan="11.0.0")],
         ("unknown", "11.0.0")),
        ("bogus", [_entry(version="0", lessThan="6.0.0"),
                   _entry(version="0", lessThan="5.1.20"),
                   _entry(version="0", lessThanOrEqual="9.9.9"),
                   _entry(version="0", lessThan="1.1.1", status="unaffected")],
         ("unknown", "5.1.20")),
        (None, [_entry(version="0", lessThanOrEqual="9.9.9")], ("unknown", None)),
        ("5.1.20\n", [_entry(version="0", lessThan="6.0.0")],
         ("unknown", "6.0.0")),
    ],
)
def test_compare_cve_combined(installed, entries, expected):
    assert compare_cve(installed, entries) == expected


def test_compare_cve_does_not_mutate_input():
    entries = [_entry(version="0", lessThan="5.1.20"), _same("9.1.120")]
    snapshot = copy.deepcopy(entries)
    compare_cve("5.1.19", entries)
    assert entries == snapshot
