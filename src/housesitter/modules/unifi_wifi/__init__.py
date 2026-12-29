"""UniFi WiFi radio metrics (read-only).

Gathers access-point radio conditions and wireless client readings
from a local UniFi Network controller and hands them to Muse.
It never changes anything upstream: every allow-listed path is a
read (plus login/logout, which the API needs).
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from typing import Any

from housesitter import sdk
from housesitter.modules.unifi_wifi import normalise
from housesitter.modules.unifi_wifi import versions as versions_mod

_SITE_PATTERN = r"[A-Za-z0-9_-]{1,64}"
# Port 1..65535 with no leading zeros (a bare host has no colon, so an
# out-of-range port can never hide inside the host part; bracketed IPv6
# literals keep working).
_PORT_PATTERN = (
    r"(6553[0-5]|655[0-2][0-9]|65[0-4][0-9]{2}|6[0-4][0-9]{3}|"
    r"[1-5][0-9]{4}|[1-9][0-9]{0,3})"
)
_BASE_URL_PATTERN = (
    r"https://([^/\s?#@:\[]+|\[[^\]/\s?#@]+\])(:" + _PORT_PATTERN + r")?/?"
)

_SITE_PREFIX_OS = "/proxy/network/api/s/%s"
_SITE_PREFIX_CLASSIC = "/api/s/%s"

_LOGIN_OS = "/api/auth/login"
_LOGIN_CLASSIC = "/api/login"
_LOGOUT_OS = "/api/auth/logout"
_LOGOUT_CLASSIC = "/api/logout"

_UNIFI_OS = "unifi_os"
_CLASSIC = "classic"

_SNAPSHOT_TIMEOUT_MS = 60_000
_GET_TIMEOUT_MS = 10_000

_SNAPSHOT_DESCRIPTION = (
    "Read WiFi access points, radio conditions, and wireless clients "
    "from the UniFi controller: channels, widths, signals, rates, and "
    "retries. Read-only. Logs in, reads, logs out, and saves the full "
    "snapshot locally. Takes up to a minute."
)
_VERSIONS_DESCRIPTION = (
    "Read UniFi software and firmware versions from the controller: "
    "the UniFi Network application, UniFi OS, and each device model "
    "and version. Read-only. Logs in, reads, logs out, and saves the "
    "result locally. Takes up to a minute."
)
_GET_DESCRIPTION = (
    "Return a saved UniFi WiFi snapshot or versions result, or one "
    "page of its AP, client, or version list. Read-only. Uses the "
    "local store, no network."
)


_SOURCE_FIELDS = (
    sdk.Field("source.kind", "string", nullable=False),
    sdk.Field("source.flavor", "string", nullable=False),
    sdk.Field("source.controller_version", "string"),
    sdk.Field("source.site", "string", nullable=False),
)

_VERSION_FIELDS = (
    sdk.Field("data.versions", "array", nullable=False),
    sdk.Field("data.versions[].title", "string", nullable=False),
    sdk.Field("data.versions[].model", "string"),
    sdk.Field("data.versions[].version", "string"),
    sdk.Field("data.versions[].count", "integer", nullable=False),
    sdk.Field("data.apple_signs", "array", nullable=False),
    sdk.Field("data.apple_signs[]", "string", nullable=False),
)


def _fields() -> tuple:
    f = sdk.Field
    return (
        f("data.summary", "object", nullable=False),
        f("data.summary.ap_count", "integer", nullable=False),
        f("data.summary.ap_online_count", "integer", nullable=False),
        f("data.summary.client_count", "integer", nullable=False),
        f("data.summary.no_ap_client_count", "integer", nullable=False),
        f("data.summary.clients_by_band", "array", nullable=False),
        f("data.summary.clients_by_band[].band", "string",
          nullable=False),
        f("data.summary.clients_by_band[].count", "integer",
          nullable=False),
        f("data.summary.clients_by_ap", "array", nullable=False),
        f("data.summary.clients_by_ap[].ap_id", "string",
          identifier=True),
        f("data.summary.clients_by_ap[].ap_name", "string",
          untrusted=True),
        f("data.summary.clients_by_ap[].count", "integer",
          nullable=False),
        f("data.summary.clients_by_ssid", "array", nullable=False),
        f("data.summary.clients_by_ssid[].ssid", "string",
          untrusted=True),
        f("data.summary.clients_by_ssid[].count", "integer",
          nullable=False),
        f("data.aps", "array", nullable=False),
        f("data.aps[].id", "string", nullable=False, identifier=True),
        f("data.aps[].name", "string", untrusted=True),
        f("data.aps[].model", "string"),
        f("data.aps[].firmware", "string"),
        f("data.aps[].online", "boolean", nullable=False),
        f("data.aps[].uptime_s", "integer"),
        f("data.aps[].client_count", "integer"),
        f("data.aps[].satisfaction_pct", "integer"),
        f("data.aps[].uplink_type", "string"),
        f("data.aps[].uplink_speed_mbps", "integer"),
        f("data.aps[].uptime_ratio_to_peers", "number"),
        f("data.aps[].radios", "array", nullable=False),
        f("data.aps[].radios[].band", "string", nullable=False),
        f("data.aps[].radios[].channel", "integer"),
        f("data.aps[].radios[].channel_setting", "string"),
        f("data.aps[].radios[].width_mhz", "integer"),
        f("data.aps[].radios[].tx_power_dbm", "integer"),
        f("data.aps[].radios[].tx_power_mode", "string"),
        f("data.aps[].radios[].channel_utilization_pct", "integer"),
        f("data.aps[].radios[].self_rx_pct", "integer"),
        f("data.aps[].radios[].self_tx_pct", "integer"),
        f("data.aps[].radios[].client_count", "integer"),
        f("data.aps[].radios[].satisfaction_pct", "integer"),
        f("data.aps[].radios[].tx_retry_pct_cumulative", "number"),
        f("data.aps[].radios[].state", "string"),
        f("data.aps[].radios[].channel_reported", "integer"),
        f("data.aps[].bands", "array", nullable=False),
        f("data.aps[].bands[].band", "string", nullable=False),
        f("data.aps[].bands[].radio_count", "integer", nullable=False),
        f("data.aps[].bands[].other_airtime_pct", "integer"),
        f("data.aps[].bands[].client_count", "integer", nullable=False),
        f("data.aps[].bands[].client_count_reported", "integer"),
        f("data.aps[].bands[].signal_clients_with_data", "integer",
          nullable=False),
        f("data.aps[].bands[].signal_median_dbm", "number"),
        f("data.aps[].bands[].tx_rate_clients_with_data", "integer",
          nullable=False),
        f("data.aps[].bands[].tx_rate_median_mbps", "number"),
        f("data.aps[].bands[].rx_rate_clients_with_data", "integer",
          nullable=False),
        f("data.aps[].bands[].rx_rate_median_mbps", "number"),
        f("data.aps[].bands[].retry_clients_with_data", "integer",
          nullable=False),
        f("data.aps[].bands[].tx_retry_pct_recent_median", "number"),
        f("data.clients", "array", nullable=False),
        f("data.clients[].id", "string", nullable=False,
          identifier=True),
        f("data.clients[].ip", "string", identifier=True),
        f("data.clients[].name", "string", untrusted=True),
        f("data.clients[].vendor", "string", nullable=False,
          untrusted=True),
        f("data.clients[].private_mac", "boolean", nullable=False),
        f("data.clients[].ssid", "string", untrusted=True),
        f("data.clients[].ap_id", "string", identifier=True),
        f("data.clients[].ap_name", "string", untrusted=True),
        f("data.clients[].band", "string", nullable=False),
        f("data.clients[].channel", "integer"),
        f("data.clients[].wifi_standard", "string"),
        f("data.clients[].wifi_standard_raw", "string"),
        f("data.clients[].signal_dbm", "integer"),
        f("data.clients[].noise_dbm", "integer"),
        f("data.clients[].tx_rate_mbps", "number"),
        f("data.clients[].rx_rate_mbps", "number"),
        f("data.clients[].satisfaction_pct", "integer"),
        f("data.clients[].tx_retry_pct_cumulative", "number"),
        f("data.clients[].tx_retry_pct_recent", "number"),
        f("data.clients[].connected_s", "integer"),
        f("data.clients[].idle_s", "integer"),
        f("data.clients[].guest", "boolean"),
        f("data.no_ap_clients", "array", nullable=False),
        f("data.no_ap_clients[].id", "string", nullable=False,
          identifier=True),
        f("data.no_ap_clients[].ip", "string", identifier=True),
        f("data.no_ap_clients[].name", "string", untrusted=True),
        f("data.no_ap_clients[].vendor", "string", nullable=False,
          untrusted=True),
        f("data.no_ap_clients[].private_mac", "boolean", nullable=False),
        f("data.no_ap_clients[].ssid", "string", untrusted=True),
        f("data.no_ap_clients[].is_wired", "boolean"),
        *_SOURCE_FIELDS,
    )


def _get_fields() -> tuple:
    return _fields() + _VERSION_FIELDS


class UniFiWifi(sdk.Module):
    """UniFi WiFi radio metrics from a local controller."""

    id = "unifi_wifi"
    title = "UniFi WiFi radio metrics"
    version = "0.1.0"
    config = {
        "base_url": sdk.Setting(
            type="string", required=True, pattern=_BASE_URL_PATTERN
        ),
        "site": sdk.Setting(
            type="string", default="default", pattern=_SITE_PATTERN
        ),
        "flavor": sdk.Setting(
            type="string", default="auto",
            enum=("auto", _UNIFI_OS, _CLASSIC),
        ),
        "auth": sdk.Setting(
            type="object",
            required=True,
            properties={
                "username": sdk.Setting(type="string", required=True),
                "password_secret": sdk.Setting(
                    type="string", required=True
                ),
            },
        ),
        "tls": sdk.TLS_SETTING,
        "request_timeout_s": sdk.Setting(
            type="number", default=15, minimum=1, maximum=60
        ),
    }
    http_allow = (
        sdk.Allow("GET", r"/"),
        sdk.Allow("POST", _LOGIN_OS),
        sdk.Allow("POST", _LOGIN_CLASSIC),
        sdk.Allow("POST", _LOGOUT_OS),
        sdk.Allow("POST", _LOGOUT_CLASSIC),
        sdk.Allow("GET", r"/logout"),
        sdk.Allow(
            "GET",
            r"/proxy/network/api/s/" + _SITE_PATTERN + r"/stat/sysinfo",
        ),
        sdk.Allow(
            "GET",
            r"/proxy/network/api/s/" + _SITE_PATTERN + r"/stat/device",
        ),
        sdk.Allow(
            "GET",
            r"/proxy/network/api/s/" + _SITE_PATTERN + r"/stat/sta",
        ),
        sdk.Allow(
            "GET", r"/api/s/" + _SITE_PATTERN + r"/stat/sysinfo"
        ),
        # doctor only: the logged-in account's own role on this site.
        sdk.Allow("GET", r"/proxy/network/api/s/" + _SITE_PATTERN + r"/self"),
        sdk.Allow("GET", r"/api/s/" + _SITE_PATTERN + r"/self"),
        sdk.Allow(
            "GET", r"/api/s/" + _SITE_PATTERN + r"/stat/device"
        ),
        sdk.Allow("GET", r"/api/s/" + _SITE_PATTERN + r"/stat/sta"),
    )
    commands = (
        sdk.Command(
            name="snapshot",
            handler="snapshot",
            description=_SNAPSHOT_DESCRIPTION,
            optional={
                "label": sdk.Param(
                    "string", "Note about this reading.", max_len=200
                ),
            },
            timeout_ms=_SNAPSHOT_TIMEOUT_MS,
            fields=_fields(),
            schema_version=2,
            collects=True,
        ),
        sdk.Command(
            name="versions",
            handler="versions",
            description=_VERSIONS_DESCRIPTION,
            timeout_ms=_SNAPSHOT_TIMEOUT_MS,
            fields=_VERSION_FIELDS + _SOURCE_FIELDS,
            schema_version=1,
            collects=True,
        ),
        sdk.Command(
            name="get",
            handler="get",
            description=_GET_DESCRIPTION,
            required={
                "id": sdk.Param("string", "Saved snapshot id to load."),
            },
            optional={
                "section": sdk.Param(
                    "string",
                    "Saved list to page.",
                    enum=("aps", "clients", "versions"),
                ),
                "offset": sdk.Param(
                    "integer", "Items to skip.", default=0, minimum=0
                ),
            },
            timeout_ms=_GET_TIMEOUT_MS,
            fields=_get_fields(),
            schema_version=2,
        ),
    )

    def check(self, ctx: sdk.Context) -> list:
        """Read-only doctor check: login, sysinfo, own role, logout."""
        flavor, session, logout_path = _connect(ctx)
        try:
            _read_stat(session, _stat_path(flavor, ctx, "sysinfo"))
            role = _role_finding(session, _self_path(flavor, ctx))
        finally:
            _logout(session, logout_path, ctx)
        return ["login ok", "site ok", role, "logout ok"]

    def snapshot(self, ctx: sdk.Context, params: dict) -> sdk.Result:
        """Log in, read sysinfo/devices/clients, log out, save."""
        flavor, session, logout_path = _connect(ctx)
        try:
            sysinfo = _read_stat(
                session, _stat_path(flavor, ctx, "sysinfo")
            )
            devices = _read_stat(
                session, _stat_path(flavor, ctx, "device")
            )
            stations = _read_stat(
                session, _stat_path(flavor, ctx, "sta")
            )
        finally:
            _logout(session, logout_path, ctx)
        aps, ap_warnings = normalise.normalise_aps(devices)
        clients, no_ap_clients, no_ap_total, client_warnings = (
            normalise.normalise_clients(stations, aps)
        )
        aps = normalise.with_derived(aps, clients)
        summary, summary_warnings = normalise.build_summary(
            aps, clients, no_ap_total
        )
        data = {
            "summary": summary,
            "aps": aps,
            "clients": clients,
            "no_ap_clients": no_ap_clients,
        }
        compact = {
            "summary": summary,
            "aps": aps,
            "clients": [normalise.compact_client(item) for item in clients],
            "no_ap_clients": no_ap_clients,
        }
        version = None
        if sysinfo:
            first = sysinfo[0]
            if isinstance(first, dict):
                raw = first.get("version")
                version = normalise._strict_word(
                    raw, normalise._MODEL_RE
                )
        source = {
            "kind": "unifi",
            "flavor": flavor,
            "controller_version": version,
            "site": ctx.config["site"],
        }
        return sdk.Result(
            data=data,
            source=source,
            compact=compact,
            paging=sdk.Paging(command="get", lists=("clients",)),
            warnings=(
                list(ap_warnings)
                + list(client_warnings)
                + list(summary_warnings)
            ),
            label=params.get("label"),
            save="snapshot",
        )

    def versions(self, ctx: sdk.Context, params: dict) -> sdk.Result:
        """Log in, read sysinfo/devices/clients, log out, save."""
        flavor, session, logout_path = _connect(ctx)
        try:
            sysinfo = _read_stat(
                session, _stat_path(flavor, ctx, "sysinfo")
            )
            devices = _read_stat(
                session, _stat_path(flavor, ctx, "device")
            )
            stations = _read_stat(
                session, _stat_path(flavor, ctx, "sta")
            )
        finally:
            _logout(session, logout_path, ctx)
        data, warnings, controller_version = versions_mod.build_versions(
            sysinfo, devices, stations, flavor
        )
        source = {
            "kind": "unifi",
            "flavor": flavor,
            "controller_version": controller_version,
            "site": ctx.config["site"],
        }
        return sdk.Result(
            data=data,
            source=source,
            paging=sdk.Paging(command="get", lists=("versions",)),
            warnings=warnings,
            save="versions",
        )

    def get(self, ctx: sdk.Context, params: dict) -> sdk.Result:
        """Load a saved result, whole or one list section from offset.

        IDs starting ``versions_`` go to ``_get_versions``. The rest of
        this method reads snapshots.

        Saved files are re-validated with the collection rules before
        anything is returned: a locally edited file can smuggle control
        characters into plain-string fields the runner does not
        sanitise. Paging offsets index the saved lists, so any unreadable
        or id-less record fails the whole ``get`` as damaged instead of
        being dropped (which would shift the offsets). The whole snapshot
        recomputes its summary from the re-validated records, except the
        saved SSID groups and no-AP count, which are validated and kept.
        """
        saved_id = params["id"]
        is_versions = saved_id.startswith("versions_")
        try:
            saved = ctx.store.load(saved_id)
        except Exception as exc:
            code = getattr(exc, "code", None)
            if code not in sdk.ERROR_CODES:
                code = "upstream_unexpected"
            raise sdk.CommandError(
                code,
                "Cannot load that saved result." if is_versions
                else "Cannot load that saved snapshot.",
            ) from None
        if is_versions:
            return _get_versions(saved, params)
        data = saved.get("data") if isinstance(saved, dict) else None
        if not isinstance(data, dict):
            raise sdk.CommandError(
                "upstream_unexpected", "Cannot load that saved snapshot."
            )
        summary = data.get("summary")
        aps = data.get("aps")
        clients = data.get("clients")
        if (
            not isinstance(summary, dict)
            or not isinstance(aps, list)
            or not isinstance(clients, list)
        ):
            raise sdk.CommandError(
                "upstream_unexpected", "Cannot load that saved snapshot."
            )
        try:
            source = normalise.revalidate_source(saved.get("source"))
        except ValueError as exc:
            raise sdk.CommandError(
                "upstream_unexpected", str(exc)
            ) from None
        collected_at = _parse_collected_at(saved.get("collected_at"))
        if collected_at is None:
            raise sdk.CommandError(
                "upstream_unexpected", "Cannot load that saved snapshot."
            )
        label = saved.get("label")
        if label is not None and not isinstance(label, str):
            raise sdk.CommandError(
                "upstream_unexpected", "Cannot load that saved snapshot."
            )
        if not normalise.saved_ids_intact(aps, clients):
            raise sdk.CommandError(
                "upstream_unexpected", normalise.DAMAGED_SNAPSHOT
            )
        if not normalise.saved_radios_intact(aps):
            raise sdk.CommandError(
                "upstream_unexpected", normalise.DAMAGED_SNAPSHOT
            )
        try:
            restated, ssid_omitted, no_ap_omitted = (
                normalise.restated_warnings(saved)
            )
        except ValueError as exc:
            raise sdk.CommandError(
                "upstream_unexpected", str(exc)
            ) from None
        section = params.get("section")
        offset = params.get("offset", 0)
        if section is None:
            if offset > 0:
                raise sdk.CommandError(
                    "bad_params",
                    "An offset without a section has no list to skip.",
                )
            clean_aps, ap_warnings = normalise.revalidate_aps(aps)
            clean_clients, client_warnings = normalise.revalidate_clients(
                clients, clean_aps
            )
            try:
                clean_no_ap = normalise.revalidate_no_ap_clients(
                    []
                    if "no_ap_clients" not in data
                    else data["no_ap_clients"],
                    clean_clients,
                )
                saved_no_ap_count = normalise.validated_no_ap_count(
                    summary, clean_no_ap, no_ap_omitted
                )
            except ValueError as exc:
                raise sdk.CommandError(
                    "upstream_unexpected", str(exc)
                ) from None
            clean_aps = normalise.with_derived(clean_aps, clean_clients)
            clean_summary, _ = normalise.build_summary(
                clean_aps, clean_clients, saved_no_ap_count
            )
            try:
                clean_summary["clients_by_ssid"] = (
                    normalise.validated_ssid_groups(
                        summary.get("clients_by_ssid"),
                        clean_clients,
                        ssid_omitted,
                    )
                )
            except ValueError as exc:
                raise sdk.CommandError(
                    "upstream_unexpected", str(exc)
                ) from None
            page = {
                "summary": clean_summary,
                "aps": clean_aps,
                "clients": clean_clients,
                "no_ap_clients": clean_no_ap,
            }
            compact = {
                "summary": clean_summary,
                "aps": clean_aps,
                "clients": [
                    normalise.compact_client(item)
                    for item in clean_clients
                ],
                "no_ap_clients": clean_no_ap,
            }
            return sdk.Result(
                data=page,
                source=source,
                compact=compact,
                paging=sdk.Paging(
                    command="get",
                    lists=("clients",),
                    params={"id": params["id"]},
                ),
                warnings=_combined_warnings(
                    restated, ap_warnings, client_warnings
                ),
                label=label,
                collected_at=collected_at,
            )
        if section == "versions":
            raise sdk.CommandError(
                "bad_params",
                "That section does not belong to a snapshot.",
            )
        clean_aps, section_ap_warnings = normalise.revalidate_aps(aps)
        clean_clients, section_client_warnings = (
            normalise.revalidate_clients(clients, clean_aps)
        )
        if section == "aps":
            # Derived from every AP and the whole client list, then paged.
            clean_aps = normalise.with_derived(clean_aps, clean_clients)
        items = clean_aps if section == "aps" else clean_clients
        page_items = list(items[offset:])
        out: dict[str, Any] = {section: page_items}
        compact_out: dict[str, Any] | None = None
        if section == "clients":
            compact_out = {
                "clients": [
                    normalise.compact_client(item)
                    for item in page_items
                ]
            }
        return sdk.Result(
            data=out,
            source=source,
            compact=compact_out,
            paging=sdk.Paging(
                command="get",
                lists=(section,),
                params={"id": params["id"]},
                start={section: offset},
            ),
            warnings=_combined_warnings(
                restated, section_ap_warnings, section_client_warnings
            ),
            label=label,
            collected_at=collected_at,
        )


def _get_versions(saved: Any, params: dict) -> sdk.Result:
    """Whole or section read of a ``versions`` save (spec section 8.5).

    The full save is revalidated first, so damage anywhere fails the
    read; rows stay in saved order and paging offsets index them.
    """
    try:
        clean = versions_mod.validate_saved_versions(saved)
    except ValueError:
        raise sdk.CommandError(
            "upstream_unexpected", versions_mod.DAMAGED_RESULT
        ) from None
    section = params.get("section")
    offset = params.get("offset", 0)
    if section is None and offset > 0:
        raise sdk.CommandError(
            "bad_params",
            "An offset without a section has no list to skip.",
        )
    if section is not None and section != "versions":
        raise sdk.CommandError(
            "bad_params",
            "That section does not belong to a versions result.",
        )
    if section is None:
        return sdk.Result(
            data=clean["data"],
            source=clean["source"],
            paging=sdk.Paging(
                command="get",
                lists=("versions",),
                params={"id": params["id"]},
            ),
            warnings=clean["warnings"],
            label=clean["label"],
            collected_at=clean["collected_at"],
        )
    page_items = list(clean["data"]["versions"][offset:])
    return sdk.Result(
        data={"versions": page_items},
        source=clean["source"],
        paging=sdk.Paging(
            command="get",
            lists=("versions",),
            params={"id": params["id"]},
            start={"versions": offset},
        ),
        warnings=clean["warnings"],
        label=clean["label"],
        collected_at=clean["collected_at"],
    )


def _combined_warnings(
    restated: Any, ap_warnings: Any, client_warnings: Any
) -> list:
    """Saved-order-first warnings: restated saved text, then any fresh
    re-validation findings, de-duplicated (D3)."""
    combined = list(restated)
    for warning in list(ap_warnings) + list(client_warnings):
        if warning not in combined:
            combined.append(warning)
    return combined


def _stat_path(flavor: str, ctx: sdk.Context, endpoint: str) -> str:
    if flavor == _UNIFI_OS:
        prefix = _SITE_PREFIX_OS
    else:
        prefix = _SITE_PREFIX_CLASSIC
    return (prefix % ctx.config["site"]) + "/stat/" + endpoint


def _self_path(flavor: str, ctx: sdk.Context) -> str:
    if flavor == _UNIFI_OS:
        prefix = _SITE_PREFIX_OS
    else:
        prefix = _SITE_PREFIX_CLASSIC
    return (prefix % ctx.config["site"]) + "/self"


# Fixed doctor text. Upstream role strings are never echoed (rule 8).
_ROLE_VIEW_ONLY = "account role: View Only (verified from the API)"
_ROLE_NOT_VIEW_ONLY = (
    "problem: the account is not View Only. In the UniFi console, open "
    "Admins & Users, select the Housesitter account, and set its Network "
    "role to View Only."
)
_ROLE_UNVERIFIED = (
    "account role: not verified from the API. In the UniFi console, open "
    "Admins & Users, select the Housesitter account, and confirm its "
    "Network role reads View Only."
)
# site_role values known to grant changes. Anything else that is not
# exactly "readonly" stays unverified rather than guessed at.
_WRITE_ROLES = frozenset({"admin", "owner", "super_admin", "superadmin"})


def _role_finding(session: Any, path: str) -> str:
    """One fixed line about the logged-in account's role on this site.

    Reads the site's ``self`` record and looks only at ``site_role`` and
    ``is_super``; every other field (name, email, ids) is ignored. Either
    positive sign of write access is a problem, whatever the other field
    holds: ``is_super: true``, or a known write role in ``site_role``.
    View Only needs ``site_role == "readonly"`` and ``is_super`` false,
    JSON ``null``, or absent. Any failure or other value is "not
    verified", never a failure of the whole check: the owner confirms in
    the console instead.
    """
    try:
        record = _read_self(session, path)
    except (sdk.CommandError, sdk.UpstreamError):
        return _ROLE_UNVERIFIED
    if len(record) != 1 or not isinstance(record[0], dict):
        return _ROLE_UNVERIFIED
    site_role = record[0].get("site_role")
    is_super = record[0].get("is_super")
    if is_super is True:
        return _ROLE_NOT_VIEW_ONLY
    if isinstance(site_role, str) and site_role in _WRITE_ROLES:
        return _ROLE_NOT_VIEW_ONLY
    if site_role == "readonly" and (is_super is None or is_super is False):
        return _ROLE_VIEW_ONLY
    return _ROLE_UNVERIFIED


def _login_path(flavor: str) -> str:
    if flavor == _UNIFI_OS:
        return _LOGIN_OS
    return _LOGIN_CLASSIC


def _logout_path(flavor: str) -> str:
    if flavor == _UNIFI_OS:
        return _LOGOUT_OS
    # U1: classic consoles accept POST /api/logout; older ones only
    # GET /logout. This run uses the POST form.
    return _LOGOUT_CLASSIC


def _connect(ctx: sdk.Context) -> tuple:
    """Detect the flavour, log in, and return (flavor, session, logout)."""
    password = ctx.secret(ctx.config["auth"]["password_secret"])
    username = ctx.config["auth"]["username"]
    session = ctx.http(
        ctx.config["base_url"],
        tls=ctx.config.get("tls"),
        timeout_s=ctx.config.get("request_timeout_s"),
    )
    wanted = ctx.config.get("flavor", "auto")
    try:
        if wanted == "auto":
            try:
                flavor = _detect_flavor(session)
            except sdk.NotAllowed:
                # The core HTTP client currently refuses the bare root
                # path, so GET / detection cannot run. Never fall back to
                # trying both login paths: that would send the password
                # twice and add a failed login to the controller's audit
                # log. The owner sets the flavour instead.
                raise sdk.CommandError(
                    "config_invalid",
                    "Automatic controller detection is not available yet; "
                    "set unifi_wifi.flavor to unifi_os or classic.",
                ) from None
        else:
            flavor = wanted
        response = session.post(
            _login_path(flavor),
            json={"username": username, "password": password},
        )
        if response.status == 200:
            return flavor, session, _logout_path(flavor)
        if response.status == 400:
            # U1: classic consoles answer bad credentials with 400
            # api.err.Invalid. Treated as an auth failure, never retried.
            raise sdk.CommandError(
                "upstream_auth", "The controller refused the login."
            )
        raise sdk.CommandError(
            "upstream_unexpected",
            "The controller answered in an unexpected way.",
        )
    except sdk.UpstreamError as exc:
        session.clear_auth()
        session.close()
        if exc.code == "upstream_tls":
            # The first request is where TLS fails. The core message is
            # fixed text (no upstream content); add what the owner can set.
            raise sdk.CommandError("upstream_tls", _TLS_HINT % exc.message) from None
        raise
    except Exception:
        session.clear_auth()
        session.close()
        raise


_TLS_HINT = (
    "TLS check failed (%s). Set unifi_wifi.tls.fingerprint_sha256 to pin "
    "the controller's certificate, or tls.ca_file (with "
    "tls.server_hostname for an IP address), or tls.insecure."
)


def _detect_flavor(session: Any) -> Any:
    """One GET / probe: 200 means unifi_os, 3xx means classic.

    Anything else is an upstream_unexpected error with fixed text;
    the controller's own message is never repeated.
    """
    try:
        response = session.get("/")
    except sdk.UpstreamError as exc:
        if exc.status is not None and 300 <= exc.status <= 399:
            return _CLASSIC
        if exc.code in ("upstream_tls", "timeout", "upstream_unreachable"):
            raise
        raise sdk.CommandError(
            "upstream_unexpected",
            "The controller answered in an unexpected way.",
        ) from None
    if response.status == 200:
        return _UNIFI_OS
    raise sdk.CommandError(
        "upstream_unexpected",
        "The controller answered in an unexpected way.",
    )


def _read_stat(session: Any, path: str) -> list:
    """GET one stat endpoint and return its ``data`` list.

    Non-200 statuses, a non-``ok`` envelope, or a non-list ``data``
    are all ``upstream_unexpected`` with fixed text. 401/403 and 3xx
    arrive as UpstreamError and propagate untouched.
    """
    response = session.get(path)
    if response.status != 200:
        raise sdk.CommandError(
            "upstream_unexpected",
            "The controller answered in an unexpected way.",
        )
    payload = response.json()
    if not isinstance(payload, dict):
        raise sdk.CommandError(
            "upstream_unexpected",
            "The controller answered in an unexpected way.",
        )
    meta = payload.get("meta")
    if not isinstance(meta, dict) or meta.get("rc") != "ok":
        raise sdk.CommandError(
            "upstream_unexpected",
            "The controller answered in an unexpected way.",
        )
    data = payload.get("data")
    if not isinstance(data, list):
        raise sdk.CommandError(
            "upstream_unexpected",
            "The controller answered in an unexpected way.",
        )
    return data


class _NotStrictJson(ValueError):
    """The self body is not strict JSON (NaN, Infinity, or an overflow)."""


def _reject_constant(_name: str) -> Any:
    raise _NotStrictJson("non-finite constant")


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise _NotStrictJson("non-finite number")
    return value


def _unique_members(pairs: list) -> dict:
    """An object hook that refuses a key given twice (ambiguous JSON)."""
    out: dict = {}
    for key, value in pairs:
        if key in out:
            raise _NotStrictJson("duplicate member")
        out[key] = value
    return out


def _read_self(session: Any, path: str) -> list:
    """GET the site ``self`` record as strict JSON and return its ``data``.

    Stricter than :func:`_read_stat`: the role line may say "verified",
    so a body that is not strict JSON anywhere (``NaN``, ``Infinity``,
    a number that overflows to infinity, a member name given twice in one
    object) is refused whole, never read around. Every failure is ``CommandError`` with fixed text.
    """
    response = session.get(path)
    unexpected = sdk.CommandError(
        "upstream_unexpected", "The controller answered in an unexpected way."
    )
    if response.status != 200:
        raise unexpected
    payload: Any = None
    try:
        payload = json.loads(
            response.body.decode("utf-8"),
            parse_constant=_reject_constant,
            parse_float=_finite_float,
            object_pairs_hook=_unique_members,
        )
    except (UnicodeDecodeError, ValueError, RecursionError):
        payload = None
    if not isinstance(payload, dict):
        raise unexpected
    meta = payload.get("meta")
    if not isinstance(meta, dict) or meta.get("rc") != "ok":
        raise unexpected
    data = payload.get("data")
    if not isinstance(data, list):
        raise unexpected
    return data


def _logout(session: Any, path: str, ctx: sdk.Context) -> None:
    """Attempt logout; a failure is logged and never replaces the result."""
    try:
        response = session.post(path)
        if response.status != 200:
            ctx.log.info("UniFi logout failed")
    except Exception:
        ctx.log.info("UniFi logout failed")
    finally:
        session.clear_auth()
        session.close()


def _parse_collected_at(value: Any) -> Any:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc)
