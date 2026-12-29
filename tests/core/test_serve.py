"""Pin the read-only status page server (docs/TRANSPARENCY.md).

Starts the REAL server (``core/serve.py`` on port 0, in a thread) over
stores seeded with real runner snapshots (``tests/seed.py``).
All data is invented; ``tests/test_hygiene.py`` must stay green.
"""

from __future__ import annotations

import ast
import hashlib
import http.client
import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import pytest

import seed
from housesitter.core import serve as serve_mod
from housesitter.core import status as status_mod
from housesitter.core.cli import main as cli_main
from housesitter.core.registry import Registry
from housesitter.modules.unifi_wifi import UniFiWifi

from .helpers import expect_failure, fail_on_proc_error, require_test_tool

START = datetime(2026, 11, 1, 12, 0, 0, tzinfo=timezone.utc)
ROOT = Path(__file__).resolve().parent.parent.parent

STRICT_CSP = (
    "default-src 'none'; style-src 'self'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'none'"
)


# Module-scoped: no test using `live` mutates the seeded snapshots or the
# static tree (every request is a read; the read-only guarantee is pinned
# by TestReadOnly), so one seeded home and one server serve the whole module.
@pytest.fixture(scope="module")
def seeded_home(tmp_path_factory):
    home = tmp_path_factory.mktemp("seeded-home")
    seed.seed_snapshots(home, count=2, start=START)
    return home


@pytest.fixture(scope="module")
def saved_id(seeded_home):
    names = sorted(
        (seeded_home / ".local" / "share" / "housesitter" / "unifi_wifi").glob(
            "snapshot_*.json"
        )
    )
    assert names
    return names[0].stem


@pytest.fixture(scope="module")
def live(seeded_home):
    server, thread, url = seed.start_server(seeded_home)
    yield url
    seed.stop_server(server)


def fetch(url, method="GET", headers=None):
    req = urllib.request.Request(url, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def raw_request(url, method, host_value=None, skip_host=False):
    """One raw HTTP/1.1 request, with full control over the Host header."""
    parsed = urllib.request.urlparse(url)
    conn = http.client.HTTPConnection(
        parsed.hostname, parsed.port, timeout=5
    )
    try:
        # skip_host=True always: http.client would otherwise add its own
        # Host header beside ours, which the server rightly refuses as a
        # duplicate.
        conn.putrequest(method, parsed.path or "/", skip_host=True)
        if not skip_host:
            conn.putheader("Host", host_value or parsed.hostname)
        conn.endheaders()
        resp = conn.getresponse()
        return resp.status, dict(resp.getheaders()), resp.read()
    finally:
        conn.close()


def duplicate_host_request(url):
    parsed = urllib.request.urlparse(url)
    sock = __import__("socket").create_connection(
        (parsed.hostname, parsed.port), timeout=5
    )
    try:
        sock.sendall(
            f"GET {parsed.path or '/'} HTTP/1.1\r\n"
            f"Host: {parsed.hostname}\r\n"
            "Host: evil.example\r\n"
            "Connection: close\r\n\r\n".encode("latin-1")
        )
        data = b""
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            data += chunk
        head = data.split(b"\r\n", 1)[0]
        return int(head.split(b" ")[1])
    finally:
        sock.close()


# -- routes ---------------------------------------------------------------------


class TestRoutes:
    def test_root_and_status_serve_the_same_overview(self, live):
        root_status, root_headers, root_body = fetch(live + "/")
        alias_status, alias_headers, alias_body = fetch(live + "/status")
        assert root_status == alias_status == 200
        # The live server uses the real clock, so the "Built ..." line
        # may tick between the two requests; the rest must be identical.
        def scrubbed(body):
            return b"\n".join(
                line for line in body.split(b"\n") if b"Built " not in line
            )
        assert scrubbed(root_body) == scrubbed(alias_body)
        assert b"Housesitter status" in root_body
        assert root_headers["Content-Type"] == "text/html; charset=utf-8"
        assert alias_headers["Content-Type"] == "text/html; charset=utf-8"

    def test_query_string_ignored_for_routing(self, live):
        status, _, body = fetch(live + "/status?x=1&y=2")
        assert status == 200
        assert b"Housesitter status" in body

    def test_stylesheet_served(self, live):
        status, headers, body = fetch(live + "/status.css")
        assert status == 200
        assert headers["Content-Type"] == "text/css; charset=utf-8"
        assert b"prefers-color-scheme" in body

    @pytest.mark.parametrize("path", [
        "/index.html", "/eink.html", "/eink.css", "/dashboard.css",
        "/dashboard.js", "/format.js", "/api/dashboard",
        "/api/dashboard?fixture=typical", "/nope", "/sub/page.html",
    ])
    def test_retired_and_unknown_paths_are_404(self, live, path):
        status, headers, body = fetch(live + path)
        assert status == 404
        assert body == b"not found"
        assert headers["Content-Security-Policy"] == STRICT_CSP


class TestStylesheetLoading:
    def test_only_status_css_loads(self, tmp_path):
        (tmp_path / "status.css").write_text("p{color:red}", encoding="utf-8")
        (tmp_path / "index.html").write_text("<p>decoy</p>", encoding="utf-8")
        (tmp_path / "app.js").write_text("console.log(1)", encoding="utf-8")
        table = serve_mod.load_static_files(tmp_path)
        assert sorted(table) == ["/status.css"]

    def test_missing_stylesheet_is_a_startup_error(self, tmp_path):
        (tmp_path / "index.html").write_text("<p>decoy</p>", encoding="utf-8")
        with pytest.raises(serve_mod.StartupError):
            serve_mod.load_static_files(tmp_path)

    def test_symlinked_stylesheet_is_refused(self, tmp_path):
        real = tmp_path / "real.css"
        real.write_text("p{color:red}", encoding="utf-8")
        (tmp_path / "status.css").symlink_to(real)
        with pytest.raises(serve_mod.StartupError):
            serve_mod.load_static_files(tmp_path)

    def test_stylesheet_directory_is_refused(self, tmp_path):
        (tmp_path / "status.css").mkdir()
        with pytest.raises(serve_mod.StartupError):
            serve_mod.load_static_files(tmp_path)


# -- detail routing (page behaviour lives in test_status.py) ---------------------


class TestDetailRouting:
    def test_valid_detail_is_200(self, live, saved_id):
        status, headers, body = fetch(live + f"/status/unifi_wifi/{saved_id}")
        assert status == 200
        assert headers["Content-Type"] == "text/html; charset=utf-8"
        assert b"Saved result" in body

    def test_unknown_module_is_fixed_404(self, live):
        status, headers, body = fetch(
            live + "/status/nope_mod/snapshot_20200101T000000Z_0000"
        )
        assert status == 404
        assert headers["Content-Security-Policy"] == STRICT_CSP

    def test_pruned_result_is_fixed_404(self, live):
        status, _, body = fetch(
            live + "/status/unifi_wifi/snapshot_20200101T000000Z_0000"
        )
        assert status == 404
        assert b"There is no saved result at this address." in body

    @pytest.mark.parametrize("path", [
        "/status/", "/status//", "/status/unifi_wifi/",
        "/status/unifi_wifi/..", "/status/../status.css",
        "/status/%2e%2e/x", "/status/%00",
    ])
    def test_traversal_and_misshapen_detail_are_404(self, live, path):
        status, headers, _ = raw_request(live + path, "GET")
        assert status == 404
        lowered = {key.lower(): value for key, value in headers.items()}
        assert lowered.get("content-security-policy") == STRICT_CSP


# -- methods and HEAD ----------------------------------------------------------


class TestMethods:
    @pytest.mark.parametrize("method", [
        "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "TRACE", "PROPFIND",
    ])
    def test_only_get_and_head(self, live, method):
        assert fetch(live + "/status", method=method)[0] == 405
        assert fetch(live + "/", method=method)[0] == 405
        assert fetch(live + "/status.css", method=method)[0] == 405

    def test_head_matches_get_headers_with_no_body(self, live):
        get_status, get_headers, get_body = fetch(live + "/")
        head_status, head_headers, head_body = fetch(
            live + "/", method="HEAD"
        )
        assert get_status == head_status == 200
        assert head_body == b""
        assert head_headers["Content-Length"] == get_headers["Content-Length"]
        assert int(head_headers["Content-Length"]) == len(get_body) > 0

    def test_head_stylesheet(self, live):
        get_status, get_headers, get_body = fetch(live + "/status.css")
        head_status, head_headers, head_body = fetch(
            live + "/status.css", method="HEAD"
        )
        assert get_status == head_status == 200
        assert head_body == b""
        assert head_headers["Content-Length"] == get_headers["Content-Length"]


# -- Host check -----------------------------------------------------------------


class TestHostCheck:
    @pytest.mark.parametrize("host", [
        "evil.example", "evil.example:8080", "127.0.0.1.evil.example",
    ])
    def test_foreign_host_is_421(self, live, host):
        assert raw_request(live + "/status", "GET", host)[0] == 421
        assert raw_request(live + "/", "GET", host)[0] == 421

    def test_missing_and_duplicate_host_are_421(self, live):
        assert raw_request(live + "/", "GET", skip_host=True)[0] == 421
        assert duplicate_host_request(live + "/") == 421

    def test_case_insensitive_host_passes(self, live):
        # 127.0.0.1 reaches this server; an uppercase Host must pass too.
        parsed = urllib.request.urlparse(live)
        conn = http.client.HTTPConnection(
            parsed.hostname, parsed.port, timeout=5
        )
        try:
            conn.putrequest("GET", "/", skip_host=True)
            conn.putheader("Host", "LOCALHOST")
            conn.endheaders()
            status = conn.getresponse().status
        finally:
            conn.close()
        assert status == 200


# -- headers on every response ----------------------------------------------------


class TestSecurityHeaders:
    def test_server_csp_is_the_strict_status_policy(self):
        assert serve_mod.CSP == status_mod.STATUS_CSP == STRICT_CSP

    @pytest.mark.parametrize("path", ["/", "/status", "/status.css", "/nope.html"])
    def test_headers_present_on_success_and_404(self, live, path):
        _, headers, _ = fetch(live + path)
        assert headers["Cache-Control"] == "no-store"
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Content-Security-Policy"] == STRICT_CSP
        assert headers["Referrer-Policy"] == "no-referrer"

    def test_headers_present_on_405_and_421(self, live):
        _, headers_405, _ = fetch(live + "/", method="POST")
        assert headers_405["Cache-Control"] == "no-store"
        assert headers_405["Content-Security-Policy"] == STRICT_CSP
        _, headers_421, _ = raw_request(live + "/", "GET", "evil.example")
        lowered = {key.lower(): value for key, value in headers_421.items()}
        assert lowered.get("cache-control") == "no-store"
        assert lowered.get("content-security-policy") == STRICT_CSP

    def test_error_bodies_echo_nothing(self, live):
        marker = "MARKER-never-echo-12345"
        for path in (f"/{marker}", f"/api/dashboard/{marker}"):
            status, _, body = fetch(live + path)
            assert status == 404
            assert marker.encode() not in body
        status, _, body = fetch(live + "/", method="POST")
        assert status == 405
        assert body == b"method not allowed"

    def test_500_carries_security_headers(self, seeded_home, monkeypatch):
        # A failing page build answers 500 through the same error path
        # as every other error: same fixed body, same headers.
        server, _, url = seed.start_server(seeded_home)
        try:
            def boom(path):
                raise RuntimeError("page build failed")

            monkeypatch.setattr(
                server.RequestHandlerClass, "build_status",
                staticmethod(boom),
            )
            status, headers, body = fetch(url + "/")
        finally:
            seed.stop_server(server)
        assert status == 500
        assert body == b"internal error"
        assert headers["Cache-Control"] == "no-store"
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Content-Security-Policy"] == STRICT_CSP
        assert headers["Referrer-Policy"] == "no-referrer"


# -- read-only guarantee ------------------------------------------------------------


class TestReadOnly:
    def test_request_sweep_writes_nothing(self, tmp_path):
        home = tmp_path
        ids = seed.seed_snapshots(home, count=2, start=START)

        def snapshot_tree() -> dict:
            found = {}
            for path in sorted(home.rglob("*")):
                st = os.lstat(path)
                digest = None
                if stat.S_ISREG(st.st_mode):
                    digest = hashlib.sha256(path.read_bytes()).hexdigest()
                found[str(path.relative_to(home))] = (
                    stat.S_IMODE(st.st_mode), st.st_mtime_ns,
                    st.st_size, digest,
                )
            return found

        before = snapshot_tree()
        server, _, url = seed.start_server(home)
        try:
            for path in ["/", "/status", "/status.css",
                         f"/status/unifi_wifi/{ids[0]}",
                         "/status/unifi_wifi/snapshot_20200101T000000Z_0000",
                         "/index.html", "/api/dashboard", "/nope"]:
                fetch(url + path)
            fetch(url + "/", method="HEAD")
            fetch(url + "/", method="POST")
            raw_request(url + "/", "GET", "evil.example")
        finally:
            seed.stop_server(server)
        assert snapshot_tree() == before

    def test_source_imports_nothing_that_touches_network(self):
        for name in ("serve", "status", "activity"):
            path = ROOT / "src" / "housesitter" / "core" / f"{name}.py"
            tree = ast.parse(path.read_text(encoding="utf-8"))
            imported: set = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        imported.add(alias.name)
                elif isinstance(node, ast.ImportFrom):
                    if node.module:
                        imported.add(node.module)
            forbidden = {
                "housesitter.core.http", "urllib.request", "http.client",
                "subprocess",
            }
            assert not (imported & forbidden), (name, imported & forbidden)


# -- startup -----------------------------------------------------------------------


class TestStartup:
    def test_port_in_use_is_exit_2_with_one_line(self, tmp_path):
        import socket as socket_mod

        seed.write_test_config(tmp_path, server_port=1)
        blocker = socket_mod.socket(socket_mod.AF_INET, socket_mod.SOCK_STREAM)
        blocker.setsockopt(
            socket_mod.SOL_SOCKET, socket_mod.SO_REUSEADDR, 1
        )
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        port = blocker.getsockname()[1]
        seed.write_test_config(
            tmp_path, server_port=port,
            dashboard={"bind": "127.0.0.1", "port": port},
        )
        out, err = io.StringIO(), io.StringIO()
        try:
            code = cli_main(
                ["serve"], env={"HOME": str(tmp_path)},
                stdout=out, stderr=err,
                registry=Registry.from_classes([UniFiWifi]),
            )
        finally:
            blocker.close()
        assert code == 2
        lines = err.getvalue().splitlines()
        assert len(lines) == 1
        assert f"127.0.0.1:{port}" in lines[0]
        assert "address already in use" in lines[0]

    def test_unavailable_address_is_exit_2(self, tmp_path):
        seed.write_test_config(
            tmp_path, server_port=1,
            dashboard={"bind": "192.0.2.1", "port": 18080},
        )
        out, err = io.StringIO(), io.StringIO()
        code = cli_main(
            ["serve"], env={"HOME": str(tmp_path)},
            stdout=out, stderr=err,
            registry=Registry.from_classes([UniFiWifi]),
        )
        assert code == 2
        lines = err.getvalue().splitlines()
        assert len(lines) == 1
        assert "192.0.2.1:18080" in lines[0]

    def test_invalid_config_is_exit_2_with_config_line(self, tmp_path):
        seed.write_test_config(
            tmp_path, server_port=1, dashboard={"port": 0}
        )
        out, err = io.StringIO(), io.StringIO()
        code = cli_main(
            ["serve"], env={"HOME": str(tmp_path)},
            stdout=out, stderr=err,
            registry=Registry.from_classes([UniFiWifi]),
        )
        assert code == 2
        lines = err.getvalue().splitlines()
        assert len(lines) == 1
        assert lines[0] == (
            "housesitter: housesitter: config_invalid: "
            "housesitter.dashboard.port: port must be an integer 1..65535"
        )

    def test_start_lines_and_clean_exit(self, tmp_path, monkeypatch):
        seed.write_test_config(
            tmp_path, server_port=1,
            dashboard={"bind": "127.0.0.1", "port": 8080},
        )
        calls: list = []
        monkeypatch.setattr(
            serve_mod.StatusServer, "serve_forever",
            lambda self, **kwargs: calls.append(kwargs),
        )
        out, err = io.StringIO(), io.StringIO()
        code = cli_main(
            ["serve"], env={"HOME": str(tmp_path)},
            stdout=out, stderr=err,
            registry=Registry.from_classes([UniFiWifi]),
        )
        assert code == 0
        assert out.getvalue().splitlines() == [
            "serving the status page on http://127.0.0.1:8080/ (read-only)"
        ]
        assert calls

    def test_lan_bind_warns(self, tmp_path, monkeypatch):
        seed.write_test_config(
            tmp_path, server_port=1,
            dashboard={"bind": "0.0.0.0", "port": 8080},
        )
        monkeypatch.setattr(
            serve_mod.StatusServer, "serve_forever", lambda self, **kw: None
        )
        out, err = io.StringIO(), io.StringIO()
        code = cli_main(
            ["serve"], env={"HOME": str(tmp_path)},
            stdout=out, stderr=err,
            registry=Registry.from_classes([UniFiWifi]),
        )
        assert code == 0
        lines = out.getvalue().splitlines()
        assert lines[0] == (
            "serving the status page on http://0.0.0.0:8080/ (read-only)"
        )
        assert "MACs" in lines[1]


# -- packaging -----------------------------------------------------------------------


WHEEL_TOOLS = ("pip", "setuptools", "wheel", "venv", "ensurepip")


@pytest.fixture(scope="module")
def built_wheel(tmp_path_factory):
    """Build the wheel once and install it into a fresh venv once."""
    return build_and_install_wheel(tmp_path_factory.mktemp("wheel"))


def build_and_install_wheel(base):
    """Build the wheel into ``base`` and install it into a fresh venv.

    Skips only when the build tooling itself is missing (pip, setuptools
    or wheel not importable, or venv/ensurepip unavailable), and fails
    instead when HOUSESITTER_REQUIRE_TEST_TOOLS=1 demands it. Any build
    or install failure once tooling is present fails the test: a broken
    package must never show up as skipped tests and a green run. Checks
    on what the wheel contains or how it runs belong in the tests.
    """
    missing = [
        mod for mod in WHEEL_TOOLS if importlib.util.find_spec(mod) is None
    ]
    if missing:
        require_test_tool(
            False,
            "wheel build tooling unavailable: missing " + ", ".join(missing),
        )
    try:
        proc = subprocess.run(
            # Offline: build with the dev venv's own setuptools and
            # wheel (pinned in the dev extra), never fetching from PyPI.
            [sys.executable, "-m", "pip", "wheel", ".", "--no-deps",
             "--no-build-isolation", "--no-index", "-w", str(base)],
            cwd=str(ROOT),
            capture_output=True,
            timeout=300,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        pytest.fail(f"wheel build failed: {exc}")
    fail_on_proc_error(proc, "wheel build")
    wheels = list(base.glob("*.whl"))
    assert len(wheels) == 1
    venv = base / "fresh"
    try:
        subprocess.run(
            [sys.executable, "-m", "venv", str(venv)],
            check=True, capture_output=True, timeout=120,
        )
        subprocess.run(
            [str(venv / "bin" / "pip"), "install", "--no-index",
             str(wheels[0])],
            check=True, capture_output=True, timeout=180,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        pytest.fail(f"fresh-venv install failed: {exc}")
    except subprocess.CalledProcessError as exc:
        fail_on_proc_error(exc, "fresh-venv install")
    return wheels[0], venv


class TestBuiltWheelPrerequisites:
    """Pin when the packaging fixture skips and when it fails.

    ``subprocess.run`` and ``find_spec`` are faked, so nothing is built.
    """

    VAR = "HOUSESITTER_REQUIRE_TEST_TOOLS"

    @staticmethod
    def _missing(monkeypatch, name):
        real = importlib.util.find_spec
        monkeypatch.setattr(
            importlib.util, "find_spec",
            lambda mod, *a: None if mod == name else real(mod, *a),
        )

    @staticmethod
    def _run_never(*_a, **_k):
        raise AssertionError("nothing may run when tooling is missing")

    @pytest.mark.parametrize("tool", WHEEL_TOOLS)
    def test_missing_tool_skips_by_default(self, monkeypatch, tmp_path, tool):
        monkeypatch.delenv(self.VAR, raising=False)
        self._missing(monkeypatch, tool)
        monkeypatch.setattr(subprocess, "run", self._run_never)
        with pytest.raises(pytest.skip.Exception, match=tool):
            build_and_install_wheel(tmp_path)

    @pytest.mark.parametrize("tool", WHEEL_TOOLS)
    def test_missing_tool_fails_when_required(self, monkeypatch, tmp_path, tool):
        monkeypatch.setenv(self.VAR, "1")
        self._missing(monkeypatch, tool)
        monkeypatch.setattr(subprocess, "run", self._run_never)
        with expect_failure(match=tool):
            build_and_install_wheel(tmp_path)

    def test_failed_build_fails_even_by_default(self, monkeypatch, tmp_path):
        monkeypatch.delenv(self.VAR, raising=False)
        monkeypatch.setattr(
            subprocess, "run",
            lambda args, **_k: subprocess.CompletedProcess(
                args, 1, b"", b"error: bad pyproject"),
        )
        with expect_failure(match="bad pyproject"):
            build_and_install_wheel(tmp_path)

    def test_build_that_cannot_start_fails(self, monkeypatch, tmp_path):
        monkeypatch.delenv(self.VAR, raising=False)

        def boom(*_a, **_k):
            raise OSError("exec failed")

        monkeypatch.setattr(subprocess, "run", boom)
        with expect_failure(match="exec failed"):
            build_and_install_wheel(tmp_path)

    def test_failed_install_fails_even_by_default(self, monkeypatch, tmp_path):
        monkeypatch.delenv(self.VAR, raising=False)

        def fake_run(args, **kwargs):
            if "wheel" in args:
                (tmp_path / "housesitter-0-py3-none-any.whl").write_bytes(b"")
                return subprocess.CompletedProcess(args, 0, b"", b"")
            if "install" in args:
                raise subprocess.CalledProcessError(
                    1, args, stderr=b"no matching distribution")
            return subprocess.CompletedProcess(args, 0, b"", b"")

        monkeypatch.setattr(subprocess, "run", fake_run)
        with expect_failure(match="no matching"):
            build_and_install_wheel(tmp_path)


class TestPackaging:
    EXPECTED_WEB = ("status.css",)

    def test_wheel_ships_web_files(self, built_wheel):
        import zipfile

        wheel, venv = built_wheel
        names = set(zipfile.ZipFile(wheel).namelist())
        for leaf in self.EXPECTED_WEB:
            assert f"housesitter/web/{leaf}" in names
        shipped_web = {n for n in names if n.startswith("housesitter/web/")}
        assert shipped_web == {f"housesitter/web/{leaf}" for leaf in self.EXPECTED_WEB}
        # A wheel install in a fresh venv finds the files at runtime.
        probe = subprocess.run(
            [str(venv / "bin" / "python"), "-c",
             "from housesitter.core.serve import web_dir,"
             " load_static_files;"
             " print(sorted(load_static_files(web_dir())))"],
            capture_output=True, timeout=60,
        )
        assert probe.returncode == 0, probe.stderr.decode()[-500:]
        found = probe.stdout.decode()
        for leaf in self.EXPECTED_WEB:
            assert f"'/{leaf}'" in found
        # The editable install under test finds them too.
        table = serve_mod.load_static_files(serve_mod.web_dir())
        assert sorted(table) == sorted(f"/{leaf}" for leaf in self.EXPECTED_WEB)

    def test_wheel_ships_module_skill_md(self, built_wheel, tmp_path):
        import zipfile

        wheel, venv = built_wheel
        names = set(zipfile.ZipFile(wheel).namelist())
        # Every module directory that carries a SKILL.md must ship it:
        # otherwise `housesitter describe` warns "SKILL.md ... is missing"
        # and Muse never gets the module guide.
        expected = {
            f"housesitter/modules/{d.name}/SKILL.md"
            for d in (ROOT / "src" / "housesitter" / "modules").iterdir()
            if (d / "SKILL.md").is_file()
        }
        assert expected, "no module SKILL.md found in the source tree"
        # The core setup guide ships the same way: describe returns it
        # as data.setup_skill instead of a "SKILL.md ... is missing"
        # warning for housesitter.
        core_skill = ROOT / "src" / "housesitter" / "core" / "SKILL.md"
        assert core_skill.is_file(), "no core SKILL.md found in the source tree"
        expected.add("housesitter/core/SKILL.md")
        assert expected <= names, f"missing from the wheel: {sorted(expected - names)}"
        # A wheel install in a fresh venv describes the skill, not a
        # "missing" warning. A failing describe fails the test.
        home = tmp_path / "fresh-home"
        home.mkdir()
        probe = subprocess.run(
            [str(venv / "bin" / "housesitter"), "describe"],
            capture_output=True, timeout=60,
            env={"HOME": str(home), "PATH": os.environ["PATH"]},
        )
        assert probe.returncode == 0, probe.stderr.decode()[-500:]
        envelope = json.loads(probe.stdout.decode())
        warnings = envelope.get("warnings", [])
        assert not any("SKILL.md" in w for w in warnings), warnings
        modules = {m["id"]: m for m in envelope["data"]["modules"]}
        skill = modules["unifi_wifi"]["skill"]
        assert skill, "installed describe has no unifi_wifi skill text"
        source = (
            ROOT / "src" / "housesitter" / "modules"
            / "unifi_wifi" / "SKILL.md"
        ).read_text(encoding="utf-8")
        assert source[:200] in skill
        setup_skill = envelope["data"]["setup_skill"]
        assert setup_skill, "installed describe has no setup guide text"
        core_source = (
            ROOT / "src" / "housesitter" / "core" / "SKILL.md"
        ).read_text(encoding="utf-8")
        assert core_source[:200] in setup_skill


# -- review findings (adversarial review of #14) -----------------------------


def _raw_bytes(url: str, payload: bytes) -> bytes:
    import socket as _socket
    from urllib.parse import urlsplit as _urlsplit

    parts = _urlsplit(url)
    with _socket.create_connection((parts.hostname, parts.port), timeout=5) as conn:
        conn.sendall(payload)
        chunks = []
        while True:
            try:
                block = conn.recv(65536)
            except _socket.timeout:
                break
            if not block:
                break
            chunks.append(block)
    return b"".join(chunks)


@pytest.mark.parametrize(
    "payload", [
        b"GET GIBBERISH\r\n\r\n",
        b"GET / HTTP/9.9\r\n\r\n",
        b"GET /\r\n\r\n",
        # A request target urlsplit cannot parse (invalid IPv6 in
        # absolute form) must still get a headed error, not a dropped
        # connection with a traceback on stderr.
        b"GET http://[/ HTTP/1.1\r\nHost: 127.0.0.1\r\n"
        b"Connection: close\r\n\r\n",
        b"HEAD http://[/ HTTP/1.1\r\nHost: 127.0.0.1\r\n"
        b"Connection: close\r\n\r\n",
    ]
)
def test_malformed_requests_still_carry_security_headers(live, payload, capfd):
    capfd.readouterr()
    reply = _raw_bytes(live, payload)
    head = reply.split(b"\r\n\r\n", 1)[0].decode("latin-1")
    assert head.startswith("HTTP/1."), reply[:80]
    assert "Cache-Control: no-store" in head
    assert "X-Content-Type-Options: nosniff" in head
    assert "Content-Security-Policy: " + serve_mod.CSP in head
    assert "Content-Type: text/plain" in head
    assert "Traceback" not in capfd.readouterr().err


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_malformed_request_target_is_400(live, method):
    reply = _raw_bytes(
        live,
        f"{method} http://[/ HTTP/1.1\r\nHost: 127.0.0.1\r\n"
        "Connection: close\r\n\r\n".encode("latin-1"),
    )
    head, _, body = reply.partition(b"\r\n\r\n")
    status_line = head.decode("latin-1").split("\r\n")[0]
    assert status_line.split(" ")[1] == "400", reply[:80]
    assert body == (b"" if method == "HEAD" else b"bad request")


@pytest.mark.parametrize(
    ("header", "bind", "allowed", "ok"),
    [
        ("[2001:db8::5]:8080", "0.0.0.0", {"2001:db8::5"}, True),
        ("[2001:db8::5]", "::", {"[2001:db8::5]"}, True),
        ("[::]:8080", "::", set(), True),
        ("[2001:db8::6]:8080", "::", {"2001:db8::5"}, False),
        ("2001:db8::5", "::", {"2001:db8::5"}, True),
    ],
)
def test_ipv6_hosts_compare_without_brackets(header, bind, allowed, ok):
    assert serve_mod.host_allowed([header], bind, frozenset(allowed)) is ok


def test_request_log_hides_userinfo_and_is_capped(live, capfd):
    capfd.readouterr()
    _raw_bytes(
        live,
        b"GET http://user:PLANTED-SECRET-log@127.0.0.1/?"
        + b"q" * 5000
        + b" HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n",
    )
    err = capfd.readouterr().err
    assert "PLANTED-SECRET-log" not in err
    assert err.strip(), "the request is still logged"
    assert all(len(line) <= 500 for line in err.splitlines())


def test_every_source_package_is_listed_for_packaging():
    """pyproject lists packages explicitly (web/ is mapped in): a new
    package under src/ must be added there, or it would silently not ship."""
    import re as _re

    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    block = _re.search(r"packages = \[(.*?)\]", text, _re.S).group(1)
    listed = set(_re.findall(r'"([a-z_.]+)"', block))
    src = ROOT / "src"
    found = {
        ".".join(init.parent.relative_to(src).parts)
        for init in src.rglob("__init__.py")
    }
    assert found <= listed, sorted(found - listed)
    assert "housesitter.web" in listed
