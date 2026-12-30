"""Evaluation engine for security_watch (spec sections 4 to 6).

Pure logic: no I/O, no clock, no network. ``evaluate`` compares the
facts and installed versions handed to it with what the previous run
remembered, and works out which items to list, which ones should wake
Muse, and which watch problems exist. ``acknowledge`` records that
Muse dealt with an item. Neither function modifies its arguments.
"""

from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
from typing import NamedTuple

from .products import (
    community_watch,
    cve_matches,
    cve_name_status,
    installed_products,
)
from .versions import compare_below, compare_cve, compare_ranges, parse_version

_SEVERITY_RANK = {"low": 0, "medium": 1, "high": 2, "critical": 3}
_UNIFI_PRODUCTS = (
    "unifi_network",
    "unifi_os",
    "unifi_gateway",
    "unifi_ap",
    "unifi_switch",
)
_RELATION_RANK = {"affected": 0, "unknown": 1, "not_affected": 2}
_DAY = timedelta(hours=24)


class Evaluation(NamedTuple):
    """One evaluation result: items, problems, wake list and new memory."""

    wake: list
    items: list
    problems: list
    installed: list
    not_watched: list
    unmatched: list
    memory: dict
    exploited_only: list


def _fmt(value):
    """Format an aware datetime as ``YYYY-MM-DDTHH:MM:SSZ`` in UTC."""
    utc = value.astimezone(timezone.utc)
    return (
        f"{utc.year:04d}-{utc.month:02d}-{utc.day:02d}"
        f"T{utc.hour:02d}:{utc.minute:02d}:{utc.second:02d}Z"
    )


def _parse(text):
    """Parse a ``YYYY-MM-DDTHH:MM:SSZ`` stamp back to an aware datetime."""
    if not isinstance(text, str):
        return None
    try:
        parsed = datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")
    except Exception:
        return None
    return parsed.replace(tzinfo=timezone.utc)


def _severity_rank(severity):
    if isinstance(severity, str):
        return _SEVERITY_RANK.get(severity, -1)
    return -1


def _highest_severity(severities):
    best = None
    best_rank = -1
    for severity in severities:
        rank = _severity_rank(severity)
        if rank > best_rank:
            best_rank = rank
            best = severity
    return best


def _is_stale(collected_at, now, stale_after_hours):
    if collected_at is None:
        return True
    try:
        age = now - collected_at
        # Dated ahead of the clock: its real age can't be told.
        return age > timedelta(hours=stale_after_hours) or age < -timedelta(hours=2)
    except Exception:
        return True


def _memory_parts(memory):
    """Deep-copied (items, problems, community_watch) from a memory value."""
    items = {}
    problems = {}
    watch = {"esphome": False, "zwave_js": False}
    if isinstance(memory, dict):
        raw_items = memory.get("items")
        if isinstance(raw_items, dict):
            items = copy.deepcopy(raw_items)
        raw_problems = memory.get("problems")
        if isinstance(raw_problems, dict):
            problems = copy.deepcopy(raw_problems)
        raw_watch = memory.get("community_watch")
        if isinstance(raw_watch, dict):
            for key in watch:
                if raw_watch.get(key) is True:
                    watch[key] = True
    return items, problems, watch


def _version_key(version):
    """Sort key putting versions that cannot be parsed last."""
    parsed = parse_version(version)
    if parsed is None:
        return (1, (0, 0, 0, 0))
    return (0, parsed)


def _highest_fix(fixes):
    """Numerically highest (tuple, text) fix among (tuple, text) pairs."""
    best = None
    for fix_tuple, fix_text in fixes:
        if fix_tuple is None or fix_text is None:
            continue
        if best is None or fix_tuple > best[0]:
            best = (fix_tuple, fix_text)
    return best


def _meets_table(candidate):
    """Whether a candidate meets the wake table in spec section 5.4.

    Coverage section 5.1: an ``unknown`` item known to be exploited
    wakes at any severity, and any new item with ``needs_reading``
    wakes. An ``unknown`` item that is not exploited and has
    nothing to read still does not wake.
    """
    if candidate["kind"] == "blog_reading":
        return True
    if candidate.get("needs_reading"):
        return True
    if candidate["relation"] == "affected":
        return candidate["fixed_version"] is not None or (
            candidate["known_exploited"] is True
        )
    if candidate["relation"] == "unknown":
        return candidate["known_exploited"] is True
    return False


def _changed_since_ack(candidate, ack_facts):
    """Whether anything changed since the ack, per spec section 5.4."""
    if not isinstance(ack_facts, dict):
        ack_facts = {}
    ack_relation = ack_facts.get("relation")
    if ack_relation in ("unknown", "not_affected") and (
        candidate["relation"] == "affected"
    ):
        return True
    if candidate["relation"] == ack_relation:
        new_fix = candidate["fixed_version"]
        if new_fix is not None:
            old_fix = ack_facts.get("fixed_version")
            if old_fix is None:
                return True
            if parse_version(old_fix) != parse_version(new_fix):
                return True
    if _severity_rank(candidate["severity"]) > _severity_rank(
        ack_facts.get("severity")
    ):
        return True
    if ack_facts.get("known_exploited") is not True and (
        candidate["known_exploited"] is True
    ):
        return True
    return False


def _closed_entry(prev, candidate_bits):
    """Memory entry for an item that no longer affects the home."""
    if not isinstance(prev, dict):
        prev = {}
    return {
        "relation": "not_affected",
        "closed": True,
        "woke_at": None,
        "acked_at": prev.get("acked_at"),
        "ack_facts": prev.get("ack_facts"),
        "blog_fixed": candidate_bits.get("blog_fixed", prev.get("blog_fixed")),
        "blog_acked": candidate_bits.get("blog_acked", prev.get("blog_acked", False)),
        "last_fixed": None,
        "last_severity": candidate_bits.get("severity"),
        "last_known_exploited": candidate_bits.get("known_exploited"),
        "last_needs_reading": False,
        "last_installed_version": candidate_bits.get("installed_version"),
        "last_version_usable": candidate_bits.get("version_usable", False),
    }


def _place_candidate(candidate, prev, now, hold):
    """Work out one candidate's status and its new memory entry.

    Returns (item, entry). ``prev`` is the deep-copied old entry or None.
    """
    item_id = candidate["id"]
    meets = _meets_table(candidate)
    if not isinstance(prev, dict):
        prev = None
    prev_closed = bool(prev.get("closed")) if prev else False
    acked_at = prev.get("acked_at") if prev else None
    ack_facts = prev.get("ack_facts") if prev else None
    woke_at = prev.get("woke_at") if prev else None
    held = bool(hold and candidate["module"] == "unifi_wifi")
    keep_closed = False

    if prev is None or prev_closed:
        acked_at = None
        ack_facts = None
        woke_at = None
        if (
            prev_closed
            and candidate["kind"] != "blog_reading"
            and not candidate["version_usable"]
        ):
            # Closed on a version that had the fix, and now only stale
            # or missing: the last known version had the fix, so the
            # item stays listed and closed instead of waking.
            status = "listed"
            keep_closed = True
        elif meets and not held:
            status = "new"
            woke_at = _fmt(now)
        else:
            status = "listed"
    elif acked_at is not None:
        # A kev: item never reopens after ack (coverage section
        # 5.2): a higher severity does not reopen it.
        if (
            candidate["kind"] != "kev"
            and meets
            and _changed_since_ack(candidate, ack_facts)
        ):
            status = "new"
            woke_at = _fmt(now)
            acked_at = None
            ack_facts = None
        else:
            status = "acked"
    elif woke_at is not None:
        woke_dt = _parse(woke_at)
        # A woke_at in the future (the clock was ahead) counts as
        # overdue, not as waiting until that time comes.
        if (
            woke_dt is not None
            and woke_dt <= now
            and (now - woke_dt) < _DAY
        ):
            status = "waiting"
        else:
            status = "reminder"
            woke_at = _fmt(now)
    elif meets and not held:
        status = "new"
        woke_at = _fmt(now)
    else:
        status = "listed"

    item = {
        "id": item_id,
        "product": candidate["product"],
        "title": candidate["title"],
        "url": candidate["url"],
        "published_at": candidate["published_at"],
        "installed_version": candidate["installed_version"],
        "fixed_version": candidate["fixed_version"],
        "fixed_source": candidate["fixed_source"],
        "relation": candidate["relation"],
        "needs_reading": candidate["needs_reading"],
        "severity": candidate["severity"],
        "known_exploited": candidate["known_exploited"],
        "cves": candidate["cves"],
        "cve_count": candidate["cve_count"],
        "status": status,
    }
    if keep_closed:
        entry = _closed_entry(
            prev,
            {
                "blog_fixed": candidate.get("blog_fixed"),
                "blog_acked": candidate.get("blog_acked", False),
                "severity": candidate["severity"],
                "known_exploited": candidate["known_exploited"],
                "installed_version": candidate["installed_version"],
                "version_usable": candidate["version_usable"],
            },
        )
    else:
        entry = {
            "relation": candidate["relation"],
            "closed": False,
            "woke_at": woke_at,
            "acked_at": acked_at,
            "ack_facts": ack_facts,
            "blog_fixed": candidate.get("blog_fixed"),
            "blog_acked": candidate.get("blog_acked", False),
            "last_fixed": candidate["fixed_version"],
            "last_severity": candidate["severity"],
            "last_known_exploited": candidate["known_exploited"],
            "last_needs_reading": candidate["needs_reading"],
            "last_installed_version": candidate["installed_version"],
            "last_version_usable": candidate["version_usable"],
        }
    return item, entry


def _pick_row(results):
    """Pick the winning row from (relation, fixed, row, stale) results.

    Affected beats unknown beats not_affected, then the lowest version
    (unparseable last), then the order the rows were given in.
    """
    best = None
    best_key = None
    for index, result in enumerate(results):
        relation, _fixed, row, _stale = result
        key = (_RELATION_RANK.get(relation, 1), _version_key(row.version), index)
        if best_key is None or key < best_key:
            best_key = key
            best = result
    return best


_KEV_PRODUCTS = frozenset({
    "apple", "ha_other", "nabu_casa", "ring", "unifi_other",
})
_MAX_KEV_NEW = 50
_CAPPED_KINDS = frozenset({
    "kev", "esphome_reading", "zwave_reading", "release_reading",
})
_NEW_ITEM_PREFIXES = (
    "esphome_advisory:", "zwave_js_advisory:", "zwave_js_ui_advisory:",
    "esphome_release:", "zwave_js_release:", "zwave_js_ui_release:",
)
_RELEASE_PROJECTS = (
    # facts key, id project, product, display name, repo
    ("esphome_releases", "esphome", "esphome", "ESPHome", "esphome/esphome"),
    (
        "zwave_js_releases", "zwave_js", "zwave_js", "Z-Wave JS",
        "zwave-js/zwave-js",
    ),
    (
        "zwave_js_ui_releases", "zwave_js_ui", "zwave_js", "Z-Wave JS UI",
        "zwave-js/zwave-js-ui",
    ),
)
_HA_RELEASE_PRODUCTS = ("ha_core", "ha_supervisor", "ha_os")
_HA_RELEASE_NAMES = {
    "ha_core": "Home Assistant Core",
    "ha_supervisor": "Home Assistant Supervisor",
    "ha_os": "Home Assistant Operating System",
}
_HA_RELEASE_REPOS = {
    "ha_core": "core",
    "ha_supervisor": "supervisor",
    "ha_os": "operating-system",
}


def _also_on(also_watch, key):
    """True unless an ``also_watch`` switch is explicitly off.

    Missing switches default on. The core config
    validates the setting before the module runs.
    """
    getter = getattr(also_watch, "get", None)
    if callable(getter):
        return getter(key, True) is True
    return True


def _count_value(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def evaluate(facts, memory, installed, stale_after_hours, now, also_watch=None):
    """Evaluate once: items, problems, wake list, installed and memory."""
    old_items, old_problems, _previous_watch = _memory_parts(memory)
    records = []
    try:
        given = list(installed) if installed is not None else []
    except Exception:
        given = []
    for record in given:
        module_id = getattr(record, "module_id", None)
        if module_id in ("home_assistant", "unifi_wifi"):
            records.append(record)

    first_record = {}
    for record in records:
        first_record.setdefault(record.module_id, record)
    enabled = set(first_record)
    usable = {}
    stale = {}
    for module_id, record in first_record.items():
        usable[module_id] = getattr(record, "problem", None) is None
        stale[module_id] = _is_stale(
            getattr(record, "collected_at", None), now, stale_after_hours
        )

    installed_out = []
    rows_by_product = {}
    device_unmatched = []
    inventories = {}
    for record in records:
        if getattr(record, "problem", None) is not None:
            continue
        inventory = installed_products(record.versions)
        inventories.setdefault(record.module_id, []).append(inventory)
        read_at = record.collected_at
        read_at_text = _fmt(read_at) if read_at is not None else _fmt(now)
        row_stale = stale.get(record.module_id, False)
        for row in inventory.installed:
            installed_out.append(
                {
                    "product": row.product,
                    "model": row.model,
                    "version": row.version,
                    "read_at": read_at_text,
                }
            )
            rows_by_product.setdefault(row.product, []).append((row, row_stale))
        if record.module_id == "unifi_wifi":
            device_unmatched.extend(inventory.unmatched)

    kev_all = None
    if isinstance(facts.get("kev"), dict):
        kev_all = set(facts["kev"].get("all") or [])
    pending = facts.get("pending") or {}
    cves_fact = facts.get("cves") or {}
    hold = False
    backlog = False
    if "unifi_wifi" in enabled:
        for cve_id, waiting in pending.items():
            if not isinstance(waiting, dict):
                continue
            failures = waiting.get("failures")
            runs = waiting.get("runs")
            failures = failures if isinstance(failures, int) else 0
            runs = runs if isinstance(runs, int) else 0
            if cve_id not in cves_fact and failures < 2:
                hold = True
            if runs >= 3:
                backlog = True

    bulletin_groups = {}
    for cve in cves_fact.values():
        if not isinstance(cve, dict) or cve.get("rejected"):
            continue
        bulletin_groups.setdefault(cve.get("bulletin"), []).append(cve)

    potential_blog_ids = {post.get("id") for post in facts.get("blog") or []}
    potential_advisory_ids = set()
    for advisory in facts.get("advisories") or []:
        for product in (advisory.get("products") or {}):
            potential_advisory_ids.add(
                f"ha_advisory:{advisory.get('id')}:{product}"
            )

    candidates = []
    new_items = {}
    ha_usable = usable.get("home_assistant", False)
    ha_stale = stale.get("home_assistant", False)
    core_rows = rows_by_product.get("ha_core") or []
    core_version = core_rows[0][0].version if core_rows else None
    core_usable_version = bool(
        ha_usable and not ha_stale and core_rows and core_version is not None
    )

    # Blog posts: unacknowledged ones need reading; acknowledged ones
    # with a fixed version are compared like any other item.
    if "home_assistant" in enabled:
        for post in facts.get("blog") or []:
            post_id = post.get("id")
            prev = old_items.get(post_id)
            if not isinstance(prev, dict):
                prev = None
            blog_fixed = prev.get("blog_fixed") if prev else None
            blog_acked = bool(prev.get("blog_acked")) if prev else False
            acked_now = bool(prev and prev.get("acked_at") is not None)
            if acked_now or (blog_acked and blog_fixed is not None):
                if not ha_usable or blog_fixed is None or not core_rows:
                    continue
                results = []
                for row, row_stale in core_rows:
                    effective = None if row_stale else row.version
                    relation, fixed = compare_below(effective, blog_fixed)
                    results.append((relation, fixed, row, row_stale))
                relation, fixed, row, row_stale = _pick_row(results)
                version_usable = bool(
                    not row_stale and row.version is not None
                )
                if relation == "not_affected":
                    new_items[post_id] = _closed_entry(
                        prev,
                        {
                            "blog_fixed": blog_fixed,
                            "blog_acked": True,
                            "installed_version": row.version,
                            "version_usable": version_usable,
                        },
                    )
                    continue
                candidates.append(
                    {
                        "kind": "compared",
                        "module": "home_assistant",
                        "id": post_id,
                        "product": "ha_core",
                        "title": post.get("title"),
                        "url": post.get("url"),
                        "published_at": post.get("published_at"),
                        "installed_version": row.version,
                        "fixed_version": fixed,
                        "fixed_source": "muse_read" if fixed else None,
                        "relation": relation,
                        "needs_reading": False,
                        "severity": None,
                        "known_exploited": None,
                        "cves": [],
                        "cve_count": 0,
                        "version_usable": version_usable,
                        "blog_fixed": blog_fixed,
                        "blog_acked": True,
                    }
                )
            else:
                candidates.append(
                    {
                        "kind": "blog_reading",
                        "module": "home_assistant",
                        "id": post_id,
                        "product": "ha_core",
                        "title": post.get("title"),
                        "url": post.get("url"),
                        "published_at": post.get("published_at"),
                        "installed_version": core_version,
                        "fixed_version": None,
                        "fixed_source": None,
                        "relation": "unknown",
                        "needs_reading": True,
                        "severity": None,
                        "known_exploited": None,
                        "cves": [],
                        "cve_count": 0,
                        "version_usable": core_usable_version,
                        "blog_fixed": blog_fixed,
                        "blog_acked": blog_acked,
                    }
                )

    # Home Assistant advisories, one item per advisory and product.
    if ha_usable:
        for advisory in facts.get("advisories") or []:
            for product, ranges in (advisory.get("products") or {}).items():
                rows = rows_by_product.get(product) or []
                if not rows:
                    continue
                item_id = f"ha_advisory:{advisory.get('id')}:{product}"
                results = []
                for row, row_stale in rows:
                    effective = None if row_stale else row.version
                    relation, fixed = compare_ranges(effective, ranges)
                    results.append((relation, fixed, row, row_stale))
                relation, fixed, row, row_stale = _pick_row(results)
                cve_id = advisory.get("cve")
                if cve_id is None:
                    known_exploited = None
                    cve_list = []
                elif kev_all is None:
                    known_exploited = None
                    cve_list = [cve_id]
                else:
                    known_exploited = cve_id in kev_all
                    cve_list = [cve_id]
                version_usable = bool(not row_stale and row.version is not None)
                if relation == "not_affected":
                    new_items[item_id] = _closed_entry(
                        old_items.get(item_id),
                        {
                            "severity": advisory.get("severity"),
                            "known_exploited": known_exploited,
                            "installed_version": row.version,
                            "version_usable": version_usable,
                        },
                    )
                    continue
                candidates.append(
                    {
                        "kind": "compared",
                        "module": "home_assistant",
                        "id": item_id,
                        "product": product,
                        "title": advisory.get("title"),
                        "url": advisory.get("url"),
                        "published_at": advisory.get("published_at"),
                        "installed_version": row.version,
                        "fixed_version": fixed,
                        "fixed_source": "vendor" if fixed else None,
                        "relation": relation,
                        "needs_reading": False,
                        "severity": advisory.get("severity"),
                        "known_exploited": known_exploited,
                        "cves": cve_list,
                        "cve_count": len(cve_list),
                        "version_usable": version_usable,
                    }
                )

    # UniFi: one item per bulletin and product, from the row shown.
    if usable.get("unifi_wifi", False):
        for bulletin, bulletin_cves in bulletin_groups.items():
            sorted_cves = sorted(
                bulletin_cves, key=lambda cve: str(cve.get("id"))
            )
            title = sorted_cves[0].get("title") if sorted_cves else None
            url = None
            for cve in sorted_cves:
                if cve.get("url") is not None:
                    url = cve.get("url")
                    break
            published_values = [
                cve.get("published_at")
                for cve in bulletin_cves
                if cve.get("published_at") is not None
            ]
            published = min(published_values) if published_values else None
            for product in _UNIFI_PRODUCTS:
                rows = rows_by_product.get(product) or []
                if not rows:
                    continue
                item_id = f"unifi:{bulletin}:{product}"
                row_results = []
                for row, row_stale in rows:
                    effective = None if row_stale else row.version
                    per_cve = []
                    for cve in bulletin_cves:
                        entry_results = []
                        for product_entry in cve.get("products") or []:
                            if not isinstance(product_entry, dict):
                                continue
                            if cve_matches(product_entry.get("name"), row):
                                entry_results.append(
                                    compare_cve(
                                        effective,
                                        product_entry.get("versions"),
                                    )
                                )
                        if not entry_results:
                            continue
                        if any(rel == "affected" for rel, _fix in entry_results):
                            win = "affected"
                        elif any(rel == "unknown" for rel, _fix in entry_results):
                            win = "unknown"
                        else:
                            win = "not_affected"
                        fixes = [
                            (parse_version(fix), fix)
                            for rel, fix in entry_results
                            if rel == win and fix is not None
                        ]
                        best_fix = _highest_fix(fixes)
                        per_cve.append(
                            {
                                "id": cve.get("id"),
                                "relation": win,
                                "fixed": best_fix[1] if best_fix else None,
                                "severity": cve.get("severity"),
                            }
                        )
                    if not per_cve:
                        continue
                    if any(pc["relation"] == "affected" for pc in per_cve):
                        row_relation = "affected"
                    elif any(pc["relation"] == "unknown" for pc in per_cve):
                        row_relation = "unknown"
                    else:
                        row_relation = "not_affected"
                    row_fixes = [
                        (parse_version(pc["fixed"]), pc["fixed"])
                        for pc in per_cve
                        if pc["relation"] == row_relation
                        and pc["fixed"] is not None
                    ]
                    best_row_fix = _highest_fix(row_fixes)
                    row_results.append(
                        {
                            "row": row,
                            "stale": row_stale,
                            "relation": row_relation,
                            "fixed": best_row_fix[1] if best_row_fix else None,
                            "cves": [
                                pc
                                for pc in per_cve
                                if pc["relation"] != "not_affected"
                            ],
                        }
                    )
                if not row_results:
                    continue
                best_index = None
                best_key = None
                for index, result in enumerate(row_results):
                    key = (
                        _RELATION_RANK[result["relation"]],
                        _version_key(result["row"].version),
                        index,
                    )
                    if best_key is None or key < best_key:
                        best_key = key
                        best_index = index
                winning = row_results[best_index]
                row = winning["row"]
                version_usable = bool(
                    not winning["stale"] and row.version is not None
                )
                if winning["relation"] == "not_affected":
                    new_items[item_id] = _closed_entry(
                        old_items.get(item_id),
                        {
                            "severity": _highest_severity(
                                pc["severity"] for pc in winning["cves"]
                            ),
                            "known_exploited": None,
                            "installed_version": row.version,
                            "version_usable": version_usable,
                        },
                    )
                    continue
                shown_cves = winning["cves"]
                cve_ids = sorted(
                    pc["id"] for pc in shown_cves if isinstance(pc["id"], str)
                )
                if kev_all is None:
                    known_exploited = None
                else:
                    known_exploited = any(
                        cve_id in kev_all for cve_id in cve_ids
                    )
                candidates.append(
                    {
                        "kind": "compared",
                        "module": "unifi_wifi",
                        "id": item_id,
                        "product": product,
                        "title": title,
                        "url": url,
                        "published_at": published,
                        "installed_version": row.version,
                        "fixed_version": winning["fixed"],
                        "fixed_source": "vendor" if winning["fixed"] else None,
                        "relation": winning["relation"],
                        "needs_reading": False,
                        "severity": _highest_severity(
                            pc["severity"] for pc in shown_cves
                        ),
                        "known_exploited": known_exploited,
                        "cves": cve_ids[:50],
                        "cve_count": len(cve_ids),
                        "version_usable": version_usable,
                    }
                )

    # Newer HA release: ha_release:<product>:<version> items
    # (coverage section 4.2). An item shows only when the save is
    # usable and fresh, the installed version is plain, a stable
    # version is known, and the installed one is lower. When the
    # two versions cannot be compared now, nothing shows and
    # everything remembered is kept, so the item comes back as
    # waiting or reminder rather than new. When they can be
    # compared, an unacknowledged item for another version is
    # forgotten, as is the current one once the home has caught up
    # or the stable version went back. Acknowledged ids are always
    # remembered for exactly 400 days from the ack; switching
    # home_assistant off forgets unacknowledged items.
    try:
        ha_now_utc = now.astimezone(timezone.utc)
    except Exception:
        ha_now_utc = now
    ha_stable_facts = facts.get("ha_stable") if isinstance(facts, dict) else None
    if not isinstance(ha_stable_facts, dict):
        ha_stable_facts = {}
    ha_can_compare = {}
    for product in _HA_RELEASE_PRODUCTS:
        stable_text = ha_stable_facts.get(product)
        stable_tuple = parse_version(stable_text)
        rows = rows_by_product.get(product) or []
        can = bool(
            ha_usable
            and rows
            and stable_tuple is not None
            and not rows[0][1]
            and parse_version(rows[0][0].version) is not None
        )
        ha_can_compare[product] = can
        if not can:
            continue
        row = rows[0][0]
        if parse_version(row.version) >= stable_tuple:
            continue
        # Acknowledged means done: no longer listed (section 5.2).
        prev = old_items.get(f"ha_release:{product}:{stable_text}")
        ack_dt = _parse(prev.get("acked_at")) if isinstance(prev, dict) else None
        if ack_dt is not None and ha_now_utc - ack_dt <= timedelta(days=400):
            continue
        candidates.append(
            {
                "kind": "ha_release",
                "module": "home_assistant",
                "id": f"ha_release:{product}:{stable_text}",
                "product": product,
                "title": f"{_HA_RELEASE_NAMES[product]} {stable_text}",
                "url": (
                    "https://github.com/home-assistant/"
                    f"{_HA_RELEASE_REPOS[product]}"
                    f"/releases/tag/{stable_text}"
                ),
                "published_at": None,
                "installed_version": row.version,
                "fixed_version": None,
                "fixed_source": None,
                "relation": "unknown",
                "needs_reading": True,
                "severity": None,
                "known_exploited": None,
                "cves": [],
                "cve_count": 0,
                "version_usable": True,
            }
        )
    for old_id in list(old_items):
        if not isinstance(old_id, str) or not old_id.startswith("ha_release:"):
            continue
        prev = old_items.get(old_id)
        if not isinstance(prev, dict):
            continue
        parts = old_id.split(":", 2)
        old_product = parts[1] if len(parts) == 3 else None
        if prev.get("acked_at") is not None:
            ack_dt = _parse(prev.get("acked_at"))
            if ack_dt is not None:
                try:
                    ack_age = ha_now_utc - ack_dt
                except Exception:
                    ack_age = timedelta(0)
                if ack_age > timedelta(days=400):
                    # The 400 days are up: forget it, so a version
                    # that returns later is new again.
                    old_items[old_id] = None
                    continue
            new_items[old_id] = prev
            continue
        if "home_assistant" not in enabled:
            continue
        if old_product not in _HA_RELEASE_PRODUCTS:
            continue
        if ha_can_compare.get(old_product):
            continue
        new_items[old_id] = prev

    # ESPHome and Z-Wave JS (coverage sections 3, 4.3 to 4.5).
    # ESPHome rows are compared like Home Assistant advisories when
    # a row exists; otherwise its advisories are items to read.
    # Z-Wave JS is never compared. Items to read are only created
    # when recent, stay past day 30 until acknowledged or closed,
    # and are not listed at all after an ack (400 days remembered).
    watch = community_watch(records, also_watch, memory)
    esphome_watched = watch.get("esphome") is True
    zwave_watched = watch.get("zwave_js") is True
    esp_rows = rows_by_product.get("esphome") or []

    def _prev_for(item_id):
        prev = old_items.get(item_id)
        if not isinstance(prev, dict):
            return None, False
        if prev.get("acked_at") is not None:
            ack_dt = _parse(prev.get("acked_at"))
            if ack_dt is not None:
                try:
                    ack_age = ha_now_utc - ack_dt
                except Exception:
                    ack_age = timedelta(0)
                if ack_age > timedelta(days=400):
                    old_items[item_id] = None
                    return None, False
            return prev, True
        return prev, False

    def _is_recent(published_dt):
        if published_dt is None:
            return False
        try:
            return (ha_now_utc.date() - published_dt.date()).days <= 30
        except Exception:
            return False

    def _facts_too_old(published_dt):
        if published_dt is None:
            return False
        try:
            return (ha_now_utc - published_dt) > timedelta(days=400)
        except Exception:
            return False

    def _reading_known(cve_id):
        if cve_id is None:
            return None, []
        if kev_all is None:
            return None, [cve_id]
        return cve_id in kev_all, [cve_id]

    if esphome_watched:
        for advisory in facts.get("esphome_advisories") or []:
            if not isinstance(advisory, dict):
                continue
            ghsa_id = advisory.get("id")
            if not isinstance(ghsa_id, str):
                continue
            item_id = f"esphome_advisory:{ghsa_id}"
            published_dt = _parse(advisory.get("published_at"))
            if esp_rows and ha_usable:
                ranges = advisory.get("ranges") or []
                results = []
                for row, row_stale in esp_rows:
                    effective = None if row_stale else row.version
                    relation, fixed = compare_ranges(effective, ranges)
                    results.append((relation, fixed, row, row_stale))
                relation, fixed, row, row_stale = _pick_row(results)
                version_usable = bool(
                    not row_stale and row.version is not None
                )
                if relation == "not_affected":
                    new_items[item_id] = _closed_entry(
                        old_items.get(item_id),
                        {
                            "severity": advisory.get("severity"),
                            "known_exploited": _reading_known(
                                advisory.get("cve"))[0],
                            "installed_version": row.version,
                            "version_usable": version_usable,
                        },
                    )
                    continue
                prev_raw = old_items.get(item_id)
                if (
                    isinstance(prev_raw, dict)
                    and prev_raw.get("acked_at") is not None
                    and prev_raw.get("last_needs_reading")
                    and relation != "affected"
                ):
                    # Acknowledged while it was an item to read: not
                    # listed again unless a row proves it affected.
                    _prev, _acked = _prev_for(item_id)
                    if _prev is not None:
                        new_items[item_id] = _prev
                    continue
                known_exploited, cve_list = _reading_known(
                    advisory.get("cve"))
                candidates.append(
                    {
                        "kind": "compared",
                        "module": "home_assistant",
                        "id": item_id,
                        "product": "esphome",
                        "title": advisory.get("title"),
                        "url": advisory.get("url"),
                        "published_at": advisory.get("published_at"),
                        "installed_version": row.version,
                        "fixed_version": fixed,
                        "fixed_source": "vendor" if fixed else None,
                        "relation": relation,
                        "needs_reading": False,
                        "severity": advisory.get("severity"),
                        "known_exploited": known_exploited,
                        "cves": cve_list,
                        "cve_count": len(cve_list),
                        "version_usable": version_usable,
                    }
                )
                continue
            prev, acked_recent = _prev_for(item_id)
            if acked_recent:
                new_items[item_id] = prev
                continue
            if prev is not None and prev.get("closed"):
                new_items[item_id] = prev
                continue
            if (
                prev is not None
                and not prev.get("last_needs_reading")
                and not _is_recent(published_dt)
            ):
                # Compared before, the row has gone, and it is too old
                # to become an item to read: remembered as it was.
                new_items[item_id] = prev
                continue
            if published_dt is None or _facts_too_old(published_dt):
                continue
            if prev is None and not _is_recent(published_dt):
                continue
            known_exploited, cve_list = _reading_known(advisory.get("cve"))
            candidates.append(
                {
                    "kind": "esphome_reading",
                    "module": "home_assistant",
                    "id": item_id,
                    "product": "esphome",
                    "title": advisory.get("title"),
                    "url": advisory.get("url"),
                    "published_at": advisory.get("published_at"),
                    "installed_version": None,
                    "fixed_version": None,
                    "fixed_source": None,
                    "relation": "unknown",
                    "needs_reading": True,
                    "severity": advisory.get("severity"),
                    "known_exploited": known_exploited,
                    "cves": cve_list,
                    "cve_count": len(cve_list),
                    "version_usable": False,
                }
            )

    if zwave_watched:
        for facts_key, prefix in (
            ("zwave_js_advisories", "zwave_js_advisory"),
            ("zwave_js_ui_advisories", "zwave_js_ui_advisory"),
        ):
            for advisory in facts.get(facts_key) or []:
                if not isinstance(advisory, dict):
                    continue
                ghsa_id = advisory.get("id")
                if not isinstance(ghsa_id, str):
                    continue
                item_id = f"{prefix}:{ghsa_id}"
                published_dt = _parse(advisory.get("published_at"))
                prev, acked_recent = _prev_for(item_id)
                if acked_recent:
                    new_items[item_id] = prev
                    continue
                if prev is not None and prev.get("closed"):
                    new_items[item_id] = prev
                    continue
                if published_dt is None or _facts_too_old(published_dt):
                    continue
                if prev is None and not _is_recent(published_dt):
                    continue
                known_exploited, cve_list = _reading_known(
                    advisory.get("cve"))
                candidates.append(
                    {
                        "kind": "zwave_reading",
                        "module": "home_assistant",
                        "id": item_id,
                        "product": "zwave_js",
                        "title": advisory.get("title"),
                        "url": advisory.get("url"),
                        "published_at": advisory.get("published_at"),
                        "installed_version": None,
                        "fixed_version": None,
                        "fixed_source": None,
                        "relation": "unknown",
                        "needs_reading": True,
                        "severity": advisory.get("severity"),
                        "known_exploited": known_exploited,
                        "cves": cve_list,
                        "cve_count": len(cve_list),
                        "version_usable": False,
                    }
                )

    for facts_key, project, product, display, repo in _RELEASE_PROJECTS:
        if project == "esphome" and not esphome_watched:
            continue
        if project != "esphome" and not zwave_watched:
            continue
        for release in facts.get(facts_key) or []:
            if not isinstance(release, dict):
                continue
            tag = release.get("tag")
            version_text = release.get("version")
            release_tuple = parse_version(version_text)
            if not isinstance(tag, str) or release_tuple is None:
                continue
            item_id = f"{project}_release:{tag}"
            published_dt = _parse(release.get("published_at"))
            prev, acked_recent = _prev_for(item_id)
            installed_version = None
            suppressed = False
            if project == "esphome" and esp_rows:
                plain_rows = [
                    (parse_version(row.version), row.version)
                    for row, _stale in esp_rows
                    if parse_version(row.version) is not None
                ]
                if plain_rows:
                    lowest_tuple, lowest_text = plain_rows[0]
                    for cand_tuple, cand_text in plain_rows[1:]:
                        if cand_tuple < lowest_tuple:
                            lowest_tuple, lowest_text = cand_tuple, cand_text
                    installed_version = lowest_text
                suppressed = all(
                    parse_version(row.version) is not None
                    and not row_stale
                    and parse_version(row.version) >= release_tuple
                    for row, row_stale in esp_rows
                )
            if suppressed:
                if acked_recent:
                    new_items[item_id] = prev
                continue
            if acked_recent:
                new_items[item_id] = prev
                continue
            if prev is not None and prev.get("closed"):
                new_items[item_id] = prev
                continue
            if published_dt is None or _facts_too_old(published_dt):
                continue
            if prev is None and not _is_recent(published_dt):
                continue
            candidates.append(
                {
                    "kind": "release_reading",
                    "module": "home_assistant",
                    "id": item_id,
                    "product": product,
                    "title": f"{display} {version_text}",
                    "url": (
                        f"https://github.com/{repo}/releases/tag/{tag}"
                    ),
                    "published_at": release.get("published_at"),
                    "installed_version": installed_version,
                    "fixed_version": None,
                    "fixed_source": None,
                    "relation": "unknown",
                    "needs_reading": True,
                    "severity": None,
                    "known_exploited": None,
                    "cves": [],
                    "cve_count": 0,
                    "version_usable": False,
                }
            )

    # Exploited flaws: kev:<CVE id> items (coverage sections 4.1
    # and 5.2). An item exists once it has appeared while recent,
    # even if only listed, and then stays past day 30 until it
    # closes or is acknowledged. Closing without an ack forgets
    # it; an acked id is remembered, unlisted, for 400 days.
    try:
        now_utc = now.astimezone(timezone.utc)
    except Exception:
        now_utc = now
    kev_facts = facts.get("kev") if isinstance(facts, dict) else None
    vendor_by_id = {}
    if isinstance(kev_facts, dict) and isinstance(
        kev_facts.get("vendors"), list
    ):
        for vendor_fact in kev_facts["vendors"]:
            if not isinstance(vendor_fact, dict):
                continue
            vendor_id = vendor_fact.get("id")
            if not isinstance(vendor_id, str):
                continue
            if vendor_fact.get("product") not in _KEV_PRODUCTS:
                continue
            vendor_by_id.setdefault(vendor_id, vendor_fact)

    def kev_watched(vendor_product):
        if vendor_product == "unifi_other":
            return "unifi_wifi" in enabled
        if vendor_product == "ha_other":
            return "home_assistant" in enabled
        return _also_on(also_watch, vendor_product)

    unifi_rows_all = []
    for _product in _UNIFI_PRODUCTS:
        unifi_rows_all.extend(rows_by_product.get(_product) or [])
    unifi_unmatched_home = any(
        bool(getattr(inventory, "unmatched", ()))
        or getattr(inventory, "console_known", None) is False
        for inventory in inventories.get("unifi_wifi") or []
    )

    def kev_eligibility(cve_id, vendor_product):
        """Return (mode, severity): item, close or wait."""
        if vendor_product == "ha_other":
            for advisory in facts.get("advisories") or []:
                if not isinstance(advisory, dict):
                    continue
                if advisory.get("cve") != cve_id:
                    continue
                for adv_product in advisory.get("products") or {}:
                    if rows_by_product.get(adv_product):
                        return "close", None
            return "item", None
        if vendor_product != "unifi_other":
            return "item", None
        record = cves_fact.get(cve_id)
        if not isinstance(record, dict):
            record = None
        severity = None
        if record is not None and record.get("severity") in _SEVERITY_RANK:
            severity = record["severity"]
        if record is not None and record.get("rejected") is True:
            return "close", None
        if not usable.get("unifi_wifi", False):
            return "item", severity
        if record is not None:
            names = [
                entry["name"]
                for entry in record.get("products") or []
                if isinstance(entry, dict)
                and isinstance(entry.get("name"), str)
            ]
            # A record that names no product can't be ruled out either.
            if not names or any(
                cve_name_status(name) in ("unknown", "not_watched")
                for name in names
            ):
                return "item", severity
            if any(
                cve_matches(name, row)
                for name in names
                for row, _stale in unifi_rows_all
            ):
                return "close", None
            if unifi_unmatched_home:
                return "item", severity
            return "close", None
        waiting = pending.get(cve_id) if isinstance(pending, dict) else None
        failures = (
            _count_value(waiting.get("failures"))
            if isinstance(waiting, dict)
            else 0
        )
        runs = (
            _count_value(waiting.get("runs"))
            if isinstance(waiting, dict)
            else 0
        )
        if failures >= 2 or runs >= 3:
            return "item", None
        return "wait", None

    kev_ids = set(vendor_by_id)
    for old_id in old_items:
        if isinstance(old_id, str) and old_id.startswith("kev:"):
            kev_ids.add(old_id[4:])
    for cve_id in sorted(kev_ids):
        item_id = f"kev:{cve_id}"
        prev = old_items.get(item_id)
        if not isinstance(prev, dict):
            prev = None
        ack_dt = _parse(prev.get("acked_at")) if prev else None
        if prev is not None and prev.get("acked_at") is not None and ack_dt is not None:
            try:
                ack_age = now_utc - ack_dt
            except Exception:
                ack_age = timedelta(0)
            if ack_age <= timedelta(days=400):
                new_items[item_id] = copy.deepcopy(prev)
                continue
            prev = None
            old_items[item_id] = None
        vendor_fact = vendor_by_id.get(cve_id)
        if vendor_fact is None:
            # Gone from the list. Remember an unanswered alert, unlisted,
            # so an entry that comes back keeps its reminders and is not
            # held to the 30-day rule again.
            woke_dt = _parse(prev.get("woke_at")) if prev else None
            if woke_dt is not None and (
                now_utc - woke_dt <= timedelta(days=400)
            ):
                new_items[item_id] = copy.deepcopy(prev)
            continue
        vendor_product = vendor_fact.get("product")
        if not kev_watched(vendor_product):
            continue
        published_dt = _parse(vendor_fact.get("published_at"))
        if published_dt is None:
            continue
        try:
            facts_age = now_utc - published_dt
        except Exception:
            continue
        if facts_age > timedelta(days=400):
            continue
        mode, severity = kev_eligibility(cve_id, vendor_product)
        if mode == "wait":
            if prev is not None:
                new_items[item_id] = copy.deepcopy(prev)
            continue
        if mode == "close":
            continue
        if prev is None and (
            now_utc.date() - published_dt.date()
        ).days > 30:
            continue
        title = vendor_fact.get("title")
        if not isinstance(title, str) or not title:
            title = cve_id
        url = vendor_fact.get("url")
        if not isinstance(url, str):
            url = None
        candidates.append(
            {
                "kind": "kev",
                "module": "kev",
                "id": item_id,
                "product": vendor_product,
                "title": title,
                "url": url,
                "published_at": vendor_fact.get("published_at"),
                "installed_version": None,
                "fixed_version": None,
                "fixed_source": None,
                "relation": "unknown",
                "needs_reading": True,
                "severity": severity,
                "known_exploited": True,
                "cves": [cve_id],
                "cve_count": 1,
                "version_usable": False,
            }
        )

    items = []
    kind_by_id = {}
    for candidate in candidates:
        item, entry = _place_candidate(
            candidate, old_items.get(candidate["id"]), now, hold
        )
        items.append(item)
        kind_by_id[candidate["id"]] = candidate.get("kind")
        new_items[candidate["id"]] = entry

    # Coverage section 5.1: at most 50 new kev: items and new items
    # to read start waking Muse in one check, oldest first. The
    # rest are listed, with no wake time recorded, and wake on a
    # later check. Reminders, ha_release: items, blog posts, and
    # compared ESPHome advisories do not count towards the limit.
    kev_new = [
        (item, new_items[item["id"]])
        for item in items
        if kind_by_id.get(item["id"]) in _CAPPED_KINDS
        and item["status"] == "new"
    ]
    kev_new.sort(
        key=lambda pair: (pair[0]["published_at"] or "", pair[0]["id"])
    )
    for item, entry in kev_new[_MAX_KEV_NEW:]:
        item["status"] = "listed"
        entry["woke_at"] = None

    # Preserve remembered items that could not be compared this run:
    # their module is off, has no usable save, or has no row for the
    # product. Items whose facts have gone are dropped.
    for item_id, entry in old_items.items():
        if item_id in new_items:
            continue
        if item_id in potential_blog_ids:
            new_items[item_id] = entry
        elif item_id in potential_advisory_ids:
            product = str(item_id).rsplit(":", 1)[-1]
            if (
                "home_assistant" not in enabled
                or not ha_usable
                or product not in rows_by_product
            ):
                new_items[item_id] = entry
        elif isinstance(item_id, str) and item_id.startswith(
            _NEW_ITEM_PREFIXES
        ):
            if isinstance(entry, dict) and entry.get("acked_at") is not None:
                ack_dt = _parse(entry.get("acked_at"))
                if ack_dt is None:
                    new_items[item_id] = entry
                else:
                    try:
                        ack_age = ha_now_utc - ack_dt
                    except Exception:
                        ack_age = timedelta(0)
                    if ack_age <= timedelta(days=400):
                        new_items[item_id] = entry
        elif isinstance(item_id, str) and item_id.startswith("unifi:"):
            parts = item_id.split(":", 2)
            bulletin = parts[1] if len(parts) == 3 else None
            product = parts[2] if len(parts) == 3 else None
            if bulletin in bulletin_groups and (
                "unifi_wifi" not in enabled
                or not usable.get("unifi_wifi", False)
                or product not in rows_by_product
            ):
                new_items[item_id] = entry

    # Problems (spec section 5.5).
    current_problems = {}

    def add_problem(code, subject):
        problem_id = f"problem:{code}:{subject}"
        if problem_id in current_problems:
            return
        since = None
        old = old_problems.get(problem_id)
        if isinstance(old, dict) and isinstance(old.get("since"), str):
            since = old["since"]
        current_problems[problem_id] = {
            "id": problem_id,
            "code": code,
            "subject": subject,
            "since": since if since is not None else _fmt(now),
        }

    for source in facts.get("failing") or []:
        add_problem("source_failing", source)
    for module_id in ("home_assistant", "unifi_wifi"):
        record = first_record.get(module_id)
        if record is None:
            continue
        problem = getattr(record, "problem", None)
        if problem == "missing":
            add_problem("versions_missing", module_id)
        elif problem == "unreadable":
            add_problem("versions_unreadable", module_id)
        elif problem is None and stale.get(module_id, False):
            add_problem("versions_stale", module_id)
    unifi_inventories = inventories.get("unifi_wifi") or []
    if unifi_inventories and unifi_inventories[0].console_known is False:
        add_problem("model_unknown", "unifi_wifi")
    if backlog:
        add_problem("cve_backlog", "cve")

    problems_out = [current_problems[key] for key in sorted(current_problems)]
    new_problem_ids = sorted(
        pid for pid in current_problems if pid not in old_problems
    )
    problems_memory = {
        pid: {"since": problem["since"]}
        for pid, problem in current_problems.items()
    }

    # Unmatched: device models first, then unknown CVE product names.
    unmatched = []
    seen_unmatched = set()
    for name in device_unmatched:
        if name not in seen_unmatched and len(unmatched) < 50:
            seen_unmatched.add(name)
            unmatched.append(name)
    for cve in cves_fact.values():
        if len(unmatched) >= 50:
            break
        if not isinstance(cve, dict) or cve.get("rejected"):
            continue
        for product_entry in cve.get("products") or []:
            if len(unmatched) >= 50:
                break
            if not isinstance(product_entry, dict):
                continue
            name = product_entry.get("name")
            if (
                isinstance(name, str)
                and name not in seen_unmatched
                and cve_name_status(name) == "unknown"
            ):
                seen_unmatched.add(name)
                unmatched.append(name)

    not_watched = {"ha_phone_apps"}
    if not esphome_watched:
        not_watched.add("esphome")
    if not zwave_watched:
        not_watched.add("zwave_js")
    exploited_only = set()
    for also_key in ("apple", "nabu_casa", "ring"):
        if _also_on(also_watch, also_key):
            exploited_only.add(also_key)
        else:
            not_watched.add(also_key)
    if "unifi_wifi" in enabled:
        exploited_only.update(
            {
                "unifi_access",
                "unifi_connect",
                "unifi_other_devices",
                "unifi_protect",
                "unifi_talk",
            }
        )
    if "home_assistant" not in enabled:
        not_watched.add("home_assistant")
    if "unifi_wifi" not in enabled:
        not_watched.add("unifi")

    items.sort(key=lambda item: item["id"])
    items.sort(key=lambda item: item["published_at"] or "", reverse=True)
    items.sort(
        key=lambda item: 0 if item["status"] in ("new", "reminder") else 1
    )
    wake = [
        item["id"]
        for item in items
        if item["status"] in ("new", "reminder")
    ]
    wake.extend(new_problem_ids)

    new_memory = {
        "items": new_items,
        "problems": problems_memory,
        "community_watch": {
            "esphome": esphome_watched,
            "zwave_js": zwave_watched,
        },
    }
    return Evaluation(
        wake=wake,
        items=items,
        problems=problems_out,
        installed=installed_out,
        not_watched=sorted(not_watched),
        unmatched=unmatched,
        memory=new_memory,
        exploited_only=sorted(exploited_only),
    )


def acknowledge(memory, item_id, outcome, fixed_version, now):
    """Record that Muse dealt with an item, or return None if untracked.

    Raises ValueError for a bad outcome, for a fixed version sent for
    anything but a blog post, or for a fixed version that is not a
    plain version. Never modifies ``memory``.
    """
    if outcome not in ("told_owner", "no_action"):
        raise ValueError("outcome must be told_owner or no_action")
    is_blog = isinstance(item_id, str) and item_id.startswith("ha_blog:")
    if fixed_version is not None:
        if not is_blog:
            raise ValueError("fixed_version is only accepted for blog posts")
        if parse_version(fixed_version) is None:
            raise ValueError("fixed_version must be a plain version")

    items, problems, watch = _memory_parts(memory)
    entry = items.get(item_id)
    if not isinstance(entry, dict):
        return None
    if entry.get("closed"):
        return None
    if entry.get("relation") not in ("affected", "unknown"):
        return None

    if is_blog:
        effective_fixed = fixed_version
        if effective_fixed is None:
            effective_fixed = entry.get("blog_fixed")
        if effective_fixed is not None:
            if not entry.get("last_version_usable") or (
                entry.get("last_installed_version") is None
            ):
                relation = "unknown"
            else:
                relation = compare_below(
                    entry.get("last_installed_version"), effective_fixed
                )[0]
            needs_reading = False
        else:
            relation = "unknown"
            needs_reading = bool(entry.get("last_needs_reading"))
        snapshot_fixed = effective_fixed
    else:
        effective_fixed = None
        relation = entry.get("relation")
        needs_reading = bool(entry.get("last_needs_reading"))
        snapshot_fixed = entry.get("last_fixed")

    acked_at = _fmt(now)
    entry["acked_at"] = acked_at
    entry["ack_facts"] = {
        "relation": relation,
        "fixed_version": snapshot_fixed,
        "severity": entry.get("last_severity"),
        "known_exploited": entry.get("last_known_exploited"),
        "needs_reading": needs_reading,
    }
    if is_blog:
        entry["blog_acked"] = True
        if fixed_version is not None:
            entry["blog_fixed"] = fixed_version

    new_memory = {
        "items": items,
        "problems": problems,
        "community_watch": watch,
    }
    record = {
        "id": item_id,
        "outcome": outcome,
        "relation": relation,
        "acked_at": acked_at,
    }
    return (new_memory, record)
