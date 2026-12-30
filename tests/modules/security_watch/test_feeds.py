"""Tests for security_watch.feeds (spec sections 2, 4.1, 5)."""

import copy
from xml.sax.saxutils import escape

import pytest

from housesitter.modules.security_watch.feeds import (
    Parsed,
    parse_advisories,
    parse_blog,
    parse_cve,
    parse_kev,
    parse_nvd,
    safe_url,
    stamp,
)

CVE = "CVE-2026-0001"
GHSA = "GHSA-ab12-cd34-ef56"
ATOM = "http://www.w3.org/2005/Atom"


# ---------------------------------------------------------------- safe_url


@pytest.mark.parametrize(
    "url",
    [
        "https://ui.com",
        "https://ui.com/",
        "https://ui.com?x=1",
        "https://ui.com#frag",
        "https://www.ui.com/releases/ABC-1.2_3?x=1&y=2#frag",
        "https://a.b.c.home-assistant.io/x",
        "https://home-assistant.io/",
        "https://github.com/owner/repo/releases",
        "https://sub.github.com/x",
        "https://ui.com/" + "a" * 285,  # exactly 300 characters
    ],
)
def test_safe_url_valid(url):
    assert len(url) <= 300
    assert safe_url(url) == url


@pytest.mark.parametrize(
    "url",
    [
        None,
        42,
        True,
        b"https://ui.com/",
        ["https://ui.com/"],
        "",
        "http://ui.com/",
        "ftp://ui.com/",
        "HTTPS://ui.com/",
        "https://UI.COM/",
        "https://Ui.com/",
        "https://evilui.com/",
        "https://notui.com/",
        "https://ui.com.evil.com/",
        "https://ui.com.example/",
        "https://example.com/?next=https://ui.com/x",
        "https://ui.com@example.com/",
        "https://user@ui.com/",
        "https://user:" + "pass@ui.com/",  # credentials in a URL, kept split for hygiene scan
        "https://ui.com:443/",
        "https://ui.com:abc/",
        " https://ui.com/",
        "https://ui.com/ ",
        "https://ui.com/\n",
        "https://ui.com/a b",
        "https://ui.com/a\tb",
        "https://ui.com\\x",
        "https://ui\\.com/",
        "https://ui.com/café",
        "https://ui.com/\x01",
        "https://ui.com/\x7f",
        "https://ui.com/\u202e",
        "https://ui.com/" + "a" * 286,  # 301 characters
        "https://",
        "https:///path",
        "https://.ui.com/",
        "https://ui..com/",
        "https://ui.com./",
        "https://a_b.ui.com/",
        "//ui.com/path",
        "https:ui.com",
        "javascript://ui.com/%0aalert(1)",
    ],
)
def test_safe_url_invalid(url):
    assert safe_url(url) is None


def test_safe_url_length_boundary():
    base = "https://ui.com/"
    assert safe_url(base + "a" * (300 - len(base))) == base + "a" * (300 - len(base))
    assert safe_url(base + "a" * (301 - len(base))) is None


def test_safe_url_huge_input():
    assert safe_url("https://ui.com/" + "a" * 1000000) is None
    assert safe_url("x" * 1000000) is None


# ------------------------------------------------------------------- stamp


@pytest.mark.parametrize(
    "value,expected",
    [
        ("2026-01-02T03:04:05Z", "2026-01-02T03:04:05Z"),
        ("2026-01-02T03:04:05", "2026-01-02T03:04:05Z"),
        ("2026-01-02T03:04:05.1Z", "2026-01-02T03:04:05Z"),
        ("2026-01-02T03:04:05.123456789Z", "2026-01-02T03:04:05Z"),
        ("2026-01-02T03:04:05.999999999", "2026-01-02T03:04:05Z"),
        ("2026-01-02T03:04:05+00:00", "2026-01-02T03:04:05Z"),
        ("2026-01-02T04:04:05+01:00", "2026-01-02T03:04:05Z"),
        ("2026-01-02T01:34:05-01:30", "2026-01-02T03:04:05Z"),
        ("2026-01-01T00:30:00+01:00", "2025-12-31T23:30:00Z"),
        ("2026-12-31T23:30:00-01:00", "2027-01-01T00:30:00Z"),
        ("2024-02-29T12:00:00Z", "2024-02-29T12:00:00Z"),
        ("0001-01-01T00:00:00Z", "0001-01-01T00:00:00Z"),
        ("9999-12-31T23:59:59Z", "9999-12-31T23:59:59Z"),
        ("2026-01-02T03:04:05.5+02:00", "2026-01-02T01:04:05Z"),
    ],
)
def test_stamp_valid(value, expected):
    assert stamp(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        None,
        42,
        True,
        b"2026-01-02T03:04:05Z",
        ["2026-01-02T03:04:05Z"],
        "",
        "2026-01-02",
        "2026-01-02 03:04:05Z",
        "2026-01-02t03:04:05Z",
        "2026-01-02T03:04Z",
        "2026-01-02T03:04:05.",
        "2026-01-02T03:04:05.1234567890Z",  # 10 fraction digits
        "2026-01-02T03:04:05z",
        "2026-01-02T03:04:05+01",
        "2026-01-02T03:04:05+0100",
        "2026-01-02T03:04:05+01:60",
        "2026-01-02T03:04:05+24:00",
        "2026-01-02T03:04:05+99:00",
        "2026-13-02T03:04:05Z",
        "2026-00-02T03:04:05Z",
        "2026-02-30T03:04:05Z",
        "2023-02-29T03:04:05Z",
        "2026-01-00T03:04:05Z",
        "2026-01-32T03:04:05Z",
        "2026-01-02T24:04:05Z",
        "2026-01-02T03:60:05Z",
        "2026-01-02T03:04:60Z",
        "2026-1-02T03:04:05Z",
        "26-01-02T03:04:05Z",
        "2026-01-02T03:04:05Z\n",
        " 2026-01-02T03:04:05Z",
        "2026-01-02T03:04:05Z ",
        "٢٠٢٦-01-02T03:04:05Z",
        "0000-01-01T00:00:00Z",
        "0001-01-01T00:00:00+01:00",  # overflows below year 1
        "9999-12-31T23:00:00-02:00",  # overflows above year 9999
        "2026-01-02T03:04:05+01:00extra",
        "9999999999999999999999999999",
    ],
)
def test_stamp_invalid(value):
    assert stamp(value) is None


def test_stamp_huge_input():
    assert stamp("2026-01-02T03:04:05" + "9" * 100000) is None
    assert stamp("9" * 1000000) is None


# -------------------------------------------------------------------- blog


def _entry(title="Security update", link_id="https://example.com/blog/post-1", extra=""):
    parts = []
    if title is not None:
        parts.append(f"<title>{escape(title)}</title>")
    if link_id is not None:
        parts.append(f"<id>{escape(link_id)}</id>")
    parts.append(extra)
    return "<entry>{}</entry>".format("".join(parts))


def _feed(*entries, decl='<?xml version="1.0" encoding="UTF-8"?>'):
    return (
        decl + '<feed xmlns="{}">{}</feed>'.format(ATOM, "".join(entries))
    ).encode("utf-8")


def _link(href):
    return '<link href="{}"/>'.format(escape(href, {'"': "&quot;"}))


@pytest.mark.parametrize(
    "body",
    [
        None,
        "not bytes",
        42,
        ["x"],
        bytearray(b"<feed/>"),
        b"",
        b"not xml",
        b"\xff\xfe invalid utf-8 \xe9",
        "<feed/>".encode("utf-16"),
    ],
)
def test_blog_none_shapes(body):
    assert parse_blog(body) is None


@pytest.mark.parametrize(
    "body",
    [
        b'<?xml version="1.0"?><!DOCTYPE feed><feed xmlns="%s"/>' % ATOM.encode(),
        b'<?xml version="1.0"?><!doctype feed><feed xmlns="%s"/>' % ATOM.encode(),
        b'<?xml version="1.0"?><!DoCtYpE feed><feed xmlns="%s"/>' % ATOM.encode(),
        b'<?xml version="1.0"?><!ENTITY x "y"><feed xmlns="%s"/>' % ATOM.encode(),
        b'<?xml version="1.0"?><!entity x "y"><feed xmlns="%s"/>' % ATOM.encode(),
        b"<!-- <!DOCTYPE mentioned --> <feed/>",
    ],
)
def test_blog_refuses_doctype_and_entity(body):
    assert parse_blog(body) is None


@pytest.mark.parametrize(
    "body",
    [
        b'<feed xmlns="http://www.w3.org/2005/Atom"><entry></feed>',
        b'<feed xmlns="http://www.w3.org/2005/Atom">',
        b'<rss version="2.0"><channel/></rss>',
        b"<feed><entry/></feed>",
        b'<feed xmlns="http://example.com/not-atom"><entry/></feed>',
        b'<feed xmlns="%s"/>' % ATOM.encode() + b"junk",
    ],
)
def test_blog_wrong_shape_is_none(body):
    assert parse_blog(body) is None


def test_blog_empty_feed():
    assert parse_blog(_feed()) == Parsed([], 0)


def test_blog_exact_record():
    body = _feed(
        _entry(
            title="  Security\n update   now ",
            extra=_link("https://www.home-assistant.io/blog/post-1/")
            + "<updated>2026-01-02T04:04:05+01:00</updated>"
            + "<content>security in content of another post</content>",
        )
    )
    assert parse_blog(body) == Parsed(
        [
            {
                "id": "ha_blog:blog/post-1",
                "title": "Security update now",
                "url": "https://www.home-assistant.io/blog/post-1/",
                "published_at": "2026-01-02T03:04:05Z",
            }
        ],
        0,
    )


def test_blog_bom_allowed():
    body = b"\xef\xbb\xbf" + _feed(_entry())
    assert parse_blog(body).records[0]["id"] == "ha_blog:blog/post-1"


def test_blog_declared_encoding_cannot_change_reading():
    # The bytes are UTF-8; a latin-1 declaration must not reinterpret them.
    body = _feed(_entry(title="Security café"), decl='<?xml version="1.0" encoding="ISO-8859-1"?>')
    result = parse_blog(body)
    assert result.records[0]["title"] == "Security café"
    # Bytes that are only valid latin-1 are not UTF-8, so None.
    latin = (
        '<?xml version="1.0" encoding="ISO-8859-1"?>'
        f'<feed xmlns="{ATOM}"><entry><title>Security caf\xe9</title>'
        "<id>https://example.com/a</id></entry></feed>"
    ).encode("iso-8859-1")
    assert parse_blog(latin) is None


@pytest.mark.parametrize("title", [None, "", "   ", "\n\t ", "\u200b"])
def test_blog_blank_title_skipped(title):
    # A single skipped entry is an all-skipped feed, so None (rule 2 tests
    # below pin the skipped count with a readable companion entry).
    result = parse_blog(_feed(_entry(title=title)))
    assert result is None


@pytest.mark.parametrize(
    "link_id",
    [
        None,
        "",
        "not a url",
        "ftp://example.com/blog/post-1",
        "https://example.com",
        "https://example.com/",
        "https://example.com///",
        "https://example.com/blog/post 1",
        "https://example.com/blog/post%201",
        "https://example.com/blog/post+1",
        "https://example.com/blog/post~1",
        "https://example.com/blog/post:1",
        "https://example.com/blog/post\\1",
        "https://example.com/blog/café",
        "https://example.com/blog/post-1 ",
        " https://example.com/blog/post-1",
        "https://example.com/" + "a" * 191,
    ],
)
def test_blog_bad_id_skipped(link_id):
    result = parse_blog(_feed(_entry(link_id=link_id)))
    assert result is None


def test_blog_id_checked_before_security_word():
    # No "security" in the title, but the bad id still counts as skipped:
    # the only entry is skipped, so the whole feed is None, not Parsed([], 0).
    result = parse_blog(_feed(_entry(title="Release notes", link_id="nope")))
    assert result is None


@pytest.mark.parametrize(
    "link_id,path",
    [
        ("https://example.com/a", "a"),
        ("http://example.com/a/b-c_d.e/", "a/b-c_d.e"),
        ("https://example.com///a/b///", "a/b"),
        ("https://example.com/a/b?x=1&y=2", "a/b"),
        ("https://example.com/a/b#frag", "a/b"),
        ("https://example.com/a/b?x=%20#frag", "a/b"),
        ("https://example.com/" + "a" * 190, "a" * 190),
    ],
)
def test_blog_id_path(link_id, path):
    result = parse_blog(_feed(_entry(link_id=link_id)))
    assert result.records[0]["id"] == "ha_blog:" + path
    assert result.skipped == 0


@pytest.mark.parametrize(
    "title",
    [
        "Security update",
        "SECURITY fixes",
        "security",
        "(security) now",
        "A security-related fix",
        "security.",
        "Update: security!",
    ],
)
def test_blog_security_word_kept(title):
    result = parse_blog(_feed(_entry(title=title)))
    assert len(result.records) == 1
    assert result.skipped == 0


@pytest.mark.parametrize(
    "title",
    [
        "Securing your home",
        "cybersecurity news",
        "security_x release",
        "xsecurity release",
        "security1 release",
        "1security release",
        "_security release",
        "security_ release",
        "Release notes",
        "",
    ],
)
def test_blog_near_words_left_out_not_skipped(title):
    result = parse_blog(_feed(_entry(title=title)))
    if title.strip():
        assert result == Parsed([], 0)
    else:
        # Blank title: the only entry is skipped, so None.
        assert result is None


def test_blog_word_only_in_content_is_ignored():
    body = _feed(_entry(title="Release notes", extra="<content>security security</content>"))
    assert parse_blog(body) == Parsed([], 0)


def test_blog_word_after_cap_still_kept():
    title = "a" * 170 + " security update"
    result = parse_blog(_feed(_entry(title=title)))
    assert len(result.records) == 1
    assert result.records[0]["title"] == "a" * 160


@pytest.mark.parametrize(
    "title,expected",
    [
        ("Security " + "x" * 151, "Security " + "x" * 151),  # exactly 160
        ("Security " + "x" * 152, "Security " + "x" * 151),  # 161 capped
        ("Security " + "x" * 200, "Security " + "x" * 151),
    ],
)
def test_blog_title_cap_boundary(title, expected):
    assert len(expected) == 160
    result = parse_blog(_feed(_entry(title=title)))
    assert result.records[0]["title"] == expected


def test_blog_title_invisible_and_bidi_stripped():
    result = parse_blog(_feed(_entry(title="Security\u202e update\u200b now\ufeff")))
    assert result.records[0]["title"] == "Security update now"


def test_blog_first_link_and_missing_link():
    body = _feed(
        _entry(extra=_link("https://example.com/not-allowed") + _link("https://www.home-assistant.io/good"))
    )
    assert parse_blog(body).records[0]["url"] is None
    body = _feed(_entry(extra=_link("https://www.home-assistant.io/good") + _link("https://www.home-assistant.io/other")))
    assert parse_blog(body).records[0]["url"] == "https://www.home-assistant.io/good"
    assert parse_blog(_feed(_entry())).records[0]["url"] is None
    assert parse_blog(_feed(_entry(extra="<link/>"))).records[0]["url"] is None


@pytest.mark.parametrize(
    "updated,expected",
    [
        (None, None),
        ("2026-01-02T03:04:05.123456789Z", "2026-01-02T03:04:05Z"),
        ("garbage", None),
        ("2026-02-30T03:04:05Z", None),
    ],
)
def test_blog_updated(updated, expected):
    extra = "" if updated is None else f"<updated>{escape(updated)}</updated>"
    result = parse_blog(_feed(_entry(extra=extra)))
    assert result.records[0]["published_at"] == expected


def test_blog_duplicates_keep_first_not_skipped():
    body = _feed(
        _entry(title="Security first"),
        _entry(title="Security second", link_id="https://other.example.com/blog/post-1?x=9"),
    )
    result = parse_blog(body)
    assert result.skipped == 0
    assert [record["title"] for record in result.records] == ["Security first"]


def test_blog_duplicate_after_non_security_first_is_kept():
    body = _feed(
        _entry(title="Release notes"),
        _entry(title="Security second"),
    )
    result = parse_blog(body)
    assert [record["title"] for record in result.records] == ["Security second"]
    assert result.skipped == 0


def test_blog_only_direct_children_count():
    wrapper = "<entry><wrap><title>Security nested</title></wrap><id>https://example.com/a</id></entry>"
    nested_entry = "<wrap>{}</wrap>".format(_entry(title="Security wrapped"))
    body = _feed(wrapper, nested_entry, "<notentry/>")
    result = parse_blog(body)
    assert result is None


def test_blog_huge_title_and_deep_xml():
    body = _feed(_entry(title="x" * 1000000 + " security"))
    result = parse_blog(body)
    assert result.records[0]["title"] == "x" * 160
    deep = "<d>" * 50000 + "</d>" * 50000
    body = (
        f'<feed xmlns="{ATOM}">{deep}</feed>'
    ).encode()
    assert parse_blog(body) == Parsed([], 0)


# -------------------------------------------------------------- advisories


def _adv(**overrides):
    record = {
        "ghsa_id": GHSA,
        "summary": "A flaw",
        "html_url": "https://github.com/advisories/GHSA-ab12-cd34-ef56",
        "published_at": "2026-01-02T03:04:05Z",
        "severity": "high",
        "cve_id": CVE,
        "vulnerabilities": [
            {
                "package": {"ecosystem": "home assistant core", "name": ""},
                "vulnerable_version_range": "< 2026.999.1",
                "patched_versions": "2026.999.2",
            }
        ],
    }
    record.update(overrides)
    return record


def test_advisories_exact_record():
    assert parse_advisories([_adv()]) == Parsed(
        [
            {
                "id": GHSA,
                "title": "A flaw",
                "url": "https://github.com/advisories/GHSA-ab12-cd34-ef56",
                "published_at": "2026-01-02T03:04:05Z",
                "severity": "high",
                "cve": CVE,
                "products": {"ha_core": [["< 2026.999.1", "2026.999.2"]]},
            }
        ],
        0,
    )


@pytest.mark.parametrize("data", [None, {}, "x", 42, (), ({"a": 1},)])
def test_advisories_none_unless_list(data):
    assert parse_advisories(data) is None


def test_advisories_empty_list():
    assert parse_advisories([]) == Parsed([], 0)


@pytest.mark.parametrize("record", ["x", None, 42, [], True])
def test_advisories_non_dict_skipped(record):
    assert parse_advisories([record]) is None


@pytest.mark.parametrize(
    "ghsa",
    [
        None,
        42,
        "",
        "ghsa-ab12-cd34-ef56",
        "GHSA-AB12-CD34-EF56",
        "GHSA-ab1-cd34-ef56",
        "GHSA-ab123-cd34-ef56",
        "GHSA-ab12-cd34-ef5",
        "GHSA-ab12-cd34-ef567",
        "GHSA-ab12_cd34-ef56",
        "GHSA-ab12-cd34-ef5-6",
        "GHSA-ab12-cd34-ef56\n",
        "GHSA-ab12-cd34-ef56 ",
        " GHSA-ab12-cd34-ef56",
        "GHSA-ab12-cd34-ef5é",
        "CVE-2026-0001",
    ],
)
def test_advisories_bad_ghsa_skipped(ghsa):
    assert parse_advisories([_adv(ghsa_id=ghsa)]) is None


@pytest.mark.parametrize("ghsa", ["GHSA-1234-5678-9012", "GHSA-zzzz-0000-aaaa"])
def test_advisories_ghsa_digits_and_letters(ghsa):
    result = parse_advisories([_adv(ghsa_id=ghsa)])
    assert result.records[0]["id"] == ghsa


@pytest.mark.parametrize("value", [None, {}, "x", 42, True])
def test_advisories_vulnerabilities_not_list_skipped(value):
    record = _adv()
    record["vulnerabilities"] = value
    assert parse_advisories([record]) is None
    record = _adv()
    del record["vulnerabilities"]
    assert parse_advisories([record]) is None


@pytest.mark.parametrize("withdrawn", ["2026-01-03T00:00:00Z", "", False, 0])
def test_advisories_withdrawn_left_out_not_skipped(withdrawn):
    result = parse_advisories([_adv(withdrawn_at=withdrawn)])
    assert result == Parsed([], 0)


def test_advisories_withdrawn_null_and_missing_kept():
    assert len(parse_advisories([_adv(withdrawn_at=None)]).records) == 1
    assert len(parse_advisories([_adv()]).records) == 1


def test_advisories_skipped_checks_before_withdrawn():
    record = _adv(withdrawn_at="2026-01-03T00:00:00Z")
    record["vulnerabilities"] = "nope"
    assert parse_advisories([record]) is None
    record = _adv(ghsa_id="bad", withdrawn_at="2026-01-03T00:00:00Z")
    assert parse_advisories([record]) is None


def test_advisories_duplicates_keep_first_not_skipped():
    result = parse_advisories([_adv(summary="First"), _adv(summary="Second")])
    assert result.skipped == 0
    assert [record["title"] for record in result.records] == ["First"]


def test_advisories_duplicate_after_withdrawn_or_skipped_is_kept():
    result = parse_advisories([_adv(withdrawn_at="2026-01-03T00:00:00Z"), _adv(summary="Kept")])
    assert [record["title"] for record in result.records] == ["Kept"]
    bad = _adv(summary="Bad")
    bad["vulnerabilities"] = None
    result = parse_advisories([bad, _adv(summary="Kept")])
    assert [record["title"] for record in result.records] == ["Kept"]
    assert result.skipped == 1


def test_advisories_no_watched_product_left_out_not_skipped():
    assert parse_advisories([_adv(vulnerabilities=[])]) == Parsed([], 0)
    other = [
        {
            "package": {"ecosystem": "pip", "name": "some-package-example"},
            "vulnerable_version_range": "< 1.999.1",
            "patched_versions": None,
        }
    ]
    assert parse_advisories([_adv(vulnerabilities=other)]) == Parsed([], 0)
    junk = ["x", None, 42, {}, {"package": "nope"}, {"package": None}, {"package": {"name": 42}}]
    assert parse_advisories([_adv(vulnerabilities=junk)]) == Parsed([], 0)


@pytest.mark.parametrize(
    "ecosystem,name,product",
    [
        ("home assistant core", "", "ha_core"),
        ("anything", "Home Assistant", "ha_core"),
        ("pip", "homeassistant", "ha_core"),
        ("pip", "Home Assistant Core", "ha_core"),
        ("pip", "Home Assistant Supervisor", "ha_supervisor"),
        ("pip", "Home Assistant Operating System", "ha_os"),
    ],
)
def test_advisories_product_mapping(ecosystem, name, product):
    vuln = [
        {
            "package": {"ecosystem": ecosystem, "name": name},
            "vulnerable_version_range": "< 1.999.1",
            "patched_versions": "1.999.2",
        }
    ]
    result = parse_advisories([_adv(vulnerabilities=vuln)])
    assert list(result.records[0]["products"]) == [product]


def test_advisories_keep_every_pair_in_order():
    vuln = [
        {
            "package": {"ecosystem": "x", "name": "Home Assistant"},
            "vulnerable_version_range": "< 1.999.1",
            "patched_versions": "1.999.2",
        },
        {
            "package": {"ecosystem": "pip", "name": "other"},
            "vulnerable_version_range": "< 9.999.9",
            "patched_versions": "9.999.10",
        },
        {
            "package": {"ecosystem": "x", "name": "Home Assistant"},
            "vulnerable_version_range": "< 2.999.1",
            "patched_versions": None,
        },
        {
            "package": {"ecosystem": "x", "name": "Home Assistant Supervisor"},
            "vulnerable_version_range": ">= 3.999.1, < 3.999.5",
            "patched_versions": "3.999.5",
        },
    ]
    result = parse_advisories([_adv(vulnerabilities=vuln)])
    assert result.records[0]["products"] == {
        "ha_core": [["< 1.999.1", "1.999.2"], ["< 2.999.1", None]],
        "ha_supervisor": [[">= 3.999.1, < 3.999.5", "3.999.5"]],
    }


@pytest.mark.parametrize(
    "value,expected",
    [
        ("< 1.999.1", "< 1.999.1"),
        ("", ""),
        ("  spaced  ", "  spaced  "),
        ("*", "*"),
        ("v" * 64, "v" * 64),
        ("v" * 65, None),
        (None, None),
        (42, None),
        (True, None),
        (1.5, None),
        (["< 1.999.1"], None),
        ({}, None),
    ],
)
def test_advisories_range_text(value, expected):
    vuln = [
        {
            "package": {"ecosystem": "x", "name": "Home Assistant"},
            "vulnerable_version_range": value,
            "patched_versions": value,
        }
    ]
    result = parse_advisories([_adv(vulnerabilities=vuln)])
    assert result.records[0]["products"] == {"ha_core": [[expected, expected]]}


@pytest.mark.parametrize(
    "summary,expected",
    [
        ("  A   flaw\n here ", "A flaw here"),
        (None, GHSA),
        (42, GHSA),
        ("", GHSA),
        ("   ", GHSA),
        ("\x00\x01\u202e", GHSA),
        ("Bad\u202e title\x00here", "Bad title here"),
        ("s" * 160, "s" * 160),
        ("s" * 161, "s" * 160),
        ("s" * 5000, "s" * 160),
    ],
)
def test_advisories_title(summary, expected):
    result = parse_advisories([_adv(summary=summary)])
    assert result.records[0]["title"] == expected


@pytest.mark.parametrize(
    "field,value,expected",
    [
        ("url", "https://github.com/x", "https://github.com/x"),
        ("url", "http://github.com/x", None),
        ("url", "https://evilgithub.com/x", None),
        ("url", None, None),
        ("url", 42, None),
        ("published_at", "2026-01-02T03:04:05.1+01:00", "2026-01-02T02:04:05Z"),
        ("published_at", "garbage", None),
        ("published_at", None, None),
        ("severity", "low", "low"),
        ("severity", "medium", "medium"),
        ("severity", "critical", "critical"),
        ("severity", "High", None),
        ("severity", "HIGH", None),
        ("severity", "critical ", None),
        ("severity", "unknown", None),
        ("severity", None, None),
        ("severity", 42, None),
        ("severity", ["high"], None),
        ("cve", "CVE-2026-0001", "CVE-2026-0001"),
        ("cve", "CVE-2026-" + "1" * 12, "CVE-2026-" + "1" * 12),
        ("cve", "CVE-2026-" + "1" * 13, None),
        ("cve", "CVE-2026-123", None),
        ("cve", "cve-2026-0001", None),
        ("cve", "CVE-2026-0001\n", None),
        ("cve", None, None),
        ("cve", 42, None),
    ],
)
def test_advisories_scalar_fields(field, value, expected):
    source_key = {
        "url": "html_url",
        "published_at": "published_at",
        "severity": "severity",
        "cve": "cve_id",
    }[field]
    record = _adv()
    record[source_key] = value
    result = parse_advisories([record])
    assert result.records[0][field] == expected


def test_advisories_missing_scalars_are_none_and_title_falls_back():
    record = _adv()
    for field in ("summary", "html_url", "published_at", "severity", "cve_id"):
        del record[field]
    result = parse_advisories([record])
    assert result.records[0]["title"] == GHSA
    assert result.records[0]["url"] is None
    assert result.records[0]["published_at"] is None
    assert result.records[0]["severity"] is None
    assert result.records[0]["cve"] is None


def test_advisories_input_not_mutated_and_deep_values_ok():
    record = _adv(summary="x" * 5000)
    record["deep"] = {"a": {"b": {"c": [1, {"d": "e"}]}}}
    snapshot = copy.deepcopy(record)
    result = parse_advisories([record])
    assert record == snapshot
    assert result.records[0]["title"] == "x" * 160


# --------------------------------------------------------------------- kev


@pytest.mark.parametrize(
    "data",
    [
        None,
        [],
        "x",
        42,
        {},
        {"vulnerabilities": "x"},
        {"vulnerabilities": None},
        {"vulnerabilities": {}},
    ],
)
def test_kev_none_shapes(data):
    assert parse_kev(data) is None


def test_kev_empty():
    assert parse_kev({"vulnerabilities": []}) == Parsed(
        {"all": [], "ubiquiti": [], "vendors": []}, 0
    )


def test_kev_sorted_distinct_and_ubiquiti_normalised():
    # Vendor matching uses the whole normalised name (coverage
    # section 3), so case and surrounding spaces no longer matter.
    dated = {"dateAdded": "2026-01-01"}
    data = {
        "vulnerabilities": [
            {"cveID": "CVE-2026-0002", "vendorProject": "Ubiquiti", **dated},
            {"cveID": CVE, "vendorProject": "ubiquiti", **dated},
            {"cveID": "CVE-2026-0002", "vendorProject": "UBIQUITI", **dated},
            {"cveID": "CVE-2025-9999", "vendorProject": "Ubiquiti ", **dated},
            {"cveID": "CVE-2025-9999", "vendorProject": "Ubiquiti", **dated},
            {"cveID": "CVE-2026-0003"},
        ]
    }

    def vendor(cve_id):
        return {
            "id": cve_id,
            "product": "unifi_other",
            "title": cve_id,
            "published_at": "2026-01-01T00:00:00Z",
            "url": None,
        }

    assert parse_kev(data) == Parsed(
        {
            "all": ["CVE-2025-9999", CVE, "CVE-2026-0002", "CVE-2026-0003"],
            "ubiquiti": ["CVE-2025-9999", CVE, "CVE-2026-0002"],
            "vendors": [
                vendor("CVE-2025-9999"), vendor(CVE), vendor("CVE-2026-0002"),
            ],
        },
        0,
    )


@pytest.mark.parametrize(
    "entry",
    [
        "x",
        None,
        42,
        [],
        {},
        {"cveID": None},
        {"cveID": 42},
        {"cveID": ""},
        {"cveID": "cve-2026-0001"},
        {"cveID": "CVE-2026-123"},
        {"cveID": "CVE-2026-" + "1" * 13},
        {"cveID": "CVE-2026-0001\n"},
        {"cveID": "CVE-2026-0001 "},
        {"cveID": "CVE-26-0001"},
    ],
)
def test_kev_bad_cve_skipped(entry):
    assert parse_kev({"vulnerabilities": [entry]}) is None


def test_kev_cve_length_boundaries():
    data = {
        "vulnerabilities": [
            {"cveID": "CVE-2026-1234"},
            {"cveID": "CVE-2026-" + "1" * 12, "vendorProject": "Ubiquiti"},
        ]
    }
    result = parse_kev(data)
    # The Ubiquiti entry has no readable dateAdded, so it saves no
    # vendor fact and counts as skipped, but its id still counts
    # as a Ubiquiti CVE for record reading.
    assert result.skipped == 1
    assert result.records["ubiquiti"] == ["CVE-2026-" + "1" * 12]
    assert result.records["vendors"] == []


# --------------------------------------------------------------------- nvd


def _nvd_entry(cve_id=CVE, refs=("https://ui.com/releases/x",)):
    return {
        "cve": {
            "id": cve_id,
            "references": [{"url": url} for url in refs],
        }
    }


@pytest.mark.parametrize(
    "data",
    [
        None,
        [],
        "x",
        {},
        {"vulnerabilities": []},
        {"totalResults": 0},
        {"vulnerabilities": "x", "totalResults": 0},
        {"vulnerabilities": [], "totalResults": None},
        {"vulnerabilities": [], "totalResults": True},
        {"vulnerabilities": [], "totalResults": False},
        {"vulnerabilities": [], "totalResults": 1.0},
        {"vulnerabilities": [], "totalResults": "3"},
        {"vulnerabilities": [], "totalResults": -1},
    ],
)
def test_nvd_none_shapes(data):
    assert parse_nvd(data) is None


def test_nvd_empty_and_total():
    assert parse_nvd({"vulnerabilities": [], "totalResults": 0}) == Parsed(
        {"ids": [], "total": 0}, 0
    )
    result = parse_nvd({"vulnerabilities": [_nvd_entry()], "totalResults": 987654321})
    assert result.records == {"ids": [CVE], "total": 987654321}


def test_nvd_ids_in_feed_order_distinct():
    data = {
        "vulnerabilities": [
            _nvd_entry("CVE-2026-0003"),
            _nvd_entry(CVE),
            _nvd_entry("CVE-2026-0003"),
            _nvd_entry("CVE-2026-0002", refs=("https://other.example.com/x",)),
            _nvd_entry("CVE-2026-0002", refs=("http://www.ui.com/x",)),
        ],
        "totalResults": 5,
    }
    assert parse_nvd(data) == Parsed(
        {"ids": ["CVE-2026-0003", CVE, "CVE-2026-0002"], "total": 5}, 0
    )


@pytest.mark.parametrize(
    "url,kept",
    [
        ("https://ui.com/releases/x", True),
        ("http://ui.com/x", True),
        ("https://sub.ui.com/x?y=1#z", True),
        ("https://evilui.com/x", False),
        ("https://ui.com.example.com/x", False),
        ("https://ui.com@example.com/x", False),
        ("https://example.com/?next=https://ui.com/x", False),
        ("https://ui.com:443/x", False),
        ("https://UI.COM/x", False),
        ("ftp://ui.com/x", False),
        ("javascript://ui.com/x", False),
        ("https://ui.com\\x", False),
        ("https://ui.com/a b", False),
    ],
)
def test_nvd_reference_host(url, kept):
    result = parse_nvd({"vulnerabilities": [_nvd_entry(refs=(url,))], "totalResults": 1})
    assert result.records["ids"] == ([CVE] if kept else [])
    assert result.skipped == 0


@pytest.mark.parametrize(
    "entry",
    [
        "x",
        None,
        42,
        [],
        {},
        {"cve": None},
        {"cve": "x"},
        {"cve": {}},
        {"cve": {"id": None}},
        {"cve": {"id": 42}},
        {"cve": {"id": "cve-2026-0001"}},
        {"cve": {"id": "CVE-2026-0001\n"}},
        {"cve": {"id": "CVE-2026-" + "1" * 13}},
    ],
)
def test_nvd_bad_id_skipped(entry):
    result = parse_nvd({"vulnerabilities": [entry], "totalResults": 1})
    assert result is None


@pytest.mark.parametrize(
    "refs",
    [
        None,
        "x",
        42,
        [],
        [None],
        ["https://ui.com/x"],
        [{}],
        [{"url": None}],
        [{"url": 42}],
    ],
)
def test_nvd_valid_id_without_ui_reference_left_out_not_skipped(refs):
    entry = {"cve": {"id": CVE, "references": refs}}
    result = parse_nvd({"vulnerabilities": [entry], "totalResults": 1})
    assert result == Parsed({"ids": [], "total": 1}, 0)


def test_nvd_input_not_mutated():
    data = {"vulnerabilities": [_nvd_entry()], "totalResults": 1}
    snapshot = copy.deepcopy(data)
    parse_nvd(data)
    assert data == snapshot


# --------------------------------------------------------------------- cve


def _cve_data(**cna_overrides):
    cna = {
        "affected": [
            {
                "product": "UniFi Network Application",
                "versions": [
                    {"version": "0", "lessThan": "1.999.2", "status": "affected"}
                ],
            }
        ],
        "references": [{"url": "https://ui.com/releases/bulletin-1/notes"}],
        "metrics": [{"cvssV3_1": {"baseSeverity": "HIGH"}}],
    }
    cna.update(cna_overrides)
    return {
        "cveMetadata": {
            "cveId": CVE,
            "state": "PUBLISHED",
            "datePublished": "2026-01-02T03:04:05+01:00",
        },
        "containers": {"cna": cna},
    }


def test_cve_exact_record():
    assert parse_cve(_cve_data(), CVE) == {
        "id": CVE,
        "rejected": False,
        "bulletin": "bulletin-1",
        "title": "bulletin-1",
        "url": "https://ui.com/releases/bulletin-1/notes",
        "published_at": "2026-01-02T02:04:05Z",
        "severity": "high",
        "products": [
            {
                "name": "UniFi Network Application",
                "versions": [
                    {"version": "0", "lessThan": "1.999.2", "status": "affected"}
                ],
            }
        ],
    }


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.pop("cveMetadata"),
        lambda d: d.update(cveMetadata="x"),
        lambda d: d.update(cveMetadata=None),
        lambda d: d["cveMetadata"].pop("cveId"),
        lambda d: d["cveMetadata"].update(cveId="CVE-2026-9999"),
        lambda d: d["cveMetadata"].update(cveId=CVE + "\n"),
        lambda d: d["cveMetadata"].update(cveId=42),
        lambda d: d.pop("containers"),
        lambda d: d.update(containers="x"),
        lambda d: d["containers"].pop("cna"),
        lambda d: d["containers"].update(cna=None),
        lambda d: d["containers"]["cna"].pop("affected"),
        lambda d: d["containers"]["cna"].update(affected="x"),
        lambda d: d["containers"]["cna"].update(affected={}),
        lambda d: d["containers"]["cna"].update(affected=None),
    ],
)
def test_cve_none_shapes(mutate):
    data = _cve_data()
    mutate(data)
    assert parse_cve(data, CVE) is None


@pytest.mark.parametrize("data", [None, "x", 42, [], True])
def test_cve_non_dict_none(data):
    assert parse_cve(data, CVE) is None
    assert parse_cve(_cve_data(), None) is None
    assert parse_cve(_cve_data(), 42) is None


def test_cve_rejected_whatever_the_rest_holds():
    data = _cve_data(
        affected="garbage", references="garbage", metrics="garbage"
    )
    data["cveMetadata"]["state"] = "REJECTED"
    assert parse_cve(data, CVE) == {"id": CVE, "rejected": True}
    bare = {"cveMetadata": {"cveId": CVE, "state": "REJECTED"}}
    assert parse_cve(bare, CVE) == {"id": CVE, "rejected": True}
    bare["cveMetadata"]["cveId"] = "CVE-2026-9999"
    assert parse_cve(bare, CVE) is None


def test_cve_lowercase_rejected_state_is_not_rejected():
    data = _cve_data()
    data["cveMetadata"]["state"] = "rejected"
    assert parse_cve(data, CVE)["rejected"] is False


def test_cve_first_releases_link_wins():
    data = _cve_data(
        references=[
            {"url": "https://ui.com/other/page"},
            {"url": "http://ui.com/releases/http-only/x"},
            {"url": "https://evilui.com/releases/evil/x"},
            {"url": "https://ui.com/releases/first-one/notes"},
            {"url": "https://ui.com/releases/second-one/notes"},
        ]
    )
    result = parse_cve(data, CVE)
    assert result["bulletin"] == "first-one"
    assert result["url"] == "https://ui.com/releases/first-one/notes"
    assert result["title"] == "first-one"


@pytest.mark.parametrize(
    "url,name",
    [
        ("https://ui.com/releases/a/x", "a"),
        ("https://ui.com/releases/" + "n" * 150 + "/x", "n" * 150),
        ("https://ui.com/releases/A-1.2_3/", "A-1.2_3"),
        ("https://ui.com/releases/name/?q=1", "name"),
        ("https://ui.com/releases/name/#frag", "name"),
        ("https://sub.ui.com/releases/sub-bulletin/deep/path", "sub-bulletin"),
    ],
)
def test_cve_bulletin_name_valid(url, name):
    result = parse_cve(_cve_data(references=[{"url": url}]), CVE)
    assert result["bulletin"] == name
    assert result["url"] == url
    assert result["title"] == name[:160]


@pytest.mark.parametrize(
    "url",
    [
        "https://ui.com/releases/" + "n" * 151 + "/x",
        "https://ui.com/releases//x",
        "https://ui.com/releases/name",
        "https://ui.com/releases/na%20me/x",
        "https://ui.com/releases/na+me/x",
        "https://ui.com/releases/na~me/x",
        "https://ui.com/releases/café/x",
        "https://ui.com/other/name/x",
        "https://ui.com/releasesx/name/x",
        "https://github.com/releases/name/x",
    ],
)
def test_cve_bulletin_fallback(url):
    result = parse_cve(_cve_data(references=[{"url": url}]), CVE)
    assert result["bulletin"] == CVE
    assert result["title"] == CVE
    expected_url = url if url.startswith("https://ui.com/") and url.isascii() else None
    assert result["url"] == expected_url


def test_cve_bulletin_fallback_uses_first_ui_link():
    data = _cve_data(
        references=[
            {"url": "https://github.com/somewhere"},
            {"url": "https://ui.com/first-ui"},
            {"url": "https://ui.com/second-ui"},
            {"url": object()},
            "junk",
            {},
            {"url": None},
        ]
    )
    result = parse_cve(data, CVE)
    assert result["bulletin"] == CVE
    assert result["url"] == "https://ui.com/first-ui"
    for refs in (None, "x", {}, [], [{"url": 42}]):
        result = parse_cve(_cve_data(references=refs), CVE)
        assert result["bulletin"] == CVE
        assert result["url"] is None


@pytest.mark.parametrize(
    "published,expected",
    [
        ("2026-01-02T03:04:05Z", "2026-01-02T03:04:05Z"),
        ("2026-01-02T03:04:05.123456789+01:00", "2026-01-02T02:04:05Z"),
        ("garbage", None),
        (None, None),
        (42, None),
    ],
)
def test_cve_published_at(published, expected):
    data = _cve_data()
    data["cveMetadata"]["datePublished"] = published
    assert parse_cve(data, CVE)["published_at"] == expected
    data = _cve_data()
    del data["cveMetadata"]["datePublished"]
    assert parse_cve(data, CVE)["published_at"] is None


@pytest.mark.parametrize(
    "metrics,expected",
    [
        ([{"cvssV3_1": {"baseSeverity": "HIGH"}}], "high"),
        (
            [{"cvssV3_1": {"baseSeverity": "low"}}, {"cvssV4_0": {"baseSeverity": "Critical"}}],
            "critical",
        ),
        (
            [{"cvssV4_0": {"baseSeverity": "MEDIUM"}}, {"cvssV3_1": {"baseSeverity": "low"}}],
            "medium",
        ),
        ([{"other": {"baseSeverity": "CRITICAL"}}], None),
        ([{"cvssV3_1": {"baseSeverity": "NONE"}}], None),
        ([{"cvssV3_1": {"baseSeverity": "unknown"}}], None),
        ([{"cvssV3_1": {"baseSeverity": "high "}}], None),
        ([{"cvssV3_1": {"baseSeverity": 42}}], None),
        ([{"cvssV3_1": {"baseSeverity": None}}], None),
        ([{"cvssV3_1": "HIGH"}], None),
        ([{"cvssV3_1": {}}], None),
        (["junk", None, {"cvssV3_1": {"baseSeverity": "LOW"}}], "low"),
        ([], None),
        (None, None),
        ("x", None),
        ({"cvssV3_1": {"baseSeverity": "HIGH"}}, None),
    ],
)
def test_cve_severity(metrics, expected):
    assert parse_cve(_cve_data(metrics=metrics), CVE)["severity"] == expected


@pytest.mark.parametrize(
    "affected_entry",
    [
        None,
        "x",
        {},
        {"product": None},
        {"product": 42},
        {"product": ""},
        {"product": "   "},
        {"product": "n" * 65},
        {"product": "n/a"},
        {"product": "N/A"},
        {"product": "N/a"},
        {"product": "  n/a  "},
        {"product": "\x00"},
    ],
)
def test_cve_product_left_out(affected_entry):
    result = parse_cve(_cve_data(affected=[affected_entry]), CVE)
    assert result["products"] == []


def test_cve_product_name_collapsed_and_bounds():
    affected = [
        {"product": "  UniFi   Network\n Application ", "versions": []},
        {"product": "n" * 64, "versions": []},
        {"product": "NA", "versions": []},
        {"product": "a" * 30 + "   " + "b" * 33, "versions": []},
        {"product": "x\x00y\u202ez", "versions": []},
    ]
    result = parse_cve(_cve_data(affected=affected), CVE)
    assert [p["name"] for p in result["products"]] == [
        "UniFi Network Application",
        "n" * 64,
        "NA",
        "a" * 30 + " " + "b" * 33,
        "x y z",
    ]


def test_cve_versions_not_list_and_non_dict_entries():
    for raw in (None, "x", {}, 42):
        result = parse_cve(_cve_data(affected=[{"product": "Prod", "versions": raw}]), CVE)
        assert result["products"] == [{"name": "Prod", "versions": []}]
    result = parse_cve(
        _cve_data(affected=[{"product": "Prod", "versions": ["x", None, {"version": "1.999.1"}]}]),
        CVE,
    )
    assert result["products"] == [{"name": "Prod", "versions": [{"version": "1.999.1"}]}]


@pytest.mark.parametrize(
    "value,expected",
    [
        ("*", "*"),
        ("0", "0"),
        ("v" * 64, "v" * 64),
        ("v" * 65, "unreadable"),
        ("", "unreadable"),
        (42, "unreadable"),
        (True, "unreadable"),
        (1.5, "unreadable"),
        (["1.999.1"], "unreadable"),
        ({}, "unreadable"),
    ],
)
def test_cve_version_value(value, expected):
    affected = [{"product": "Prod", "versions": [{"version": value, "status": value}]}]
    result = parse_cve(_cve_data(affected=affected), CVE)
    assert result["products"][0]["versions"] == [{"version": expected, "status": expected}]


def test_cve_version_keys_filtered_and_null_dropped():
    affected = [
        {
            "product": "Prod",
            "versions": [
                {
                    "version": "0",
                    "lessThan": None,
                    "lessThanOrEqual": "2.999.1",
                    "status": "affected",
                    "extraKey": "drop me",
                    "versionType": "also drop",
                },
                {"version": "1.999.1"},
                {},
            ],
        }
    ]
    result = parse_cve(_cve_data(affected=affected), CVE)
    assert result["products"][0]["versions"] == [
        {"version": "0", "lessThanOrEqual": "2.999.1", "status": "affected"},
        {"version": "1.999.1"},
        {},
    ]


def test_cve_input_not_mutated_and_huge_name_left_out():
    data = _cve_data(affected=[{"product": "x" * 100000, "versions": []}])
    snapshot = copy.deepcopy(data)
    result = parse_cve(data, CVE)
    assert data == snapshot
    assert result["products"] == []


# ------------------------------------------- real field names, all-skipped


def test_advisories_read_patched_versions_not_first_patched_version():
    package = {"ecosystem": "x", "name": "Home Assistant"}
    only_old = [
        {
            "package": package,
            "vulnerable_version_range": "< 1.999.1",
            "first_patched_version": "9.999.9",
        }
    ]
    result = parse_advisories([_adv(vulnerabilities=only_old)])
    assert result.records[0]["products"] == {"ha_core": [["< 1.999.1", None]]}
    both = [
        {
            "package": package,
            "vulnerable_version_range": "< 1.999.1",
            "patched_versions": "1.999.2",
            "first_patched_version": "9.999.9",
        }
    ]
    result = parse_advisories([_adv(vulnerabilities=both)])
    assert result.records[0]["products"] == {"ha_core": [["< 1.999.1", "1.999.2"]]}


def test_kev_reads_cveID_not_cveId():
    dated = {"dateAdded": "2026-01-01"}

    def vendor(cve_id):
        return {
            "id": cve_id,
            "product": "unifi_other",
            "title": cve_id,
            "published_at": "2026-01-01T00:00:00Z",
            "url": None,
        }

    data = {
        "vulnerabilities": [
            {"cveId": CVE},
            {
                "cveID": "CVE-2026-0002",
                "vendorProject": "Ubiquiti",
                **dated,
            },
        ]
    }
    assert parse_kev(data) == Parsed(
        {
            "all": ["CVE-2026-0002"],
            "ubiquiti": ["CVE-2026-0002"],
            "vendors": [vendor("CVE-2026-0002")],
        },
        1,
    )
    both = {
        "vulnerabilities": [
            {
                "cveId": CVE,
                "cveID": "CVE-2026-0003",
                "vendorProject": "Ubiquiti",
                **dated,
            }
        ]
    }
    assert parse_kev(both) == Parsed(
        {
            "all": ["CVE-2026-0003"],
            "ubiquiti": ["CVE-2026-0003"],
            "vendors": [vendor("CVE-2026-0003")],
        },
        0,
    )


def test_blog_all_skipped_is_none_but_empty_and_mixed_are_not():
    assert parse_blog(_feed()) == Parsed([], 0)
    all_bad = _feed(_entry(title=""), _entry(link_id="nope"))
    assert parse_blog(all_bad) is None
    mixed = _feed(_entry(title=""), _entry())
    assert parse_blog(mixed) == Parsed(
        [
            {
                "id": "ha_blog:blog/post-1",
                "title": "Security update",
                "url": None,
                "published_at": None,
            }
        ],
        1,
    )
    silent = _feed(_entry(title="", link_id="nope"), _entry(title="Release notes"))
    assert parse_blog(silent) == Parsed([], 1)


def test_advisories_all_skipped_is_none_but_empty_and_mixed_are_not():
    assert parse_advisories([]) == Parsed([], 0)
    assert parse_advisories(["x", _adv(ghsa_id="bad")]) is None
    withdrawn = _adv(withdrawn_at="2026-01-03T00:00:00Z")
    assert parse_advisories([withdrawn, "x"]) == Parsed([], 1)
    unwatched = _adv(vulnerabilities=[])
    assert parse_advisories([unwatched, _adv(ghsa_id="bad")]) == Parsed([], 1)
    result = parse_advisories([_adv(ghsa_id="bad"), _adv()])
    assert result.skipped == 1
    assert len(result.records) == 1


def test_kev_all_skipped_is_none_but_empty_and_mixed_are_not():
    empty = {"all": [], "ubiquiti": [], "vendors": []}
    assert parse_kev({"vulnerabilities": []}) == Parsed(empty, 0)
    assert parse_kev({"vulnerabilities": [{"cveID": "bad"}, "x"]}) is None
    mixed = {"vulnerabilities": [{"cveID": "bad"}, {"cveID": CVE}]}
    assert parse_kev(mixed) == Parsed(
        {"all": [CVE], "ubiquiti": [], "vendors": []}, 1
    )


def test_nvd_all_skipped_is_none_but_empty_and_mixed_are_not():
    assert parse_nvd({"vulnerabilities": [], "totalResults": 0}) == Parsed(
        {"ids": [], "total": 0}, 0
    )
    all_bad = {"vulnerabilities": [_nvd_entry("bad"), "x"], "totalResults": 2}
    assert parse_nvd(all_bad) is None
    silent = _nvd_entry("CVE-2026-0002", refs=("https://other.example.com/x",))
    mixed_silent = {"vulnerabilities": [_nvd_entry("bad"), silent], "totalResults": 2}
    assert parse_nvd(mixed_silent) == Parsed({"ids": [], "total": 2}, 1)
    mixed_kept = {"vulnerabilities": [_nvd_entry("bad"), _nvd_entry()], "totalResults": 2}
    assert parse_nvd(mixed_kept) == Parsed({"ids": [CVE], "total": 2}, 1)


@pytest.mark.parametrize(
    "vendor", ["Not Ubiquiti", "Ubiquiti Inc", None, ["Ubiquiti"]]
)
def test_kev_other_vendor_is_not_ubiquiti(vendor):
    # " Ubiquiti" used to be here; whole-name normalisation now
    # matches it, covered by the normalised vendor test above.
    parsed = parse_kev({"vulnerabilities": [{"cveID": CVE, "vendorProject": vendor}]})
    assert parsed == Parsed({"all": [CVE], "ubiquiti": [], "vendors": []}, 0)
