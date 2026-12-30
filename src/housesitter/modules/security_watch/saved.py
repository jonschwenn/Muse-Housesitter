"""Strict validation for security_watch state and saved check results.

``sources`` quietly replaces damaged facts with empty ones and
``engine`` tolerates odd memory, so damage must be caught here, before
the helpers see it, while the file can still be left untouched. Every
problem raises ``ValueError``; callers turn that into the fixed error
for their command. Nothing here modifies its input.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timezone

_STAMP_RE = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})Z"
)
_ITEM_ID_RE = re.compile(r"[A-Za-z0-9.:/_-]+")
_CVE_RE = re.compile(r"CVE-[0-9]{4}-[0-9]{4,12}")
_GHSA_RE = re.compile(r"GHSA-[a-z0-9]{4}-[a-z0-9]{4}-[a-z0-9]{4}")

_PRODUCTS = frozenset({
    "ha_core", "ha_supervisor", "ha_os", "unifi_network", "unifi_os",
    "unifi_gateway", "unifi_ap", "unifi_switch",
    "apple", "ha_other", "nabu_casa", "ring", "unifi_other",
})
_INSTALLED_PRODUCTS = frozenset({
    "ha_core", "ha_supervisor", "ha_os", "unifi_network", "unifi_os",
    "unifi_gateway", "unifi_ap", "unifi_switch",
})
_KEV_PRODUCTS = frozenset({
    "apple", "ha_other", "nabu_casa", "ring", "unifi_other",
})
_HA_PRODUCTS = frozenset({"ha_core", "ha_supervisor", "ha_os"})
_SEVERITIES = frozenset({"critical", "high", "medium", "low"})
_RELATIONS = frozenset({"affected", "unknown", "not_affected"})
_ITEM_RELATIONS = frozenset({"affected", "unknown"})
_FIXED_SOURCES = frozenset({"vendor", "muse_read"})
_STATUSES = frozenset({"new", "reminder", "waiting", "acked", "listed"})
_SOURCES = frozenset(
    {"ha_blog", "ha_advisories", "kev", "nvd", "cve", "ha_stable"}
)
_RESULTS = frozenset({"read", "unchanged", "not_due", "failed"})
_PROBLEM_CODES = frozenset({
    "source_failing", "versions_missing", "versions_unreadable",
    "versions_stale", "model_unknown", "cve_backlog",
})
_ITEM_PREFIXES = ("ha_blog:", "ha_advisory:", "unifi:", "kev:", "ha_release:")
_REMOVED = ("Cc", "Cf", "Cs")

_STATE_KEYS = frozenset({"version", "last_check_at", "saved", "memory"})
_SAVED_KEYS = frozenset({"facts", "sources"})
_FACT_KEYS = frozenset({"blog", "advisories", "kev", "cves", "pending"})
_FACT_KEYS_NEW = _FACT_KEYS | {"ha_stable"}
_SOURCE_STATE_KEYS = frozenset({
    "last_attempt_at", "last_success_at", "failures_in_a_row",
    "records_skipped", "validator",
})
_BLOG_KEYS = frozenset({"id", "title", "url", "published_at"})
_ADVISORY_KEYS = frozenset({
    "id", "title", "url", "published_at", "severity", "cve", "products",
})
_KEV_KEYS = frozenset({"all", "ubiquiti", "vendors"})
_KEV_KEYS_OLD = frozenset({"all", "ubiquiti"})
_KEV_VENDOR_KEYS = frozenset({
    "id", "product", "title", "published_at", "url",
})
_CVE_KEYS = frozenset({
    "id", "rejected", "bulletin", "title", "url", "published_at",
    "severity", "products",
})
_CVE_PRODUCT_KEYS = frozenset({"name", "versions"})
_CVE_VERSION_KEYS = frozenset({
    "version", "lessThan", "lessThanOrEqual", "status",
})
_PENDING_KEYS = frozenset({"failures", "runs"})
_MEMORY_KEYS = frozenset({"items", "problems"})
_MEMORY_ITEM_KEYS = frozenset({
    "relation", "closed", "woke_at", "acked_at", "ack_facts",
    "blog_fixed", "blog_acked", "last_fixed", "last_severity",
    "last_known_exploited", "last_needs_reading", "last_installed_version",
    "last_version_usable",
})
_ACK_FACTS_KEYS = frozenset({
    "relation", "fixed_version", "severity", "known_exploited",
    "needs_reading",
})
_PROBLEM_MEMORY_KEYS = frozenset({"since"})

_DATA_KEYS = frozenset({
    "wake", "items", "problems", "sources", "installed", "not_watched",
    "unmatched", "exploited_only",
})
_DATA_KEYS_OLD = frozenset({
    "wake", "items", "problems", "sources", "installed", "not_watched",
    "unmatched",
})
_ITEM_KEYS = frozenset({
    "id", "product", "title", "url", "published_at", "installed_version",
    "fixed_version", "fixed_source", "relation", "needs_reading",
    "severity", "known_exploited", "cves", "cve_count", "status",
})
_PROBLEM_KEYS = frozenset({"id", "code", "subject", "since"})
_SOURCE_ROW_KEYS = frozenset({
    "name", "result", "error_code", "last_success_at",
    "failures_in_a_row", "records_skipped",
})
_INSTALLED_ROW_KEYS = frozenset({"product", "model", "version", "read_at"})
_SAVED_FILE_KEYS = frozenset({
    "schema", "module", "module_version", "housesitter_version",
    "collected_at", "label", "source", "data", "warnings",
})


def _plain_version(text):
    """Plain-version tuple for a saved stable version, or None.

    Same shape as ``versions.parse_version``: 2 to 4 dot-separated
    groups of 1 to 9 ASCII digits and nothing else.
    """
    if not isinstance(text, str) or not 3 <= len(text) <= 39:
        return None
    parts = text.split(".")
    if not 2 <= len(parts) <= 4:
        return None
    values = []
    for part in parts:
        if not 1 <= len(part) <= 9:
            return None
        for char in part:
            if char < "0" or char > "9":
                return None
        values.append(int(part))
    while len(values) < 4:
        values.append(0)
    return tuple(values)


def _bad():
    raise ValueError("damaged")


def fmt(value):
    """Format an aware datetime as ``YYYY-MM-DDTHH:MM:SSZ`` in UTC."""
    utc = value.astimezone(timezone.utc)
    return (
        f"{utc.year:04d}-{utc.month:02d}-{utc.day:02d}"
        f"T{utc.hour:02d}:{utc.minute:02d}:{utc.second:02d}Z"
    )


def parse_stamp(value):
    """Parse a strict ``YYYY-MM-DDTHH:MM:SSZ`` stamp, or raise ValueError."""
    if not isinstance(value, str):
        _bad()
    match = _STAMP_RE.fullmatch(value)
    if match is None:
        _bad()
    try:
        year, month, day, hour, minute, second = (
            int(part) for part in match.groups()
        )
        return datetime(
            year, month, day, hour, minute, second, tzinfo=timezone.utc
        )
    except (ValueError, OverflowError):
        raise ValueError("damaged") from None


def _is_stamp(value):
    if not isinstance(value, str):
        return False
    try:
        parse_stamp(value)
    except ValueError:
        return False
    return True


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _count(value):
    if not _is_int(value) or value < 0:
        _bad()
    return value


def _text(value, cap, *, allow_none=False, must_be_clean=False):
    if value is None and allow_none:
        return None
    if not isinstance(value, str) or len(value) > cap:
        _bad()
    if must_be_clean and _cleaned(value) != value:
        _bad()
    return value


def _cleaned(value):
    collapsed = []
    for char in value:
        if unicodedata.category(char) in _REMOVED:
            continue
        collapsed.append(char)
    return " ".join("".join(collapsed).split()).strip()


def _stamp_or_none(value):
    if value is None:
        return None
    if not _is_stamp(value):
        _bad()
    return value


def _exact(value, keys):
    if not isinstance(value, dict) or set(value) != set(keys):
        _bad()
    return value


def _str_list(value, cap, *, maximum=None, must_be_clean=False):
    if not isinstance(value, list):
        _bad()
    if maximum is not None and len(value) > maximum:
        _bad()
    for item in value:
        _text(item, cap, must_be_clean=must_be_clean)
    return value


def validate_state(doc):
    """Strictly check one stored state document; return it unchanged."""
    _exact(doc, _STATE_KEYS)
    if not _is_int(doc["version"]) or doc["version"] != 1:
        _bad()
    parse_stamp(doc["last_check_at"])
    saved = _exact(doc["saved"], _SAVED_KEYS)
    _validate_sources(saved["sources"])
    _validate_facts(saved["facts"])
    _validate_memory(doc["memory"])
    return doc


def _validate_sources(sources):
    if not isinstance(sources, dict):
        _bad()
    for name, state in sources.items():
        if name not in _SOURCES:
            _bad()
        _exact(state, _SOURCE_STATE_KEYS)
        _stamp_or_none(state["last_attempt_at"])
        _stamp_or_none(state["last_success_at"])
        _count(state["failures_in_a_row"])
        _count(state["records_skipped"])
        validator = state["validator"]
        if validator is not None:
            _text(validator, 200)


def _validate_facts(facts):
    # A state file written before the stable versions were saved
    # has no ``ha_stable`` yet; it reads as empty. New files carry
    # it and are checked strictly.
    if not isinstance(facts, dict) or set(facts) not in (
        _FACT_KEYS, _FACT_KEYS_NEW,
    ):
        _bad()
    ha_stable = facts.get("ha_stable", {})
    if not isinstance(ha_stable, dict):
        _bad()
    for product, version in ha_stable.items():
        if product not in _HA_PRODUCTS:
            _bad()
        if not isinstance(version, str) or _plain_version(version) is None:
            _bad()
    blog = facts["blog"]
    if not isinstance(blog, list):
        _bad()
    for post in blog:
        _exact(post, _BLOG_KEYS)
        _text(post["id"], 200)
        if not post["id"].startswith("ha_blog:"):
            _bad()
        _text(post["title"], 160)
        _text(post["url"], 300, allow_none=True)
        _stamp_or_none(post["published_at"])
    advisories = facts["advisories"]
    if not isinstance(advisories, list):
        _bad()
    for advisory in advisories:
        _exact(advisory, _ADVISORY_KEYS)
        if not isinstance(advisory["id"], str) or (
            _GHSA_RE.fullmatch(advisory["id"]) is None
        ):
            _bad()
        _text(advisory["title"], 160)
        _text(advisory["url"], 300, allow_none=True)
        _stamp_or_none(advisory["published_at"])
        severity = advisory["severity"]
        if severity is not None and severity not in _SEVERITIES:
            _bad()
        cve_id = advisory["cve"]
        if cve_id is not None and (
            not isinstance(cve_id, str)
            or _CVE_RE.fullmatch(cve_id) is None
        ):
            _bad()
        products = advisory["products"]
        if not isinstance(products, dict) or not products:
            _bad()
        for product, ranges in products.items():
            if product not in _HA_PRODUCTS:
                _bad()
            if not isinstance(ranges, list):
                _bad()
            for pair in ranges:
                if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                    _bad()
                for part in pair:
                    if part is not None:
                        _text(part, 64)
    kev = facts["kev"]
    if kev is not None:
        # A state file written before the vendor facts were saved
        # has no ``vendors`` yet; it reads as an empty list. New
        # files carry the facts and are checked strictly.
        if not isinstance(kev, dict) or set(kev) not in (
            _KEV_KEYS, _KEV_KEYS_OLD,
        ):
            _bad()
        _str_list(kev["all"], 64)
        _str_list(kev["ubiquiti"], 64)
        for cve_id in kev["all"] + kev["ubiquiti"]:
            if _CVE_RE.fullmatch(cve_id) is None:
                _bad()
        vendors = kev.get("vendors", [])
        if not isinstance(vendors, list):
            _bad()
        for vendor in vendors:
            _exact(vendor, _KEV_VENDOR_KEYS)
            if not isinstance(vendor["id"], str) or (
                _CVE_RE.fullmatch(vendor["id"]) is None
            ):
                _bad()
            if vendor["product"] not in _KEV_PRODUCTS:
                _bad()
            _text(vendor["title"], 160)
            _text(vendor["url"], 300, allow_none=True)
            if not _is_stamp(vendor["published_at"]):
                _bad()
    cves = facts["cves"]
    if not isinstance(cves, dict):
        _bad()
    for key, record in cves.items():
        if not isinstance(key, str) or _CVE_RE.fullmatch(key) is None:
            _bad()
        if not isinstance(record, dict):
            _bad()
        if record.get("rejected") is True:
            _exact(record, frozenset({"id", "rejected"}))
            if record["id"] != key:
                _bad()
            continue
        _exact(record, _CVE_KEYS)
        if record["id"] != key or record["rejected"] is not False:
            _bad()
        _text(record["bulletin"], 160)
        _text(record["title"], 160)
        _text(record["url"], 300, allow_none=True)
        _stamp_or_none(record["published_at"])
        severity = record["severity"]
        if severity is not None and severity not in _SEVERITIES:
            _bad()
        products = record["products"]
        if not isinstance(products, list):
            _bad()
        for entry in products:
            _exact(entry, _CVE_PRODUCT_KEYS)
            _text(entry["name"], 64)
            versions = entry["versions"]
            if not isinstance(versions, list):
                _bad()
            for version in versions:
                if not isinstance(version, dict) or (
                    set(version) - _CVE_VERSION_KEYS
                ):
                    _bad()
                for part in version.values():
                    _text(part, 64)
    pending = facts["pending"]
    if not isinstance(pending, dict):
        _bad()
    for key, entry in pending.items():
        if not isinstance(key, str) or _CVE_RE.fullmatch(key) is None:
            _bad()
        _exact(entry, _PENDING_KEYS)
        _count(entry["failures"])
        _count(entry["runs"])


def _validate_memory(memory):
    _exact(memory, _MEMORY_KEYS)
    items = memory["items"]
    problems = memory["problems"]
    if not isinstance(items, dict) or not isinstance(problems, dict):
        _bad()
    for item_id, entry in items.items():
        if not isinstance(item_id, str) or len(item_id) > 200:
            _bad()
        _exact(entry, _MEMORY_ITEM_KEYS)
        if entry["relation"] not in _RELATIONS:
            _bad()
        if not isinstance(entry["closed"], bool):
            _bad()
        _stamp_or_none(entry["woke_at"])
        _stamp_or_none(entry["acked_at"])
        ack_facts = entry["ack_facts"]
        if ack_facts is not None:
            _exact(ack_facts, _ACK_FACTS_KEYS)
            if ack_facts["relation"] not in _RELATIONS:
                _bad()
            _text(
                ack_facts["fixed_version"], 64, allow_none=True,
            )
            severity = ack_facts["severity"]
            if severity is not None and severity not in _SEVERITIES:
                _bad()
            known = ack_facts["known_exploited"]
            if known is not None and not isinstance(known, bool):
                _bad()
            if not isinstance(ack_facts["needs_reading"], bool):
                _bad()
        _text(entry["blog_fixed"], 64, allow_none=True)
        if not isinstance(entry["blog_acked"], bool):
            _bad()
        _text(entry["last_fixed"], 64, allow_none=True)
        severity = entry["last_severity"]
        if severity is not None and severity not in _SEVERITIES:
            _bad()
        known = entry["last_known_exploited"]
        if known is not None and not isinstance(known, bool):
            _bad()
        if not isinstance(entry["last_needs_reading"], bool):
            _bad()
        _text(
            entry["last_installed_version"], 64, allow_none=True,
        )
        if not isinstance(entry["last_version_usable"], bool):
            _bad()
    for problem_id, entry in problems.items():
        if not isinstance(problem_id, str) or len(problem_id) > 200:
            _bad()
        _exact(entry, _PROBLEM_MEMORY_KEYS)
        parse_stamp(entry["since"])


def validate_saved(saved):
    """Strictly check one saved ``check`` result.

    Returns ``(data, label, collected_at, warnings)`` with fresh
    records holding exactly the declared keys.
    """
    _exact(saved, _SAVED_FILE_KEYS)
    if saved["schema"] != "housesitter.security_watch.check/1":
        _bad()
    if saved["module"] != "security_watch":
        _bad()
    _text(saved["module_version"], 64)
    _text(saved["housesitter_version"], 64)
    if saved["source"] != {}:
        _bad()
    collected_at = parse_stamp(saved["collected_at"])
    label = saved["label"]
    if label is not None:
        _text(label, 200)
    warnings = saved["warnings"]
    if not isinstance(warnings, list):
        _bad()
    for warning in warnings:
        _text(warning, 200)
    raw_data = saved["data"]
    if not isinstance(raw_data, dict) or set(raw_data) not in (
        _DATA_KEYS, _DATA_KEYS_OLD,
    ):
        _bad()
    data = raw_data
    result = {
        "wake": _str_list(data["wake"], 200),
        "items": _validate_items(data["items"]),
        "problems": _validate_problems(data["problems"]),
        "sources": _validate_source_rows(data["sources"]),
        "installed": _validate_installed(data["installed"]),
        "not_watched": _str_list(data["not_watched"], 64),
        "unmatched": _str_list(
            data["unmatched"], 64, maximum=50, must_be_clean=True
        ),
        # Saves written before this field existed read as empty.
        "exploited_only": _str_list(data.get("exploited_only", []), 64),
    }
    return result, label, collected_at, list(warnings)


def _validate_items(items):
    if not isinstance(items, list):
        _bad()
    out = []
    for item in items:
        _exact(item, _ITEM_KEYS)
        item_id = item["id"]
        if (
            not isinstance(item_id, str)
            or len(item_id) > 200
            or _ITEM_ID_RE.fullmatch(item_id) is None
            or not item_id.startswith(_ITEM_PREFIXES)
        ):
            _bad()
        if item["product"] not in _PRODUCTS:
            _bad()
        _text(item["title"], 160, must_be_clean=True)
        _text(item["url"], 300, allow_none=True, must_be_clean=True)
        _stamp_or_none(item["published_at"])
        _text(
            item["installed_version"], 64, allow_none=True,
            must_be_clean=True,
        )
        _text(
            item["fixed_version"], 64, allow_none=True,
            must_be_clean=True,
        )
        fixed_source = item["fixed_source"]
        if fixed_source is not None and fixed_source not in _FIXED_SOURCES:
            _bad()
        if item["relation"] not in _ITEM_RELATIONS:
            _bad()
        if not isinstance(item["needs_reading"], bool):
            _bad()
        severity = item["severity"]
        if severity is not None and severity not in _SEVERITIES:
            _bad()
        known = item["known_exploited"]
        if known is not None and not isinstance(known, bool):
            _bad()
        cves = _str_list(item["cves"], 64, maximum=50)
        for cve_id in cves:
            if _CVE_RE.fullmatch(cve_id) is None:
                _bad()
        count = _count(item["cve_count"])
        if count < len(cves):
            _bad()
        if item["status"] not in _STATUSES:
            _bad()
        out.append(dict(item))
    return out


def _validate_problems(problems):
    if not isinstance(problems, list):
        _bad()
    out = []
    for problem in problems:
        _exact(problem, _PROBLEM_KEYS)
        if problem["code"] not in _PROBLEM_CODES:
            _bad()
        _text(problem["subject"], 64)
        if not problem["subject"]:
            _bad()
        if problem["id"] != f"problem:{problem['code']}:{problem['subject']}":
            _bad()
        parse_stamp(problem["since"])
        out.append(dict(problem))
    return out


def _validate_source_rows(rows):
    if not isinstance(rows, list):
        _bad()
    out = []
    for row in rows:
        _exact(row, _SOURCE_ROW_KEYS)
        if row["name"] not in _SOURCES:
            _bad()
        if row["result"] not in _RESULTS:
            _bad()
        _text(row["error_code"], 64, allow_none=True)
        _stamp_or_none(row["last_success_at"])
        _count(row["failures_in_a_row"])
        _count(row["records_skipped"])
        out.append(dict(row))
    return out


def _validate_installed(rows):
    if not isinstance(rows, list):
        _bad()
    out = []
    for row in rows:
        _exact(row, _INSTALLED_ROW_KEYS)
        if row["product"] not in _INSTALLED_PRODUCTS:
            _bad()
        _text(row["model"], 64, allow_none=True, must_be_clean=True)
        _text(row["version"], 64, allow_none=True, must_be_clean=True)
        parse_stamp(row["read_at"])
        out.append(dict(row))
    return out
