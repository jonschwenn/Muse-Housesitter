"""Tests for security_watch.sources (spec sections 2, 5.5 and 6).

Everything is exercised through ``collect`` with a fake ``get`` that
records its calls. ``saved["sources"]`` shape is never asserted; only
the returned rows, facts, and behaviour across runs are pinned.
"""

import copy
import json
import re
from datetime import datetime, timedelta, timezone

import pytest

from housesitter.modules.security_watch.sources import Collected, collect
from housesitter.sdk import NotAllowed, Response, UpstreamError

NOW = datetime(2026, 12, 29, 12, 0, 0, tzinfo=timezone.utc)
ATOM = "http://www.w3.org/2005/Atom"
ROW_KEYS = {
    "name",
    "result",
    "error_code",
    "last_success_at",
    "failures_in_a_row",
    "records_skipped",
}
STAMP = "%Y-%m-%dT%H:%M:%SZ"


def fmt(moment):
    return moment.astimezone(timezone.utc).strftime(STAMP)


class FakeGet:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def __call__(self, host, target, headers):
        self.calls.append((host, target, dict(headers)))
        return self.handler(host, target, headers)

    def targets(self, host=None):
        return [call[1] for call in self.calls if host is None or call[0] == host]


def plenty():
    return 1000.0


def run(saved, enabled, handler, now=NOW, time_left=plenty):
    fake = FakeGet(handler)
    result = collect(saved, enabled, fake, time_left, now)
    return result, fake


def rows_by_name(result):
    return {row["name"]: row for row in result.rows}


def json_response(data, status=200, headers=None):
    return Response(status, headers or {}, json.dumps(data).encode("utf-8"))


def blog_body(posts):
    entries = []
    for path, title, published in posts:
        entries.append(
            f"<entry><title>{title}</title>"
            f"<id>https://example.com/{path}</id>"
            f"<updated>{published}</updated></entry>"
        )
    return (
        '<?xml version="1.0"?><feed xmlns="{}">{}</feed>'.format(
            ATOM, "".join(entries)
        )
    ).encode("utf-8")


def advisory(ghsa="GHSA-ab12-cd34-ef56"):
    return {
        "ghsa_id": ghsa,
        "summary": "A flaw",
        "html_url": "https://github.com/advisories/" + ghsa,
        "published_at": "2026-01-02T03:04:05Z",
        "severity": "high",
        "cve_id": "CVE-2026-0001",
        "vulnerabilities": [
            {
                "package": {"ecosystem": "home assistant core", "name": ""},
                "vulnerable_version_range": "< 2026.999.1",
                "patched_versions": "2026.999.2",
            }
        ],
    }


def kev_body(entries):
    return {
        "vulnerabilities": [
            {"cveID": cve_id, "vendorProject": vendor}
            for cve_id, vendor in entries
        ]
    }


def nvd_body(ids, total=None, extra_entries=()):
    entries = [
        {
            "cve": {
                "id": cve_id,
                "references": [{"url": "https://ui.com/releases/B-1"}],
            }
        }
        for cve_id in ids
    ]
    entries.extend(extra_entries)
    return {
        "totalResults": len(ids) if total is None else total,
        "vulnerabilities": entries,
    }


def cve_body(cve_id, published="2026-12-01T00:00:00Z", rejected=False):
    if rejected:
        return {"cveMetadata": {"cveId": cve_id, "state": "REJECTED"}}
    return {
        "cveMetadata": {
            "cveId": cve_id,
            "state": "PUBLISHED",
            "datePublished": published,
        },
        "containers": {
            "cna": {
                "affected": [
                    {
                        "product": "UniFi Network",
                        "versions": [
                            {
                                "version": "1.0",
                                "lessThan": "2.0",
                                "status": "affected",
                            }
                        ],
                    }
                ],
                "references": [{"url": "https://ui.com/releases/B-1/x"}],
            }
        },
    }


def ok_handler(host, target, headers):
    if host == "www.home-assistant.io":
        return Response(
            200,
            {"ETag": "blog-v1"},
            blog_body([("post-1", "Security update", "2026-12-01T00:00:00Z")]),
        )
    if host == "api.github.com":
        return json_response([advisory()], headers={"ETag": "adv-v1"})
    if host == "www.cisa.gov":
        return json_response(
            kev_body([("CVE-2026-9001", "Ubiquiti"), ("CVE-2026-9002", "Other")]),
            headers={"Last-Modified": "Mon, 01 Dec 2026 00:00:00 GMT"},
        )
    if host == "version.home-assistant.io":
        return json_response(
            {
                "homeassistant": {"default": "2026.1.3"},
                "supervisor": "2026.1.0",
                "hassos": {"example-board": "17.1"},
            },
            headers={"ETag": "stable-v1"},
        )
    if host == "services.nvd.nist.gov":
        return json_response(nvd_body(["CVE-2026-8001"]))
    if host == "cveawg.mitre.org":
        return json_response(cve_body(target.rsplit("/", 1)[-1]))
    raise AssertionError(host)


def saved_with(**facts_updates):
    facts = {"blog": [], "advisories": [], "kev": None, "cves": {}, "pending": {}}
    facts.update(facts_updates)
    return {"facts": facts}


ALL_ON = {"home_assistant", "unifi_wifi"}
HOSTS = {
    "ha_blog": "www.home-assistant.io",
    "ha_advisories": "api.github.com",
    "kev": "www.cisa.gov",
    "nvd": "services.nvd.nist.gov",
    "cve": "cveawg.mitre.org",
    "ha_stable": "version.home-assistant.io",
}


# --------------------------------------------------------------- first run


def test_first_run_requests_in_order_and_facts_stored():
    result, fake = run({}, ALL_ON, ok_handler)
    assert isinstance(result, Collected)
    assert [row["name"] for row in result.rows] == [
        "ha_blog",
        "ha_advisories",
        "kev",
        "nvd",
        "cve",
        "ha_stable",
    ]
    for row in result.rows:
        assert set(row) == ROW_KEYS
        assert row["error_code"] is None
    hosts = [call[0] for call in fake.calls]
    assert hosts[:3] == [HOSTS["ha_blog"], HOSTS["ha_advisories"], HOSTS["kev"]]
    assert hosts.count("services.nvd.nist.gov") == 4
    assert hosts[3:7] == ["services.nvd.nist.gov"] * 4
    assert hosts[-1] == "version.home-assistant.io"
    assert "cveawg.mitre.org" in hosts
    for _host, target, headers in fake.calls:
        assert headers["User-Agent"] == "feed-reader/1.0"
        assert "%" not in target and " " not in target
    blog_row = rows_by_name(result)["ha_blog"]
    assert blog_row["result"] == "read"
    assert blog_row["last_success_at"] == fmt(NOW)
    facts = result.saved["facts"]
    assert set(facts) == {
        "blog", "advisories", "kev", "cves", "pending", "ha_stable",
        "esphome_advisories", "zwave_js_advisories",
        "zwave_js_ui_advisories", "esphome_releases", "zwave_js_releases",
        "zwave_js_ui_releases"}
    assert [post["id"] for post in facts["blog"]] == ["ha_blog:post-1"]
    assert [adv["id"] for adv in facts["advisories"]] == ["GHSA-ab12-cd34-ef56"]
    assert facts["kev"]["all"] == ["CVE-2026-9001", "CVE-2026-9002"]
    assert facts["kev"]["ubiquiti"] == ["CVE-2026-9001"]
    # The Ubiquiti KEV id and the NVD id were both read as CVE records.
    assert set(facts["cves"]) == {"CVE-2026-9001", "CVE-2026-8001"}
    assert facts["pending"] == {}
    assert json.loads(json.dumps(result.saved)) == result.saved
    assert result.failing == []


def test_first_run_targets_match_the_table():
    _result, fake = run({}, ALL_ON, ok_handler)
    by_host = {}
    for host, target, _headers in fake.calls:
        by_host.setdefault(host, []).append(target)
    assert by_host["www.home-assistant.io"] == ["/atom.xml"]
    assert by_host["version.home-assistant.io"] == ["/stable.json"]
    assert by_host["api.github.com"] == [
        "/repos/home-assistant/core/security-advisories?per_page=100"
    ]
    assert by_host["www.cisa.gov"] == [
        "/sites/default/files/feeds/known_exploited_vulnerabilities.json"
    ]
    assert by_host["cveawg.mitre.org"] == [
        "/api/cve/CVE-2026-8001",
        "/api/cve/CVE-2026-9001",
    ] or by_host["cveawg.mitre.org"] == [
        "/api/cve/CVE-2026-9001",
        "/api/cve/CVE-2026-8001",
    ]


def test_arguments_are_not_modified():
    saved = saved_with(
        pending={"CVE-2026-8001": {"failures": 1, "runs": 2}},
        cves={"CVE-2026-7001": {"id": "CVE-2026-7001", "published_at": None}},
    )
    frozen = copy.deepcopy(saved)
    enabled = {"home_assistant", "unifi_wifi"}
    result, _fake = run(saved, enabled, ok_handler)
    assert saved == frozen
    assert enabled == {"home_assistant", "unifi_wifi"}
    assert result.saved is not saved


def test_not_allowed_and_other_exceptions_propagate():
    def denied(host, target, headers):
        raise NotAllowed("not allowed")

    with pytest.raises(NotAllowed):
        run({}, set(), denied)

    def broken(host, target, headers):
        raise ValueError("bug")

    with pytest.raises(ValueError):
        run({}, set(), broken)


# -------------------------------------------------------------- enablement


def test_enabled_variants_and_kev_always_on():
    for enabled in (set(), [], (), None):
        result, fake = run({}, enabled, ok_handler)
        assert [row["name"] for row in result.rows] == ["kev"]
        assert fake.targets() == [fake.calls[0][1]]
        assert fake.calls[0][0] == "www.cisa.gov"
    result, _fake = run({}, ["home_assistant"], ok_handler)
    assert [row["name"] for row in result.rows] == [
        "ha_blog",
        "ha_advisories",
        "kev",
        "ha_stable",
    ]


def test_off_sources_get_no_row_request_or_pending_change():
    saved = saved_with(
        pending={"CVE-2026-8001": {"failures": 2, "runs": 3}},
        cves={"CVE-2026-8001": {"id": "CVE-2026-8001", "published_at": None}},
        kev={"all": ["CVE-2026-9001"], "ubiquiti": ["CVE-2026-9001"]},
    )
    result, fake = run(saved, {"home_assistant"}, ok_handler)
    assert "nvd" not in rows_by_name(result)
    assert "cve" not in rows_by_name(result)
    assert all(call[0] != "services.nvd.nist.gov" for call in fake.calls)
    assert all(call[0] != "cveawg.mitre.org" for call in fake.calls)
    # No KEV seeding and no runs increment while unifi_wifi is off.
    assert result.saved["facts"]["pending"] == {
        "CVE-2026-8001": {"failures": 2, "runs": 3}
    }


def test_off_source_failure_count_does_not_join_failing():
    def handler(host, target, headers):
        raise UpstreamError("upstream_unreachable", "down")

    first, _fake = run({}, {"unifi_wifi"}, handler)
    first, _fake = run(
        first.saved, {"unifi_wifi"}, handler, now=NOW + timedelta(minutes=30)
    )
    assert "nvd" in first.failing or "kev" in first.failing
    second, fake = run(
        first.saved, set(), ok_handler, now=NOW + timedelta(hours=1)
    )
    assert second.failing == []
    assert all(call[0] == "www.cisa.gov" for call in fake.calls)


# -------------------------------------------------------------------- due


def test_not_due_at_24m59s_and_due_at_exactly_25m():
    first, _fake = run({}, set(), ok_handler)
    early, fake = run(
        first.saved, set(), ok_handler, now=NOW + timedelta(minutes=24, seconds=59)
    )
    row = early.rows[0]
    assert row["result"] == "not_due"
    assert row["error_code"] is None
    assert row["last_success_at"] == fmt(NOW)
    assert row["failures_in_a_row"] == 0
    assert fake.calls == []
    due, fake2 = run(
        first.saved, set(), ok_handler, now=NOW + timedelta(minutes=25)
    )
    assert due.rows[0]["result"] in ("read", "unchanged")
    assert len(fake2.calls) == 1


def test_nothing_due_run_does_not_postpone_the_next():
    first, _fake = run({}, set(), ok_handler)
    run(first.saved, set(), ok_handler, now=NOW + timedelta(minutes=10))
    later, fake = run(
        first.saved, set(), ok_handler, now=NOW + timedelta(minutes=25)
    )
    assert len(fake.calls) == 1
    assert later.rows[0]["result"] in ("read", "unchanged")


def test_fail_not_due_fail_recover_sequence():
    def down(host, target, headers):
        raise UpstreamError("upstream_unreachable", "down")

    t0 = NOW
    first, _f = run({}, set(), down, now=t0)
    assert first.rows[0]["result"] == "failed"
    assert first.rows[0]["failures_in_a_row"] == 1
    assert first.rows[0]["last_success_at"] is None
    skipped, fake = run(first.saved, set(), down, now=t0 + timedelta(minutes=10))
    assert skipped.rows[0]["result"] == "not_due"
    assert skipped.rows[0]["failures_in_a_row"] == 1
    assert fake.calls == []
    second, _f = run(skipped.saved, set(), down, now=t0 + timedelta(minutes=25))
    assert second.rows[0]["failures_in_a_row"] == 2
    assert second.failing == ["kev"]
    third, _f = run(
        second.saved, set(), ok_handler, now=t0 + timedelta(minutes=50)
    )
    assert third.rows[0]["result"] == "read"
    assert third.rows[0]["failures_in_a_row"] == 0
    assert third.failing == []


def test_clock_stepping_back_makes_feed_due():
    first, _fake = run({}, set(), ok_handler)
    stepped, fake = run(
        first.saved, set(), ok_handler, now=NOW - timedelta(hours=1)
    )
    assert len(fake.calls) == 1
    assert stepped.rows[0]["result"] in ("read", "unchanged")


def test_feed_timeout_before_request_and_exactly_20_seconds():
    result, fake = run({}, {"home_assistant"}, ok_handler, time_left=lambda: 19.9)
    assert fake.calls == []
    for name in ("ha_blog", "ha_advisories", "kev"):
        row = rows_by_name(result)[name]
        assert row["result"] == "failed"
        assert row["error_code"] == "timeout"
        assert row["failures_in_a_row"] == 1
    ok, fake2 = run({}, set(), ok_handler, time_left=lambda: 20)
    assert len(fake2.calls) == 1
    assert ok.rows[0]["result"] == "read"


def test_timeout_failure_counts_and_defers_next_attempt():
    def down(host, target, headers):
        raise UpstreamError("upstream_unreachable", "down")

    first, _f = run({}, set(), down)
    timed, _f = run(first.saved, set(), ok_handler, now=NOW + timedelta(minutes=25),
                    time_left=lambda: 5)
    assert timed.rows[0]["error_code"] == "timeout"
    assert timed.rows[0]["failures_in_a_row"] == 2
    early, fake = run(
        timed.saved, set(), ok_handler, now=NOW + timedelta(minutes=30)
    )
    assert early.rows[0]["result"] == "not_due"
    assert fake.calls == []


# ------------------------------------------------------- conditional reads


def test_etag_round_trip_and_304_unchanged_resets_failures():
    first, _f = run({}, {"home_assistant"}, ok_handler)

    def down(host, target, headers):
        raise UpstreamError("upstream_unreachable", "down")

    failed, _f = run(
        first.saved, {"home_assistant"}, down, now=NOW + timedelta(minutes=25)
    )
    assert rows_by_name(failed)["ha_blog"]["failures_in_a_row"] == 1

    def not_modified(host, target, headers):
        if headers.get("If-None-Match") == "blog-v1":
            raise UpstreamError("upstream_unexpected", "not modified", status=304)
        return ok_handler(host, target, headers)

    again, fake = run(
        failed.saved,
        {"home_assistant"},
        not_modified,
        now=NOW + timedelta(minutes=50),
    )
    blog_call = [c for c in fake.calls if c[0] == "www.home-assistant.io"][0]
    assert blog_call[2]["If-None-Match"] == "blog-v1"
    row = rows_by_name(again)["ha_blog"]
    assert row["result"] == "unchanged"
    assert row["failures_in_a_row"] == 0
    assert row["last_success_at"] == fmt(NOW + timedelta(minutes=50))
    assert again.saved["facts"]["blog"] == failed.saved["facts"]["blog"]


def test_response_304_also_counts_as_unchanged():
    first, _f = run({}, {"home_assistant"}, ok_handler)

    def handler(host, target, headers):
        return Response(304, {}, b"")

    again, _f2 = run(
        first.saved, {"home_assistant"}, handler, now=NOW + timedelta(minutes=25)
    )
    assert rows_by_name(again)["ha_blog"]["result"] == "unchanged"
    assert rows_by_name(again)["ha_advisories"]["result"] == "unchanged"


def test_304_without_conditional_header_is_failed():
    def handler(host, target, headers):
        assert "If-None-Match" not in headers
        raise UpstreamError("upstream_unexpected", "not modified", status=304)

    result, _f = run({}, {"home_assistant"}, handler)
    for name in ("ha_blog", "ha_advisories"):
        row = rows_by_name(result)[name]
        assert row["result"] == "failed"
        assert row["error_code"] == "upstream_unexpected"
    # kev never sent a conditional header on this first run either
    assert rows_by_name(result)["kev"]["result"] == "failed"


def test_kev_last_modified_round_trip():
    first, _f = run({}, set(), ok_handler)

    def handler(host, target, headers):
        assert headers.get("If-Modified-Since") == "Mon, 01 Dec 2026 00:00:00 GMT"
        raise UpstreamError("upstream_unexpected", "not modified", status=304)

    again, _f2 = run(first.saved, set(), handler, now=NOW + timedelta(minutes=25))
    assert again.rows[0]["result"] == "unchanged"


@pytest.mark.parametrize(
    "header_name", ["ETag", "etag", "eTaG", "Etag"]
)
def test_validator_header_name_case_insensitive(header_name):
    def handler(host, target, headers):
        return Response(
            200,
            {header_name: "v9"},
            blog_body([("p", "Security x", "2026-12-01T00:00:00Z")]),
        )

    first, _f = run({}, {"home_assistant"}, handler)
    assert rows_by_name(first)["kev"]["result"] == "failed"  # blog handler only

    def check(host, target, headers):
        if host == "www.home-assistant.io":
            assert headers.get("If-None-Match") == "v9"
        return ok_handler(host, target, headers)

    run(first.saved, {"home_assistant"}, check, now=NOW + timedelta(minutes=25))


@pytest.mark.parametrize(
    "value,kept",
    [
        ("x" * 200, True),
        ("x" * 201, False),
        ("", False),
        ("bad\nvalue", False),
        ("bad\rvalue", False),
        ("bad\x00value", False),
        ("bad\x7fvalue", False),
        ("café", False),
        ("tab\tvalue", False),
        (None, False),
        (42, False),
        ("with space ok", True),
    ],
)
def test_validator_acceptance_limits(value, kept):
    def handler(host, target, headers):
        headers_out = {} if value is None else {"ETag": value}
        return Response(
            200,
            headers_out,
            blog_body([("p", "Security x", "2026-12-01T00:00:00Z")]),
        )

    first, _f = run({}, {"home_assistant"}, handler)

    def check(host, target, headers):
        if host == "www.home-assistant.io":
            if kept:
                assert headers.get("If-None-Match") == value
            else:
                assert "If-None-Match" not in headers
        return ok_handler(host, target, headers)

    run(first.saved, {"home_assistant"}, check, now=NOW + timedelta(minutes=25))


def test_validator_replaced_and_cleared_on_good_read():
    def first_handler(host, target, headers):
        if host == "www.home-assistant.io":
            return Response(
                200,
                {"ETag": "v1"},
                blog_body([("p", "Security x", "2026-12-01T00:00:00Z")]),
            )
        return ok_handler(host, target, headers)

    first, _f = run({}, {"home_assistant"}, first_handler)

    def second_handler(host, target, headers):
        if host == "www.home-assistant.io":
            assert headers["If-None-Match"] == "v1"
            return Response(
                200,
                {"ETag": "v2"},
                blog_body([("p", "Security y", "2026-12-02T00:00:00Z")]),
            )
        return ok_handler(host, target, headers)

    second, _f = run(
        first.saved, {"home_assistant"}, second_handler,
        now=NOW + timedelta(minutes=25),
    )

    def third_handler(host, target, headers):
        if host == "www.home-assistant.io":
            assert headers["If-None-Match"] == "v2"
            return Response(
                200,
                {},
                blog_body([("p", "Security z", "2026-12-03T00:00:00Z")]),
            )
        return ok_handler(host, target, headers)

    third, _f = run(
        second.saved, {"home_assistant"}, third_handler,
        now=NOW + timedelta(minutes=50),
    )

    def fourth_handler(host, target, headers):
        if host == "www.home-assistant.io":
            assert "If-None-Match" not in headers
        return ok_handler(host, target, headers)

    run(
        third.saved, {"home_assistant"}, fourth_handler,
        now=NOW + timedelta(minutes=75),
    )


def test_validator_kept_on_failed_reads_including_unusable_200():
    def first_handler(host, target, headers):
        if host == "www.home-assistant.io":
            return Response(
                200,
                {"ETag": "keep-me"},
                blog_body([("p", "Security x", "2026-12-01T00:00:00Z")]),
            )
        return ok_handler(host, target, headers)

    first, _f = run({}, {"home_assistant"}, first_handler)

    def bad_body(host, target, headers):
        if host == "www.home-assistant.io":
            return Response(200, {"ETag": "must-not-stick"}, b"not xml")
        return ok_handler(host, target, headers)

    failed, _f = run(
        first.saved, {"home_assistant"}, bad_body,
        now=NOW + timedelta(minutes=25),
    )
    assert rows_by_name(failed)["ha_blog"]["result"] == "failed"

    def server_error(host, target, headers):
        if host == "www.home-assistant.io":
            assert headers["If-None-Match"] == "keep-me"
            return Response(500, {"ETag": "also-not"}, b"")
        return ok_handler(host, target, headers)

    failed2, _f = run(
        failed.saved, {"home_assistant"}, server_error,
        now=NOW + timedelta(minutes=50),
    )
    assert rows_by_name(failed2)["ha_blog"]["result"] == "failed"

    def check(host, target, headers):
        if host == "www.home-assistant.io":
            assert headers["If-None-Match"] == "keep-me"
        return ok_handler(host, target, headers)

    run(failed2.saved, {"home_assistant"}, check, now=NOW + timedelta(minutes=75))


def test_nvd_and_cve_never_send_conditional_headers():
    _result, fake = run({}, ALL_ON, ok_handler)
    for host, _target, headers in fake.calls:
        if host in ("services.nvd.nist.gov", "cveawg.mitre.org"):
            assert "If-None-Match" not in headers
            assert "If-Modified-Since" not in headers


# ------------------------------------------------------------ failure kinds

FEED_HOSTS = {
    "ha_blog": "www.home-assistant.io",
    "ha_advisories": "api.github.com",
    "kev": "www.cisa.gov",
    "nvd": "services.nvd.nist.gov",
    "ha_stable": "version.home-assistant.io",
}


def seed_ok():
    result, _fake = run({}, ALL_ON, ok_handler)
    return result.saved


def failing_handler(failing_host, mode):
    def handler(host, target, headers):
        if host == failing_host:
            if mode == "upstream_error":
                raise UpstreamError("upstream_unreachable", "down")
            if mode == "auth_error":
                raise UpstreamError("upstream_auth", "denied", status=403)
            if mode == "status_500":
                return Response(500, {}, b"oops")
            if mode == "status_404":
                return Response(404, {}, b"missing")
            if mode == "empty_body":
                return Response(200, {}, b"")
            if mode == "not_utf8":
                return Response(200, {}, b"\xff\xfe\xfd")
            if mode == "not_json":
                return Response(200, {}, b"hello")
            if mode == "deep_json":
                return Response(200, {}, b"[" * 5000 + b"]" * 5000)
            if mode == "wrong_shape":
                return json_response({"unexpected": True})
            if mode == "wrong_shape_list":
                return json_response([1, 2, 3])
            raise AssertionError(mode)
        return ok_handler(host, target, headers)

    return handler


@pytest.mark.parametrize(
    "mode,expected_code",
    [
        ("upstream_error", "upstream_unreachable"),
        ("auth_error", "upstream_auth"),
        ("status_500", "upstream_unexpected"),
        ("status_404", "upstream_unexpected"),
        ("empty_body", "upstream_unexpected"),
        ("not_utf8", "upstream_unexpected"),
        ("not_json", "upstream_unexpected"),
        ("deep_json", "upstream_unexpected"),
        ("wrong_shape", "upstream_unexpected"),
        ("wrong_shape_list", "upstream_unexpected"),
    ],
)
@pytest.mark.parametrize("source", ["ha_blog", "ha_advisories", "kev", "nvd"])
def test_each_feed_failure_kind(source, mode, expected_code):
    saved = seed_ok()
    before_facts = copy.deepcopy(saved["facts"])
    handler = failing_handler(FEED_HOSTS[source], mode)
    result, _fake = run(
        saved, ALL_ON, handler, now=NOW + timedelta(hours=21)
    )
    row = rows_by_name(result)[source]
    assert row["result"] == "failed", (source, mode)
    assert row["error_code"] == expected_code, (source, mode)
    assert row["failures_in_a_row"] == 1
    assert row["last_success_at"] == fmt(NOW)
    # Stored facts survive a failed read (cve may legitimately drop
    # pending entries it read this run, so compare the feed's own facts).
    facts = result.saved["facts"]
    if source == "ha_blog":
        assert facts["blog"] == before_facts["blog"]
    elif source == "ha_advisories":
        assert facts["advisories"] == before_facts["advisories"]
    elif source == "kev":
        assert facts["kev"] == before_facts["kev"]
    else:
        assert facts["pending"] == before_facts["pending"]


def test_blog_hostile_bodies_fail():
    saved = seed_ok()
    for body in (
        b"",
        b"\xff\xfe not utf-8",
        b"not xml",
        b'<?xml version="1.0"?><!DOCTYPE feed><feed xmlns="%s"/>' % ATOM.encode(),
        b'<rss version="2.0"><channel/></rss>',
    ):
        def handler(host, target, headers, body=body):
            if host == "www.home-assistant.io":
                return Response(200, {"ETag": "bad"}, body)
            return ok_handler(host, target, headers)

        result, _f = run(
            saved, {"home_assistant"}, handler, now=NOW + timedelta(minutes=25)
        )
        row = rows_by_name(result)["ha_blog"]
        assert row["result"] == "failed"
        assert row["error_code"] == "upstream_unexpected"
        assert result.saved["facts"]["blog"] == saved["facts"]["blog"]


def test_records_skipped_stays_on_failure_and_updates_on_read():
    def handler(host, target, headers):
        if host == "api.github.com":
            return json_response([{"ghsa_id": "bad"}, advisory()])
        return ok_handler(host, target, headers)

    first, _f = run({}, {"home_assistant"}, handler)
    assert rows_by_name(first)["ha_advisories"]["records_skipped"] == 1

    def down(host, target, headers):
        if host == "api.github.com":
            return Response(500, {}, b"")
        return ok_handler(host, target, headers)

    failed, _f = run(
        first.saved, {"home_assistant"}, down, now=NOW + timedelta(minutes=25)
    )
    row = rows_by_name(failed)["ha_advisories"]
    assert row["result"] == "failed"
    assert row["records_skipped"] == 1

    def clean(host, target, headers):
        if host == "api.github.com":
            return json_response([advisory()])
        return ok_handler(host, target, headers)

    read, _f = run(
        failed.saved, {"home_assistant"}, clean, now=NOW + timedelta(minutes=50)
    )
    assert rows_by_name(read)["ha_advisories"]["records_skipped"] == 0


def test_unchanged_keeps_records_skipped():
    def handler(host, target, headers):
        if host == "api.github.com":
            return json_response(
                [{"ghsa_id": "bad"}, advisory()], headers={"ETag": "e1"}
            )
        return ok_handler(host, target, headers)

    first, _f = run({}, {"home_assistant"}, handler)

    def not_modified(host, target, headers):
        if host == "api.github.com":
            raise UpstreamError("upstream_unexpected", "304", status=304)
        return ok_handler(host, target, headers)

    again, _f = run(
        first.saved, {"home_assistant"}, not_modified,
        now=NOW + timedelta(minutes=25),
    )
    row = rows_by_name(again)["ha_advisories"]
    assert row["result"] == "unchanged"
    assert row["records_skipped"] == 1


# ------------------------------------------------------------- fact updates


def test_blog_merges_by_id_new_wins_and_old_posts_stay():
    def first_handler(host, target, headers):
        if host == "www.home-assistant.io":
            return Response(
                200,
                {},
                blog_body(
                    [
                        ("keep-me", "Security first", "2026-12-01T00:00:00Z"),
                        ("change-me", "Security old title", "2026-12-01T00:00:00Z"),
                    ]
                ),
            )
        return ok_handler(host, target, headers)

    first, _f = run({}, {"home_assistant"}, first_handler)

    def second_handler(host, target, headers):
        if host == "www.home-assistant.io":
            return Response(
                200,
                {},
                blog_body(
                    [
                        ("change-me", "Security new title", "2026-12-05T00:00:00Z"),
                        ("brand-new", "Security added", "2026-12-06T00:00:00Z"),
                    ]
                ),
            )
        return ok_handler(host, target, headers)

    second, _f = run(
        first.saved, {"home_assistant"}, second_handler,
        now=NOW + timedelta(minutes=25),
    )
    blog = second.saved["facts"]["blog"]
    assert [post["id"] for post in blog] == [
        "ha_blog:keep-me",
        "ha_blog:change-me",
        "ha_blog:brand-new",
    ]
    assert blog[1]["title"] == "Security new title"


def test_advisories_and_kev_are_replaced_by_full_read():
    saved = saved_with(
        advisories=[{"id": "GHSA-zz99-yy88-xx77", "title": "old"}],
        kev={"all": ["CVE-2020-0001"], "ubiquiti": []},
    )

    def handler(host, target, headers):
        if host == "api.github.com":
            return json_response([advisory("GHSA-cd34-ef56-ab12")])
        if host == "www.cisa.gov":
            return json_response(kev_body([("CVE-2026-1111", "Other")]))
        return ok_handler(host, target, headers)

    # GHSA ids must match the parser shape; cd34-ef56-ab12 does.
    result, _f = run(saved, {"home_assistant"}, handler)
    assert [a["id"] for a in result.saved["facts"]["advisories"]] == [
        "GHSA-cd34-ef56-ab12"
    ]
    assert result.saved["facts"]["kev"] == {
        "all": ["CVE-2026-1111"],
        "ubiquiti": [],
        "vendors": [],
    }


# ---------------------------------------------------------------------- nvd

NVD_STAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.000$")


def parse_nvd_target(target):
    assert target.startswith("/rest/json/cves/2.0?keywordSearch=UniFi&")
    query = target.split("&", 1)[1]
    params = dict(pair.split("=", 1) for pair in query.split("&"))
    return params


def nvd_windows_from_calls(fake):
    windows = []
    for target in fake.targets("services.nvd.nist.gov"):
        params = parse_nvd_target(target)
        if "pubStartDate" in params:
            kind, start_key, end_key = "pub", "pubStartDate", "pubEndDate"
        else:
            kind, start_key, end_key = (
                "lastMod",
                "lastModStartDate",
                "lastModEndDate",
            )
        assert NVD_STAMP_RE.match(params[start_key]), params
        assert NVD_STAMP_RE.match(params[end_key]), params
        start = datetime.strptime(
            params[start_key], "%Y-%m-%dT%H:%M:%S.000"
        ).replace(tzinfo=timezone.utc)
        end = datetime.strptime(
            params[end_key], "%Y-%m-%dT%H:%M:%S.000"
        ).replace(tzinfo=timezone.utc)
        windows.append((kind, start, end))
    return windows


def assert_windows_cover(windows, start, end):
    assert windows
    assert windows[0][1] == start
    assert windows[-1][2] == end
    for (_k1, _s1, end1), (_k2, start2, _e2) in zip(windows, windows[1:]):
        assert end1 == start2
    for _kind, w_start, w_end in windows:
        assert timedelta(0) < w_end - w_start <= timedelta(days=120)


def test_nvd_first_run_windows_and_pending_rules():
    saved = saved_with(
        pending={"CVE-2026-8001": {"failures": 2, "runs": 3}},
        cves={
            "CVE-2026-8002": {
                "id": "CVE-2026-8002",
                "published_at": "2026-12-01T00:00:00Z",
            }
        },
    )
    per_window = {
        0: ["CVE-2026-8001"],
        1: ["CVE-2026-8002"],
        2: ["CVE-2026-8003"],
        3: ["CVE-2026-8003"],
    }
    calls = {"n": 0}

    def handler(host, target, headers):
        if host == "services.nvd.nist.gov":
            index = calls["n"]
            calls["n"] += 1
            bad = {"cve": {"id": "not-a-cve", "references": []}}
            return json_response(
                nvd_body(per_window[index], extra_entries=[bad])
            )
        if host == "cveawg.mitre.org":
            # Unreadable-but-answered records: every id is attempted.
            return json_response({"unexpected": True})
        return ok_handler(host, target, headers)

    result, fake = run(saved, {"unifi_wifi"}, handler)
    windows = nvd_windows_from_calls(fake)
    assert len(windows) == 4
    assert {kind for kind, _s, _e in windows} == {"pub"}
    assert_windows_cover(windows, NOW - timedelta(days=365), NOW)
    assert [w[2] - w[1] for w in windows] == [
        timedelta(days=120),
        timedelta(days=120),
        timedelta(days=120),
        timedelta(days=5),
    ]
    row = rows_by_name(result)["nvd"]
    assert row["result"] == "read"
    assert row["records_skipped"] == 4
    pending = result.saved["facts"]["pending"]
    # Already-waiting keeps counts (runs still increments in cve phase).
    assert pending["CVE-2026-8001"]["failures"] == 3
    assert pending["CVE-2026-8001"]["runs"] == 4
    # Already in cves is added to pending, old record stays.
    assert pending["CVE-2026-8002"] == {"failures": 1, "runs": 1}
    assert result.saved["facts"]["cves"]["CVE-2026-8002"]["id"] == "CVE-2026-8002"
    assert pending["CVE-2026-8003"] == {"failures": 1, "runs": 1}


def test_nvd_later_run_uses_lastmod_since_success_minus_two_days():
    first, _f = run({}, {"unifi_wifi"}, ok_handler)
    later_at = NOW + timedelta(hours=20)
    result, fake = run(first.saved, {"unifi_wifi"}, ok_handler, now=later_at)
    windows = nvd_windows_from_calls(fake)
    assert len(windows) == 1
    kind, start, end = windows[0]
    assert kind == "lastMod"
    assert start == NOW - timedelta(days=2)
    assert end == later_at
    assert rows_by_name(result)["nvd"]["result"] == "read"


def test_nvd_due_needs_both_20h_and_25m():
    first, _f = run({}, {"unifi_wifi"}, ok_handler)
    # 20h since success not yet met.
    early, fake = run(
        first.saved, {"unifi_wifi"}, ok_handler,
        now=NOW + timedelta(hours=19, minutes=59),
    )
    assert rows_by_name(early)["nvd"]["result"] == "not_due"
    assert fake.targets("services.nvd.nist.gov") == []
    # Both met exactly: 20h success, and attempt is that same success 20h ago.
    due, fake2 = run(
        first.saved, {"unifi_wifi"}, ok_handler, now=NOW + timedelta(hours=20)
    )
    assert rows_by_name(due)["nvd"]["result"] == "read"
    assert fake2.targets("services.nvd.nist.gov")


def test_nvd_recent_failed_attempt_blocks_despite_old_success():
    first, _f = run({}, {"unifi_wifi"}, ok_handler)

    def down(host, target, headers):
        if host == "services.nvd.nist.gov":
            return Response(500, {}, b"")
        return ok_handler(host, target, headers)

    failed_at = NOW + timedelta(hours=20)
    failed, _f = run(first.saved, {"unifi_wifi"}, down, now=failed_at)
    assert rows_by_name(failed)["nvd"]["result"] == "failed"
    early, fake = run(
        failed.saved, {"unifi_wifi"}, ok_handler,
        now=failed_at + timedelta(minutes=24),
    )
    assert rows_by_name(early)["nvd"]["result"] == "not_due"
    assert fake.targets("services.nvd.nist.gov") == []
    due, _f = run(
        failed.saved, {"unifi_wifi"}, ok_handler,
        now=failed_at + timedelta(minutes=25),
    )
    assert rows_by_name(due)["nvd"]["result"] == "read"


def test_nvd_first_run_search_again_after_more_than_100_days():
    first, _f = run({}, {"unifi_wifi"}, ok_handler)
    exactly = NOW + timedelta(days=100)
    result, fake = run(first.saved, {"unifi_wifi"}, ok_handler, now=exactly)
    windows = nvd_windows_from_calls(fake)
    assert {kind for kind, _s, _e in windows} == {"lastMod"}
    assert windows[0][1] == NOW - timedelta(days=2)

    beyond_at = NOW + timedelta(days=100, seconds=1)
    beyond, fake2 = run(first.saved, {"unifi_wifi"}, ok_handler, now=beyond_at)
    windows2 = nvd_windows_from_calls(fake2)
    assert {kind for kind, _s, _e in windows2} == {"pub"}
    assert len(windows2) == 4
    assert_windows_cover(windows2, beyond_at - timedelta(days=365), beyond_at)


def test_nvd_future_success_uses_first_run_search_and_is_due():
    first, _f = run({}, {"unifi_wifi"}, ok_handler)
    result, fake = run(
        first.saved, {"unifi_wifi"}, ok_handler, now=NOW - timedelta(hours=2)
    )
    windows = nvd_windows_from_calls(fake)
    assert windows
    assert {kind for kind, _s, _e in windows} == {"pub"}


def test_nvd_any_window_failure_keeps_nothing():
    saved = saved_with(pending={"CVE-2026-8001": {"failures": 1, "runs": 1}})
    calls = {"n": 0}

    def handler(host, target, headers):
        if host == "services.nvd.nist.gov":
            calls["n"] += 1
            if calls["n"] == 2:
                return Response(500, {}, b"")
            return json_response(nvd_body(["CVE-2026-8100"]))
        if host == "cveawg.mitre.org":
            raise UpstreamError("upstream_unreachable", "down")
        return ok_handler(host, target, headers)

    result, _f = run(saved, {"unifi_wifi"}, handler)
    row = rows_by_name(result)["nvd"]
    assert row["result"] == "failed"
    assert row["error_code"] == "upstream_unexpected"
    assert row["last_success_at"] is None
    pending = result.saved["facts"]["pending"]
    assert "CVE-2026-8100" not in pending
    assert pending["CVE-2026-8001"]["failures"] == 2


@pytest.mark.parametrize("total,should_pass", [(2000, True), (2001, False)])
def test_nvd_total_over_2000_fails_whole_search(total, should_pass):
    def handler(host, target, headers):
        if host == "services.nvd.nist.gov":
            return json_response(nvd_body(["CVE-2026-8001"], total=total))
        return ok_handler(host, target, headers)

    result, _f = run({}, {"unifi_wifi"}, handler)
    row = rows_by_name(result)["nvd"]
    if should_pass:
        assert row["result"] == "read"
    else:
        assert row["result"] == "failed"
        assert row["error_code"] == "upstream_unexpected"
        assert "CVE-2026-8001" not in result.saved["facts"]["pending"]


def test_nvd_timeout_mid_search_fails_and_keeps_nothing():
    state = {"calls": 0}

    def time_left():
        state["calls"] += 1
        return 1000.0 if state["calls"] <= 2 else 10.0

    def handler(host, target, headers):
        if host == "services.nvd.nist.gov":
            return json_response(nvd_body(["CVE-2026-8001"]))
        return ok_handler(host, target, headers)

    result, fake = run({}, {"unifi_wifi"}, handler, time_left=time_left)
    row = rows_by_name(result)["nvd"]
    assert row["result"] == "failed"
    assert row["error_code"] == "timeout"
    assert len(fake.targets("services.nvd.nist.gov")) == 1
    assert "CVE-2026-8001" not in result.saved["facts"]["pending"]


# --------------------------------------------------------------------- cve


def cve_saved(pending, kev=None, cves=None):
    return saved_with(pending=pending, kev=kev, cves=cves or {})


def quiet_feeds(host, target, headers):
    """Feeds answer readably with nothing new; CVE host falls through."""
    if host == "www.cisa.gov":
        return json_response(kev_body([]))
    if host == "services.nvd.nist.gov":
        return json_response(nvd_body([]))
    return ok_handler(host, target, headers)


def test_kev_ubiquiti_seeds_pending_before_cve_reads():
    saved = saved_with(
        cves={"CVE-2026-9002": {"id": "CVE-2026-9002", "published_at": None}},
        pending={"CVE-2026-9003": {"failures": 2, "runs": 2}},
    )

    def handler(host, target, headers):
        if host == "www.cisa.gov":
            return json_response(
                kev_body(
                    [
                        ("CVE-2026-9001", "Ubiquiti"),
                        ("CVE-2026-9002", "Ubiquiti"),
                        ("CVE-2026-9003", "Ubiquiti"),
                        ("CVE-2026-9004", "Other"),
                    ]
                )
            )
        if host == "services.nvd.nist.gov":
            return json_response(nvd_body([]))
        return ok_handler(host, target, headers)

    result, fake = run(saved, {"unifi_wifi"}, handler)
    # 9001 (new) and 9003 (already waiting) are read; 9002 already in
    # cves is not seeded; 9004 is not Ubiquiti.
    assert fake.targets("cveawg.mitre.org") == [
        "/api/cve/CVE-2026-9001",
        "/api/cve/CVE-2026-9003",
    ]
    assert set(result.saved["facts"]["cves"]) == {
        "CVE-2026-9001",
        "CVE-2026-9002",
        "CVE-2026-9003",
    }
    assert result.saved["facts"]["pending"] == {}


def test_kev_seeding_happens_when_kev_not_due_and_unifi_newly_on():
    first, _f = run({}, set(), ok_handler)
    assert first.saved["facts"]["pending"] == {}
    second, fake = run(
        first.saved, {"unifi_wifi"}, ok_handler,
        now=NOW + timedelta(minutes=10),
    )
    kev_targets = fake.targets("www.cisa.gov")
    assert kev_targets == []
    assert "/api/cve/CVE-2026-9001" in fake.targets("cveawg.mitre.org")
    assert "CVE-2026-9001" in second.saved["facts"]["cves"]


def test_cve_attempt_order_fewest_failures_then_id():
    pending = {
        "CVE-2026-0003": {"failures": 2, "runs": 0},
        "CVE-2026-0001": {"failures": 0, "runs": 0},
        "CVE-2026-0002": {"failures": 0, "runs": 0},
        "CVE-2026-0004": {"failures": 1, "runs": 0},
    }
    result, fake = run(cve_saved(pending), {"unifi_wifi"}, quiet_feeds)
    assert fake.targets("cveawg.mitre.org") == [
        "/api/cve/CVE-2026-0001",
        "/api/cve/CVE-2026-0002",
        "/api/cve/CVE-2026-0004",
        "/api/cve/CVE-2026-0003",
    ]
    assert rows_by_name(result)["cve"]["result"] == "read"


def test_cve_good_and_rejected_records_leave_pending():
    pending = {
        "CVE-2026-0001": {"failures": 2, "runs": 5},
        "CVE-2026-0002": {"failures": 0, "runs": 0},
    }

    def handler(host, target, headers):
        if host == "cveawg.mitre.org" and target.endswith("CVE-2026-0002"):
            return json_response(
                cve_body("CVE-2026-0002", rejected=True)
            )
        return quiet_feeds(host, target, headers)

    result, _f = run(cve_saved(pending), {"unifi_wifi"}, handler)
    facts = result.saved["facts"]
    assert facts["pending"] == {}
    assert facts["cves"]["CVE-2026-0002"] == {
        "id": "CVE-2026-0002",
        "rejected": True,
    }
    assert facts["cves"]["CVE-2026-0001"]["id"] == "CVE-2026-0001"
    row = rows_by_name(result)["cve"]
    assert row["result"] == "read"
    assert row["records_skipped"] == 0
    assert row["last_success_at"] == fmt(NOW)


def test_cve_unreadable_and_wrong_id_records_count_as_failed_attempts():
    pending = {
        "CVE-2026-0001": {"failures": 0, "runs": 0},
        "CVE-2026-0002": {"failures": 0, "runs": 0},
        "CVE-2026-0003": {"failures": 0, "runs": 0},
    }

    def handler(host, target, headers):
        if host == "cveawg.mitre.org":
            if target.endswith("0001"):
                return Response(200, {}, b"not json")
            if target.endswith("0002"):
                return json_response(cve_body("CVE-2026-9999"))
            return quiet_feeds(host, target, headers)
        return quiet_feeds(host, target, headers)

    result, _f = run(cve_saved(pending), {"unifi_wifi"}, handler)
    facts = result.saved["facts"]
    assert facts["pending"] == {
        "CVE-2026-0001": {"failures": 1, "runs": 1},
        "CVE-2026-0002": {"failures": 1, "runs": 1},
    }
    assert set(facts["cves"]) == {"CVE-2026-0003"}
    row = rows_by_name(result)["cve"]
    assert row["result"] == "read"
    assert row["records_skipped"] == 2


def test_cve_all_attempts_failed_row_uses_last_code():
    pending = {
        "CVE-2026-0001": {"failures": 0, "runs": 0},
        "CVE-2026-0002": {"failures": 0, "runs": 0},
    }

    def handler(host, target, headers):
        if host == "cveawg.mitre.org":
            if target.endswith("0001"):
                raise UpstreamError("upstream_unreachable", "down")
            return Response(503, {}, b"")
        return quiet_feeds(host, target, headers)

    result, _f = run(cve_saved(pending), {"unifi_wifi"}, handler)
    row = rows_by_name(result)["cve"]
    assert row["result"] == "failed"
    assert row["error_code"] == "upstream_unexpected"
    assert row["records_skipped"] == 2
    assert row["failures_in_a_row"] == 1
    assert row["last_success_at"] is None
    assert result.saved["facts"]["pending"] == {
        "CVE-2026-0001": {"failures": 1, "runs": 1},
        "CVE-2026-0002": {"failures": 1, "runs": 1},
    }


def test_cve_three_failed_requests_in_a_row_end_reading():
    pending = {
        f"CVE-2026-000{i}": {"failures": 0, "runs": 0} for i in range(1, 6)
    }

    def handler(host, target, headers):
        if host == "cveawg.mitre.org":
            raise UpstreamError("timeout", "slow")
        return quiet_feeds(host, target, headers)

    result, fake = run(cve_saved(pending), {"unifi_wifi"}, handler)
    assert len(fake.targets("cveawg.mitre.org")) == 3
    facts_pending = result.saved["facts"]["pending"]
    for i in (1, 2, 3):
        assert facts_pending[f"CVE-2026-000{i}"] == {"failures": 1, "runs": 1}
    for i in (4, 5):
        # Not reached: no failure added, but the run still counts.
        assert facts_pending[f"CVE-2026-000{i}"] == {"failures": 0, "runs": 1}
    row = rows_by_name(result)["cve"]
    assert row["result"] == "failed"
    assert row["error_code"] == "timeout"


def test_cve_unreadable_answer_breaks_the_streak():
    pending = {
        f"CVE-2026-000{i}": {"failures": 0, "runs": 0} for i in range(1, 7)
    }
    plan = {
        "CVE-2026-0001": "raise",
        "CVE-2026-0002": "raise",
        "CVE-2026-0003": "unreadable",
        "CVE-2026-0004": "raise",
        "CVE-2026-0005": "raise",
        "CVE-2026-0006": "ok",
    }

    def handler(host, target, headers):
        if host == "cveawg.mitre.org":
            cve_id = target.rsplit("/", 1)[-1]
            action = plan[cve_id]
            if action == "raise":
                raise UpstreamError("upstream_unreachable", "down")
            if action == "unreadable":
                return json_response({"nope": True})
            return json_response(cve_body(cve_id))
        return quiet_feeds(host, target, headers)

    result, fake = run(cve_saved(pending), {"unifi_wifi"}, handler)
    # Without the reset, reading would stop after 0004 (third raise in
    # a row counting 0003). All six are attempted.
    assert len(fake.targets("cveawg.mitre.org")) == 6
    assert set(result.saved["facts"]["cves"]) == {"CVE-2026-0006"}
    row = rows_by_name(result)["cve"]
    assert row["result"] == "read"
    assert row["records_skipped"] == 5


def test_cve_cap_is_100_attempts():
    pending = {
        f"CVE-2026-{i:04d}": {"failures": 0, "runs": 0} for i in range(1, 106)
    }
    result, fake = run(cve_saved(pending), {"unifi_wifi"}, quiet_feeds)
    assert len(fake.targets("cveawg.mitre.org")) == 100
    facts = result.saved["facts"]
    assert len(facts["cves"]) == 100
    remaining = facts["pending"]
    assert len(remaining) == 5
    for entry in remaining.values():
        assert entry == {"failures": 0, "runs": 1}
    assert rows_by_name(result)["cve"]["records_skipped"] == 0


def test_cve_no_pending_is_not_due():
    result, fake = run(cve_saved({}), {"unifi_wifi"}, quiet_feeds)
    row = rows_by_name(result)["cve"]
    assert row["result"] == "not_due"
    assert row["error_code"] is None
    assert row["records_skipped"] == 0
    assert row["failures_in_a_row"] == 0
    assert fake.targets("cveawg.mitre.org") == []


def test_cve_time_runs_out_stops_without_failing_unreached():
    pending = {
        f"CVE-2026-000{i}": {"failures": 0, "runs": 0} for i in range(1, 5)
    }
    state = {"calls": 0}

    def time_left():
        state["calls"] += 1
        # kev, four first-run NVD windows, then two CVE requests get
        # time; the third CVE check does not.
        return 1000.0 if state["calls"] <= 7 else 10.0

    result, fake = run(
        cve_saved(pending), {"unifi_wifi"}, quiet_feeds, time_left=time_left
    )
    assert len(fake.targets("cveawg.mitre.org")) == 2
    facts = result.saved["facts"]
    assert set(facts["cves"]) == {"CVE-2026-0001", "CVE-2026-0002"}
    assert facts["pending"] == {
        "CVE-2026-0003": {"failures": 0, "runs": 1},
        "CVE-2026-0004": {"failures": 0, "runs": 1},
    }
    assert rows_by_name(result)["cve"]["result"] == "read"


def test_cve_no_time_at_all_is_not_due_but_runs_still_count():
    pending = {"CVE-2026-0001": {"failures": 1, "runs": 2}}
    # Feeds due with no time fail as timeout; cve attempts nothing.
    result, fake = run(
        cve_saved(pending), {"unifi_wifi"}, quiet_feeds,
        time_left=lambda: 10.0,
    )
    assert fake.targets("cveawg.mitre.org") == []
    row = rows_by_name(result)["cve"]
    assert row["result"] == "not_due"
    assert row["records_skipped"] == 0
    assert row["failures_in_a_row"] == 0
    assert result.saved["facts"]["pending"] == {
        "CVE-2026-0001": {"failures": 1, "runs": 3}
    }


def test_cve_source_failures_accumulate_across_runs():
    pending = {"CVE-2026-0001": {"failures": 0, "runs": 0}}

    def handler(host, target, headers):
        if host == "cveawg.mitre.org":
            raise UpstreamError("upstream_unreachable", "down")
        return quiet_feeds(host, target, headers)

    saved = cve_saved(pending)
    result = None
    for step in range(2):
        result, _f = run(
            saved, {"unifi_wifi"}, handler,
            now=NOW + timedelta(minutes=30 * step),
        )
        saved = result.saved
    row = rows_by_name(result)["cve"]
    assert row["result"] == "failed"
    assert row["failures_in_a_row"] == 2
    assert "cve" in result.failing
    assert saved["facts"]["pending"]["CVE-2026-0001"] == {
        "failures": 2,
        "runs": 2,
    }


def test_cve_exactly_20_seconds_left_allows_a_request():
    pending = {"CVE-2026-0001": {"failures": 0, "runs": 0}}
    result, fake = run(
        cve_saved(pending), {"unifi_wifi"}, quiet_feeds,
        time_left=lambda: 20,
    )
    assert fake.targets("cveawg.mitre.org") == ["/api/cve/CVE-2026-0001"]
    assert rows_by_name(result)["cve"]["result"] == "read"


# ------------------------------------------------------------------ pruning


def test_pruning_boundaries_for_blog_and_cves():
    exactly_400 = NOW - timedelta(days=400)
    over_400 = NOW - timedelta(days=400, seconds=1)
    saved = saved_with(
        blog=[
            {"id": "ha_blog:old", "published_at": fmt(over_400)},
            {"id": "ha_blog:edge", "published_at": fmt(exactly_400)},
            {"id": "ha_blog:nodate", "published_at": None},
            {"id": "ha_blog:future", "published_at": fmt(NOW + timedelta(days=1))},
            {"id": "ha_blog:bad-date", "published_at": "junk"},
        ],
        kev={"all": ["CVE-2026-3001"], "ubiquiti": []},
        cves={
            "CVE-2026-3001": {
                "id": "CVE-2026-3001",
                "published_at": fmt(over_400),
            },
            "CVE-2026-3002": {
                "id": "CVE-2026-3002",
                "published_at": fmt(over_400),
            },
            "CVE-2026-3003": {
                "id": "CVE-2026-3003",
                "published_at": fmt(exactly_400),
            },
            "CVE-2026-3004": {"id": "CVE-2026-3004", "published_at": None},
        },
    )

    def handler(host, target, headers):
        return json_response(kev_body([("CVE-2026-3001", "Other")]))

    result, _f = run(saved, set(), handler)
    facts = result.saved["facts"]
    assert [post["id"] for post in facts["blog"]] == [
        "ha_blog:edge",
        "ha_blog:nodate",
        "ha_blog:future",
        "ha_blog:bad-date",
    ]
    # In KEV "all" stays however old; the other old record goes.
    assert set(facts["cves"]) == {"CVE-2026-3001", "CVE-2026-3003", "CVE-2026-3004"}


def test_no_cve_pruning_when_kev_never_read():
    over_400 = fmt(NOW - timedelta(days=401))
    saved = saved_with(
        cves={"CVE-2026-3002": {"id": "CVE-2026-3002", "published_at": over_400}}
    )

    def handler(host, target, headers):
        raise UpstreamError("upstream_unreachable", "down")

    result, _f = run(saved, set(), handler)
    assert result.saved["facts"]["kev"] is None
    assert set(result.saved["facts"]["cves"]) == {"CVE-2026-3002"}


def test_pruning_uses_freshly_read_kev():
    over_400 = fmt(NOW - timedelta(days=401))
    saved = saved_with(
        cves={
            "CVE-2026-3001": {"id": "CVE-2026-3001", "published_at": over_400},
            "CVE-2026-3002": {"id": "CVE-2026-3002", "published_at": over_400},
        }
    )

    def handler(host, target, headers):
        if host == "www.cisa.gov":
            return json_response(kev_body([("CVE-2026-3001", "Other")]))
        return ok_handler(host, target, headers)

    result, _f = run(saved, set(), handler)
    assert set(result.saved["facts"]["cves"]) == {"CVE-2026-3001"}


@pytest.mark.parametrize("source", sorted(FEED_HOSTS))
@pytest.mark.parametrize("status", [203, 206])
def test_other_2xx_with_a_good_body_is_failed(source, status):
    def handler(host, target, headers):
        response = ok_handler(host, target, headers)
        if host == FEED_HOSTS[source]:
            return Response(status, response.headers, response.body)
        return response

    result, _fake = run({}, ALL_ON, handler)
    row = rows_by_name(result)[source]
    assert (row["result"], row["error_code"]) == ("failed", "upstream_unexpected")


@pytest.mark.parametrize("source", sorted(FEED_HOSTS))
def test_one_failure_is_not_failing_yet(source):
    def handler(host, target, headers):
        if host == FEED_HOSTS[source]:
            raise UpstreamError("upstream_unreachable", "down")
        return ok_handler(host, target, headers)

    first, _fake = run({}, ALL_ON, handler)
    assert rows_by_name(first)[source]["failures_in_a_row"] == 1
    assert source not in first.failing
    second, _fake = run(
        first.saved, ALL_ON, handler, now=NOW + timedelta(minutes=25)
    )
    assert source in second.failing


# ------------------------------------------------------------ waiting CVE ids


def _waiting(count):
    return {
        f"CVE-2026-{n}": {"failures": 0, "runs": 0}
        for n in range(100_000, 100_000 + count)
    }


def _no_cve_records(kev=()):
    def handler(host, target, headers):
        if host == "cveawg.mitre.org":
            raise UpstreamError("upstream_unreachable", "down")
        if host == "www.cisa.gov":
            return json_response(kev_body(kev))
        return ok_handler(host, target, headers)

    return handler


@pytest.mark.parametrize("waiting,read", [(9_999, True), (10_000, False)])
def test_nvd_search_past_the_waiting_limit_fails(waiting, read):
    saved = saved_with(pending=_waiting(waiting))
    result, _fake = run(saved, {"unifi_wifi"}, _no_cve_records())
    row = rows_by_name(result)["nvd"]
    assert row["result"] == ("read" if read else "failed")
    # A failed search is asked for again in full, so the id isn't lost.
    assert (row["last_success_at"] is None) is not read
    pending = result.saved["facts"]["pending"]
    assert ("CVE-2026-8001" in pending) is read
    assert len(pending) == 10_000


def test_ids_already_waiting_do_not_count_twice():
    pending = {**_waiting(9_999), "CVE-2026-8001": {"failures": 0, "runs": 0}}
    result, _fake = run(
        saved_with(pending=pending), {"unifi_wifi"}, _no_cve_records())
    assert rows_by_name(result)["nvd"]["result"] == "read"


def test_kev_ids_join_as_the_waiting_list_empties():
    kev = [("CVE-2026-9001", "Ubiquiti")]
    full = saved_with(pending=_waiting(10_000))
    result, _fake = run(full, {"unifi_wifi"}, _no_cve_records(kev))
    assert len(result.saved["facts"]["pending"]) == 10_000
    saved = copy.deepcopy(result.saved)
    del saved["facts"]["pending"]["CVE-2026-100000"]
    again, _fake = run(
        saved, {"unifi_wifi"}, _no_cve_records(kev), now=NOW + timedelta(minutes=5))
    assert "CVE-2026-9001" in again.saved["facts"]["pending"]
