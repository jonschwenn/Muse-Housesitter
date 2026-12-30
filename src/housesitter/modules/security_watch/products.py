"""Product and model matching (spec section 5.2).

Pure helpers only: no I/O. Every function treats its inputs as
untrusted data and returns a fallback instead of raising.
"""

from __future__ import annotations

from typing import NamedTuple

from .models import MODELS

_NETWORK_NAMES = frozenset({"unifinetworkapplication", "unifinetworkserver"})

_NOT_WATCHED_NAMES = frozenset(
    {
        "unifiprotectapplication",
        "unifiaccessapplication",
        "unifitalkapplication",
        "unificonnectapplication",
    }
)

_HARDWARE_PRODUCTS = frozenset(
    {"unifi_os", "unifi_gateway", "unifi_ap", "unifi_switch"}
)

_KIND_TO_PRODUCT = {
    "console": "unifi_gateway",
    "gateway": "unifi_gateway",
    "ap": "unifi_ap",
    "switch": "unifi_switch",
}

_TITLE_TO_PRODUCT = {
    "homeassistantcore": "ha_core",
    "homeassistantsupervisor": "ha_supervisor",
    "homeassistantoperatingsystem": "ha_os",
    "unifinetwork": "unifi_network",
    "esphome": "esphome",
    "esphomedevicebuilder": "esphome",
}

# Titles (normalised) that turn community products on (coverage
# section 3). Z-Wave JS titles are only used for that decision:
# their rows are never compared or listed as installed.
_ESPHOME_TITLES = frozenset({"esphome", "esphomedevicebuilder"})
_ZWAVE_TITLES = frozenset({"zwavejs", "zwavejsui"})


def _build_indexes():
    code_to_index = {}
    known_names = set()
    for index, row in enumerate(MODELS):
        _kind, family, names, codes = row
        known_names.add(family)
        known_names.update(names)
        for code in codes:
            code_to_index.setdefault(code.upper(), index)
    return code_to_index, frozenset(known_names)


_CODE_TO_INDEX, _KNOWN_NAMES = _build_indexes()


def normalise_name(text):
    """Lowercase, write ``+`` as ``plus``, keep only ASCII letters/digits."""
    if not isinstance(text, str):
        return ""
    lowered = text.lower().replace("+", "plus")
    return "".join(
        char for char in lowered if "a" <= char <= "z" or "0" <= char <= "9"
    )


def advisory_product(ecosystem, name):
    """Map an advisory ecosystem/name pair to a product id, or None."""
    if name is None or (isinstance(name, str) and name == ""):
        if normalise_name(ecosystem) == "homeassistantcore":
            return "ha_core"
        return None
    normalised = normalise_name(name)
    if normalised in ("homeassistant", "homeassistantcore"):
        return "ha_core"
    if normalised == "homeassistantsupervisor":
        return "ha_supervisor"
    if normalised == "homeassistantoperatingsystem":
        return "ha_os"
    return None


def cve_name_status(name):
    """Classify a CVE product name as known, not_watched or unknown."""
    normalised = normalise_name(name)
    if normalised in _NETWORK_NAMES:
        return "known"
    if normalised in _NOT_WATCHED_NAMES:
        return "not_watched"
    if normalised in _KNOWN_NAMES:
        return "known"
    return "unknown"


class Installed(NamedTuple):
    """One installed product: product id, model code or None, version or None."""

    product: str
    model: str | None
    version: str | None


class Inventory(NamedTuple):
    """Installed rows mapped to products, plus unmatched models."""

    installed: tuple
    unmatched: tuple
    console_known: bool | None


def _row_index_for_code(model):
    """MODELS row index for a controller code, ignoring case, or None."""
    if not isinstance(model, str) or len(model) > 32:
        return None
    return _CODE_TO_INDEX.get(model.upper())


def cve_matches(name, item):
    """Return whether a CVE product name covers an installed item."""
    try:
        product = getattr(item, "product", None)
        model = getattr(item, "model", None)
    except Exception:
        return False
    if not isinstance(product, str):
        return False
    normalised = normalise_name(name)
    if normalised in _NETWORK_NAMES:
        return product == "unifi_network"
    if product not in _HARDWARE_PRODUCTS:
        return False
    index = _row_index_for_code(model)
    if index is None:
        return False
    _kind, family, names, _codes = MODELS[index]
    return normalised == family or normalised in names


def _text_or_none(value):
    return value if isinstance(value, str) else None


def _also_flag(also_watch, key, default):
    getter = getattr(also_watch, "get", None)
    if callable(getter):
        try:
            return getter(key, default) is True
        except Exception:
            return False
    return False


def _previous_watch(previous_memory, key):
    if isinstance(previous_memory, dict):
        watch = previous_memory.get("community_watch")
        if isinstance(watch, dict):
            return watch.get(key) is True
    return False


def community_watch(records, also_watch, previous_memory=None):
    """Which of ESPHome and Z-Wave JS are watched (coverage section 3).

    A product is watched when its ``also_watch`` switch is on, or
    when the newest usable Home Assistant ``versions`` save has a
    matching title (matched on the full normalised title). When
    Home Assistant is enabled but has no usable save, whatever was
    watched at the last check is kept. A usable save without the
    row, or Home Assistant off, stops the watch.
    """
    result = {"esphome": False, "zwave_js": False}
    ha_record = None
    try:
        record_list = (
            list(records) if records is not None else []
        )
    except Exception:
        record_list = []
    for record in record_list:
        try:
            if getattr(record, "module_id", None) == "home_assistant":
                ha_record = record
                break
        except Exception:
            continue
    for key, titles in (
        ("esphome", _ESPHOME_TITLES),
        ("zwave_js", _ZWAVE_TITLES),
    ):
        if _also_flag(also_watch, key, False):
            result[key] = True
            continue
        if ha_record is None:
            continue
        try:
            problem = getattr(ha_record, "problem", None)
        except Exception:
            problem = "unreadable"
        if problem is not None:
            result[key] = _previous_watch(previous_memory, key)
            continue
        try:
            rows = list(getattr(ha_record, "versions", None) or ())
        except Exception:
            rows = []
        for row in rows:
            try:
                title = getattr(row, "title", None)
            except Exception:
                continue
            if normalise_name(title) in titles:
                result[key] = True
                break
    return result


def installed_products(rows):
    """Map installed-version rows to an Inventory.

    Rows are objects with ``title``, ``model`` and ``version``
    attributes. Titles are matched after normalisation; other titles
    are ignored. A ``UniFi device`` row whose model is the same as a
    ``UniFi OS`` row's is skipped wherever the OS row sits.
    """
    try:
        if rows is None or isinstance(rows, (str, bytes)):
            row_list = []
        else:
            row_list = list(rows)
    except Exception:
        row_list = []

    entries = []
    for row in row_list:
        try:
            title = getattr(row, "title", None)
        except Exception:
            continue
        normalised_title = normalise_name(title)
        if normalised_title not in _TITLE_TO_PRODUCT and normalised_title not in (
            "unifios",
            "unifidevice",
        ):
            continue
        try:
            model = _text_or_none(getattr(row, "model", None))
            version = _text_or_none(getattr(row, "version", None))
        except Exception:
            continue
        entries.append((normalised_title, model, version))

    os_models = [model for title, model, _version in entries if title == "unifios"]
    has_os_row = len(os_models) > 0
    os_row_indexes = set()
    os_texts = set()
    for model in os_models:
        if model is None:
            continue
        os_texts.add(model.casefold())
        index = _row_index_for_code(model)
        if index is not None:
            os_row_indexes.add(index)

    console_known = None
    if has_os_row:
        first_index = _row_index_for_code(os_models[0])
        console_known = (
            first_index is not None and MODELS[first_index][0] == "console"
        )

    installed = []
    unmatched = set()
    for title, model, version in entries:
        if title == "unifios":
            installed.append(Installed("unifi_os", model, version))
        elif title == "unifidevice":
            if model is None:
                continue
            index = _row_index_for_code(model)
            if index is not None and index in os_row_indexes:
                continue
            if model.casefold() in os_texts:
                continue
            if index is None:
                unmatched.add(model)
                continue
            product = _KIND_TO_PRODUCT.get(MODELS[index][0])
            if product is None:
                unmatched.add(model)
                continue
            installed.append(Installed(product, model, version))
        else:
            product = _TITLE_TO_PRODUCT.get(title)
            if product is not None:
                installed.append(Installed(product, None, version))

    return Inventory(
        tuple(installed), tuple(sorted(unmatched)), console_known
    )
