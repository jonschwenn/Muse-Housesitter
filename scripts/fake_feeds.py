#!/usr/bin/env python3
"""DEV/TEST ONLY fake public feeds. Never packaged, never deployed.

Plays fixed public HTTPS hosts from invented fixture files, so evidence
scenarios for modules with named hosts never touch the real internet::

    python3 scripts/fake_feeds.py --fixture-dir DIR --set NAME -- <housesitter args>

The script imports the ``housesitter`` package found on ``PYTHONPATH``,
replaces the HTTP client class the core context uses with a stand-in
that answers from ``DIR/NAME.json``, then calls the normal CLI entry
point. Its output is exactly the CLI's output.

The stand-in enforces the module's real allow-list with the real
client's own check (paths, queries, and host rules), so an off-list
request fails as in production; only then does it answer from the
fixtures. It never creates a socket or resolves a name, and as a
second barrier this process makes connecting and name lookup raise.

``DIR/NAME.json`` holds ``routes``: a list of ``{host, path, status,
body | body_file, headers}``. ``path`` matches without the query
string, because dates in queries change; no match answers 404. A 3xx
raises and 401/403 pass through exactly as with the real client and
context. The same file carries ``installed`` and ``modules`` for the
evidence builder; this script reads only ``routes`` and writes no files.

A ``{days_ago:N}`` string in a body becomes midnight UTC N days ago
(``YYYY-MM-DDTHH:MM:SSZ``), in JSON and in text such as XML alike, so
fixtures do not expire. ``{date_ago:N}`` gives only the date
(``YYYY-MM-DD``), as CISA's list writes it.
"""

from __future__ import annotations

import argparse
import json
import re
import socket
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

_SET_RE = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_DAYS_AGO_RE = re.compile(r"\{days_ago:(\d+)\}")
_DATE_AGO_RE = re.compile(r"\{date_ago:(\d+)\}")
_ROUTE_KEYS = frozenset({"host", "path", "status", "body", "body_file", "headers"})

_ROUTES: list = []
_REAL_CLIENT = None


class FixtureError(ValueError):
    """The fixture set cannot be used."""


def midnight_utc(days_ago: int) -> str:
    """Midnight UTC N days ago as ``YYYY-MM-DDTHH:MM:SSZ``."""
    day = datetime.now(timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return (day - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def apply_days_ago(text: str) -> str:
    """Replace every ``{days_ago:N}`` and ``{date_ago:N}``."""
    text = _DAYS_AGO_RE.sub(lambda match: midnight_utc(int(match.group(1))), text)
    return _DATE_AGO_RE.sub(lambda match: midnight_utc(int(match.group(1)))[:10], text)


def load_fixture_set(fixture_dir, name) -> list:
    """Load and validate ``DIR/NAME.json``'s routes, bodies resolved."""
    if not isinstance(name, str) or _SET_RE.fullmatch(name) is None:
        raise FixtureError(f"unknown fixture set: {name!r}")
    path = Path(fixture_dir) / (name + ".json")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise FixtureError(f"unknown fixture set: {name!r}") from None
    except (UnicodeDecodeError, ValueError):
        raise FixtureError(f"fixture set {name!r} is not valid JSON") from None
    if not isinstance(doc, dict):
        raise FixtureError(f"fixture set {name!r} must hold an object")
    routes = doc.get("routes")
    if not isinstance(routes, list):
        raise FixtureError(f"fixture set {name!r} 'routes' must be a list")
    return [_load_route(route, Path(fixture_dir), name) for route in routes]


def _load_route(route, fixture_dir: Path, name: str) -> dict:
    if not isinstance(route, dict):
        raise FixtureError(f"fixture set {name!r} route must hold an object")
    unknown = set(route) - _ROUTE_KEYS
    if unknown:
        raise FixtureError(
            f"fixture set {name!r} route holds unknown keys: {sorted(unknown)}"
        )
    for key in ("host", "path", "status"):
        if key not in route:
            raise FixtureError(f"fixture set {name!r} route is missing {key!r}")
    if not isinstance(route["host"], str) or not route["host"]:
        raise FixtureError(
            f"fixture set {name!r} route host must be a non-empty string"
        )
    if not isinstance(route["path"], str) or not route["path"].startswith("/"):
        raise FixtureError(f"fixture set {name!r} route path must be absolute")
    status = route["status"]
    if (
        not isinstance(status, int)
        or isinstance(status, bool)
        or not 100 <= status <= 599
    ):
        raise FixtureError(f"fixture set {name!r} route status must be 100..599")
    if ("body" in route) == ("body_file" in route):
        raise FixtureError(
            f"fixture set {name!r} route needs exactly one of body, body_file"
        )
    if "body" in route:
        if not isinstance(route["body"], str):
            raise FixtureError(f"fixture set {name!r} route body must be a string")
        body = route["body"]
    else:
        body = _load_body_file(route["body_file"], fixture_dir, name)
    headers = route.get("headers", {})
    if not isinstance(headers, dict) or not all(
        isinstance(key, str) and isinstance(value, str)
        for key, value in headers.items()
    ):
        raise FixtureError(
            f"fixture set {name!r} route headers must map strings to strings"
        )
    return {
        "host": route["host"],
        "path": route["path"],
        "status": status,
        "body": apply_days_ago(body),
        "headers": dict(headers),
    }


def _load_body_file(body_file, fixture_dir: Path, name: str) -> str:
    if not isinstance(body_file, str):
        raise FixtureError(f"fixture set {name!r} route body_file must be a string")
    parts = Path(body_file).parts
    if Path(body_file).is_absolute() or ".." in parts:
        raise FixtureError(
            f"fixture set {name!r} route body_file must stay in the fixture dir"
        )
    try:
        return (fixture_dir / body_file).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise FixtureError(
            f"fixture set {name!r} route body_file is unreadable: {body_file!r}"
        ) from None


def _real_client():
    """The real Client class, captured before patching (or lazily)."""
    global _REAL_CLIENT
    if _REAL_CLIENT is None:
        from housesitter.core import http as http_core

        _REAL_CLIENT = http_core.Client
    return _REAL_CLIENT


class StandInClient:
    """The real Client's checks with fixture answers and no network.

    Installed over ``housesitter.core.http.Client`` for one CLI run.
    ``request`` first runs the real allow-list check (paths, queries,
    host rules), then answers from the loaded routes by exact host and
    path (the query string is ignored). A 3xx raises exactly as the
    real client raises; other statuses return as responses for the
    context and the module to handle, as in production.
    """

    def __init__(self, scheme, host, port, allow, tls=None, default_timeout_s=15):
        real = _real_client()(
            scheme,
            host,
            port,
            allow=allow,
            tls=tls,
            default_timeout_s=default_timeout_s,
        )
        self._real = real
        self.scheme = real.scheme
        self.host = real.host
        self.port = real.port
        self.allow = real.allow
        self.tls = real.tls
        self.default_timeout_s = real.default_timeout_s
        self.peer_sink = None

    def request(
        self,
        method,
        target,
        headers=None,
        body=None,
        timeout_s=None,
        deadline_s=None,
    ):
        del headers, body, timeout_s, deadline_s
        from housesitter.core import http as http_core

        if getattr(self._real, "_closed", False):
            raise http_core.UpstreamError("upstream_unexpected", "client is closed")
        self._real._check_allowed(method, target)
        path = target.partition("?")[0]
        for route in _ROUTES:
            if route["host"] == self.host and route["path"] == path:
                return self._answer(route)
        return http_core.Response(status=404, headers={}, body=b"")

    def _answer(self, route):
        from housesitter.core import http as http_core

        status = route["status"]
        if 300 <= status <= 399:
            if status in http_core._REDIRECT_STATUSES:
                raise http_core.UpstreamError(
                    "upstream_unexpected",
                    f"unexpected redirect (status {status})",
                    status=status,
                )
            raise http_core.UpstreamError(
                "upstream_unexpected",
                f"unexpected status (status {status})",
                status=status,
            )
        lowered = {}
        for key, value in route["headers"].items():
            if key.lower() not in lowered:
                lowered[key.lower()] = value
            else:
                lowered[key.lower()] += ", " + value
        return http_core.Response(
            status=status, headers=lowered, body=route["body"].encode("utf-8")
        )

    def clear_auth(self):
        self._real.clear_auth()

    def close(self):
        self._real.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()


def install(routes: list) -> None:
    """Answer from ``routes`` through the context's HTTP client class."""
    global _ROUTES, _REAL_CLIENT
    from housesitter.core import http as http_core

    _REAL_CLIENT = http_core.Client
    _ROUTES = list(routes)
    http_core.Client = StandInClient


def install_network_barrier() -> None:
    """Second barrier: connecting or resolving a name raises in this process.

    ``socket.socket`` is a C type whose methods cannot be patched
    directly, so connecting raises through a subclass installed in its
    place; creation itself still works.
    """
    real_socket = socket.socket

    class _NoConnectSocket(real_socket):
        def connect(self, *args, **kwargs):
            raise AssertionError("fake_feeds: network is disabled")

        def connect_ex(self, *args, **kwargs):
            raise AssertionError("fake_feeds: network is disabled")

    def _refused(*args, **kwargs):
        raise AssertionError("fake_feeds: network is disabled")

    socket.socket = _NoConnectSocket
    socket.getaddrinfo = _refused


def main(argv: list | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if "--" not in args:
        print(
            "fake_feeds: usage: fake_feeds.py --fixture-dir DIR --set NAME "
            "-- <housesitter arguments>",
            file=sys.stderr,
        )
        return 2
    cut = args.index("--")
    own, cli_args = args[:cut], args[cut + 1:]
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--fixture-dir", required=True)
    parser.add_argument("--set", required=True)
    opts = parser.parse_args(own)
    try:
        routes = load_fixture_set(opts.fixture_dir, opts.set)
    except FixtureError as exc:
        print(f"fake_feeds: {exc}", file=sys.stderr)
        return 2
    from housesitter.core.cli import main as cli_main

    install(routes)
    install_network_barrier()
    return cli_main(cli_args)


if __name__ == "__main__":
    raise SystemExit(main())
