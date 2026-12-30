"""ESPHome and Z-Wave JS tests: coverage sections 3, 4.3 to 4.5,
5.1, 5.2, 6 and 7 (brief rules 1 to 11).

Behaviour is exercised through the public commands (``check``,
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
    set_also_watch,
    set_routes,
    source_row,
    state_doc,
    write_state,
)

ESP_ADV = "/repos/esphome/esphome/security-advisories"
ESP_REL = "/repos/esphome/esphome/releases"
ZW_ADV = "/repos/zwave-js/zwave-js/security-advisories"
ZW_REL = "/repos/zwave-js/zwave-js/releases"
ZWUI_ADV = "/repos/zwave-js/zwave-js-ui/security-advisories"
ZWUI_REL = "/repos/zwave-js/zwave-js-ui/releases"
NEW_SOURCES = [
    "esphome_advisories", "esphome_releases", "zwave_js_advisories",
    "zwave_js_releases", "zwave_js_ui_advisories", "zwave_js_ui_releases",
]
ESP_GHSA = "GHSA-1111-aaaa-2222"
ZW_GHSA = "GHSA-3333-bbbb-4444"
FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "security_watch"


def fixture_json(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def esp_advisory(ghsa=ESP_GHSA, summary="Example ESPHome flaw",
                 rng="< 2026.2.0", patched="2026.2.0", severity="high",
                 cve="CVE-2026-4101", published="2025-12-30T00:00:00Z",
                 package="esphome", withdrawn_at=None,
                 html_url=None, extra_vulns=()):
    vulns = [{
        "package": {"ecosystem": "pip", "name": package},
        "vulnerable_version_range": rng,
        "patched_versions": patched,
    }]
    vulns.extend(extra_vulns)
    return {
        "ghsa_id": ghsa,
        "summary": summary,
        "html_url": html_url or f"https://github.com/advisories/{ghsa}",
        "published_at": published,
        "severity": severity,
        "cve_id": cve,
        "withdrawn_at": withdrawn_at,
        "vulnerabilities": vulns,
    }


def zw_advisory(ghsa=ZW_GHSA, summary="Example Z-Wave flaw",
                severity="medium", cve="CVE-2026-4102",
                published="2025-12-30T00:00:00Z", package="zwave-js",
                withdrawn_at=None, html_url=None):
    return {
        "ghsa_id": ghsa,
        "summary": summary,
        "html_url": html_url or f"https://github.com/advisories/{ghsa}",
        "published_at": published,
        "severity": severity,
        "cve_id": cve,
        "withdrawn_at": withdrawn_at,
        "vulnerabilities": [{
            "package": {"ecosystem": "npm", "name": package},
            "vulnerable_version_range": "< 15.0.0",
            "patched_versions": "15.0.0",
        }],
    }


def release(tag, name="Example release", body="Bug fixes.",
            published="2025-12-29T00:00:00Z", draft=False,
            prerelease=False):
    return {
        "tag_name": tag,
        "name": name,
        "body": body,
        "draft": draft,
        "prerelease": prerelease,
        "published_at": published,
        "html_url": "https://evil.example/releases/tag/x",
    }


def community_routes(*, esp_adv=(), esp_rel=(), zw_adv=(), zw_rel=(),
                     zwui_adv=(), zwui_rel=(), kev_entries=(),
                     overrides=None):
    routes = make_routes(list(kev_entries))

    def as_response(value):
        if isinstance(value, Canned) or callable(value):
            return value
        return _json_response(list(value))

    routes[ESP_ADV] = as_response(esp_adv)
    routes[ESP_REL] = as_response(esp_rel)
    routes[ZW_ADV] = as_response(zw_adv)
    routes[ZW_REL] = as_response(zw_rel)
    routes[ZWUI_ADV] = as_response(zwui_adv)
    routes[ZWUI_REL] = as_response(zwui_rel)
    routes.update(overrides or {})
    return routes


def ha_rows_extra(esp=None, esp_builder=None, zw=None, zw_ui=None,
                  **kwargs):
    rows = ha_rows(**kwargs)
    if esp is not None:
        rows.append({"title": "ESPHome", "version": esp, "count": 1})
    if esp_builder is not None:
        rows.append({
            "title": "ESPHome Device Builder", "version": esp_builder,
            "count": 1,
        })
    if zw is not None:
        rows.append({"title": "Z-Wave JS", "version": zw, "count": 1})
    if zw_ui is not None:
        rows.append({"title": "Z-Wave JS UI", "version": zw_ui, "count": 1})
    return rows


def home(tmp_path, *, ha=None, also_watch="missing", **kwargs):
    kwargs.setdefault("unifi", [
        {"title": "UniFi Network", "version": "10.5.67", "count": 1},
    ])
    if ha is not None:
        kwargs["ha"] = ha
    if also_watch != "missing":
        kwargs["also_watch"] = also_watch
    return make_home(tmp_path, **kwargs)


def check_with(home_dir, routes=None, now=T0):
    set_routes(routes if routes is not None else community_routes())
    return do_check(home_dir, now=now)


def refresh_ha(home_dir, when, rows):
    save_versions(home_dir, "home_assistant", rows, when)


def ha_save_files(home_dir):
    folder = (
        home_dir / ".local" / "share" / "housesitter" / "home_assistant"
    )
    return sorted(folder.glob("versions_*.json"))


def set_ha_enabled(home_dir, enabled):
    path = home_dir / ".config" / "housesitter" / "config.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    if enabled:
        doc["modules"]["home_assistant"] = {"enabled": True}
    else:
        doc["modules"].pop("home_assistant", None)
    path.write_text(json.dumps(doc), encoding="utf-8")


def memory_ids(home_dir):
    return set(state_doc(home_dir)["memory"]["items"])


def new_items(data):
    return {
        item["id"]: item
        for item in data["items"]
        if item["id"].startswith(tuple([
            "esphome_advisory:", "zwave_js_advisory:",
            "zwave_js_ui_advisory:", "esphome_release:",
            "zwave_js_release:", "zwave_js_ui_release:",
        ]))
    }


# --- Sources, order, targets and watch detection (rules 1 to 3) ---------


def test_sources_after_ha_stable_with_exact_targets(tmp_path):
    home_dir = home(tmp_path, ha=ha_rows_extra(
        esp="2026.1.0", zw="1.13.1", zw_ui="11.0.0"))
    _o, info, data = check_with(home_dir)
    assert [row["name"] for row in data["sources"]] == [
        "ha_blog", "ha_advisories", "kev", "nvd", "cve", "ha_stable",
    ] + NEW_SOURCES
    targets = [request.target for request in info["requests"]]
    assert targets[-6:] == [
        "/repos/esphome/esphome/security-advisories?per_page=100",
        "/repos/esphome/esphome/releases?per_page=30",
        "/repos/zwave-js/zwave-js/security-advisories?per_page=100",
        "/repos/zwave-js/zwave-js/releases?per_page=30",
        "/repos/zwave-js/zwave-js-ui/security-advisories?per_page=100",
        "/repos/zwave-js/zwave-js-ui/releases?per_page=30",
    ]
    # Empty lists are successful reads.
    for name in NEW_SOURCES:
        row = source_row(data, name)
        assert row["result"] == "read" and row["error_code"] is None, name
    assert "esphome" not in data["not_watched"]
    assert "zwave_js" not in data["not_watched"]


def test_no_new_sources_when_nothing_watched(tmp_path):
    home_dir = home(tmp_path, ha=ha_rows())
    _o, info, data = check_with(home_dir)
    assert [row["name"] for row in data["sources"]] == [
        "ha_blog", "ha_advisories", "kev", "nvd", "cve", "ha_stable",
    ]
    targets = [request.target for request in info["requests"]]
    assert all("esphome" not in target and "zwave" not in target
               for target in targets)
    assert "esphome" in data["not_watched"]
    assert "zwave_js" in data["not_watched"]


def test_also_watch_turns_on_with_ha_off(tmp_path):
    home_dir = home(
        tmp_path, enable_ha=False, ha=None,
        also_watch={"esphome": True, "zwave_js": True},
    )
    _o, _i, data = check_with(home_dir)
    assert [row["name"] for row in data["sources"]] == [
        "kev", "nvd", "cve",
    ] + NEW_SOURCES
    assert "esphome" not in data["not_watched"]
    assert "zwave_js" not in data["not_watched"]


@pytest.mark.parametrize(
    "title,watched",
    [
        ("ESPHome", ["esphome_advisories"]),
        ("ESPHome Device Builder", ["esphome_advisories"]),
        ("esphome", ["esphome_advisories"]),
        ("ESP Home", ["esphome_advisories"]),
        ("Z-Wave JS", ["zwave_js_advisories", "zwave_js_ui_advisories"]),
        ("Z-Wave JS UI", ["zwave_js_advisories", "zwave_js_ui_advisories"]),
        ("ZWave JS", ["zwave_js_advisories", "zwave_js_ui_advisories"]),
    ],
)
def test_watched_titles_turn_products_on(tmp_path, title, watched):
    rows = ha_rows() + [{"title": title, "version": "1.2.3", "count": 1}]
    home_dir = home(tmp_path, ha=rows)
    _o, _i, data = check_with(home_dir)
    names = [row["name"] for row in data["sources"]]
    for name in watched:
        assert name in names
    if "esphome_advisories" not in watched:
        assert "esphome" in data["not_watched"]
    if "zwave_js_advisories" not in watched:
        assert "zwave_js" in data["not_watched"]


@pytest.mark.parametrize(
    "title",
    [
        "ESPHomeX", "My ESPHome", "ESPHome Device",
        "Z-Wave JS Pro", "Z-Wave", "Z-Wave JS UI Pro", "ESPHome2",
    ],
)
def test_near_miss_titles_do_not_watch(tmp_path, title):
    rows = ha_rows() + [{"title": title, "version": "1.2.3", "count": 1}]
    home_dir = home(tmp_path, ha=rows)
    _o, _i, data = check_with(home_dir)
    assert "esphome" in data["not_watched"]
    assert "zwave_js" in data["not_watched"]
    assert not any(
        row["name"].startswith(("esphome_", "zwave_"))
        for row in data["sources"]
    )


def test_no_usable_ha_save_keeps_last_watch_then_stops(tmp_path):
    home_dir = home(tmp_path, ha=ha_rows_extra(esp="2026.1.0"))
    _o, _i, data = check_with(home_dir)
    assert source_row(data, "esphome_advisories") is not None
    # The save is gone: whatever was watched stays watched.
    for path in ha_save_files(home_dir):
        path.unlink()
    _o, _i, data = check_with(
        home_dir, now=T0 + timedelta(hours=1))
    assert source_row(data, "esphome_advisories") is not None
    assert "esphome" not in data["not_watched"]
    # A damaged save also keeps the last watch.
    refresh_ha(home_dir, T0 + timedelta(hours=2), ha_rows())
    ha_save_files(home_dir)[-1].write_bytes(b"{damaged")
    _o, _i, data = check_with(
        home_dir, now=T0 + timedelta(hours=2))
    assert source_row(data, "esphome_advisories") is not None
    # A usable save without the row stops the watch.
    refresh_ha(home_dir, T0 + timedelta(hours=3), ha_rows())
    _o, _i, data = check_with(
        home_dir, now=T0 + timedelta(hours=3))
    assert source_row(data, "esphome_advisories") is None
    assert "esphome" in data["not_watched"]


def test_ha_off_stops_row_watch_despite_also_false(tmp_path):
    home_dir = home(
        tmp_path, ha=ha_rows_extra(esp="2026.1.0"),
        also_watch={"esphome": False},
    )
    _o, _i, data = check_with(home_dir)
    # A matching row turns it on even with the switch false.
    assert source_row(data, "esphome_advisories") is not None
    set_ha_enabled(home_dir, False)
    _o, _i, data = check_with(home_dir, now=T0 + timedelta(hours=1))
    assert source_row(data, "esphome_advisories") is None
    assert "esphome" in data["not_watched"]


def test_due_and_etag_like_ha_advisories(tmp_path):
    home_dir = home(
        tmp_path, enable_ha=False, ha=None,
        also_watch={"esphome": True},
    )

    def etag_route(request):
        if header_of(request, "If-None-Match") == "esp-v1":
            return Canned(status=304, body=b"")
        return _json_response([], headers={"ETag": "esp-v1"})

    routes = community_routes(overrides={ESP_ADV: etag_route})
    _o, _i, data = check_with(home_dir, routes)
    assert source_row(data, "esphome_advisories")["result"] == "read"
    _o, info, data = check_with(
        home_dir, routes, now=T0 + timedelta(minutes=10))
    assert source_row(data, "esphome_advisories")["result"] == "not_due"
    assert all(ESP_ADV != r.target.split("?", 1)[0]
               for r in info["requests"])
    _o, info, data = check_with(
        home_dir, routes, now=T0 + timedelta(minutes=25))
    sent = [r for r in info["requests"]
            if r.target.startswith(ESP_ADV)]
    assert len(sent) == 1
    assert header_of(sent[0], "If-None-Match") == "esp-v1"
    assert source_row(data, "esphome_advisories")["result"] == "unchanged"


def test_one_failing_source_does_not_affect_others(tmp_path):
    home_dir = home(tmp_path, ha=ha_rows_extra(
        esp="2026.1.0", zw="1.13.1"))
    routes = community_routes(
        esp_adv=Canned(status=500, body=b"broken"),
        esp_rel=[release("v2026.2.0", body="security fix")],
        zw_adv=[zw_advisory()],
    )
    _o, _i, data = check_with(home_dir, routes)
    row = source_row(data, "esphome_advisories")
    assert row["result"] == "failed"
    assert row["error_code"] == "upstream_unexpected"
    assert source_row(data, "zwave_js_advisories")["result"] == "read"
    assert f"zwave_js_advisory:{ZW_GHSA}" in data["wake"]
    assert "esphome_release:v2026.2.0" in data["wake"]


# --- ESPHome advisories: compared mode (rule 5) --------------------------


def test_esphome_compared_item_fields_and_installed_row(tmp_path):
    home_dir = home(tmp_path, ha=ha_rows_extra(esp="2026.1.0"))
    routes = community_routes(esp_adv=[esp_advisory()])
    _o, _i, data = check_with(home_dir, routes)
    item_id = f"esphome_advisory:{ESP_GHSA}"
    assert item_by_id(data, item_id) == {
        "id": item_id,
        "product": "esphome",
        "title": "Example ESPHome flaw",
        "url": f"https://github.com/advisories/{ESP_GHSA}",
        "published_at": "2025-12-30T00:00:00Z",
        "installed_version": "2026.1.0",
        "fixed_version": "2026.2.0",
        "fixed_source": "vendor",
        "relation": "affected",
        "needs_reading": False,
        "severity": "high",
        "known_exploited": False,
        "cves": ["CVE-2026-4101"],
        "cve_count": 1,
        "status": "new",
    }
    assert item_id in data["wake"]
    assert {
        "product": "esphome", "model": None, "version": "2026.1.0",
        "read_at": fmt(T0),
    } in data["installed"]


def test_esphome_compared_not_affected_closes_then_regret_wakes(tmp_path):
    home_dir = home(tmp_path, ha=ha_rows_extra(esp="2026.2.0"))
    routes = community_routes(esp_adv=[esp_advisory()])
    _o, _i, data = check_with(home_dir, routes)
    item_id = f"esphome_advisory:{ESP_GHSA}"
    assert item_by_id(data, item_id) is None
    assert item_id not in data["wake"]
    refresh_ha(home_dir, T0 + timedelta(hours=1),
               ha_rows_extra(esp="2026.1.0"))
    _o, _i, data = check_with(
        home_dir, routes, now=T0 + timedelta(hours=1))
    item = item_by_id(data, item_id)
    assert item is not None and item["status"] == "new"
    assert item_id in data["wake"]


def test_esphome_compared_stale_row_is_unknown_and_listed(tmp_path):
    home_dir = home(tmp_path, ha=ha_rows_extra(esp="2026.1.0"))
    routes = community_routes(esp_adv=[esp_advisory()])
    _o, _i, data = check_with(
        home_dir, routes, now=T0 + timedelta(hours=49))
    item = item_by_id(data, f"esphome_advisory:{ESP_GHSA}")
    assert item is not None
    assert item["relation"] == "unknown"
    assert item["needs_reading"] is False
    assert item["status"] == "listed"
    assert item["id"] not in data["wake"]


def test_esphome_only_esphome_package_ranges_count(tmp_path):
    other = {
        "package": {"ecosystem": "pip", "name": "something-else"},
        "vulnerable_version_range": "< 2020.1.0",
        "patched_versions": "2020.1.0",
    }
    home_dir = home(tmp_path, ha=ha_rows_extra(esp="2026.1.0"))
    routes = community_routes(
        esp_adv=[esp_advisory(extra_vulns=[other])])
    _o, _i, data = check_with(home_dir, routes)
    item = item_by_id(data, f"esphome_advisory:{ESP_GHSA}")
    assert item["relation"] == "affected"
    assert item["fixed_version"] == "2026.2.0"


def test_esphome_no_esphome_range_is_unknown_compared(tmp_path):
    home_dir = home(tmp_path, ha=ha_rows_extra(esp="2026.1.0"))
    routes = community_routes(
        esp_adv=[esp_advisory(package="something-else")])
    _o, _i, data = check_with(home_dir, routes)
    item = item_by_id(data, f"esphome_advisory:{ESP_GHSA}")
    assert item is not None
    assert item["relation"] == "unknown"
    assert item["needs_reading"] is False
    assert item["fixed_version"] is None


def test_esphome_compared_any_age(tmp_path):
    home_dir = home(tmp_path, ha=ha_rows_extra(esp="2026.1.0"))
    routes = community_routes(esp_adv=[
        esp_advisory(published="2025-01-15T00:00:00Z")])
    _o, _i, data = check_with(home_dir, routes)
    item = item_by_id(data, f"esphome_advisory:{ESP_GHSA}")
    assert item is not None and item["relation"] == "affected"
    assert item["id"] in data["wake"]


def test_esphome_two_rows_pick_winning_row(tmp_path):
    # Builder row is affected, device row is not: one affected item
    # describing the affected row.
    home_dir = home(tmp_path, ha=ha_rows_extra(
        esp="2026.3.0", esp_builder="2026.1.0"))
    routes = community_routes(esp_adv=[esp_advisory()])
    _o, _i, data = check_with(home_dir, routes)
    item = item_by_id(data, f"esphome_advisory:{ESP_GHSA}")
    assert item["relation"] == "affected"
    assert item["installed_version"] == "2026.1.0"


def test_esphome_two_rows_both_affected_pick_lowest(tmp_path):
    home_dir = home(tmp_path, ha=ha_rows_extra(
        esp="2026.1.5", esp_builder="2026.1.0"))
    routes = community_routes(esp_adv=[esp_advisory()])
    _o, _i, data = check_with(home_dir, routes)
    item = item_by_id(data, f"esphome_advisory:{ESP_GHSA}")
    assert item["installed_version"] == "2026.1.0"


def test_esphome_two_rows_one_odd_beats_not_affected(tmp_path):
    home_dir = home(tmp_path, ha=ha_rows_extra(
        esp="2026.3.0", esp_builder="2026.1.0b1"))
    routes = community_routes(esp_adv=[esp_advisory()])
    _o, _i, data = check_with(home_dir, routes)
    item = item_by_id(data, f"esphome_advisory:{ESP_GHSA}")
    assert item["relation"] == "unknown"
    assert item["installed_version"] == "2026.1.0b1"
    assert item["status"] == "listed"


# --- ESPHome advisories: reading mode and transitions (rules 5, 8, 9) ----


def reading_home(tmp_path):
    return home(
        tmp_path, ha=ha_rows(), also_watch={"esphome": True})


def test_esphome_reading_item_fields(tmp_path):
    home_dir = reading_home(tmp_path)
    routes = community_routes(esp_adv=[esp_advisory()])
    _o, _i, data = check_with(home_dir, routes)
    item_id = f"esphome_advisory:{ESP_GHSA}"
    assert item_by_id(data, item_id) == {
        "id": item_id,
        "product": "esphome",
        "title": "Example ESPHome flaw",
        "url": f"https://github.com/advisories/{ESP_GHSA}",
        "published_at": "2025-12-30T00:00:00Z",
        "installed_version": None,
        "fixed_version": None,
        "fixed_source": None,
        "relation": "unknown",
        "needs_reading": True,
        "severity": "high",
        "known_exploited": False,
        "cves": ["CVE-2026-4101"],
        "cve_count": 1,
        "status": "new",
    }
    assert item_id in data["wake"]


@pytest.mark.parametrize(
    "published,shows",
    [
        ("2025-12-02T12:00:00Z", True),   # day 30 in whole UTC days
        ("2025-12-01T12:00:00Z", False),  # day 31
        ("2026-01-05T00:00:00Z", True),   # in the future
        ("2025-12-31T23:59:59Z", True),
        ("2025-12-02T00:00:00Z", True),
    ],
)
def test_esphome_reading_recency_boundary(tmp_path, published, shows):
    home_dir = reading_home(tmp_path)
    routes = community_routes(esp_adv=[
        esp_advisory(published=published)])
    _o, _i, data = check_with(home_dir, routes)
    item_id = f"esphome_advisory:{ESP_GHSA}"
    assert (item_by_id(data, item_id) is not None) is shows
    assert (item_id in data["wake"]) is shows


def test_esphome_reading_withdrawn_no_item(tmp_path):
    home_dir = reading_home(tmp_path)
    routes = community_routes(esp_adv=[
        esp_advisory(withdrawn_at="2025-12-31T00:00:00Z")])
    _o, _i, data = check_with(home_dir, routes)
    assert item_by_id(data, f"esphome_advisory:{ESP_GHSA}") is None


def test_reading_item_stays_past_day_30_with_reminders(tmp_path):
    home_dir = reading_home(tmp_path)
    routes = community_routes(esp_adv=[esp_advisory(
        published="2025-12-20T00:00:00Z")])
    item_id = f"esphome_advisory:{ESP_GHSA}"
    _o, _i, data = check_with(home_dir, routes)
    assert item_by_id(data, item_id)["status"] == "new"
    _o, _i, data = check_with(
        home_dir, routes, now=T0 + timedelta(days=31))
    item = item_by_id(data, item_id)
    assert item is not None and item["status"] == "reminder"
    assert item_id in data["wake"]


def test_reading_ack_suppresses_even_if_severity_rises(tmp_path):
    home_dir = reading_home(tmp_path)
    item_id = f"esphome_advisory:{ESP_GHSA}"
    check_with(home_dir, community_routes(esp_adv=[esp_advisory()]))
    outcome, _i = do_ack(home_dir, item_id, now=T0 + timedelta(hours=1))
    assert outcome.exit_code == 0, outcome.envelope
    routes = community_routes(
        esp_adv=[esp_advisory(severity="critical")])
    _o, _i, data = check_with(
        home_dir, routes, now=T0 + timedelta(hours=2))
    assert item_by_id(data, item_id) is None
    assert item_id not in data["wake"]
    assert item_id in memory_ids(home_dir)
    # Switching the product off and on does not reopen it either.
    set_also_watch(home_dir, {"esphome": False})
    _o, _i, data = check_with(
        home_dir, routes, now=T0 + timedelta(hours=3))
    assert item_by_id(data, item_id) is None
    set_also_watch(home_dir, {"esphome": True})
    _o, _i, data = check_with(
        home_dir, routes, now=T0 + timedelta(hours=4))
    assert item_by_id(data, item_id) is None
    assert item_id not in data["wake"]


def test_reading_ack_then_row_proves_affected_wakes_new(tmp_path):
    home_dir = reading_home(tmp_path)
    item_id = f"esphome_advisory:{ESP_GHSA}"
    routes = community_routes(esp_adv=[esp_advisory()])
    check_with(home_dir, routes)
    do_ack(home_dir, item_id, now=T0 + timedelta(hours=1))
    refresh_ha(home_dir, T0 + timedelta(hours=2),
               ha_rows_extra(esp="2026.1.0"))
    _o, _i, data = check_with(
        home_dir, routes, now=T0 + timedelta(hours=2))
    item = item_by_id(data, item_id)
    assert item is not None
    assert item["relation"] == "affected"
    assert item["needs_reading"] is False
    assert item["status"] == "new"
    assert item_id in data["wake"]


def test_reading_ack_then_row_unknown_stays_quiet(tmp_path):
    home_dir = reading_home(tmp_path)
    item_id = f"esphome_advisory:{ESP_GHSA}"
    routes = community_routes(esp_adv=[esp_advisory(rng="not-a-range")])
    check_with(home_dir, routes)
    do_ack(home_dir, item_id, now=T0 + timedelta(hours=1))
    refresh_ha(home_dir, T0 + timedelta(hours=2),
               ha_rows_extra(esp="2026.1.0"))
    _o, _i, data = check_with(
        home_dir, routes, now=T0 + timedelta(hours=2))
    assert item_by_id(data, item_id) is None
    assert item_id not in data["wake"]


def test_reading_ack_then_row_not_affected_closes(tmp_path):
    home_dir = reading_home(tmp_path)
    item_id = f"esphome_advisory:{ESP_GHSA}"
    routes = community_routes(esp_adv=[esp_advisory()])
    check_with(home_dir, routes)
    do_ack(home_dir, item_id, now=T0 + timedelta(hours=1))
    refresh_ha(home_dir, T0 + timedelta(hours=2),
               ha_rows_extra(esp="2026.2.0"))
    _o, _i, data = check_with(
        home_dir, routes, now=T0 + timedelta(hours=2))
    assert item_by_id(data, item_id) is None
    # The row disappears: the closed item stays closed.
    refresh_ha(home_dir, T0 + timedelta(hours=3), ha_rows())
    _o, _i, data = check_with(
        home_dir, routes, now=T0 + timedelta(hours=3))
    assert item_by_id(data, item_id) is None
    assert item_id not in data["wake"]


def test_compared_ack_then_row_disappears_not_listed(tmp_path):
    home_dir = home(tmp_path, ha=ha_rows_extra(esp="2026.1.0"))
    item_id = f"esphome_advisory:{ESP_GHSA}"
    routes = community_routes(esp_adv=[esp_advisory()])
    check_with(home_dir, routes)
    do_ack(home_dir, item_id, now=T0 + timedelta(hours=1))
    refresh_ha(home_dir, T0 + timedelta(hours=2), ha_rows())
    _o, _i, data = check_with(
        home_dir, routes, now=T0 + timedelta(hours=2))
    assert item_by_id(data, item_id) is None
    assert item_id not in data["wake"]
    assert "esphome" in data["not_watched"]
    # The row returns with the same facts: still quiet.
    refresh_ha(home_dir, T0 + timedelta(hours=3),
               ha_rows_extra(esp="2026.1.0"))
    _o, _i, data = check_with(
        home_dir, routes, now=T0 + timedelta(hours=3))
    assert item_id not in data["wake"]


def test_reading_item_closes_when_advisory_leaves_feed(tmp_path):
    home_dir = reading_home(tmp_path)
    item_id = f"esphome_advisory:{ESP_GHSA}"
    check_with(home_dir, community_routes(esp_adv=[esp_advisory()]))
    assert item_id in memory_ids(home_dir)
    _o, _i, data = check_with(
        home_dir, community_routes(),
        now=T0 + timedelta(hours=1))
    assert item_by_id(data, item_id) is None
    assert item_id not in memory_ids(home_dir)


# --- Z-Wave JS advisories (rule 6) ----------------------------------------


def test_zwave_advisory_items_both_projects_same_ghsa(tmp_path):
    home_dir = home(tmp_path, ha=ha_rows_extra(zw="1.13.1"))
    routes = community_routes(
        zw_adv=[zw_advisory()],
        zwui_adv=[zw_advisory(
            summary="Example Z-Wave UI flaw", severity="low", cve=None,
            package="zwave-js-ui")],
    )
    _o, _i, data = check_with(home_dir, routes)
    item_id = f"zwave_js_advisory:{ZW_GHSA}"
    assert item_by_id(data, item_id) == {
        "id": item_id,
        "product": "zwave_js",
        "title": "Example Z-Wave flaw",
        "url": f"https://github.com/advisories/{ZW_GHSA}",
        "published_at": "2025-12-30T00:00:00Z",
        "installed_version": None,
        "fixed_version": None,
        "fixed_source": None,
        "relation": "unknown",
        "needs_reading": True,
        "severity": "medium",
        "known_exploited": False,
        "cves": ["CVE-2026-4102"],
        "cve_count": 1,
        "status": "new",
    }
    ui_id = f"zwave_js_ui_advisory:{ZW_GHSA}"
    ui_item = item_by_id(data, ui_id)
    assert ui_item is not None
    assert ui_item["product"] == "zwave_js"
    assert ui_item["severity"] == "low"
    assert ui_item["cves"] == [] and ui_item["known_exploited"] is None
    assert item_id in data["wake"] and ui_id in data["wake"]


def test_zwave_rows_never_installed_or_compared(tmp_path):
    home_dir = home(tmp_path, ha=ha_rows_extra(
        esp="2026.1.0", zw="1.13.1", zw_ui="11.0.0"))
    routes = community_routes(zw_adv=[zw_advisory()])
    _o, _i, data = check_with(home_dir, routes)
    products = [row["product"] for row in data["installed"]]
    assert "esphome" in products
    assert "zwave_js" not in products
    item = item_by_id(data, f"zwave_js_advisory:{ZW_GHSA}")
    assert item["installed_version"] is None
    assert item["needs_reading"] is True


def test_zwave_withdrawn_and_old_make_no_item(tmp_path):
    home_dir = home(tmp_path, ha=ha_rows_extra(zw="1.13.1"))
    routes = community_routes(
        zw_adv=[zw_advisory(withdrawn_at="2025-12-31T00:00:00Z")],
        zwui_adv=[zw_advisory(published="2025-11-01T00:00:00Z")],
    )
    _o, _i, data = check_with(home_dir, routes)
    assert new_items(data) == {}


def test_zwave_ack_suppresses_leave_and_return(tmp_path):
    home_dir = home(
        tmp_path, enable_ha=False, ha=None,
        also_watch={"zwave_js": True},
    )
    item_id = f"zwave_js_advisory:{ZW_GHSA}"
    check_with(home_dir, community_routes(zw_adv=[zw_advisory()]))
    do_ack(home_dir, item_id, now=T0 + timedelta(hours=1))
    _o, _i, data = check_with(
        home_dir, community_routes(), now=T0 + timedelta(hours=2))
    assert item_by_id(data, item_id) is None
    routes = community_routes(
        zw_adv=[zw_advisory(severity="critical")])
    _o, _i, data = check_with(
        home_dir, routes, now=T0 + timedelta(hours=3))
    assert item_by_id(data, item_id) is None
    assert item_id not in data["wake"]
    assert item_id in memory_ids(home_dir)


def test_zwave_unwatch_closes_unacked_but_remembers_acked(tmp_path):
    home_dir = home(tmp_path, ha=ha_rows_extra(zw="1.13.1"))
    routes = community_routes(zw_adv=[
        zw_advisory(),
        zw_advisory(ghsa="GHSA-5555-cccc-6666"),
    ])
    _o, _i, data = check_with(home_dir, routes)
    acked_id = f"zwave_js_advisory:{ZW_GHSA}"
    do_ack(home_dir, acked_id, now=T0 + timedelta(hours=1))
    refresh_ha(home_dir, T0 + timedelta(hours=2), ha_rows())
    _o, _i, data = check_with(
        home_dir, routes, now=T0 + timedelta(hours=2))
    assert new_items(data) == {}
    assert "zwave_js" in data["not_watched"]
    assert source_row(data, "zwave_js_advisories") is None
    assert acked_id in memory_ids(home_dir)
    assert "zwave_js_advisory:GHSA-5555-cccc-6666" not in memory_ids(home_dir)


# --- Releases that mention security (rule 7) ------------------------------


def test_release_item_fields_all_projects(tmp_path):
    home_dir = home(
        tmp_path, ha=ha_rows_extra(esp="2026.1.0", zw="1.13.1"))
    routes = community_routes(
        esp_rel=[release("v2026.2.0", body="security fix")],
        zw_rel=[release("v15.0.0", body="a vulnerability fix")],
        zwui_rel=[release("11.0.0", body="vulnerabilities addressed")],
    )
    _o, _i, data = check_with(home_dir, routes)
    esp = item_by_id(data, "esphome_release:v2026.2.0")
    assert esp == {
        "id": "esphome_release:v2026.2.0",
        "product": "esphome",
        "title": "ESPHome 2026.2.0",
        "url": "https://github.com/esphome/esphome/releases/tag/v2026.2.0",
        "published_at": "2025-12-29T00:00:00Z",
        "installed_version": "2026.1.0",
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
    zw = item_by_id(data, "zwave_js_release:v15.0.0")
    assert zw["title"] == "Z-Wave JS 15.0.0"
    assert zw["url"] == (
        "https://github.com/zwave-js/zwave-js/releases/tag/v15.0.0")
    assert zw["product"] == "zwave_js"
    assert zw["installed_version"] is None
    ui = item_by_id(data, "zwave_js_ui_release:11.0.0")
    assert ui["title"] == "Z-Wave JS UI 11.0.0"
    assert ui["url"] == (
        "https://github.com/zwave-js/zwave-js-ui/releases/tag/11.0.0")
    assert ui["product"] == "zwave_js"
    for item_id in ("esphome_release:v2026.2.0", "zwave_js_release:v15.0.0",
                    "zwave_js_ui_release:11.0.0"):
        assert item_id in data["wake"]


def test_release_mention_word_boundaries(tmp_path):
    # Each tag carries one candidate text, in the name or the body.
    cases = [
        ("2026.2.0", "Security fix", "", True),
        ("2026.2.1", "", "**Security**: fix", True),
        ("2026.2.2", "", "SECURITY hardening", True),
        ("2026.2.3", "", "a Vulnerability", True),
        ("2026.2.4", "", "vulnerabilities addressed", True),
        ("2026.2.5", "", "fixes CVE-2026-12345", True),
        ("2026.2.6", "", "see GHSA-ab12-cd34-ef56", True),
        ("2026.2.7", "", "fixes cve-2026-12345", True),
        ("2026.2.8", "", "insecurity measures", False),
        ("2026.2.9", "", "securityfoo bar", False),
        ("2026.2.10", "", "mysecurityfix", False),
        ("2026.2.11", "", "vulnerabilityfoo", False),
        ("2026.2.12", "", "secure bootloader", False),
        ("2026.2.13", "", "Bug fixes", False),
        ("2026.2.14", "", "XCVE-2026-12345", False),
    ]
    home_dir = home(
        tmp_path, enable_ha=False, ha=None,
        also_watch={"esphome": True},
    )
    rels = [
        release(tag, name=name, body=body) for tag, name, body, _ in cases
    ]
    _o, _i, data = check_with(
        home_dir, community_routes(esp_rel=rels))
    shown = {
        item_id.split(":", 1)[1]
        for item_id in new_items(data)
    }
    expected = {tag for tag, _n, _b, shows in cases if shows}
    assert shown == expected
    assert source_row(data, "esphome_releases")["records_skipped"] == 0


def test_release_drafts_prereleases_and_odd_tags_ignored(tmp_path):
    home_dir = home(
        tmp_path, enable_ha=False, ha=None,
        also_watch={"esphome": True},
    )
    rels = [
        release("v2026.2.0", body="security", draft=True),
        release("v2026.2.1", body="security", prerelease=True),
        release("vv2026.2.2", body="security"),
        release("V2026.2.3", body="security"),
        release("2026.2.4?x", body="security"),
        release("../../x", body="security"),
        release("2026.2.5\n", body="security"),
        release("release-2026.2.6", body="security"),
        # Not text: broken records, counted as skipped.
        release(12345, body="security"),
        {"name": "no tag", "body": "security",
         "published_at": "2025-12-29T00:00:00Z"},
        release("2026.2.7", body="security"),
    ]
    _o, _i, data = check_with(
        home_dir, community_routes(esp_rel=rels))
    assert set(new_items(data)) == {"esphome_release:2026.2.7"}
    assert source_row(data, "esphome_releases")["records_skipped"] == 2


def test_release_wrong_type_and_bad_date_are_skipped(tmp_path):
    home_dir = home(
        tmp_path, enable_ha=False, ha=None,
        also_watch={"esphome": True},
    )
    rels = [
        None,
        "text",
        42,
        release("v2026.2.0", body="security", published="not-a-date"),
        release("v2026.2.1", body="security", published=12345),
        release("v2026.2.2", body="security"),
    ]
    _o, _i, data = check_with(
        home_dir, community_routes(esp_rel=rels))
    assert set(new_items(data)) == {"esphome_release:v2026.2.2"}
    assert source_row(data, "esphome_releases")["records_skipped"] == 5


@pytest.mark.parametrize(
    "body_kind",
    ["all_broken", "not_a_list", "object_body"],
)
def test_release_all_broken_or_wrong_shape_fails_and_keeps_last(
        tmp_path, body_kind):
    home_dir = home(
        tmp_path, enable_ha=False, ha=None,
        also_watch={"esphome": True},
    )
    good = [release("v2026.2.0", body="security")]
    _o, _i, data = check_with(
        home_dir, community_routes(esp_rel=good))
    assert "esphome_release:v2026.2.0" in data["wake"]
    if body_kind == "all_broken":
        bad = [None, release("v2026.9.9", body="security",
                             published="bad")]
        routes = community_routes(esp_rel=bad)
    elif body_kind == "not_a_list":
        routes = community_routes(overrides={
            ESP_REL: Canned(status=200, body=b'"a string"')})
    else:
        routes = community_routes(overrides={
            ESP_REL: _json_response({"tag_name": "v2026.9.9"})})
    _o, _i, data = check_with(
        home_dir, routes, now=T0 + timedelta(hours=1))
    row = source_row(data, "esphome_releases")
    assert row["result"] == "failed"
    assert row["error_code"] == "upstream_unexpected"
    assert item_by_id(data, "esphome_release:v2026.2.0") is not None


def test_release_kept_after_leaving_feed(tmp_path):
    home_dir = home(
        tmp_path, enable_ha=False, ha=None,
        also_watch={"zwave_js": True},
    )
    item_id = "zwave_js_release:v15.0.0"
    routes = community_routes(
        zw_rel=[release("v15.0.0", body="security")])
    _o, _i, data = check_with(home_dir, routes)
    assert item_by_id(data, item_id)["status"] == "new"
    _o, _i, data = check_with(
        home_dir, community_routes(), now=T0 + timedelta(hours=25))
    item = item_by_id(data, item_id)
    assert item is not None and item["status"] == "reminder"
    assert item_id in data["wake"]


def test_release_facts_dropped_after_400_days(tmp_path):
    home_dir = home(
        tmp_path, enable_ha=False, ha=None,
        also_watch={"esphome": True},
    )
    item_id = "esphome_release:v2026.2.0"
    routes = community_routes(
        esp_rel=[release("v2026.2.0", body="security")])
    check_with(home_dir, routes)
    later = T0 + timedelta(days=398)
    _o, _i, data = check_with(home_dir, routes, now=later)
    assert item_by_id(data, item_id) is None
    assert item_id not in memory_ids(home_dir)


@pytest.mark.parametrize(
    "rows_kwargs,shows,installed",
    [
        # Every row plain, fresh and at or newer: no item.
        ({"esp": "2026.2.0"}, False, None),
        ({"esp": "2026.3.0"}, False, None),
        ({"esp": "2026.2.0", "esp_builder": "2026.2.0"}, False, None),
        # One row behind: shows, lowest plain version named.
        ({"esp": "2026.1.0"}, True, "2026.1.0"),
        (
            {"esp": "2026.3.0", "esp_builder": "2026.1.5"},
            True, "2026.1.5",
        ),
        # One odd row defeats "every row plain": shows, and the
        # lowest plain version is the other row's.
        (
            {"esp": "2026.3.0", "esp_builder": "2026.1.0b1"},
            True, "2026.3.0",
        ),
        # Only an odd row: shows with no plain version to name.
        ({"esp": "2026.1.0b1"}, True, None),
    ],
)
def test_esphome_release_suppression_combinations(
        tmp_path, rows_kwargs, shows, installed):
    home_dir = home(tmp_path, ha=ha_rows_extra(**rows_kwargs))
    routes = community_routes(
        esp_rel=[release("v2026.2.0", body="security")])
    _o, _i, data = check_with(home_dir, routes)
    item = item_by_id(data, "esphome_release:v2026.2.0")
    assert (item is not None) is shows
    if shows:
        assert item["installed_version"] == installed


def test_esphome_release_not_suppressed_by_stale_row(tmp_path):
    home_dir = home(tmp_path, ha=ha_rows_extra(esp="2026.3.0"))
    routes = community_routes(esp_rel=[release(
        "v2026.2.0", body="security",
        published="2026-01-02T00:00:00Z")])
    _o, _i, data = check_with(
        home_dir, routes, now=T0 + timedelta(hours=49))
    item = item_by_id(data, "esphome_release:v2026.2.0")
    assert item is not None
    assert item["installed_version"] == "2026.3.0"


def test_esphome_release_catch_up_closes_and_forgets(tmp_path):
    home_dir = home(tmp_path, ha=ha_rows_extra(esp="2026.1.0"))
    routes = community_routes(
        esp_rel=[release("v2026.2.0", body="security")])
    item_id = "esphome_release:v2026.2.0"
    _o, _i, data = check_with(home_dir, routes)
    assert item_by_id(data, item_id) is not None
    refresh_ha(home_dir, T0 + timedelta(hours=1),
               ha_rows_extra(esp="2026.2.0"))
    _o, _i, data = check_with(
        home_dir, routes, now=T0 + timedelta(hours=1))
    assert item_by_id(data, item_id) is None
    assert item_id not in memory_ids(home_dir)
    refresh_ha(home_dir, T0 + timedelta(hours=2),
               ha_rows_extra(esp="2026.1.0"))
    _o, _i, data = check_with(
        home_dir, routes, now=T0 + timedelta(hours=2))
    item = item_by_id(data, item_id)
    assert item is not None and item["status"] == "new"


def test_esphome_release_recency_boundary(tmp_path):
    home_dir = home(
        tmp_path, enable_ha=False, ha=None,
        also_watch={"esphome": True},
    )
    routes = community_routes(esp_rel=[
        release("v2026.2.0", body="security",
                published="2025-12-02T00:00:00Z"),
        release("v2026.2.1", body="security",
                published="2025-12-01T00:00:00Z"),
        release("v2026.2.2", body="security",
                published="2026-01-03T00:00:00Z"),
    ])
    _o, _i, data = check_with(home_dir, routes)
    assert set(new_items(data)) == {
        "esphome_release:v2026.2.0", "esphome_release:v2026.2.2",
    }


def test_release_notes_never_stored_or_output(tmp_path):
    marker = "PLANTED-SECRET-release-notes-9999"
    home_dir = home(
        tmp_path, enable_ha=False, ha=None,
        also_watch={"esphome": True},
    )
    routes = community_routes(esp_rel=[release(
        "v2026.2.0", body=f"security fix {marker}")])
    _o, _i, data = check_with(home_dir, routes)
    assert item_by_id(data, "esphome_release:v2026.2.0") is not None
    assert marker not in json.dumps(data)
    state_text = (
        home_dir / ".local" / "share" / "housesitter" / "security_watch"
        / "state.json"
    ).read_text(encoding="utf-8")
    assert marker not in state_text


def test_release_ack_suppresses_return_after_leaving_feed(tmp_path):
    home_dir = home(
        tmp_path, enable_ha=False, ha=None,
        also_watch={"esphome": True},
    )
    item_id = "esphome_release:v2026.2.0"
    rel = release("v2026.2.0", body="security")
    check_with(home_dir, community_routes(esp_rel=[rel]))
    do_ack(home_dir, item_id, now=T0 + timedelta(hours=1))
    _o, _i, data = check_with(
        home_dir, community_routes(), now=T0 + timedelta(hours=2))
    assert item_by_id(data, item_id) is None
    _o, _i, data = check_with(
        home_dir, community_routes(esp_rel=[rel]),
        now=T0 + timedelta(hours=3))
    assert item_by_id(data, item_id) is None
    assert item_id not in data["wake"]


# --- Shared 50-item limit, ack rules and expiry (rules 9 and 10) ---------


def test_shared_cap_counts_kev_and_reading_items_oldest_first(
        tmp_path):
    home_dir = home(
        tmp_path, ha=ha_rows_extra(esp="2026.1.0"),
        also_watch={"zwave_js": True},
    )
    kev_entries = [
        kev_entry(f"CVE-2026-{10000 + n}", "Apple",
                  date_added="2025-12-05")
        for n in range(30)
    ]
    zw_releases = [
        release(f"v15.{n}.0", body="security",
                published="2025-12-20T00:00:00Z")
        for n in range(30)
    ]
    routes = community_routes(
        kev_entries=kev_entries,
        zw_rel=zw_releases,
        esp_adv=[esp_advisory()],
    )
    _o, _i, data = check_with(home_dir, routes)
    capped_wake = [
        i for i in data["wake"]
        if i.startswith(("kev:", "zwave_js_release:"))
    ]
    assert len(capped_wake) == 50
    kev_wake = [i for i in capped_wake if i.startswith("kev:")]
    assert len(kev_wake) == 30
    rel_wake = [i for i in capped_wake if i.startswith("zwave_js_release:")]
    assert len(rel_wake) == 20
    # The compared ESPHome advisory is not counted towards the cap.
    esp_id = f"esphome_advisory:{ESP_GHSA}"
    assert esp_id in data["wake"]
    assert item_by_id(data, esp_id)["status"] == "new"
    listed = [
        item for item in data["items"]
        if item["id"].startswith("zwave_js_release:")
        and item["status"] == "listed"
    ]
    assert len(listed) == 10
    # The rest wake on the next check.
    _o, _i, data = check_with(
        home_dir, routes, now=T0 + timedelta(hours=1))
    rel_wake2 = [
        i for i in data["wake"] if i.startswith("zwave_js_release:")
    ]
    assert len(rel_wake2) == 10
    assert all(
        item_by_id(data, i)["status"] == "new" for i in rel_wake2)


def test_ack_with_fixed_version_refused_for_new_ids(tmp_path):
    home_dir = home(
        tmp_path, enable_ha=False, ha=None,
        also_watch={"zwave_js": True},
    )
    item_id = f"zwave_js_advisory:{ZW_GHSA}"
    check_with(home_dir, community_routes(zw_adv=[zw_advisory()]))
    outcome, _i = do_ack(home_dir, item_id, fixed="2026.2.0")
    assert_error(outcome, "bad_params")
    outcome, _i = do_ack(
        home_dir, "zwave_js_release:v9.9.9", fixed="2026.2.0")
    assert_error(outcome, "bad_params")
    outcome, _i = do_ack(home_dir, "zwave_js_release:v9.9.9")
    assert_error(outcome, "not_found")
    outcome, _i = do_ack(home_dir, item_id)
    assert outcome.exit_code == 0, outcome.envelope
    assert outcome.envelope["data"]["relation"] == "unknown"


@pytest.mark.parametrize(
    "also_watch",
    [{"esphome": "yes"}, {"zwave_js": 1}, {"esphome": []}],
)
def test_new_also_watch_bad_types_are_config_invalid(tmp_path, also_watch):
    home_dir = home(tmp_path, ha=ha_rows(), also_watch=also_watch)
    set_routes(community_routes())
    outcome, info = run(home_dir, "housesitter.security_watch.check")
    assert_error(outcome, "config_invalid")
    assert info["requests"] == []


def test_reading_ack_remembered_exactly_400_days(tmp_path):
    home_dir = home(
        tmp_path, enable_ha=False, ha=None,
        also_watch={"zwave_js": True},
    )
    item_id = f"zwave_js_advisory:{ZW_GHSA}"
    check_with(home_dir, community_routes(zw_adv=[zw_advisory()]))
    ack_now = T0 + timedelta(hours=1)
    do_ack(home_dir, item_id, now=ack_now)
    at_400 = ack_now + timedelta(days=400)
    recent = zw_advisory(published=fmt(at_400 - timedelta(days=1)))
    routes = community_routes(zw_adv=[recent])
    _o, _i, data = check_with(home_dir, routes, now=at_400)
    assert item_by_id(data, item_id) is None
    assert item_id in memory_ids(home_dir)
    _o, _i, data = check_with(
        home_dir, routes, now=at_400 + timedelta(seconds=1))
    item = item_by_id(data, item_id)
    assert item is not None and item["status"] == "new"
    assert item_id in data["wake"]


# --- Hostile feeds (brief hostile list) ------------------------------------


@pytest.mark.parametrize(
    "path,body",
    [
        (ESP_ADV, b'{"not": "a list"}'),
        (ESP_REL, b'"a string"'),
        (ZW_ADV, b"42"),
        (ZW_REL, b"null"),
        (ZWUI_ADV, b"Infinity"),
        (ZWUI_REL, b"{broken"),
    ],
)
def test_non_list_bodies_fail_only_that_source(tmp_path, path, body):
    home_dir = home(
        tmp_path, enable_ha=False, ha=None,
        also_watch={"esphome": True, "zwave_js": True},
    )
    routes = community_routes(overrides={path: Canned(
        status=200, body=body)})
    _o, _i, data = check_with(home_dir, routes)
    name = {
        ESP_ADV: "esphome_advisories", ESP_REL: "esphome_releases",
        ZW_ADV: "zwave_js_advisories", ZW_REL: "zwave_js_releases",
        ZWUI_ADV: "zwave_js_ui_advisories",
        ZWUI_REL: "zwave_js_ui_releases",
    }[path]
    row = source_row(data, name)
    assert row["result"] == "failed"
    assert row["error_code"] == "upstream_unexpected"
    others = [n for n in NEW_SOURCES if n != name]
    assert all(source_row(data, n)["result"] == "read" for n in others)


def test_advisory_hostile_records_are_skipped(tmp_path):
    home_dir = reading_home(tmp_path)
    good = esp_advisory()
    huge_range = esp_advisory(
        ghsa="GHSA-7777-dddd-8888", rng="< 2026." + "9" * 5000 + ".0")
    records = [None, 42, "text", huge_range, good]
    bad_ids = [
        esp_advisory(ghsa="GHSA-AAA-BBB"),
        esp_advisory(ghsa="ghsa-ab12-cd34-ef56"),
        esp_advisory(ghsa="GHSA-ab12-cd34-ef56x"),
        esp_advisory(ghsa="GHSA-ab1-cd34-ef56"),
        esp_advisory(ghsa="GHSA-ab12-cd34-ef56/../../x"),
        esp_advisory(ghsa="GHSA-ab12-cd34-ef5\n6"),
        esp_advisory(ghsa="GHSA-ab12-cd34-ef56", published="bad-date"),
        esp_advisory(ghsa="GHSA-9999-eeee-0000", severity="urgent",
                     cve="CVE-2026-1"),
    ]
    _o, _i, data = check_with(home_dir, community_routes(
        esp_adv=records + bad_ids))
    row = source_row(data, "esphome_advisories")
    assert row["result"] == "read"
    assert item_by_id(data, f"esphome_advisory:{ESP_GHSA}") is not None
    odd = item_by_id(data, "esphome_advisory:GHSA-9999-eeee-0000")
    assert odd is not None
    assert odd["severity"] is None
    assert odd["cves"] == [] and odd["known_exploited"] is None
    assert odd["cve_count"] == 0


def test_advisory_all_records_broken_fails_read(tmp_path):
    home_dir = reading_home(tmp_path)
    routes = community_routes(esp_adv=[None, {"ghsa_id": "nope"}])
    _o, _i, data = check_with(home_dir, routes)
    row = source_row(data, "esphome_advisories")
    assert row["result"] == "failed"
    assert row["error_code"] == "upstream_unexpected"
    assert state_doc(home_dir)["saved"]["facts"]["esphome_advisories"] == []


def test_advisory_html_url_to_other_site_becomes_null(tmp_path):
    home_dir = reading_home(tmp_path)
    routes = community_routes(esp_adv=[esp_advisory(
        html_url="https://evil.example/advisories/x")])
    _o, _i, data = check_with(home_dir, routes)
    item = item_by_id(data, f"esphome_advisory:{ESP_GHSA}")
    assert item is not None and item["url"] is None


def test_advisory_title_cleaned_capped_and_surrogates(tmp_path):
    home_dir = reading_home(tmp_path)
    routes = community_routes(esp_adv=[esp_advisory(
        summary="Bad\x00\x1f" + "A" * 10000 + " example")])
    _o, _i, data = check_with(home_dir, routes)
    item = item_by_id(data, f"esphome_advisory:{ESP_GHSA}")
    assert item["title"] == ("Bad " + "A" * 10000)[:160].strip()
    assert "\x00" not in item["title"]

    home2 = reading_home(tmp_path)
    body = (
        b'[{"ghsa_id": "GHSA-1111-aaaa-2222",'
        b' "summary": "Bad \\ud800 name",'
        b' "html_url": "https://github.com/advisories/x",'
        b' "published_at": "2025-12-30T00:00:00Z",'
        b' "severity": "high", "cve_id": null, "withdrawn_at": null,'
        b' "vulnerabilities": []}]'
    )
    routes2 = community_routes(overrides={
        ESP_ADV: Canned(status=200, body=body)})
    _o, _i, data = check_with(home2, routes2)
    item = item_by_id(data, f"esphome_advisory:{ESP_GHSA}")
    assert item is not None and item["title"] == "Bad ? name"


def test_release_hostile_tags_and_numbers(tmp_path):
    home_dir = home(
        tmp_path, enable_ha=False, ha=None,
        also_watch={"esphome": True},
    )
    rels = [
        release("2026." + "9" * 5000 + ".0", body="security"),
        release("٢٠٢٦.٢.٠", body="security"),
        release("2026.2.0", body="security", published="2025-12-29T00:00:00Z"),
        {"tag_name": "v2026.2.1", "name": 1e999, "body": ["security"],
         "draft": False, "prerelease": False,
         "published_at": "2025-12-29T00:00:00Z"},
        release("v2026.2.2", body="security"),
    ]
    _o, _i, data = check_with(
        home_dir, community_routes(esp_rel=rels))
    assert set(new_items(data)) == {
        "esphome_release:2026.2.0", "esphome_release:v2026.2.2",
    }
    assert source_row(data, "esphome_releases")["records_skipped"] == 0


def test_huge_range_text_gives_unknown_compared(tmp_path):
    home_dir = home(tmp_path, ha=ha_rows_extra(esp="2026.1.0"))
    routes = community_routes(esp_adv=[esp_advisory(
        rng="< 2026." + "9" * 5000 + ".0", patched="2026." + "9" * 5000)])
    _o, _i, data = check_with(home_dir, routes)
    item = item_by_id(data, f"esphome_advisory:{ESP_GHSA}")
    assert item is not None and item["relation"] == "unknown"


# --- State validation and old files (rule 11) ------------------------------


@pytest.mark.parametrize(
    "damage",
    [
        ("esphome_releases",
         [{"tag": "vv1.2.3", "version": "1.2.3",
           "published_at": "2025-12-29T00:00:00Z"}]),
        ("esphome_releases",
         [{"tag": "v1.2.3", "version": "1.2.4",
           "published_at": "2025-12-29T00:00:00Z"}]),
        ("esphome_releases",
         [{"tag": "1.2.3?x", "version": "1.2.3",
           "published_at": "2025-12-29T00:00:00Z"}]),
        ("esphome_releases",
         [{"tag": "1.2.3", "version": "1.2.3",
           "published_at": "bad"}]),
        ("esphome_releases",
         [{"tag": "1.2.3", "version": "1.2.3",
           "published_at": "2025-12-29T00:00:00Z", "body": "security"}]),
        ("esphome_releases", [{"tag": 123, "version": "1.2.3",
                                "published_at": "2025-12-29T00:00:00Z"}]),
        ("zwave_js_advisories",
         [{"id": "GHSA-nope", "title": "x", "url": None,
           "published_at": "2025-12-29T00:00:00Z", "severity": None,
           "cve": None, "ranges": []}]),
        ("zwave_js_advisories",
         [{"id": "GHSA-1111-aaaa-2222", "title": "x", "url": None,
           "published_at": "2025-12-29T00:00:00Z", "severity": "urgent",
           "cve": None, "ranges": []}]),
        ("zwave_js_advisories",
         [{"id": "GHSA-1111-aaaa-2222", "title": "x", "url": None,
           "published_at": "2025-12-29T00:00:00Z", "severity": None,
           "cve": None, "ranges": [["< 1.0.0", "1.0.0"]]}]),
        ("esphome_advisories",
         [{"id": "GHSA-1111-aaaa-2222", "title": "x", "url": None,
           "published_at": "2025-12-29T00:00:00Z", "severity": None,
           "cve": "CVE-bad", "ranges": []}]),
        ("esphome_advisories", "not-a-list"),
    ],
)
def test_damaged_new_facts_are_config_invalid(tmp_path, damage):
    key, value = damage
    home_dir = home(
        tmp_path, enable_ha=False, ha=None,
        also_watch={"esphome": True, "zwave_js": True},
    )
    check_with(home_dir)
    doc = state_doc(home_dir)
    doc["saved"]["facts"][key] = value
    write_state(home_dir, doc)
    set_routes(community_routes())
    outcome, _i = run(home_dir, "housesitter.security_watch.check")
    assert_error(outcome, "config_invalid")


def test_damaged_community_watch_memory_is_config_invalid(tmp_path):
    home_dir = home(tmp_path, ha=ha_rows_extra(esp="2026.1.0"))
    check_with(home_dir)
    for damage in (
        {"esphome": "yes", "zwave_js": False},
        {"esphome": True},
        {"esphome": True, "zwave_js": False, "extra": True},
        [],
    ):
        doc = state_doc(home_dir)
        doc["memory"]["community_watch"] = damage
        write_state(home_dir, doc)
        set_routes(community_routes())
        outcome, _i = run(home_dir, "housesitter.security_watch.check")
        assert_error(outcome, "config_invalid")


def test_old_state_without_new_parts_loads_and_ack_stays_quiet(tmp_path):
    home_dir = home(
        tmp_path, enable_ha=False, ha=None,
        also_watch={"zwave_js": True},
    )
    item_id = f"zwave_js_advisory:{ZW_GHSA}"
    check_with(home_dir, community_routes(zw_adv=[zw_advisory()]))
    do_ack(home_dir, item_id, now=T0 + timedelta(hours=1))
    doc = state_doc(home_dir)
    for key in (
        "esphome_advisories", "zwave_js_advisories",
        "zwave_js_ui_advisories", "esphome_releases", "zwave_js_releases",
        "zwave_js_ui_releases",
    ):
        doc["saved"]["facts"].pop(key, None)
    for name in NEW_SOURCES:
        doc["saved"]["sources"].pop(name, None)
    doc["memory"].pop("community_watch", None)
    write_state(home_dir, doc)
    _o, _i, data = check_with(
        home_dir, community_routes(zw_adv=[zw_advisory()]),
        now=T0 + timedelta(hours=2))
    assert item_by_id(data, item_id) is None
    assert item_id not in data["wake"]


def test_state_shape_version_1_with_new_keys(tmp_path):
    home_dir = home(
        tmp_path, enable_ha=False, ha=None,
        also_watch={"esphome": True, "zwave_js": True},
    )
    check_with(home_dir)
    doc = state_doc(home_dir)
    assert doc["version"] == 1
    assert set(doc["saved"]["facts"]) == {
        "blog", "advisories", "kev", "cves", "pending", "ha_stable",
        "esphome_advisories", "zwave_js_advisories",
        "zwave_js_ui_advisories", "esphome_releases", "zwave_js_releases",
        "zwave_js_ui_releases",
    }
    assert doc["memory"]["community_watch"] == {
        "esphome": True, "zwave_js": True}


# --- get on new and old saved checks (rule 11) -----------------------------


def test_get_returns_new_items_whole_and_paged(tmp_path):
    home_dir = home(
        tmp_path, ha=ha_rows_extra(esp="2026.1.0", zw="1.13.1"))
    routes = community_routes(
        esp_adv=[esp_advisory()],
        zw_rel=[release("v15.0.0", body="security")],
    )
    outcome, _i, _data = check_with(home_dir, routes)
    saved_id = outcome.envelope["saved"]
    got, _i = run(
        home_dir, "housesitter.security_watch.get", {"id": saved_id})
    data = data_of(got)
    assert f"esphome_advisory:{ESP_GHSA}" in new_items(data)
    assert "zwave_js_release:v15.0.0" in new_items(data)
    assert source_row(data, "esphome_advisories")["result"] == "read"
    paged, _i = run(
        home_dir, "housesitter.security_watch.get",
        {"id": saved_id, "section": "items", "offset": 0})
    assert item_by_id(data_of(paged), f"esphome_advisory:{ESP_GHSA}")


def test_get_old_saved_check_without_exploited_only(tmp_path):
    home_dir = home(tmp_path, ha=ha_rows_extra(esp="2026.1.0"))
    routes = community_routes(esp_adv=[esp_advisory()])
    outcome, _i, _data = check_with(home_dir, routes)
    saved_id = outcome.envelope["saved"]
    folder = (
        home_dir / ".local" / "share" / "housesitter" / "security_watch"
    )
    saved_path = folder / f"{saved_id}.json"
    doc = json.loads(saved_path.read_text(encoding="utf-8"))
    doc["data"].pop("exploited_only", None)
    saved_path.write_text(json.dumps(doc), encoding="utf-8")
    got, _i = run(
        home_dir, "housesitter.security_watch.get", {"id": saved_id})
    data = data_of(got)
    assert data["exploited_only"] == []
    assert item_by_id(data, f"esphome_advisory:{ESP_GHSA}") is not None


def test_fixture_feeds_produce_items(tmp_path):
    home_dir = home(
        tmp_path, ha=ha_rows_extra(esp="2026.1.0", zw="1.13.1"))
    routes = community_routes(
        esp_adv=fixture_json("esphome_advisories_typical.json"),
        esp_rel=fixture_json("esphome_releases_typical.json"),
        zw_adv=fixture_json("zwave_js_advisories_typical.json"),
        zw_rel=fixture_json("zwave_js_releases_typical.json"),
        zwui_adv=fixture_json("zwave_js_ui_advisories_typical.json"),
        zwui_rel=fixture_json("zwave_js_ui_releases_typical.json"),
    )
    _o, _i, data = check_with(home_dir, routes)
    assert set(new_items(data)) == {
        "esphome_advisory:GHSA-1111-aaaa-2222",
        "esphome_release:v2026.2.0",
        "zwave_js_advisory:GHSA-3333-bbbb-4444",
        "zwave_js_release:v15.0.0",
        "zwave_js_ui_advisory:GHSA-3333-bbbb-4444",
        "zwave_js_ui_release:11.0.0",
    }


# --- Old advisories, wrong types and rows that go away -------------------


def test_esphome_advisory_over_400_days_old_is_still_compared(tmp_path):
    home_dir = home(tmp_path, ha=ha_rows_extra(esp="2024.1.0"))
    routes = community_routes(esp_adv=[
        esp_advisory(published="2023-01-01T00:00:00Z")])
    data = check_with(home_dir, routes)[2]
    item_id = f"esphome_advisory:{ESP_GHSA}"
    assert item_by_id(data, item_id)["relation"] == "affected"
    assert item_id in data["wake"]


@pytest.mark.parametrize("change", [
    {"tag_name": 5}, {"tag_name": None}, {"draft": None},
    {"draft": "no"}, {"prerelease": None}, {"prerelease": 0},
])
def test_release_with_a_wrong_typed_field_is_skipped(tmp_path, change):
    home_dir = home(tmp_path, also_watch={"zwave_js": True})
    bad = release("v1.0.0", body="security")
    bad.update(change)
    routes = community_routes(zw_rel=[bad, release("v1.0.1", body="security")])
    data = check_with(home_dir, routes)[2]
    assert source_row(data, "zwave_js_releases")["records_skipped"] == 1
    assert "zwave_js_release:v1.0.0" not in data["wake"]
    assert "zwave_js_release:v1.0.1" in data["wake"]


def test_unacknowledged_esphome_flaw_becomes_reading_when_row_goes(tmp_path):
    home_dir = home(
        tmp_path, ha=ha_rows_extra(esp="2026.1.0"),
        also_watch={"esphome": True})
    routes = community_routes(esp_adv=[esp_advisory()])
    item_id = f"esphome_advisory:{ESP_GHSA}"
    assert item_id in check_with(home_dir, routes)[2]["wake"]
    refresh_ha(home_dir, T0 + timedelta(hours=1), ha_rows_extra())
    data = check_with(home_dir, routes, now=T0 + timedelta(hours=25))[2]
    item = item_by_id(data, item_id)
    assert (item["needs_reading"], item["relation"]) == (True, "unknown")
    assert item["installed_version"] is None
    assert item_id in data["wake"]


def test_never_woken_esphome_flaw_wakes_when_row_goes(tmp_path):
    home_dir = home(
        tmp_path, ha=ha_rows_extra(esp="odd"), also_watch={"esphome": True})
    routes = community_routes(esp_adv=[esp_advisory()])
    item_id = f"esphome_advisory:{ESP_GHSA}"
    assert item_id not in check_with(home_dir, routes)[2]["wake"]
    refresh_ha(home_dir, T0 + timedelta(hours=1), ha_rows_extra())
    data = check_with(home_dir, routes, now=T0 + timedelta(hours=2))[2]
    assert item_by_id(data, item_id)["status"] == "new"
    assert item_id in data["wake"]


def test_zwave_items_keep_reminding_past_day_30(tmp_path):
    home_dir = home(tmp_path, also_watch={"zwave_js": True})
    routes = community_routes(
        zw_adv=[zw_advisory()], zw_rel=[release("v1.0.1", body="security")])
    ids = {f"zwave_js_advisory:{ZW_GHSA}", "zwave_js_release:v1.0.1"}
    assert ids <= set(check_with(home_dir, routes)[2]["wake"])
    data = check_with(home_dir, routes, now=T0 + timedelta(days=40))[2]
    assert ids <= set(data["wake"])
    assert {item_by_id(data, i)["status"] for i in ids} == {"reminder"}


def test_new_sources_at_their_limits_leave_room_in_the_state_file(tmp_path):
    home_dir = home(
        tmp_path, also_watch={"esphome": True, "zwave_js": True})
    day = T0.strftime("%Y-%m-%d")

    def releases(repo):
        return [
            release(f"v{repo}.{i}.0", body="security", published=fmt(
                T0 - timedelta(minutes=i)))
            for i in range(1500)
        ]

    def advisories(count):
        return [
            esp_advisory(ghsa=f"GHSA-aaaa-bbbb-{i:04d}", summary="x" * 160)
            for i in range(count)
        ]

    routes = community_routes(
        esp_adv=advisories(100), zw_adv=advisories(100),
        zwui_adv=advisories(100), esp_rel=releases(1), zw_rel=releases(2),
        zwui_rel=releases(3), kev_entries=[
            kev_entry(f"CVE-2026-{i:05d}", "Apple", date_added=day)
            for i in range(10000, 11500)
        ])
    data = check_with(home_dir, routes)[2]
    assert "failed" not in {row["result"] for row in data["sources"]}
    doc = state_doc(home_dir)
    facts = doc["saved"]["facts"]
    assert [r["tag"] for r in facts["zwave_js_releases"]] == [
        f"v2.{i}.0" for i in range(200)]
    assert len(facts["kev"]["vendors"]) == 500
    assert len(json.dumps(doc)) < 1_000_000
    # The next check can still read and save it.
    assert check_with(
        home_dir, routes, now=T0 + timedelta(hours=1))[2]["wake"]


def test_more_advisories_than_requested_is_a_failed_read(tmp_path):
    home_dir = home(tmp_path, also_watch={"zwave_js": True})
    routes = community_routes(zw_adv=[
        zw_advisory(ghsa=f"GHSA-aaaa-bbbb-{i:04d}") for i in range(101)])
    data = check_with(home_dir, routes)[2]
    assert source_row(data, "zwave_js_advisories")["result"] == "failed"
