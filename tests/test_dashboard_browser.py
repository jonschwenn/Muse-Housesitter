"""Browser checks for the dashboard change view and Muse note."""

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
FIXTURES = ROOT / "tests" / "fixtures" / "dashboard"


@pytest.fixture(scope="module")
def browser():
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as driver:
        if not Path(driver.chromium.executable_path).exists():
            pytest.skip("Playwright Chromium is not installed")
        browser = driver.chromium.launch()
        try:
            yield browser
        finally:
            browser.close()


@pytest.fixture
def dashboard(browser):
    page = browser.new_page()
    data = json.loads((FIXTURES / "typical.json").read_text(encoding="utf-8"))

    def reply(route):
        name = route.request.url.rsplit("/", 1)[-1]
        if name == "dashboard":
            route.fulfill(json=data)
        elif name in {"index.html", "dashboard.css", "dashboard.js", "format.js"}:
            route.fulfill(path=WEB / name)
        else:
            route.abort()

    page.route("**/*", reply)
    yield page, data
    page.close()


def open_dashboard(page):
    page.goto("http://dashboard.invalid/index.html")
    page.get_by_role("heading", name="What changed").wait_for()


def test_note_text_and_snapshot_attribution(dashboard):
    page, data = dashboard
    note = data["muse_note"]
    note["text"] = "<img>\n" + "a" * 1993 + "🙂"
    for latest_id, older in (
        (None, False),
        (data["unifi_wifi"]["latest"]["id"], False),
        (data["unifi_wifi"]["previous"]["id"], True),
    ):
        note["about"]["latest_id"] = latest_id
        open_dashboard(page)
        body = page.locator(".note p")
        assert body.text_content() == note["text"]
        assert body.evaluate("(p) => getComputedStyle(p).whiteSpace") == "pre-wrap"
        assert page.locator(".note img").count() == 0
        assert ("about older data" in page.locator(".note").text_content()) == older


def test_band_changes_and_client_disclosure(dashboard):
    page, data = dashboard
    wifi = data["unifi_wifi"]
    old_living = next(ap for ap in wifi["previous"]["aps"] if ap["name"] == "Living Room")
    new_living = next(ap for ap in wifi["latest"]["aps"] if ap["id"] == old_living["id"])
    old_living["bands"] = [b for b in old_living["bands"] if b["band"] != "6GHz"]
    new_living["bands"] = [b for b in new_living["bands"] if b["band"] != "2.4GHz"]
    new_living["name"] = "<img src=x onerror=alert(1)>"
    living_client = next(c for c in wifi["latest"]["clients"] if c["ap_id"] == new_living["id"])
    living_client["signal_dbm"] = -80
    old_client = next(c for c in wifi["previous"]["clients"] if c["id"] == living_client["id"])
    old_client["signal_dbm"] = -81
    open_dashboard(page)
    changes = page.locator("section.panel").filter(
        has=page.get_by_role("heading", name="What changed", exact=True)
    )
    assert changes.get_by_text("Gone band", exact=True).count() == 1
    assert changes.get_by_text("New band", exact=True).count() == 1
    assert changes.get_by_text("149 → 157", exact=True).count() == 1
    # Garage (AP 3): 1,209,600 + 3 x 3,600 before, 3,600 after; two band rows.
    assert changes.get_by_text("AP uptime 1220400 s → 3600 s", exact=True).count() == 2
    assert changes.get_by_text("−74.5 dBm → −75 dBm, now weak", exact=True).count() == 1
    assert changes.get_by_text(living_client["name"], exact=True).count() == 0
    stayed = changes.locator("section").filter(
        has=page.get_by_role("heading", name="What stayed", exact=True)
    )
    assert new_living["name"] in stayed.text_content()
    assert changes.locator("img").count() == 0
    changes.locator("details summary").first.click()
    changes.locator("details[open] article").first.wait_for()


def test_identifiers_off_only_shows_overall(dashboard):
    page, data = dashboard
    for key in ("previous", "latest"):
        snapshot = data["unifi_wifi"][key]
        for ap in snapshot["aps"]:
            ap["id"] = None
        for client in snapshot["clients"]:
            client.update(id=None, ap_id=None, ip=None)
    open_dashboard(page)
    assert page.get_by_text("Matching is off because identifiers are hidden.").is_visible()
    assert page.get_by_role("heading", name="Overall", exact=True).is_visible()
    assert page.get_by_role("heading", name="APs by band", exact=True).count() == 0
    assert page.get_by_role("heading", name="What stayed", exact=True).count() == 0


def test_uptime_growth_alone_does_not_expand_a_row(dashboard):
    page, _ = dashboard
    open_dashboard(page)
    changes = page.locator("section.panel").filter(
        has=page.get_by_role("heading", name="What changed", exact=True)
    )
    # Living Room (AP 1) 6 GHz: same radio and same one client in both
    # snapshots. Uptime 1,209,600 + 3,600 grows by 21 hours (75,600 s),
    # and the row still collapses to one line.
    assert changes.get_by_text(
        "Living Room · 6 GHz · No band changes · 1 client", exact=True
    ).count() == 1
    assert changes.get_by_text(
        "AP uptime 1213200 s → 1288800 s", exact=True
    ).count() == 3
