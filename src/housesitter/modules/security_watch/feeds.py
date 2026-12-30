"""Feed parsers for security_watch (spec sections 2, 4.1, 5).

Pure functions: already-downloaded data in, plain facts out. No I/O.
Feeds are untrusted: no function raises for any input value or modifies
its input. Host checks use a strict shape check instead of urllib,
which the module import lint forbids.
"""

from __future__ import annotations

import re
import unicodedata
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from typing import NamedTuple

from .products import advisory_product, normalise_name
from .versions import parse_version


class Parsed(NamedTuple):
    """One parsed feed: normalised records plus a count of skipped records."""

    records: object
    skipped: int


_CVE_RE = re.compile(r"CVE-[0-9]{4}-[0-9]{4,12}")
_GHSA_RE = re.compile(r"GHSA-[a-z0-9]{4}-[a-z0-9]{4}-[a-z0-9]{4}")
_STAMP_RE = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})"
    r"(?:\.[0-9]{1,9})?(Z|[+-][0-9]{2}:[0-9]{2})?"
)
_ENCODING_RE = re.compile(r"""\s+encoding\s*=\s*("[^"]*"|'[^']*')""")
_ATOM = "{http://www.w3.org/2005/Atom}"
_HOSTS = ("home-assistant.io", "github.com", "ui.com")
_SEVERITIES = ("low", "medium", "high", "critical")
_SEVERITY_RANK = {name: rank for rank, name in enumerate(_SEVERITIES)}
_BLOG_PATH_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._/-"
)
_BULLETIN_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"
)


def _is_full_cve(value):
    return isinstance(value, str) and _CVE_RE.fullmatch(value) is not None


def _host_ok(host, bases):
    if not host:
        return False
    matched = False
    for base in bases:
        if host == base or host.endswith("." + base):
            matched = True
            break
    if not matched:
        return False
    for label in host.split("."):
        if not label:
            return False
        for char in label:
            if not ("a" <= char <= "z" or "0" <= char <= "9" or char == "-"):
                return False
    return True


def _printable_ascii(value):
    for char in value:
        code = ord(char)
        if code < 0x21 or code > 0x7E or char == "\\":
            return False
    return True


def _authority(rest):
    end = len(rest)
    for sep in ("/", "?", "#"):
        index = rest.find(sep)
        if index != -1 and index < end:
            end = index
    return rest[:end], end


def safe_url(value, hosts=_HOSTS):
    """Return ``value`` unchanged if it is an allowed https URL, else None.

    Allowed: at most 300 characters, ``https://``, lowercase host equal
    to or a subdomain of one in ``hosts`` (home-assistant.io, github.com
    and ui.com unless the caller names its own), no
    port, no userinfo, printable ASCII only with no spaces or
    backslashes. Query, fragment and a missing path are fine.
    """
    try:
        if not isinstance(value, str):
            return None
        if len(value) > 300 or not value:
            return None
        if not _printable_ascii(value):
            return None
        if not value.startswith("https://"):
            return None
        host, _end = _authority(value[8:])
        if not host or "@" in host or ":" in host:
            return None
        if not _host_ok(host, hosts):
            return None
        return value
    except Exception:
        return None


def _ui_http_url(value):
    """True if value is an http(s) URL on ui.com with no port/userinfo."""
    try:
        if not isinstance(value, str) or not value:
            return False
        if not _printable_ascii(value):
            return False
        if value.startswith("http://"):
            rest = value[7:]
        elif value.startswith("https://"):
            rest = value[8:]
        else:
            return False
        host, _end = _authority(rest)
        if not host or "@" in host or ":" in host:
            return False
        return _host_ok(host, ("ui.com",))
    except Exception:
        return False


def stamp(value):
    """Convert an ISO timestamp to UTC ``YYYY-MM-DDTHH:MM:SSZ``, or None.

    Accepts ``YYYY-MM-DDTHH:MM:SS`` with an optional fraction of 1 to 9
    digits (dropped) and an optional ``Z`` or ``+HH:MM``/``-HH:MM``
    offset (no offset means UTC). Anything else is None.
    """
    try:
        if not isinstance(value, str):
            return None
        match = _STAMP_RE.fullmatch(value)
        if match is None:
            return None
        year, month, day, hour, minute, second = (
            int(match.group(index)) for index in range(1, 7)
        )
        zone = match.group(7)
        offset = timedelta(0)
        if zone is not None and zone != "Z":
            off_hour = int(zone[1:3])
            off_minute = int(zone[4:6])
            if off_hour > 23 or off_minute > 59:
                return None
            offset = timedelta(hours=off_hour, minutes=off_minute)
            if zone[0] == "-":
                offset = -offset
        base = datetime(year, month, day, hour, minute, second)
        utc = base - offset
        return (
            f"{utc.year:04d}-{utc.month:02d}-{utc.day:02d}"
            f"T{utc.hour:02d}:{utc.minute:02d}:{utc.second:02d}Z"
        )
    except Exception:
        return None


def _collapsed(text):
    """Whitespace-collapsed text, with control/format chars as spaces."""
    if not isinstance(text, str):
        return ""
    chars = []
    for char in text:
        code = ord(char)
        if code < 32 or code == 127 or unicodedata.category(char) == "Cf":
            chars.append(" ")
        else:
            chars.append(char)
    return " ".join("".join(chars).split())


def _capped_title(text):
    return _collapsed(text)[:160].strip()


def _has_security_word(text):
    lowered = text.lower()
    start = 0
    while True:
        index = lowered.find("security", start)
        if index == -1:
            return False
        before_ok = index == 0 or not (
            "a" <= lowered[index - 1] <= "z"
            or "0" <= lowered[index - 1] <= "9"
            or lowered[index - 1] == "_"
        )
        after_index = index + 8
        after_ok = after_index >= len(lowered) or not (
            "a" <= lowered[after_index] <= "z"
            or "0" <= lowered[after_index] <= "9"
            or lowered[after_index] == "_"
        )
        if before_ok and after_ok:
            return True
        start = index + 1


def _blog_path(value):
    """Stripped path of an http(s) id URL, or None if it does not qualify."""
    if not isinstance(value, str) or not value:
        return None
    if not _printable_ascii(value):
        return None
    if value.startswith("http://"):
        rest = value[7:]
    elif value.startswith("https://"):
        rest = value[8:]
    else:
        return None
    _host, auth_end = _authority(rest)
    if auth_end >= len(rest) or rest[auth_end] != "/":
        return None
    path_end = len(rest)
    for sep in ("?", "#"):
        index = rest.find(sep, auth_end)
        if index != -1 and index < path_end:
            path_end = index
    path = rest[auth_end:path_end].strip("/")
    if not 1 <= len(path) <= 190:
        return None
    for char in path:
        if char not in _BLOG_PATH_CHARS:
            return None
    return path


def _direct_text(entry, tag):
    for child in entry:
        if child.tag == tag:
            return "".join(child.itertext())
    return None


def _strip_encoding_decl(text):
    if text.startswith("<?xml"):
        end = text.find("?>")
        if end != -1:
            return _ENCODING_RE.sub("", text[:end], count=1) + text[end:]
    return text


def parse_blog(body):
    """Parse the Home Assistant Atom feed bytes, or None if shape is wrong."""
    try:
        if not isinstance(body, bytes):
            return None
        try:
            text = body.decode("utf-8-sig")
        except Exception:
            return None
        lowered = text.lower()
        if "<!doctype" in lowered or "<!entity" in lowered:
            return None
        try:
            root = ET.fromstring(_strip_encoding_decl(text).encode("utf-8"))
        except Exception:
            return None
        if root.tag != _ATOM + "feed":
            return None
        records = []
        skipped = 0
        total = 0
        seen = set()
        for entry in root:
            if entry.tag != _ATOM + "entry":
                continue
            total += 1
            try:
                raw_title = _direct_text(entry, _ATOM + "title")
                title = _capped_title(raw_title) if raw_title is not None else ""
                path = _blog_path(_direct_text(entry, _ATOM + "id"))
                if not title or path is None:
                    skipped += 1
                    continue
                if not _has_security_word(raw_title):
                    continue
                record_id = "ha_blog:" + path
                if record_id in seen:
                    continue
                seen.add(record_id)
                url = None
                for child in entry:
                    if child.tag == _ATOM + "link":
                        url = safe_url(
                            child.get("href"), ("home-assistant.io",)
                        )
                        break
                records.append(
                    {
                        "id": record_id,
                        "title": title,
                        "url": url,
                        "published_at": stamp(
                            _direct_text(entry, _ATOM + "updated")
                        ),
                    }
                )
            except Exception:
                skipped += 1
        if total and skipped == total:
            return None
        return Parsed(records, skipped)
    except Exception:
        return None


def _range_text(value):
    if isinstance(value, str) and len(value) <= 64:
        return value
    return None


def _advisory_title(summary, fallback):
    title = _capped_title(summary)
    return title if title else fallback


def parse_advisories(data):
    """Parse GitHub's security-advisories list, or None if not a list."""
    try:
        if not isinstance(data, list):
            return None
        records = []
        skipped = 0
        total = 0
        seen = set()
        for record in data:
            total += 1
            try:
                if not isinstance(record, dict):
                    skipped += 1
                    continue
                ghsa_id = record.get("ghsa_id")
                if not isinstance(ghsa_id, str) or (
                    _GHSA_RE.fullmatch(ghsa_id) is None
                ):
                    skipped += 1
                    continue
                vulnerabilities = record.get("vulnerabilities")
                if not isinstance(vulnerabilities, list):
                    skipped += 1
                    continue
                if record.get("withdrawn_at") is not None:
                    continue
                if ghsa_id in seen:
                    continue
                products = {}
                for entry in vulnerabilities:
                    if not isinstance(entry, dict):
                        continue
                    package = entry.get("package")
                    if not isinstance(package, dict):
                        continue
                    product = advisory_product(
                        package.get("ecosystem"), package.get("name")
                    )
                    if product is None:
                        continue
                    pair = [
                        _range_text(entry.get("vulnerable_version_range")),
                        _range_text(entry.get("patched_versions")),
                    ]
                    products.setdefault(product, []).append(pair)
                if not products:
                    continue
                seen.add(ghsa_id)
                severity = record.get("severity")
                cve_id = record.get("cve_id")
                records.append(
                    {
                        "id": ghsa_id,
                        "title": _advisory_title(record.get("summary"), ghsa_id),
                        "url": safe_url(record.get("html_url"), ("github.com",)),
                        "published_at": stamp(record.get("published_at")),
                        "severity": severity if severity in _SEVERITIES else None,
                        "cve": cve_id if _is_full_cve(cve_id) else None,
                        "products": products,
                    }
                )
            except Exception:
                skipped += 1
        if total and skipped == total:
            return None
        return Parsed(records, skipped)
    except Exception:
        return None


_SECURITY_WORD_RE = re.compile(
    r"(?<![A-Za-z0-9_])"
    r"(security|vulnerability|vulnerabilities)"
    r"(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
_CVE_MENTION_RE = re.compile(
    r"(?<![A-Za-z0-9_])CVE-[0-9]{4}-[0-9]{4,12}(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
_GHSA_MENTION_RE = re.compile(
    r"(?<![A-Za-z0-9_])GHSA-[a-z0-9]{4}-[a-z0-9]{4}-[a-z0-9]{4}"
    r"(?![A-Za-z0-9_])",
    re.IGNORECASE,
)


def _mentions_security(*texts):
    """True if any text has a whole security word or a CVE/GHSA id."""
    for text in texts:
        if not isinstance(text, str):
            continue
        try:
            if _SECURITY_WORD_RE.search(text):
                return True
            if _CVE_MENTION_RE.search(text):
                return True
            if _GHSA_MENTION_RE.search(text):
                return True
        except Exception:
            continue
    return False


def _project_advisory(record, ghsa_id, ranges):
    severity = record.get("severity")
    cve_id = record.get("cve_id")
    return {
        "id": ghsa_id,
        "title": _advisory_title(record.get("summary"), ghsa_id),
        "url": safe_url(record.get("html_url"), ("github.com",)),
        "published_at": stamp(record.get("published_at")),
        "severity": severity if severity in _SEVERITIES else None,
        "cve": cve_id if _is_full_cve(cve_id) else None,
        "ranges": ranges,
    }


def _parse_project_advisories(data, collect_ranges):
    """Shared parser for the ESPHome and Z-Wave JS advisory feeds."""
    try:
        if not isinstance(data, list):
            return None
        records = []
        skipped = 0
        seen = set()
        for record in data:
            try:
                if not isinstance(record, dict):
                    skipped += 1
                    continue
                ghsa_id = record.get("ghsa_id")
                if not isinstance(ghsa_id, str) or (
                    _GHSA_RE.fullmatch(ghsa_id) is None
                ):
                    skipped += 1
                    continue
                vulnerabilities = record.get("vulnerabilities")
                if collect_ranges and not isinstance(vulnerabilities, list):
                    skipped += 1
                    continue
                if record.get("withdrawn_at") is not None:
                    continue
                if stamp(record.get("published_at")) is None:
                    skipped += 1
                    continue
                if ghsa_id in seen:
                    continue
                ranges = []
                if collect_ranges:
                    for entry in vulnerabilities:
                        if not isinstance(entry, dict):
                            continue
                        package = entry.get("package")
                        if not isinstance(package, dict):
                            continue
                        if normalise_name(package.get("name")) != "esphome":
                            continue
                        ranges.append([
                            _range_text(entry.get("vulnerable_version_range")),
                            _range_text(entry.get("patched_versions")),
                        ])
                seen.add(ghsa_id)
                records.append(_project_advisory(record, ghsa_id, ranges))
            except Exception:
                skipped += 1
        if data and skipped == len(data):
            return None
        return Parsed(records, skipped)
    except Exception:
        return None


def parse_esphome_advisories(data):
    """Parse the esphome/esphome security-advisories list, or None.

    Only ranges for package ``esphome`` are kept. Records with an
    unreadable ``published_at`` are skipped.
    """
    return _parse_project_advisories(data, True)


def parse_zwave_advisories(data):
    """Parse a zwave-js advisory list, or None.

    Z-Wave JS advisories are never compared, so no ranges are kept.
    Records with an unreadable ``published_at`` are skipped.
    """
    return _parse_project_advisories(data, False)


def _release_version(tag):
    """Plain version in a release tag, or None for an odd tag."""
    if not isinstance(tag, str) or len(tag) > 40:
        return None
    version = tag[1:] if tag.startswith("v") else tag
    if parse_version(version) is None:
        return None
    return version


def parse_github_releases(data):
    """Parse a GitHub releases list, keeping security mentions, or None.

    Drafts, prereleases and odd tags are ignored without counting
    as skipped. A record of the wrong type or with an unreadable
    ``published_at`` is skipped. The notes are never stored. If
    the body is not a list, or every record in a non-empty list is
    broken, the read fails (None).
    """
    try:
        if not isinstance(data, list):
            return None
        records = []
        skipped = 0
        seen = set()
        for record in data:
            try:
                if not isinstance(record, dict):
                    skipped += 1
                    continue
                draft = record.get("draft")
                prerelease = record.get("prerelease")
                tag = record.get("tag_name")
                if (
                    not isinstance(draft, bool)
                    or not isinstance(prerelease, bool)
                    or not isinstance(tag, str)
                ):
                    skipped += 1
                    continue
                if draft or prerelease:
                    continue
                version = _release_version(tag)
                if version is None:
                    continue
                published = stamp(record.get("published_at"))
                if published is None:
                    skipped += 1
                    continue
                if tag in seen:
                    continue
                if not _mentions_security(
                    record.get("name"), record.get("body")
                ):
                    continue
                seen.add(tag)
                records.append(
                    {
                        "tag": tag,
                        "version": version,
                        "published_at": published,
                    }
                )
            except Exception:
                skipped += 1
        if data and skipped == len(data):
            return None
        return Parsed(records, skipped)
    except Exception:
        return None


_KEV_HOSTS = (
    "apple.com",
    "ui.com",
    "ring.com",
    "nabucasa.com",
    "home-assistant.io",
    "github.com",
)
_KEV_DATE_RE = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})")
_RING_WORD_RE = re.compile(
    r"(?<![A-Za-z0-9_])ring(?![A-Za-z0-9_])", re.IGNORECASE
)
_KEV_VENDOR_PRODUCTS = {
    "ubiquiti": "unifi_other",
    "homeassistant": "ha_other",
    "openhomefoundation": "ha_other",
    "apple": "apple",
    "nabucasa": "nabu_casa",
    "ring": "ring",
}


def _kev_product(vendor, product):
    """Coverage section 3 product for a KEV vendor/product pair, or None.

    The vendor matches on its whole normalised name. ``Amazon``
    counts only when the product has the whole word "Ring".
    """
    normalised = normalise_name(vendor)
    mapped = _KEV_VENDOR_PRODUCTS.get(normalised)
    if mapped is not None:
        return mapped
    if normalised == "amazon" and isinstance(product, str):
        if _RING_WORD_RE.search(product):
            return "ring"
    return None


def _kev_date(value):
    """``YYYY-MM-DD`` (ASCII digits, a real date) to midnight UTC, or None."""
    if not isinstance(value, str):
        return None
    match = _KEV_DATE_RE.fullmatch(value)
    if match is None:
        return None
    try:
        year, month, day = (int(part) for part in match.groups())
        datetime(year, month, day)
    except Exception:
        return None
    return f"{year:04d}-{month:02d}-{day:02d}T00:00:00Z"


def _kev_url(notes):
    """First notes link ``safe_url`` accepts for the section 4.1 hosts."""
    if not isinstance(notes, str):
        return None
    for token in re.split(r"[;\s]+", notes):
        if not token:
            continue
        url = safe_url(token, _KEV_HOSTS)
        if url is not None:
            return url
    return None


def parse_kev(data):
    """Parse CISA KEV data into CVE id lists plus vendor facts, or None.

    ``all`` holds every readable CVE id and ``ubiquiti`` those whose
    whole normalised vendor name is Ubiquiti. ``vendors`` holds one
    saved fact per section 3 vendor entry with a readable
    ``dateAdded``: id, product, cleaned title, the date at midnight
    UTC, and the first acceptable notes link. A section 3 entry
    without a readable date counts as skipped and saves no fact,
    but its CVE id still counts as known exploited and it does not
    make the whole feed unreadable.
    """
    try:
        if not isinstance(data, dict):
            return None
        vulnerabilities = data.get("vulnerabilities")
        if not isinstance(vulnerabilities, list):
            return None
        all_ids = set()
        ubiquiti_ids = set()
        vendors = {}
        skipped = 0
        unreadable = 0
        for entry in vulnerabilities:
            try:
                cve_id = entry.get("cveID") if isinstance(entry, dict) else None
                if not _is_full_cve(cve_id):
                    skipped += 1
                    unreadable += 1
                    continue
                all_ids.add(cve_id)
                product = _kev_product(
                    entry.get("vendorProject"), entry.get("product")
                )
                if product == "unifi_other":
                    ubiquiti_ids.add(cve_id)
                if product is None or cve_id in vendors:
                    continue
                published = _kev_date(entry.get("dateAdded"))
                if published is None:
                    skipped += 1
                    continue
                vendors[cve_id] = {
                    "id": cve_id,
                    "product": product,
                    "title": _advisory_title(
                        entry.get("vulnerabilityName"), cve_id
                    ),
                    "published_at": published,
                    "url": _kev_url(entry.get("notes")),
                }
            except Exception:
                skipped += 1
                unreadable += 1
        if vulnerabilities and unreadable == len(vulnerabilities):
            return None
        return Parsed(
            {
                "all": sorted(all_ids),
                "ubiquiti": sorted(ubiquiti_ids),
                "vendors": [vendors[key] for key in sorted(vendors)],
            },
            skipped,
        )
    except Exception:
        return None


def parse_ha_stable(data):
    """Parse version.home-assistant.io/stable.json, or None.

    Returns ``Parsed`` holding a dict of the usable plain versions by
    product (``ha_core``, ``ha_supervisor``, ``ha_os``). ``ha_core``
    is ``homeassistant.default`` only; ``ha_os`` is the highest plain
    version among the ``hassos`` values compared as numbers, with
    unusable boards ignored. Each product that is missing or not
    plain counts once in ``skipped``. If none of the three is
    usable, or the document is not a dict, the read fails (None).
    """
    try:
        if not isinstance(data, dict):
            return None
        records = {}
        skipped = 0
        homeassistant = data.get("homeassistant")
        core = (
            homeassistant.get("default")
            if isinstance(homeassistant, dict)
            else None
        )
        if parse_version(core) is not None:
            records["ha_core"] = core
        else:
            skipped += 1
        supervisor = data.get("supervisor")
        if parse_version(supervisor) is not None:
            records["ha_supervisor"] = supervisor
        else:
            skipped += 1
        best = None
        best_tuple = None
        hassos = data.get("hassos")
        if isinstance(hassos, dict):
            for value in hassos.values():
                parsed = parse_version(value)
                if parsed is None:
                    continue
                if best_tuple is None or parsed > best_tuple:
                    best = value
                    best_tuple = parsed
        if best is not None:
            records["ha_os"] = best
        else:
            skipped += 1
        if not records:
            return None
        return Parsed(records, skipped)
    except Exception:
        return None


def parse_nvd(data):
    """Parse one NVD search page into ui.com CVE ids plus total, or None."""
    try:
        if not isinstance(data, dict):
            return None
        vulnerabilities = data.get("vulnerabilities")
        total = data.get("totalResults")
        if not isinstance(vulnerabilities, list):
            return None
        if isinstance(total, bool) or not isinstance(total, int) or total < 0:
            return None
        ids = []
        seen = set()
        skipped = 0
        for entry in vulnerabilities:
            try:
                cve = entry.get("cve") if isinstance(entry, dict) else None
                cve_id = cve.get("id") if isinstance(cve, dict) else None
                if not _is_full_cve(cve_id):
                    skipped += 1
                    continue
                if cve_id in seen:
                    continue
                references = cve.get("references")
                found = False
                if isinstance(references, list):
                    for reference in references:
                        if isinstance(reference, dict) and _ui_http_url(
                            reference.get("url")
                        ):
                            found = True
                            break
                if not found:
                    continue
                seen.add(cve_id)
                ids.append(cve_id)
            except Exception:
                skipped += 1
        if vulnerabilities and skipped == len(vulnerabilities):
            return None
        return Parsed({"ids": ids, "total": total}, skipped)
    except Exception:
        return None


def _bulletin_from_url(url):
    _host, auth_end = _authority(url[8:])
    path_end = len(url)
    for sep in ("?", "#"):
        index = url.find(sep, auth_end)
        if index != -1 and index < path_end:
            path_end = index
    path = url[8 + auth_end : path_end]
    prefix = "/releases/"
    if not path.startswith(prefix):
        return None
    rest = path[len(prefix) :]
    slash = rest.find("/")
    if slash == -1:
        return None
    name = rest[:slash]
    if not 1 <= len(name) <= 150:
        return None
    for char in name:
        if char not in _BULLETIN_CHARS:
            return None
    return name


def _cve_severity(cna):
    best = None
    best_rank = -1
    metrics = cna.get("metrics")
    if not isinstance(metrics, list):
        return None
    for entry in metrics:
        if not isinstance(entry, dict):
            continue
        for key, value in entry.items():
            if not isinstance(key, str) or not key.lower().startswith("cvss"):
                continue
            if not isinstance(value, dict):
                continue
            raw = value.get("baseSeverity")
            if not isinstance(raw, str):
                continue
            lowered = raw.lower()
            if lowered not in _SEVERITY_RANK:
                continue
            if _SEVERITY_RANK[lowered] > best_rank:
                best_rank = _SEVERITY_RANK[lowered]
                best = lowered
    return best


def _cve_products(affected):
    products = []
    for entry in affected:
        try:
            if not isinstance(entry, dict):
                continue
            name = _collapsed(entry.get("product"))
            if not name or len(name) > 64 or name.lower() == "n/a":
                continue
            versions = []
            raw_versions = entry.get("versions")
            if isinstance(raw_versions, list):
                for item in raw_versions:
                    if not isinstance(item, dict):
                        continue
                    version_out = {}
                    for key in ("version", "lessThan", "lessThanOrEqual", "status"):
                        if key not in item:
                            continue
                        value = item[key]
                        if value is None:
                            continue
                        if isinstance(value, str) and 1 <= len(value) <= 64:
                            version_out[key] = value
                        else:
                            version_out[key] = "unreadable"
                    versions.append(version_out)
            products.append({"name": name, "versions": versions})
        except Exception:
            continue
    return products


def parse_cve(data, expected):
    """Parse one CVE record for ``expected``, or None if the shape is wrong."""
    try:
        if not isinstance(data, dict):
            return None
        metadata = data.get("cveMetadata")
        if not isinstance(metadata, dict):
            return None
        cve_id = metadata.get("cveId")
        if not isinstance(cve_id, str) or cve_id != expected:
            return None
        if metadata.get("state") == "REJECTED":
            return {"id": expected, "rejected": True}
        containers = data.get("containers")
        if not isinstance(containers, dict):
            return None
        cna = containers.get("cna")
        if not isinstance(cna, dict):
            return None
        affected = cna.get("affected")
        if not isinstance(affected, list):
            return None
        bulletin = expected
        url = None
        first_ui_url = None
        references = cna.get("references")
        if isinstance(references, list):
            for reference in references:
                if not isinstance(reference, dict):
                    continue
                candidate = safe_url(reference.get("url"), ("ui.com",))
                if candidate is None:
                    continue
                if first_ui_url is None:
                    first_ui_url = candidate
                name = _bulletin_from_url(candidate)
                if name is not None:
                    bulletin = name
                    url = candidate
                    break
        if url is None:
            url = first_ui_url
        return {
            "id": expected,
            "rejected": False,
            "bulletin": bulletin,
            "title": bulletin[:160],
            "url": url,
            "published_at": stamp(metadata.get("datePublished")),
            "severity": _cve_severity(cna),
            "products": _cve_products(affected),
        }
    except Exception:
        return None
