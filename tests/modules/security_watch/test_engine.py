"""Tests for security_watch.engine (spec sections 4.1, 4.2, 5.3 to 5.5).

Everything is exercised through ``evaluate`` and ``acknowledge`` with
invented data. Memory shape is never asserted directly; only that it
survives a JSON round trip and drives the next run.
"""

import copy
import json
from datetime import datetime, timedelta, timezone

import pytest

from housesitter.modules.security_watch import engine
from housesitter.sdk import InstalledVersion, InstalledVersions

T0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
DAY = timedelta(hours=24)
ITEM_KEYS = {
    "id",
    "product",
    "title",
    "url",
    "published_at",
    "installed_version",
    "fixed_version",
    "fixed_source",
    "relation",
    "needs_reading",
    "severity",
    "known_exploited",
    "cves",
    "cve_count",
    "status",
}
ADVISORY_ID = "ha_advisory:GHSA-aaaa-bbbb-cccc:ha_core"
BLOG_ID = "ha_blog:blog/security-release-example"


def at(**kwargs):
    return T0 + timedelta(**kwargs)


def row(title, model=None, version=None):
    return InstalledVersion(title=title, model=model, version=version, count=1)


def ha_rec(now, core="2026.1.3", problem=None, rows=None):
    if rows is None:
        rows = [
            row("Home Assistant Core", None, core),
            row("Home Assistant Operating System", None, "17.1"),
        ]
    return InstalledVersions(
        module_id="home_assistant",
        collected_at=None if problem else now,
        versions=tuple(rows),
        problem=problem,
    )


def uni_rec(now, rows=None, problem=None):
    if rows is None:
        rows = [
            row("UniFi Network", None, "10.5.67"),
            row("UniFi OS", "UDMPRO", "5.1.19"),
        ]
    return InstalledVersions(
        module_id="unifi_wifi",
        collected_at=None if problem else now,
        versions=tuple(rows),
        problem=problem,
    )


def make_facts(blog=None, advisories=None, kev="empty", cves=None,
               pending=None, failing=None):
    if kev == "empty":
        kev = {"all": [], "ubiquiti": []}
    return {
        "blog": blog or [],
        "advisories": advisories or [],
        "kev": kev,
        "cves": cves or {},
        "pending": pending or {},
        "failing": failing or [],
    }


def advisory(aid="GHSA-aaaa-bbbb-cccc", product="ha_core",
             ranges=None, severity="high", cve="CVE-2026-00001",
             published="2026-01-01T00:00:00Z", title="Example flaw"):
    if ranges is None:
        ranges = [["<2026.2.0", "2026.2.0"]]
    return {
        "id": aid,
        "title": title,
        "url": "https://github.com/advisories/example",
        "published_at": published,
        "severity": severity,
        "cve": cve,
        "products": {product: ranges},
    }


def blog_post(pid=BLOG_ID, published="2026-01-01T00:00:00Z"):
    return {
        "id": pid,
        "title": "Security release example",
        "url": "https://www.home-assistant.io/blog/security-example/",
        "published_at": published,
    }


def ent(less_than, version="0", status="affected"):
    entry = {"version": version, "status": status}
    if less_than is not None:
        entry["lessThan"] = less_than
    return entry


def u_cve(cid, bulletin="bulletin-example", name="Dream Machines",
          entries=None, severity="high", published="2026-01-01T00:00:00Z",
          url="https://www.ui.com/releases/bulletin-example/",
          title=None, products=None):
    if products is None:
        if entries is None:
            entries = [ent("5.1.20")]
        products = [{"name": name, "versions": entries}]
    return {
        "id": cid,
        "rejected": False,
        "bulletin": bulletin,
        "title": title if title is not None else bulletin,
        "url": url,
        "published_at": published,
        "severity": severity,
        "products": products,
    }


def network_cve(cid="CVE-2026-10001", fix="10.6.0", **kwargs):
    return u_cve(cid, name="UniFi Network Application",
                 entries=[ent(fix)], **kwargs)


def run(facts, memory, installed, now, stale=48):
    return engine.evaluate(facts, memory, installed, stale, now)


def by_id(result, item_id):
    for item in result.items:
        if item["id"] == item_id:
            return item
    return None


def statuses(result):
    return {item["id"]: item["status"] for item in result.items}


def ack(memory, item_id, when, outcome="told_owner", fixed=None):
    return engine.acknowledge(memory, item_id, outcome, fixed, when)


# --- Home Assistant advisories: fields and the 5.4 table ---


def test_advisory_affected_with_fix_wakes_new_with_exact_fields():
    result = run(make_facts(advisories=[advisory()]), {}, [ha_rec(T0)], T0)
    assert result.wake == [ADVISORY_ID]
    assert len(result.items) == 1
    item = result.items[0]
    assert set(item) == ITEM_KEYS
    assert item["id"] == ADVISORY_ID
    assert item["product"] == "ha_core"
    assert item["title"] == "Example flaw"
    assert item["url"] == "https://github.com/advisories/example"
    assert item["published_at"] == "2026-01-01T00:00:00Z"
    assert item["installed_version"] == "2026.1.3"
    assert item["fixed_version"] == "2026.2.0"
    assert item["fixed_source"] == "vendor"
    assert item["relation"] == "affected"
    assert item["needs_reading"] is False
    assert item["severity"] == "high"
    assert item["known_exploited"] is False
    assert item["cves"] == ["CVE-2026-00001"]
    assert item["cve_count"] == 1
    assert item["status"] == "new"


@pytest.mark.parametrize(
    "ranges,severity,kev_cves,item_relation,expected_wake,expected_status",
    [
        # affected, no fix, known exploited: wakes
        ([["<9999.0.0", "N/A"]], "high", ["CVE-2026-00001"],
         "affected", True, "new"),
        # affected, no fix, not known exploited: listed only
        ([["<9999.0.0", "N/A"]], "high", [], "affected", False, "listed"),
        # affected, no fix, KEV never read: listed, known_exploited None
        ([["<9999.0.0", "N/A"]], "critical", None,
         "affected", False, "listed"),
        # unknown, known exploited and critical: wakes
        ([["garbage", "N/A"]], "critical", ["CVE-2026-00001"],
         "unknown", True, "new"),
        # unknown, known exploited but less than critical: wakes
        # at any severity (coverage section 5.1 changed this row)
        ([["garbage", "N/A"]], "high", ["CVE-2026-00001"],
         "unknown", True, "new"),
        # unknown, critical but not known exploited: listed
        ([["garbage", "N/A"]], "critical", [], "unknown", False, "listed"),
        # unknown, critical, KEV never read: listed
        ([["garbage", "N/A"]], "critical", None, "unknown", False, "listed"),
        # unknown with a fix named but not critical/KEV: listed
        ([["garbage", "2026.2.0"]], "low", [], "unknown", False, "listed"),
    ],
)
def test_wake_table(ranges, severity, kev_cves, item_relation,
                    expected_wake, expected_status):
    kev = None if kev_cves is None else {"all": kev_cves, "ubiquiti": []}
    facts = make_facts(
        advisories=[advisory(ranges=ranges, severity=severity)], kev=kev
    )
    result = run(facts, {}, [ha_rec(T0)], T0)
    item = by_id(result, ADVISORY_ID)
    assert item is not None
    assert item["relation"] == item_relation
    assert item["fixed_source"] is None if item["fixed_version"] is None \
        else item["fixed_source"] == "vendor"
    assert item["status"] == expected_status
    assert (ADVISORY_ID in result.wake) is expected_wake
    if kev_cves is None:
        assert item["known_exploited"] is None


def test_affected_no_fix_known_exploited_none_when_no_cve():
    facts = make_facts(advisories=[advisory(ranges=[["<9999.0.0", "N/A"]],
                                            cve=None)])
    result = run(facts, {}, [ha_rec(T0)], T0)
    item = by_id(result, ADVISORY_ID)
    assert item["known_exploited"] is None
    assert item["cves"] == []
    assert item["cve_count"] == 0
    assert item["status"] == "listed"


def test_not_affected_not_listed_and_ack_is_none():
    # Installed version has the fix already.
    result = run(make_facts(advisories=[advisory()]), {},
                 [ha_rec(T0, core="2026.2.0")], T0)
    assert result.items == []
    assert result.wake == []
    assert ack(result.memory, ADVISORY_ID, T0) is None


def test_no_item_for_product_not_installed():
    facts = make_facts(advisories=[advisory(product="ha_supervisor")])
    result = run(facts, {}, [ha_rec(T0)], T0)
    assert result.items == []


def test_no_advisory_item_without_core_row():
    rows = [row("Home Assistant Operating System", None, "17.1")]
    result = run(make_facts(advisories=[advisory()]), {},
                 [ha_rec(T0, rows=rows)], T0)
    assert result.items == []


def test_multiple_installed_rows_show_lowest_affected():
    rows = [
        row("Home Assistant Core", None, "2026.9.0"),
        row("Home Assistant Core", None, "2026.1.3"),
    ]
    result = run(make_facts(advisories=[advisory()]), {},
                 [ha_rec(T0, rows=rows)], T0)
    item = by_id(result, ADVISORY_ID)
    assert item["relation"] == "affected"
    assert item["installed_version"] == "2026.1.3"


def test_junk_and_overlong_installed_versions_are_unknown():
    for junk in ("junk", "1234567890.1", "2026.6.0b1", None):
        rows = [row("Home Assistant Core", None, junk)]
        result = run(make_facts(advisories=[advisory()]), {},
                     [ha_rec(T0, rows=rows)], T0)
        item = by_id(result, ADVISORY_ID)
        assert item is not None, junk
        assert item["relation"] == "unknown"
        assert item["installed_version"] == junk
        assert item["fixed_version"] == "2026.2.0"
        assert item["status"] == "listed"


def test_unknown_exploited_severity_none_wakes():
    facts = make_facts(
        advisories=[advisory(ranges=[["garbage", "N/A"]], severity=None)],
        kev={"all": ["CVE-2026-00001"], "ubiquiti": []},
    )
    result = run(facts, {}, [ha_rec(T0)], T0)
    item = by_id(result, ADVISORY_ID)
    assert item["severity"] is None
    # Known exploited wakes at any severity, including none.
    assert item["status"] == "new"
    assert result.wake == [ADVISORY_ID]


# --- Sequences: new, waiting, reminder, ack, quiet, change, new ---


def test_waiting_then_reminder_at_exactly_24_hours():
    facts = make_facts(advisories=[advisory()])
    first = run(facts, {}, [ha_rec(T0)], T0)
    assert statuses(first)[ADVISORY_ID] == "new"

    soon = run(facts, first.memory, [ha_rec(at(hours=1))], at(hours=1))
    assert statuses(soon)[ADVISORY_ID] == "waiting"
    assert soon.wake == []

    almost = run(facts, soon.memory,
                 [ha_rec(T0 + DAY - timedelta(seconds=1))],
                 T0 + DAY - timedelta(seconds=1))
    assert statuses(almost)[ADVISORY_ID] == "waiting"

    exact = run(facts, almost.memory, [ha_rec(T0 + DAY)], T0 + DAY)
    assert statuses(exact)[ADVISORY_ID] == "reminder"
    assert exact.wake == [ADVISORY_ID]

    after = run(facts, exact.memory, [ha_rec(T0 + DAY + timedelta(hours=2))],
                T0 + DAY + timedelta(hours=2))
    assert statuses(after)[ADVISORY_ID] == "waiting"
    assert after.wake == []


def test_clock_stepping_back_is_reminder():
    # A woke_at in the future (clock was ahead) counts as overdue.
    facts = make_facts(advisories=[advisory()])
    first = run(facts, {}, [ha_rec(T0)], T0)
    earlier = run(facts, first.memory, [ha_rec(at(hours=-2))], at(hours=-2))
    assert statuses(earlier)[ADVISORY_ID] == "reminder"
    assert earlier.wake == [ADVISORY_ID]

    # woke_at was reset to the earlier now, so an hour later is waiting.
    after = run(facts, earlier.memory, [ha_rec(at(hours=-1))], at(hours=-1))
    assert statuses(after)[ADVISORY_ID] == "waiting"
    assert after.wake == []


def test_ack_quiet_then_change_then_new_waiting_reminder_ack():
    facts = make_facts(advisories=[advisory()])
    first = run(facts, {}, [ha_rec(T0)], T0)
    acked_memory, record = ack(first.memory, ADVISORY_ID, at(hours=1))
    assert record == {
        "id": ADVISORY_ID,
        "outcome": "told_owner",
        "relation": "affected",
        "acked_at": "2026-01-01T13:00:00Z",
    }
    quiet = run(facts, acked_memory, [ha_rec(at(hours=2))], at(hours=2))
    assert statuses(quiet)[ADVISORY_ID] == "acked"
    assert quiet.wake == []

    changed_facts = make_facts(advisories=[advisory(
        ranges=[["<2026.3.0", "2026.3.0"]])])
    rewoke = run(changed_facts, quiet.memory, [ha_rec(at(hours=3))],
                 at(hours=3))
    assert statuses(rewoke)[ADVISORY_ID] == "new"
    assert rewoke.wake == [ADVISORY_ID]

    waiting = run(changed_facts, rewoke.memory, [ha_rec(at(hours=4))],
                  at(hours=4))
    assert statuses(waiting)[ADVISORY_ID] == "waiting"

    reminder_at = at(hours=3) + DAY
    reminder = run(changed_facts, waiting.memory, [ha_rec(reminder_at)],
                   reminder_at)
    assert statuses(reminder)[ADVISORY_ID] == "reminder"

    acked_again, _record = ack(reminder.memory, ADVISORY_ID,
                               reminder_at + timedelta(hours=1),
                               outcome="no_action")
    quiet_again = run(changed_facts, acked_again,
                      [ha_rec(reminder_at + timedelta(hours=2))],
                      reminder_at + timedelta(hours=2))
    assert statuses(quiet_again)[ADVISORY_ID] == "acked"
    assert quiet_again.wake == []


def _acked_advisory(advisory_kwargs=None, kev="empty", core="2026.1.3"):
    """First run plus ack; returns (facts, acked memory)."""
    advisory_kwargs = advisory_kwargs or {}
    facts = make_facts(advisories=[advisory(**advisory_kwargs)], kev=kev)
    first = run(facts, {}, [ha_rec(T0, core=core)], T0)
    assert by_id(first, ADVISORY_ID) is not None
    acked_memory, _record = ack(first.memory, ADVISORY_ID, at(hours=1))
    return facts, acked_memory


def test_new_fix_named_after_ack_wakes_only_with_table():
    _facts, memory = _acked_advisory(
        {"ranges": [["<9999.0.0", "N/A"]], "severity": "low"})
    # Sanity: listed, acked, quiet while there is no fix.
    still = run(_facts, memory, [ha_rec(at(hours=2))], at(hours=2))
    assert statuses(still)[ADVISORY_ID] == "acked"
    fixed_facts = make_facts(advisories=[advisory(
        ranges=[["<2026.2.0", "2026.2.0"]], severity="low")])
    result = run(fixed_facts, still.memory, [ha_rec(at(hours=3))],
                 at(hours=3))
    assert statuses(result)[ADVISORY_ID] == "new"
    assert result.wake == [ADVISORY_ID]


def test_fix_disappearing_after_ack_is_not_a_change():
    kev = {"all": ["CVE-2026-00001"], "ubiquiti": []}
    _facts, memory = _acked_advisory(kev=kev)
    no_fix_facts = make_facts(
        advisories=[advisory(ranges=[["<9999.0.0", "N/A"]])], kev=kev)
    result = run(no_fix_facts, memory, [ha_rec(at(hours=2))], at(hours=2))
    assert statuses(result)[ADVISORY_ID] == "acked"
    assert result.wake == []


def test_same_fix_different_text_after_ack_is_not_a_change():
    _facts, memory = _acked_advisory(
        {"ranges": [["<2026.02", "2026.02"]]})
    same_facts = make_facts(advisories=[advisory(
        ranges=[["<2026.2.0", "2026.2.0"]])])
    result = run(same_facts, memory, [ha_rec(at(hours=2))], at(hours=2))
    assert statuses(result)[ADVISORY_ID] == "acked"
    assert result.wake == []


def test_severity_rise_after_ack_wakes_and_drop_does_not():
    _facts, memory = _acked_advisory({"severity": "low"})
    risen = make_facts(advisories=[advisory(severity="critical")])
    result = run(risen, memory, [ha_rec(at(hours=2))], at(hours=2))
    assert statuses(result)[ADVISORY_ID] == "new"

    _facts2, memory2 = _acked_advisory({"severity": "critical"})
    dropped = make_facts(advisories=[advisory(severity="low")])
    result2 = run(dropped, memory2, [ha_rec(at(hours=2))], at(hours=2))
    assert statuses(result2)[ADVISORY_ID] == "acked"
    assert result2.wake == []


def test_severity_none_to_low_is_a_rise():
    kev = {"all": ["CVE-2026-00001"], "ubiquiti": []}
    _facts, memory = _acked_advisory(
        {"ranges": [["<9999.0.0", "N/A"]], "severity": None}, kev=kev)
    risen = make_facts(
        advisories=[advisory(ranges=[["<9999.0.0", "N/A"]],
                             severity="low")], kev=kev)
    result = run(risen, memory, [ha_rec(at(hours=2))], at(hours=2))
    assert statuses(result)[ADVISORY_ID] == "new"


def test_entering_kev_after_ack_wakes():
    _facts, memory = _acked_advisory(
        {"ranges": [["<9999.0.0", "N/A"]], "severity": "low"})
    exploited = make_facts(
        advisories=[advisory(ranges=[["<9999.0.0", "N/A"]], severity="low")],
        kev={"all": ["CVE-2026-00001"], "ubiquiti": []})
    result = run(exploited, memory, [ha_rec(at(hours=2))], at(hours=2))
    assert statuses(result)[ADVISORY_ID] == "new"


def test_entering_kev_from_unread_after_ack_wakes():
    _facts, memory = _acked_advisory(
        {"ranges": [["<9999.0.0", "N/A"]], "severity": "low"}, kev=None)
    exploited = make_facts(
        advisories=[advisory(ranges=[["<9999.0.0", "N/A"]], severity="low")],
        kev={"all": ["CVE-2026-00001"], "ubiquiti": []})
    result = run(exploited, memory, [ha_rec(at(hours=2))], at(hours=2))
    assert statuses(result)[ADVISORY_ID] == "new"


def test_change_after_ack_needs_table_too():
    # Severity rises to critical, but affected without a fix and not in
    # KEV does not meet the table.
    _facts, memory = _acked_advisory(
        {"ranges": [["<9999.0.0", "N/A"]], "severity": "low"})
    changed = make_facts(advisories=[advisory(
        ranges=[["<9999.0.0", "N/A"]], severity="critical")])
    result = run(changed, memory, [ha_rec(at(hours=2))], at(hours=2))
    assert statuses(result)[ADVISORY_ID] == "acked"
    assert result.wake == []


def test_kev_entry_after_ack_wakes_at_any_severity():
    _facts, memory = _acked_advisory(
        {"ranges": [["garbage", "N/A"]], "severity": "high"})
    exploited = make_facts(
        advisories=[advisory(ranges=[["garbage", "N/A"]],
                             severity="high")],
        kev={"all": ["CVE-2026-00001"], "ubiquiti": []})
    result = run(exploited, memory, [ha_rec(at(hours=2))], at(hours=2))
    assert by_id(result, ADVISORY_ID)["relation"] == "unknown"
    # Entering KEV now meets the table at any severity, so the
    # acknowledged advisory wakes again as new.
    assert statuses(result)[ADVISORY_ID] == "new"
    assert result.wake == [ADVISORY_ID]


def test_unknown_to_affected_after_ack_wakes():
    _facts, memory = _acked_advisory(
        {"ranges": [["garbage", "2026.2.0"]], "severity": "low"})
    readable = make_facts(advisories=[advisory(
        ranges=[["<2026.2.0", "2026.2.0"]], severity="low")])
    result = run(readable, memory, [ha_rec(at(hours=2))], at(hours=2))
    assert statuses(result)[ADVISORY_ID] == "new"


def test_fixed_change_only_counts_with_same_relation():
    kev = {"all": ["CVE-2026-00001"], "ubiquiti": []}
    _facts, memory = _acked_advisory({"severity": "critical"}, kev=kev)
    # Now unknown (unreadable range) with a different fix, still
    # critical and in KEV so the table is met, but the relation changed.
    changed = make_facts(
        advisories=[advisory(ranges=[["garbage", "2026.3.0"]],
                             severity="critical")], kev=kev)
    result = run(changed, memory, [ha_rec(at(hours=2))], at(hours=2))
    item = by_id(result, ADVISORY_ID)
    assert item["relation"] == "unknown"
    assert statuses(result)[ADVISORY_ID] == "acked"
    assert result.wake == []


def test_close_silently_then_reopen_as_new():
    facts = make_facts(advisories=[advisory()])
    first = run(facts, {}, [ha_rec(T0)], T0)
    assert statuses(first)[ADVISORY_ID] == "new"

    fixed = run(facts, first.memory, [ha_rec(at(hours=1), core="2026.2.0")],
                at(hours=1))
    assert fixed.items == []
    assert fixed.wake == []
    assert ack(fixed.memory, ADVISORY_ID, at(hours=2)) is None

    back_at = at(hours=3) + DAY
    reopened = run(facts, fixed.memory, [ha_rec(back_at, core="2026.1.0")],
                   back_at)
    assert statuses(reopened)[ADVISORY_ID] == "new"
    assert reopened.wake == [ADVISORY_ID]


def test_acked_item_closes_and_reopens_as_new():
    _facts, memory = _acked_advisory()
    facts = make_facts(advisories=[advisory()])
    closed = run(facts, memory, [ha_rec(at(hours=2), core="2026.9.0")],
                 at(hours=2))
    assert closed.items == []
    reopened = run(facts, closed.memory,
                   [ha_rec(at(hours=3), core="2026.1.3")], at(hours=3))
    assert statuses(reopened)[ADVISORY_ID] == "new"
    assert reopened.wake == [ADVISORY_ID]


def test_stale_boundary_and_stale_comparison():
    facts = make_facts(advisories=[advisory()])
    # Exactly stale_after_hours old: still fresh.
    edge_now = T0 + timedelta(hours=48)
    edge = run(facts, {}, [ha_rec(T0)], edge_now)
    assert by_id(edge, ADVISORY_ID)["relation"] == "affected"
    assert edge.problems == []

    # One second older: stale. Unknown, but the real version and a fix
    # are still shown.
    stale_now = edge_now + timedelta(seconds=1)
    stale = run(facts, edge.memory, [ha_rec(T0)], stale_now)
    item = by_id(stale, ADVISORY_ID)
    assert item["relation"] == "unknown"
    assert item["installed_version"] == "2026.1.3"
    assert item["fixed_version"] == "2026.2.0"
    # It woke at the previous run, less than 24 hours ago.
    assert item["status"] == "waiting"
    assert stale.problems == [{
        "id": "problem:versions_stale:home_assistant",
        "code": "versions_stale",
        "subject": "home_assistant",
        "since": "2026-01-03T12:00:01Z",
    }]
    assert stale.wake == ["problem:versions_stale:home_assistant"]


def test_stale_is_per_module():
    facts = make_facts(
        advisories=[advisory()],
        cves={"CVE-2026-10001": network_cve()},
    )
    installed = [ha_rec(T0), uni_rec(at(hours=49))]
    result = run(facts, {}, installed, at(hours=49))
    assert by_id(result, ADVISORY_ID)["relation"] == "unknown"
    uni_item = by_id(result, "unifi:bulletin-example:unifi_network")
    assert uni_item["relation"] == "affected"
    assert uni_item["status"] == "new"
    assert [p["subject"] for p in result.problems] == ["home_assistant"]


def test_stale_interlude_does_not_rewake_acked_item():
    _facts, memory = _acked_advisory()
    facts = make_facts(advisories=[advisory()])
    stale_run = run(facts, memory,
                    [ha_rec(T0)], at(hours=49))
    # ha_rec(T0) collected at T0, run 49h later: stale, unknown.
    assert by_id(stale_run, ADVISORY_ID)["relation"] == "unknown"
    assert statuses(stale_run)[ADVISORY_ID] == "acked"

    fresh = run(facts, stale_run.memory, [ha_rec(at(hours=50))],
                at(hours=50))
    assert by_id(fresh, ADVISORY_ID)["relation"] == "affected"
    assert statuses(fresh)[ADVISORY_ID] == "acked"
    assert fresh.wake == []


def test_change_arriving_while_stale_wakes_when_fresh_returns():
    _facts, memory = _acked_advisory()
    changed = make_facts(advisories=[advisory(
        ranges=[["<2026.3.0", "2026.3.0"]])])
    stale_run = run(changed, memory, [ha_rec(T0)], at(hours=49))
    assert statuses(stale_run)[ADVISORY_ID] == "acked"
    fresh = run(changed, stale_run.memory, [ha_rec(at(hours=50))],
                at(hours=50))
    assert statuses(fresh)[ADVISORY_ID] == "new"
    assert fresh.wake == [ADVISORY_ID]


def test_missing_versions_preserve_memory_and_problem_wakes_once():
    facts = make_facts(advisories=[advisory()])
    first = run(facts, {}, [ha_rec(T0)], T0)
    assert statuses(first)[ADVISORY_ID] == "new"

    missing = run(facts, first.memory, [ha_rec(at(hours=1), problem="missing")],
                  at(hours=1))
    assert missing.items == []
    assert missing.problems == [{
        "id": "problem:versions_missing:home_assistant",
        "code": "versions_missing",
        "subject": "home_assistant",
        "since": "2026-01-01T13:00:00Z",
    }]
    assert missing.wake == ["problem:versions_missing:home_assistant"]
    assert missing.installed == []

    again = run(facts, missing.memory,
                [ha_rec(at(hours=2), problem="missing")], at(hours=2))
    assert again.problems[0]["since"] == "2026-01-01T13:00:00Z"
    assert again.wake == []

    back_at = T0 + DAY + timedelta(hours=1)
    back = run(facts, again.memory, [ha_rec(back_at)], back_at)
    # The original wake was over 24 hours ago, so this is a reminder.
    assert statuses(back)[ADVISORY_ID] == "reminder"
    assert back.wake == [ADVISORY_ID]
    assert back.problems == []


def test_unreadable_versions_problem_and_no_items():
    facts = make_facts(advisories=[advisory()])
    result = run(facts, {}, [ha_rec(T0, problem="unreadable")], T0)
    assert result.items == []
    assert result.problems == [{
        "id": "problem:versions_unreadable:home_assistant",
        "code": "versions_unreadable",
        "subject": "home_assistant",
        "since": "2026-01-01T12:00:00Z",
    }]


def test_facts_gone_drops_item_and_return_is_new():
    facts = make_facts(advisories=[advisory()])
    first = run(facts, {}, [ha_rec(T0)], T0)
    gone = run(make_facts(), first.memory, [ha_rec(at(hours=1))],
               at(hours=1))
    assert gone.items == []
    assert ack(gone.memory, ADVISORY_ID, at(hours=1)) is None

    back = run(facts, gone.memory, [ha_rec(at(hours=2))], at(hours=2))
    assert statuses(back)[ADVISORY_ID] == "new"
    assert back.wake == [ADVISORY_ID]


# --- Blog posts ---


def test_blog_needs_reading_wakes_and_reminds():
    facts = make_facts(blog=[blog_post()])
    first = run(facts, {}, [ha_rec(T0)], T0)
    item = by_id(first, BLOG_ID)
    assert set(item) == ITEM_KEYS
    assert item["product"] == "ha_core"
    assert item["needs_reading"] is True
    assert item["relation"] == "unknown"
    assert item["fixed_version"] is None
    assert item["fixed_source"] is None
    assert item["installed_version"] == "2026.1.3"
    assert item["severity"] is None
    assert item["known_exploited"] is None
    assert item["cves"] == []
    assert item["cve_count"] == 0
    assert item["status"] == "new"
    assert first.wake == [BLOG_ID]

    waiting = run(facts, first.memory, [ha_rec(at(hours=1))], at(hours=1))
    assert statuses(waiting)[BLOG_ID] == "waiting"
    reminder = run(facts, waiting.memory, [ha_rec(T0 + DAY)], T0 + DAY)
    assert statuses(reminder)[BLOG_ID] == "reminder"
    assert reminder.wake == [BLOG_ID]


def test_blog_listed_and_wakes_with_missing_versions():
    facts = make_facts(blog=[blog_post()])
    result = run(facts, {}, [ha_rec(T0, problem="missing")], T0)
    item = by_id(result, BLOG_ID)
    assert item is not None
    assert item["needs_reading"] is True
    assert item["installed_version"] is None
    assert item["status"] == "new"
    assert BLOG_ID in result.wake


def test_blog_not_listed_when_home_assistant_off():
    facts = make_facts(blog=[blog_post()])
    result = run(facts, {}, [uni_rec(T0)], T0)
    assert result.items == []


def test_blog_ack_without_fixed_is_done():
    facts = make_facts(blog=[blog_post()])
    first = run(facts, {}, [ha_rec(T0)], T0)
    memory, record = ack(first.memory, BLOG_ID, at(hours=1))
    assert record["relation"] == "unknown"
    assert record["outcome"] == "told_owner"
    result = run(facts, memory, [ha_rec(at(hours=2))], at(hours=2))
    assert result.items == []
    assert result.wake == []


def test_blog_ack_with_fixed_affected_then_quiet():
    facts = make_facts(blog=[blog_post()])
    first = run(facts, {}, [ha_rec(T0)], T0)
    memory, record = ack(first.memory, BLOG_ID, at(hours=1),
                         fixed="2026.2.0")
    assert record["relation"] == "affected"
    result = run(facts, memory, [ha_rec(at(hours=2))], at(hours=2))
    item = by_id(result, BLOG_ID)
    assert item["relation"] == "affected"
    assert item["fixed_version"] == "2026.2.0"
    assert item["fixed_source"] == "muse_read"
    assert item["needs_reading"] is False
    assert item["status"] == "acked"
    assert result.wake == []


def test_blog_ack_with_fixed_already_installed():
    facts = make_facts(blog=[blog_post()])
    first = run(facts, {}, [ha_rec(T0, core="2026.3.0")], T0)
    _memory, record = ack(first.memory, BLOG_ID, at(hours=1),
                          fixed="2026.2.0")
    assert record["relation"] == "not_affected"


def test_blog_ack_with_fixed_when_stale_is_unknown():
    facts = make_facts(blog=[blog_post()])
    first = run(facts, {}, [ha_rec(T0)], T0 + timedelta(hours=49))
    item = by_id(first, BLOG_ID)
    assert item["installed_version"] == "2026.1.3"
    _memory, record = ack(first.memory, BLOG_ID,
                          T0 + timedelta(hours=50), fixed="2026.2.0")
    assert record["relation"] == "unknown"


def test_blog_ack_with_fixed_when_version_missing_is_unknown():
    facts = make_facts(blog=[blog_post()])
    rows = [row("Home Assistant Operating System", None, "17.1")]
    first = run(facts, {}, [ha_rec(T0, rows=rows)], T0)
    _memory, record = ack(first.memory, BLOG_ID, T0, fixed="2026.2.0")
    assert record["relation"] == "unknown"


def test_blog_acked_with_fixed_not_listed_when_versions_missing():
    facts = make_facts(blog=[blog_post()])
    first = run(facts, {}, [ha_rec(T0)], T0)
    memory, _record = ack(first.memory, BLOG_ID, at(hours=1),
                          fixed="2026.2.0")
    missing = run(facts, memory, [ha_rec(at(hours=2), problem="missing")],
                  at(hours=2))
    assert missing.items == []
    back = run(facts, missing.memory, [ha_rec(at(hours=3))], at(hours=3))
    item = by_id(back, BLOG_ID)
    assert item["fixed_source"] == "muse_read"
    assert item["needs_reading"] is False


def test_blog_rewake_ack_without_fixed_keeps_fixed():
    facts = make_facts(blog=[blog_post()])
    first = run(facts, {}, [ha_rec(T0, core="2026.3.0")], T0)
    memory, record = ack(first.memory, BLOG_ID, at(hours=1),
                         fixed="2026.2.0")
    assert record["relation"] == "not_affected"
    closed = run(facts, memory, [ha_rec(at(hours=2), core="2026.3.0")],
                 at(hours=2))
    assert closed.items == []

    # Installed version goes back below the fix: wakes as new again.
    reopened = run(facts, closed.memory, [ha_rec(at(hours=3), core="2026.1.0")],
                   at(hours=3))
    item = by_id(reopened, BLOG_ID)
    assert item["status"] == "new"
    assert item["fixed_source"] == "muse_read"
    assert item["needs_reading"] is False

    memory2, record2 = ack(reopened.memory, BLOG_ID, at(hours=4))
    assert record2["relation"] == "affected"
    quiet = run(facts, memory2, [ha_rec(at(hours=5), core="2026.1.0")],
                at(hours=5))
    item2 = by_id(quiet, BLOG_ID)
    assert item2["fixed_version"] == "2026.2.0"
    assert item2["fixed_source"] == "muse_read"
    assert item2["status"] == "acked"


def test_blog_stale_ack_unknown_then_fresh_affected_wakes():
    facts = make_facts(blog=[blog_post()])
    first = run(facts, {}, [ha_rec(T0)], T0 + timedelta(hours=49))
    memory, record = ack(first.memory, BLOG_ID,
                         T0 + timedelta(hours=50), fixed="2026.2.0")
    assert record["relation"] == "unknown"
    fresh_at = T0 + timedelta(hours=51)
    fresh = run(facts, memory, [ha_rec(fresh_at)], fresh_at)
    item = by_id(fresh, BLOG_ID)
    assert item["relation"] == "affected"
    assert item["status"] == "new"
    assert fresh.wake == [BLOG_ID]


# --- UniFi items ---


def test_unifi_os_item_fields_and_wake():
    cves = {"CVE-2026-20001": u_cve("CVE-2026-20001")}
    result = run(make_facts(cves=cves), {}, [uni_rec(T0)], T0)
    item_id = "unifi:bulletin-example:unifi_os"
    item = by_id(result, item_id)
    assert set(item) == ITEM_KEYS
    assert item["product"] == "unifi_os"
    assert item["title"] == "bulletin-example"
    assert item["url"] == "https://www.ui.com/releases/bulletin-example/"
    assert item["published_at"] == "2026-01-01T00:00:00Z"
    assert item["installed_version"] == "5.1.19"
    assert item["fixed_version"] == "5.1.20"
    assert item["fixed_source"] == "vendor"
    assert item["relation"] == "affected"
    assert item["needs_reading"] is False
    assert item["severity"] == "high"
    assert item["known_exploited"] is False
    assert item["cves"] == ["CVE-2026-20001"]
    assert item["cve_count"] == 1
    assert item["status"] == "new"
    assert result.wake == [item_id]


def test_unifi_network_item():
    cves = {"CVE-2026-10001": network_cve()}
    result = run(make_facts(cves=cves), {}, [uni_rec(T0)], T0)
    item = by_id(result, "unifi:bulletin-example:unifi_network")
    assert item["installed_version"] == "10.5.67"
    assert item["fixed_version"] == "10.6.0"


def test_unifi_no_item_when_product_not_installed():
    rows = [row("UniFi Network", None, "10.5.67")]
    cves = {"CVE-2026-20001": u_cve("CVE-2026-20001")}
    result = run(make_facts(cves=cves), {}, [uni_rec(T0, rows=rows)], T0)
    assert result.items == []


def test_unifi_bulletin_combines_cves_for_shown_row():
    cves = {
        "CVE-2026-20002": u_cve(
            "CVE-2026-20002", entries=[ent("5.1.25")], severity="critical",
            published="2026-01-03T00:00:00Z"),
        "CVE-2026-20001": u_cve(
            "CVE-2026-20001", entries=[ent("5.1.20")], severity="low",
            published="2026-01-02T00:00:00Z"),
        # Not affected for this row: excluded from cves and severity.
        "CVE-2026-20003": u_cve(
            "CVE-2026-20003", entries=[ent("5.1.0")], severity="critical",
            published="2026-01-01T00:00:00Z"),
        # Rejected: ignored entirely, even for published_at.
        "CVE-2026-20004": {"id": "CVE-2026-20004", "rejected": True},
    }
    kev = {"all": ["CVE-2026-20001"], "ubiquiti": []}
    result = run(make_facts(cves=cves, kev=kev), {}, [uni_rec(T0)], T0)
    item = by_id(result, "unifi:bulletin-example:unifi_os")
    assert item["relation"] == "affected"
    # Highest fix among the affected CVEs for the shown row.
    assert item["fixed_version"] == "5.1.25"
    assert item["cves"] == ["CVE-2026-20001", "CVE-2026-20002"]
    assert item["cve_count"] == 2
    assert item["severity"] == "critical"
    assert item["known_exploited"] is True
    # Earliest published_at among the bulletin's non-rejected CVEs
    # (the not-affected CVE counts here, the rejected one does not).
    assert item["published_at"] == "2026-01-01T00:00:00Z"


def test_unifi_unknown_cve_in_bulletin_keeps_affected_row():
    cves = {
        "CVE-2026-20001": u_cve("CVE-2026-20001", entries=[ent("5.1.20")],
                                severity="low"),
        "CVE-2026-20002": u_cve(
            "CVE-2026-20002", entries=[ent("5.1.99", version="bogus")],
            severity="medium"),
    }
    result = run(make_facts(cves=cves), {}, [uni_rec(T0)], T0)
    item = by_id(result, "unifi:bulletin-example:unifi_os")
    assert item["relation"] == "affected"
    # Fix comes only from CVEs with the winning relation.
    assert item["fixed_version"] == "5.1.20"
    assert item["cves"] == ["CVE-2026-20001", "CVE-2026-20002"]
    assert item["severity"] == "medium"


def test_unifi_two_entries_one_cve_worse_wins_highest_fix_of_winners():
    products = [
        {"name": "Dream Machines", "versions": [ent("5.1.20")]},
        {"name": "UDM-Pro", "versions": [ent("bogus", version="0")]},
    ]
    # Second entry: lessThan bogus -> unknown for installed 5.1.19.
    cve = u_cve("CVE-2026-20001", products=products)
    result = run(make_facts(cves={cve["id"]: cve}), {}, [uni_rec(T0)], T0)
    item = by_id(result, "unifi:bulletin-example:unifi_os")
    assert item["relation"] == "affected"
    assert item["fixed_version"] == "5.1.20"


def test_unifi_two_entries_one_cve_highest_fix_among_winning():
    products = [
        {"name": "Dream Machines", "versions": [ent("5.1.20")]},
        {"name": "UDM-Pro", "versions": [ent("5.1.30")]},
    ]
    cve = u_cve("CVE-2026-20001", products=products)
    result = run(make_facts(cves={cve["id"]: cve}), {}, [uni_rec(T0)], T0)
    item = by_id(result, "unifi:bulletin-example:unifi_os")
    assert item["fixed_version"] == "5.1.30"


def test_unifi_several_rows_pick_affected_then_lowest_version():
    rows = [
        row("UniFi OS", "UDMPRO", "5.1.19"),
        row("UniFi device", "U7PRO", "6.0.0"),
        row("UniFi device", "UAPA6B3", "5.0.0"),
    ]
    cve = u_cve("CVE-2026-30001", bulletin="ap-bulletin",
                name="UniFi Access Points", entries=[ent("6.5.0")])
    result = run(make_facts(cves={cve["id"]: cve}), {},
                 [uni_rec(T0, rows=rows)], T0)
    item = by_id(result, "unifi:ap-bulletin:unifi_ap")
    assert item["relation"] == "affected"
    assert item["installed_version"] == "5.0.0"


def test_unifi_affected_row_beats_lower_unknown_row():
    rows = [
        row("UniFi device", "UAPA6B3", "1.0.0"),
        row("UniFi device", "U7PRO", "9.0.0"),
    ]
    affected = u_cve("CVE-2026-30001", bulletin="ap-bulletin",
                     name="U7-Pro", entries=[ent("9.5.0")], severity="low")
    unknown = u_cve("CVE-2026-30002", bulletin="ap-bulletin",
                    name="U7-LR", entries=[ent("2.0.0", version="bogus")],
                    severity="critical")
    cves = {affected["id"]: affected, unknown["id"]: unknown}
    result = run(make_facts(cves=cves), {}, [uni_rec(T0, rows=rows)], T0)
    item = by_id(result, "unifi:ap-bulletin:unifi_ap")
    assert item["relation"] == "affected"
    assert item["installed_version"] == "9.0.0"
    assert item["cves"] == ["CVE-2026-30001"]
    assert item["severity"] == "low"


def test_unifi_unparseable_version_row_goes_last():
    rows = [
        row("UniFi device", "U7PRO", "junk"),
        row("UniFi device", "UAPA6B3", "5.0.0"),
    ]
    cve = u_cve("CVE-2026-30001", bulletin="ap-bulletin",
                name="UniFi Access Points",
                entries=[ent("6.0.0", version="bogus")])
    result = run(make_facts(cves={cve["id"]: cve}), {},
                 [uni_rec(T0, rows=rows)], T0)
    item = by_id(result, "unifi:ap-bulletin:unifi_ap")
    assert item["relation"] == "unknown"
    assert item["installed_version"] == "5.0.0"


def test_unifi_more_than_50_cves_capped_but_counted():
    cves = {}
    for number in range(1, 56):
        cid = f"CVE-2026-10{number:03d}"
        cves[cid] = network_cve(cid, fix="10.6.0")
    result = run(make_facts(cves=cves), {}, [uni_rec(T0)], T0)
    item = by_id(result, "unifi:bulletin-example:unifi_network")
    assert item["cve_count"] == 55
    assert len(item["cves"]) == 50
    assert item["cves"] == sorted(item["cves"])
    assert item["cves"][0] == "CVE-2026-10001"
    assert item["cves"][-1] == "CVE-2026-10050"


def test_unifi_4_10_compares_numerically_against_4_9():
    cve = u_cve("CVE-2026-20001", entries=[ent("4.10.0")])
    cves = {cve["id"]: cve}
    rows49 = [row("UniFi OS", "UDMPRO", "4.9.0")]
    low = run(make_facts(cves=cves), {}, [uni_rec(T0, rows=rows49)], T0)
    item = by_id(low, "unifi:bulletin-example:unifi_os")
    assert item["relation"] == "affected"
    assert item["fixed_version"] == "4.10.0"

    rows410 = [row("UniFi OS", "UDMPRO", "4.10.0")]
    high = run(make_facts(cves=cves), low.memory,
               [uni_rec(T0, rows=rows410)], T0)
    assert high.items == []


def test_unifi_stale_row_is_unknown_but_shows_version():
    cve = u_cve("CVE-2026-20001")
    result = run(make_facts(cves={cve["id"]: cve}), {},
                 [uni_rec(T0)], T0 + timedelta(hours=49))
    item = by_id(result, "unifi:bulletin-example:unifi_os")
    assert item["relation"] == "unknown"
    assert item["installed_version"] == "5.1.19"
    assert item["fixed_version"] == "5.1.20"
    assert item["severity"] == "high"


def test_unifi_title_url_from_bulletin_when_shown_cve_has_none():
    first = u_cve("CVE-2026-20001", entries=[ent("5.1.20")], url=None,
                  title="bulletin-example")
    second = u_cve("CVE-2026-20002", entries=[ent("5.1.25")],
                   url="https://www.ui.com/releases/other-bulletin/",
                   title="bulletin-example")
    cves = {first["id"]: first, second["id"]: second}
    result = run(make_facts(cves=cves), {}, [uni_rec(T0)], T0)
    item = by_id(result, "unifi:bulletin-example:unifi_os")
    assert item["url"] == "https://www.ui.com/releases/other-bulletin/"
    assert item["title"] == "bulletin-example"


# --- Hold for unread UniFi CVE records ---


UNI_ITEM = "unifi:bulletin-example:unifi_network"


def _pending(cve_id, failures=0, runs=0):
    return {cve_id: {"failures": failures, "runs": runs}}


def test_unifi_new_held_while_unread_cve_waiting():
    cves = {"CVE-2026-10001": network_cve()}
    facts = make_facts(cves=cves, pending=_pending("CVE-2026-99999", failures=1))
    result = run(facts, {}, [uni_rec(T0)], T0)
    assert statuses(result)[UNI_ITEM] == "listed"
    assert result.wake == []

    # Once that record has failed twice, the hold is gone.
    facts2 = make_facts(cves=cves,
                        pending=_pending("CVE-2026-99999", failures=2))
    result2 = run(facts2, result.memory, [uni_rec(at(hours=1))], at(hours=1))
    assert statuses(result2)[UNI_ITEM] == "new"
    assert result2.wake == [UNI_ITEM]


def test_hold_not_when_pending_cve_already_read():
    cves = {"CVE-2026-10001": network_cve()}
    facts = make_facts(cves=cves, pending=_pending("CVE-2026-10001", failures=0))
    result = run(facts, {}, [uni_rec(T0)], T0)
    assert statuses(result)[UNI_ITEM] == "new"


def test_hold_does_not_apply_to_home_assistant():
    facts = make_facts(
        advisories=[advisory()],
        pending=_pending("CVE-2026-99999", failures=0),
    )
    result = run(facts, {}, [ha_rec(T0), uni_rec(T0)], T0)
    assert statuses(result)[ADVISORY_ID] == "new"


def test_reminder_not_held():
    cves = {"CVE-2026-10001": network_cve()}
    first = run(make_facts(cves=cves), {}, [uni_rec(T0)], T0)
    assert statuses(first)[UNI_ITEM] == "new"
    held_facts = make_facts(cves=cves,
                            pending=_pending("CVE-2026-99999", failures=0))
    later = T0 + DAY
    result = run(held_facts, first.memory, [uni_rec(later)], later)
    assert statuses(result)[UNI_ITEM] == "reminder"
    assert result.wake == [UNI_ITEM]


# --- Problems (5.5) ---


def test_source_failing_problem_wakes_once_and_clears():
    first = run(make_facts(failing=["kev"]), {}, [ha_rec(T0)], T0)
    assert first.problems == [{
        "id": "problem:source_failing:kev",
        "code": "source_failing",
        "subject": "kev",
        "since": "2026-01-01T12:00:00Z",
    }]
    assert first.wake == ["problem:source_failing:kev"]

    again = run(make_facts(failing=["kev"]), first.memory,
                [ha_rec(at(hours=1))], at(hours=1))
    assert again.problems[0]["since"] == "2026-01-01T12:00:00Z"
    assert again.wake == []

    cleared = run(make_facts(), again.memory, [ha_rec(at(hours=2))],
                  at(hours=2))
    assert cleared.problems == []

    back = run(make_facts(failing=["kev"]), cleared.memory,
               [ha_rec(at(hours=3))], at(hours=3))
    assert back.problems[0]["since"] == "2026-01-01T15:00:00Z"
    assert back.wake == ["problem:source_failing:kev"]


def test_versions_missing_and_unreadable_for_both_modules():
    result = run(make_facts(), {},
                 [ha_rec(T0, problem="missing"),
                  uni_rec(T0, problem="unreadable")], T0)
    assert result.problems == [
        {"id": "problem:versions_missing:home_assistant",
         "code": "versions_missing", "subject": "home_assistant",
         "since": "2026-01-01T12:00:00Z"},
        {"id": "problem:versions_unreadable:unifi_wifi",
         "code": "versions_unreadable", "subject": "unifi_wifi",
         "since": "2026-01-01T12:00:00Z"},
    ]
    assert result.wake == [
        "problem:versions_missing:home_assistant",
        "problem:versions_unreadable:unifi_wifi",
    ]


def test_no_problem_when_module_disabled():
    result = run(make_facts(), {}, [], T0)
    assert result.problems == []


def test_model_unknown_only_when_console_known_is_false():
    rows = [row("UniFi OS", "NOPE123", "5.1.19")]
    unknown = run(make_facts(), {}, [uni_rec(T0, rows=rows)], T0)
    assert unknown.problems == [{
        "id": "problem:model_unknown:unifi_wifi",
        "code": "model_unknown",
        "subject": "unifi_wifi",
        "since": "2026-01-01T12:00:00Z",
    }]

    rows_none = [row("UniFi OS", None, "5.1.19")]
    none_model = run(make_facts(), {}, [uni_rec(T0, rows=rows_none)], T0)
    assert [p["code"] for p in none_model.problems] == ["model_unknown"]

    # No UniFi OS row at all: console_known is None, so no problem.
    rows_network = [row("UniFi Network", None, "10.5.67")]
    no_os = run(make_facts(), {}, [uni_rec(T0, rows=rows_network)], T0)
    assert no_os.problems == []

    # No usable save: also no model_unknown.
    missing = run(make_facts(), {}, [uni_rec(T0, problem="missing")], T0)
    assert [p["code"] for p in missing.problems] == ["versions_missing"]


def test_cve_backlog_problem():
    facts = make_facts(pending=_pending("CVE-2026-99999", failures=0, runs=3))
    result = run(facts, {}, [uni_rec(T0)], T0)
    assert result.problems == [{
        "id": "problem:cve_backlog:cve",
        "code": "cve_backlog",
        "subject": "cve",
        "since": "2026-01-01T12:00:00Z",
    }]
    assert result.wake == ["problem:cve_backlog:cve"]

    two = make_facts(pending=_pending("CVE-2026-99999", failures=0, runs=2))
    assert run(two, {}, [uni_rec(T0)], T0).problems == []

    # Still a backlog when the pending id was already read (a refresh).
    cves = {"CVE-2026-99999": network_cve("CVE-2026-99999")}
    refresh = make_facts(cves=cves,
                         pending=_pending("CVE-2026-99999", failures=0, runs=4))
    assert [p["code"] for p in run(refresh, {}, [uni_rec(T0)], T0).problems] \
        == ["cve_backlog"]

    # Not when unifi_wifi is off.
    assert run(facts, {}, [ha_rec(T0)], T0).problems == []


def test_problem_ids_are_not_acknowledgeable_items():
    result = run(make_facts(failing=["kev"]), {}, [ha_rec(T0)], T0)
    assert ack(result.memory, "problem:source_failing:kev", T0) is None


# --- Installed output, not_watched, unmatched, ordering ---


def test_installed_output_in_given_order_with_read_at():
    offset_now = datetime(
        2026, 1, 1, 14, 0, 0,
        tzinfo=timezone(timedelta(hours=2)),
    )
    installed = [uni_rec(offset_now), ha_rec(offset_now)]
    result = run(make_facts(), {}, installed, offset_now)
    assert result.installed == [
        {"product": "unifi_network", "model": None, "version": "10.5.67",
         "read_at": "2026-01-01T12:00:00Z"},
        {"product": "unifi_os", "model": "UDMPRO", "version": "5.1.19",
         "read_at": "2026-01-01T12:00:00Z"},
        {"product": "ha_core", "model": None, "version": "2026.1.3",
         "read_at": "2026-01-01T12:00:00Z"},
        {"product": "ha_os", "model": None, "version": "17.1",
         "read_at": "2026-01-01T12:00:00Z"},
    ]


def test_other_module_records_are_ignored():
    other = InstalledVersions(
        module_id="some_other_module",
        collected_at=T0,
        versions=(row("Home Assistant Core", None, "1.0.0"),),
    )
    result = run(make_facts(advisories=[advisory()]), {}, [other], T0)
    assert result.items == []
    assert result.installed == []
    assert result.problems == []


@pytest.mark.parametrize(
    "names,expected,expected_exploited",
    [
        (("home_assistant", "unifi_wifi"),
         ["esphome", "ha_phone_apps", "zwave_js"],
         ["apple", "nabu_casa", "ring", "unifi_access",
          "unifi_connect", "unifi_other_devices", "unifi_protect",
          "unifi_talk"]),
        ((), ["esphome", "ha_phone_apps", "home_assistant",
              "unifi", "zwave_js"],
         ["apple", "nabu_casa", "ring"]),
        (("home_assistant",),
         ["esphome", "ha_phone_apps", "unifi", "zwave_js"],
         ["apple", "nabu_casa", "ring"]),
        (("unifi_wifi",),
         ["esphome", "ha_phone_apps", "home_assistant", "zwave_js"],
         ["apple", "nabu_casa", "ring", "unifi_access",
          "unifi_connect", "unifi_other_devices", "unifi_protect",
          "unifi_talk"]),
    ],
)
def test_not_watched(names, expected, expected_exploited):
    records = []
    for name in names:
        if name == "home_assistant":
            records.append(ha_rec(T0))
        else:
            records.append(uni_rec(T0))
    result = run(make_facts(), {}, records, T0)
    assert result.not_watched == expected
    assert result.exploited_only == expected_exploited


def test_unmatched_device_models_first_then_unknown_cve_names():
    rows = [
        row("UniFi device", "ZZZ9", "1.2.3"),
        row("UniFi device", "AAA1", "1.2.3"),
        row("UniFi OS", "UDMPRO", "5.1.19"),
    ]
    cve = u_cve("CVE-2026-20001", products=[
        {"name": "SomeCamera", "versions": [ent("1.0.0")]},
        {"name": "Dream Machines", "versions": [ent("5.1.20")]},
        {"name": "UniFi Protect Application", "versions": [ent("1.0.0")]},
        {"name": "SomeCamera", "versions": [ent("2.0.0")]},
    ])
    result = run(make_facts(cves={cve["id"]: cve}), {},
                 [uni_rec(T0, rows=rows)], T0)
    assert result.unmatched == ["AAA1", "ZZZ9", "SomeCamera"]


def test_unmatched_capped_at_50():
    rows = [row("UniFi device", "DEV0", "1.2.3"),
            row("UniFi OS", "UDMPRO", "5.1.19")]
    products = [
        {"name": f"MysteryProduct{i:02d}", "versions": [ent("1.0.0")]}
        for i in range(60)
    ]
    cve = u_cve("CVE-2026-20001", products=products)
    result = run(make_facts(cves={cve["id"]: cve}), {},
                 [uni_rec(T0, rows=rows)], T0)
    assert len(result.unmatched) == 50
    assert result.unmatched[0] == "DEV0"
    assert result.unmatched[1] == "MysteryProduct00"
    assert result.unmatched[-1] == "MysteryProduct48"


def test_item_order_wake_first_then_newest_published_then_id():
    advisories = [
        advisory(aid="GHSA-aaaa-bbbb-cccc",
                 published="2026-01-05T00:00:00Z",
                 ranges=[["garbage", "N/A"]]),  # listed, newest
        advisory(aid="GHSA-dddd-eeee-ffff",
                 published="2026-01-03T00:00:00Z"),  # new
        advisory(aid="GHSA-gggg-hhhh-iiii",
                 published=None),  # new, no date
        advisory(aid="GHSA-jjjj-kkkk-llll",
                 published=None, ranges=[["garbage", "N/A"]]),  # listed
    ]
    result = run(make_facts(advisories=advisories, failing=["kev"]), {},
                 [ha_rec(T0)], T0)
    assert [item["id"] for item in result.items] == [
        "ha_advisory:GHSA-dddd-eeee-ffff:ha_core",
        "ha_advisory:GHSA-gggg-hhhh-iiii:ha_core",
        "ha_advisory:GHSA-aaaa-bbbb-cccc:ha_core",
        "ha_advisory:GHSA-jjjj-kkkk-llll:ha_core",
    ]
    assert result.wake == [
        "ha_advisory:GHSA-dddd-eeee-ffff:ha_core",
        "ha_advisory:GHSA-gggg-hhhh-iiii:ha_core",
        "problem:source_failing:kev",
    ]


# --- Argument safety, JSON memory, ack validation ---


def test_evaluate_does_not_modify_arguments():
    facts = make_facts(
        blog=[blog_post()],
        advisories=[advisory()],
        cves={"CVE-2026-20001": u_cve("CVE-2026-20001")},
        pending=_pending("CVE-2026-99999", failures=1, runs=1),
        failing=["kev"],
    )
    installed = [ha_rec(T0), uni_rec(T0)]
    facts_before = copy.deepcopy(facts)
    installed_before = copy.deepcopy(installed)
    first = run(facts, {}, installed, T0)
    assert facts == facts_before
    assert installed == installed_before

    memory_before = copy.deepcopy(first.memory)
    second = run(facts, first.memory, installed, at(hours=1))
    assert first.memory == memory_before
    assert second.memory is not first.memory


def test_acknowledge_does_not_modify_memory():
    facts = make_facts(advisories=[advisory()], blog=[blog_post()])
    first = run(facts, {}, [ha_rec(T0)], T0)
    before = copy.deepcopy(first.memory)
    acked, _record = ack(first.memory, ADVISORY_ID, at(hours=1))
    assert first.memory == before
    assert acked is not first.memory

    again_before = copy.deepcopy(first.memory)
    ack(first.memory, BLOG_ID, at(hours=1), fixed="2026.2.0")
    assert first.memory == again_before


def test_memory_survives_json_round_trip_and_still_works():
    facts = make_facts(advisories=[advisory()], failing=["kev"])
    first = run(facts, {}, [ha_rec(T0)], T0)
    memory, _record = ack(first.memory, ADVISORY_ID, at(hours=1))
    round_tripped = json.loads(json.dumps(memory))
    assert round_tripped == memory

    result = run(facts, round_tripped, [ha_rec(at(hours=2))], at(hours=2))
    assert statuses(result)[ADVISORY_ID] == "acked"
    assert result.problems[0]["since"] == "2026-01-01T12:00:00Z"
    assert json.loads(json.dumps(result.memory)) == result.memory


def test_empty_memory_is_valid_first_run():
    result = run(make_facts(), {}, [], T0)
    assert result.items == []
    assert result.wake == []
    assert json.loads(json.dumps(result.memory)) == result.memory
    assert ack({}, ADVISORY_ID, T0) is None


def test_ack_unknown_item_is_none():
    assert ack({}, "ha_advisory:GHSA-zzzz-yyyy-xxxx:ha_core", T0) is None
    assert ack({}, BLOG_ID, T0) is None


@pytest.mark.parametrize("outcome", ["done", "", None, "TOLD_OWNER", 42])
def test_ack_bad_outcome_raises(outcome):
    facts = make_facts(advisories=[advisory()])
    first = run(facts, {}, [ha_rec(T0)], T0)
    with pytest.raises(ValueError):
        ack(first.memory, ADVISORY_ID, T0, outcome=outcome)


@pytest.mark.parametrize(
    "fixed", ["2026.6.0b1", "5", ">= 2026.2.0", "junk", "", "2026.2.0 ",
             "2026.2.0 and newer", "1234567890.1", 202602, ["2026.2.0"]]
)
def test_ack_bad_fixed_version_raises(fixed):
    facts = make_facts(blog=[blog_post()])
    first = run(facts, {}, [ha_rec(T0)], T0)
    with pytest.raises(ValueError):
        ack(first.memory, BLOG_ID, T0, fixed=fixed)


def test_ack_fixed_version_for_non_blog_raises():
    facts = make_facts(advisories=[advisory()])
    first = run(facts, {}, [ha_rec(T0)], T0)
    with pytest.raises(ValueError):
        ack(first.memory, ADVISORY_ID, T0, fixed="2026.2.0")


def test_unifi_highest_fix_by_number_not_text_both_orders():
    # 4.10.0 > 4.9.0 numerically, but "4.9.0" > "4.10.0" as text.
    rows = [row("UniFi OS", "UDMPRO", "4.8.0")]
    orders = [
        [("CVE-2026-20001", "4.9.0"), ("CVE-2026-20002", "4.10.0")],
        [("CVE-2026-20002", "4.10.0"), ("CVE-2026-20001", "4.9.0")],
    ]
    for order in orders:
        cves = {}
        for cid, fix in order:
            cves[cid] = u_cve(cid, entries=[ent(fix)])
        result = run(make_facts(cves=cves), {}, [uni_rec(T0, rows=rows)], T0)
        item = by_id(result, "unifi:bulletin-example:unifi_os")
        assert item["fixed_version"] == "4.10.0", order


CRITICAL_KEV = {"all": ["CVE-2026-00001"], "ubiquiti": []}


def _critical_advisory_facts():
    return make_facts(advisories=[advisory(severity="critical")],
                      kev=CRITICAL_KEV)


def test_closed_item_stays_silent_when_versions_go_stale():
    facts = _critical_advisory_facts()
    # 2026.2.0 has the fix: the item closes without ever being listed.
    closed = run(facts, {}, [ha_rec(T0, core="2026.2.0")], T0)
    assert closed.items == []

    # The same save goes stale: relation unknown, critical, in KEV, so
    # the table alone would wake it -- but it stays listed and closed.
    stale_at = T0 + timedelta(hours=49)
    stale = run(facts, closed.memory, [ha_rec(T0, core="2026.2.0")],
                stale_at)
    item = by_id(stale, ADVISORY_ID)
    assert item["relation"] == "unknown"
    assert item["status"] == "listed"
    assert ADVISORY_ID not in stale.wake

    stale_again_at = stale_at + timedelta(hours=1)
    stale_again = run(facts, stale.memory,
                      [ha_rec(T0, core="2026.2.0")], stale_again_at)
    assert statuses(stale_again)[ADVISORY_ID] == "listed"
    assert ADVISORY_ID not in stale_again.wake

    # Fresh versions return, still fixed: closes silently again.
    fresh_at = stale_again_at + timedelta(hours=1)
    fresh = run(facts, stale_again.memory,
                [ha_rec(fresh_at, core="2026.2.0")], fresh_at)
    assert fresh.items == []

    # Fresh and affected again: wakes as new.
    back_at = fresh_at + timedelta(hours=1)
    back = run(facts, fresh.memory, [ha_rec(back_at, core="2026.1.3")],
               back_at)
    assert statuses(back)[ADVISORY_ID] == "new"
    assert back.wake == [ADVISORY_ID]


def test_acked_then_closed_item_stays_silent_when_stale():
    facts = _critical_advisory_facts()
    first = run(facts, {}, [ha_rec(T0, core="2026.1.3")], T0)
    assert statuses(first)[ADVISORY_ID] == "new"
    memory, _record = ack(first.memory, ADVISORY_ID, at(hours=1))

    closed_at = at(hours=2)
    closed = run(facts, memory, [ha_rec(closed_at, core="2026.2.0")],
                 closed_at)
    assert closed.items == []

    stale_at = closed_at + timedelta(hours=49)
    stale = run(facts, closed.memory, [ha_rec(closed_at, core="2026.2.0")],
                stale_at)
    item = by_id(stale, ADVISORY_ID)
    assert item["relation"] == "unknown"
    assert item["status"] == "listed"
    assert ADVISORY_ID not in stale.wake

    stale_again = run(facts, stale.memory,
                      [ha_rec(closed_at, core="2026.2.0")],
                      stale_at + timedelta(hours=1))
    assert statuses(stale_again)[ADVISORY_ID] == "listed"
    assert ADVISORY_ID not in stale_again.wake

    fresh_at = stale_at + timedelta(hours=2)
    fresh = run(facts, stale_again.memory,
                [ha_rec(fresh_at, core="2026.1.3")], fresh_at)
    assert statuses(fresh)[ADVISORY_ID] == "new"


def test_closed_item_stays_silent_when_version_becomes_none():
    facts = _critical_advisory_facts()
    closed = run(facts, {}, [ha_rec(T0, core="2026.2.0")], T0)
    assert closed.items == []

    rows_none = [row("Home Assistant Core", None, None)]
    for hours in (1, 2):
        result = run(facts, closed.memory,
                     [ha_rec(at(hours=hours), rows=rows_none)],
                     at(hours=hours))
        item = by_id(result, ADVISORY_ID)
        assert item["relation"] == "unknown"
        assert item["installed_version"] is None
        assert item["status"] == "listed"
        assert ADVISORY_ID not in result.wake
        closed = result

    back = run(facts, closed.memory, [ha_rec(at(hours=3), core="2026.1.3")],
               at(hours=3))
    assert statuses(back)[ADVISORY_ID] == "new"
    assert back.wake == [ADVISORY_ID]


def test_acked_then_closed_item_stays_silent_when_version_none():
    facts = _critical_advisory_facts()
    first = run(facts, {}, [ha_rec(T0, core="2026.1.3")], T0)
    memory, _record = ack(first.memory, ADVISORY_ID, at(hours=1))
    closed = run(facts, memory, [ha_rec(at(hours=2), core="2026.2.0")],
                 at(hours=2))
    assert closed.items == []

    rows_none = [row("Home Assistant Core", None, None)]
    result = run(facts, closed.memory,
                 [ha_rec(at(hours=3), rows=rows_none)], at(hours=3))
    assert statuses(result)[ADVISORY_ID] == "listed"
    assert ADVISORY_ID not in result.wake
    result2 = run(facts, result.memory,
                  [ha_rec(at(hours=4), rows=rows_none)], at(hours=4))
    assert statuses(result2)[ADVISORY_ID] == "listed"
    assert ADVISORY_ID not in result2.wake

    back = run(facts, result2.memory, [ha_rec(at(hours=5), core="2026.1.3")],
               at(hours=5))
    assert statuses(back)[ADVISORY_ID] == "new"


def test_never_seen_stale_item_still_follows_table():
    facts = _critical_advisory_facts()
    result = run(facts, {}, [ha_rec(T0, core="2026.1.3")],
                 T0 + timedelta(hours=49))
    item = by_id(result, ADVISORY_ID)
    assert item["relation"] == "unknown"
    assert item["status"] == "new"
    assert ADVISORY_ID in result.wake


def test_closed_item_fresh_unknown_version_still_follows_table():
    facts = _critical_advisory_facts()
    closed = run(facts, {}, [ha_rec(T0, core="2026.2.0")], T0)
    assert closed.items == []

    # A fresh, non-null but unreadable version: unknown with a real
    # version string, so the table applies and it wakes.
    rows_junk = [row("Home Assistant Core", None, "junk")]
    result = run(facts, closed.memory, [ha_rec(at(hours=1), rows=rows_junk)],
                 at(hours=1))
    item = by_id(result, ADVISORY_ID)
    assert item["relation"] == "unknown"
    assert item["status"] == "new"
    assert result.wake == [ADVISORY_ID]


def test_ack_record_fields_and_unknown_relation():
    facts = make_facts(advisories=[advisory(ranges=[["garbage", "N/A"]],
                                            severity="low")])
    first = run(facts, {}, [ha_rec(T0)], T0)
    _memory, record = ack(first.memory, ADVISORY_ID, at(hours=1),
                          outcome="no_action")
    assert record == {
        "id": ADVISORY_ID,
        "outcome": "no_action",
        "relation": "unknown",
        "acked_at": "2026-01-01T13:00:00Z",
    }
    assert set(record) == {"id", "outcome", "relation", "acked_at"}
