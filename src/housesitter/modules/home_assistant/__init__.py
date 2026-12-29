"""Home Assistant states and history (read-only).

Gathers current entity states from a Home Assistant instance and
hands them to Muse. It never changes anything upstream: every
allow-listed path is a read.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Mapping
from datetime import datetime, timezone

from housesitter import sdk
from housesitter.modules.home_assistant import history as history_helper
from housesitter.modules.home_assistant import states
from housesitter.modules.home_assistant import versions as versions_helper
from housesitter.modules.home_assistant.domains import parse_domains
from housesitter.modules.home_assistant.entity_ids import validate_entity_ids
from housesitter.modules.home_assistant.timestamps import normalise_timestamp

_PORT_PATTERN = (
    r"(6553[0-5]|655[0-2][0-9]|65[0-4][0-9]{2}|6[0-4][0-9]{3}|"
    r"[1-5][0-9]{4}|[1-9][0-9]{0,3})"
)
_BASE_URL_PATTERN = (
    r"https?://([^/\s?#@:\[]+|\[[^\]/\s?#@]+\])(:" + _PORT_PATTERN + r")?/?"
)

_HISTORY_PATH_PATTERN = (
    r"/api/history/period/[0-9]{4}-[0-9]{2}-[0-9]{2}T"
    r"[0-9]{2}:[0-9]{2}:[0-9]{2}Z"
)

_SECRET_NAME_PATTERN = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}"
_ENTITY_ID_RE = re.compile(r"[a-z][a-z0-9_]*\.[a-z0-9_]+")
_WS_RE = re.compile(r"\s+")
_COLLECTED_AT_RE = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})Z"
)
_WARNING_RE = re.compile(r"(invalid|repeated) state rows skipped: [1-9][0-9]*")
_HISTORY_WARNING_RE = re.compile(
    r"invalid history (rows|series) skipped: [1-9][0-9]*"
)

_MAX_SAVED_BYTES = 31 * 1024 * 1024
_REMOVED_CATEGORIES = ("Cc", "Cf", "Cs")

_SNAPSHOT_DESCRIPTION = (
    "Read current Home Assistant entity states and save a snapshot. "
    "Read-only. Takes up to a minute."
)
_HISTORY_DESCRIPTION = (
    "Read recorded Home Assistant states for named entities over a "
    "window and save them. Read-only. Takes up to a minute."
)
_VERSIONS_DESCRIPTION = (
    "Read installed Home Assistant and app versions and save them. "
    "Read-only. Takes up to a minute."
)
_GET_DESCRIPTION = (
    "Return a saved Home Assistant snapshot, history or versions "
    "result, or one page of its entity, sample or version list. "
    "Read-only. Uses the local store, no network."
)

_UNEXPECTED = "The Home Assistant response was not as expected."
_NOT_FOUND = "That saved result was not found."
_HTTP_WARNING = (
    "plain HTTP: the Home Assistant token and data cross the network "
    "unencrypted"
)

# Doctor's access check: HA needs ``agent_id`` before it looks up a
# backup, so this request can never download one. Only the status is
# read; the pattern below is this path regex-escaped (note the
# escaped hyphens).
_ACCESS_PROBE_PATH = "/api/backup/download/housesitter-access-check"
_ACCESS_PROBE_PATTERN = r"/api/backup/download/housesitter\-access\-check"
# Fixed doctor text. The probe body is never echoed (rule 8).
_ACCESS_ADMIN = (
    "problem: this token belongs to an administrator. In Home "
    "Assistant, turn Administrator off for the Housesitter user, or "
    "create a new token while signed in as that user."
)
_ACCESS_NOT_ADMIN = (
    "account access: not an administrator (verified from the API). "
    "This token can still control devices: Home Assistant has no "
    "read-only token. Housesitter only sends reads."
)
_ACCESS_UNVERIFIED = (
    "account access: not verified. Treat this token as able to "
    "control devices: Home Assistant users made in Settings can, "
    "even with Administrator off. Housesitter only sends reads."
)


def _snapshot_fields() -> tuple:
    f = sdk.Field
    return (
        f("data.summary", "object", nullable=False),
        f("data.summary.entities_total", "integer", nullable=False),
        f("data.entities", "array", nullable=False),
        f("data.entities[].entity_id", "string", nullable=False,
          identifier=True, untrusted=True, max_len=128),
        f("data.entities[].name", "string", untrusted=True, max_len=64),
        f("data.entities[].state", "string", untrusted=True, max_len=128),
        f("data.entities[].unit", "string", untrusted=True, max_len=32),
        f("data.entities[].device_class", "string", untrusted=True,
          max_len=64),
        f("data.entities[].state_class", "string", untrusted=True,
          max_len=64),
        f("data.entities[].last_changed", "string"),
        f("data.entities[].last_updated", "string"),
        f("source.ha_version", "string", untrusted=True, max_len=64),
        f("source.time_zone", "string", untrusted=True, max_len=64),
    )


def _versions_fields(with_summary: bool = True) -> tuple:
    f = sdk.Field
    summary = (
        (f("data.summary", "object", nullable=False),)
        if with_summary else ()
    )
    return summary + (
        f("data.summary.update_entities_not_listed", "integer",
          nullable=False),
        f("data.versions", "array", nullable=False),
        f("data.versions[].title", "string", nullable=False,
          untrusted=True, max_len=64),
        f("data.versions[].version", "string", untrusted=True, max_len=64),
        f("data.versions[].count", "integer", nullable=False),
        f("data.apple_signs", "array", nullable=False),
        f("data.apple_signs[]", "string", nullable=False),
    )


def _history_fields() -> tuple:
    f = sdk.Field
    return (
        f("data.summary", "object", nullable=False),
        f("data.summary.samples_total", "integer", nullable=False),
        f("data.samples", "array", nullable=False),
        f("data.samples[].entity_id", "string", nullable=False,
          identifier=True, untrusted=True, max_len=128),
        f("data.samples[].at", "string", nullable=False),
        f("data.samples[].state", "string", untrusted=True, max_len=128),
        f("data.start_time", "string", nullable=False),
        f("data.end_time", "string", nullable=False),
    )


def _get_fields() -> tuple:
    f = sdk.Field
    return _snapshot_fields() + (
        f("data.summary.samples_total", "integer", nullable=False),
        f("data.samples", "array", nullable=False),
        f("data.samples[].entity_id", "string", nullable=False,
          identifier=True, untrusted=True, max_len=128),
        f("data.samples[].at", "string", nullable=False),
        f("data.samples[].state", "string", untrusted=True, max_len=128),
        f("data.start_time", "string", nullable=False),
        f("data.end_time", "string", nullable=False),
    ) + _versions_fields(with_summary=False)


def _uses_plain_http(config: Mapping) -> bool:
    """True when the configured address is a plain-http URL."""
    base_url = config.get("base_url")
    return isinstance(base_url, str) and base_url.startswith("http://")


def _prepare(ctx: sdk.Context) -> tuple:
    """Shared refusals, in order, before any request."""
    tls = ctx.config.get("tls")
    if isinstance(tls, Mapping) and tls.get("insecure") is True:
        raise sdk.CommandError(
            "config_invalid", "TLS verification must not be disabled."
        )
    if _uses_plain_http(ctx.config):
        if ctx.config.get("allow_http", False) is not True:
            raise sdk.CommandError(
                "config_invalid",
                "Plain HTTP is off. Use an HTTPS address, or set "
                "allow_http to true to accept the risk.",
            )
        if isinstance(tls, Mapping) and any(
            tls.get(key) is not None
            for key in (
                "ca_file",
                "server_hostname",
                "fingerprint_sha256",
            )
        ):
            raise sdk.CommandError(
                "config_invalid", "TLS settings need an HTTPS address."
            )
    domains = parse_domains(ctx.config.get("domains"))
    if domains is None:
        raise sdk.CommandError(
            "config_invalid", "The domains setting is not valid."
        )
    token = ctx.secret(ctx.config["token_secret"])
    if (
        not isinstance(token, str)
        or not token
        or any(ord(char) < 0x21 or ord(char) > 0x7E for char in token)
    ):
        raise sdk.CommandError(
            "secret_unreadable", "The configured token is not usable."
        )
    return token, domains


def _open(ctx: sdk.Context) -> object:
    return ctx.http(
        ctx.config["base_url"],
        tls=ctx.config.get("tls"),
        timeout_s=ctx.config.get("request_timeout_s"),
    )


def _close(session: object) -> None:
    try:
        session.clear_auth()
    finally:
        session.close()


def _fetch(session: object, path: str, token: str, root_type: type) -> object:
    response = session.get(
        path, headers={"Authorization": "Bearer " + token}
    )
    if response.status != 200:
        raise sdk.CommandError("upstream_unexpected", _UNEXPECTED)
    body = response.json()
    if type(body) is not root_type:
        raise sdk.CommandError("upstream_unexpected", _UNEXPECTED)
    return body


def _access_finding(session: object, token: str) -> str:
    """One fixed line about whether the token belongs to an administrator.

    Looks only at the probe status, never the body: 400 means an
    administrator answered (HA wants the missing ``agent_id``), 401
    means a non-administrator was refused. ``/api/config`` already
    accepted the token, so 401 here is an access finding, not an auth
    failure. Any other outcome leaves access unverified without
    failing the check. Only transport failures are caught: a
    programming error such as ``NotAllowed`` propagates.
    """
    try:
        response = session.get(
            _ACCESS_PROBE_PATH,
            headers={"Authorization": "Bearer " + token},
        )
    except sdk.UpstreamError as exc:
        if exc.code == "upstream_auth" and exc.status == 401:
            return _ACCESS_NOT_ADMIN
        return _ACCESS_UNVERIFIED
    if response.status == 400:
        return _ACCESS_ADMIN
    return _ACCESS_UNVERIFIED


def _cleaned(value: str) -> str:
    """Core text cleaning without the cap: collapse, drop Cc/Cf/Cs, strip."""
    collapsed = _WS_RE.sub(" ", value)
    kept = "".join(
        char
        for char in collapsed
        if unicodedata.category(char) not in _REMOVED_CATEGORIES
    )
    return _WS_RE.sub(" ", kept).strip()


def _saved_text_ok(value: object, cap: int) -> bool:
    """True when core cleaning at ``cap`` leaves ``value`` unchanged."""
    if not isinstance(value, str) or not value or len(value) > cap:
        return False
    return _cleaned(value) == value


def _label_has_token(label: object, token: str) -> bool:
    """True when the label holds the token as given or once cleaned.

    The runner cleans the label before echoing and saving it, so a
    token split by a zero-width or control character must be caught
    here too.
    """
    if not isinstance(label, str):
        return False
    return token in label or token in _cleaned(label)


def _saved_text(value: object, cap: int) -> str | None:
    """Saved optional text field: missing/None, or clean text, else damage."""
    if value is None:
        return None
    if not _saved_text_ok(value, cap):
        raise ValueError("damaged")
    return value


def _saved_timestamp(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or normalise_timestamp(value) != value:
        raise ValueError("damaged")
    return value


def _parse_collected_at(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("damaged")
    match = _COLLECTED_AT_RE.fullmatch(value)
    if match is None:
        raise ValueError("damaged")
    year, month, day, hour, minute, second = (
        int(part) for part in match.groups()
    )
    return datetime(
        year, month, day, hour, minute, second, tzinfo=timezone.utc
    )


def _revalidate(saved: object) -> tuple:
    """Strictly revalidate a saved snapshot.

    Returns ``(entities, source, label, collected_at, warnings)`` with
    fresh records holding exactly the declared keys. Any problem
    raises ``ValueError`` and the caller fails the whole ``get``.
    """
    if not isinstance(saved, dict):
        raise ValueError("damaged")
    data = saved.get("data")
    if not isinstance(data, dict):
        raise ValueError("damaged")
    if not isinstance(data.get("entities"), list):
        raise ValueError("damaged")
    if not isinstance(data.get("summary"), dict):
        raise ValueError("damaged")
    entities: list[dict] = []
    seen: set[str] = set()
    for entity in data["entities"]:
        if not isinstance(entity, dict):
            raise ValueError("damaged")
        entity_id = entity.get("entity_id")
        if (
            not isinstance(entity_id, str)
            or len(entity_id) > 128
            or _ENTITY_ID_RE.fullmatch(entity_id) is None
            or entity_id in seen
        ):
            raise ValueError("damaged")
        seen.add(entity_id)
        entities.append(
            {
                "entity_id": entity_id,
                "name": _saved_text(entity.get("name"), 64),
                "state": _saved_text(entity.get("state"), 128),
                "unit": _saved_text(entity.get("unit"), 32),
                "device_class": _saved_text(entity.get("device_class"), 64),
                "state_class": _saved_text(entity.get("state_class"), 64),
                "last_changed": _saved_timestamp(entity.get("last_changed")),
                "last_updated": _saved_timestamp(entity.get("last_updated")),
            }
        )
    source_saved = saved.get("source")
    if not isinstance(source_saved, dict):
        raise ValueError("damaged")
    source = {
        "ha_version": _saved_text(source_saved.get("ha_version"), 64),
        "time_zone": _saved_text(source_saved.get("time_zone"), 64),
    }
    collected_at = _parse_collected_at(saved.get("collected_at"))
    label = saved.get("label")
    if label is not None and (not isinstance(label, str) or len(label) > 200):
        raise ValueError("damaged")
    warnings = _filtered_warnings(saved, _WARNING_RE)
    return entities, source, label, collected_at, warnings


def _filtered_warnings(saved: dict, pattern: re.Pattern) -> list:
    warnings: list[str] = []
    seen: set[str] = set()
    saved_warnings = saved.get("warnings")
    if isinstance(saved_warnings, list):
        for warning in saved_warnings:
            if (
                isinstance(warning, str)
                and warning not in seen
                and (
                    warning == _HTTP_WARNING
                    or pattern.fullmatch(warning) is not None
                )
            ):
                seen.add(warning)
                warnings.append(warning)
    return warnings


def _revalidate_versions(saved: object) -> tuple:
    """Strictly revalidate a saved versions result.

    Returns ``(data, label, collected_at, warnings)``. Any problem
    raises ``ValueError`` and the caller fails the whole ``get``.
    """
    if not isinstance(saved, dict):
        raise ValueError("damaged")
    if not isinstance(saved.get("source"), dict):
        raise ValueError("damaged")
    data = versions_helper.validate_saved_data(saved.get("data"))
    collected_at = _parse_collected_at(saved.get("collected_at"))
    label = saved.get("label")
    if label is not None and (not isinstance(label, str) or len(label) > 200):
        raise ValueError("damaged")
    return data, label, collected_at, _filtered_warnings(saved, _WARNING_RE)


def _revalidate_history(saved: object) -> tuple:
    """Strictly revalidate a saved history result.

    Returns ``(samples, start_time, end_time, label, collected_at,
    warnings)`` with fresh samples holding exactly the declared
    keys. Any problem raises ``ValueError`` and the caller fails
    the whole ``get``.
    """
    if not isinstance(saved, dict):
        raise ValueError("damaged")
    data = saved.get("data")
    if not isinstance(data, dict):
        raise ValueError("damaged")
    if not isinstance(data.get("samples"), list):
        raise ValueError("damaged")
    if not isinstance(data.get("summary"), dict):
        raise ValueError("damaged")
    start_dt = _parse_collected_at(data.get("start_time"))
    end_dt = _parse_collected_at(data.get("end_time"))
    if not start_dt < end_dt:
        raise ValueError("damaged")
    if not isinstance(saved.get("source"), dict):
        raise ValueError("damaged")
    samples: list[dict] = []
    for sample in data["samples"]:
        if not isinstance(sample, dict):
            raise ValueError("damaged")
        entity_id = sample.get("entity_id")
        if (
            not isinstance(entity_id, str)
            or len(entity_id) > 128
            or _ENTITY_ID_RE.fullmatch(entity_id) is None
        ):
            raise ValueError("damaged")
        at = sample.get("at")
        if not isinstance(at, str) or normalise_timestamp(at) != at:
            raise ValueError("damaged")
        samples.append(
            {
                "entity_id": entity_id,
                "at": at,
                "state": _saved_text(sample.get("state"), 128),
            }
        )
    collected_at = _parse_collected_at(saved.get("collected_at"))
    label = saved.get("label")
    if label is not None and (not isinstance(label, str) or len(label) > 200):
        raise ValueError("damaged")
    warnings = _filtered_warnings(saved, _HISTORY_WARNING_RE)
    return (
        samples,
        data["start_time"],
        data["end_time"],
        label,
        collected_at,
        warnings,
    )


class HomeAssistant(sdk.Module):
    """Home Assistant current states, read-only."""

    id = "home_assistant"
    title = "Home Assistant states and history"
    version = "0.1.0"
    config = {
        "base_url": sdk.Setting(
            type="string", required=True, pattern=_BASE_URL_PATTERN
        ),
        # A secret file name, never the token itself: the length cap keeps
        # a pasted long-lived token from fitting (core errors echo names).
        "token_secret": sdk.Setting(
            type="string", required=True, pattern=_SECRET_NAME_PATTERN
        ),
        "allow_http": sdk.Setting(type="boolean", default=False),
        "tls": sdk.TLS_SETTING,
        "request_timeout_s": sdk.Setting(
            type="number", default=15, minimum=1, maximum=60
        ),
        "domains": sdk.Setting(
            type="string", default="sensor,binary_sensor"
        ),
    }
    http_allow = (
        sdk.Allow("GET", r"/api/config"),
        # doctor only: the access-check probe. Query refused.
        sdk.Allow("GET", _ACCESS_PROBE_PATTERN),
        sdk.Allow("GET", r"/api/states"),
        sdk.Allow("GET", _HISTORY_PATH_PATTERN, allow_query=True),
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
            timeout_ms=60_000,
            fields=_snapshot_fields(),
            collects=True,
        ),
        sdk.Command(
            name="history",
            handler="history",
            description=_HISTORY_DESCRIPTION,
            required={
                "entity_ids": sdk.Param(
                    "array", "Entity ids to read history for."
                ),
                "hours": sdk.Param(
                    "integer",
                    "Window length in hours, from 1 through 168.",
                    minimum=1,
                    maximum=168,
                ),
            },
            optional={
                "end_time": sdk.Param(
                    "string",
                    "Window end as YYYY-MM-DDTHH:MM:SSZ in UTC. "
                    "Defaults to now.",
                ),
                "label": sdk.Param(
                    "string", "Note about this reading.", max_len=200
                ),
            },
            timeout_ms=60_000,
            fields=_history_fields(),
            collects=True,
        ),
        sdk.Command(
            name="versions",
            handler="versions",
            description=_VERSIONS_DESCRIPTION,
            timeout_ms=60_000,
            fields=_versions_fields(),
            collects=True,
        ),
        sdk.Command(
            name="get",
            handler="get",
            description=_GET_DESCRIPTION,
            required={
                "id": sdk.Param(
                    "string",
                    "Saved snapshot, history or versions id to load.",
                ),
            },
            optional={
                "section": sdk.Param(
                    "string",
                    "List to page: entities for a snapshot, samples "
                    "for a history, versions for a versions result.",
                    enum=("entities", "samples", "versions"),
                ),
                "offset": sdk.Param(
                    "integer", "Items to skip.", default=0, minimum=0
                ),
            },
            timeout_ms=10_000,
            fields=_get_fields(),
            collects=False,
        ),
    )

    def check(self, ctx: sdk.Context) -> list:
        """Read-only doctor check: the token is accepted, then probe access."""
        token, _domains = _prepare(ctx)
        session = _open(ctx)
        try:
            _fetch(session, "/api/config", token, dict)
            # The token travels only in the Authorization header: drop
            # any cookie the first response set before the probe.
            session.clear_auth()
            access = _access_finding(session, token)
        finally:
            _close(session)
        lines = [
            "Home Assistant answered and accepted the token",
            access,
        ]
        if _uses_plain_http(ctx.config):
            lines.append(_HTTP_WARNING)
        return lines

    def snapshot(self, ctx: sdk.Context, params: dict) -> sdk.Result:
        """Read config and states, shape them, and save the snapshot."""
        token, domains = _prepare(ctx)
        label = params.get("label")
        if _label_has_token(label, token):
            raise sdk.CommandError(
                "bad_params", "The label must not contain the token."
            )
        session = _open(ctx)
        try:
            config_body = _fetch(session, "/api/config", token, dict)
            # The token travels only in the Authorization header: drop
            # any cookie the first response set before the second read.
            session.clear_auth()
            states_body = _fetch(session, "/api/states", token, list)
        finally:
            _close(session)
        source = states.normalise_source(config_body, token)
        shaped = states.normalise_states(states_body, domains, token)
        if source is None or shaped is None:
            raise sdk.CommandError("upstream_unexpected", _UNEXPECTED)
        entities = shaped["entities"]
        data = {
            "entities": entities,
            "summary": {"entities_total": len(entities)},
        }
        encoded = json.dumps(
            [data, source], ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        if len(encoded) > _MAX_SAVED_BYTES:
            raise sdk.CommandError("upstream_unexpected", _UNEXPECTED)
        warnings: list[str] = []
        if _uses_plain_http(ctx.config):
            warnings.append(_HTTP_WARNING)
        if shaped["invalid_rows"] > 0:
            warnings.append(
                f"invalid state rows skipped: {shaped['invalid_rows']}"
            )
        if shaped["duplicate_rows"] > 0:
            warnings.append(
                f"repeated state rows skipped: {shaped['duplicate_rows']}"
            )
        return sdk.Result(
            data=data,
            source=source,
            paging=sdk.Paging(command="get", lists=("entities",)),
            warnings=warnings,
            label=label,
            save="snapshot",
        )

    def history(self, ctx: sdk.Context, params: dict) -> sdk.Result:
        """Read bounded recorded history for named entities and save it."""
        token, domains = _prepare(ctx)
        label = params.get("label")
        if _label_has_token(label, token):
            raise sdk.CommandError(
                "bad_params", "The label must not contain the token."
            )
        raw_ids = params.get("entity_ids")
        ids_value = list(raw_ids) if isinstance(raw_ids, tuple) else raw_ids
        ids = validate_entity_ids(ids_value, domains)
        if ids is None:
            raise sdk.CommandError(
                "bad_params", "The entity_ids parameter is not valid."
            )
        if any(token in entity_id for entity_id in ids):
            raise sdk.CommandError(
                "bad_params", "The entity_ids parameter is not valid."
            )
        window = history_helper.history_request(
            ids, params["hours"], params.get("end_time"), ctx.now()
        )
        if window is None:
            raise sdk.CommandError(
                "bad_params", "The history window is not valid."
            )
        session = _open(ctx)
        try:
            body = _fetch(session, window["path"], token, list)
        finally:
            _close(session)
        shaped = history_helper.normalise_history(body, ids, token)
        if shaped is None:
            raise sdk.CommandError("upstream_unexpected", _UNEXPECTED)
        samples = shaped["samples"]
        data = {
            "samples": samples,
            "summary": {"samples_total": len(samples)},
            "start_time": window["start_time"],
            "end_time": window["end_time"],
        }
        encoded = json.dumps(
            [data, {}], ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        if len(encoded) > _MAX_SAVED_BYTES:
            raise sdk.CommandError("upstream_unexpected", _UNEXPECTED)
        warnings: list[str] = []
        if _uses_plain_http(ctx.config):
            warnings.append(_HTTP_WARNING)
        if shaped["invalid_rows"] > 0:
            warnings.append(
                f"invalid history rows skipped: {shaped['invalid_rows']}"
            )
        if shaped["invalid_series"] > 0:
            warnings.append(
                f"invalid history series skipped: {shaped['invalid_series']}"
            )
        return sdk.Result(
            data=data,
            source={},
            paging=sdk.Paging(command="get", lists=("samples",)),
            warnings=warnings,
            label=label,
            save="history",
        )

    def versions(self, ctx: sdk.Context, params: dict) -> sdk.Result:
        """Read config and states, shape versions, and save them."""
        token, _domains = _prepare(ctx)
        session = _open(ctx)
        try:
            config_body = _fetch(session, "/api/config", token, dict)
            session.clear_auth()
            states_body = _fetch(session, "/api/states", token, list)
        finally:
            _close(session)
        shaped = versions_helper.build_versions(
            config_body, states_body, token
        )
        if shaped is None:
            raise sdk.CommandError("upstream_unexpected", _UNEXPECTED)
        data = {
            "versions": shaped["versions"],
            "apple_signs": shaped["apple_signs"],
            "summary": {
                "update_entities_not_listed":
                    shaped["update_entities_not_listed"]
            },
        }
        encoded = json.dumps(
            [data, {}], ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        if len(encoded) > _MAX_SAVED_BYTES:
            raise sdk.CommandError("upstream_unexpected", _UNEXPECTED)
        warnings: list[str] = []
        if _uses_plain_http(ctx.config):
            warnings.append(_HTTP_WARNING)
        if shaped["invalid_rows"] > 0:
            warnings.append(
                f"invalid state rows skipped: {shaped['invalid_rows']}"
            )
        if shaped["duplicate_rows"] > 0:
            warnings.append(
                f"repeated state rows skipped: {shaped['duplicate_rows']}"
            )
        return sdk.Result(
            data=data,
            source={},
            paging=sdk.Paging(command="get", lists=("versions",)),
            warnings=warnings,
            save="versions",
        )

    def get(self, ctx: sdk.Context, params: dict) -> sdk.Result:
        """Load a saved snapshot, history or versions result."""
        section = params.get("section")
        offset = params.get("offset", 0)
        if section is None and offset and offset > 0:
            raise sdk.CommandError(
                "bad_params",
                "An offset without a section has no list to skip.",
            )
        saved_id = params.get("id")
        if isinstance(saved_id, str) and saved_id.startswith("snapshot_"):
            kind = "snapshot"
            list_name = "entities"
        elif isinstance(saved_id, str) and saved_id.startswith("history_"):
            kind = "history"
            list_name = "samples"
        elif isinstance(saved_id, str) and saved_id.startswith("versions_"):
            kind = "versions"
            list_name = "versions"
        else:
            raise sdk.CommandError("not_found", _NOT_FOUND)
        try:
            saved = ctx.store.load(saved_id)
        except Exception:
            raise sdk.CommandError("not_found", _NOT_FOUND) from None
        if kind == "history":
            try:
                (
                    samples,
                    start_time,
                    end_time,
                    label,
                    collected_at,
                    warnings,
                ) = _revalidate_history(saved)
            except Exception:
                raise sdk.CommandError("not_found", _NOT_FOUND) from None
            if section is not None and section != list_name:
                raise sdk.CommandError(
                    "bad_params",
                    "That section is not available for a history.",
                )
            if section is None:
                data = {
                    "samples": samples,
                    "summary": {"samples_total": len(samples)},
                    "start_time": start_time,
                    "end_time": end_time,
                }
                paging = sdk.Paging(
                    command="get",
                    lists=("samples",),
                    params={"id": saved_id},
                )
            else:
                data = {"samples": samples[offset:]}
                paging = sdk.Paging(
                    command="get",
                    lists=("samples",),
                    params={"id": saved_id},
                    start={"samples": offset},
                )
            return sdk.Result(
                data=data,
                source={},
                paging=paging,
                warnings=warnings,
                label=label,
                collected_at=collected_at,
            )
        if kind == "versions":
            try:
                data, label, collected_at, warnings = _revalidate_versions(
                    saved
                )
            except Exception:
                raise sdk.CommandError("not_found", _NOT_FOUND) from None
            if section is not None and section != list_name:
                raise sdk.CommandError(
                    "bad_params",
                    "That section is not available for a versions result.",
                )
            if section is None:
                paging = sdk.Paging(
                    command="get",
                    lists=("versions",),
                    params={"id": saved_id},
                )
            else:
                data = {"versions": data["versions"][offset:]}
                paging = sdk.Paging(
                    command="get",
                    lists=("versions",),
                    params={"id": saved_id},
                    start={"versions": offset},
                )
            return sdk.Result(
                data=data,
                source={},
                paging=paging,
                warnings=warnings,
                label=label,
                collected_at=collected_at,
            )
        try:
            entities, source, label, collected_at, warnings = _revalidate(
                saved
            )
        except Exception:
            raise sdk.CommandError("not_found", _NOT_FOUND) from None
        if section is not None and section != list_name:
            raise sdk.CommandError(
                "bad_params",
                "That section is not available for a snapshot.",
            )
        if section is None:
            data = {
                "entities": entities,
                "summary": {"entities_total": len(entities)},
            }
            paging = sdk.Paging(
                command="get",
                lists=("entities",),
                params={"id": saved_id},
            )
        else:
            data = {"entities": entities[offset:]}
            paging = sdk.Paging(
                command="get",
                lists=("entities",),
                params={"id": saved_id},
                start={"entities": offset},
            )
        return sdk.Result(
            data=data,
            source=source,
            paging=paging,
            warnings=warnings,
            label=label,
            collected_at=collected_at,
        )
