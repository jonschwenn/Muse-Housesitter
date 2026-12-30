"""Security watch: known flaws in saved Home Assistant and UniFi versions.

Reads public feeds, compares them with versions saved by the
``home_assistant`` and ``unifi_wifi`` modules, and saves the result.
It never contacts a system in the house and never changes anything.
"""

from __future__ import annotations

import copy
from datetime import timedelta

from housesitter import sdk
from housesitter.modules.security_watch import engine, sources
from housesitter.modules.security_watch.products import community_watch
from housesitter.modules.security_watch.saved import (
    fmt,
    parse_stamp,
    validate_saved,
    validate_state,
)

_STATE_REASON = (
    "The state file cannot be used; move it aside to start again."
)
_NOT_FOUND = "That saved check was not found."
_NOT_TRACKED = "That item isn't tracked."
_ACK_PARAMS = "Those acknowledgement details are not valid."

_CHECK_DESCRIPTION = (
    "Read due public security feeds, compare them with the saved "
    "Home Assistant and UniFi versions, and save the result. "
    "Read-only. Takes up to 120 seconds."
)
_GET_DESCRIPTION = (
    "Return a saved security check result, or one page of its items. "
    "Read-only. Uses the local store, no network."
)
_ACK_DESCRIPTION = (
    "Record locally that Muse dealt with a tracked security item. "
    "Read-only for the house: it changes only this module's own notes. "
    "No network and no saved result."
)


def _check_fields() -> tuple:
    f = sdk.Field
    return (
        f("data.wake[]", "string", nullable=False,
          untrusted=True, max_len=200),
        f("data.items", "array", nullable=False),
        f("data.items[].id", "string", nullable=False,
          untrusted=True, max_len=200),
        f("data.items[].product", "string", nullable=False),
        f("data.items[].title", "string", nullable=False,
          untrusted=True, max_len=160),
        f("data.items[].url", "string", untrusted=True, max_len=300),
        f("data.items[].published_at", "string"),
        f("data.items[].installed_version", "string",
          untrusted=True, max_len=64),
        f("data.items[].fixed_version", "string",
          untrusted=True, max_len=64),
        f("data.items[].fixed_source", "string"),
        f("data.items[].relation", "string", nullable=False),
        f("data.items[].needs_reading", "boolean", nullable=False),
        f("data.items[].severity", "string"),
        f("data.items[].known_exploited", "boolean"),
        f("data.items[].cves[]", "string", nullable=False),
        f("data.items[].cve_count", "integer", nullable=False),
        f("data.items[].status", "string", nullable=False),
        f("data.problems", "array", nullable=False),
        f("data.problems[].id", "string", nullable=False),
        f("data.problems[].code", "string", nullable=False),
        f("data.problems[].subject", "string", nullable=False),
        f("data.problems[].since", "string", nullable=False),
        f("data.sources", "array", nullable=False),
        f("data.sources[].name", "string", nullable=False),
        f("data.sources[].result", "string", nullable=False),
        f("data.sources[].error_code", "string"),
        f("data.sources[].last_success_at", "string"),
        f("data.sources[].failures_in_a_row", "integer", nullable=False),
        f("data.sources[].records_skipped", "integer", nullable=False),
        f("data.installed", "array", nullable=False),
        f("data.installed[].product", "string", nullable=False),
        f("data.installed[].model", "string",
          untrusted=True, max_len=64),
        f("data.installed[].version", "string",
          untrusted=True, max_len=64),
        f("data.installed[].read_at", "string", nullable=False),
        f("data.not_watched[]", "string", nullable=False),
        f("data.unmatched[]", "string", nullable=False,
          untrusted=True, max_len=64),
        f("data.exploited_only[]", "string", nullable=False),
    )


def _ack_fields() -> tuple:
    f = sdk.Field
    return (
        f("data.id", "string", nullable=False,
          untrusted=True, max_len=200),
        f("data.outcome", "string", nullable=False),
        f("data.relation", "string", nullable=False),
        f("data.acked_at", "string", nullable=False),
    )


def _state_error() -> sdk.CommandError:
    return sdk.CommandError("config_invalid", _STATE_REASON)


def _validate_doc(doc) -> None:
    try:
        validate_state(doc)
    except Exception:
        raise _state_error() from None


def _is_first_run(doc) -> bool:
    return doc is None or doc == {}


class SecurityWatch(sdk.Module):
    """Watch saved versions against published security flaws."""

    id = "security_watch"
    title = "Security watch"
    version = "0.1.0"
    reads_installed = True
    config = {
        "stale_after_hours": sdk.Setting(
            type="integer", default=48, minimum=24, maximum=336
        ),
        "also_watch": sdk.Setting(
            type="object",
            default={},
            properties={
                "apple": sdk.Setting(type="boolean", default=True),
                "nabu_casa": sdk.Setting(type="boolean", default=True),
                "ring": sdk.Setting(type="boolean", default=True),
                "esphome": sdk.Setting(type="boolean", default=False),
                "zwave_js": sdk.Setting(type="boolean", default=False),
            },
        ),
    }
    http_allow = (
        sdk.Allow(
            "GET", r"/atom\.xml", host="www.home-assistant.io"
        ),
        sdk.Allow(
            "GET",
            r"/repos/home-assistant/core/security\-advisories",
            allow_query=True,
            host="api.github.com",
        ),
        sdk.Allow(
            "GET",
            r"/sites/default/files/feeds/"
            r"known_exploited_vulnerabilities\.json",
            host="www.cisa.gov",
        ),
        sdk.Allow(
            "GET",
            r"/rest/json/cves/2\.0",
            allow_query=True,
            host="services.nvd.nist.gov",
        ),
        sdk.Allow(
            "GET",
            r"/api/cve/CVE-[0-9]{4}-[0-9]{4,}",
            host="cveawg.mitre.org",
        ),
        sdk.Allow(
            "GET",
            r"/stable\.json",
            host="version.home-assistant.io",
        ),
        sdk.Allow(
            "GET",
            r"/repos/esphome/esphome/security\-advisories",
            allow_query=True,
            host="api.github.com",
        ),
        sdk.Allow(
            "GET",
            r"/repos/esphome/esphome/releases",
            allow_query=True,
            host="api.github.com",
        ),
        sdk.Allow(
            "GET",
            r"/repos/zwave\-js/zwave\-js/security\-advisories",
            allow_query=True,
            host="api.github.com",
        ),
        sdk.Allow(
            "GET",
            r"/repos/zwave\-js/zwave\-js/releases",
            allow_query=True,
            host="api.github.com",
        ),
        sdk.Allow(
            "GET",
            r"/repos/zwave\-js/zwave\-js\-ui/security\-advisories",
            allow_query=True,
            host="api.github.com",
        ),
        sdk.Allow(
            "GET",
            r"/repos/zwave\-js/zwave\-js\-ui/releases",
            allow_query=True,
            host="api.github.com",
        ),
    )
    commands = (
        sdk.Command(
            name="check",
            handler="run_check",
            description=_CHECK_DESCRIPTION,
            timeout_ms=120_000,
            fields=_check_fields(),
            collects=True,
        ),
        sdk.Command(
            name="get",
            handler="get",
            description=_GET_DESCRIPTION,
            required={
                "id": sdk.Param(
                    "string", "Saved security check id to load."
                ),
            },
            optional={
                "section": sdk.Param(
                    "string",
                    "List to page: items.",
                    enum=("items",),
                ),
                "offset": sdk.Param(
                    "integer", "Items to skip.", default=0, minimum=0
                ),
            },
            timeout_ms=10_000,
            fields=_check_fields(),
            collects=False,
        ),
        sdk.Command(
            name="ack",
            handler="ack_item",
            description=_ACK_DESCRIPTION,
            required={
                "id": sdk.Param(
                    "string",
                    "Tracked item id to acknowledge.",
                    max_len=200,
                ),
                "outcome": sdk.Param(
                    "string",
                    "What Muse did with the item.",
                    enum=("told_owner", "no_action"),
                ),
            },
            optional={
                "fixed_version": sdk.Param(
                    "string",
                    "Fixed version read from a blog post. "
                    "Only accepted for a blog post.",
                    max_len=32,
                ),
            },
            timeout_ms=10_000,
            fields=_ack_fields(),
            collects=False,
        ),
    )

    def check(self, ctx: sdk.Context) -> list:
        """Doctor check: report an overdue or missing security check."""
        try:
            doc = ctx.state.load()
        except sdk.CommandError as exc:
            if exc.code == "config_invalid":
                raise _state_error() from None
            raise
        except Exception as exc:
            code = getattr(exc, "code", None)
            if code == "config_invalid":
                raise _state_error() from None
            raise
        if _is_first_run(doc):
            lines = []
            if not _either_enabled(ctx):
                lines.append(
                    "problem: neither home_assistant nor unifi_wifi is "
                    "enabled, so no versions are compared"
                )
            lines.append("problem: no security check has run yet")
            return lines
        _validate_doc(doc)
        lines = []
        if not _either_enabled(ctx):
            lines.append(
                "problem: neither home_assistant nor unifi_wifi is "
                "enabled, so no versions are compared"
            )
        last = parse_stamp(doc["last_check_at"])
        now = ctx.now()
        age = now - last
        if age < -timedelta(hours=2) or age > timedelta(hours=2):
            lines.append(
                "problem: the last security check was more than "
                "2 hours ago"
            )
        else:
            lines.append(
                "The last security check was within the last 2 hours"
            )
        return lines

    def run_check(self, ctx: sdk.Context, params: dict) -> sdk.Result:
        """Read due feeds, compare saved versions, save and return."""
        del params
        now = ctx.now()
        stale_after = ctx.config.get("stale_after_hours", 48)
        also_watch = ctx.config.get("also_watch", {})
        try:
            doc = ctx.state.load()
        except sdk.CommandError as exc:
            if exc.code == "config_invalid":
                raise _state_error() from None
            raise
        except Exception as exc:
            if getattr(exc, "code", None) == "config_invalid":
                raise _state_error() from None
            raise
        first_run = _is_first_run(doc)
        if not first_run:
            _validate_doc(doc)
        initial_saved = None if first_run else doc["saved"]
        installed = ctx.installed()
        enabled = {
            record.module_id
            for record in installed
            if record.module_id in ("home_assistant", "unifi_wifi")
        }

        def get(host, target, headers):
            with ctx.http("https://" + host, timeout_s=15) as session:
                return session.get(target, headers=headers)

        def time_left():
            return ctx.deadline

        previous_memory = {} if first_run else doc["memory"]
        watched = community_watch(installed, also_watch, previous_memory)
        try:
            collected = sources.collect(
                initial_saved, enabled, get, time_left, now, watched
            )
        except sdk.CommandError:
            raise
        except Exception:
            if first_run:
                raise
            raise _state_error() from None
        evaluation = None
        with ctx.state.edit() as current:
            now_first = _is_first_run(current)
            if not now_first:
                _validate_doc(current)
            current_memory = {} if now_first else current["memory"]
            facts = copy.deepcopy(collected.saved["facts"])
            facts["failing"] = list(collected.failing)
            try:
                evaluation = engine.evaluate(
                    facts,
                    current_memory,
                    installed,
                    stale_after,
                    now,
                    also_watch,
                )
            except sdk.CommandError:
                raise
            except Exception:
                if now_first:
                    raise
                raise _state_error() from None
            new_doc = {
                "version": 1,
                "last_check_at": fmt(now),
                "saved": copy.deepcopy(collected.saved),
                "memory": copy.deepcopy(evaluation.memory),
            }
            current.clear()
            current.update(new_doc)
        warnings = []
        if any(row["result"] == "failed" for row in collected.rows):
            warnings.append("A security feed could not be read.")
        if any(row["records_skipped"] > 0 for row in collected.rows):
            warnings.append(
                "Some feed records were unreadable and were skipped."
            )
        data = {
            "wake": list(evaluation.wake),
            "items": evaluation.items,
            "problems": evaluation.problems,
            "sources": collected.rows,
            "installed": evaluation.installed,
            "not_watched": list(evaluation.not_watched),
            "unmatched": list(evaluation.unmatched),
            "exploited_only": list(evaluation.exploited_only),
        }
        return sdk.Result(
            data=data,
            source={},
            paging=sdk.Paging(command="get", lists=("items",)),
            warnings=warnings,
            save="check",
        )

    def get(self, ctx: sdk.Context, params: dict) -> sdk.Result:
        """Load a saved check result, whole or one page of items."""
        section = params.get("section")
        offset = params.get("offset", 0)
        if section is None and offset:
            raise sdk.CommandError(
                "bad_params",
                "An offset without a section has no list to skip.",
            )
        saved_id = params.get("id")
        if not isinstance(saved_id, str) or not saved_id.startswith(
            "check_"
        ):
            raise sdk.CommandError("not_found", _NOT_FOUND)
        try:
            saved = ctx.store.load(saved_id)
        except Exception:
            raise sdk.CommandError("not_found", _NOT_FOUND) from None
        try:
            data, label, collected_at, warnings = validate_saved(saved)
        except Exception:
            raise sdk.CommandError("not_found", _NOT_FOUND) from None
        if section is None:
            paging = sdk.Paging(
                command="get",
                lists=("items",),
                params={"id": saved_id},
            )
            out_data = data
        else:
            out_data = {"items": data["items"][offset:]}
            paging = sdk.Paging(
                command="get",
                lists=("items",),
                params={"id": saved_id},
                start={"items": offset},
            )
        return sdk.Result(
            data=out_data,
            source={},
            paging=paging,
            warnings=warnings,
            label=label,
            collected_at=collected_at,
        )

    def ack_item(self, ctx: sdk.Context, params: dict) -> sdk.Result:
        """Record locally that Muse dealt with one tracked item."""
        now = ctx.now()
        item_id = params.get("id")
        outcome = params.get("outcome")
        fixed_version = params.get("fixed_version")
        record = None
        with ctx.state.edit() as doc:
            first_run = _is_first_run(doc)
            if not first_run:
                _validate_doc(doc)
            memory = {} if first_run else doc["memory"]
            try:
                result = engine.acknowledge(
                    memory, item_id, outcome, fixed_version, now
                )
            except ValueError:
                raise sdk.CommandError(
                    "bad_params", _ACK_PARAMS
                ) from None
            if result is None:
                raise sdk.CommandError("not_found", _NOT_TRACKED)
            new_memory, record = result
            new_doc = {
                "version": doc.get("version", 1),
                "last_check_at": doc.get("last_check_at"),
                "saved": doc.get("saved"),
                "memory": copy.deepcopy(new_memory),
            }
            doc.clear()
            doc.update(new_doc)
        return sdk.Result(data=record, source={})


def _either_enabled(ctx: sdk.Context) -> bool:
    """True when either watched module is enabled.

    The doctor check makes no request and reads no other module's
    state, so this uses only the installed-versions reader, which
    reports a record only for an enabled module with a ``versions``
    command. A reader failure counts as not enabled rather than
    failing the whole doctor check.
    """
    try:
        installed = ctx.installed()
    except Exception:
        return False
    return any(
        record.module_id in ("home_assistant", "unifi_wifi")
        for record in installed
    )
