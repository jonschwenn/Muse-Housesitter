"""Tests for home_assistant.history."""

from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta, timezone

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


@pytest.mark.parametrize(
    "hours,start",
    [
        (1, "2026-12-01T00:00:00Z"),
        (168, "2026-11-24T01:00:00Z"),
    ],
)
def test_hours_window_arithmetic(hours, start):
    result = history_request((ID1,), hours, END, None)
    assert result is not None
    assert result["start_time"] == start


def test_start_crosses_month_year_and_leap_boundaries():
    result = history_request((ID1,), 1, "2024-03-01T00:00:00Z", None)
    assert result["start_time"] == "2024-02-29T23:00:00Z"
    result = history_request((ID1,), 1, "2026-01-01T00:00:00Z", None)
    assert result["start_time"] == "2025-12-31T23:00:00Z"


@pytest.mark.parametrize(
    "entity_ids",
    [
        pytest.param((), id="empty-tuple"),
        pytest.param([ID1], id="list"),
        pytest.param(ID1, id="plain-str"),
        pytest.param((None,), id="none-item"),
    ],
)
def test_bad_entity_ids_return_none(entity_ids):
    assert history_request(entity_ids, 1, END, None) is None


@pytest.mark.parametrize(
    "hours",
    [
        pytest.param(0, id="zero"),
        pytest.param(169, id="over-max"),
        pytest.param(True, id="true"),
        pytest.param("24", id="str"),
    ],
)
def test_bad_hours_return_none(hours):
    assert history_request((ID1,), hours, END, None) is None


@pytest.mark.parametrize(
    "end_time",
    [
        "",
        "2026-12-01T01:00:00",
        "2026-12-01T01:00:00+00:00",
        "2026-12-01T01:00:00.0Z",
        "2026-13-01T01:00:00Z",
        "2023-02-29T01:00:00Z",
        "0000-12-01T01:00:00Z",
    ],
)
def test_bad_end_time_formats_return_none(end_time):
    assert history_request((ID1,), 1, end_time, NOW) is None


@pytest.mark.parametrize(
    "end_time",
    [
        pytest.param(42, id="int"),
        pytest.param(True, id="bool"),
        pytest.param([END], id="list"),
    ],
)
def test_bad_end_time_types_return_none(end_time):
    assert history_request((ID1,), 1, end_time, NOW) is None


def test_now_used_when_end_time_none():
    result = history_request((ID1,), 2, None, NOW)
    assert result is not None
    assert result["start_time"] == "2026-12-01T10:00:00Z"
    assert result["end_time"] == "2026-12-01T12:00:00Z"


@pytest.mark.parametrize(
    "now_moment,expected_end",
    [
        (
            datetime(2026, 12, 1, 12, 0, 0, 999999, tzinfo=timezone.utc),
            "2026-12-01T12:00:00Z",
        ),
        (
            datetime(
                2026, 12, 1, 17, 30, 0,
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


@pytest.mark.parametrize(
    "bad_now",
    [
        pytest.param(None, id="none"),
        pytest.param(datetime(2026, 12, 1, 12, 0, 0), id="naive"),
        pytest.param("2026-12-01T12:00:00Z", id="str"),
    ],
)
def test_bad_now_returns_none_when_end_time_missing(bad_now):
    assert history_request((ID1,), 1, None, bad_now) is None


def test_now_ignored_when_end_time_given():
    result = history_request((ID1,), 1, END, None)
    assert result is not None
    assert result["end_time"] == END


def test_start_before_year_1_rejected():
    assert history_request((ID1,), 1, "0001-01-01T00:00:00Z", None) is None
    assert history_request((ID1,), 168, "0001-01-01T00:00:00Z", None) is None


def test_start_exactly_at_year_1_accepted():
    result = history_request((ID1,), 1, "0001-01-01T01:00:00Z", None)
    assert result is not None
    assert result["start_time"] == "0001-01-01T00:00:00Z"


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
    assert list(result["samples"][0].keys()) == ["entity_id", "at", "state"]


def test_empty_payload_and_empty_series():
    assert normalise([]) == {"samples": [], "invalid_rows": 0, "invalid_series": 0}
    assert normalise([[]]) == {
        "samples": [], "invalid_rows": 0, "invalid_series": 0,
    }


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param(None, id="none"),
        pytest.param({}, id="dict"),
        pytest.param("history", id="str"),
    ],
)
def test_non_exact_list_payload_returns_none(payload):
    assert normalise_history(payload, (ID1,), TOKEN) is None


@pytest.mark.parametrize(
    "series",
    [
        pytest.param(None, id="none"),
        pytest.param(make_row(), id="bare-dict-row"),
    ],
)
def test_non_list_series_count_invalid(series):
    result = normalise([series])
    assert result == {"samples": [], "invalid_rows": 0, "invalid_series": 1}


@pytest.mark.parametrize(
    "first_row",
    [
        pytest.param(None, id="none"),
        pytest.param({}, id="missing-entity-id"),
        pytest.param({"entity_id": 42}, id="int-id"),
    ],
)
def test_bad_first_row_invalidates_series(first_row):
    series = [first_row, make_row(ID1, "22.0", "2026-01-15T11:00:00Z")]
    result = normalise([series])
    assert result == {"samples": [], "invalid_rows": 0, "invalid_series": 1}


@pytest.mark.parametrize(
    "entity_id",
    [
        "",
        "Sensor.example_room",
        "sensor.Example_room",
        "sensor.example-room",
        "1sensor.example_room",
    ],
)
def test_invalid_series_id_shapes(entity_id):
    result = normalise([full_series(entity_id)])
    assert result == {"samples": [], "invalid_rows": 0, "invalid_series": 1}


def test_series_id_length_128_kept_129_invalid():
    kept_id = "sensor." + "a" * 121
    assert len(kept_id) == 128
    result = normalise([full_series(kept_id)], requested=(kept_id,))
    assert result["samples"] == [sample(entity_id=kept_id)]
    long_id = "sensor." + "a" * 122
    result = normalise([full_series(long_id)], requested=(long_id,))
    assert result == {"samples": [], "invalid_rows": 0, "invalid_series": 1}


def test_token_in_series_id_invalidates_series():
    req = ("sensor.room_temp",)
    result = normalise([full_series("sensor.room_temp")], requested=req, token="room")
    assert result == {"samples": [], "invalid_rows": 0, "invalid_series": 1}
    result = normalise([full_series("sensor.room_temp")], requested=req, token="ROOM")
    assert result["samples"] == [sample(entity_id="sensor.room_temp")]


def test_unrequested_series_skipped_silently():
    other = [make_row("sensor.other_room", "1", "2026-01-15T09:00:00Z")]
    result = normalise([other, full_series()])
    assert result == {
        "samples": [sample()], "invalid_rows": 0, "invalid_series": 0,
    }


def test_invalid_id_counts_even_when_unrequested():
    result = normalise([full_series("not a valid id")])
    assert result == {"samples": [], "invalid_rows": 0, "invalid_series": 1}


def test_repeated_series_counts_invalid_and_keeps_first():
    first = full_series(state="first")
    second = full_series(state="second")
    result = normalise([first, second])
    assert result == {
        "samples": [sample(state="first")],
        "invalid_rows": 0,
        "invalid_series": 1,
    }


@pytest.mark.parametrize(
    "bad_row",
    [
        pytest.param(None, id="none"),
        pytest.param("row", id="str"),
    ],
)
def test_non_dict_later_rows_count_invalid(bad_row):
    series = [make_row(), bad_row]
    result = normalise([series])
    assert result == {
        "samples": [sample()], "invalid_rows": 1, "invalid_series": 0,
    }


@pytest.mark.parametrize(
    "row_id",
    [
        pytest.param(ID2, id="other-requested"),
        pytest.param("sensor.other_room", id="other-unrequested"),
        pytest.param(42, id="int"),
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


def test_last_changed_preferred_last_updated_fallback():
    series = [make_row(last_changed="2026-01-15T10:00:00Z",
                       last_updated="2026-01-15T09:00:00Z")]
    assert normalise([series])["samples"] == [sample()]
    series = [
        make_row(),
        {"state": "fb1", "last_changed": "not-a-time",
         "last_updated": "2026-01-15T10:30:00Z"},
        {"state": "fb2", "last_updated": "2026-01-15T11:00:00Z"},
    ]
    result = normalise([series])
    assert result["invalid_rows"] == 0
    assert [s["at"] for s in result["samples"]] == [
        "2026-01-15T10:00:00Z",
        "2026-01-15T10:30:00Z",
        "2026-01-15T11:00:00Z",
    ]


@pytest.mark.parametrize(
    "row",
    [
        pytest.param({"state": "x"}, id="both-missing"),
        pytest.param({"state": "x", "last_changed": "bad",
                      "last_updated": "also-bad"}, id="both-bad"),
    ],
)
def test_row_with_no_usable_time_dropped(row):
    result = normalise([[make_row(), row]])
    assert result == {
        "samples": [sample()], "invalid_rows": 1, "invalid_series": 0,
    }


def test_first_row_dropped_for_time_still_names_series():
    first = {"entity_id": ID1, "state": "dropped"}
    series = [
        first,
        {"state": "kept-minimal", "last_changed": "2026-01-15T10:00:00Z"},
    ]
    result = normalise([series])
    assert result == {
        "samples": [sample(state="kept-minimal")],
        "invalid_rows": 1,
        "invalid_series": 0,
    }
    result = normalise([series, full_series(state="second")])
    assert result["invalid_series"] == 1


def test_timestamps_normalised_to_utc():
    series = [
        make_row(last_changed="2026-01-15T12:00:00+02:00"),
        {"state": "frac", "last_changed": "2026-01-15T10:00:00.5Z"},
        {"state": "cut", "last_changed": "2026-01-15T10:00:01.123456789Z"},
    ]
    result = normalise([series])
    assert result["samples"] == [
        sample(),
        sample(at="2026-01-15T10:00:00.500000Z", state="frac"),
        sample(at="2026-01-15T10:00:01.123456Z", state="cut"),
    ]


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(42, id="int"),
        pytest.param("", id="empty"),
        pytest.param("   ", id="spaces"),
    ],
)
def test_bad_state_values_become_none_row_kept(value):
    result = normalise([full_series(state=value)])
    assert result == {
        "samples": [sample(state=None)],
        "invalid_rows": 0,
        "invalid_series": 0,
    }


@pytest.mark.parametrize(
    "value,expected",
    [
        ("Room\x00Temp", "RoomTemp"),
        ("a\u200bb", "ab"),
        ("Room  Temp", "Room Temp"),
        ("  padded  state  ", "padded state"),
    ],
)
def test_state_cleaning(value, expected):
    result = normalise([full_series(state=value)])
    assert result["samples"] == [sample(state=expected)]


def test_state_is_not_capped_by_helper():
    result = normalise([full_series(state="a" * 129)])
    assert result["samples"][0]["state"] == "a" * 129


def test_token_in_raw_state_becomes_none():
    result = normalise([full_series(state=f"prefix {TOKEN} suffix")])
    assert result["samples"] == [sample(state=None)]
    result = normalise([full_series(state="a" * 200 + TOKEN)])
    assert result["samples"] == [sample(state=None)]


def test_token_hidden_by_zero_width_becomes_none():
    hidden = TOKEN[:10] + "\u200b" + TOKEN[10:]
    assert TOKEN not in hidden
    result = normalise([full_series(state=hidden)])
    assert result["samples"] == [sample(state=None)]


def test_token_hidden_by_whitespace_collapse_becomes_none():
    phrase_value = " ".join(["secret", "token"])
    result = normalise(
        [full_series(state="a secret \n\t token b")], token=phrase_value
    )
    assert result["samples"] == [sample(state=None)]


def test_token_check_is_case_sensitive_and_partial_kept():
    lowered = TOKEN.lower()
    result = normalise([full_series(state=lowered)])
    assert result["samples"] == [sample(state=lowered)]
    result = normalise([full_series(state=TOKEN[:-1])])
    assert result["samples"] == [sample(state=TOKEN[:-1])]


def test_attributes_and_context_never_in_output():
    row = make_row()
    row["attributes"] = {"friendly_name": "Example Room", "note": "marker"}
    row["context"] = {"id": "ctx-marker", "user_id": "user-marker"}
    row["extra_field"] = "extra-marker"
    result = normalise([[row]])
    assert result["samples"] == [sample()]
    encoded = json.dumps(result, ensure_ascii=False)
    for marker in ["Example Room", "marker", "ctx-marker", "extra-marker"]:
        assert marker not in encoded


def test_samples_sorted_by_instant_across_series():
    later = full_series(last_changed="2026-01-15T12:00:00Z", state="later")
    earlier = full_series(ID2, "earlier", "2026-01-15T08:00:00Z")
    result = normalise([later, earlier])
    assert result["samples"] == [
        sample(entity_id=ID2, at="2026-01-15T08:00:00Z", state="earlier"),
        sample(at="2026-01-15T12:00:00Z", state="later"),
    ]


def test_fraction_sorts_after_whole_second_at_same_second():
    series = [
        make_row(state="whole", last_changed="2026-01-15T10:00:00Z"),
        {"state": "fraction", "last_changed": "2026-01-15T10:00:00.5Z"},
    ]
    result = normalise([series])
    assert [s["state"] for s in result["samples"]] == ["whole", "fraction"]


def test_equal_instants_from_offsets_tie_break_by_entity_id():
    series_b = full_series(ID2, "b-state", "2026-01-15T10:00:00Z")
    series_a = full_series(ID1, "z-first", "2026-01-15T12:00:00+02:00")
    # Same entity, same instant: upstream order is kept, not sorted by state.
    series_a.append(
        {"state": "a-second", "last_changed": "2026-01-15T10:00:00Z"})
    expected = [
        sample(entity_id=ID2, state="b-state"),
        sample(entity_id=ID1, state="z-first"),
        sample(entity_id=ID1, state="a-second"),
    ]
    assert normalise([series_b, series_a])["samples"] == expected
    assert normalise([series_a, series_b])["samples"] == expected


def test_input_unmodified_and_output_fresh():
    payload = [[make_row(state="one")]]
    snapshot = copy.deepcopy(payload)
    result = normalise(payload, requested=(ID1,))
    assert payload == snapshot
    assert result["samples"][0] is not payload[0][0]
