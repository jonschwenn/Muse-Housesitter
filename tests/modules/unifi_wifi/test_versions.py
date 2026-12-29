"""Pin ``unifi_wifi.versions`` and its ``get`` reads (spec section 8).

Everything drives the public commands through the runner helpers in
``test_unifi_wifi`` and asserts full exact output. No test imports
the shaping module under test.
"""

from __future__ import annotations

import copy
import json

from core.helpers import Canned
from modules.unifi_wifi.test_unifi_wifi import (
    SavedHome,
    SharedServer,
    _tamper_saved,
    assert_no_secrets,
    logout_requests,
    run_case,
    typical_routes,
)

VERSIONS = "housesitter.unifi_wifi.versions"
GET = "housesitter.unifi_wifi.get"
DAMAGED = "That saved result is damaged."
TLS_WARNING = "TLS verification disabled by config (unifi_wifi.tls.insecure)"

OS_SYSINFO = [
    {
        "version": "9.0.114",
        "console_display_version": "3.2.12",
        "ubnt_device_type": "UDM-Pro",
    }
]
CLASSIC_SYSINFO = [
    {
        "version": "8.1.12",
        "console_display_version": "3.2.12",
        "ubnt_device_type": "UDM-Pro",
    }
]


def _body(records):
    return json.dumps({"meta": {"rc": "ok"}, "data": records}).encode(
        "utf-8"
    )


def vroutes(flavor="unifi_os", sysinfo=None, devices=None, stations=None):
    """Typical routes with the three stat replies replaced when given."""
    routes = typical_routes(flavor)
    if flavor == "unifi_os":
        prefix = "/proxy/network/api/s/default"
    else:
        prefix = "/api/s/default"
    if sysinfo is not None:
        routes[("GET", prefix + "/stat/sysinfo")] = Canned(
            status=200, body=_body(sysinfo)
        )
    if devices is not None:
        routes[("GET", prefix + "/stat/device")] = Canned(
            status=200, body=_body(devices)
        )
    if stations is not None:
        routes[("GET", prefix + "/stat/sta")] = Canned(
            status=200, body=_body(stations)
        )
    return routes


def run_versions(tmp_path, routes, shared=None, **kwargs):
    return run_case(
        tmp_path, routes, full_name=VERSIONS, shared=shared, **kwargs
    )


def row(title, model, version, count=1):
    return {
        "title": title,
        "model": model,
        "version": version,
        "count": count,
    }


def device(mac, model="U6-Lite", version="6.5.12", **extra):
    record = {"mac": mac, "model": model, "version": version}
    record.update(extra)
    return record


def station(name=None, hostname=None, oui="Vendor", **extra):
    record = {"oui": oui}
    if name is not None:
        record["name"] = name
    if hostname is not None:
        record["hostname"] = hostname
    record.update(extra)
    return record


# Device rows for the extended typical house, in output order.
TYPICAL_DEVICE_ROWS = [
    row("UniFi device", "U6-Lite", "6.5.12"),
    row("UniFi device", "U6-Mesh", "6.5.12"),
    row("UniFi device", "U7-Pro", "7.0.23"),
    row("UniFi device", "USW-24", "6.5.12"),
    row("UniFi device", "UXG-Max", "4.0.21"),
]


def test_versions_typical_both_flavours_exact(tmp_path):
    expected = {
        "unifi_os": (
            [row("UniFi Network", None, "9.0.114"),
             row("UniFi OS", "UDM-Pro", "3.2.12")] + TYPICAL_DEVICE_ROWS,
            {"kind": "unifi", "flavor": "unifi_os",
             "controller_version": "9.0.114", "site": "default"},
            "/proxy/network/api/s/default",
            "/api/auth/login", "/api/auth/logout",
        ),
        "classic": (
            [row("UniFi Network", None, "8.1.12")] + TYPICAL_DEVICE_ROWS,
            {"kind": "unifi", "flavor": "classic",
             "controller_version": "8.1.12", "site": "default"},
            "/api/s/default",
            "/api/login", "/api/logout",
        ),
    }
    shared = SharedServer()
    try:
        for flavor, (rows, source, prefix, login, logout) in expected.items():
            outcome, info = run_versions(
                tmp_path, typical_routes(flavor), shared=shared,
                config={"flavor": flavor},
            )
            assert outcome.exit_code == 0, flavor
            env = outcome.envelope
            # The switch and gateway appear although snapshot skips them;
            # classic has no UniFi OS row despite the sysinfo fields.
            assert env["schema"] == "housesitter.unifi_wifi.versions/1"
            assert env["data"] == {
                "versions": rows,
                "apple_signs": ["manufacturer", "device_name"],
            }, flavor
            assert env["source"] == source
            assert env["warnings"] == []
            assert env["saved"].startswith("versions_")
            assert info["saved_obj"]["data"] == env["data"]
            assert info["saved_obj"]["source"] == source
            requests = [
                (item.method, item.target) for item in info["requests"]
            ]
            assert requests == [
                ("POST", login),
                ("GET", prefix + "/stat/sysinfo"),
                ("GET", prefix + "/stat/device"),
                ("GET", prefix + "/stat/sta"),
                ("POST", logout),
            ], flavor
    finally:
        shared.close()


def test_versions_empty_house_exact(tmp_path):
    outcome, info = run_versions(
        tmp_path,
        vroutes(sysinfo=OS_SYSINFO, devices=[], stations=[]),
    )
    assert outcome.exit_code == 0
    assert outcome.envelope["data"] == {
        "versions": [
            row("UniFi Network", None, "9.0.114"),
            row("UniFi OS", "UDM-Pro", "3.2.12"),
        ],
        "apple_signs": [],
    }
    assert outcome.envelope["warnings"] == []
    assert info["saved_obj"]["data"] == outcome.envelope["data"]


def test_versions_identifiers_none_keeps_rows(tmp_path):
    # No field is an identifier, so the policy must not strip anything.
    outcome, _info = run_versions(
        tmp_path, typical_routes("unifi_os"), identifiers="none"
    )
    assert outcome.exit_code == 0
    assert outcome.envelope["data"]["versions"][2] == row(
        "UniFi device", "U6-Lite", "6.5.12"
    )
    assert outcome.envelope["data"]["apple_signs"] == [
        "manufacturer",
        "device_name",
    ]


# Odd values for a strict-pattern field: only the exact pattern passes.
# Whitespace is never trimmed and nothing is repaired into a match.
_STRICT_ODD = [
    (None, None),
    ("", None),
    (" 9.0.114", None),
    ("9.0.114 ", None),
    ("9.0.114\n", None),
    (9.0, None),
    (123, None),
    (2**60, None),
    (True, None),
    (["9.0.114"], None),
    ({"v": "9.0.114"}, None),
    ("bad version", None),
    ("bad/version", None),
    ("bad\x00version", None),
    ("bad\u200bversion", None),
    ("9" * 65, None),
    ("9" * 5000, None),
    ("9" * 64, "9" * 64),
    ("ok_1.2+3-x", "ok_1.2+3-x"),
    ("9.0.114", "9.0.114"),
]
# The device fields share the sysinfo pattern: one value of each sort.
_STRICT_ODD_SAMPLE = [
    pair for pair in _STRICT_ODD
    if pair[0] in (None, "", "9.0.114\n", 123, "bad\u200bversion",
                   "9" * 65, "9" * 64)
]


def test_versions_sysinfo_odd_values_become_null_rows_stay(tmp_path):
    shared = SharedServer()
    try:
        for field_name in (
            "version",
            "console_display_version",
            "ubnt_device_type",
        ):
            for raw, expected in _STRICT_ODD:
                record = {
                    "version": "9.0.114",
                    "console_display_version": "3.2.12",
                    "ubnt_device_type": "UDM-Pro",
                }
                record[field_name] = raw
                outcome, _info = run_versions(
                    tmp_path,
                    vroutes(sysinfo=[record], devices=[], stations=[]),
                    shared=shared,
                )
                label = f"{field_name}={raw!r}"
                assert outcome.exit_code == 0, (label, outcome.envelope)
                rows = outcome.envelope["data"]["versions"]
                if field_name == "version":
                    assert rows[0] == row(
                        "UniFi Network", None, expected
                    ), label
                    assert outcome.envelope["source"][
                        "controller_version"
                    ] == expected, label
                elif field_name == "console_display_version":
                    assert rows[1]["version"] == expected, label
                else:
                    assert rows[1]["model"] == expected, label
                assert outcome.envelope["data"]["apple_signs"] == []
        # Missing keys behave like null, for both flavours' fields.
        outcome, _info = run_versions(
            tmp_path, vroutes(sysinfo=[{}], devices=[], stations=[]),
            shared=shared,
        )
        assert outcome.exit_code == 0
        assert outcome.envelope["data"]["versions"] == [
            row("UniFi Network", None, None),
            row("UniFi OS", None, None),
        ]
        assert outcome.envelope["source"]["controller_version"] is None
    finally:
        shared.close()


def test_versions_sysinfo_first_record_only(tmp_path):
    shared = SharedServer()
    try:
        for sysinfo in ([], [None], ["x"], [42], [[1]], [True]):
            outcome, _info = run_versions(
                tmp_path,
                vroutes(sysinfo=sysinfo, devices=[], stations=[]),
                shared=shared,
            )
            assert outcome.exit_code == 0, sysinfo
            assert outcome.envelope["data"]["versions"] == [
                row("UniFi Network", None, None),
                row("UniFi OS", None, None),
            ], sysinfo
            assert (
                outcome.envelope["source"]["controller_version"] is None
            )
        # A second record never contributes, even when the first is odd.
        outcome, _info = run_versions(
            tmp_path,
            vroutes(
                sysinfo=[
                    {"version": "1.0.0",
                     "console_display_version": "2.0.0",
                     "ubnt_device_type": "M1"},
                    {"version": "9.9.9",
                     "console_display_version": "8.8.8",
                     "ubnt_device_type": "M2"},
                ],
                devices=[],
                stations=[],
            ),
            shared=shared,
        )
        assert outcome.exit_code == 0
        assert outcome.envelope["data"]["versions"] == [
            row("UniFi Network", None, "1.0.0"),
            row("UniFi OS", "M1", "2.0.0"),
        ]
        # Classic never gets a UniFi OS row, whatever sysinfo holds.
        outcome, _info = run_versions(
            tmp_path,
            vroutes(flavor="classic", sysinfo=CLASSIC_SYSINFO,
                    devices=[], stations=[]),
            shared=shared, config={"flavor": "classic"},
        )
        assert outcome.exit_code == 0
        assert outcome.envelope["data"]["versions"] == [
            row("UniFi Network", None, "8.1.12")
        ]
    finally:
        shared.close()


def test_versions_console_also_appears_as_device(tmp_path):
    # The same console can appear as UniFi OS and as a UniFi device
    # row with the same model and version; neither is deduplicated.
    outcome, _info = run_versions(
        tmp_path,
        vroutes(
            sysinfo=OS_SYSINFO,
            devices=[device("02:00:00:00:00:01", "UDM-Pro", "3.2.12")],
            stations=[],
        ),
    )
    assert outcome.exit_code == 0
    assert outcome.envelope["data"]["versions"] == [
        row("UniFi Network", None, "9.0.114"),
        row("UniFi OS", "UDM-Pro", "3.2.12"),
        row("UniFi device", "UDM-Pro", "3.2.12"),
    ]


def test_versions_device_grouping_order_and_counts(tmp_path):
    # Input order is scrambled on purpose: output sorts devices by
    # model then version, by code point, with nulls last in each.
    devices = [
        device("02:00:00:00:00:03", None, None),
        device("02:00:00:00:00:01", "a-model", "1.0"),
        device("02:00:00:00:00:02", "B-model", "2.0"),
        device("02:00:00:00:00:04", "a-model", None),
        device("02:00:00:00:00:05", "a-model", "1.0"),
        device("02:00:00:00:00:06", "a-model", "2.0"),
        device("02:00:00:00:00:07", None, "9.9"),
        device("02:00:00:00:00:08", "bad model", "9.9"),
        {"mac": "02:00:00:00:00:09", "type": "ugw"},
        {"mac": "02:00:00:00:00:0a", "model": "B-model",
         "version": "2.0", "type": "usw"},
    ]
    outcome, _info = run_versions(
        tmp_path,
        vroutes(sysinfo=OS_SYSINFO, devices=devices, stations=[]),
    )
    assert outcome.exit_code == 0
    assert outcome.envelope["warnings"] == []
    assert outcome.envelope["data"]["versions"] == [
        row("UniFi Network", None, "9.0.114"),
        row("UniFi OS", "UDM-Pro", "3.2.12"),
        # "B" (code point 66) sorts before "a" (97): no case folding.
        row("UniFi device", "B-model", "2.0", 2),
        row("UniFi device", "a-model", "1.0", 2),
        row("UniFi device", "a-model", "2.0"),
        row("UniFi device", "a-model", None),
        row("UniFi device", None, "9.9", 2),
        row("UniFi device", None, None, 2),
    ]


def test_versions_device_skipped_records_and_warning(tmp_path):
    devices = [
        device("02:00:00:00:00:01"),
        "not-a-record",
        None,
        42,
        ["02:00:00:00:00:02"],
        {"model": "NoMac", "version": "1.0"},
        device("not-a-mac"),
        device("02-00-00-00-00-02"),
        device("02:00:00:00:00:1"),
        device("02:00:00:00:00:01"),  # exact duplicate MAC
        device("02:00:00:00:00:0A", "U6-Lite", "6.5.12"),
        device("02:00:00:00:00:0a", "Other", "1.0"),  # normalised dup
    ]
    outcome, _info = run_versions(
        tmp_path,
        vroutes(sysinfo=OS_SYSINFO, devices=devices, stations=[]),
    )
    assert outcome.exit_code == 0
    assert outcome.envelope["data"]["versions"] == [
        row("UniFi Network", None, "9.0.114"),
        row("UniFi OS", "UDM-Pro", "3.2.12"),
        row("UniFi device", "U6-Lite", "6.5.12", 2),
    ]
    # 10 skipped: 4 unreadable records, 4 without a valid MAC
    # (missing, words, dashes, short), and 2 duplicate MACs. The
    # uppercase MAC is kept; its lowercase repeat is a duplicate.
    assert outcome.envelope["warnings"] == [
        "UniFi device records skipped: 10"
    ]
    # One skipped record uses the same wording.
    outcome, _info = run_versions(
        tmp_path, vroutes(devices=[{"model": "NoMac"}], stations=[])
    )
    assert outcome.envelope["warnings"] == [
        "UniFi device records skipped: 1"
    ]


def test_versions_device_odd_model_and_version(tmp_path):
    shared = SharedServer()
    try:
        for field_name in ("model", "version"):
            for raw, expected in _STRICT_ODD_SAMPLE:
                record = device(
                    "02:00:00:00:00:01", "U6-Lite", "6.5.12"
                )
                record[field_name] = raw
                outcome, _info = run_versions(
                    tmp_path,
                    vroutes(sysinfo=OS_SYSINFO, devices=[record],
                            stations=[]),
                    shared=shared,
                )
                label = f"{field_name}={raw!r}"
                assert outcome.exit_code == 0, (label, outcome.envelope)
                device_rows = outcome.envelope["data"]["versions"][2:]
                if field_name == "model":
                    assert device_rows == [
                        row("UniFi device", expected, "6.5.12")
                    ], label
                else:
                    assert device_rows == [
                        row("UniFi device", "U6-Lite", expected)
                    ], label
    finally:
        shared.close()


def _signs_for(tmp_path, shared, stations):
    outcome, _info = run_versions(
        tmp_path,
        vroutes(sysinfo=OS_SYSINFO, devices=[], stations=stations),
        shared=shared,
    )
    assert outcome.exit_code == 0, outcome.envelope
    return outcome.envelope["data"]["apple_signs"]


_APPLE_WORDS = [
    "iphone",
    "ipad",
    "ipod",
    "imac",
    "macbook",
    "macbookpro",
    "macbookair",
    "homepod",
    "appletv",
    "apple tv",
    "apple-tv",
    "apple_tv",
    "apple watch",
    "apple-watch",
    "apple_watch",
]


def test_apple_device_words_and_separators(tmp_path):
    shared = SharedServer()
    try:
        # Alternate the field: only one holds the word, so neither can
        # cover for the other.
        for index, word in enumerate(_APPLE_WORDS):
            record = (
                station(hostname=word.upper()) if index % 2
                else station(name=f"my {word} 2")
            )
            assert _signs_for(tmp_path, shared, [record]) == [
                "device_name"
            ], word
    finally:
        shared.close()


def test_apple_boundaries_ascii_letters_only(tmp_path):
    shared = SharedServer()
    try:
        positives = [
            "Demo-iPhone15",  # digit after does not block
            "1iphone",
            "my_iphone_2",  # underscores do not block
            "éiphone",  # accent before does not block
            "iphoneé",  # accent after does not block
            "(ipod)",
            "ip\x00hone",  # control removed before matching
            "ip\u200bhone",  # zero-width formatting removed
            "apple\tTV",  # tab removed, leaving appletv
            "x" * 5000 + " iphone",  # checked before any cap
        ]
        for text in positives:
            signs = _signs_for(tmp_path, shared, [station(name=text)])
            assert signs == ["device_name"], repr(text)
        negatives = [
            "ipaddress",  # ipad followed by a letter
            "xiphone",  # letter before
            "iphonex",  # letter after
            "macbookprocase",  # longer word still letter-surrounded
            "pineapple",
            "apple  tv",  # two spaces is not one separator
            "apple\twatch",  # cleaning leaves applewatch: no word
            "apple\u200bwatch",
            "an apple",
            "watch apple",
        ]
        for text in negatives:
            signs = _signs_for(tmp_path, shared, [station(name=text)])
            assert signs == [], repr(text)
    finally:
        shared.close()


def test_apple_manufacturer_word_rules(tmp_path):
    shared = SharedServer()
    try:
        positives = [
            "Apple, Inc.",
            "APPLE",
            "apple2",  # digit after does not block
            "1apple",
            "_apple_",
            "app\u200ble",  # formatting removed before matching
            "app\x01le",  # control removed before matching
        ]
        for oui in positives:
            signs = _signs_for(
                tmp_path, shared, [station(oui=oui, name="Neutral")]
            )
            assert signs == ["manufacturer"], repr(oui)
        negatives = ["Pineapple", "pineapple", "apples", "xapple"]
        for oui in negatives:
            signs = _signs_for(
                tmp_path, shared, [station(oui=oui, name="Neutral")]
            )
            assert signs == [], repr(oui)
        # Only string oui values are checked.
        for oui in (None, 123, 1.5, True, ["Apple"], {"x": "Apple"}):
            signs = _signs_for(
                tmp_path, shared, [station(oui=oui, name="Neutral")]
            )
            assert signs == [], repr(oui)
        # A device word in oui is not the manufacturer word, and
        # "apple" in a name is not a device word.
        assert _signs_for(
            tmp_path, shared, [station(oui="iPhone", name="Neutral")]
        ) == []
        assert _signs_for(
            tmp_path, shared, [station(oui="Vendor", name="Apple")]
        ) == []
    finally:
        shared.close()


def test_apple_guest_wired_and_record_kinds(tmp_path):
    shared = SharedServer()
    try:
        cases = [
            # (stations, expected signs)
            ([station(name="iPhone", oui="Apple", is_guest=True)], []),
            ([station(name="iPhone", oui="Apple", is_guest=1)],
             ["manufacturer", "device_name"]),
            ([station(name="iPhone", oui="Apple", is_guest="true")],
             ["manufacturer", "device_name"]),
            ([station(name="iPhone", oui="Apple", is_guest=None)],
             ["manufacturer", "device_name"]),
            ([station(name="iPhone", is_wired=True)], ["device_name"]),
            ([station(hostname="Jane-iPad")], ["device_name"]),
            ([station(name="Renamed", hostname="orig-iPhone")],
             ["device_name"]),
            # No valid MAC needed: every object record is checked.
            ([{"name": "iPhone", "oui": "Vendor", "mac": "junk"}],
             ["device_name"]),
            # Non-object records are ignored, never fatal.
            (["iPhone", None, 42, ["iPhone"]], []),
            # Fields are checked separately, never concatenated.
            ([station(name="app", hostname="le phone")], []),
            # Non-string name falls through to a matching hostname.
            ([{"name": 123, "hostname": "iPad", "oui": "Vendor"}],
             ["device_name"]),
            ([{"name": None, "hostname": None, "oui": None}], []),
        ]
        for stations, expected in cases:
            signs = _signs_for(tmp_path, shared, stations)
            assert signs == expected, stations
    finally:
        shared.close()


def test_apple_signs_order_and_dedup(tmp_path):
    # device_name seen first in the list, but manufacturer leads.
    stations = [
        station(name="iPhone", oui="Vendor"),
        station(name="iPad", oui="Apple"),
        station(name="MacBook", oui="Apple, Inc."),
    ]
    outcome, _info = run_versions(
        tmp_path, vroutes(sysinfo=OS_SYSINFO, devices=[], stations=stations)
    )
    assert outcome.exit_code == 0
    assert outcome.envelope["data"]["apple_signs"] == [
        "manufacturer",
        "device_name",
    ]


def test_versions_privacy_nothing_uncopied_leaks(tmp_path):
    secret = "PLANTED-SECRET-versions-privacy-1"
    sysinfo = [
        {
            "version": "9.0.114",
            "console_display_version": "3.2.12",
            "ubnt_device_type": "UDM-Pro",
            "serial": secret,
            "name": secret,
            "hostname": secret,
            "mac": "02:00:00:00:09:09",
        }
    ]
    devices = [
        device(
            "02:00:00:00:09:01",
            "bad model " + secret,
            "bad/version " + secret,
            name=secret,
            serial=secret,
            x_authkey=secret,
            x_passphrase=secret,
            ip="192.0.2.99",
        )
    ]
    stations = [
        station(
            name=secret,
            hostname=secret,
            oui="Vendor " + secret,
            mac="02:00:00:00:09:02",
            ip="192.0.2.98",
            essid=secret + "-example",
            ap_mac="02:00:00:00:09:03",
            serial=secret,
        )
    ]
    outcome, info = run_versions(
        tmp_path,
        vroutes(sysinfo=sysinfo, devices=devices, stations=stations),
    )
    assert outcome.exit_code == 0
    assert outcome.envelope["data"] == {
        "versions": [
            row("UniFi Network", None, "9.0.114"),
            row("UniFi OS", "UDM-Pro", "3.2.12"),
            row("UniFi device", None, None),
        ],
        "apple_signs": [],
    }
    assert_no_secrets(outcome, info)
    blob = json.dumps(outcome.envelope) + json.dumps(info["saved_obj"])
    for text in (
        secret,
        "02:00:00:00:09:01",
        "02:00:00:00:09:02",
        "02:00:00:00:09:09",
        "192.0.2.99",
        "192.0.2.98",
    ):
        assert text not in blob, text


def test_versions_failed_reads_logout_and_save_nothing(tmp_path):
    prefix = "/proxy/network/api/s/default"
    cases = []
    routes = vroutes()
    routes[("GET", prefix + "/stat/sysinfo")] = Canned(
        status=500, body=b"controller failure"
    )
    cases.append(("sysinfo-500", routes, "upstream_unexpected"))
    routes = vroutes()
    routes[("GET", prefix + "/stat/device")] = Canned(
        status=200,
        body=b'{"meta":{"rc":"error","msg":"api.err.Invalid"}}',
    )
    cases.append(("device-rc", routes, "upstream_unexpected"))
    routes = vroutes()
    routes[("GET", prefix + "/stat/sta")] = Canned(
        status=200, body=b"this is not json"
    )
    cases.append(("sta-nonjson", routes, "upstream_unexpected"))
    routes = vroutes()
    routes[("POST", "/api/auth/login")] = Canned(status=401, body=b"{}")
    cases.append(("login-401", routes, "upstream_auth"))
    shared = SharedServer()
    try:
        for label, routes, code in cases:
            outcome, info = run_versions(tmp_path, routes, shared=shared)
            assert outcome.exit_code == 1, label
            assert outcome.envelope["error"]["code"] == code, label
            assert info["saved_obj"] is None, label
            if label == "login-401":
                assert logout_requests(info) == [], label
            else:
                assert len(logout_requests(info)) == 1, label
    finally:
        shared.close()


def _canonical_home(tmp_path, flavor="unifi_os"):
    home = SavedHome(
        tmp_path, typical_routes(flavor), config={"flavor": flavor}
    )
    return home


def test_get_versions_round_trip_and_sections(tmp_path):
    home = _canonical_home(tmp_path)
    try:
        made = home.run(VERSIONS, {})
        assert made.exit_code == 0
        saved_id = made.envelope["saved"]
        assert saved_id.startswith("versions_")
        saved, _path = _tamper_saved(home, saved_id)
        whole = home.run(GET, {"id": saved_id})
        assert whole.exit_code == 0
        assert whole.envelope["schema"] == "housesitter.unifi_wifi.get/2"
        assert whole.envelope["data"] == saved["data"]
        assert whole.envelope["source"] == saved["source"]
        assert whole.envelope["warnings"] == []
        assert whole.envelope["more"] is None
        # Section read returns only the versions list, from offset.
        page = home.run(
            GET, {"id": saved_id, "section": "versions", "offset": 2}
        )
        assert page.exit_code == 0
        assert page.envelope["data"] == {
            "versions": saved["data"]["versions"][2:]
        }
        assert page.envelope["more"] is None
        # Past the end is an empty list, like clients.
        empty = home.run(
            GET, {"id": saved_id, "section": "versions", "offset": 999}
        )
        assert empty.exit_code == 0
        assert empty.envelope["data"] == {"versions": []}
    finally:
        home.close()


def test_get_wrong_section_kind_is_bad_params(tmp_path):
    home = _canonical_home(tmp_path)
    try:
        versions_id = home.run(VERSIONS, {}).envelope["saved"]
        snapshot_id = home.run("housesitter.unifi_wifi.snapshot", {}).envelope[
            "saved"
        ]
        cases = [
            {"id": versions_id, "section": "aps", "offset": 0},
            {"id": versions_id, "section": "aps", "offset": 2},
            {"id": versions_id, "section": "clients", "offset": 0},
            {"id": versions_id, "section": "clients", "offset": 3},
            {"id": versions_id, "offset": 1},
            {"id": snapshot_id, "section": "versions", "offset": 0},
            {"id": snapshot_id, "section": "versions", "offset": 2},
            {"id": snapshot_id, "offset": 1},
        ]
        for params in cases:
            outcome = home.run(GET, params)
            assert outcome.exit_code == 1, params
            assert outcome.envelope["error"]["code"] == "bad_params", params
        # The matching sections still work on the same saves.
        assert home.run(GET, {"id": snapshot_id}).exit_code == 0
        assert home.run(
            GET, {"id": snapshot_id, "section": "aps", "offset": 0}
        ).exit_code == 0
        assert home.run(GET, {"id": versions_id}).exit_code == 0
    finally:
        home.close()


def test_get_versions_not_found_behaves_like_snapshot(tmp_path):
    home = _canonical_home(tmp_path)
    try:
        home.run(VERSIONS, {})
        for bad_id in (
            "versions_20261104T151500Z_abcd",
            "versions_20261104T151500Z_zzzz",
            "versions_nope",
            "nope",
        ):
            outcome = home.run(GET, {"id": bad_id})
            assert outcome.exit_code == 1, bad_id
            assert outcome.envelope["error"]["code"] == "not_found", bad_id
    finally:
        home.close()


def _write_content(home, filename, content):
    from pathlib import Path

    path = (
        Path(home.home) / ".local" / "share" / "housesitter"
        / "unifi_wifi" / filename
    )
    path.write_text(json.dumps(content), encoding="utf-8")
    return path


def test_get_kind_comes_from_id_prefix_not_content(tmp_path):
    home = _canonical_home(tmp_path)
    try:
        versions_id = home.run(VERSIONS, {}).envelope["saved"]
        snapshot_id = home.run(
            "housesitter.unifi_wifi.snapshot", {}
        ).envelope["saved"]
        versions_saved, _ = _tamper_saved(home, versions_id)
        snapshot_saved, _ = _tamper_saved(home, snapshot_id)
        # Snapshot content under a versions_ name is a damaged
        # versions result, not a snapshot read by shape-sniffing.
        _write_content(
            home, "versions_20990101T000000Z_abcd.json", snapshot_saved
        )
        outcome = home.run(
            GET, {"id": "versions_20990101T000000Z_abcd"}
        )
        assert outcome.exit_code == 1
        assert outcome.envelope["error"]["code"] == "upstream_unexpected"
        assert outcome.envelope["error"]["message"] == DAMAGED
        # And versions content under a snapshot_ name is read (and
        # rejected) as a snapshot, with the snapshot message.
        _write_content(
            home, "snapshot_20990101T000000Z_abcd.json", versions_saved
        )
        outcome = home.run(
            GET, {"id": "snapshot_20990101T000000Z_abcd"}
        )
        assert outcome.exit_code == 1
        assert outcome.envelope["error"]["code"] == "upstream_unexpected"
        assert outcome.envelope["error"]["message"] == (
            "Cannot load that saved snapshot."
        )
    finally:
        home.close()


def test_get_versions_preserves_order_and_drops_extra_keys(tmp_path):
    home = _canonical_home(tmp_path)
    try:
        saved_id = home.run(VERSIONS, {}).envelope["saved"]
        saved, path = _tamper_saved(home, saved_id)
        rows = copy.deepcopy(saved["data"]["versions"])
        expected_rows = list(reversed(copy.deepcopy(rows)))
        # Reverse every row: saved order is returned as saved.
        saved["data"]["versions"] = list(reversed(rows))
        saved["data"]["versions"][0]["mac"] = "02:00:00:00:09:09"
        saved["data"]["versions"][0]["extra"] = "PLANTED-SECRET-x"
        saved["data"]["extra_top"] = "PLANTED-SECRET-x"
        saved["data"]["apple_signs"] = list(
            reversed(saved["data"]["apple_signs"])
        )
        saved["source"]["extra"] = "PLANTED-SECRET-x"
        path.write_text(json.dumps(saved), encoding="utf-8")
        whole = home.run(GET, {"id": saved_id})
        assert whole.exit_code == 0
        assert whole.envelope["data"]["versions"] == expected_rows
        assert whole.envelope["data"]["apple_signs"] == [
            "device_name",
            "manufacturer",
        ]
        assert "extra_top" not in whole.envelope["data"]
        assert set(whole.envelope["source"]) == {
            "kind",
            "flavor",
            "controller_version",
            "site",
        }
        blob = json.dumps(whole.envelope)
        assert "PLANTED-SECRET" not in blob
        assert "02:00:00:00:09:09" not in blob
        page = home.run(
            GET, {"id": saved_id, "section": "versions", "offset": 1}
        )
        assert page.exit_code == 0
        assert page.envelope["data"]["versions"] == expected_rows[1:]
    finally:
        home.close()


def test_versions_large_paging_chain(tmp_path):
    # Long enough for three pages or more: a wrong offset on a follow-up
    # page shows only when another page comes after it.
    devices = [
        {
            "mac": f"02:00:00:00:{index >> 8:02x}:{index & 255:02x}",
            "model": f"MODEL-{index:04d}",
            "version": "7.0." + "1" * 40,
        }
        for index in range(2500)
    ]
    home = SavedHome(tmp_path, vroutes(devices=devices, stations=[]))
    try:
        made = home.run(VERSIONS, {})
        assert made.exit_code == 0
        assert made.envelope["truncated"] is True
        saved_id = made.envelope["saved"]
        saved, _ = _tamper_saved(home, saved_id)
        assert len(saved["data"]["versions"]) == 2502
        # Follow the collection result's more chain: every row once.
        seen = list(made.envelope["data"]["versions"])
        params = dict(made.envelope["more"]["params"])
        assert made.envelope["more"]["command"] == GET
        assert params["section"] == "versions"
        pages = 0
        for _ in range(10):
            pages += 1
            page = home.run(GET, params)
            assert page.exit_code == 0
            assert set(page.envelope["data"]) == {"versions"}
            seen.extend(page.envelope["data"]["versions"])
            if page.envelope["more"] is None:
                break
            params = dict(page.envelope["more"]["params"])
        else:
            raise AssertionError("paging chain did not terminate")
        assert pages >= 2
        assert seen == saved["data"]["versions"]
        # A whole get starts the same chain from the first row.
        whole = home.run(GET, {"id": saved_id})
        assert whole.exit_code == 0
        assert whole.envelope["truncated"] is True
        assert whole.envelope["data"]["versions"] == seen[
            : len(whole.envelope["data"]["versions"])
        ]
    finally:
        home.close()


def test_snapshot_unchanged_by_versions_fixtures(tmp_path):
    # The extended typical house (gateway, wired Apple TV, extra
    # sysinfo fields) must not change snapshot output at all.
    home = _canonical_home(tmp_path)
    try:
        snap = home.run("housesitter.unifi_wifi.snapshot", {})
        assert snap.exit_code == 0
        saved, _ = _tamper_saved(home, snap.envelope["saved"])
        # APs sort by name: Garage, Living Room, Office.
        assert [ap["id"] for ap in saved["data"]["aps"]] == [
            "02:00:00:00:00:03",
            "02:00:00:00:00:01",
            "02:00:00:00:00:02",
        ]
        assert len(saved["data"]["clients"]) == 14
        assert len(saved["data"]["no_ap_clients"]) == 1
        # The wired Apple TV is excluded from snapshot lists.
        names = [c.get("name") for c in saved["data"]["clients"]]
        names += [c.get("name") for c in saved["data"]["no_ap_clients"]]
        assert "Apple TV" not in names
        assert "versions" not in saved["data"]
        assert "apple_signs" not in saved["data"]
    finally:
        home.close()


def _damage_cases():
    cases = []

    def add(label, mutate):
        cases.append((label, mutate))

    def set_path(*keys, value):
        def mutate(saved):
            target = saved
            for key in keys[:-1]:
                target = target[key]
            target[keys[-1]] = value

        return mutate

    def pop_path(*keys):
        def mutate(saved):
            target = saved
            for key in keys[:-1]:
                target = target[key]
            target.pop(keys[-1], None)

        return mutate

    def row_set(index, key, value):
        return set_path("data", "versions", index, key, value=value)

    rows = ("data", "versions")
    add("data-not-dict", set_path("data", value=[]))
    add("data-missing", pop_path("data"))
    add("source-missing", pop_path("source"))
    add("versions-missing", pop_path("data", "versions"))
    add("apple-missing", pop_path("data", "apple_signs"))
    add("versions-not-list", set_path(*rows, value="x"))
    add("versions-dict", set_path(*rows, value={}))
    add("versions-empty", set_path(*rows, value=[]))
    add("apple-not-list", set_path("data", "apple_signs", value="x"))
    add("row-not-dict-str",
        lambda s: s["data"]["versions"].append("x"))
    add("row-not-dict-list",
        lambda s: s["data"]["versions"].append([1, 2]))
    add("row-not-dict-none",
        lambda s: s["data"]["versions"].append(None))
    for key in ("title", "model", "version", "count"):
        add(f"row-missing-{key}", pop_path(*rows, 2, key))
    for bad_title in ("UniFi", "unifi network", None, 123, True, ["x"]):
        add(f"title-{bad_title!r}", row_set(0, "title", bad_title))
    # UniFi Network row: exactly one, count 1, no model, and its
    # version must equal source.controller_version.
    add("network-duplicate",
        lambda s: s["data"]["versions"].append(
            dict(s["data"]["versions"][0])))
    add("network-missing",
        lambda s: s["data"]["versions"].pop(0))
    add("network-count-2", row_set(0, "count", 2))
    add("network-count-0", row_set(0, "count", 0))
    add("network-with-model", row_set(0, "model", "UDM-Pro"))
    add("network-version-mismatch", row_set(0, "version", "8.8.8"))
    add("network-version-null", row_set(0, "version", None))
    add("network-version-invalid", row_set(0, "version", "bad version"))
    add("network-version-int", row_set(0, "version", 123))
    # UniFi OS row: exactly one for unifi_os, count 1.
    add("os-missing", lambda s: s["data"]["versions"].pop(1))
    add("os-duplicate",
        lambda s: s["data"]["versions"].append(
            dict(s["data"]["versions"][1])))
    add("os-count-2", row_set(1, "count", 2))
    add("os-count-str", row_set(1, "count", "1"))
    add("os-count-float", row_set(1, "count", 1.0))
    add("os-count-bool", row_set(1, "count", True))
    add("os-model-invalid", row_set(1, "model", "bad model"))
    add("os-version-invalid", row_set(1, "version", "bad/version"))
    add("flavor-classic-with-os",
        set_path("source", "flavor", value="classic"))
    # Device rows: distinct pairs, strict counts and words.
    add("device-duplicate-pair",
        lambda s: s["data"]["versions"].append(
            dict(s["data"]["versions"][2], count=5)))
    for raw in (0, -1, True, False, 1.0, 2.5, "2", None, [1], {"n": 1}):
        add(f"device-count-{raw!r}", row_set(2, "count", raw))
    add("device-count-last-row",
        row_set(-1, "count", 0))
    for raw in ("bad model", 123, True, 1.5, ["x"], "", "x" * 65):
        add(f"device-model-{raw!r}", row_set(2, "model", raw))
    for raw in ("bad/version", 123, False, 1.5, {"v": 1}, "v" * 65):
        add(f"device-version-{raw!r}", row_set(2, "version", raw))
    # Apple signs: known words only, no repeats.
    for bad in ("apple", "Manufacturer", "", 123, None, True, ["x"]):
        add(f"apple-{bad!r}",
            set_path("data", "apple_signs", value=[bad]))
    add("apple-repeat-manufacturer",
        set_path("data", "apple_signs",
                 value=["manufacturer", "manufacturer"]))
    add("apple-repeat-device",
        set_path("data", "apple_signs",
                 value=["device_name", "device_name"]))
    # Source block.
    add("source-kind-wrong", set_path("source", "kind", value="other"))
    add("source-kind-missing", pop_path("source", "kind"))
    add("source-flavor-auto",
        set_path("source", "flavor", value="auto"))
    add("source-flavor-missing", pop_path("source", "flavor"))
    add("source-flavor-none", set_path("source", "flavor", value=None))
    add("source-site-dots", set_path("source", "site", value="../x"))
    add("source-site-empty", set_path("source", "site", value=""))
    add("source-site-int", set_path("source", "site", value=123))
    add("source-site-missing", pop_path("source", "site"))
    add("source-cv-invalid",
        set_path("source", "controller_version", value="bad version"))
    add("source-cv-int",
        set_path("source", "controller_version", value=123))
    add("source-cv-bool",
        set_path("source", "controller_version", value=True))
    add("source-not-dict", set_path("source", value="unifi"))
    # Header fields.
    add("collected-missing", pop_path("collected_at"))
    add("collected-none", set_path("collected_at", value=None))
    add("collected-int", set_path("collected_at", value=123))
    add("collected-text", set_path("collected_at", value="not-a-date"))
    add("collected-impossible",
        set_path("collected_at", value="2026-13-40T99:99:99Z"))
    add("label-int", set_path("label", value=123))
    add("label-list", set_path("label", value=["x"]))
    add("label-bool", set_path("label", value=True))
    add("warnings-str", set_path("warnings", value="x"))
    add("warnings-int", set_path("warnings", value=123))
    add("warnings-item-int", set_path("warnings", value=[123]))
    add("warnings-item-none", set_path("warnings", value=[None]))
    add("warnings-dict", set_path("warnings", value={"a": 1}))
    return cases


def test_get_versions_damaged_saves_fail_whole_and_section(tmp_path):
    home = _canonical_home(tmp_path)
    try:
        saved_id = home.run(VERSIONS, {}).envelope["saved"]
        original, path = _tamper_saved(home, saved_id)
        for label, mutate in _damage_cases():
            saved = copy.deepcopy(original)
            mutate(saved)
            path.write_text(json.dumps(saved), encoding="utf-8")
            for params in (
                {"id": saved_id},
                # Damage counts even in rows before the requested offset.
                {"id": saved_id, "section": "versions", "offset": 999},
            ):
                outcome = home.run(GET, params)
                assert outcome.exit_code == 1, (label, params)
                assert outcome.envelope["error"]["code"] == (
                    "upstream_unexpected"
                ), (label, params)
                assert outcome.envelope["error"]["message"] == DAMAGED, (
                    label,
                    params,
                )
            path.write_text(
                json.dumps(original), encoding="utf-8"
            )
        # The restored original reads cleanly again.
        assert home.run(GET, {"id": saved_id}).exit_code == 0
    finally:
        home.close()


def test_get_versions_classic_save_rules(tmp_path):
    home = _canonical_home(tmp_path, flavor="classic")
    try:
        saved_id = home.run(VERSIONS, {}).envelope["saved"]
        original, path = _tamper_saved(home, saved_id)
        assert home.run(GET, {"id": saved_id}).exit_code == 0
        # A UniFi OS row in a classic save is damage.
        saved = copy.deepcopy(original)
        saved["data"]["versions"].insert(
            1, row("UniFi OS", "UDM-Pro", "3.2.12")
        )
        path.write_text(json.dumps(saved), encoding="utf-8")
        for params in (
            {"id": saved_id},
            {"id": saved_id, "section": "versions", "offset": 0},
        ):
            outcome = home.run(GET, params)
            assert outcome.exit_code == 1, params
            assert outcome.envelope["error"]["message"] == DAMAGED, params
        # Claiming unifi_os without the row is damage too.
        saved = copy.deepcopy(original)
        saved["source"]["flavor"] = "unifi_os"
        path.write_text(json.dumps(saved), encoding="utf-8")
        outcome = home.run(GET, {"id": saved_id})
        assert outcome.exit_code == 1
        assert outcome.envelope["error"]["message"] == DAMAGED
    finally:
        home.close()


def test_get_versions_valid_controls_pass(tmp_path):
    home = _canonical_home(tmp_path)
    try:
        saved_id = home.run(VERSIONS, {}).envelope["saved"]
        original, path = _tamper_saved(home, saved_id)

        def check(label, mutate):
            saved = copy.deepcopy(original)
            mutate(saved)
            path.write_text(json.dumps(saved), encoding="utf-8")
            outcome = home.run(GET, {"id": saved_id})
            assert outcome.exit_code == 0, (label, outcome.envelope)
            path.write_text(json.dumps(original), encoding="utf-8")

        check("warnings-missing", lambda s: s.pop("warnings", None))
        check("warnings-empty", lambda s: s.__setitem__("warnings", []))
        check("label-missing", lambda s: s.pop("label", None))
        check("label-string", lambda s: s.__setitem__("label", "a note"))

        def null_os(saved):
            saved["data"]["versions"][1]["model"] = None
            saved["data"]["versions"][1]["version"] = None

        check("os-both-null", null_os)

        def null_cv(saved):
            saved["source"]["controller_version"] = None
            saved["data"]["versions"][0]["version"] = None

        check("cv-both-null", null_cv)

        def missing_cv(saved):
            saved["source"].pop("controller_version", None)
            saved["data"]["versions"][0]["version"] = None

        check("cv-key-missing", missing_cv)
        check(
            "device-null-pair",
            lambda s: s["data"]["versions"][2].update(
                model=None, version=None
            ),
        )
        check(
            "apple-empty",
            lambda s: s["data"].__setitem__("apple_signs", []),
        )
        check(
            "count-huge",
            lambda s: s["data"]["versions"][2].__setitem__(
                "count", 10**20
            ),
        )
    finally:
        home.close()


def test_get_versions_restates_collection_warnings(tmp_path):
    routes = vroutes(
        sysinfo=OS_SYSINFO,
        devices=[
            device("02:00:00:00:00:01"),
            {"model": "NoMac"},
            "junk",
        ],
        stations=[],
    )
    home = SavedHome(
        tmp_path, routes, config={"tls": {"insecure": True}}
    )
    try:
        made = home.run(VERSIONS, {})
        assert made.exit_code == 0
        warnings = made.envelope["warnings"]
        assert sorted(warnings) == [
            TLS_WARNING, "UniFi device records skipped: 2"
        ]
        saved_id = made.envelope["saved"]
        for params in (
            {"id": saved_id},
            {"id": saved_id, "section": "versions", "offset": 0},
        ):
            outcome = home.run(GET, params)
            assert outcome.exit_code == 0, params
            assert outcome.envelope["warnings"] == warnings, params
    finally:
        home.close()


def test_get_versions_forged_warnings_dropped(tmp_path):
    home = _canonical_home(tmp_path)
    try:
        saved_id = home.run(VERSIONS, {}).envelope["saved"]
        saved, path = _tamper_saved(home, saved_id)
        saved["warnings"] = [
            "UniFi device records skipped: 03",  # leading zero: drop
            "UniFi device records skipped: 3",
            TLS_WARNING,
            "UniFi device records skipped: 0",  # zero: drop
            "UniFi device records skipped: 1000000001",  # over cap: drop
            "UniFi device records skipped: 1000000000",
            "UniFi device records skipped: 3",  # duplicate: drop
            "UniFi device records skipped: 3 ",  # trailing space: drop
            "unifi device records skipped: 4",  # case changed: drop
            "PLANTED-SECRET-forged-warning",
            "2 duplicate AP MAC addresses were left out",
            "2 duplicate AP MAC address were left out",  # grammar: drop
        ]
        path.write_text(json.dumps(saved), encoding="utf-8")
        expected = [
            "UniFi device records skipped: 3",
            TLS_WARNING,
            "UniFi device records skipped: 1000000000",
            "2 duplicate AP MAC addresses were left out",
        ]
        for params in (
            {"id": saved_id},
            {"id": saved_id, "section": "versions", "offset": 0},
        ):
            outcome = home.run(GET, params)
            assert outcome.exit_code == 0, params
            assert outcome.envelope["warnings"] == expected, params
            assert "PLANTED-SECRET" not in json.dumps(outcome.envelope)
    finally:
        home.close()
