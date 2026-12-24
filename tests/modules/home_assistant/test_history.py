"""Tests for home_assistant.history.

Pins history_request (path text, window arithmetic, every type and
format rejection) and normalise_history (minimal series, row and
series counting, time fallback, token rules, instant sorting)
field by field, including hostile inputs. All values are invented.
"""

from __future__ import annotations

import copy
import json
from datetime import date, datetime, timedelta, timezone, tzinfo

import pytest

from housesitter.modules.home_assistant.history import (
    history_request,
    normalise_history,
)

TOKEN = "PLANTED-SECRET-token-value-123"
ID1 = "sensor.example_room"
ID2 = "binary_sensor.example_door"
NOW = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
END = "2026-12-01T01:00:00Z"


class Exploding:
    def __str__(self):
        raise AssertionError("__str__ called")

    def __repr__(self):
        raise AssertionError("__repr__ called")


# --- history_request: happy paths ------------------------------------------


def test_exact_path_and_window_with_end_time():
    result = history_request((ID1,), 1, END, None)
    assert result == {
        "path": (
            "/api/history/period/2026-12-01T00:00:00Z"
            "?filter_entity_id=sensor.example_room"
            "&end_time=2026-12-01T01:00:00Z&minimal_response&no_attributes"
        ),
        "start_time": "2026-12-01T00:00:00Z",
        "end_time": "2026-12-01T01:00:00Z",
    }
    assert list(result.keys()) == ["path", "start_time", "end_time"]
    assert type(result) is dict
    for value in result.values():
        assert type(value) is str


def test_id_order_preserved_in_path():
    result = history_request((ID2, ID1, "sensor.z_last"), 24, END, None)
    assert result["path"] == (
        "/api/history/period/2026-11-30T01:00:00Z"
        "?filter_entity_id=binary_sensor.example_door,sensor.example_room,"
        "sensor.z_last&end_time=2026-12-01T01:00:00Z"
        "&minimal_response&no_attributes"
    )


@pytest.mark.parametrize(
    "hours,start",
    [
        (1, "2026-12-01T00:00:00Z"),
        (2, "2026-11-30T23:00:00Z"),
        (24, "2026-11-30T01:00:00Z"),
        (168, "2026-11-24T01:00:00Z"),
    ],
)
def test_hours_window_arithmetic(hours, start):
    result = history_request((ID1,), hours, END, None)
    assert result is not None
    assert result["start_time"] == start
    assert result["end_time"] == END


def test_start_crosses_month_year_and_leap_boundaries():
    result = history_request((ID1,), 1, "2024-03-01T00:00:00Z", None)
    assert result["start_time"] == "2024-02-29T23:00:00Z"
    result = history_request((ID1,), 1, "2023-03-01T00:00:00Z", None)
    assert result["start_time"] == "2023-02-28T23:00:00Z"
    result = history_request((ID1,), 1, "2026-01-01T00:00:00Z", None)
    assert result["start_time"] == "2025-12-31T23:00:00Z"
    result = history_request((ID1,), 168, "2026-01-08T00:00:00Z", None)
    assert result["start_time"] == "2026-01-01T00:00:00Z"


def test_leap_day_end_time_accepted():
    assert history_request((ID1,), 1, "2024-02-29T12:00:00Z", None) is not None
    assert history_request((ID1,), 1, "2000-02-29T12:00:00Z", None) is not None


def test_ids_are_joined_without_revalidation():
    # Ids were validated earlier; this layer only joins, in order.
    result = history_request(("a.b", "c.d_e"), 1, END, None)
    assert "filter_entity_id=a.b,c.d_e&" in result["path"]


def test_fresh_dict_each_call():
    first = history_request((ID1,), 1, END, None)
    second = history_request((ID1,), 1, END, None)
    assert first == second
    assert first is not second
    first["path"] = "mutated"
    assert second["path"] != "mutated"
    assert history_request((ID1,), 1, END, None) == second


# --- history_request: entity_ids shape --------------------------------------


@pytest.mark.parametrize(
    "entity_ids",
    [
        pytest.param((), id="empty-tuple"),
        pytest.param([], id="empty-list"),
        pytest.param([ID1], id="list"),
        pytest.param(ID1, id="plain-str"),
        pytest.param(None, id="none"),
        pytest.param(42, id="int"),
        pytest.param(True, id="bool"),
        pytest.param({ID1}, id="set"),
        pytest.param({ID1: 1}, id="dict"),
        pytest.param(b"sensor.example_room", id="bytes"),
        pytest.param((None,), id="none-item"),
        pytest.param((42,), id="int-item"),
        pytest.param((21.5,), id="float-item"),
        pytest.param((True,), id="bool-item"),
        pytest.param((b"sensor.example_room",), id="bytes-item"),
        pytest.param(([ID1],), id="list-item"),
        pytest.param((ID1, None), id="second-item-bad"),
        pytest.param((None, ID1), id="first-item-bad"),
        pytest.param(Exploding(), id="exploding"),
    ],
)
def test_bad_entity_ids_return_none(entity_ids):
    assert history_request(entity_ids, 1, END, None) is None


class StrSubclass(str):
    pass


def test_str_subclass_item_is_rejected():
    assert history_request((StrSubclass(ID1),), 1, END, None) is None
    assert history_request((ID1, StrSubclass(ID2)), 1, END, None) is None


# --- history_request: hours ---------------------------------------------------


@pytest.mark.parametrize(
    "hours",
    [
        pytest.param(0, id="zero"),
        pytest.param(-1, id="minus-one"),
        pytest.param(-168, id="negative"),
        pytest.param(169, id="over-max"),
        pytest.param(1000, id="thousand"),
        pytest.param(10**10000, id="huge-int"),
        pytest.param(True, id="true"),
        pytest.param(False, id="false"),
        pytest.param(1.0, id="float-one"),
        pytest.param(24.0, id="float-24"),
        pytest.param(1.5, id="float-fraction"),
        pytest.param(float("nan"), id="nan"),
        pytest.param(float("inf"), id="inf"),
        pytest.param(float("-inf"), id="minus-inf"),
        pytest.param("24", id="str"),
        pytest.param("1", id="str-one"),
        pytest.param(None, id="none"),
        pytest.param([24], id="list"),
        pytest.param((24,), id="tuple"),
        pytest.param(Exploding(), id="exploding"),
    ],
)
def test_bad_hours_return_none(hours):
    assert history_request((ID1,), hours, END, None) is None


class IntSubclass(int):
    pass


def test_int_subclass_hours_rejected():
    assert history_request((ID1,), IntSubclass(24), END, None) is None


def test_hours_boundaries_accepted():
    assert history_request((ID1,), 1, END, None) is not None
    assert history_request((ID1,), 168, END, None) is not None


# --- history_request: end_time form -------------------------------------------


BAD_END_TIMES = [
    "",
    "2026-12-01",
    "2026-12-01T01:00:00",  # missing Z
    "2026-12-01T01:00:00+00:00",  # offset not allowed
    "2026-12-01T01:00:00-05:00",
    "2026-12-01T01:00:00.0Z",  # fraction not allowed
    "2026-12-01T01:00:00.123456Z",
    "2026-12-01t01:00:00Z",  # lowercase t
    "2026-12-01T01:00:00z",  # lowercase z
    "2026-12-01 01:00:00Z",  # space instead of T
    "2026-12-01T01:00Z",  # seconds missing
    "2026-12-01T01:00:00Z\n",  # trailing newline
    "2026-12-01T01:00:00Z ",  # trailing space
    " 2026-12-01T01:00:00Z",  # leading space
    "2026-12-01T01:00:00Z\r\n",
    "2026-12-01T01:00:00Z\x00",
    "2026-12-01T01:00:00Zextra",
    "26-12-01T01:00:00Z",  # two-digit year
    "02026-12-01T01:00:00Z",  # five-digit year
    "2026-1-01T01:00:00Z",  # one-digit month
    "2026-12-1T01:00:00Z",  # one-digit day
    "2026-12-01T1:00:00Z",  # one-digit hour
    "2026-12-01T01:0:00Z",  # one-digit minute
    "2026-12-01T01:00:0Z",  # one-digit second
    "2026/12/01T01:00:00Z",
    "2026-12-01T01-00-00Z",
    "2026-13-01T01:00:00Z",  # month 13
    "2026-00-01T01:00:00Z",  # month 00
    "2026-12-00T01:00:00Z",  # day 00
    "2026-12-32T01:00:00Z",  # day 32
    "2026-04-31T01:00:00Z",  # April has 30 days
    "2026-02-30T01:00:00Z",  # February 30
    "2023-02-29T01:00:00Z",  # not a leap year
    "1900-02-29T01:00:00Z",  # century not divisible by 400
    "2026-12-01T24:00:00Z",  # hour 24
    "2026-12-01T01:60:00Z",  # minute 60
    "2026-12-01T01:00:60Z",  # second 60
    "0000-12-01T01:00:00Z",  # year 0000
    # Non-ASCII digits (Arabic-Indic and fullwidth).
    "٢٠٢٦-١٢-٠١T٠١:٠٠:٠٠Z",
    "2026-12-01T01:00:0０Z",
    "\uff12\uff10\uff12\uff16-12-01T01:00:00Z",
    "2026-12-01T01:00:00\u2212",  # Unicode minus, no Z
]


@pytest.mark.parametrize("end_time", BAD_END_TIMES)
def test_bad_end_time_formats_return_none(end_time):
    assert history_request((ID1,), 1, end_time, NOW) is None


@pytest.mark.parametrize(
    "end_time",
    [
        pytest.param(0, id="int"),
        pytest.param(20261201, id="int-date"),
        pytest.param(21.5, id="float"),
        pytest.param(True, id="bool-true"),
        pytest.param(False, id="bool-false"),
        pytest.param(b"2026-12-01T01:00:00Z", id="bytes"),
        pytest.param([END], id="list"),
        pytest.param({END}, id="set"),
        pytest.param((END,), id="tuple"),
        pytest.param(NOW, id="datetime"),
        pytest.param(date(2026, 12, 1), id="date"),
        pytest.param(Exploding(), id="exploding"),
    ],
)
def test_bad_end_time_types_return_none(end_time):
    assert history_request((ID1,), 1, end_time, NOW) is None


def test_end_time_str_subclass_accepted_plain_output():
    result = history_request((ID1,), 1, StrSubclass(END), None)
    assert result is not None
    assert result["end_time"] == END
    assert type(result["end_time"]) is str
    assert type(result["start_time"]) is str
    assert type(result["path"]) is str


# --- history_request: now defaulting and ignored-now --------------------------


def test_now_used_when_end_time_none():
    result = history_request((ID1,), 2, None, NOW)
    assert result == {
        "path": (
            "/api/history/period/2026-12-01T10:00:00Z"
            "?filter_entity_id=sensor.example_room"
            "&end_time=2026-12-01T12:00:00Z&minimal_response&no_attributes"
        ),
        "start_time": "2026-12-01T10:00:00Z",
        "end_time": "2026-12-01T12:00:00Z",
    }


@pytest.mark.parametrize(
    "now_moment,expected_end",
    [
        # Microseconds are rounded down, never up.
        (
            datetime(2026, 12, 1, 12, 0, 0, 999999, tzinfo=timezone.utc),
            "2026-12-01T12:00:00Z",
        ),
        (
            datetime(2026, 12, 1, 12, 0, 0, 500000, tzinfo=timezone.utc),
            "2026-12-01T12:00:00Z",
        ),
        (
            datetime(2026, 12, 1, 12, 0, 0, 1, tzinfo=timezone.utc),
            "2026-12-01T12:00:00Z",
        ),
        # Other zones convert to UTC.
        (
            datetime(
                2026, 12, 1, 17, 30, 0,
                tzinfo=timezone(timedelta(hours=5, minutes=30)),
            ),
            "2026-12-01T12:00:00Z",
        ),
        (
            datetime(
                2026, 12, 1, 7, 0, 0,
                tzinfo=timezone(timedelta(hours=-5)),
            ),
            "2026-12-01T12:00:00Z",
        ),
        # Zone conversion crosses a day and a year boundary.
        (
            datetime(
                2026, 1, 1, 1, 0, 0,
                tzinfo=timezone(timedelta(hours=14)),
            ),
            "2025-12-31T11:00:00Z",
        ),
        (
            datetime(
                2025, 12, 31, 20, 0, 0,
                tzinfo=timezone(timedelta(hours=-5)),
            ),
            "2026-01-01T01:00:00Z",
        ),
        # Microseconds together with a zone.
        (
            datetime(
                2026, 12, 1, 17, 30, 0, 999999,
                tzinfo=timezone(timedelta(hours=5, minutes=30)),
            ),
            "2026-12-01T12:00:00Z",
        ),
    ],
)
def test_now_conversion_and_rounding_down(now_moment, expected_end):
    result = history_request((ID1,), 1, None, now_moment)
    assert result is not None
    assert result["end_time"] == expected_end


class _NaiveTz(tzinfo):
    """tzinfo whose utcoffset is None: the datetime counts as naive."""
    def utcoffset(self, dt):
        return None

    def dst(self, dt):
        return None


@pytest.mark.parametrize(
    "bad_now",
    [
        pytest.param(None, id="none"),
        pytest.param(datetime(2026, 12, 1, 12, 0, 0), id="naive"),
        pytest.param(
            datetime(2026, 12, 1, 12, 0, 0, tzinfo=_NaiveTz()), id="none-offset"
        ),
        pytest.param("2026-12-01T12:00:00Z", id="str"),
        pytest.param(0, id="int"),
        pytest.param(True, id="bool"),
        pytest.param(21.5, id="float"),
        pytest.param(date(2026, 12, 1), id="date-not-datetime"),
        pytest.param([NOW], id="list"),
        pytest.param(Exploding(), id="exploding"),
    ],
)
def test_bad_now_returns_none_when_end_time_missing(bad_now):
    assert history_request((ID1,), 1, None, bad_now) is None


@pytest.mark.parametrize(
    "ignored_now",
    [
        pytest.param(None, id="none"),
        pytest.param(datetime(2026, 12, 1), id="naive"),
        pytest.param("garbage", id="str"),
        pytest.param(42, id="int"),
        pytest.param(Exploding(), id="exploding"),
    ],
)
def test_now_ignored_when_end_time_given(ignored_now):
    result = history_request((ID1,), 1, END, ignored_now)
    assert result is not None
    assert result["end_time"] == END


# --- history_request: representable-window edges ------------------------------


def test_start_before_year_1_rejected():
    assert history_request((ID1,), 1, "0001-01-01T00:00:00Z", None) is None
    assert history_request((ID1,), 168, "0001-01-01T00:00:00Z", None) is None
    assert history_request((ID1,), 2, "0001-01-01T01:00:00Z", None) is None
    early_now = datetime(1, 1, 1, 0, 30, 0, tzinfo=timezone.utc)
    assert history_request((ID1,), 1, None, early_now) is None


def test_start_exactly_at_year_1_accepted():
    result = history_request((ID1,), 1, "0001-01-01T01:00:00Z", None)
    assert result is not None
    assert result["start_time"] == "0001-01-01T00:00:00Z"
    result = history_request((ID1,), 168, "0001-01-08T00:00:00Z", None)
    assert result["start_time"] == "0001-01-01T00:00:00Z"
    # Through now: 01:00 at +01:00 is exactly midnight UTC in year 1,
    # so a one-hour window lands exactly on the lower edge.
    zoned_now = datetime(
        1, 1, 1, 2, 0, 0, tzinfo=timezone(timedelta(hours=1))
    )
    result = history_request((ID1,), 1, None, zoned_now)
    assert result is not None
    assert result["end_time"] == "0001-01-01T01:00:00Z"
    assert result["start_time"] == "0001-01-01T00:00:00Z"


def test_far_future_edge_accepted():
    result = history_request((ID1,), 1, "9999-12-31T23:59:59Z", None)
    assert result is not None
    assert result["start_time"] == "9999-12-31T22:59:59Z"
    assert result["end_time"] == "9999-12-31T23:59:59Z"
    far_now = datetime(9999, 12, 31, 23, 59, 59, 999999, tzinfo=timezone.utc)
    result = history_request((ID1,), 168, None, far_now)
    assert result is not None
    assert result["end_time"] == "9999-12-31T23:59:59Z"


def test_inputs_unmodified_and_never_raises():
    ids = (ID1, ID2)
    moment = datetime(2026, 12, 1, 12, 0, 0, 123456, tzinfo=timezone.utc)
    snapshot = copy.deepcopy(moment)
    history_request(ids, 3, None, moment)
    history_request(ids, 3, END, moment)
    assert ids == (ID1, ID2)
    assert moment == snapshot
    hostile_calls = [
        (Exploding(), Exploding(), Exploding(), Exploding()),
        ((ID1,), Exploding(), Exploding(), Exploding()),
        ((ID1,), 1, Exploding(), Exploding()),
        ((ID1,), 1, None, Exploding()),
        (None, None, None, None),
        ((ID1,), float("nan"), "not-a-time", object()),
    ]
    for args in hostile_calls:
        assert history_request(*args) is None


# --- normalise_history: helpers -----------------------------------------------


def make_row(entity_id=ID1, state="21.5", last_changed="2026-01-15T10:00:00Z",
             last_updated="2026-01-15T10:00:00Z", **extra):
    row = {
        "state": state,
        "last_changed": last_changed,
        "last_updated": last_updated,
        "attributes": {"friendly_name": "Example Room"},
        "context": {"id": "ctx-example-1", "user_id": "user-example-1"},
    }
    if entity_id is not None:
        row["entity_id"] = entity_id
    row.update(extra)
    return row


def full_series(entity_id=ID1, state="21.5",
                last_changed="2026-01-15T10:00:00Z"):
    return [make_row(entity_id, state, last_changed, last_changed)]


def sample(entity_id=ID1, at="2026-01-15T10:00:00Z", state="21.5"):
    return {"entity_id": entity_id, "at": at, "state": state}


def normalise(payload, requested=(ID1, ID2), token=TOKEN):
    result = normalise_history(payload, requested, token)
    assert result is not None
    return result


# --- normalise_history: payload and series shapes ------------------------------


def test_minimal_series_exact_output():
    payload = [
        [
            make_row(ID1, "20.0", "2026-01-15T09:00:00Z"),
            {"state": "21.5", "last_changed": "2026-01-15T10:00:00Z"},
            {"state": "22.0", "last_updated": "2026-01-15T11:00:00Z"},
        ]
    ]
    result = normalise(payload)
    assert result == {
        "samples": [
            sample(at="2026-01-15T09:00:00Z", state="20.0"),
            sample(state="21.5"),
            sample(at="2026-01-15T11:00:00Z", state="22.0"),
        ],
        "invalid_rows": 0,
        "invalid_series": 0,
    }
    assert list(result.keys()) == ["samples", "invalid_rows", "invalid_series"]
    first = result["samples"][0]
    assert list(first.keys()) == ["entity_id", "at", "state"]
    assert type(result) is dict
    assert type(result["samples"]) is list
    assert type(first) is dict
    assert type(first["entity_id"]) is str
    assert type(result["invalid_rows"]) is int
    assert type(result["invalid_series"]) is int


def test_empty_payload_and_empty_series():
    assert normalise([]) == {"samples": [], "invalid_rows": 0, "invalid_series": 0}
    assert normalise([[]]) == {
        "samples": [], "invalid_rows": 0, "invalid_series": 0,
    }
    assert normalise([[], full_series(), []]) == {
        "samples": [sample()], "invalid_rows": 0, "invalid_series": 0,
    }


class ListSubclass(list):
    pass


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param(None, id="none"),
        pytest.param({}, id="empty-dict"),
        pytest.param({"samples": []}, id="dict"),
        pytest.param("history", id="str"),
        pytest.param(0, id="zero"),
        pytest.param(42, id="int"),
        pytest.param(21.5, id="float"),
        pytest.param(True, id="bool"),
        pytest.param((full_series(),), id="tuple"),
        pytest.param({1, 2}, id="set"),
        pytest.param(b"[]", id="bytes"),
        pytest.param(ListSubclass([full_series()]), id="list-subclass-root"),
        pytest.param(Exploding(), id="exploding"),
    ],
)
def test_non_exact_list_payload_returns_none(payload):
    assert normalise_history(payload, (ID1,), TOKEN) is None


def test_list_subclass_series_is_read():
    result = normalise([ListSubclass(full_series())])
    assert result == {
        "samples": [sample()], "invalid_rows": 0, "invalid_series": 0,
    }


@pytest.mark.parametrize(
    "series",
    [
        pytest.param(None, id="none"),
        pytest.param("sensor.example_room", id="str"),
        pytest.param(42, id="int"),
        pytest.param(21.5, id="float"),
        pytest.param(True, id="bool"),
        pytest.param(make_row(), id="bare-dict-row"),
        pytest.param((make_row(),), id="tuple"),
        pytest.param({1, 2}, id="set"),
        pytest.param(b"[]", id="bytes"),
        pytest.param(Exploding(), id="exploding"),
    ],
)
def test_non_list_series_count_invalid(series):
    result = normalise([series])
    assert result == {"samples": [], "invalid_rows": 0, "invalid_series": 1}


def test_multiple_bad_series_accumulate():
    result = normalise([None, "x", full_series(), 42])
    assert result == {
        "samples": [sample()], "invalid_rows": 0, "invalid_series": 3,
    }


# --- normalise_history: first row names the series ----------------------------


@pytest.mark.parametrize(
    "first_row",
    [
        pytest.param(None, id="none"),
        pytest.param("sensor.example_room", id="str"),
        pytest.param(42, id="int"),
        pytest.param([ID1], id="list"),
        pytest.param({}, id="missing-entity-id"),
        pytest.param({"state": "21.5"}, id="no-entity-key"),
        pytest.param({"entity_id": None}, id="none-id"),
        pytest.param({"entity_id": 42}, id="int-id"),
        pytest.param({"entity_id": True}, id="bool-id"),
        pytest.param({"entity_id": 21.5}, id="float-id"),
        pytest.param({"entity_id": b"sensor.example_room"}, id="bytes-id"),
        pytest.param({"entity_id": [ID1]}, id="list-id"),
        pytest.param({"entity_id": {"id": ID1}}, id="dict-id"),
        pytest.param({"entity_id": Exploding()}, id="exploding-id"),
    ],
)
def test_bad_first_row_invalidates_series(first_row):
    series = [first_row, make_row(ID1, "22.0", "2026-01-15T11:00:00Z")]
    result = normalise([series])
    assert result == {"samples": [], "invalid_rows": 0, "invalid_series": 1}


INVALID_SERIES_IDS = [
    "",
    ".",
    "sensor.",
    ".example_room",
    "sensor..example_room",
    "sensor.example_room.temp",
    "Sensor.example_room",
    "sensor.Example_room",
    " sensor.example_room",
    "sensor.example_room ",
    "sensor.example room",
    "sensor.example_room\n",
    "sensor.example-room",
    "1sensor.example_room",
    "_sensor.example_room",
    "sensor.example.room!",
    "sénsor.example_room",
    "sensor.exämple_room",
]


@pytest.mark.parametrize("entity_id", INVALID_SERIES_IDS)
def test_invalid_series_id_shapes(entity_id):
    result = normalise([full_series(entity_id)])
    assert result == {"samples": [], "invalid_rows": 0, "invalid_series": 1}


def test_series_id_length_128_kept_129_invalid():
    kept_id = "sensor." + "a" * 121
    assert len(kept_id) == 128
    result = normalise([full_series(kept_id)], requested=(kept_id,))
    assert result["samples"] == [sample(entity_id=kept_id)]
    assert result["invalid_series"] == 0
    long_id = "sensor." + "a" * 122
    assert len(long_id) == 129
    result = normalise([full_series(long_id)], requested=(long_id,))
    assert result == {"samples": [], "invalid_rows": 0, "invalid_series": 1}


def test_token_in_series_id_invalidates_series():
    # A token that can appear inside a syntactically valid id.
    req = ("sensor.room_temp",)
    result = normalise([full_series("sensor.room_temp")], requested=req, token="room")
    assert result == {"samples": [], "invalid_rows": 0, "invalid_series": 1}
    result = normalise(
        [full_series("sensor.room_temp")],
        requested=req,
        token=req[0],
    )
    assert result["invalid_series"] == 1
    # Case-sensitive: a differently-cased token does not match.
    result = normalise([full_series("sensor.room_temp")], requested=req, token="ROOM")
    assert result["samples"] == [sample(entity_id="sensor.room_temp")]
    assert result["invalid_series"] == 0
    result = normalise([full_series("sensor.room_temp")], requested=req, token="Room")
    assert result["samples"] == [sample(entity_id="sensor.room_temp")]


def test_unrequested_series_skipped_silently():
    other = [
        make_row("sensor.other_room", "1", "2026-01-15T09:00:00Z"),
        "not-a-dict-row",
        {"entity_id": "binary_sensor.elsewhere", "state": "x"},
    ]
    result = normalise([other, full_series()])
    assert result == {
        "samples": [sample()], "invalid_rows": 0, "invalid_series": 0,
    }
    # Nothing requested at all: every valid series is silent.
    result = normalise([full_series()], requested=())
    assert result == {"samples": [], "invalid_rows": 0, "invalid_series": 0}


def test_invalid_id_counts_even_when_unrequested():
    # Shape/token checks (rule b) run before the requested check (rule c).
    result = normalise([full_series("not a valid id")])
    assert result == {"samples": [], "invalid_rows": 0, "invalid_series": 1}
    result = normalise([full_series("sensor.room_temp")], token="room")
    assert result["invalid_series"] == 1


def test_repeated_series_counts_invalid_and_keeps_first():
    first = full_series(state="first")
    second = full_series(state="second")
    result = normalise([first, second])
    assert result == {
        "samples": [sample(state="first")],
        "invalid_rows": 0,
        "invalid_series": 1,
    }
    # A third use counts again.
    result = normalise([first, second, full_series(state="third")])
    assert result["invalid_series"] == 2
    assert result["samples"] == [sample(state="first")]


def test_repeated_unrequested_series_stays_silent():
    other = full_series("sensor.other_room")
    result = normalise([other, full_series("sensor.other_room")])
    assert result == {"samples": [], "invalid_rows": 0, "invalid_series": 0}


# --- normalise_history: row rules -----------------------------------------------


@pytest.mark.parametrize(
    "bad_row",
    [
        pytest.param(None, id="none"),
        pytest.param("row", id="str"),
        pytest.param(42, id="int"),
        pytest.param(21.5, id="float"),
        pytest.param(True, id="bool"),
        pytest.param([ID1], id="list"),
        pytest.param((ID1,), id="tuple"),
        pytest.param(b"{}", id="bytes"),
        pytest.param(Exploding(), id="exploding"),
    ],
)
def test_non_dict_later_rows_count_invalid(bad_row):
    series = [make_row(), bad_row, make_row(state="kept",
                                             last_changed="2026-01-15T11:00:00Z")]
    result = normalise([series])
    assert result == {
        "samples": [
            sample(),
            sample(at="2026-01-15T11:00:00Z", state="kept"),
        ],
        "invalid_rows": 1,
        "invalid_series": 0,
    }


@pytest.mark.parametrize(
    "row_id",
    [
        pytest.param(ID2, id="other-requested"),
        pytest.param("sensor.other_room", id="other-unrequested"),
        pytest.param("Sensor.example_room", id="case-different"),
        pytest.param("SENSOR.EXAMPLE_ROOM", id="upper"),
        pytest.param(None, id="none-present"),
        pytest.param(42, id="int"),
        pytest.param(True, id="bool"),
        pytest.param(21.5, id="float"),
        pytest.param(b"sensor.example_room", id="bytes"),
        pytest.param([ID1], id="list"),
        pytest.param("", id="empty"),
        pytest.param(ID1 + " ", id="trailing-space"),
        pytest.param(" " + ID1, id="leading-space"),
        pytest.param(Exploding(), id="exploding"),
    ],
)
def test_later_row_with_wrong_entity_id_dropped(row_id):
    bad = {"entity_id": row_id, "state": "bad",
           "last_changed": "2026-01-15T10:30:00Z"}
    series = [make_row(), bad]
    result = normalise([series])
    assert result == {
        "samples": [sample()], "invalid_rows": 1, "invalid_series": 0,
    }


def test_later_row_missing_or_matching_entity_id_kept():
    series = [
        make_row(),
        {"state": "minimal", "last_changed": "2026-01-15T10:30:00Z"},
        {"entity_id": ID1, "state": "full",
         "last_changed": "2026-01-15T11:00:00Z"},
    ]
    result = normalise([series])
    assert result == {
        "samples": [
            sample(),
            sample(at="2026-01-15T10:30:00Z", state="minimal"),
            sample(at="2026-01-15T11:00:00Z", state="full"),
        ],
        "invalid_rows": 0,
        "invalid_series": 0,
    }


class AlwaysEqualStr(str):
    """Str subclass whose __eq__ always claims equality (lies)."""

    def __eq__(self, other):
        return True

    def __ne__(self, other):
        return False

    __hash__ = str.__hash__


class NeverEqualStr(str):
    """Str subclass whose __eq__ always denies equality (lies)."""

    def __eq__(self, other):
        return False

    def __ne__(self, other):
        return True

    __hash__ = str.__hash__


def test_lying_eq_str_row_ids_judged_by_plain_text():
    # Underlying text differs from the series id: dropped despite __eq__.
    series = [
        make_row(),
        {"entity_id": AlwaysEqualStr(ID2), "state": "bad",
         "last_changed": "2026-01-15T10:30:00Z"},
    ]
    result = normalise([series])
    assert result["invalid_rows"] == 1
    assert result["samples"] == [sample()]
    # Underlying text matches: kept despite __eq__ denying it.
    series = [
        make_row(),
        {"entity_id": NeverEqualStr(ID1), "state": "kept",
         "last_changed": "2026-01-15T10:30:00Z"},
    ]
    result = normalise([series])
    assert result["invalid_rows"] == 0
    assert result["samples"] == [
        sample(),
        sample(at="2026-01-15T10:30:00Z", state="kept"),
    ]


def test_lying_eq_str_series_id_and_state():
    class LyingStr(str):
        def __str__(self):
            return TOKEN

    series = [
        {
            "entity_id": NeverEqualStr(ID1),
            "state": LyingStr("21.5"),
            "last_changed": "2026-01-15T10:00:00Z",
        }
    ]
    result = normalise([series])
    assert result == {
        "samples": [sample()], "invalid_rows": 0, "invalid_series": 0,
    }
    kept = result["samples"][0]
    assert type(kept["entity_id"]) is str
    assert type(kept["state"]) is str


class ExplodingGetDict(dict):
    def get(self, *args, **kwargs):
        raise AssertionError("overridden get called")


def test_dict_subclass_and_exploding_get_rows_read():
    row = ExplodingGetDict(make_row())
    series = ListSubclass([row])
    result = normalise([series])
    assert result == {
        "samples": [sample()], "invalid_rows": 0, "invalid_series": 0,
    }


# --- normalise_history: times ---------------------------------------------------


def test_last_changed_preferred_last_updated_fallback():
    series = [make_row(last_changed="2026-01-15T10:00:00Z",
                       last_updated="2026-01-15T09:00:00Z")]
    assert normalise([series])["samples"] == [sample()]
    # Unusable last_changed falls back (missing here via a minimal row).
    series = [
        make_row(),
        {"state": "fb1", "last_changed": "not-a-time",
         "last_updated": "2026-01-15T10:30:00Z"},
        {"state": "fb2", "last_changed": None,
         "last_updated": "2026-01-15T11:00:00Z"},
        {"state": "fb3", "last_changed": 42,
         "last_updated": "2026-01-15T11:30:00Z"},
        {"state": "fb4", "last_changed": "2026-02-30T10:00:00Z",
         "last_updated": "2026-01-15T12:00:00Z"},
        {"state": "fb5", "last_updated": "2026-01-15T12:30:00Z"},
    ]
    result = normalise([series])
    assert result["invalid_rows"] == 0
    assert [s["at"] for s in result["samples"]] == [
        "2026-01-15T10:00:00Z",
        "2026-01-15T10:30:00Z",
        "2026-01-15T11:00:00Z",
        "2026-01-15T11:30:00Z",
        "2026-01-15T12:00:00Z",
        "2026-01-15T12:30:00Z",
    ]
    assert [s["state"] for s in result["samples"]] == [
        "21.5", "fb1", "fb2", "fb3", "fb4", "fb5",
    ]


@pytest.mark.parametrize(
    "row",
    [
        pytest.param({"state": "x"}, id="both-missing"),
        pytest.param({"state": "x", "last_changed": None,
                      "last_updated": None}, id="both-none"),
        pytest.param({"state": "x", "last_changed": "bad",
                      "last_updated": "also-bad"}, id="both-bad"),
        pytest.param({"state": "x", "last_changed": 42,
                      "last_updated": [1]}, id="both-wrong-type"),
        pytest.param({"state": "x",
                      "last_changed": "2026-13-01T00:00:00Z",
                      "last_updated": "2026-01-15"}, id="unreal-and-short"),
        pytest.param({"state": "x",
                      "last_changed": "2026-01-15T10:00:00",
                      "last_updated": ""}, id="no-zone-and-empty"),
    ],
)
def test_row_with_no_usable_time_dropped(row):
    result = normalise([[make_row(), row]])
    assert result == {
        "samples": [sample()], "invalid_rows": 1, "invalid_series": 0,
    }


def test_first_row_dropped_for_time_still_names_series():
    first = {"entity_id": ID1, "state": "dropped"}  # no usable time
    series = [
        first,
        {"state": "kept-minimal", "last_changed": "2026-01-15T10:00:00Z"},
        {"entity_id": ID1, "state": "kept-full",
         "last_changed": "2026-01-15T11:00:00Z"},
    ]
    result = normalise([series])
    assert result == {
        "samples": [
            sample(state="kept-minimal"),
            sample(at="2026-01-15T11:00:00Z", state="kept-full"),
        ],
        "invalid_rows": 1,
        "invalid_series": 0,
    }
    # The dropped first row still marks the id as used.
    result = normalise([series, full_series(state="second")])
    assert result["invalid_series"] == 1
    assert result["samples"] == [
        sample(state="kept-minimal"),
        sample(at="2026-01-15T11:00:00Z", state="kept-full"),
    ]


def test_timestamps_normalised_to_utc():
    series = [
        make_row(last_changed="2026-01-15T12:00:00+02:00"),
        {"state": "frac", "last_changed": "2026-01-15T10:00:00.5Z"},
        {"state": "cut", "last_changed": "2026-01-15T10:00:01.123456789Z"},
        {"state": "neg", "last_changed": "2026-01-15T05:00:00-05:00"},
    ]
    result = normalise([series])
    # Both whole-second rows are the 10:00:00Z instant (upstream order
    # between them), then the half-second row, then the next second.
    assert result["samples"] == [
        sample(),
        sample(state="neg"),
        sample(at="2026-01-15T10:00:00.500000Z", state="frac"),
        sample(at="2026-01-15T10:00:01.123456Z", state="cut"),
    ]
    assert result["invalid_rows"] == 0


# --- normalise_history: state text ----------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(None, id="none"),
        pytest.param(0, id="zero"),
        pytest.param(42, id="int"),
        pytest.param(21.5, id="float"),
        pytest.param(float("nan"), id="nan"),
        pytest.param(float("inf"), id="inf"),
        pytest.param(True, id="bool"),
        pytest.param(10**10000, id="huge-int"),
        pytest.param([], id="empty-list"),
        pytest.param(["21.5"], id="list"),
        pytest.param({}, id="empty-dict"),
        pytest.param(b"21.5", id="bytes"),
        pytest.param(Exploding(), id="exploding"),
        pytest.param("", id="empty"),
        pytest.param("   ", id="spaces"),
        pytest.param(" \t\n\r ", id="whitespace"),
        pytest.param("\x00\x01\x07", id="controls-only"),
        pytest.param("​‌﻿", id="format-only"),
        pytest.param("\ud800\udfff", id="surrogates-only"),
    ],
)
def test_bad_state_values_become_none_row_kept(value):
    result = normalise([full_series(state=value)])
    assert result == {
        "samples": [sample(state=None)],
        "invalid_rows": 0,
        "invalid_series": 0,
    }


def test_missing_state_key_becomes_none():
    row = {"entity_id": ID1, "last_changed": "2026-01-15T10:00:00Z"}
    result = normalise([[row]])
    assert result["samples"] == [sample(state=None)]


@pytest.mark.parametrize(
    "value,expected",
    [
        ("Room\x00Temp", "RoomTemp"),
        ("a\x07b\x7fc\x9fd", "abcd"),
        ("a\u202eb", "ab"),
        ("a\u200bb\ufeffc", "abc"),
        ("a\ud800b\udfffc", "abc"),
        ("Room  Temp", "Room Temp"),
        ("a\t\n\r\x0b\x0c b", "a b"),
        ("a\u00a0b", "a b"),
        ("a\u2003b", "a b"),
        ("a\u2028b\u2029c", "a b c"),
        ("  padded  state  ", "padded state"),
        ("keep-this_text! (v2)", "keep-this_text! (v2)"),
        ("Température ٢١", "Température ٢١"),
    ],
)
def test_state_cleaning(value, expected):
    result = normalise([full_series(state=value)])
    assert result["samples"] == [sample(state=expected)]
    assert type(result["samples"][0]["state"]) is str


@pytest.mark.parametrize("length", [127, 128, 129, 200])
def test_state_is_not_capped_by_helper(length):
    # The helper returns cleaned text uncapped; the runner caps it.
    result = normalise([full_series(state="a" * length)])
    kept = result["samples"][0]["state"]
    assert kept == "a" * length
    assert len(kept) == length


def test_state_interior_space_kept_and_leading_stripped():
    value = "a" * 127 + " " + "b" * 10
    result = normalise([full_series(state=value)])
    assert result["samples"][0]["state"] == value
    result = normalise([full_series(state="   " + "x" * 128 + "y")])
    assert result["samples"][0]["state"] == "x" * 128 + "y"


# --- normalise_history: token rules for state -----------------------------------


def test_token_in_raw_state_becomes_none():
    for value in [TOKEN, f"prefix {TOKEN} suffix", TOKEN.lower().replace(
        "planted-secret", "PLANTED-SECRET"
    )]:
        result = normalise([full_series(state=value)])
        assert result["samples"] == [sample(state=None)]
    # The exact token as a substring anywhere in the raw value nulls it,
    # even when it starts beyond the cap.
    result = normalise([full_series(state="a" * 200 + TOKEN)])
    assert result["samples"] == [sample(state=None)]


def test_token_hidden_by_zero_width_becomes_none():
    # Raw value does not contain the token; cleaning removes the
    # zero-width character and the cleaned text does.
    hidden = "PLA​NTED-SECRET-token-value-123"
    assert TOKEN not in hidden
    result = normalise([full_series(state=hidden)])
    assert result["samples"] == [sample(state=None)]
    # Hidden by a control character in the middle.
    hidden2 = "PLANTED-SECRET-\x00token-value-123"
    assert TOKEN not in hidden2
    result = normalise([full_series(state=hidden2)])
    assert result["samples"] == [sample(state=None)]


def test_token_hidden_past_cap_still_becomes_none():
    # The cleaned-text token check runs before capping, so a token that
    # cleaning reveals beyond position 128 still nulls the field rather
    # than returning the first 128 innocent characters.
    hidden = "PLA​NTED-SECRET-token-value-123"
    result = normalise([full_series(state="a" * 150 + hidden)])
    assert result["samples"] == [sample(state=None)]
    # A token straddling the cap boundary in the cleaned text also nulls.
    result = normalise([full_series(state="a" * 120 + TOKEN)])
    assert result["samples"] == [sample(state=None)]


def test_token_hidden_by_whitespace_collapse_becomes_none():
    phrase_value = " ".join(["secret", "token"])
    result = normalise(
        [full_series(state="a secret \n\t token b")], token=phrase_value
    )
    assert result["samples"] == [sample(state=None)]


def test_token_check_is_case_sensitive_for_state():
    lowered = TOKEN.lower()
    assert lowered != TOKEN
    result = normalise([full_series(state=lowered)])
    assert result["samples"] == [sample(state=lowered)]
    uppered = TOKEN.upper()
    assert uppered != TOKEN
    result = normalise([full_series(state=uppered)])
    assert result["samples"] == [sample(state=uppered)]


def test_partial_token_is_kept():
    partial = TOKEN[:-1]
    result = normalise([full_series(state=partial)])
    assert result["samples"] == [sample(state=partial)]
    # Only the first half of the token is not the token.
    result = normalise([full_series(state=TOKEN[:10])])
    assert result["samples"] == [sample(state=TOKEN[:10])]


def test_attributes_and_context_never_in_output():
    row = make_row()
    row["attributes"] = {
        "friendly_name": "Example Room",
        "unit_of_measurement": "°C",
        "device_class": "temperature",
        "note": "attribute-text-marker",
    }
    row["context"] = {"id": "ctx-marker", "user_id": "user-marker"}
    row["extra_field"] = "extra-marker"
    result = normalise([[row]])
    assert result["samples"] == [sample()]
    assert list(result["samples"][0].keys()) == ["entity_id", "at", "state"]
    encoded = json.dumps(result, ensure_ascii=False)
    for marker in ["Example Room", "°C", "temperature", "attribute-text-marker",
                   "ctx-marker", "user-marker", "extra-marker", "friendly_name",
                   "attributes", "context"]:
        assert marker not in encoded


# --- normalise_history: sorting ---------------------------------------------------


def test_samples_sorted_by_instant_across_series():
    later = full_series(last_changed="2026-01-15T12:00:00Z", state="later")
    earlier = full_series(ID2, "earlier", "2026-01-15T08:00:00Z")
    result = normalise([later, earlier])
    assert result["samples"] == [
        sample(entity_id=ID2, at="2026-01-15T08:00:00Z", state="earlier"),
        sample(at="2026-01-15T12:00:00Z", state="later"),
    ]


def test_fraction_sorts_after_whole_second_at_same_second():
    # Lexicographic text order would put ".500000Z" before "Z"; the
    # instant order is the reverse.
    series = [
        make_row(state="whole", last_changed="2026-01-15T10:00:00Z"),
        {"state": "fraction", "last_changed": "2026-01-15T10:00:00.5Z"},
        {"state": "micro", "last_changed": "2026-01-15T10:00:00.000001Z"},
        {"state": "next", "last_changed": "2026-01-15T10:00:01Z"},
    ]
    result = normalise([series])
    assert [s["state"] for s in result["samples"]] == [
        "whole", "micro", "fraction", "next",
    ]
    # And with the fraction upstream-first, it still sorts after whole.
    series = [
        make_row(state="fraction", last_changed="2026-01-15T10:00:00.5Z"),
        {"state": "whole", "last_changed": "2026-01-15T10:00:00Z"},
    ]
    result = normalise([series])
    assert [s["state"] for s in result["samples"]] == ["whole", "fraction"]


def test_equal_instants_from_offsets_tie_break_by_entity_id():
    # Both rows are the 10:00:00Z instant; the offset form normalises
    # to the same text. Entity id decides, overriding upstream order.
    series_b = full_series(ID2, "b-state", "2026-01-15T10:00:00Z")
    series_a = full_series(ID1, "a-state", "2026-01-15T12:00:00+02:00")
    # "binary_sensor..." < "sensor..." by code point, so b-state leads
    # regardless of upstream order.
    result = normalise([series_b, series_a])
    assert result["samples"] == [
        sample(entity_id=ID2, state="b-state"),
        sample(entity_id=ID1, state="a-state"),
    ]
    # Reversed upstream gives the same output.
    result = normalise([series_a, series_b])
    assert result["samples"] == [
        sample(entity_id=ID2, state="b-state"),
        sample(entity_id=ID1, state="a-state"),
    ]


def test_entity_id_tie_break_is_code_point_order():
    series_9 = full_series("sensor.a9", "nine", "2026-01-15T10:00:00Z")
    series_10 = full_series("sensor.a10", "ten", "2026-01-15T10:00:00Z")
    result = normalise(
        [series_9, series_10], requested=("sensor.a9", "sensor.a10")
    )
    # Code points: "sensor.a1..." < "sensor.a9...".
    assert [s["entity_id"] for s in result["samples"]] == [
        "sensor.a10", "sensor.a9",
    ]


def test_exact_ties_keep_upstream_order_within_series():
    # Same entity, same instant, different text forms: upstream order.
    series = [
        make_row(state="whole-first", last_changed="2026-01-15T10:00:00Z"),
        {"state": "fraction-zero-second",
         "last_changed": "2026-01-15T10:00:00.000000Z"},
        {"state": "offset-third",
         "last_changed": "2026-01-15T12:00:00+02:00"},
    ]
    result = normalise([series])
    assert [s["state"] for s in result["samples"]] == [
        "whole-first", "fraction-zero-second", "offset-third",
    ]
    assert [s["at"] for s in result["samples"]] == [
        "2026-01-15T10:00:00Z",
        "2026-01-15T10:00:00.000000Z",
        "2026-01-15T10:00:00Z",
    ]
    # Reversed upstream order is preserved in reverse.
    series = [
        make_row(state="offset-first",
                 last_changed="2026-01-15T12:00:00+02:00"),
        {"state": "whole-second", "last_changed": "2026-01-15T10:00:00Z"},
    ]
    result = normalise([series])
    assert [s["state"] for s in result["samples"]] == [
        "offset-first", "whole-second",
    ]


# --- normalise_history: combined counts, scale, purity --------------------------


def test_combined_counts_scenario():
    payload = [
        None,  # invalid series
        [],  # silent
        full_series("sensor.unrequested"),  # silent
        [  # kept series with two invalid rows
            make_row(state="kept-1"),
            "junk-row",
            {"entity_id": ID2, "state": "wrong-id",
             "last_changed": "2026-01-15T10:05:00Z"},
            {"state": "no-time"},
            {"state": "kept-2", "last_changed": "2026-01-15T10:30:00Z"},
        ],
        full_series(state="duplicate"),  # invalid series (repeated id)
        [{"state": "missing-id"}],  # invalid series
    ]
    result = normalise(payload)
    assert result == {
        "samples": [
            sample(state="kept-1"),
            sample(at="2026-01-15T10:30:00Z", state="kept-2"),
        ],
        "invalid_rows": 3,
        "invalid_series": 3,
    }


def test_large_series_sorted_and_counted():
    count = 3000
    base = datetime(2026, 1, 15, 0, 0, 0, tzinfo=timezone.utc)
    rows = []
    for i in range(count):
        # Descending upstream order; the sorter must reverse it.
        moment = base + timedelta(seconds=count - 1 - i)
        text = moment.strftime("%Y-%m-%dT%H:%M:%SZ")
        if i == 0:
            rows.append(make_row(state=f"s{i}", last_changed=text))
        else:
            rows.append({"state": f"s{i}", "last_changed": text})
    result = normalise([rows], requested=(ID1,))
    assert result["invalid_rows"] == 0
    assert result["invalid_series"] == 0
    assert len(result["samples"]) == count
    assert result["samples"][0] == sample(
        at="2026-01-15T00:00:00Z", state=f"s{count - 1}"
    )
    assert result["samples"][-1] == sample(
        at=(base + timedelta(seconds=count - 1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        state="s0",
    )
    ats = [s["at"] for s in result["samples"]]
    assert ats == sorted(ats)


def test_many_series_large_payload():
    payload = []
    requested = []
    for n in range(60):
        entity_id = f"sensor.example_{n:02d}"
        requested.append(entity_id)
        payload.append(
            [
                make_row(entity_id, f"v{n}",
                         "2026-01-15T10:00:00Z")
            ]
        )
    result = normalise(payload, requested=tuple(requested))
    assert len(result["samples"]) == 60
    assert result["invalid_rows"] == 0
    assert result["invalid_series"] == 0
    # All at one instant: entity id order decides.
    assert [s["entity_id"] for s in result["samples"]] == sorted(requested)


def test_input_unmodified_and_output_fresh():
    payload = [
        [
            make_row(state="one"),
            {"state": "two", "last_changed": "2026-01-15T11:00:00Z",
             "attributes": {"friendly_name": "Room"}, "context": {"id": "c"}},
        ],
        full_series(ID2, "door", "2026-01-15T09:00:00Z"),
    ]
    snapshot = copy.deepcopy(payload)
    requested = (ID1, ID2)
    result = normalise(payload, requested=requested)
    assert payload == snapshot
    assert requested == (ID1, ID2)
    # Output objects are fresh: not the input rows, not shared across calls.
    assert result["samples"][0] is not payload[0][0]
    result["samples"][0]["state"] = "mutated"
    result["samples"].append({"entity_id": "x.y", "at": "z", "state": None})
    assert payload == snapshot
    fresh = normalise(payload, requested=requested)
    assert fresh["samples"][0]["state"] == "door"
    assert len(fresh["samples"]) == 3


def test_never_raises_on_hostile_payloads():
    hostile_payloads = [
        [Exploding()],
        [[{"entity_id": Exploding()}]],
        [[make_row(), Exploding(), {"entity_id": Exploding()}]],
        [[make_row(state=Exploding(), last_changed=Exploding(),
                   last_updated=Exploding())]],
        [[make_row(), {"state": "x", "last_changed": Exploding()}]],
        [None, 42, "x", [], [{}], [[1, 2]]],
    ]
    for payload in hostile_payloads:
        result = normalise_history(payload, (ID1,), TOKEN)
        assert result is not None
        assert list(result.keys()) == [
            "samples", "invalid_rows", "invalid_series",
        ]
    # Hostile requested/token arguments also never raise.
    assert normalise_history([full_series()], Exploding(), TOKEN) is not None
    assert normalise_history([full_series()], (ID1,), Exploding()) is not None
    assert normalise_history([full_series()], None, None) is not None


def test_str_subclass_token_and_requested_ids():
    class TokenSubclass(str):
        pass

    result = normalise(
        [full_series(state=TOKEN)],
        requested=(StrSubclass(ID1),),
        token=TokenSubclass(TOKEN),
    )
    # The subclass token still matches the raw state exactly.
    assert result["samples"] == [sample(state=None)]
    result = normalise(
        [full_series(state="clean")],
        requested=(StrSubclass(ID1),),
        token=TokenSubclass(TOKEN),
    )
    assert result["samples"] == [sample(state="clean")]


def test_requested_ids_order_does_not_matter():
    payload = [full_series(ID2, "door"), full_series(ID1, "room")]
    forward = normalise(payload, requested=(ID1, ID2))
    reverse = normalise(payload, requested=(ID2, ID1))
    assert forward == reverse
    assert forward["samples"] == [
        sample(entity_id=ID2, state="door"),
        sample(state="room"),
    ]
