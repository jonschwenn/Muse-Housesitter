"""DEV/TEST ONLY fake UniFi OS controller / Home Assistant. Never packaged, never deployed.

A stdlib HTTPS server that plays a UniFi OS controller from the invented
fixtures in ``tests/fixtures/unifi_wifi/``, or (``--module home_assistant``)
a Home Assistant instance from ``tests/fixtures/home_assistant/``. It exists
so the README guide can be tested end to end in a container:

1. Make a throwaway self-signed certificate (the caller generates it;
   it never leaves /tmp)::

     openssl req -x509 -newkey rsa:2048 -nodes \\
       -keyout /tmp/fake-key.pem -out /tmp/fake-cert.pem \\
       -days 1 -subj "/CN=127.0.0.1"

2. Run this script::

     python3 scripts/fake_unifi.py \\
       --cert /tmp/fake-cert.pem --key /tmp/fake-key.pem
       # Options: --module unifi_wifi|home_assistant (default unifi_wifi),
       # --fixture-set typical|empty|large (default typical),
       # --reject-login (every UniFi login gets 401),
       # --reject-token (every Home Assistant read gets 401),
       # --port 0 for an OS-assigned port on 127.0.0.1.

3. Point ``install/config.example.json`` at ``https://127.0.0.1:8443``
   with the printed ``fingerprint_sha256``, start ``housesitter serve``
   or take a snapshot, and check the output against the fixtures.

Behaviour notes:

* Only the UniFi OS routes are served (``/api/auth/*`` plus
  ``/proxy/network/api/s/<site>/stat/*`` for any site name), following
  the typical case in ``tests/fixtures/unifi_wifi/conformance.json``.
* Login accepts any non-empty username and secret and answers 401
  otherwise. The secret is never logged, echoed, or stored: request
  lines log only the method, path, and numeric status.
* Each login mints a fresh random cookie and ``X-CSRF-Token``, like a
  real controller (see ``core/http.py`` for how the client keeps them).
* ``GET /`` answers 200: flavour detection probes it before logging in.
* ``GET /proxy/network/api/s/<site>/self`` answers the account's own
  record (``self_view_only.json``, or ``self_admin.json`` with
  ``--admin-role``), which ``doctor --check`` reads for the role line.
* With ``--module home_assistant`` only the HA reads are served
  (``GET /api/config``, ``GET /api/states`` and
  ``GET /api/history/period/<start>`` with any query). A read answers
  401 unless it carries a non-empty bearer token, or always with
  ``--reject-token``; anything else is 404, like the UniFi unknown paths.
* The HA access-check probe
  (``GET /api/backup/download/housesitter-access-check``) answers 401
  by default, or 400 with ``--admin-role``; a missing or empty bearer
  token (or ``--reject-token``) is still 401 on this route too. The
  bodies are invented: doctor reads only the status.
"""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import re
import secrets
import ssl
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

FIXTURE_DIR = (
    Path(__file__).resolve().parent.parent
    / "tests"
    / "fixtures"
    / "unifi_wifi"
)
HA_FIXTURE_DIR = (
    Path(__file__).resolve().parent.parent
    / "tests"
    / "fixtures"
    / "home_assistant"
)

MODULES = ("unifi_wifi", "home_assistant")

_SITE_STAT_RE = re.compile(
    r"^/proxy/network/api/s/([A-Za-z0-9_-]{1,64})/stat/(sysinfo|device|sta)$"
)
_SITE_SELF_RE = re.compile(r"^/proxy/network/api/s/([A-Za-z0-9_-]{1,64})/self$")
# The window start is one path segment; the history query is accepted but
# ignored, so every window serves the same invented fixture.
_HA_HISTORY_RE = re.compile(r"^/api/history/period/[^/?\s]+(\?.*)?$")
# The exact probe path doctor --check reads (same bearer check as the
# other HA routes, then 400 for --admin-role, else 401).
_HA_ACCESS_PROBE_PATH = "/api/backup/download/housesitter-access-check"
# Which invented fixture file answers each stat endpoint. "typical" is the
# small house in unifi_os_*.json; "empty" answers no APs and no clients;
# "large" replays the bulk-client sta fixture. Every set reuses the existing
# files under tests/fixtures/unifi_wifi/; sysinfo is the same everywhere
# because no empty/large sysinfo fixture exists.
_FIXTURE_SETS = {
    "typical": {
        "sysinfo": "unifi_os_sysinfo.json",
        "device": "unifi_os_device.json",
        "sta": "unifi_os_sta.json",
    },
    "empty": {
        "sysinfo": "unifi_os_sysinfo.json",
        "device": "empty_device.json",
        "sta": "empty_sta.json",
    },
    "large": {
        "sysinfo": "unifi_os_sysinfo.json",
        "device": "unifi_os_device.json",
        "sta": "large_sta.json",
    },
}
# Which invented fixture file answers each Home Assistant read. Every set
# reuses the one config fixture because no empty/large config exists.
_HA_FIXTURE_SETS = {
    "typical": {
        "config": "typical_config.json",
        "states": "typical_states.json",
        "history": "typical_history.json",
    },
    "empty": {
        "config": "typical_config.json",
        "states": "empty_states.json",
        "history": "empty_history.json",
    },
    "large": {
        "config": "typical_config.json",
        "states": "large_states.json",
        "history": "large_history.json",
    },
}

MAX_BODY_BYTES = 1024 * 1024


def _fixture(name):
    # type: (str) -> bytes
    with open(FIXTURE_DIR / name, "rb") as handle:
        return handle.read()


def _ha_fixture(name):
    # type: (str) -> bytes
    with open(HA_FIXTURE_DIR / name, "rb") as handle:
        return handle.read()


def _has_bearer(value):
    # type: (object) -> bool
    """True when the Authorization header carries a non-empty bearer token."""
    return (
        isinstance(value, str)
        and value.startswith("Bearer ")
        and bool(value[7:].strip())
    )


def leaf_fingerprint(cert_path):
    # type: (str) -> str
    """SHA-256 of the leaf certificate, colon-separated uppercase hex."""
    with open(cert_path, "rb") as handle:
        pem = handle.read().decode("ascii")
    digest = hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()
    return ":".join(digest[i : i + 2] for i in range(0, len(digest), 2)).upper()


class Handler(BaseHTTPRequestHandler):
    server_version = "fake-unifi"
    sys_version = ""

    def log_message(self, fmt, *args):
        # Request lines only: never bodies, cookies, or tokens.
        sys.stderr.write(f"fake_unifi: {fmt % args}\n")

    def _send_json(self, payload, status=200, headers=()):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if length < 0 or length > MAX_BODY_BYTES:
            return None
        raw = self.rfile.read(length) if length else b""
        try:
            return json.loads(raw.decode("utf-8")) if raw else None
        except ValueError:
            return None

    def do_GET(self):
        if self.server.module == "home_assistant":
            self._do_ha_get()
            return
        if self.path == "/":
            self._send_json({})
            return
        match = _SITE_STAT_RE.match(self.path or "")
        if match is not None:
            name = self.server.fixture_files[match.group(2)]
            self._send_json(json.loads(_fixture(name).decode("utf-8")))
            return
        if _SITE_SELF_RE.match(self.path or "") is not None:
            name = "self_admin.json" if self.server.admin_role else "self_view_only.json"
            self._send_json(json.loads(_fixture(name).decode("utf-8")))
            return
        self._send_json({"error": "not found"}, status=404)

    def _do_ha_get(self):
        path = self.path or ""
        if path == _HA_ACCESS_PROBE_PATH:
            self._ha_access_probe()
            return
        if path == "/api/config":
            key = "config"
        elif path == "/api/states":
            key = "states"
        elif _HA_HISTORY_RE.match(path) is not None:
            key = "history"
        else:
            self._send_json({"error": "not found"}, status=404)
            return
        if self.server.reject_token or not _has_bearer(
            self.headers.get("Authorization")
        ):
            self._send_json({"message": "Unauthorized"}, status=401)
            return
        name = self.server.fixture_files[key]
        self._send_json(json.loads(_ha_fixture(name).decode("utf-8")))

    def _ha_access_probe(self):
        # What doctor --check reads after /api/config: a bad token is
        # still 401 on every route, an administrator gets HA's 400 for
        # the missing agent_id, and anyone else gets 401. Bodies are
        # invented; only the status matters.
        if self.server.reject_token or not _has_bearer(
            self.headers.get("Authorization")
        ):
            self._send_json({"message": "Unauthorized"}, status=401)
            return
        if self.server.admin_role:
            self._send_json({"message": "Bad request"}, status=400)
            return
        self._send_json({"message": "Unauthorized"}, status=401)

    def do_POST(self):
        if self.server.module == "home_assistant":
            self._send_json({"error": "not found"}, status=404)
            return
        if self.path == "/api/auth/login":
            if self.server.reject_login:
                self._send_json({"meta": {"rc": "error"}}, status=401)
                return
            body = self._read_json_body()
            name = body.get("username") if isinstance(body, dict) else ""
            code = body.get("password") if isinstance(body, dict) else ""
            if not isinstance(name, str) or not name:
                self._send_json({"meta": {"rc": "error"}}, status=401)
                return
            if not isinstance(code, str) or not code:
                self._send_json({"meta": {"rc": "error"}}, status=401)
                return
            token = secrets.token_hex(16)
            self._send_json(
                json.loads(_fixture("unifi_os_login.json").decode("utf-8")),
                headers=(
                    ("Set-Cookie", f"TOKEN={token}; Path=/; HttpOnly; Secure"),
                    ("X-CSRF-Token", token),
                ),
            )
            return
        if self.path == "/api/auth/logout":
            length = self.headers.get("Content-Length")
            if length:
                try:
                    if int(length) > MAX_BODY_BYTES:
                        self._send_json({"error": "too large"}, status=413)
                        return
                except ValueError:
                    pass
            self._send_json({})
            return
        self._send_json({"error": "not found"}, status=404)

    def do_PUT(self):
        self._send_json({"error": "method not allowed"}, status=405)

    do_DELETE = do_PUT
    do_PATCH = do_PUT


def build_server(
    cert_path, key_path, bind, port, fixture_set="typical", reject_login=False,
    admin_role=False, module="unifi_wifi", reject_token=False,
):
    # type: (str, str, str, int, str, bool, bool, str, bool) -> ThreadingHTTPServer
    # Test data only, and login accepts any secret: never reachable off-host.
    if not ipaddress.ip_address(bind).is_loopback:
        raise SystemExit("fake_unifi: --bind must be a loopback address")
    if module not in MODULES:
        raise SystemExit(f"fake_unifi: unknown --module {module!r}")
    sets = _HA_FIXTURE_SETS if module == "home_assistant" else _FIXTURE_SETS
    if fixture_set not in sets:
        raise SystemExit(f"fake_unifi: unknown --fixture-set {fixture_set!r}")
    server = ThreadingHTTPServer((bind, port), Handler)
    server.module = module
    server.fixture_files = sets[fixture_set]
    server.reject_login = reject_login
    server.reject_token = reject_token
    server.admin_role = admin_role
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cert", required=True, help="PEM leaf certificate.")
    parser.add_argument("--key", required=True, help="PEM private key.")
    parser.add_argument("--bind", default="127.0.0.1", help="Loopback address only.")
    parser.add_argument("--port", type=int, default=8443)
    parser.add_argument(
        "--module",
        default="unifi_wifi",
        choices=sorted(MODULES),
        help="which upstream to play: a UniFi OS controller or Home Assistant.",
    )
    parser.add_argument(
        "--fixture-set",
        default="typical",
        choices=sorted(_FIXTURE_SETS),
        help="which invented fixture files to serve.",
    )
    parser.add_argument(
        "--reject-login",
        action="store_true",
        help="answer every login with 401 (bad-password evidence).",
    )
    parser.add_argument(
        "--reject-token",
        action="store_true",
        help="answer every Home Assistant read with 401 (bad-token evidence).",
    )
    parser.add_argument(
        "--admin-role",
        action="store_true",
        help=("answer as an admin: the UniFi self record, or the HA "
              "access probe's 400 (role-problem evidence)."),
    )
    args = parser.parse_args(argv)
    server = build_server(
        args.cert, args.key, args.bind, args.port, args.fixture_set, args.reject_login,
        args.admin_role, args.module, args.reject_token,
    )
    host, port = server.socket.getsockname()[:2]
    print(f"fake_unifi: listening on https://{host}:{port}", flush=True)
    print(f"fake_unifi: fingerprint_sha256: {leaf_fingerprint(args.cert)}", flush=True)
    print(
        f"fake_unifi: module: {args.module}"
        f" fixture_set: {args.fixture_set}"
        f" reject_login: {'on' if args.reject_login else 'off'}"
        f" reject_token: {'on' if args.reject_token else 'off'}",
        flush=True,
    )
    fixture_path = (
        "tests/fixtures/home_assistant/"
        if args.module == "home_assistant"
        else "tests/fixtures/unifi_wifi/"
    )
    print(f"fake_unifi: DEV ONLY: test data from {fixture_path}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
