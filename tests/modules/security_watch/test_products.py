"""Tests for security_watch.products (spec section 5.2)."""

from __future__ import annotations

from typing import NamedTuple

import pytest

from housesitter.modules.security_watch import products

normalise_name = products.normalise_name
advisory_product = products.advisory_product
cve_name_status = products.cve_name_status
cve_matches = products.cve_matches
installed_products = products.installed_products
Installed = products.Installed
Inventory = products.Inventory


class Row(NamedTuple):
    title: str
    model: str | None
    version: str | None


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Home Assistant Core", "homeassistantcore"),
        ("UAP-Outdoor+", "uapoutdoorplus"),
        ("U6+", "u6plus"),
        ("A+B++C", "aplusbplusplusc"),
        ("UniFi OS", "unifios"),
        ("UDM-Pro", "udmpro"),
        ("", ""),
        ("!!!", ""),
        ("Café", "caf"),
        ("naïve2", "nave2"),
        ("ABC123", "abc123"),
        ("a_b-c.d/e", "abcde"),
        ("\x00A\x1fB‮C", "abc"),
        ("ＡＢＣ１２３", ""),
        (None, ""),
        (123, ""),
        (["x"], ""),
        (b"ABC", ""),
        (True, ""),
    ],
)
def test_normalise_name(text, expected):
    assert normalise_name(text) == expected


def test_normalise_name_huge():
    assert normalise_name("A" * 100000) == "a" * 100000
    assert len(normalise_name("+" * 100000)) == 400000


@pytest.mark.parametrize(
    "ecosystem,name,expected",
    [
        ("anything", "Home Assistant", "ha_core"),
        ("anything", "homeassistant", "ha_core"),
        ("anything", "Home Assistant Core", "ha_core"),
        ("anything", "HOME ASSISTANT CORE", "ha_core"),
        ("anything", "Home-Assistant_Core!", "ha_core"),
        ("home assistant core", "", "ha_core"),
        ("Home Assistant Core", None, "ha_core"),
        ("home-assistant-core", "", "ha_core"),
        ("home assistant os", "", None),
        (None, None, None),
        ("", "", None),
        ("home assistant core", "   ", None),
        ("home assistant core", 123, None),
        ("home assistant core", [], None),
        ("anything", "Home Assistant Supervisor", "ha_supervisor"),
        ("home assistant core", "Home Assistant Supervisor", "ha_supervisor"),
        (None, "Home Assistant Supervisor", "ha_supervisor"),
        ("anything", "Home Assistant Operating System", "ha_os"),
        ("anything", "Home Assistant Os", None),
        ("anything", "Home Assistant Core Plus", None),
        ("anything", "Home Assistant+", None),
        ("anything", "Supervisor", None),
        ("anything", "", None),
        ("anything", None, None),
        ("anything", "UniFi Network", None),
    ],
)
def test_advisory_product(ecosystem, name, expected):
    assert advisory_product(ecosystem, name) == expected


@pytest.mark.parametrize(
    "name,expected",
    [
        ("UniFi Network Application", "known"),
        ("UniFi Network Server", "known"),
        ("unifi-network-server", "known"),
        ("UniFi Protect Application", "not_watched"),
        ("UniFi Access Application", "not_watched"),
        ("UniFi Talk Application", "not_watched"),
        ("UniFi Connect Application", "not_watched"),
        ("UniFi Protect AI Key", "unknown"),
        ("UniFi Protect", "unknown"),
        ("UniFi Access", "unknown"),
        ("UniFi Network", "unknown"),
        ("UniFi Access Points", "known"),
        ("Dream Machines", "known"),
        ("Dream Routers", "known"),
        ("Dream Wall", "known"),
        ("Cloud Gateways", "known"),
        ("Express", "known"),
        ("Express 7", "known"),
        ("Enterprise Firewalls", "known"),
        ("Enterprise Fortress Gateway", "known"),
        ("Enterprise Firewall Core", "known"),
        ("UniFi Gateways", "known"),
        ("UniFi OS Server", "known"),
        ("UniFi Switches", "known"),
        ("UDM-Pro", "known"),
        ("U7-LR", "known"),
        ("U6+", "known"),
        ("UAP-Outdoor+", "known"),
        ("SomeCamera", "unknown"),
        ("", "unknown"),
        (None, "unknown"),
        (123, "unknown"),
        ("UniFi Protect Application Plus", "unknown"),
    ],
)
def test_cve_name_status(name, expected):
    assert cve_name_status(name) == expected


def _item(product, model):
    return Installed(product, model, "1.2.3")


@pytest.mark.parametrize(
    "name,item,expected",
    [
        ("UniFi Network Application", _item("unifi_network", None), True),
        ("UniFi Network Server", _item("unifi_network", None), True),
        ("UniFi Network Application", _item("unifi_os", "UDMPRO"), False),
        ("UniFi Network Server", _item("ha_core", None), False),
        ("UniFi Network", _item("unifi_network", None), False),
        ("Dream Machines", _item("unifi_os", "UDMPRO"), True),
        ("UDM-Pro", _item("unifi_os", "UDMPRO"), True),
        ("dream-machines!", _item("unifi_os", "UDMPRO"), True),
        ("Dream Machines", _item("unifi_os", "udmpro"), True),
        ("Dream Machines", _item("unifi_os", "UdMpRo"), True),
        ("Dream Machines", _item("unifi_os", "UDMP"), True),
        ("UDM-Pro", _item("unifi_os", "UDMP"), True),
        ("UDM", _item("unifi_os", "UDMPRO"), False),
        ("UDM", _item("unifi_os", "UDM"), True),
        ("Cloud Gateways", _item("unifi_os", "UDRULT"), True),
        ("UCG-Ultra", _item("unifi_os", "UDRULT"), True),
        ("UniFi Gateways", _item("unifi_gateway", "UXGPRO"), True),
        ("UXG-Pro", _item("unifi_gateway", "UXGPRO"), True),
        ("Dream Machines", _item("unifi_gateway", "UDMPRO"), True),
        ("U7-LR", _item("unifi_ap", "UAPA6B3"), True),
        ("U7-LR", _item("unifi_ap", "U7LR"), False),
        ("UAP-AC-LR", _item("unifi_ap", "U7LR"), True),
        ("UniFi Access Points", _item("unifi_ap", "U7LR"), True),
        ("UniFi Access Points", _item("unifi_ap", "UAPA6B3"), True),
        ("UniFi Switches", _item("unifi_ap", "UAPA6B3"), False),
        ("UniFi Switches", _item("unifi_switch", "USWED05"), True),
        ("USW-Industrial", _item("unifi_switch", "USWED05"), True),
        ("UniFi Access Points", _item("unifi_switch", "USWED05"), False),
        ("UniFi Gateways", _item("unifi_switch", "USWED05"), False),
        ("Home Assistant", _item("ha_core", None), False),
        ("Dream Machines", _item("ha_os", None), False),
        ("Dream Machines", _item("unifi_os", None), False),
        ("Dream Machines", _item("unifi_os", "NOPE123"), False),
        ("Dream Machines", _item("unifi_os", 123), False),
        ("Dream Machines", _item("unifi_os", "UDM-Pro"), False),
        ("Dream Machines", _item("unknown_product", "UDMPRO"), False),
        (None, _item("unifi_os", "UDMPRO"), False),
        (123, _item("unifi_os", "UDMPRO"), False),
        ("", _item("unifi_os", "UDMPRO"), False),
        ("Dream Machines", None, False),
        ("Dream Machines", "string", False),
        ("Dream Machines", Installed("unifi_os", "UDMPRO", None), True),
    ],
)
def test_cve_matches(name, item, expected):
    assert cve_matches(name, item) is expected


def test_installed_namedtuple_fields():
    item = Installed("ha_core", None, "1.2.3")
    assert (item.product, item.model, item.version) == ("ha_core", None, "1.2.3")
    inventory = Inventory((item,), ("X1",), None)
    assert inventory.installed == (item,)
    assert inventory.unmatched == ("X1",)
    assert inventory.console_known is None


def test_installed_products_home_assistant_and_network():
    rows = [
        Row("Home Assistant Core", "IGNORED", "2026.1.0"),
        Row("Home Assistant Supervisor", "IGNORED", "2026.2.0"),
        Row("Home Assistant Operating System", None, None),
        Row("UniFi Network", "IGNORED", "10.1.89"),
        Row("Home Assistant Frontend", "X", "1.2.3"),
        Row("ESPHome", "Y", "2.0.0"),
    ]
    assert installed_products(rows) == Inventory(
        (
            Installed("ha_core", None, "2026.1.0"),
            Installed("ha_supervisor", None, "2026.2.0"),
            Installed("ha_os", None, None),
            Installed("unifi_network", None, "10.1.89"),
            Installed("esphome", None, "2.0.0"),
        ),
        (),
        None,
    )


def test_installed_products_title_normalisation():
    rows = [
        Row("HOME ASSISTANT CORE", None, "2026.1.0"),
        Row("home-assistant core", None, "2026.1.1"),
        Row("UniFi OS!", "UDMPRO", "5.1.20"),
    ]
    inventory = installed_products(rows)
    assert inventory.installed[0] == Installed("ha_core", None, "2026.1.0")
    assert inventory.installed[1] == Installed("ha_core", None, "2026.1.1")
    assert inventory.installed[2] == Installed("unifi_os", "UDMPRO", "5.1.20")
    assert inventory.console_known is True


def test_installed_products_os_and_device_kinds():
    rows = [
        Row("UniFi OS", "udmpro", "5.1.20"),
        Row("UniFi device", "UXGPRO", "1.2.3"),
        Row("UniFi device", "U7PRO", "6.0.0"),
        Row("UniFi device", "USWED05", "2.0.0"),
        Row("UniFi device", None, "9.9.9"),
    ]
    inventory = installed_products(rows)
    assert inventory.installed == (
        Installed("unifi_os", "udmpro", "5.1.20"),
        Installed("unifi_gateway", "UXGPRO", "1.2.3"),
        Installed("unifi_ap", "U7PRO", "6.0.0"),
        Installed("unifi_switch", "USWED05", "2.0.0"),
    )
    assert inventory.unmatched == ()
    assert inventory.console_known is True


def test_installed_products_device_console_maps_to_gateway():
    inventory = installed_products([Row("UniFi device", "UDMPRO", None)])
    assert inventory.installed == (Installed("unifi_gateway", "UDMPRO", None),)
    assert inventory.console_known is None


@pytest.mark.parametrize(
    "code",
    [
        "UDMPRO",
        "UDR",
        "UDW",
        "UCGMAX",
        "UX",
        "UX7",
        "EFG",
        "EFGCORE",
        "UCGFIBER",
        "UOSSERVER",
        "udmpro",
    ],
)
def test_installed_products_console_families(code):
    inventory = installed_products([Row("UniFi OS", code, "1.2.3")])
    assert inventory.console_known is True
    device = installed_products([Row("UniFi device", code, "1.2.3")])
    assert device.installed == (Installed("unifi_gateway", code, "1.2.3"),)


@pytest.mark.parametrize("code", ["UXGPRO", "NOPE123", "udm-pro", ""])
def test_installed_products_console_known_false(code):
    inventory = installed_products([Row("UniFi OS", code, "1.2.3")])
    assert inventory.console_known is False
    assert inventory.installed == (Installed("unifi_os", code, "1.2.3"),)


def test_installed_products_os_model_none():
    inventory = installed_products([Row("UniFi OS", None, "5.1.20")])
    assert inventory.installed == (Installed("unifi_os", None, "5.1.20"),)
    assert inventory.console_known is False


def test_installed_products_skips_device_matching_os_text_after_os():
    rows = [
        Row("UniFi OS", "UDMPRO", "5.1.20"),
        Row("UniFi device", "udmpro", "5.1.20"),
    ]
    inventory = installed_products(rows)
    assert inventory.installed == (Installed("unifi_os", "UDMPRO", "5.1.20"),)
    assert inventory.unmatched == ()


def test_installed_products_skips_device_matching_os_before_os():
    rows = [
        Row("UniFi device", "UDMPRO", "5.1.20"),
        Row("UniFi OS", "UDMPRO", "5.1.20"),
    ]
    inventory = installed_products(rows)
    assert inventory.installed == (Installed("unifi_os", "UDMPRO", "5.1.20"),)
    assert inventory.unmatched == ()


def test_installed_products_skips_device_same_models_row():
    rows = [
        Row("UniFi device", "UDMP", "5.1.20"),
        Row("UniFi OS", "UDMPRO", "5.1.20"),
    ]
    inventory = installed_products(rows)
    assert inventory.installed == (Installed("unifi_os", "UDMPRO", "5.1.20"),)
    assert inventory.unmatched == ()


def test_installed_products_skips_device_same_unknown_text_as_os():
    rows = [
        Row("UniFi device", "mystery1", "5.1.20"),
        Row("UniFi OS", "MYSTERY1", "5.1.20"),
    ]
    inventory = installed_products(rows)
    assert inventory.installed == (Installed("unifi_os", "MYSTERY1", "5.1.20"),)
    assert inventory.unmatched == ()
    assert inventory.console_known is False


def test_installed_products_keeps_device_same_family_different_row():
    rows = [
        Row("UniFi OS", "UDMPRO", "5.1.20"),
        Row("UniFi device", "UDM", "5.1.20"),
    ]
    inventory = installed_products(rows)
    assert inventory.installed == (
        Installed("unifi_os", "UDMPRO", "5.1.20"),
        Installed("unifi_gateway", "UDM", "5.1.20"),
    )


def test_installed_products_unmatched_sorted_distinct():
    rows = [
        Row("UniFi device", "ZZZ9", "1.2.3"),
        Row("UniFi device", "AAA1", "1.2.3"),
        Row("UniFi device", "ZZZ9", "4.5.6"),
        Row("UniFi device", "abc1", "1.2.3"),
        Row("UniFi device", "ABC1", "1.2.3"),
    ]
    inventory = installed_products(rows)
    assert inventory.installed == ()
    assert inventory.unmatched == ("AAA1", "ABC1", "ZZZ9", "abc1")


def test_installed_products_preserves_input_order():
    rows = [
        Row("UniFi device", "USWED05", "2.0.0"),
        Row("Home Assistant Core", None, "2026.1.0"),
        Row("UniFi OS", "UDMPRO", "5.1.20"),
        Row("UniFi device", "U7PRO", "6.0.0"),
    ]
    inventory = installed_products(rows)
    assert [item.product for item in inventory.installed] == [
        "unifi_switch",
        "ha_core",
        "unifi_os",
        "unifi_ap",
    ]


def test_installed_products_hostile_rows():
    assert installed_products(None) == Inventory((), (), None)
    assert installed_products("junk") == Inventory((), (), None)
    assert installed_products(123) == Inventory((), (), None)
    assert installed_products([]) == Inventory((), (), None)
    rows = [None, "x", 123, Row(None, "UDMPRO", "1.2.3")]
    assert installed_products(rows) == Inventory((), (), None)


def test_installed_products_does_not_mutate_input():
    rows = [Row("UniFi device", "NOPE1", "1.2.3")]
    snapshot = list(rows)
    installed_products(rows)
    assert rows == snapshot
