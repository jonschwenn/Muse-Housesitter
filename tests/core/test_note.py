"""Pin ``housesitter.note`` (docs/DASHBOARD.md §4.2.1).

Every expected value below is worked out by hand from the spec, never
copied from the code's output. All data is invented.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from housesitter.core.config import Config
from housesitter.core.registry import Registry
from housesitter.core.runner import run_command

NOW = datetime(2026, 11, 9, 15, 5, 0, tzinfo=timezone.utc)
LATEST = "snapshot_20261109T150000Z_b2c3"
PREVIOUS = "snapshot_20261108T150000Z_a1b2"


def config(tmp_path: Path) -> Config:
    return Config(
        path=tmp_path / ".config" / "housesitter" / "config.json",
        secrets_dir=tmp_path / "secrets",
        identifiers="full",
        retention=500,
        modules={},
    )


def data_dir(tmp_path: Path) -> Path:
    return tmp_path / ".local" / "share" / "housesitter"


def notes_dir(tmp_path: Path) -> Path:
    return data_dir(tmp_path) / "housesitter"


def save_snapshot(tmp_path: Path, snapshot_id: str) -> None:
    folder = data_dir(tmp_path) / "unifi_wifi"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    data_dir(tmp_path).chmod(0o700)
    (folder / (snapshot_id + ".json")).write_text("{}")


def note(tmp_path: Path, params: dict, now: datetime = NOW):
    return run_command(
        "housesitter.note",
        params,
        registry=Registry.from_classes([]),
        env={"HOME": str(tmp_path)},
        config=config(tmp_path),
        now=lambda: now,
    )


def saved_notes(tmp_path: Path) -> list:
    folder = notes_dir(tmp_path)
    if not folder.exists():
        return []
    return sorted(p.name for p in folder.iterdir())


def only_saved(tmp_path: Path) -> dict:
    (name,) = saved_notes(tmp_path)
    return json.loads((notes_dir(tmp_path) / name).read_text())


def assert_error(outcome, code: str) -> None:
    assert outcome.exit_code != 0
    assert outcome.envelope["ok"] is False
    assert outcome.envelope["error"]["code"] == code


class TestSave:
    def test_saves_and_returns_id(self, tmp_path):
        text = "Overall: steady.\nPatio 2.4 GHz: weaker than yesterday."
        outcome = note(tmp_path, {"text": text})
        assert outcome.exit_code == 0
        body = outcome.envelope
        assert body["ok"] is True
        assert body["schema"] == "housesitter.note/1"
        assert re.fullmatch(r"note_20261109T150500Z_[0-9a-f]{4}", body["data"]["id"])
        assert body["data"]["written_at"] == "2026-11-09T15:05:00Z"
        assert saved_notes(tmp_path) == [body["data"]["id"] + ".json"]
        assert only_saved(tmp_path) == {
            "written_at": "2026-11-09T15:05:00Z",
            "text": "Overall: steady.\nPatio 2.4 GHz: weaker than yesterday.",
            "about": {"latest_id": None, "previous_id": None},
        }

    def test_about_ids_saved(self, tmp_path):
        save_snapshot(tmp_path, LATEST)
        save_snapshot(tmp_path, PREVIOUS)
        outcome = note(
            tmp_path,
            {"text": "Two snapshots.", "latest_id": LATEST, "previous_id": PREVIOUS},
        )
        assert outcome.exit_code == 0
        assert only_saved(tmp_path)["about"] == {
            "latest_id": "snapshot_20261109T150000Z_b2c3",
            "previous_id": "snapshot_20261108T150000Z_a1b2",
        }

    def test_only_latest_id(self, tmp_path):
        save_snapshot(tmp_path, LATEST)
        outcome = note(tmp_path, {"text": "One snapshot.", "latest_id": LATEST})
        assert outcome.exit_code == 0
        assert only_saved(tmp_path)["about"] == {
            "latest_id": "snapshot_20261109T150000Z_b2c3",
            "previous_id": None,
        }


class TestSanitising:
    def test_control_and_format_characters(self, tmp_path):
        # CRLF and U+2028 become newlines and the tab a space; NUL, ESC,
        # U+202E, U+200B and U+FEFF are dropped; lines are stripped, and
        # the blank lines at the end go.
        raw = "  a\tb \r\nc‮ d​﻿\x00\x1b[31m e   f\n\n"
        assert note(tmp_path, {"text": raw}).exit_code == 0
        assert only_saved(tmp_path)["text"] == "a b\nc d[31m e\nf"

    def test_lone_carriage_returns_become_newlines(self, tmp_path):
        assert note(tmp_path, {"text": "one\rtwo"}).exit_code == 0
        assert only_saved(tmp_path)["text"] == "one\ntwo"

    def test_blank_lines_inside_are_kept(self, tmp_path):
        assert note(tmp_path, {"text": "Overall\n\nAPs"}).exit_code == 0
        assert only_saved(tmp_path)["text"] == "Overall\n\nAPs"

    def test_empty_after_sanitising_is_bad_params(self, tmp_path):
        outcome = note(tmp_path, {"text": "​\x00\n \t﻿\r\n"})
        assert_error(outcome, "bad_params")
        assert not data_dir(tmp_path).exists()

    def test_empty_string_is_bad_params(self, tmp_path):
        assert_error(note(tmp_path, {"text": ""}), "bad_params")

    def test_non_string_text_is_bad_params(self, tmp_path):
        assert_error(note(tmp_path, {"text": 123}), "bad_params")
        assert_error(note(tmp_path, {"text": None}), "bad_params")
        assert_error(note(tmp_path, {"text": ["a"]}), "bad_params")

    def test_missing_text_is_bad_params(self, tmp_path):
        assert_error(note(tmp_path, {}), "bad_params")


class TestLength:
    def test_2000_multibyte_characters_fit(self, tmp_path):
        text = "é" * 2000  # 2,000 characters, 4,000 UTF-8 bytes
        assert note(tmp_path, {"text": text}).exit_code == 0
        assert only_saved(tmp_path)["text"] == text

    def test_2001_characters_refused_not_cut(self, tmp_path):
        outcome = note(tmp_path, {"text": "é" * 2001})
        assert_error(outcome, "bad_params")
        assert saved_notes(tmp_path) == []

    def test_limit_applies_after_sanitising(self, tmp_path):
        # 2,000 letters plus 100 zero-width spaces: 2,100 raw, 2,000 kept.
        text = "x" * 1000 + "​" * 100 + "y" * 1000
        assert note(tmp_path, {"text": text}).exit_code == 0
        assert only_saved(tmp_path)["text"] == "x" * 1000 + "y" * 1000

    def test_huge_input_refused(self, tmp_path):
        # Over the 8,000-character raw bound: refused before sanitising.
        assert_error(note(tmp_path, {"text": "a" * 8001}), "bad_params")
        assert_error(note(tmp_path, {"text": "a" * 1_000_000}), "bad_params")
        assert saved_notes(tmp_path) == []


class TestIds:
    """Ids are checked by shape only (DASHBOARD §4.2.1): a note may name a
    snapshot that retention has since removed."""

    def test_unsaved_snapshot_id_accepted(self, tmp_path):
        outcome = note(tmp_path, {"text": "x", "latest_id": LATEST})
        assert outcome.exit_code == 0
        assert only_saved(tmp_path)["about"]["latest_id"] == LATEST

    def test_wrong_kind_is_bad_params(self, tmp_path):
        for other in ("snap_full_20261109T150000Z_b2c3", "note_20261109T150500Z_0a0a"):
            outcome = note(tmp_path, {"text": "x", "latest_id": other})
            assert_error(outcome, "bad_params")
        assert saved_notes(tmp_path) == []

    def test_hostile_ids_are_bad_params_and_not_echoed(self, tmp_path):
        for bad in (
            "../unifi_wifi/" + LATEST,
            LATEST + "/../x",
            "/etc/passwd",
            LATEST + "\x00",
            LATEST.upper(),
            # Arabic-Indic digits: \d matches them, an ASCII check does not.
            "snapshot_\u0662\u0660\u0662\u0666\u0661\u0661\u0660\u0669T150000Z_b2c3",
            "PLANTED-SECRET-note-id",
            "",
        ):
            outcome = note(tmp_path, {"text": "x", "previous_id": bad})
            assert_error(outcome, "bad_params")
            text = json.dumps(outcome.envelope, ensure_ascii=False)
            assert "passwd" not in text
            assert "PLANTED-SECRET" not in text
            assert outcome.error_reason == "previous_id is not a unifi_wifi snapshot id"
        assert saved_notes(tmp_path) == []

    def test_over_long_id_is_bad_params(self, tmp_path):
        assert_error(note(tmp_path, {"text": "x", "latest_id": "a" * 65}), "bad_params")

    def test_non_string_id_is_bad_params(self, tmp_path):
        assert_error(note(tmp_path, {"text": "x", "previous_id": 7}), "bad_params")


class TestRetention:
    def test_keeps_newest_20(self, tmp_path):
        for i in range(21):
            moment = NOW + timedelta(minutes=i)
            assert note(tmp_path, {"text": f"note {i}"}, now=moment).exit_code == 0
        names = saved_notes(tmp_path)
        assert len(names) == 20
        # The first note (15:05) is gone; the 21st (15:25) is there.
        assert not any(n.startswith("note_20261109T150500Z_") for n in names)
        assert any(n.startswith("note_20261109T152500Z_") for n in names)

    def test_never_prunes_the_note_just_written(self, tmp_path):
        for i in range(1, 21):
            moment = NOW + timedelta(minutes=i)
            assert note(tmp_path, {"text": f"note {i}"}, now=moment).exit_code == 0
        # A clock that went backwards: the new note sorts oldest. It is
        # the only prune candidate, and it is kept, so 21 files remain.
        assert note(tmp_path, {"text": "late"}, now=NOW).exit_code == 0
        names = saved_notes(tmp_path)
        assert len(names) == 21
        assert any(n.startswith("note_20261109T150500Z_") for n in names)

    def test_unifi_snapshots_untouched(self, tmp_path):
        save_snapshot(tmp_path, LATEST)
        for i in range(22):
            note(tmp_path, {"text": f"n{i}"}, now=NOW + timedelta(minutes=i))
        assert (data_dir(tmp_path) / "unifi_wifi" / (LATEST + ".json")).exists()


class TestWrittenAt:
    def test_year_below_1000_is_zero_padded(self, tmp_path):
        # Same fixed-width form as the store's own id timestamp.
        moment = datetime(999, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        outcome = note(tmp_path, {"text": "x"}, now=moment)
        assert outcome.exit_code == 0
        assert outcome.envelope["data"]["written_at"] == "0999-01-01T00:00:00Z"
        assert outcome.envelope["data"]["id"].startswith("note_09990101T000000Z_")
        assert only_saved(tmp_path)["written_at"] == "0999-01-01T00:00:00Z"
