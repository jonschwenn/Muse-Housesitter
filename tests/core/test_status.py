"""Pin the read-only transparency pages (docs/TRANSPARENCY.md).

Snapshots are REAL saved results produced through the real runner
against a loopback fixture server (``tests/seed.py``); run histories
are then rewritten with fixed timestamps so every age and state is
deterministic. All data is invented.
"""

from __future__ import annotations

import contextlib
import io
import json
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import seed
from housesitter import __version__, sdk
from housesitter.core import activity, runner, status
from housesitter.core.config import ConfigError, load_config
from housesitter.core.envelope import ERROR_CODES
from housesitter.core.registry import Registry
from housesitter.core.serve import (
    create_server,
    load_static_files,
    web_dir,
)
from housesitter.core.store import StoreError, data_root
from housesitter.modules.unifi_wifi import UniFiWifi

START = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)
NOW = datetime(2026, 12, 21, 15, 5, 0, tzinfo=timezone.utc)
TITLE = "UniFi WiFi radio metrics"

STATUS_CSP = (
    "default-src 'none'; style-src 'self'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'none'"
)


class Hostile(sdk.Module):
    id = "hostile_mod"
    title = "</title><script>alert(1)</script>\x00\x01\udc00"
    # The registry pins versions to digits and dots, so only the title
    # can carry hostile text.
    version = "0.1.0"
    config = {
        "base_url": sdk.Setting(
            type="string", default="https://evil<script>.example/"
        ),
        "site": sdk.Setting(type="string", default='a"><b>&c'),
    }
    http_allow = (
        sdk.Allow("GET", "/x\"><script>alert(1)</script>"),
        sdk.Allow("POST", "/api/auth/login"),
    )
    commands = (
        sdk.Command(
            name="snapshot",
            handler="snapshot",
            description="Collect a reading.",
            collects=True,
        ),
    )

    def snapshot(self, ctx, params):
        return sdk.Result(data={})


class Big(sdk.Module):
    id = "big"
    title = "T" * 50_000
    version = "1.0.0"
    commands = (
        sdk.Command(
            name="snapshot",
            handler="snapshot",
            description="Collect a reading.",
            collects=True,
        ),
    )

    def snapshot(self, ctx, params):
        return sdk.Result(data={})


class CfMod(sdk.Module):
    id = "cf_mod"
    title = "Cf Mod"
    version = "0.1.0"
    commands = (
        sdk.Command(
            name="snapshot",
            handler="snapshot",
            description="Collect a reading.",
            fields=(sdk.Field("data.note", "string"),),
            collects=True,
        ),
        sdk.Command(
            name="get",
            handler="get",
            description="Read a saved reading.",
            required={"id": sdk.Param("string", "Saved id.")},
            fields=(sdk.Field("data.note", "string"),),
        ),
    )

    def snapshot(self, ctx, params):
        return sdk.Result(
            data={"note": "Room \u202esneaky"}, save="snapshot"
        )

    def get(self, ctx, params):
        try:
            obj = ctx.store.load(params["id"])
        except Exception as exc:
            code = getattr(exc, "code", "not_found")
            raise sdk.CommandError(
                code, "Cannot load that saved reading."
            ) from None
        try:
            collected = datetime.strptime(
                obj["collected_at"], "%Y-%m-%dT%H:%M:%SZ"
            ).replace(tzinfo=timezone.utc)
        except (KeyError, TypeError, ValueError):
            raise sdk.CommandError(
                "upstream_unexpected", "Cannot load that saved reading."
            ) from None
        return sdk.Result(
            data=obj["data"],
            source=obj["source"],
            label=obj["label"],
            collected_at=collected,
            warnings=obj["warnings"],
        )


def _patch_config(home, *, stale_after_hours="default", extra=None,
                  unifi=None, house_label="default"):
    """Adjust the seeded config: dashboard section, extra modules, or
    unifi overrides such as a portless base URL."""
    path = Path(home) / ".config" / "housesitter" / "config.json"
    obj = json.loads(path.read_text())
    if stale_after_hours != "default":
        obj.setdefault("housesitter", {}).setdefault("dashboard", {})[
            "stale_after_hours"
        ] = stale_after_hours
    if house_label != "default":
        obj.setdefault("housesitter", {}).setdefault("dashboard", {})[
            "house_label"
        ] = house_label
    if unifi is not None:
        obj["modules"]["unifi_wifi"].update(unifi)
    if extra:
        for module_id, section in extra.items():
            obj["modules"].setdefault(module_id, {}).update(section)
    path.write_text(json.dumps(obj))


def _seed(home, registry=None, count=2, stale_after_hours="default",
          identifiers="full", extra=None, routes_kind="typical"):
    """Seeded snapshots; returns (home, saved ids, registry)."""
    home = Path(home)
    if registry is None:
        registry = Registry.from_classes([UniFiWifi])
    dashboard = (
        None
        if stale_after_hours == "default"
        else {"stale_after_hours": stale_after_hours}
    )
    ids = seed.seed_snapshots(
        home, count=count, start=START, identifiers=identifiers,
        dashboard=dashboard, routes_kind=routes_kind,
    )
    if extra:
        _patch_config(home, extra=extra)
    return home, ids, registry


def _configure(home, registry=None, **patch_kwargs):
    """A valid config plus secret with no snapshots."""
    home = Path(home)
    if registry is None:
        registry = Registry.from_classes([UniFiWifi])
    seed.write_test_config(home)
    _patch_config(home, **patch_kwargs)
    return home, registry


def _module_dir(home, module_id="unifi_wifi"):
    return data_root({"HOME": str(home)}) / module_id


def _rewrite_history(home, runs, module_id="unifi_wifi"):
    """Replace one module's history with fixed entries.

    Each run is ``(kind, started, finished, saved, extra)`` where kind
    is "ok", an error code, or None for an unfinished start.
    """
    directory = _module_dir(home, module_id)
    path = directory / "activity.json"
    if path.exists():
        path.unlink()
    for index, (kind, started, finished, saved, extra) in enumerate(runs):
        run_id = f"{index:08x}"
        assert activity.record_start(
            directory,
            run_id=run_id,
            command=f"housesitter.{module_id}.snapshot",
            started_at=started,
            timeout_ms=extra.get("timeout_ms", 60_000),
        )
        if kind is None:
            continue
        if kind == "ok":
            assert activity.record_finish(
                directory,
                run_id=run_id,
                finished_at=finished,
                outcome="ok",
                saved=saved,
                returned_bytes=extra.get("returned_bytes", 1024),
                truncated=extra.get("truncated", False),
            )
        else:
            assert activity.record_finish(
                directory,
                run_id=run_id,
                finished_at=finished,
                outcome="error",
                error_code=kind,
            )


@contextlib.contextmanager
def _live(home, registry, now=NOW):
    env = {"HOME": str(home)}
    server = create_server(
        "127.0.0.1",
        0,
        registry=registry,
        config_loader=lambda: load_config(registry, env=env),
        env=env,
        static_files=load_static_files(web_dir()),
        now=now,
    )
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05},
        daemon=True,
    )
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)


def _fetch(url, path, method="GET", host=None):
    headers = {} if host is None else {"Host": host}
    request = urllib.request.Request(
        url + path, method=method, headers=headers
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return (
                response.status,
                dict(response.headers),
                response.read(),
            )
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def _check_headers(headers):
    assert headers["Cache-Control"] == "no-store"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Referrer-Policy"] == "no-referrer"
    assert headers["Content-Security-Policy"] == STATUS_CSP


class TestOverview:
    def test_renders_all_sections(self, tmp_path):
        home, ids, registry = _seed(tmp_path / "home")
        _rewrite_history(
            home,
            [
                ("ok", START, START + timedelta(seconds=2), ids[0], {}),
                ("ok", START + timedelta(minutes=1),
                 START + timedelta(minutes=1, seconds=2), ids[1], {}),
            ],
        )
        with _live(home, registry) as url:
            code, headers, body = _fetch(url, "/status")
        assert code == 200
        assert headers["Content-Type"] == "text/html; charset=utf-8"
        _check_headers(headers)
        text = body.decode("utf-8")
        assert "<title>Housesitter status</title>" in text
        assert "<h1>Housesitter status</h1>" in text
        assert "Built 21 Dec 2026 at 15:05 UTC" in text
        assert 'http-equiv="refresh" content="60"' in text
        assert 'href="/status.css"' in text
        assert "<h2>Current problems</h2>" in text
        assert "<h2>Systems</h2>" in text
        assert "<h2>Recent runs</h2>" in text
        assert "<h2>Doctor checks</h2>" in text
        assert "<h2>Last success</h2>" in text
        assert "No problems found in the checks this page makes." in text

    def test_systems_section(self, tmp_path):
        home, _ids, registry = _seed(tmp_path / "home")
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        text = body.decode("utf-8")
        assert f"{TITLE} 0.1.0" in text
        assert "192.0.2.1 port " in text
        assert "sign-in" in text
        assert "sign-out" in text
        assert "read (doctor --check only)" in text
        assert "configured site" in text
        assert "Housesitter refuses any other request." in text
        assert (
            "Reads and sign-in/sign-out are the only permitted actions."
            in text
        )
        assert "refused by the HTTP client&#x27;s path checks" in text
        assert "cannot verify the upstream account" in text
        assert "housesitter doctor --check" in text
        # Module-neutral: Home Assistant's doctor check cannot verify a
        # View Only role, so the page must not promise one.
        assert "reports what it can check about the account" in text
        assert "View Only" not in text

    def test_default_port_443_when_omitted(self, tmp_path):
        home, registry = _configure(
            tmp_path / "home",
            unifi={"base_url": "https://192.0.2.1"},
        )
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        assert "192.0.2.1 port 443" in body.decode("utf-8")

    def test_recent_runs_newest_first(self, tmp_path):
        home, ids, registry = _seed(tmp_path / "home")
        _rewrite_history(
            home,
            [
                ("ok", START, START + timedelta(seconds=2), ids[0],
                 {"returned_bytes": 49_152, "truncated": True}),
                ("ok", START + timedelta(minutes=1),
                 START + timedelta(minutes=1, seconds=2), ids[1], {}),
            ],
        )
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        text = body.decode("utf-8")
        first = text.find(ids[1])
        second = text.find(ids[0])
        assert 0 < first < second
        assert "housesitter.unifi_wifi.snapshot" in text
        assert "49,152 bytes, first part returned" in text
        assert "1,024 bytes, No follow-up page." in text
        assert f'href="/status/unifi_wifi/{ids[0]}"' in text
        assert "does not establish that the envelope contained" in text

    def test_last_success_cells(self, tmp_path):
        home, ids, registry = _seed(tmp_path / "home")
        _rewrite_history(
            home,
            [
                ("ok", START, START + timedelta(seconds=2), ids[0], {}),
                ("bad_params", START + timedelta(hours=1),
                 START + timedelta(hours=1, seconds=1), None, {}),
            ],
        )
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        text = body.decode("utf-8")
        assert "2026-12-21 13:00:00 UTC, 2 hours 5 minutes ago" in text
        assert "2026-12-21 12:00:02 UTC, 3 hours 4 minutes ago" in text

    def test_query_string_ignored(self, tmp_path):
        home, _ids, registry = _seed(tmp_path / "home")
        with _live(home, registry) as url:
            code, _headers, body = _fetch(url, "/status?x=1&y=2")
        assert code == 200
        assert b"Housesitter status" in body


class TestHouseLabel:
    def test_unset_label_shows_plain_heading(self, tmp_path):
        home, _ids, registry = _seed(tmp_path / "home")
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/")
        text = body.decode("utf-8")
        assert "<h1>Housesitter status</h1>" in text
        assert "<title>Housesitter status</title>" in text

    def test_set_label_shows_in_heading_and_title(self, tmp_path):
        home = tmp_path / "home"
        _home, _ids, registry = _seed(home)
        _patch_config(home, house_label="Example house")
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/")
        text = body.decode("utf-8")
        assert "<h1>Housesitter status: Example house</h1>" in text
        assert "<title>Housesitter status: Example house</title>" in text

    def test_hostile_label_is_escaped(self, tmp_path):
        home = tmp_path / "home"
        _home, _ids, registry = _seed(home)
        _patch_config(
            home, house_label="<script>alert(1)</script>\x00\x01 House"
        )
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/")
        text = body.decode("utf-8")
        assert "<script>" not in text
        assert "\x00" not in text and "\x01" not in text
        assert (
            "<h1>Housesitter status: "
            "&lt;script&gt;alert(1)&lt;/script&gt; House</h1>"
        ) in text

    def test_blank_label_reads_as_unset(self, tmp_path):
        home = tmp_path / "home"
        _home, _ids, registry = _seed(home)
        _patch_config(home, house_label="  \x00  ")
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/")
        assert "<h1>Housesitter status</h1>" in body.decode("utf-8")

    def test_label_is_read_per_request(self, tmp_path):
        home = tmp_path / "home"
        _home, _ids, registry = _seed(home)
        with _live(home, registry) as url:
            _code, _headers, first = _fetch(url, "/")
            assert "<h1>Housesitter status</h1>" in first.decode("utf-8")
            _patch_config(home, house_label="Example house")
            _code, _headers, second = _fetch(url, "/")
            assert "Example house" in second.decode("utf-8")

    def test_over_long_label_is_rejected_by_config(self, tmp_path):
        home = tmp_path / "home"
        _home, _ids, registry = _seed(home)
        # Patched after startup: an invalid config at startup keeps the
        # server from starting at all, so there would be no page to load.
        with _live(home, registry) as url:
            _patch_config(home, house_label="x" * 65)
            code, _headers, body = _fetch(url, "/")
        # The page shows the config problem, not the label.
        assert code == 200
        assert "x" * 65 not in body.decode("utf-8")
        assert "Current configuration could not be loaded." in body.decode(
            "utf-8"
        )


class TestProblems:
    def test_failure_after_success(self, tmp_path):
        home, ids, registry = _seed(tmp_path / "home")
        _rewrite_history(
            home,
            [
                ("ok", START, START + timedelta(seconds=2), ids[0], {}),
                ("upstream_auth", START + timedelta(hours=1),
                 START + timedelta(hours=1, seconds=1), None, {}),
            ],
        )
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        text = body.decode("utf-8")
        assert (
            f"{TITLE}: The last finished collection failed. "
            "<code>(upstream_auth)</code>" in text
        )
        assert "Failed (upstream_auth)" in text
        assert "The controller refused the login." in text

    def test_failure_finishing_after_newer_success(self, tmp_path):
        # Overlapping runs: A starts 14:00:00, B starts 14:00:05, B
        # succeeds 14:00:07, A fails 14:00:50. File order [A, B] says B
        # is newest, but A finished later: the failure line shows with
        # A's code.
        home, ids, registry = _seed(tmp_path / "home")
        base = datetime(2026, 12, 21, 14, 0, 0, tzinfo=timezone.utc)
        _rewrite_history(
            home,
            [
                ("upstream_auth", base, base + timedelta(seconds=50),
                 None, {}),
                ("ok", base + timedelta(seconds=5),
                 base + timedelta(seconds=7), ids[1], {}),
            ],
        )
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        text = body.decode("utf-8")
        assert (
            f"{TITLE}: The last finished collection failed. "
            "<code>(upstream_auth)</code>" in text
        )

    def test_failure_before_later_success_shows_no_problem(
        self, tmp_path
    ):
        # Sequential mirror: the failure finished before the later
        # success in both orders, so no failure line shows.
        home, ids, registry = _seed(tmp_path / "home")
        base = datetime(2026, 12, 21, 14, 0, 0, tzinfo=timezone.utc)
        _rewrite_history(
            home,
            [
                ("upstream_auth", base, base + timedelta(seconds=2),
                 None, {}),
                ("ok", base + timedelta(minutes=10),
                 base + timedelta(minutes=10, seconds=2), ids[1], {}),
            ],
        )
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        text = body.decode("utf-8")
        assert "The last finished collection failed." not in text
        assert "No problems found in the checks this page makes." in text

    def test_overlapping_failure_first_shows_no_problem(
        self, tmp_path
    ):
        # Overlapping mirror: A starts first, B starts, A fails, then B
        # succeeds. The success is later by position and by finished_at.
        home, ids, registry = _seed(tmp_path / "home")
        base = datetime(2026, 12, 21, 14, 0, 0, tzinfo=timezone.utc)
        _rewrite_history(
            home,
            [
                ("upstream_auth", base, base + timedelta(seconds=7),
                 None, {}),
                ("ok", base + timedelta(seconds=5),
                 base + timedelta(seconds=50), ids[1], {}),
            ],
        )
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        text = body.decode("utf-8")
        assert "The last finished collection failed." not in text
        assert "No problems found in the checks this page makes." in text

    def test_clock_backwards_failure_still_shows(self, tmp_path):
        # A fails at 14:00:50, the clock jumps back two hours, then B
        # succeeds at "12:01:05". B is newer in the file but older by
        # finished_at: the failure line still shows with A's code.
        home, ids, registry = _seed(tmp_path / "home")
        fail_at = datetime(2026, 12, 21, 14, 0, 50, tzinfo=timezone.utc)
        back = datetime(2026, 12, 21, 12, 1, 0, tzinfo=timezone.utc)
        _rewrite_history(
            home,
            [
                ("upstream_auth",
                 datetime(2026, 12, 21, 14, 0, 0, tzinfo=timezone.utc),
                 fail_at, None, {}),
                ("ok", back, back + timedelta(seconds=5), ids[1], {}),
            ],
        )
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        text = body.decode("utf-8")
        assert (
            f"{TITLE}: The last finished collection failed. "
            "<code>(upstream_auth)</code>" in text
        )

    def test_overdue_unfinished(self, tmp_path):
        home, ids, registry = _seed(tmp_path / "home")
        _rewrite_history(
            home,
            [
                ("ok", START, START + timedelta(seconds=2), ids[0], {}),
                (None, START + timedelta(minutes=1), None, None, {}),
            ],
        )
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        text = body.decode("utf-8")
        assert "The last collection did not finish." in text
        assert "<code>(run_unfinished)</code>" in text
        assert "Did not finish" in text

    def test_future_start(self, tmp_path):
        home, ids, registry = _seed(tmp_path / "home")
        future = NOW + timedelta(hours=1)
        _rewrite_history(
            home,
            [
                ("ok", START, START + timedelta(seconds=2), ids[0], {}),
                (None, future, None, None, {}),
            ],
        )
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        text = body.decode("utf-8")
        assert "The last collection did not finish." in text
        assert "in the future" in text

    def test_running_shows_newest_finished(self, tmp_path):
        home, ids, registry = _seed(tmp_path / "home")
        _rewrite_history(
            home,
            [
                ("ok", START, START + timedelta(seconds=2), ids[0], {}),
                (None, NOW - timedelta(seconds=5), None, None, {}),
            ],
        )
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        text = body.decode("utf-8")
        assert "run_unfinished" not in text
        assert "Running" in text
        assert "Newest finished:" in text
        assert "2026-12-21 12:00:02 UTC" in text

    def test_saved_unreadable(self, tmp_path):
        home, _ids, registry = _seed(tmp_path / "home")
        newest = status._saved_ids(_module_dir(home))[0]
        (_module_dir(home) / (newest + ".json")).write_bytes(b"{corrupt")
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        text = body.decode("utf-8")
        assert "Saved results could not be read." in text
        assert "<code>(saved_unreadable)</code>" in text

    def test_old_unreferenced_corrupt_save_ignored(self, tmp_path):
        # The overview only reads the newest save plus saves the
        # history references: a corrupt old save nobody references
        # raises no problem line.
        home, _ids, registry = _seed(tmp_path / "home")
        bad = _module_dir(home) / "snapshot_20200101T000000Z_ffff.json"
        bad.write_bytes(b"{corrupt")
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        text = body.decode("utf-8")
        assert "Saved results could not be read." not in text
        assert "saved_unreadable" not in text

    def test_referenced_unreadable_save_fires(self, tmp_path):
        # A corrupt save the history references (even when it is not
        # the newest) still raises the problem line.
        home, ids, registry = _seed(tmp_path / "home")
        _rewrite_history(
            home,
            [
                ("ok", START, START + timedelta(seconds=2), ids[0], {}),
                ("ok", START + timedelta(minutes=1),
                 START + timedelta(minutes=1, seconds=2), ids[1], {}),
            ],
        )
        newest = status._saved_ids(_module_dir(home))[0]
        older = ids[1] if ids[0] == newest else ids[0]
        (_module_dir(home) / (older + ".json")).write_bytes(b"{corrupt")
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        text = body.decode("utf-8")
        assert "Saved results could not be read." in text
        assert "<code>(saved_unreadable)</code>" in text

    def test_overview_parses_only_newest_and_referenced(
        self, tmp_path, monkeypatch
    ):
        # 500 saved files, two referenced by history: the overview
        # runs get on at most the newest plus the referenced files,
        # never on every file.
        home, ids, registry = _seed(tmp_path / "home")
        module_dir = _module_dir(home)
        payload = (module_dir / (ids[1] + ".json")).read_bytes()
        for index in range(498):
            name = (
                f"snapshot_20261201T{index // 60:02d}"
                f"{index % 60:02d}00Z_{index:04x}.json"
            )
            (module_dir / name).write_bytes(payload)
        assert len(list(module_dir.glob("snapshot_*.json"))) == 500
        _rewrite_history(
            home,
            [
                ("ok", START, START + timedelta(seconds=2), ids[0], {}),
                ("ok", START + timedelta(minutes=1),
                 START + timedelta(minutes=1, seconds=2), ids[1], {}),
            ],
        )
        real_get = UniFiWifi.get
        calls = []

        def counting_get(self, ctx, params):
            calls.append(params.get("id"))
            return real_get(self, ctx, params)

        monkeypatch.setattr(UniFiWifi, "get", counting_get)
        with _live(home, registry) as url:
            code, _headers, _body = _fetch(url, "/status")
        assert code == 200
        assert len(calls) <= 1 + 2

    def test_history_unreadable(self, tmp_path):
        home, _ids, registry = _seed(tmp_path / "home")
        (_module_dir(home) / "activity.json").write_bytes(b"{corrupt")
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        text = body.decode("utf-8")
        assert "Run history could not be read." in text
        assert "<code>(history_unreadable)</code>" in text
        # No stale verdict off an unreadable history.
        assert "collection_stale" not in text

    def test_stale(self, tmp_path):
        home = tmp_path / "home"
        _home, ids, registry = _seed(home, stale_after_hours=24)
        old = NOW - timedelta(hours=25)
        for saved_id in ids:
            (_module_dir(home) / (saved_id + ".json")).unlink()
        _rewrite_history(
            home, [("ok", old, old + timedelta(seconds=2), ids[0], {})]
        )
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        text = body.decode("utf-8")
        assert "No successful collection in the last 24 hours." in text
        assert "<code>(collection_stale)</code>" in text

    def test_stale_from_old_save_without_history(self, tmp_path):
        # Upgrade with no activity.json and a 3-week-old save: the
        # stale line fires off the save's observation time.
        home = tmp_path / "home"
        registry = Registry.from_classes([UniFiWifi])
        old = NOW - timedelta(weeks=3)
        seed.seed_snapshots(
            home, count=1, start=old,
            dashboard={"stale_after_hours": 24},
        )
        (_module_dir(home) / "activity.json").unlink()
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        text = body.decode("utf-8")
        assert "No successful collection in the last 24 hours." in text
        assert "<code>(collection_stale)</code>" in text

    def test_no_stale_without_success_or_save(self, tmp_path):
        home, registry = _configure(tmp_path / "home")
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        assert "collection_stale" not in body.decode("utf-8")

    def test_fresh_save_suppresses_stale_from_old_success(
        self, tmp_path
    ):
        # Staleness uses the newer of the last success and the newest
        # readable save: fresh saves with a 25-hour-old success read
        # as fresh, not stale.
        home = tmp_path / "home"
        _home, ids, registry = _seed(home, stale_after_hours=24)
        old = NOW - timedelta(hours=25)
        _rewrite_history(
            home, [("ok", old, old + timedelta(seconds=2), ids[0], {})]
        )
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        assert "collection_stale" not in body.decode("utf-8")

    def test_stale_boundary(self, tmp_path):
        home = tmp_path / "home"
        _home, ids, registry = _seed(home, stale_after_hours=24)
        # Exactly 24h old is within the last 24 hours: not stale.
        edge = NOW - timedelta(hours=24)
        _rewrite_history(
            home, [("ok", edge, edge + timedelta(seconds=2), ids[0], {})]
        )
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        assert "collection_stale" not in body.decode("utf-8")

    def test_stale_off_with_null(self, tmp_path):
        home = tmp_path / "home"
        _home, ids, registry = _seed(home, stale_after_hours=None)
        old = NOW - timedelta(days=30)
        _rewrite_history(
            home, [("ok", old, old + timedelta(seconds=2), ids[0], {})]
        )
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        assert "collection_stale" not in body.decode("utf-8")

    def test_stale_uses_finished_time(self, tmp_path):
        home = tmp_path / "home"
        _home, ids, registry = _seed(home, stale_after_hours=1)
        # Started 2h ago but finished 30m ago: fresh, not stale.
        _rewrite_history(
            home,
            [(
                "ok", NOW - timedelta(hours=2),
                NOW - timedelta(minutes=30), ids[0], {},
            )],
        )
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        assert "collection_stale" not in body.decode("utf-8")

    def test_future_success_shows_no_stale_verdict(self, tmp_path):
        home = tmp_path / "home"
        _home, ids, registry = _seed(home, stale_after_hours=1)
        future = NOW + timedelta(hours=1)
        _rewrite_history(
            home,
            [(
                "ok", future, future + timedelta(seconds=2), ids[0], {},
            )],
        )
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        text = body.decode("utf-8")
        assert "collection_stale" not in text
        assert "in the future" in text

    def test_no_history_at_all(self, tmp_path):
        home, registry = _configure(tmp_path / "home")
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        text = body.decode("utf-8")
        assert "No history is available." in text
        assert "No run record available." in text
        assert "No recorded success." in text
        assert "collection_stale" not in text

    def test_legacy_save_without_history(self, tmp_path):
        home, ids, registry = _seed(tmp_path / "home")
        (_module_dir(home) / "activity.json").unlink()
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        text = body.decode("utf-8")
        assert "No run record available." in text
        assert "No recorded success." in text
        assert "Newest readable save" in text
        assert ids[0] in text or ids[1] in text
        assert "observed 2026-12-21" in text

    def test_pruned_file_leaves_run_visible(self, tmp_path):
        home, ids, registry = _seed(tmp_path / "home")
        _rewrite_history(
            home, [("ok", START, START + timedelta(seconds=2), ids[0], {})]
        )
        (_module_dir(home) / (ids[0] + ".json")).unlink()
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        text = body.decode("utf-8")
        assert "housesitter.unifi_wifi.snapshot" in text
        assert f"/status/unifi_wifi/{ids[0]}" not in text
        assert "Saved file no longer stored." in text

    def test_disabled_module_by_name_only(self, tmp_path):
        home, registry = _configure(
            tmp_path / "home", unifi={"enabled": False}
        )
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        text = body.decode("utf-8")
        assert f"{TITLE} (unifi_wifi): disabled" in text
        assert "192.0.2.1" not in text
        assert "Recent runs</h2>\n      <h3>" not in text

    def test_config_error_at_request_time(self, tmp_path):
        home, _ids, registry = _seed(tmp_path / "home")
        with _live(home, registry) as url:
            config_path = (
                home / ".config" / "housesitter" / "config.json"
            )
            config_path.write_text("{broken")
            try:
                code, headers, body = _fetch(url, "/status")
            finally:
                config_path.write_text(json.dumps(
                    {"modules": {"unifi_wifi": {"enabled": True}}}
                ))
        assert code == 200
        _check_headers(headers)
        text = body.decode("utf-8")
        assert "Current configuration could not be loaded." in text
        assert "<code>(config_invalid)</code>" in text
        assert "<h2>Doctor checks</h2>" in text
        assert text.count("Unavailable while the configuration cannot") == 4


class TestBuildStampLine:
    COMMIT = "abcdef0123456789abcdef0123456789abcdef01"

    def test_unstamped_overview_shows_commit_unknown(self, tmp_path):
        home, registry = _configure(tmp_path / "home")
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        text = body.decode("utf-8")
        assert f"Housesitter {__version__}, commit unknown" in text
        assert text.index("Built ") < text.index("commit unknown")

    def test_stamped_overview_shows_short_commit(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "housesitter.core.build.read_build",
            lambda: {"commit": self.COMMIT, "dirty": False},
        )
        home, registry = _configure(tmp_path / "home")
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        text = body.decode("utf-8")
        assert f"Housesitter {__version__}, commit {self.COMMIT[:12]}" in text
        assert "(modified)" not in text
        assert "commit unknown" not in text

    def test_dirty_stamp_shows_modified(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "housesitter.core.build.read_build",
            lambda: {"commit": self.COMMIT, "dirty": True},
        )
        home, registry = _configure(tmp_path / "home")
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        text = body.decode("utf-8")
        assert f"commit {self.COMMIT[:12]} (modified)" in text

    def test_config_error_page_shows_stamp_line(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "housesitter.core.build.read_build",
            lambda: {"commit": self.COMMIT, "dirty": False},
        )
        home, _ids, registry = _seed(tmp_path / "home")
        with _live(home, registry) as url:
            config_path = (
                home / ".config" / "housesitter" / "config.json"
            )
            config_path.write_text("{broken")
            try:
                code, _headers, body = _fetch(url, "/status")
            finally:
                config_path.write_text(json.dumps(
                    {"modules": {"unifi_wifi": {"enabled": True}}}
                ))
        assert code == 200
        text = body.decode("utf-8")
        assert "Current configuration could not be loaded." in text
        assert f"Housesitter {__version__}, commit {self.COMMIT[:12]}" in text

    def test_hostile_stamp_bytes_are_escaped(self, tmp_path, monkeypatch):
        # read_build promises validated hex, but the page escapes the
        # line like every other value anyway.
        monkeypatch.setattr(
            "housesitter.core.build.read_build",
            lambda: {"commit": "<script>alert(1)</script>", "dirty": True},
        )
        home, registry = _configure(tmp_path / "home")
        env = {"HOME": str(home)}
        config = load_config(registry, env=env)
        text = status.build_overview(registry, config, env, NOW)
        assert "<script>" not in text
        assert "&lt;script&gt;" in text

    def test_detail_page_has_no_stamp_line(self, tmp_path):
        home, ids, registry = _seed(tmp_path / "home")
        with _live(home, registry) as url:
            code, _headers, body = _fetch(
                url, f"/status/unifi_wifi/{ids[0]}"
            )
        assert code == 200
        text = body.decode("utf-8")
        assert "<p>Housesitter" not in text
        assert "commit unknown" not in text


class TestDetail:
    def test_renders_escaped_indented_json(self, tmp_path):
        home, ids, registry = _seed(tmp_path / "home")
        with _live(home, registry) as url:
            code, headers, body = _fetch(
                url, f"/status/unifi_wifi/{ids[0]}"
            )
        assert code == 200
        assert headers["Content-Type"] == "text/html; charset=utf-8"
        _check_headers(headers)
        text = body.decode("utf-8")
        assert "<h1>Saved result</h1>" in text
        assert ids[0] in text
        assert "<pre>" in text
        # Indented JSON, escaped for HTML.
        assert "&quot;data&quot;: {" in text
        assert "\n  &quot;collected_at&quot;" in text
        assert "&quot;warnings&quot;: [" in text
        assert "This is the full saved result under your current " in text
        assert "looks identical in the history." in text
        assert 'href="/"' in text

    def test_identifiers_omitted_under_none(self, tmp_path):
        for identifiers in ("full", "none"):
            home = tmp_path / f"home-{identifiers}"
            home, ids, registry = _seed(home)
            config_path = (
                home / ".config" / "housesitter" / "config.json"
            )
            obj = json.loads(config_path.read_text())
            obj.setdefault("housesitter", {})["identifiers"] = identifiers
            config_path.write_text(json.dumps(obj))
            with _live(home, registry) as url:
                code, _headers, body = _fetch(
                    url, f"/status/unifi_wifi/{ids[0]}"
                )
            assert code == 200
            text = body.decode("utf-8")
            if identifiers == "full":
                assert "&quot;ip&quot;:" in text
            else:
                assert "&quot;ip&quot;" not in text
                assert "&quot;hostname&quot;" not in text
                # Omitted, not nulled.
                assert "&quot;ip&quot;: null" not in text

    def test_missing_result_is_fixed_404(self, tmp_path):
        home, _ids, registry = _seed(tmp_path / "home")
        with _live(home, registry) as url:
            first = _fetch(
                url, "/status/unifi_wifi/snapshot_20200101T000000Z_0000"
            )
            second = _fetch(
                url, "/status/unifi_wifi/snapshot_20200101T000001Z_0001"
            )
        for code, headers, body in (first, second):
            assert code == 404
            _check_headers(headers)
            text = body.decode("utf-8")
            assert "There is no saved result at this address." in text
        # Fixed bytes: nothing from the request leaks in.
        assert first[2] == second[2]
        assert b"20200101" not in first[2]

    def test_unreadable_result_is_fixed_error_page(self, tmp_path):
        home, ids, registry = _seed(tmp_path / "home")
        (_module_dir(home) / (ids[0] + ".json")).write_bytes(b"{corrupt")
        with _live(home, registry) as url:
            code, headers, body = _fetch(
                url, f"/status/unifi_wifi/{ids[0]}"
            )
        assert code == 500
        _check_headers(headers)
        text = body.decode("utf-8")
        assert "This saved result could not be read." in text
        assert ids[0] not in text

    def test_unknown_module_is_404(self, tmp_path):
        home, _ids, registry = _seed(tmp_path / "home")
        with _live(home, registry) as url:
            code, headers, _body = _fetch(
                url, "/status/nope/snapshot_20200101T000000Z_0000"
            )
        assert code == 404
        _check_headers(headers)

    def test_module_without_get_is_404(self, tmp_path):
        home, registry = _configure(
            tmp_path / "home",
            extra={"hostile_mod": {"enabled": True}},
        )
        registry = Registry.from_classes([UniFiWifi, Hostile])
        with _live(home, registry) as url:
            code, _headers, _body = _fetch(
                url,
                "/status/hostile_mod/snapshot_20200101T000000Z_0000",
            )
        assert code == 404

    def test_disabled_module_detail_is_404(self, tmp_path):
        home, ids, registry = _seed(tmp_path / "home")
        config_path = home / ".config" / "housesitter" / "config.json"
        obj = json.loads(config_path.read_text())
        obj["modules"]["unifi_wifi"]["enabled"] = False
        config_path.write_text(json.dumps(obj))
        with _live(home, registry) as url:
            code, _headers, _body = _fetch(
                url, f"/status/unifi_wifi/{ids[0]}"
            )
        assert code == 404

    @pytest.mark.parametrize(
        "path",
        [
            "/status/",
            "/status/unifi_wifi",
            "/status/unifi_wifi/",
            "/status/unifi_wifi/not-an-id",
            "/status/unifi_wifi/snapshot_20200101T000000Z_0000/extra",
            "/status/../config.json",
            "/status/%2e%2e/config.json",
            r"/status/unifi_wifi/snapshot_20200101T000000Z_0000\..",
            "/status/UNIFI_WIFI/snapshot_20200101T000000Z_0000",
        ],
    )
    def test_bad_paths_are_404(self, tmp_path, path):
        home, _ids, registry = _seed(tmp_path / "home")
        with _live(home, registry) as url:
            code, headers, _body = _fetch(url, path)
        assert code == 404
        _check_headers(headers)

    def test_detail_strips_format_characters(self, tmp_path):
        # A trusted field can carry a bidi override (U+202E) through
        # collection; the detail page strips it like everywhere else.
        home = tmp_path / "home"
        registry = Registry.from_classes([CfMod])
        config_dir = home / ".config" / "housesitter"
        config_dir.mkdir(parents=True)
        (config_dir / "config.json").write_text(
            json.dumps({"modules": {"cf_mod": {"enabled": True}}})
        )
        env = {"HOME": str(home)}
        outcome = runner.run_command(
            "housesitter.cf_mod.snapshot", {},
            registry=registry, env=env, now=lambda: START,
            log_stream=io.StringIO(),
        )
        assert outcome.exit_code == 0
        saved_id = outcome.envelope["saved"]
        with _live(home, registry) as url:
            code, _headers, body = _fetch(
                url, f"/status/cf_mod/{saved_id}"
            )
        assert code == 200
        text = body.decode("utf-8")
        assert "\u202e" not in text
        assert "Room sneaky" in text

    def test_config_error_renders_200_page(self, tmp_path):
        home, ids, registry = _seed(tmp_path / "home")
        config_path = home / ".config" / "housesitter" / "config.json"
        with _live(home, registry) as url:
            config_path.write_text("{broken")
            try:
                code, headers, body = _fetch(
                    url, f"/status/unifi_wifi/{ids[0]}"
                )
            finally:
                config_path.write_text(json.dumps(
                    {"modules": {"unifi_wifi": {"enabled": True}}}
                ))
        assert code == 200
        _check_headers(headers)
        assert "Current configuration could not be loaded." in body.decode(
            "utf-8"
        )


class TestHostileRendering:
    def test_hostile_module_values_escaped(self, tmp_path):
        home, _ids, registry = _seed(
            tmp_path / "home",
            registry=Registry.from_classes([UniFiWifi, Hostile, Big]),
            extra={
                "hostile_mod": {"enabled": True},
                "big": {"enabled": True},
            },
        )
        with _live(home, registry) as url:
            code, headers, body = _fetch(url, "/status")
        assert code == 200
        _check_headers(headers)
        text = body.decode("utf-8")  # no lone surrogates survive
        assert "<script" not in text
        assert "<img" not in text
        assert "&lt;script&gt;" in text
        assert "&quot;&gt;" in text
        assert "\x00" not in text
        assert "evil&lt;script&gt;.example" in text
        # The huge title renders; the page stays one document.
        assert text.count("<html") == 1
        assert "T" * 100 in text

    def test_planted_secrets_never_shown(self, tmp_path):
        home, ids, registry = _seed(
            tmp_path / "home", routes_kind="hostile"
        )
        module_dir = _module_dir(home)
        with _live(home, registry) as url:
            _code, _headers, overview = _fetch(url, "/status")
            _code, _headers, detail = _fetch(
                url, f"/status/unifi_wifi/{ids[0]}"
            )
        assert b"PLANTED-SECRET" not in overview
        assert b"PLANTED-SECRET" not in detail
        assert (
            b"PLANTED-SECRET"
            not in (module_dir / "activity.json").read_bytes()
        )
        for saved_id in ids:
            assert (
                b"PLANTED-SECRET"
                not in (module_dir / (saved_id + ".json")).read_bytes()
            )


def _snapshot_tree(home):
    """Every file under a fake HOME: relpath -> (bytes, mode)."""
    import os
    import stat

    found = {}
    for root, _dirs, files in os.walk(home):
        for name in files:
            path = Path(root) / name
            rel = str(path.relative_to(home))
            with open(path, "rb") as handle:
                found[rel] = (
                    handle.read(),
                    stat.S_IMODE(os.lstat(path).st_mode),
                )
    return found


class TestServerBehavior:
    def test_head_matches_get_length(self, tmp_path):
        home, ids, registry = _seed(tmp_path / "home")
        with _live(home, registry) as url:
            for path in ("/status", f"/status/unifi_wifi/{ids[0]}"):
                _code, get_headers, get_body = _fetch(url, path)
                code, headers, body = _fetch(url, path, method="HEAD")
                assert code == 200
                _check_headers(headers)
                assert body == b""
                assert headers["Content-Length"] == get_headers[
                    "Content-Length"
                ]
                assert int(headers["Content-Length"]) == len(get_body)

    @pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH"])
    def test_writes_refused(self, tmp_path, method):
        home, _ids, registry = _seed(tmp_path / "home")
        with _live(home, registry) as url:
            code, headers, body = _fetch(url, "/status", method=method)
        assert code == 405
        _check_headers(headers)
        assert body == b"method not allowed"

    def test_bad_host_rejected_with_status_csp(self, tmp_path):
        home, _ids, registry = _seed(tmp_path / "home")
        with _live(home, registry) as url:
            code, headers, _body = _fetch(
                url, "/status", host="evil.example"
            )
        assert code == 421
        _check_headers(headers)

    def test_root_and_status_serve_the_same_overview(self, tmp_path):
        home, _ids, registry = _seed(tmp_path / "home")
        with _live(home, registry) as url:
            root = _fetch(url, "/")
            alias = _fetch(url, "/status")
        assert root[0] == alias[0] == 200
        assert root[2] == alias[2]
        assert b"Housesitter status" in root[2]
        _check_headers(root[1])
        _check_headers(alias[1])

    def test_status_css_served(self, tmp_path):
        home, _ids, registry = _seed(tmp_path / "home")
        with _live(home, registry) as url:
            code, headers, body = _fetch(url, "/status.css")
        assert code == 200
        assert headers["Content-Type"] == "text/css; charset=utf-8"
        assert headers["Cache-Control"] == "no-store"
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Referrer-Policy"] == "no-referrer"
        assert b"prefers-color-scheme" in body

    def test_nul_escape_is_404(self, tmp_path):
        home, _ids, registry = _seed(tmp_path / "home")
        with _live(home, registry) as url:
            code, headers, _body = _fetch(url, "/status/%00")
        assert code == 404
        _check_headers(headers)

    def test_server_never_writes(self, tmp_path):
        home, ids, registry = _seed(tmp_path / "home")
        # Seeding wrote history (and its lock file); remove the lock so
        # the sweep below proves reads recreate nothing.
        for lock in Path(home).rglob(".activity.lock"):
            lock.unlink()
        before = _snapshot_tree(home)
        with _live(home, registry) as url:
            _fetch(url, "/")
            _fetch(url, "/status")
            _fetch(url, f"/status/unifi_wifi/{ids[0]}")
            _fetch(
                url, "/status/unifi_wifi/snapshot_20200101T000000Z_0000"
            )
            _fetch(url, "/status", method="HEAD")
            _fetch(
                url, f"/status/unifi_wifi/{ids[0]}", method="HEAD"
            )
            _fetch(url, "/status", method="POST")
            _fetch(url, "/status", host="evil.example")
            _fetch(url, "/status.css")
            _fetch(url, "/api/view")
        assert _snapshot_tree(home) == before
        assert list(Path(home).rglob(".activity.lock")) == []

    def test_detail_context_is_read_only(self, tmp_path):
        import pytest as _pytest

        home, ids, registry = _seed(tmp_path / "home")
        env = {"HOME": str(home)}
        config = load_config(registry, env=env)
        ctx, _instance = status._status_context(
            registry, config, env, "unifi_wifi", NOW
        )
        assert ctx.module_id == "unifi_wifi"
        assert ctx.now() == NOW
        assert ctx.store.load(ids[0])["schema"].startswith(
            "housesitter.unifi_wifi."
        )
        assert ctx.store.list("snapshot").total >= 1
        with _pytest.raises(RuntimeError, match="never contacts upstream"):
            ctx.http("https://192.0.2.1")
        with _pytest.raises(RuntimeError, match="never reads secrets"):
            ctx.secret("unifi_password")
        with _pytest.raises(StoreError, match="read-only"):
            ctx.store.save("snapshot", {})


class TestFormats:
    def test_error_sentences_cover_stable_codes(self):
        assert set(status.ERROR_SENTENCES) == set(ERROR_CODES)
        for code, sentence in status.ERROR_SENTENCES.items():
            assert sentence, code
            assert sentence.endswith("."), code
            assert "<" not in sentence and "{" not in sentence, code

    def test_upstream_auth_sentence(self):
        assert (
            status.ERROR_SENTENCES["upstream_auth"]
            == "The controller refused the login."
        )

    def test_upstream_unexpected_sentence(self):
        # No guessed cause: the page cannot tell what failed.
        assert (
            status.ERROR_SENTENCES["upstream_unexpected"]
            == "The collection failed unexpectedly."
        )

    @pytest.mark.parametrize(
        "delta,expected",
        [
            (timedelta(seconds=0), "0 seconds ago"),
            (timedelta(seconds=1), "1 second ago"),
            (timedelta(seconds=59), "59 seconds ago"),
            (timedelta(seconds=60), "1 minute ago"),
            (timedelta(minutes=5), "5 minutes ago"),
            (timedelta(hours=2, minutes=5), "2 hours 5 minutes ago"),
            (timedelta(hours=2), "2 hours ago"),
            (timedelta(hours=47, minutes=30), "47 hours 30 minutes ago"),
            (timedelta(hours=48), "2 days ago"),
            (timedelta(days=2, hours=1), "2 days 1 hour ago"),
            (timedelta(days=1), "24 hours ago"),
            (timedelta(seconds=-1), "in the future"),
        ],
    )
    def test_format_age(self, delta, expected):
        assert status.format_age(NOW, NOW - delta) == expected

    @pytest.mark.parametrize(
        "value,expected",
        [(24, "24"), (24.0, "24"), (0.5, "0.5"), (1.25, "1.25")],
    )
    def test_format_hours(self, value, expected):
        assert status.format_hours(value) == expected

    def test_format_moment(self):
        assert (
            status.format_moment(
                datetime(2026, 12, 21, 15, 5, 7, tzinfo=timezone.utc)
            )
            == "2026-12-21 15:05:07 UTC"
        )

    def test_format_build_time(self):
        assert status.format_build_time(NOW) == "21 Dec 2026 at 15:05 UTC"

    def test_stale_singular_hour(self, tmp_path):
        home = tmp_path / "home"
        _home, ids, registry = _seed(home, stale_after_hours=1)
        old = NOW - timedelta(hours=2)
        _rewrite_history(
            home, [("ok", old, old + timedelta(seconds=2), ids[0], {})]
        )
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        assert "No successful collection in the last 1 hour." in body.decode(
            "utf-8"
        )

    def test_empty_runs_reads_as_no_history(self, tmp_path):
        home, _ids, registry = _seed(tmp_path / "home")
        (_module_dir(home) / "activity.json").write_text(
            json.dumps({"schema": "housesitter.activity/1", "runs": []})
        )
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        text = body.decode("utf-8")
        assert "No history is available." in text
        assert "No run record available." in text

    def test_fifty_runs_all_shown(self, tmp_path):
        home, ids, registry = _seed(tmp_path / "home", count=1)
        runs = [
            (
                "ok", START + timedelta(seconds=index),
                START + timedelta(seconds=index + 1), ids[0], {},
            )
            for index in range(55)
        ]
        _rewrite_history(home, runs)
        with _live(home, registry) as url:
            _code, _headers, body = _fetch(url, "/status")
        # The file holds the newest 50; the page shows every one.
        assert (
            body.decode("utf-8").count("housesitter.unifi_wifi.snapshot")
            == 50
        )

    def test_allow_use_markings(self):
        from types import SimpleNamespace

        assert (
            status._allow_use(SimpleNamespace(
                method="POST", pattern="/api/auth/login"
            ))
            == "sign-in"
        )
        assert (
            status._allow_use(SimpleNamespace(
                method="POST", pattern="/api/logout"
            ))
            == "sign-out"
        )
        assert (
            status._allow_use(
                SimpleNamespace(method="GET", pattern="/logout")
            )
            == "sign-out"
        )
        assert (
            status._allow_use(SimpleNamespace(
                method="GET", pattern="/proxy/network/api/self"
            ))
            == "read (doctor --check only)"
        )
        assert (
            status._allow_use(SimpleNamespace(method="GET", pattern="/"))
            == "read (requests to / are refused by the path checks)"
        )
        assert (
            status._allow_use(SimpleNamespace(
                method="GET", pattern="/api/x"
            ))
            == "read"
        )

    def test_allow_use_marks_home_assistant_probe(self):
        from housesitter.modules.home_assistant import HomeAssistant

        (probe,) = [
            entry for entry in HomeAssistant.http_allow
            if "backup" in entry.pattern
        ]
        assert probe.method == "GET"
        assert (
            status._allow_use(probe) == "read (doctor --check only)"
        )

    def test_allow_use_leaves_other_home_assistant_reads_plain(self):
        from types import SimpleNamespace

        from housesitter.modules.home_assistant import HomeAssistant

        others = [
            entry for entry in HomeAssistant.http_allow
            if "backup" not in entry.pattern
        ]
        assert len(others) == 3
        for entry in others:
            assert status._allow_use(entry) == "read"
        # Near misses of the probe pattern stay plain reads too.
        for pattern in (
            "/api/backup/download/other-backup-id",
            "/api/backup/download/housesitter-access-check/trailing",
            # The live pattern is regex-escaped: unescaped hyphens differ.
            "/api/backup/download/housesitter-access-check",
        ):
            assert (
                status._allow_use(
                    SimpleNamespace(method="GET", pattern=pattern)
                )
                == "read"
            )
        assert (
            status._allow_use(SimpleNamespace(
                method="POST",
                pattern=(r"/api/backup/download/"
                         r"housesitter\-access\-check"),
            ))
            == "read"
        )

    def test_host_port_parsing(self):
        assert status._host_port({}) == (None, None)
        assert status._host_port({"base_url": None}) == (None, None)
        assert status._host_port({"base_url": "bogus"}) == (None, None)
        assert (
            status._host_port({"base_url": "https://192.0.2.1"})
            == ("192.0.2.1", 443)
        )
        assert (
            status._host_port({"base_url": "http://192.0.2.1:8080/x"})
            == ("192.0.2.1", 8080)
        )
        # Userinfo never shows.
        host, port = status._host_port(
            {"base_url": "https://user@192.0.2.1/"}
        )
        assert (host, port) == ("192.0.2.1", 443)

    def test_render_unknown_path_is_404(self, tmp_path):
        home, _ids, registry = _seed(tmp_path / "home")
        env = {"HOME": str(home)}
        config = load_config(registry, env=env)
        code, _html = status.render(registry, config, env, "/other", NOW)
        assert code == 404


def _core_dir(home):
    return data_root({"HOME": str(home)}) / "housesitter"


def _rewrite_doctor_history(home, runs):
    """Replace the core history with fixed doctor entries.

    Each run is ``(kind, started, finished, extra)`` where kind is
    ``("ok", problems)``, an error code, or None for unfinished.
    """
    directory = _core_dir(home)
    path = directory / "activity.json"
    if path.exists():
        path.unlink()
    for index, (kind, started, finished, extra) in enumerate(runs):
        run_id = f"{index:08x}"
        assert activity.record_start(
            directory,
            run_id=run_id,
            command="housesitter.doctor",
            started_at=started,
            timeout_ms=extra.get("timeout_ms", 60_000),
        )
        if kind is None:
            continue
        if isinstance(kind, tuple):
            _name, problems = kind
            assert activity.record_finish(
                directory,
                run_id=run_id,
                finished_at=finished,
                outcome="ok",
                returned_bytes=extra.get("returned_bytes", 1024),
                truncated=extra.get("truncated", False),
                problems=problems,
            )
        else:
            assert activity.record_finish(
                directory,
                run_id=run_id,
                finished_at=finished,
                outcome="error",
                error_code=kind,
            )


def _overview(home, registry, now=NOW):
    env = {"HOME": str(home)}
    config = load_config(registry, env=env)
    return status.build_overview(registry, config, env, now)


class TestDoctorChecks:
    def test_absent_shows_no_doctor_checks(self, tmp_path):
        home, registry = _configure(tmp_path / "home")
        text = _overview(home, registry)
        assert "<h2>Doctor checks</h2>" in text
        assert "No doctor checks recorded." in text
        assert (
            text.find("<h2>Recent runs</h2>")
            < text.find("<h2>Doctor checks</h2>")
            < text.find("<h2>Last success</h2>")
        )

    def test_rows_newest_first(self, tmp_path):
        home, registry = _configure(tmp_path / "home")
        _rewrite_doctor_history(
            home,
            [
                (("ok", 0), START, START + timedelta(seconds=2), {}),
                (
                    "upstream_auth",
                    START + timedelta(hours=1),
                    START + timedelta(hours=1, seconds=1),
                    {},
                ),
                (
                    ("ok", 2),
                    START + timedelta(hours=2),
                    START + timedelta(hours=2, seconds=2),
                    {},
                ),
            ],
        )
        text = _overview(home, registry)
        assert (
            text.find("2 problems")
            < text.find("Failed (upstream_auth)")
            < text.find("No problems")
        )
        assert "2026-12-21 12:00:00 UTC" in text
        assert "2026-12-21 13:00:00 UTC" in text
        assert "2026-12-21 14:00:00 UTC" in text
        assert "The controller refused the login." in text

    def test_singular_problem(self, tmp_path):
        home, registry = _configure(tmp_path / "home")
        _rewrite_doctor_history(
            home,
            [(("ok", 1), START, START + timedelta(seconds=2), {})],
        )
        text = _overview(home, registry)
        assert "1 problem" in text
        assert "1 problems" not in text

    def test_running_and_did_not_finish(self, tmp_path):
        home, registry = _configure(tmp_path / "home")
        _rewrite_doctor_history(
            home,
            [
                (None, START, None, {}),
                (None, NOW - timedelta(seconds=10), None, {}),
            ],
        )
        text = _overview(home, registry)
        assert text.find("Running") < text.find("Did not finish")

    def test_problem_line_when_newest_finished_found_problems(
        self, tmp_path
    ):
        home, registry = _configure(tmp_path / "home")
        _rewrite_doctor_history(
            home,
            [(("ok", 3), START, START + timedelta(seconds=2), {})],
        )
        text = _overview(home, registry)
        assert (
            "<li>The last doctor check found problems. "
            "<code>(doctor_problems)</code></li>" in text
        )

    def test_problem_line_when_newest_finished_failed(
        self, tmp_path
    ):
        home, registry = _configure(tmp_path / "home")
        _rewrite_doctor_history(
            home,
            [
                (
                    "upstream_tls",
                    START,
                    START + timedelta(seconds=1),
                    {},
                )
            ],
        )
        text = _overview(home, registry)
        assert (
            "<li>The last doctor check failed. "
            "<code>(upstream_tls)</code></li>" in text
        )

    def test_clean_newest_finished_shows_no_doctor_line(
        self, tmp_path
    ):
        home, registry = _configure(tmp_path / "home")
        _rewrite_doctor_history(
            home,
            [(("ok", 0), START, START + timedelta(seconds=2), {})],
        )
        text = _overview(home, registry)
        assert "The last doctor check" not in text
        assert "No problems found in the checks this page makes." in text

    def test_newest_finished_wins_by_position(self, tmp_path):
        home, registry = _configure(tmp_path / "home")
        _rewrite_doctor_history(
            home,
            [
                (
                    "upstream_auth",
                    START,
                    START + timedelta(seconds=1),
                    {},
                ),
                (
                    ("ok", 0),
                    START + timedelta(hours=1),
                    START + timedelta(hours=1, seconds=2),
                    {},
                ),
            ],
        )
        text = _overview(home, registry)
        assert "The last doctor check failed." not in text
        _rewrite_doctor_history(
            home,
            [
                (
                    ("ok", 5),
                    START,
                    START + timedelta(seconds=2),
                    {},
                ),
                (
                    "timeout",
                    START + timedelta(hours=1),
                    START + timedelta(hours=1, seconds=1),
                    {},
                ),
            ],
        )
        text = _overview(home, registry)
        assert "The last doctor check failed." in text
        assert "The last doctor check found problems." not in text

    def test_unfinished_newest_keeps_finished_line(self, tmp_path):
        home, registry = _configure(tmp_path / "home")
        _rewrite_doctor_history(
            home,
            [
                (
                    ("ok", 2),
                    START,
                    START + timedelta(seconds=2),
                    {},
                ),
                (None, NOW - timedelta(seconds=10), None, {}),
            ],
        )
        text = _overview(home, registry)
        assert "The last doctor check found problems." in text
        assert "Running" in text

    def test_unfinished_only_shows_no_doctor_line(self, tmp_path):
        home, registry = _configure(tmp_path / "home")
        _rewrite_doctor_history(
            home, [(None, NOW - timedelta(seconds=10), None, {})]
        )
        text = _overview(home, registry)
        assert "The last doctor check" not in text
        assert "Running" in text

    def test_unreadable_shows_no_doctor_line(self, tmp_path):
        home, registry = _configure(tmp_path / "home")
        _core_dir(home).mkdir(parents=True)
        (_core_dir(home) / "activity.json").write_bytes(b"{corrupt")
        text = _overview(home, registry)
        assert "Run history could not be read." in text
        assert "The last doctor check" not in text
        assert "doctor_problems" not in text
        # An unreadable doctor history is shown in its section only:
        # it is not a module-history problem line.
        assert "<code>(history_unreadable)</code>" not in text

    @pytest.mark.parametrize(
        "problems",
        ["<script>alert(1)</script>", -5, True, None, 10**30],
    )
    def test_hostile_problems_value_is_unreadable(
        self, tmp_path, problems
    ):
        home, registry = _configure(tmp_path / "home")
        directory = _core_dir(home)
        directory.mkdir(parents=True)
        (directory / "activity.json").write_text(json.dumps({
            "schema": "housesitter.activity/1",
            "runs": [{
                "run_id": "00000000",
                "command": "housesitter.doctor",
                "started_at": "2026-12-21T12:00:00Z",
                "finished_at": "2026-12-21T12:00:02Z",
                "timeout_ms": 60_000,
                "outcome": "ok",
                "error_code": None,
                "saved": None,
                "returned_bytes": 1024,
                "truncated": False,
                "problems": problems,
            }],
        }))
        text = _overview(home, registry)
        assert "Run history could not be read." in text
        assert "The last doctor check" not in text
        assert "<script>" not in text

    def test_unknown_error_code_is_unreadable(self, tmp_path):
        home, registry = _configure(tmp_path / "home")
        directory = _core_dir(home)
        directory.mkdir(parents=True)
        (directory / "activity.json").write_text(json.dumps({
            "schema": "housesitter.activity/1",
            "runs": [{
                "run_id": "00000000",
                "command": "housesitter.doctor",
                "started_at": "2026-12-21T12:00:00Z",
                "finished_at": "2026-12-21T12:00:01Z",
                "timeout_ms": 60_000,
                "outcome": "error",
                "error_code": "bogus\"><script>alert(1)</script>",
                "saved": None,
                "returned_bytes": None,
                "truncated": None,
            }],
        }))
        text = _overview(home, registry)
        assert "Run history could not be read." in text
        assert "<script>" not in text

    def test_ok_without_problems_shows_unknown(self, tmp_path):
        home, registry = _configure(tmp_path / "home")
        directory = _core_dir(home)
        directory.mkdir(parents=True)
        (directory / "activity.json").write_text(json.dumps({
            "schema": "housesitter.activity/1",
            "runs": [{
                "run_id": "00000000",
                "command": "housesitter.doctor",
                "started_at": "2026-12-21T12:00:00Z",
                "finished_at": "2026-12-21T12:00:02Z",
                "timeout_ms": 60_000,
                "outcome": "ok",
                "error_code": None,
                "saved": None,
                "returned_bytes": 1024,
                "truncated": False,
            }],
        }))
        text = _overview(home, registry)
        assert "Problems unknown" in text
        assert "The last doctor check" not in text

    def test_stale_and_last_success_ignore_doctor(self, tmp_path):
        home, registry = _configure(
            tmp_path / "home", stale_after_hours=24
        )
        old = NOW - timedelta(hours=25)
        _rewrite_history(
            home, [("ok", old, old + timedelta(seconds=2), None, {})]
        )
        fresh = NOW - timedelta(hours=1)
        _rewrite_doctor_history(
            home,
            [(("ok", 0), fresh, fresh + timedelta(seconds=2), {})],
        )
        text = _overview(home, registry)
        # The fresh doctor check counts for neither verdict.
        assert "No successful collection in the last 24 hours." in text
        assert "2026-12-20 14:05:02 UTC" in text
        assert "2026-12-21 14:05:02 UTC" not in text

    def test_config_error_page_lists_doctor_unavailable(
        self, tmp_path
    ):
        home, registry = _configure(tmp_path / "home")
        env = {"HOME": str(home)}
        text = status.build_overview(
            registry, ConfigError("config.json", "broken"), env, NOW
        )
        assert "<h2>Doctor checks</h2>" in text
        assert text.count("Unavailable while the configuration cannot") == 4

    def test_served_over_http(self, tmp_path):
        home, registry = _configure(tmp_path / "home")
        _rewrite_doctor_history(
            home,
            [(("ok", 2), START, START + timedelta(seconds=2), {})],
        )
        with _live(home, registry) as url:
            code, headers, body = _fetch(url, "/status")
        assert code == 200
        _check_headers(headers)
        text = body.decode("utf-8")
        assert "<h2>Doctor checks</h2>" in text
        assert "2 problems" in text
        assert "The last doctor check found problems." in text
