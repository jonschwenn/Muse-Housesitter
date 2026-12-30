"""Newer-HA-release tests: coverage section 4.2 and brief rules 1-11.

New behaviour is exercised through the public commands (``check``,
``ack`` and ``get`` run by the real runner with fake HTTP replies),
reusing the helpers shared with ``test_exploited.py``. All data is
invented and uses the repo hygiene ranges.
"""

from __future__ import annotations

import json
import sys
from datetime import timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core.helpers import Canned  # noqa: E402
from modules.security_watch.test_exploited import (  # noqa: E402
    T0,
    _json_response,
    assert_error,
    data_of,
    do_ack,
    do_check,
    fmt,
    ha_rows,
    header_of,
    item_by_id,
    kev_entry,
    make_home,
    make_routes,
    run,
    save_versions,
    set_routes,
    source_row,
    stable_obj,
    state_doc,
    write_state,
)

CORE_ID = "ha_release:ha_core:2026.2.0"
SUP_ID = "ha_release:ha_supervisor:2026.2.0"
OS_ID = "ha_release:ha_os:18.5"


def home(tmp_path, **kwargs):
    kwargs.setdefault("ha", ha_rows())
    kwargs.setdefault("unifi", [
        {"title": "UniFi Network", "version": "10.5.67", "count": 1},
    ])
    return make_home(tmp_path, **kwargs)


def check_stable(home_dir, stable, now=T0):
    set_routes(make_routes(stable=stable))
    return do_check(home_dir, now=now)


def release_items(data):
    return {
        item["id"]: item
        for item in data["items"]
        if item["id"].startswith("ha_release:")
    }


def memory_ids(home_dir):
    return set(state_doc(home_dir)["memory"]["items"])


def set_ha_enabled(home_dir, enabled):
    path = home_dir / ".config" / "housesitter" / "config.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    if enabled:
        doc["modules"]["home_assistant"] = {"enabled": True}
    else:
        doc["modules"].pop("home_assistant", None)
    path.write_text(json.dumps(doc), encoding="utf-8")


def refresh_ha(home_dir, when, rows=None):
    save_versions(home_dir, "home_assistant", rows or ha_rows(), when)


def ha_save_files(home_dir):
    folder = (
        home_dir / ".local" / "share" / "housesitter" / "home_assistant"
    )
    return sorted(folder.glob("versions_*.json"))


# --- Fields, titles and URLs for each product (brief rule 5) -----------


@pytest.mark.parametrize(
    "product,stable,item_id,title,url",
    [
        (
            "ha_core",
            stable_obj(core="2026.2.0"),
            CORE_ID,
            "Home Assistant Core 2026.2.0",
            "https://github.com/home-assistant/core/releases/tag/2026.2.0",
        ),
        (
            "ha_supervisor",
            stable_obj(supervisor="2026.2.0"),
            SUP_ID,
            "Home Assistant Supervisor 2026.2.0",
            "https://github.com/home-assistant/supervisor"
            "/releases/tag/2026.2.0",
        ),
        (
            "ha_os",
            stable_obj(os_version="18.5"),
            OS_ID,
            "Home Assistant Operating System 18.5",
            "https://github.com/home-assistant/operating-system"
            "/releases/tag/18.5",
        ),
    ],
)
def test_release_item_fields_each_product(
        tmp_path, product, stable, item_id, title, url):
    home_dir = home(tmp_path)
    _outcome, _info, data = check_stable(home_dir, stable)
    item = item_by_id(data, item_id)
    assert item is not None
    assert item == {
        "id": item_id,
        "product": product,
        "title": title,
        "url": url,
        "published_at": None,
        "installed_version": ha_rows()[{
            "ha_core": 0, "ha_supervisor": 1, "ha_os": 2,
        }[product]]["version"],
        "fixed_version": None,
        "fixed_source": None,
        "relation": "unknown",
        "needs_reading": True,
        "severity": None,
        "known_exploited": None,
        "cves": [],
        "cve_count": 0,
        "status": "new",
    }
    assert item_id in data["wake"]


def test_all_three_products_together(tmp_path):
    home_dir = home(tmp_path)
    _o, _i, data = check_stable(
        home_dir,
        stable_obj(core="2026.2.0", supervisor="2026.2.0", os_version="18.5"),
    )
    assert set(release_items(data)) == {CORE_ID, SUP_ID, OS_ID}
    for item_id in (CORE_ID, SUP_ID, OS_ID):
        assert item_id in data["wake"]


# --- When it shows (brief rule 6) ---------------------------------------


@pytest.mark.parametrize(
    "installed,stable_version,shows",
    [
        ("2026.1.3", "2026.2.0", True),
        ("2026.2.0", "2026.2.0", False),
        ("2026.3.0", "2026.2.0", False),
        # Numeric, not text: text order would reverse these two.
        ("2026.9.9", "2026.10.0", True),
        ("2026.10.0", "2026.9.0", False),
        # Equal as numbers though written differently.
        ("2026.6.0", "2026.06.0", False),
        ("2026.6", "2026.6.0.1", True),
    ],
)
def test_shows_only_when_installed_lower_numeric(
        tmp_path, installed, stable_version, shows):
    home_dir = home(tmp_path, ha=ha_rows(core=installed))
    _o, _i, data = check_stable(
        home_dir, stable_obj(core=stable_version))
    item_id = f"ha_release:ha_core:{stable_version}"
    assert (item_by_id(data, item_id) is not None) is shows
    assert (item_id in data["wake"]) is shows


def test_no_item_when_save_stale(tmp_path):
    home_dir = home(tmp_path)
    _o, _i, data = check_stable(
        home_dir, stable_obj(core="2026.2.0"),
        now=T0 + timedelta(hours=49),
    )
    assert item_by_id(data, CORE_ID) is None


def test_no_item_when_installed_not_plain(tmp_path):
    home_dir = home(tmp_path, ha=ha_rows(core="2026.1.3b1"))
    _o, _i, data = check_stable(home_dir, stable_obj(core="2026.2.0"))
    assert release_items(data) == {}


def test_no_item_when_no_row_for_product(tmp_path):
    rows = [row for row in ha_rows() if "Supervisor" not in row["title"]]
    home_dir = home(tmp_path, ha=rows)
    _o, _i, data = check_stable(home_dir, stable_obj(supervisor="2026.2.0"))
    assert item_by_id(data, SUP_ID) is None


def test_no_stable_row_at_first_then_item_is_new(tmp_path):
    # No stable Core version known yet: nothing to compare. Once
    # the file carries one, the item appears as new. (A later file
    # missing Core instead keeps the last known version, rule 3.)
    home_dir = home(tmp_path)
    missing = {"supervisor": "2026.1.0", "hassos": {"b": "17.1"}}
    _o, _i, data = check_stable(home_dir, missing)
    assert item_by_id(data, CORE_ID) is None
    _o, _i, data = check_stable(
        home_dir, stable_obj(core="2026.2.0"),
        now=T0 + timedelta(hours=1),
    )
    item = item_by_id(data, CORE_ID)
    assert item is not None and item["status"] == "new"


# --- Source order, target, due and ETag (brief rule 1) ------------------


def test_source_last_after_cve_and_target_has_no_query(tmp_path):
    home_dir = home(tmp_path)
    _o, info, data = check_stable(home_dir, stable_obj(core="2026.2.0"))
    assert [row["name"] for row in data["sources"]] == [
        "ha_blog", "ha_advisories", "kev", "nvd", "cve", "ha_stable",
    ]
    targets = [request.target for request in info["requests"]]
    assert targets[-1] == "/stable.json"


def test_source_after_kev_when_unifi_off(tmp_path):
    home_dir = home(tmp_path, enable_unifi=False, unifi=None)
    _o, info, data = check_stable(home_dir, stable_obj(core="2026.2.0"))
    assert [row["name"] for row in data["sources"]] == [
        "ha_blog", "ha_advisories", "kev", "ha_stable",
    ]
    assert info["requests"][-1].target == "/stable.json"


def test_no_source_or_request_when_ha_off(tmp_path):
    home_dir = home(tmp_path, enable_ha=False, ha=None)
    _o, info, data = check_stable(home_dir, stable_obj(core="2026.2.0"))
    assert "ha_stable" not in [row["name"] for row in data["sources"]]
    assert all(
        request.target != "/stable.json" for request in info["requests"]
    )


def test_not_due_then_due_and_etag_unchanged(tmp_path):
    home_dir = home(tmp_path)
    body = stable_obj(core="2026.2.0")

    def etag_route(request):
        if header_of(request, "If-None-Match") == "stable-v1":
            return Canned(status=304, body=b"")
        return _json_response(body, headers={"ETag": "stable-v1"})

    routes = make_routes(stable=etag_route)
    set_routes(routes)
    _o, _i, data = do_check(home_dir)
    assert source_row(data, "ha_stable")["result"] == "read"
    assert item_by_id(data, CORE_ID) is not None

    set_routes(routes)
    _o, info, data = do_check(home_dir, now=T0 + timedelta(minutes=10))
    assert source_row(data, "ha_stable")["result"] == "not_due"
    assert all(
        request.target != "/stable.json" for request in info["requests"]
    )

    set_routes(routes)
    _o, info, data = do_check(home_dir, now=T0 + timedelta(minutes=25))
    stable_requests = [
        request for request in info["requests"]
        if request.target == "/stable.json"
    ]
    assert len(stable_requests) == 1
    assert header_of(stable_requests[0], "If-None-Match") == "stable-v1"
    assert source_row(data, "ha_stable")["result"] == "unchanged"
    # The stored stable version still drives the item.
    assert item_by_id(data, CORE_ID) is not None


def test_failed_read_keeps_last_known_versions(tmp_path):
    home_dir = home(tmp_path)
    check_stable(home_dir, stable_obj(core="2026.2.0"))
    set_routes(make_routes(
        stable=Canned(status=500, body=b"broken")))
    _o, _i, data = do_check(home_dir, now=T0 + timedelta(hours=1))
    row = source_row(data, "ha_stable")
    assert row["result"] == "failed"
    assert row["error_code"] == "upstream_unexpected"
    assert row["failures_in_a_row"] == 1
    assert item_by_id(data, CORE_ID) is not None
    assert state_doc(home_dir)["saved"]["facts"]["ha_stable"]["ha_core"] \
        == "2026.2.0"


# --- Field picking and records_skipped (brief rules 2 and 3) ------------


def test_highest_plain_os_board_numeric_beta_and_junk_ignored(tmp_path):
    # A beta above the best plain version, junk boards and a
    # non-string board are ignored and not counted; 18.10 beats
    # 18.9 numerically though not as text.
    home_dir = home(tmp_path)
    stable = stable_obj(boards={
        "future-board": "19.0b1",
        "nine": "18.9",
        "ten": "18.10",
        "junk": "not-a-version",
        "number": 5,
        "huge": "18." + "9" * 5000,
    })
    _o, _i, data = check_stable(home_dir, stable)
    row = source_row(data, "ha_stable")
    assert row["result"] == "read"
    assert row["records_skipped"] == 0
    item = item_by_id(data, "ha_release:ha_os:18.10")
    assert item is not None
    assert item["url"] == (
        "https://github.com/home-assistant/operating-system"
        "/releases/tag/18.10"
    )


def test_never_uses_another_board_key_under_homeassistant(tmp_path):
    home_dir = home(tmp_path)
    stable = {
        "homeassistant": {"default": "2026.1.3", "2026.2.0": "2026.9.9"},
        "supervisor": "2026.1.0",
        "hassos": {"example-board": "17.1"},
    }
    _o, _i, data = check_stable(home_dir, stable)
    assert release_items(data) == {}
    assert state_doc(home_dir)["saved"]["facts"]["ha_stable"]["ha_core"] \
        == "2026.1.3"


@pytest.mark.parametrize(
    "stable,skipped,present",
    [
        # One bad board among good ones is ignored, not counted.
        (stable_obj(boards={"a": "junk", "b": "18.5"}), 0, OS_ID),
        # Every board bad: the OS product counts once.
        (stable_obj(boards={"a": "junk", "b": "18.5b1"}), 1, None),
        (stable_obj(boards={}), 1, None),
        (stable_obj(boards=["18.5"]), 1, None),
        ({"homeassistant": {"default": "2026.2.0"},
          "supervisor": "2026.1.0"}, 1, CORE_ID),
        ({"supervisor": "2026.1.0",
          "hassos": {"b": "17.1"}}, 1, None),
        ({"homeassistant": ["2026.2.0"], "supervisor": "2026.1.0",
          "hassos": {"b": "17.1"}}, 1, None),
        ({"homeassistant": {"default": "2026.2.0"},
          "hassos": {"b": "17.1"}}, 1, CORE_ID),
        ({"homeassistant": {"default": "bad"}, "supervisor": "also-bad",
          "hassos": {"b": "17.1"}}, 2, None),
    ],
)
def test_skipped_counts_each_unusable_product_once(
        tmp_path, stable, skipped, present):
    home_dir = home(tmp_path)
    _o, _i, data = check_stable(home_dir, stable)
    row = source_row(data, "ha_stable")
    assert row["result"] == "read"
    assert row["records_skipped"] == skipped
    if present is not None:
        assert item_by_id(data, present) is not None


def test_partly_readable_file_keeps_last_known_for_the_rest(tmp_path):
    home_dir = home(tmp_path)
    check_stable(
        home_dir,
        stable_obj(core="2026.2.0", supervisor="2026.2.0",
                   os_version="18.5"),
    )
    # Only Core is readable now; Supervisor and OS are missing.
    _o, _i, data = check_stable(
        home_dir, {"homeassistant": {"default": "2026.3.0"}},
        now=T0 + timedelta(hours=1),
    )
    row = source_row(data, "ha_stable")
    assert row["result"] == "read"
    assert row["records_skipped"] == 2
    assert state_doc(home_dir)["saved"]["facts"]["ha_stable"] == {
        "ha_core": "2026.3.0",
        "ha_supervisor": "2026.2.0",
        "ha_os": "18.5",
    }
    assert set(release_items(data)) == {
        "ha_release:ha_core:2026.3.0", SUP_ID, OS_ID,
    }
    # A later failed read keeps those merged versions too.
    set_routes(make_routes(stable=Canned(status=503, body=b"down")))
    _o, _i, data = do_check(home_dir, now=T0 + timedelta(hours=2))
    assert source_row(data, "ha_stable")["result"] == "failed"
    assert set(release_items(data)) == {
        "ha_release:ha_core:2026.3.0", SUP_ID, OS_ID,
    }


@pytest.mark.parametrize(
    "bad_core",
    [
        20260200,
        2026.2,
        True,
        None,
        ["2026.2.0"],
        {"version": "2026.2.0"},
        "2026.2.0b1",
        "2026.2.0 ",
        " 2026.2.0",
        "2026.2.0\n",
        "2026.2.0\r",
        "2026.2.0?x=1",
        "2026.2.0/../../../evil",
        "2026.2.0#frag",
        "٢٠٢٦.٢.٠",
        "2026.1234567890.0",
        "2026." + "1" * 60 + ".0",
        "",
        "2026",
        "2026.2.0.0.1",
        "2026..0",
        "-2026.2.0",
        "2026.2.0-1",
    ],
)
def test_hostile_core_values_are_skipped(tmp_path, bad_core):
    home_dir = home(tmp_path)
    stable = stable_obj(core=bad_core)
    _o, _i, data = check_stable(home_dir, stable)
    row = source_row(data, "ha_stable")
    assert row["result"] == "read"
    assert row["records_skipped"] == 1
    assert release_items(data) == {}
    assert "ha_core" not in (
        state_doc(home_dir)["saved"]["facts"]["ha_stable"])


@pytest.mark.parametrize(
    "body",
    [b"[1, 2, 3]", b'"text"', b"42", b"null", b"Infinity", b"", b"{broken"],
)
def test_wholly_wrong_document_fails_the_read(tmp_path, body):
    home_dir = home(tmp_path)
    set_routes(make_routes(stable=Canned(status=200, body=body)))
    _o, _i, data = do_check(home_dir)
    row = source_row(data, "ha_stable")
    assert row["result"] == "failed"
    assert row["error_code"] == "upstream_unexpected"
    assert state_doc(home_dir)["saved"]["facts"]["ha_stable"] == {}


def test_all_three_unusable_fails_and_keeps_last_known(tmp_path):
    home_dir = home(tmp_path)
    check_stable(home_dir, stable_obj(core="2026.2.0"))
    bad = {"homeassistant": {"default": "2026.2.0b1"},
           "supervisor": 7, "hassos": {"b": "junk"}}
    _o, _i, data = check_stable(home_dir, bad, now=T0 + timedelta(hours=1))
    row = source_row(data, "ha_stable")
    assert row["result"] == "failed"
    assert row["error_code"] == "upstream_unexpected"
    assert item_by_id(data, CORE_ID) is not None
    assert state_doc(home_dir)["saved"]["facts"]["ha_stable"]["ha_core"] \
        == "2026.2.0"


def test_infinity_and_lone_surrogate_values_are_skipped(tmp_path):
    home_dir = home(tmp_path)
    body = (
        b'{"homeassistant": {"default": Infinity},'
        b' "supervisor": "2026.1.0", "hassos": {"b": "17.1"}}'
    )
    set_routes(make_routes(stable=Canned(status=200, body=body)))
    _o, _i, data = do_check(home_dir)
    assert source_row(data, "ha_stable")["records_skipped"] == 1
    assert release_items(data) == {}

    home2 = home(tmp_path)
    payload = json.dumps(
        stable_obj(core="\ud800.2.0"), ensure_ascii=True).encode("ascii")
    set_routes(make_routes(stable=Canned(status=200, body=payload)))
    _o, _i, data = do_check(home2)
    assert source_row(data, "ha_stable")["result"] == "read"
    assert source_row(data, "ha_stable")["records_skipped"] == 1
    assert release_items(data) == {}


# --- State file shape (brief rule 4) ------------------------------------


def test_state_stays_version_1_with_one_new_key(tmp_path):
    home_dir = home(tmp_path)
    check_stable(home_dir, stable_obj(core="2026.2.0"))
    doc = state_doc(home_dir)
    assert doc["version"] == 1
    assert set(doc["saved"]["facts"]) == {
        "blog", "advisories", "kev", "cves", "pending", "ha_stable",
    }
    assert doc["saved"]["facts"]["ha_stable"] == {
        "ha_core": "2026.2.0",
        "ha_supervisor": "2026.1.0",
        "ha_os": "17.1",
    }


def test_old_state_without_new_key_or_source_loads_and_ack_stays_quiet(
        tmp_path):
    home_dir = home(tmp_path)
    check_stable(home_dir, stable_obj(core="2026.2.0"))
    outcome, _info = do_ack(home_dir, CORE_ID, now=T0 + timedelta(hours=1))
    assert outcome.exit_code == 0, outcome.envelope
    doc = state_doc(home_dir)
    # Strip the new parts, as a pre-part-2 state file would look.
    del doc["saved"]["facts"]["ha_stable"]
    doc["saved"]["sources"].pop("ha_stable", None)
    write_state(home_dir, doc)
    _o, _i, data = check_stable(
        home_dir, stable_obj(core="2026.2.0"),
        now=T0 + timedelta(hours=2),
    )
    item = item_by_id(data, CORE_ID)
    assert item is not None
    assert item["status"] == "acked"
    assert CORE_ID not in data["wake"]


@pytest.mark.parametrize(
    "damage",
    [
        {"ha_core": "2026.2.0b1"},
        {"ha_core": 20260200},
        {"ha_core": None},
        {"ha_core": ["2026.2.0"]},
        {"unknown_product": "2026.2.0"},
        {"ha_core": "2026.2.0", "ha_os": "18.5 "},
        {"ha_os": "18.5/../../../evil"},
        [],
        "2026.2.0",
        {"ha_supervisor": "2026." + "1" * 40 + ".0"},
    ],
)
def test_damaged_ha_stable_facts_are_config_invalid(tmp_path, damage):
    home_dir = home(tmp_path)
    check_stable(home_dir, stable_obj(core="2026.2.0"))
    doc = state_doc(home_dir)
    doc["saved"]["facts"]["ha_stable"] = damage
    write_state(home_dir, doc)
    set_routes(make_routes(stable=stable_obj(core="2026.2.0")))
    outcome, _info = run(home_dir, "housesitter.security_watch.check")
    assert_error(outcome, "config_invalid")
    outcome, _info = do_ack(home_dir, CORE_ID)
    assert_error(outcome, "config_invalid")


# --- Life of an item: waiting, reminder, can't compare now (rules 7-9) --


def test_waiting_then_reminder_after_24_hours(tmp_path):
    home_dir = home(tmp_path)
    _o, _i, data = check_stable(home_dir, stable_obj(core="2026.2.0"))
    assert item_by_id(data, CORE_ID)["status"] == "new"
    _o, _i, data = check_stable(
        home_dir, stable_obj(core="2026.2.0"),
        now=T0 + timedelta(hours=1),
    )
    assert item_by_id(data, CORE_ID)["status"] == "waiting"
    assert CORE_ID not in data["wake"]
    _o, _i, data = check_stable(
        home_dir, stable_obj(core="2026.2.0"),
        now=T0 + timedelta(hours=25),
    )
    assert item_by_id(data, CORE_ID)["status"] == "reminder"
    assert CORE_ID in data["wake"]


@pytest.mark.parametrize(
    "mode,back_status",
    [
        ("stale", "reminder"),
        ("missing", "waiting"),
        ("unreadable", "waiting"),
        ("nonplain", "waiting"),
        ("no_row", "waiting"),
    ],
)
def test_cant_compare_hides_but_remembers(tmp_path, mode, back_status):
    home_dir = home(tmp_path)
    _o, _i, _data = check_stable(home_dir, stable_obj(core="2026.2.0"))
    assert CORE_ID in memory_ids(home_dir)
    stable = stable_obj(core="2026.2.0")
    if mode == "stale":
        hidden_now = T0 + timedelta(hours=49)
        back_now = hidden_now
    elif mode == "missing":
        for path in ha_save_files(home_dir):
            path.unlink()
        hidden_now = T0 + timedelta(hours=1)
        back_now = T0 + timedelta(hours=2)
    elif mode == "unreadable":
        ha_save_files(home_dir)[-1].write_bytes(b"{damaged")
        hidden_now = T0 + timedelta(hours=1)
        back_now = T0 + timedelta(hours=2)
    elif mode == "nonplain":
        refresh_ha(home_dir, T0 + timedelta(hours=1),
                   ha_rows(core="2026.1.3b1"))
        hidden_now = T0 + timedelta(hours=1)
        back_now = T0 + timedelta(hours=2)
    elif mode == "no_row":
        rows = [r for r in ha_rows() if "Core" not in r["title"]]
        refresh_ha(home_dir, T0 + timedelta(hours=1), rows)
        hidden_now = T0 + timedelta(hours=1)
        back_now = T0 + timedelta(hours=2)
    _o, _i, data = check_stable(home_dir, stable, now=hidden_now)
    assert item_by_id(data, CORE_ID) is None
    assert CORE_ID in memory_ids(home_dir)
    if mode in ("missing", "unreadable", "nonplain", "no_row", "stale"):
        refresh_ha(home_dir, back_now)
    _o, _i, data = check_stable(
        home_dir, stable_obj(core="2026.2.0"), now=back_now)
    item = item_by_id(data, CORE_ID)
    assert item is not None, mode
    assert item["status"] == back_status, mode
    assert (CORE_ID in data["wake"]) is (back_status == "reminder")


def test_acknowledged_and_hidden_stays_quiet_after_return(tmp_path):
    home_dir = home(tmp_path)
    check_stable(home_dir, stable_obj(core="2026.2.0"))
    do_ack(home_dir, CORE_ID, now=T0 + timedelta(hours=1))
    # Hidden by staleness: memory kept, acking again still works.
    _o, _i, data = check_stable(
        home_dir, stable_obj(core="2026.2.0"),
        now=T0 + timedelta(hours=49),
    )
    assert item_by_id(data, CORE_ID) is None
    assert CORE_ID in memory_ids(home_dir)
    outcome, _info = do_ack(
        home_dir, CORE_ID, now=T0 + timedelta(hours=50))
    assert outcome.exit_code == 0, outcome.envelope
    assert outcome.envelope["data"]["relation"] == "unknown"
    refresh_ha(home_dir, T0 + timedelta(hours=51))
    _o, _i, data = check_stable(
        home_dir, stable_obj(core="2026.2.0"),
        now=T0 + timedelta(hours=51),
    )
    item = item_by_id(data, CORE_ID)
    assert item is not None
    assert item["status"] == "acked"
    assert CORE_ID not in data["wake"]


def test_replaced_unacknowledged_forgets_old_and_wakes_new(tmp_path):
    home_dir = home(tmp_path)
    check_stable(home_dir, stable_obj(core="2026.2.0"))
    _o, _i, data = check_stable(
        home_dir, stable_obj(core="2026.3.0"),
        now=T0 + timedelta(hours=1),
    )
    assert item_by_id(data, CORE_ID) is None
    new_id = "ha_release:ha_core:2026.3.0"
    item = item_by_id(data, new_id)
    assert item is not None and item["status"] == "new"
    assert new_id in data["wake"]
    assert CORE_ID not in memory_ids(home_dir)
    # The replaced id acks as not_found; the new one acks fine.
    outcome, _info = do_ack(home_dir, CORE_ID, now=T0 + timedelta(hours=2))
    assert_error(outcome, "not_found")
    outcome, _info = do_ack(home_dir, new_id, now=T0 + timedelta(hours=2))
    assert outcome.exit_code == 0, outcome.envelope
    # The forgotten version returning later is new again.
    _o, _i, data = check_stable(
        home_dir, stable_obj(core="2026.2.0"),
        now=T0 + timedelta(hours=3),
    )
    assert item_by_id(data, CORE_ID)["status"] == "new"


def test_replaced_acknowledged_remembers_old_but_new_wakes(tmp_path):
    home_dir = home(tmp_path)
    check_stable(home_dir, stable_obj(core="2026.2.0"))
    do_ack(home_dir, CORE_ID, now=T0 + timedelta(hours=1))
    _o, _i, data = check_stable(
        home_dir, stable_obj(core="2026.3.0"),
        now=T0 + timedelta(hours=2),
    )
    new_id = "ha_release:ha_core:2026.3.0"
    assert item_by_id(data, new_id)["status"] == "new"
    assert new_id in data["wake"]
    assert CORE_ID in memory_ids(home_dir)


def test_caught_up_forgets_unacknowledged_then_return_is_new(tmp_path):
    home_dir = home(tmp_path)
    check_stable(home_dir, stable_obj(core="2026.2.0"))
    refresh_ha(home_dir, T0 + timedelta(hours=1), ha_rows(core="2026.2.0"))
    _o, _i, data = check_stable(
        home_dir, stable_obj(core="2026.2.0"),
        now=T0 + timedelta(hours=1),
    )
    assert item_by_id(data, CORE_ID) is None
    assert CORE_ID not in memory_ids(home_dir)
    refresh_ha(home_dir, T0 + timedelta(hours=2))
    _o, _i, data = check_stable(
        home_dir, stable_obj(core="2026.2.0"),
        now=T0 + timedelta(hours=2),
    )
    assert item_by_id(data, CORE_ID)["status"] == "new"
    assert CORE_ID in data["wake"]


def test_caught_up_acknowledged_is_remembered_and_stays_quiet(tmp_path):
    home_dir = home(tmp_path)
    check_stable(home_dir, stable_obj(core="2026.2.0"))
    do_ack(home_dir, CORE_ID, now=T0 + timedelta(hours=1))
    refresh_ha(home_dir, T0 + timedelta(hours=2), ha_rows(core="2026.2.0"))
    _o, _i, data = check_stable(
        home_dir, stable_obj(core="2026.2.0"),
        now=T0 + timedelta(hours=2),
    )
    assert item_by_id(data, CORE_ID) is None
    assert CORE_ID in memory_ids(home_dir)
    refresh_ha(home_dir, T0 + timedelta(hours=3))
    _o, _i, data = check_stable(
        home_dir, stable_obj(core="2026.2.0"),
        now=T0 + timedelta(hours=3),
    )
    assert item_by_id(data, CORE_ID)["status"] == "acked"
    assert CORE_ID not in data["wake"]


def test_stable_went_back_forgets_unacknowledged(tmp_path):
    home_dir = home(tmp_path)
    check_stable(home_dir, stable_obj(core="2026.2.0"))
    _o, _i, data = check_stable(
        home_dir, stable_obj(core="2026.1.3"),
        now=T0 + timedelta(hours=1),
    )
    assert release_items(data) == {}
    assert CORE_ID not in memory_ids(home_dir)
    _o, _i, data = check_stable(
        home_dir, stable_obj(core="2026.2.0"),
        now=T0 + timedelta(hours=2),
    )
    assert item_by_id(data, CORE_ID)["status"] == "new"


def test_switched_off_forgets_unacked_but_remembers_acked(tmp_path):
    home_dir = home(tmp_path)
    check_stable(
        home_dir,
        stable_obj(core="2026.2.0", supervisor="2026.2.0"),
    )
    do_ack(home_dir, CORE_ID, now=T0 + timedelta(hours=1))
    set_ha_enabled(home_dir, False)
    _o, _i, data = check_stable(
        home_dir, stable_obj(core="2026.2.0", supervisor="2026.2.0"),
        now=T0 + timedelta(hours=2),
    )
    assert release_items(data) == {}
    assert "home_assistant" in data["not_watched"]
    assert CORE_ID in memory_ids(home_dir)
    assert SUP_ID not in memory_ids(home_dir)
    # Back on: the acked one stays quiet, the forgotten one is new.
    set_ha_enabled(home_dir, True)
    refresh_ha(home_dir, T0 + timedelta(hours=3))
    _o, _i, data = check_stable(
        home_dir, stable_obj(core="2026.2.0", supervisor="2026.2.0"),
        now=T0 + timedelta(hours=3),
    )
    assert item_by_id(data, CORE_ID)["status"] == "acked"
    assert CORE_ID not in data["wake"]
    assert item_by_id(data, SUP_ID)["status"] == "new"
    assert SUP_ID in data["wake"]


def test_ack_remembered_exactly_400_days_then_forgotten(tmp_path):
    home_dir = home(tmp_path)
    check_stable(home_dir, stable_obj(core="2026.2.0"))
    ack_now = T0 + timedelta(hours=1)
    do_ack(home_dir, CORE_ID, now=ack_now)
    at_400 = ack_now + timedelta(days=400)
    refresh_ha(home_dir, at_400)
    _o, _i, data = check_stable(
        home_dir, stable_obj(core="2026.2.0"), now=at_400)
    assert CORE_ID in memory_ids(home_dir)
    assert item_by_id(data, CORE_ID)["status"] == "acked"
    _o, _i, data = check_stable(
        home_dir, stable_obj(core="2026.2.0"),
        now=at_400 + timedelta(seconds=1),
    )
    assert item_by_id(data, CORE_ID)["status"] == "new"
    assert CORE_ID in data["wake"]


# --- ack rules (brief rule 10) ------------------------------------------


def test_ack_returns_unknown_relation(tmp_path):
    home_dir = home(tmp_path)
    check_stable(home_dir, stable_obj(core="2026.2.0"))
    outcome, _info = do_ack(home_dir, CORE_ID)
    assert outcome.exit_code == 0, outcome.envelope
    data = outcome.envelope["data"]
    assert data["id"] == CORE_ID
    assert data["relation"] == "unknown"
    assert data["acked_at"] == fmt(T0)


def test_ack_with_fixed_version_is_bad_params_even_when_tracked(
        tmp_path):
    home_dir = home(tmp_path)
    check_stable(home_dir, stable_obj(core="2026.2.0"))
    outcome, _info = do_ack(home_dir, CORE_ID, fixed="2026.2.0")
    assert_error(outcome, "bad_params")
    outcome, _info = do_ack(
        home_dir, "ha_release:ha_core:2026.9.9", fixed="2026.2.0")
    assert_error(outcome, "bad_params")


def test_ack_untracked_release_is_not_found(tmp_path):
    home_dir = home(tmp_path)
    check_stable(home_dir, stable_obj(core="2026.2.0"))
    outcome, _info = do_ack(home_dir, "ha_release:ha_core:2026.9.9")
    assert_error(outcome, "not_found")


def test_acked_item_stays_quiet_while_still_behind(tmp_path):
    home_dir = home(tmp_path)
    check_stable(home_dir, stable_obj(core="2026.2.0"))
    do_ack(home_dir, CORE_ID, now=T0 + timedelta(hours=1))
    _o, _i, data = check_stable(
        home_dir, stable_obj(core="2026.2.0"),
        now=T0 + timedelta(days=30),
    )
    # The save is stale by then, so refresh it as the morning run would.
    refresh_ha(home_dir, T0 + timedelta(days=30))
    _o, _i, data = check_stable(
        home_dir, stable_obj(core="2026.2.0"),
        now=T0 + timedelta(days=30),
    )
    assert item_by_id(data, CORE_ID)["status"] == "acked"
    assert CORE_ID not in data["wake"]


# --- get, and the 50-item limit staying kev-only (brief rule 11) --------


def test_get_returns_saved_release_item(tmp_path):
    home_dir = home(tmp_path)
    outcome, _info, _data = check_stable(
        home_dir, stable_obj(core="2026.2.0"))
    saved_id = outcome.envelope["saved"]
    got, _info = run(
        home_dir, "housesitter.security_watch.get", {"id": saved_id})
    data = data_of(got)
    assert item_by_id(data, CORE_ID) is not None
    assert source_row(data, "ha_stable")["result"] == "read"
    paged, _info = run(
        home_dir, "housesitter.security_watch.get",
        {"id": saved_id, "section": "items", "offset": 0},
    )
    assert item_by_id(data_of(paged), CORE_ID) is not None


def test_kev_limit_does_not_cap_release_items(tmp_path):
    home_dir = home(tmp_path)
    entries = [
        kev_entry(f"CVE-2026-{10000 + n}", "Apple") for n in range(60)
    ]
    set_routes(make_routes(entries, stable=stable_obj(core="2026.2.0")))
    _o, _i, data = do_check(home_dir)
    kev_wake = [i for i in data["wake"] if i.startswith("kev:")]
    assert len(kev_wake) == 50
    assert CORE_ID in data["wake"]
    assert item_by_id(data, CORE_ID)["status"] == "new"
