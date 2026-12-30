"""Feed collection for security_watch (spec sections 2, 5.5 and 6).

Decides which public feeds are due, reads them through the caller's
``get`` (the core HTTP client binding), and merges the parsed results
into the stored facts. Pure with respect to its inputs: nothing the
caller hands in is modified, and the returned ``saved`` value survives
a JSON round trip unchanged. ``NotAllowed`` and any other unexpected
exception from ``get`` propagate: those are bugs, not failed reads.
"""

from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta, timezone
from typing import NamedTuple

from housesitter.sdk import UpstreamError

from .feeds import (
    parse_advisories,
    parse_blog,
    parse_cve,
    parse_esphome_advisories,
    parse_github_releases,
    parse_ha_stable,
    parse_kev,
    parse_nvd,
    parse_zwave_advisories,
)
from .versions import parse_version

_FEED_DUE = timedelta(minutes=25)
_NVD_SUCCESS_DUE = timedelta(hours=20)
_NVD_STALE = timedelta(days=100)
_WINDOW = timedelta(days=120)
_MIN_SECONDS_LEFT = 20
_MAX_NVD_TOTAL = 2000
_MAX_CVE_PER_RUN = 100
_MAX_CVE_STREAK = 3
_MAX_AGE = timedelta(days=400)
_USER_AGENT = "feed-reader/1.0"
# The most each part may take of the state file, in JSON bytes. The core
# refuses a file over 4 MiB, and one refused write would fail every check,
# so an oversized feed fails alone. Real feeds use a small part of this.
_MAX_FEED_BYTES = 256 * 1024
_MAX_CVE_BYTES = 64 * 1024
_MAX_ALL_CVES_BYTES = 1024 * 1024
# CVE ids waiting to be read; about 0.5 MB at most.
_MAX_PENDING = 10_000
# Each saved flaw or release can also take a memory entry, so their
# number is limited too. Real lists are far shorter.
_MAX_KEV_VENDORS = 500
_MAX_RELEASES = 200
_MAX_ADVISORIES = 100  # what one page was asked for
_ADVISORY_KINDS = frozenset({
    "esphome_advisories", "zwave_js_advisories", "zwave_js_ui_advisories",
})
_RELEASE_KINDS = frozenset({
    "esphome_releases", "zwave_js_releases", "zwave_js_ui_releases",
})
_NEW_FACT_LISTS = (
    "esphome_advisories", "zwave_js_advisories", "zwave_js_ui_advisories",
    "esphome_releases", "zwave_js_releases", "zwave_js_ui_releases",
)


class Collected(NamedTuple):
    """One collection run: new saved data, source rows, failing sources."""

    saved: dict
    rows: list
    failing: list


def _fmt(value):
    """Format an aware datetime as ``YYYY-MM-DDTHH:MM:SSZ`` in UTC."""
    utc = value.astimezone(timezone.utc)
    return (
        f"{utc.year:04d}-{utc.month:02d}-{utc.day:02d}"
        f"T{utc.hour:02d}:{utc.minute:02d}:{utc.second:02d}Z"
    )


def _nvd_fmt(value):
    """NVD date format: UTC seconds with ``.000``, no offset."""
    return _fmt(value)[:-1] + ".000"


def _parse(text):
    """Parse a stored ``YYYY-MM-DDTHH:MM:SSZ`` stamp, or None."""
    if not isinstance(text, str):
        return None
    try:
        parsed = datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")
    except Exception:
        return None
    return parsed.replace(tzinfo=timezone.utc)


def _count(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def _json_size(value):
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8", "replace"))


def _valid_validator(value):
    """A cache validator worth keeping: 1 to 200 printable ASCII chars."""
    if not isinstance(value, str) or not 1 <= len(value) <= 200:
        return False
    for char in value:
        code = ord(char)
        if code < 0x20 or code > 0x7E:
            return False
    return True


def _header(headers, wanted):
    """Case-insensitive header lookup; ``wanted`` is already lowercase."""
    try:
        items = headers.items()
    except Exception:
        return None
    try:
        for key, value in items:
            if isinstance(key, str) and key.lower() == wanted:
                return value
    except Exception:
        return None
    return None


def _storable(data):
    """The same data with any lone surrogate turned into ``?``.

    ``"\\ud800"`` is legal JSON, but the state file refuses it, so one
    garbled record would otherwise fail every check. Replacing keeps a
    garbled version unreadable instead of turning it into a clean one.
    """
    text = json.dumps(data, ensure_ascii=False)
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return json.loads(text.encode("utf-8", "replace").decode("utf-8"))
    return data


def _json_data(response):
    """The response body as JSON, or (None, error_code) if unreadable."""
    method = getattr(response, "json", None)
    if callable(method):
        try:
            return _storable(method()), None
        except UpstreamError as exc:
            code = getattr(exc, "code", None)
            return None, code if isinstance(code, str) and code else (
                "upstream_unexpected"
            )
        except Exception:
            return None, "upstream_unexpected"
    try:
        body = getattr(response, "body", None)
        return _storable(json.loads(body.decode("utf-8"))), None
    except Exception:
        return None, "upstream_unexpected"


def _default_state():
    return {
        "last_attempt_at": None,
        "last_success_at": None,
        "failures_in_a_row": 0,
        "records_skipped": 0,
        "validator": None,
    }


def _normalise_state(raw):
    state = _default_state()
    if not isinstance(raw, dict):
        return state
    for key in ("last_attempt_at", "last_success_at"):
        parsed = _parse(raw.get(key))
        if parsed is not None:
            state[key] = _fmt(parsed)
    state["failures_in_a_row"] = _count(raw.get("failures_in_a_row"))
    state["records_skipped"] = _count(raw.get("records_skipped"))
    validator = raw.get("validator")
    if _valid_validator(validator):
        state["validator"] = validator
    return state


def _normalise_facts(saved):
    """Deep-copied facts with the exact shape the engine reads."""
    facts = {
        "blog": [],
        "advisories": [],
        "kev": None,
        "cves": {},
        "pending": {},
        "ha_stable": {},
        "esphome_advisories": [],
        "zwave_js_advisories": [],
        "zwave_js_ui_advisories": [],
        "esphome_releases": [],
        "zwave_js_releases": [],
        "zwave_js_ui_releases": [],
    }
    if not isinstance(saved, dict):
        return facts
    raw = saved.get("facts")
    if not isinstance(raw, dict):
        return facts
    blog = raw.get("blog")
    if isinstance(blog, list):
        facts["blog"] = [
            copy.deepcopy(post) for post in blog if isinstance(post, dict)
        ]
    advisories = raw.get("advisories")
    if isinstance(advisories, list):
        facts["advisories"] = [
            copy.deepcopy(item) for item in advisories if isinstance(item, dict)
        ]
    kev = raw.get("kev")
    if isinstance(kev, dict):
        facts["kev"] = copy.deepcopy(kev)
    cves = raw.get("cves")
    if isinstance(cves, dict):
        facts["cves"] = {
            key: copy.deepcopy(value)
            for key, value in cves.items()
            if isinstance(key, str) and isinstance(value, dict)
        }
    pending = raw.get("pending")
    if isinstance(pending, dict):
        for key, value in pending.items():
            if not isinstance(key, str):
                continue
            if isinstance(value, dict):
                facts["pending"][key] = {
                    "failures": _count(value.get("failures")),
                    "runs": _count(value.get("runs")),
                }
            else:
                facts["pending"][key] = {"failures": 0, "runs": 0}
    ha_stable = raw.get("ha_stable")
    if isinstance(ha_stable, dict):
        for key, value in ha_stable.items():
            if key in ("ha_core", "ha_supervisor", "ha_os") and (
                parse_version(value) is not None
            ):
                facts["ha_stable"][key] = value
    for key in _NEW_FACT_LISTS:
        value = raw.get(key)
        if isinstance(value, list):
            facts[key] = [
                copy.deepcopy(item) for item in value if isinstance(item, dict)
            ]
    return facts


def _due_since(moment, now, interval):
    """Due when never recorded, recorded in the future, or interval past."""
    if moment is None:
        return True
    if moment > now:
        return True
    return now - moment >= interval


def _windows(start, end):
    """Contiguous windows of at most 120 days covering [start, end]."""
    result = []
    cursor = start
    while cursor < end:
        nxt = min(cursor + _WINDOW, end)
        result.append((cursor, nxt))
        cursor = nxt
    if not result:
        result.append((start, end))
    return result


def _newest(records, limit):
    """The ``limit`` newest records, or all of them in feed order."""
    if len(records) <= limit:
        return records
    return sorted(
        records, key=lambda record: record["published_at"], reverse=True
    )[:limit]


class _Runner:
    def __init__(self, saved, enabled, get, time_left, now, watched=None):
        self.watched = watched if isinstance(watched, dict) else {}
        self.get = get
        self.time_left = time_left
        self.now = now.astimezone(timezone.utc)
        self.now_text = _fmt(self.now)
        self.facts = _normalise_facts(saved)
        self.sources = {}
        if isinstance(saved, dict) and isinstance(saved.get("sources"), dict):
            self.sources = copy.deepcopy(saved["sources"])
        if isinstance(enabled, str):
            self.enabled = {enabled}
        else:
            try:
                self.enabled = set(enabled) if enabled is not None else set()
            except TypeError:
                self.enabled = set()
        self.states = {}

    def is_watched(self, key):
        return self.watched.get(key) is True

    def state(self, name):
        if name not in self.states:
            self.states[name] = _normalise_state(self.sources.get(name))
            self.sources[name] = self.states[name]
        return self.states[name]

    def row(self, name, result, error_code, state, records_skipped=None):
        return {
            "name": name,
            "result": result,
            "error_code": error_code,
            "last_success_at": state["last_success_at"],
            "failures_in_a_row": state["failures_in_a_row"],
            "records_skipped": (
                state["records_skipped"]
                if records_skipped is None
                else records_skipped
            ),
        }

    def mark_success(self, state):
        state["last_attempt_at"] = self.now_text
        state["last_success_at"] = self.now_text
        state["failures_in_a_row"] = 0

    def mark_failure(self, state):
        state["last_attempt_at"] = self.now_text
        state["failures_in_a_row"] += 1

    def feed(
        self, name, host, target, kind, response_header, request_header,
        conditional=True,
    ):
        """One single-request feed: ha_blog, ha_advisories, kev or ha_stable.

        ``conditional`` is False for KEV when the stored facts lack
        the vendor details (coverage section 2): the request then
        omits ``If-Modified-Since`` so CISA answers in full instead
        of 304 and the details can be saved.
        """
        state = self.state(name)
        attempt = _parse(state["last_attempt_at"])
        if not _due_since(attempt, self.now, _FEED_DUE):
            return self.row(name, "not_due", None, state)
        if self.time_left() < _MIN_SECONDS_LEFT:
            self.mark_failure(state)
            return self.row(name, "failed", "timeout", state)
        headers = {"User-Agent": _USER_AGENT}
        sent_conditional = False
        stored = state["validator"]
        if conditional and request_header is not None and _valid_validator(stored):
            headers[request_header] = stored
            sent_conditional = True
        try:
            response = self.get(host, target, headers)
        except UpstreamError as exc:
            if getattr(exc, "status", None) == 304 and sent_conditional:
                self.mark_success(state)
                return self.row(name, "unchanged", None, state)
            self.mark_failure(state)
            code = getattr(exc, "code", None)
            return self.row(
                name,
                "failed",
                code if isinstance(code, str) and code else "upstream_unexpected",
                state,
            )
        if getattr(response, "status", None) == 304 and sent_conditional:
            self.mark_success(state)
            return self.row(name, "unchanged", None, state)
        if getattr(response, "status", None) != 200:
            self.mark_failure(state)
            return self.row(name, "failed", "upstream_unexpected", state)
        if kind == "blog":
            parsed = parse_blog(getattr(response, "body", None))
            error_code = "upstream_unexpected"
        else:
            data, error_code = _json_data(response)
            if error_code is not None:
                parsed = None
            elif kind == "advisories":
                parsed = parse_advisories(data)
                error_code = "upstream_unexpected"
            elif kind == "ha_stable":
                parsed = parse_ha_stable(data)
                error_code = "upstream_unexpected"
            elif kind == "esphome_advisories":
                parsed = parse_esphome_advisories(data)
                error_code = "upstream_unexpected"
            elif kind in _ADVISORY_KINDS:
                parsed = parse_zwave_advisories(data)
                error_code = "upstream_unexpected"
            elif kind in _RELEASE_KINDS:
                parsed = parse_github_releases(data)
                error_code = "upstream_unexpected"
            else:
                parsed = parse_kev(data)
                error_code = "upstream_unexpected"
        if parsed is None:
            self.mark_failure(state)
            return self.row(name, "failed", error_code, state)
        if kind == "blog":
            fresh_facts = self._merged_blog(parsed.records)
        elif kind in _RELEASE_KINDS:
            fresh_facts = self._merged_releases(kind, parsed.records)
        elif kind == "ha_stable":
            # A partly readable file updates the versions it has and
            # keeps the last known version for the rest.
            fresh_facts = dict(self.facts.get("ha_stable") or {})
            fresh_facts.update(parsed.records)
        else:
            fresh_facts = copy.deepcopy(parsed.records)
        if kind == "kev":
            before = self.facts.get("kev")
            if not fresh_facts["all"] and before and before.get("all"):
                # CISA never empties its list: a broken answer.
                self.mark_failure(state)
                return self.row(name, "failed", "upstream_unexpected", state)
            fresh_facts["vendors"] = _newest(
                fresh_facts["vendors"], _MAX_KEV_VENDORS)
        if kind in _ADVISORY_KINDS and len(fresh_facts) > _MAX_ADVISORIES:
            self.mark_failure(state)
            return self.row(name, "failed", "upstream_unexpected", state)
        if _json_size(fresh_facts) > _MAX_FEED_BYTES:
            self.mark_failure(state)
            return self.row(name, "failed", "upstream_unexpected", state)
        self.facts[kind] = fresh_facts
        self.mark_success(state)
        state["records_skipped"] = _count(parsed.skipped)
        if response_header is not None:
            fresh = _header(getattr(response, "headers", None), response_header)
            state["validator"] = fresh if _valid_validator(fresh) else None
        return self.row(name, "read", None, state)

    def _merged_releases(self, kind, records):
        # Matching releases are kept from first sight, even after
        # they leave the feed (coverage section 4.5).
        releases = list(self.facts.get(kind) or [])
        positions = {}
        for index, release in enumerate(releases):
            tag = release.get("tag") if isinstance(release, dict) else None
            if isinstance(tag, str) and tag not in positions:
                positions[tag] = index
        for record in records:
            tag = record.get("tag") if isinstance(record, dict) else None
            if not isinstance(tag, str):
                continue
            if tag in positions:
                releases[positions[tag]] = copy.deepcopy(record)
            else:
                positions[tag] = len(releases)
                releases.append(copy.deepcopy(record))
        return _newest(releases, _MAX_RELEASES)

    def _merged_blog(self, records):
        blog = list(self.facts["blog"])
        positions = {}
        for index, post in enumerate(blog):
            post_id = post.get("id")
            if isinstance(post_id, str) and post_id not in positions:
                positions[post_id] = index
        for record in records:
            record_id = record.get("id") if isinstance(record, dict) else None
            if not isinstance(record_id, str):
                continue
            if record_id in positions:
                blog[positions[record_id]] = copy.deepcopy(record)
            else:
                positions[record_id] = len(blog)
                blog.append(copy.deepcopy(record))
        return blog

    def nvd(self):
        name = "nvd"
        state = self.state(name)
        attempt = _parse(state["last_attempt_at"])
        success = _parse(state["last_success_at"])
        if not (
            _due_since(attempt, self.now, _FEED_DUE)
            and _due_since(success, self.now, _NVD_SUCCESS_DUE)
        ):
            return self.row(name, "not_due", None, state)
        use_modified = (
            success is not None
            and timedelta(0) <= self.now - success <= _NVD_STALE
        )
        if use_modified:
            start = success - timedelta(days=2)
            params = ("lastModStartDate", "lastModEndDate")
        else:
            start = self.now - timedelta(days=365)
            params = ("pubStartDate", "pubEndDate")
        found = []
        skipped_total = 0
        failure_code = None
        for window_start, window_end in _windows(start, self.now):
            if self.time_left() < _MIN_SECONDS_LEFT:
                failure_code = "timeout"
                break
            target = (
                f"/rest/json/cves/2.0?keywordSearch=UniFi"
                f"&{params[0]}={_nvd_fmt(window_start)}"
                f"&{params[1]}={_nvd_fmt(window_end)}"
            )
            try:
                response = self.get(
                    "services.nvd.nist.gov", target, {"User-Agent": _USER_AGENT}
                )
            except UpstreamError as exc:
                failure_code = getattr(exc, "code", None) or "upstream_unexpected"
                if not isinstance(failure_code, str):
                    failure_code = "upstream_unexpected"
                break
            if getattr(response, "status", None) != 200:
                failure_code = "upstream_unexpected"
                break
            data, error_code = _json_data(response)
            parsed = None if error_code is not None else parse_nvd(data)
            if parsed is None:
                failure_code = error_code or "upstream_unexpected"
                break
            if parsed.records.get("total", 0) > _MAX_NVD_TOTAL:
                failure_code = "upstream_unexpected"
                break
            skipped_total += _count(parsed.skipped)
            ids = parsed.records.get("ids")
            if isinstance(ids, list):
                found.extend(item for item in ids if isinstance(item, str))
        pending = self.facts["pending"]
        # Dropping some ids would lose them: the next search starts later.
        if failure_code is None and len(pending.keys() | set(found)) > _MAX_PENDING:
            failure_code = "upstream_unexpected"
        if failure_code is not None:
            self.mark_failure(state)
            return self.row(name, "failed", failure_code, state)
        self.mark_success(state)
        state["records_skipped"] = skipped_total
        for cve_id in found:
            if cve_id not in pending:
                pending[cve_id] = {"failures": 0, "runs": 0}
        return self.row(name, "read", None, state)

    def seed_pending_from_kev(self):
        kev = self.facts["kev"]
        if not isinstance(kev, dict):
            return
        ubiquiti = kev.get("ubiquiti")
        if not isinstance(ubiquiti, list):
            return
        cves = self.facts["cves"]
        pending = self.facts["pending"]
        for cve_id in ubiquiti:
            # The rest stay in KEV and are added as the list empties.
            if len(pending) >= _MAX_PENDING:
                break
            if (
                isinstance(cve_id, str)
                and cve_id not in cves
                and cve_id not in pending
            ):
                pending[cve_id] = {"failures": 0, "runs": 0}

    def cve(self):
        name = "cve"
        state = self.state(name)
        pending = self.facts["pending"]
        cves = self.facts["cves"]
        waiting = sorted(
            pending, key=lambda cve_id: (pending[cve_id]["failures"], cve_id)
        )
        attempts = 0
        failed_attempts = 0
        good = 0
        streak = 0
        last_code = None
        stored = _json_size(cves)
        for cve_id in waiting:
            if attempts >= _MAX_CVE_PER_RUN:
                break
            if self.time_left() < _MIN_SECONDS_LEFT:
                break
            attempts += 1
            try:
                response = self.get(
                    "cveawg.mitre.org",
                    f"/api/cve/{cve_id}",
                    {"User-Agent": _USER_AGENT},
                )
            except UpstreamError as exc:
                pending[cve_id]["failures"] += 1
                failed_attempts += 1
                code = getattr(exc, "code", None)
                last_code = (
                    code
                    if isinstance(code, str) and code
                    else "upstream_unexpected"
                )
                streak += 1
                if streak >= _MAX_CVE_STREAK:
                    break
                continue
            if getattr(response, "status", None) != 200:
                pending[cve_id]["failures"] += 1
                failed_attempts += 1
                last_code = "upstream_unexpected"
                streak += 1
                if streak >= _MAX_CVE_STREAK:
                    break
                continue
            data, error_code = _json_data(response)
            parsed = None if error_code is not None else parse_cve(data, cve_id)
            size = 0 if parsed is None else _json_size(parsed)
            if (
                parsed is None
                or size > _MAX_CVE_BYTES
                or stored + size > _MAX_ALL_CVES_BYTES
            ):
                pending[cve_id]["failures"] += 1
                failed_attempts += 1
                last_code = error_code or "upstream_unexpected"
                streak = 0
                continue
            stored += size
            cves[cve_id] = copy.deepcopy(parsed)
            del pending[cve_id]
            good += 1
            streak = 0
        for entry in pending.values():
            entry["runs"] += 1
        if attempts == 0:
            return self.row(name, "not_due", None, state, records_skipped=0)
        state["records_skipped"] = failed_attempts
        if good == 0:
            self.mark_failure(state)
            return self.row(name, "failed", last_code, state)
        self.mark_success(state)
        return self.row(name, "read", None, state)

    def prune(self):
        now = self.now

        def keep(record):
            published = _parse(record.get("published_at"))
            if published is None:
                return True
            return now - published <= _MAX_AGE

        self.facts["blog"] = [post for post in self.facts["blog"] if keep(post)]
        for key in _NEW_FACT_LISTS:
            if key == "esphome_advisories":
                # Compared with the installed version at any age, like
                # the Home Assistant advisories.
                continue
            self.facts[key] = [
                record for record in self.facts.get(key) or [] if keep(record)
            ]
        kev = self.facts["kev"]
        if kev is None:
            return
        kev_all = set()
        if isinstance(kev, dict):
            raw_all = kev.get("all")
            if isinstance(raw_all, list):
                kev_all = {item for item in raw_all if isinstance(item, str)}
        cves = self.facts["cves"]
        for cve_id in list(cves):
            if cve_id in kev_all:
                continue
            if not keep(cves[cve_id]):
                del cves[cve_id]

    def run(self):
        rows = []
        ha_on = "home_assistant" in self.enabled
        unifi_on = "unifi_wifi" in self.enabled
        if ha_on:
            rows.append(
                self.feed(
                    "ha_blog",
                    "www.home-assistant.io",
                    "/atom.xml",
                    "blog",
                    "etag",
                    "If-None-Match",
                )
            )
            rows.append(
                self.feed(
                    "ha_advisories",
                    "api.github.com",
                    "/repos/home-assistant/core/security-advisories?per_page=100",
                    "advisories",
                    "etag",
                    "If-None-Match",
                )
            )
        stored_kev = self.facts.get("kev")
        kev_conditional = isinstance(stored_kev, dict) and (
            "vendors" in stored_kev
        )
        rows.append(
            self.feed(
                "kev",
                "www.cisa.gov",
                "/sites/default/files/feeds/known_exploited_vulnerabilities.json",
                "kev",
                "last-modified",
                "If-Modified-Since",
                conditional=kev_conditional,
            )
        )
        if unifi_on:
            rows.append(self.nvd())
            self.seed_pending_from_kev()
            rows.append(self.cve())
        if ha_on:
            rows.append(
                self.feed(
                    "ha_stable",
                    "version.home-assistant.io",
                    "/stable.json",
                    "ha_stable",
                    "etag",
                    "If-None-Match",
                )
            )
        if self.is_watched("esphome"):
            rows.append(
                self.feed(
                    "esphome_advisories",
                    "api.github.com",
                    "/repos/esphome/esphome/security-advisories?per_page=100",
                    "esphome_advisories",
                    "etag",
                    "If-None-Match",
                )
            )
            rows.append(
                self.feed(
                    "esphome_releases",
                    "api.github.com",
                    "/repos/esphome/esphome/releases?per_page=30",
                    "esphome_releases",
                    "etag",
                    "If-None-Match",
                )
            )
        if self.is_watched("zwave_js"):
            rows.append(
                self.feed(
                    "zwave_js_advisories",
                    "api.github.com",
                    "/repos/zwave-js/zwave-js/security-advisories"
                    "?per_page=100",
                    "zwave_js_advisories",
                    "etag",
                    "If-None-Match",
                )
            )
            rows.append(
                self.feed(
                    "zwave_js_releases",
                    "api.github.com",
                    "/repos/zwave-js/zwave-js/releases?per_page=30",
                    "zwave_js_releases",
                    "etag",
                    "If-None-Match",
                )
            )
            rows.append(
                self.feed(
                    "zwave_js_ui_advisories",
                    "api.github.com",
                    "/repos/zwave-js/zwave-js-ui/security-advisories"
                    "?per_page=100",
                    "zwave_js_ui_advisories",
                    "etag",
                    "If-None-Match",
                )
            )
            rows.append(
                self.feed(
                    "zwave_js_ui_releases",
                    "api.github.com",
                    "/repos/zwave-js/zwave-js-ui/releases?per_page=30",
                    "zwave_js_ui_releases",
                    "etag",
                    "If-None-Match",
                )
            )
        self.prune()
        saved = {"facts": self.facts, "sources": self.sources}
        failing = [
            row["name"] for row in rows if row["failures_in_a_row"] >= 2
        ]
        return Collected(saved=saved, rows=rows, failing=failing)


def collect(saved, enabled, get, time_left, now, watched=None):
    """Collect due feeds into a new saved value with source rows."""
    return _Runner(saved, enabled, get, time_left, now, watched).run()
