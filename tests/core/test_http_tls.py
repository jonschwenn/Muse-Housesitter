"""TLS tests for core/http.py: pins, CA files, and insecure mode.

Every test mints its own throwaway self-signed cert with the ``openssl``
CLI and serves it from an in-process server on 127.0.0.1. No key
material is committed. When ``openssl`` is not on PATH, these tests
skip with a clear reason, or fail when ``HOUSESITTER_REQUIRE_TEST_TOOLS=1``
(set in CI).
"""

from __future__ import annotations

import pytest

from housesitter.core.http import (
    Allow,
    Client,
    TlsConfig,
    UpstreamError,
)

from .helpers import Canned, ScriptedServer, canned_handler, generate_cert

ALLOW = [Allow("GET", r"/stat/sta")]


@pytest.fixture
def cert(tmp_path):
    return generate_cert(tmp_path)


def tls_client(server, tls):
    return Client("https", "127.0.0.1", server.port, ALLOW, tls=tls,
                  default_timeout_s=5)


def test_system_verification_rejects_self_signed(cert):
    cert_path, _, _ = cert
    routes = {("GET", "/stat/sta"): Canned(body=b"{}")}
    with ScriptedServer(canned_handler(routes), tls_cert=cert_path,
                        tls_key=cert[1]) as server:
        with tls_client(server, TlsConfig()) as client:
            with pytest.raises(UpstreamError) as excinfo:
                client.request("GET", "/stat/sta")
    assert excinfo.value.code == "upstream_tls"


def test_ca_file_verifies_the_throwaway_cert(cert):
    cert_path, key_path, _ = cert
    routes = {("GET", "/stat/sta"): Canned(body=b'{"ok": true}')}
    with ScriptedServer(canned_handler(routes), tls_cert=cert_path,
                        tls_key=key_path) as server:
        with tls_client(server, TlsConfig(ca_file=cert_path)) as client:
            response = client.request("GET", "/stat/sta")
    assert response.json() == {"ok": True}


def test_ca_file_with_wrong_server_hostname_fails(cert):
    cert_path, key_path, _ = cert
    routes = {("GET", "/stat/sta"): Canned(body=b"{}")}
    with ScriptedServer(canned_handler(routes), tls_cert=cert_path,
                        tls_key=key_path) as server:
        tls = TlsConfig(ca_file=cert_path, server_hostname="wrong-host-example")
        with tls_client(server, tls) as client:
            with pytest.raises(UpstreamError) as excinfo:
                client.request("GET", "/stat/sta")
    assert excinfo.value.code == "upstream_tls"


def test_correct_pin_sends_the_request(cert):
    cert_path, key_path, pin = cert
    routes = {("GET", "/stat/sta"): Canned(body=b"{}")}
    with ScriptedServer(canned_handler(routes), tls_cert=cert_path,
                        tls_key=key_path) as server:
        tls = TlsConfig(fingerprint_sha256=":".join(
            pin[i:i + 2] for i in range(0, len(pin), 2)).upper())
        with tls_client(server, tls) as client:
            assert client.request("GET", "/stat/sta").status == 200
    assert [request.target for request in server.requests] == ["/stat/sta"]


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_wrong_pin_sends_zero_request_bytes(cert, method):
    cert_path, key_path, pin = cert
    wrong = ("0" if pin[0] != "0" else "1") + pin[1:]
    routes = {}
    allow = [Allow("GET", r"/stat/sta"), Allow("POST", r"/api/auth/login")]
    with ScriptedServer(canned_handler(routes), tls_cert=cert_path,
                        tls_key=key_path) as server:
        tls = TlsConfig(fingerprint_sha256=wrong)
        client = Client("https", "127.0.0.1", server.port, allow, tls=tls,
                        default_timeout_s=5)
        with client:
            with pytest.raises(UpstreamError) as excinfo:
                if method == "GET":
                    client.request("GET", "/stat/sta")
                else:
                    client.request(
                        "POST", "/api/auth/login",
                        headers={"Authorization": "Bearer PLANTED-SECRET-pin-1"},
                        body=b'{"password": "PLANTED-SECRET-pin-2"}',
                    )
    assert excinfo.value.code == "upstream_tls"
    assert server.requests == []
    assert server.peer_bytes and all(data == b"" for data in server.peer_bytes)


def test_insecure_mode_is_explicit_and_works(cert):
    cert_path, key_path, _ = cert
    routes = {("GET", "/stat/sta"): Canned(body=b"{}")}
    with ScriptedServer(canned_handler(routes), tls_cert=cert_path,
                        tls_key=key_path) as server:
        with tls_client(server, TlsConfig(insecure=True)) as client:
            assert client.request("GET", "/stat/sta").status == 200


def test_insecure_is_off_by_default():
    assert TlsConfig().insecure is False


@pytest.mark.parametrize(
    "kwargs",
    [
        {"insecure": True, "fingerprint_sha256": "ab" * 32},
        {"insecure": True, "ca_file": "/tmp/cert.pem"},
        {"fingerprint_sha256": "not-hex"},
        {"fingerprint_sha256": "ab" * 31},
        {"server_hostname": "x", "insecure": True},
        {"server_hostname": "x", "fingerprint_sha256": "ab" * 32},
    ],
)
def test_invalid_tls_configs_are_rejected(kwargs):
    with pytest.raises(ValueError):
        TlsConfig(**kwargs)


# -- presented_certificate_sha256 (doctor --check) ------------------------------


def _colon(pin):
    return ":".join(pin[i:i + 2] for i in range(0, len(pin), 2)).upper()


def test_presented_fingerprint_matches_leaf_and_sends_no_bytes(cert):
    from housesitter.core.http import presented_certificate_sha256

    cert_path, key_path, pin = cert
    with ScriptedServer(canned_handler({}), tls_cert=cert_path,
                        tls_key=key_path) as server:
        got = presented_certificate_sha256("127.0.0.1", server.port, timeout_s=5)
    assert got == _colon(pin)
    # Handshake only: no HTTP request and no application bytes at all.
    assert server.requests == []
    assert server.peer_bytes and all(data == b"" for data in server.peer_bytes)


def test_presented_fingerprint_with_server_hostname(cert):
    from housesitter.core.http import presented_certificate_sha256

    cert_path, key_path, pin = cert
    with ScriptedServer(canned_handler({}), tls_cert=cert_path,
                        tls_key=key_path) as server:
        got = presented_certificate_sha256(
            "127.0.0.1", server.port, server_hostname="localhost", timeout_s=5)
    assert got == _colon(pin)


def test_presented_fingerprint_plain_http_is_tls_error():
    from housesitter.core.http import presented_certificate_sha256

    routes = {("GET", "/"): Canned(body=b"{}")}
    with ScriptedServer(canned_handler(routes)) as server:
        with pytest.raises(UpstreamError) as excinfo:
            presented_certificate_sha256("127.0.0.1", server.port, timeout_s=5)
    assert excinfo.value.code == "upstream_tls"
    assert excinfo.value.__context__ is None
    assert server.requests == []


def test_presented_fingerprint_refused_is_unreachable():
    import socket as socket_mod

    from housesitter.core.http import presented_certificate_sha256

    probe = socket_mod.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    with pytest.raises(UpstreamError) as excinfo:
        presented_certificate_sha256("127.0.0.1", port, timeout_s=5)
    assert excinfo.value.code == "upstream_unreachable"


def test_presented_fingerprint_silent_server_times_out_within_bound():
    import socket as socket_mod
    import time

    from housesitter.core.http import presented_certificate_sha256

    # Accepts TCP but never answers the ClientHello.
    listener = socket_mod.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    try:
        start = time.monotonic()
        with pytest.raises(UpstreamError) as excinfo:
            presented_certificate_sha256(
                "127.0.0.1", listener.getsockname()[1], timeout_s=0.5)
        elapsed = time.monotonic() - start
    finally:
        listener.close()
    assert excinfo.value.code == "timeout"
    assert elapsed < 3.0


@pytest.mark.parametrize(
    "host, port, kwargs",
    [
        ("", 443, {}),
        ("a/b", 443, {}),
        ("user@host", 443, {}),
        ("host\r\n", 443, {}),
        ("127.0.0.1", 0, {}),
        ("127.0.0.1", 70000, {}),
        ("127.0.0.1", True, {}),
        ("127.0.0.1", 443, {"server_hostname": ""}),
        ("127.0.0.1", 443, {"server_hostname": "bad\x00name"}),
        # Names are refused: the probe never runs a name lookup.
        ("localhost", 443, {}),
        ("console.example", 443, {}),
        ("127.0.0.1:443", 443, {}),
        ("[::1]", 443, {}),
        ("127.0.0.1", 443, {"timeout_s": True}),
        ("127.0.0.1", 443, {"timeout_s": "1"}),
    ],
)
def test_presented_fingerprint_rejects_bad_targets(host, port, kwargs):
    from housesitter.core.http import presented_certificate_sha256

    kwargs = dict({"timeout_s": 1}, **kwargs)
    with pytest.raises(ValueError):
        presented_certificate_sha256(host, port, **kwargs)


@pytest.mark.parametrize("timeout_s", [0, -1, float("nan")])
def test_presented_fingerprint_needs_time_left(timeout_s):
    from housesitter.core.http import presented_certificate_sha256

    with pytest.raises(UpstreamError) as excinfo:
        presented_certificate_sha256("127.0.0.1", 443, timeout_s=timeout_s)
    assert excinfo.value.code == "timeout"


def test_presented_fingerprint_refuses_infinite_timeout():
    from housesitter.core.http import presented_certificate_sha256

    with pytest.raises(ValueError):
        presented_certificate_sha256("127.0.0.1", 443, timeout_s=float("inf"))


def test_presented_fingerprint_never_resolves_names(cert, monkeypatch):
    import socket as socket_mod

    from housesitter.core.http import presented_certificate_sha256

    def no_lookup(*args, **kwargs):
        raise AssertionError("name lookup attempted")

    cert_path, key_path, pin = cert
    with ScriptedServer(canned_handler({}), tls_cert=cert_path,
                        tls_key=key_path) as server:
        monkeypatch.setattr(socket_mod, "getaddrinfo", no_lookup)
        monkeypatch.setattr(socket_mod, "gethostbyname", no_lookup)
        got = presented_certificate_sha256(
            "127.0.0.1", server.port, server_hostname="console.example",
            timeout_s=5)
    assert got == _colon(pin)


def test_presented_fingerprint_ipv6_loopback(cert):
    import socket as socket_mod
    import ssl
    import threading

    from housesitter.core.http import presented_certificate_sha256

    cert_path, key_path, pin = cert
    try:
        listener = socket_mod.socket(socket_mod.AF_INET6, socket_mod.SOCK_STREAM)
        listener.bind(("::1", 0))
    except OSError:
        pytest.skip("no IPv6 loopback here")
    listener.listen(1)
    listener.settimeout(5)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    seen = []

    def serve():
        try:
            raw, _ = listener.accept()
        except OSError:
            return
        context.sni_callback = lambda sock, name, ctx: seen.append(name)
        try:
            with context.wrap_socket(raw, server_side=True) as tls:
                tls.settimeout(2)
                try:
                    tls.recv(1)
                except OSError:
                    pass
        except (OSError, ssl.SSLError):
            pass

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        got = presented_certificate_sha256(
            "::1", listener.getsockname()[1], server_hostname="console.example",
            timeout_s=5)
    finally:
        thread.join(5)
        listener.close()
    assert got == _colon(pin)
    assert seen == ["console.example"]


def test_presented_fingerprint_bounds_a_connect_that_never_completes():
    import socket as socket_mod
    import time

    from housesitter.core.http import presented_certificate_sha256

    # A listener with a full accept queue drops new SYNs on Linux, so the
    # probe's connect hangs: the single deadline must still bound it.
    listener = socket_mod.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(0)
    port = listener.getsockname()[1]
    fillers = []
    try:
        for _ in range(4):
            filler = socket_mod.socket()
            filler.setblocking(False)
            try:
                filler.connect(("127.0.0.1", port))
            except (BlockingIOError, OSError):
                pass
            fillers.append(filler)
        time.sleep(0.1)
        start = time.monotonic()
        with pytest.raises(UpstreamError) as excinfo:
            presented_certificate_sha256("127.0.0.1", port, timeout_s=0.4)
        elapsed = time.monotonic() - start
    finally:
        for filler in fillers:
            filler.close()
        listener.close()
    # Either the connect hung (timeout) or the kernel accepted it and the
    # handshake hung (also timeout); both inside the one bound.
    assert excinfo.value.code == "timeout"
    assert elapsed < 1.5


def test_presented_fingerprint_dials_ipv6_scope(monkeypatch):
    from housesitter.core import http as http_mod

    dialled = []

    class _Sock:
        def __init__(self, family, kind):
            self.family = family

        def fileno(self):
            return -1

        def settimeout(self, value):
            pass

        def connect(self, address):
            dialled.append(address)
            raise OSError("no route")

        def close(self):
            pass

    monkeypatch.setattr(http_mod.socket, "socket", _Sock)
    with pytest.raises(UpstreamError) as excinfo:
        http_mod.presented_certificate_sha256(
            "2001:db8::1", 8443, scope_id=3, timeout_s=1)
    assert excinfo.value.code == "upstream_unreachable"
    assert dialled == [("2001:db8::1", 8443, 0, 3)]


@pytest.mark.parametrize("scope_id", [-1, 2**32, True, "3", 1.5])
def test_presented_fingerprint_rejects_bad_scope(scope_id):
    from housesitter.core.http import presented_certificate_sha256

    with pytest.raises(ValueError):
        presented_certificate_sha256(
            "2001:db8::1", 443, scope_id=scope_id, timeout_s=1)


def test_client_reports_peer_with_scope_only_to_a_sink():
    from housesitter.core.http import Client, TlsConfig

    class _Peer:
        def __init__(self, peer):
            self._peer = peer

        def getpeername(self):
            return self._peer

    client = Client("https", "2001:db8::1", 8443, ALLOW, tls=TlsConfig())
    # No sink: nothing is looked up or kept.
    client._record_peer(_Peer(("2001:db8::1", 8443, 0, 3)))
    seen = []
    client.peer_sink = seen.append
    client._record_peer(_Peer(("2001:db8::1", 8443, 0, 3)))
    client._record_peer(_Peer(("192.0.2.1", 443)))
    assert seen == [
        {"address": "2001:db8::1", "port": 8443, "scope_id": 3,
         "server_hostname": None},
        {"address": "192.0.2.1", "port": 443, "scope_id": 0,
         "server_hostname": None},
    ]


def test_context_records_peers_only_when_asked(cert):
    import time

    from housesitter import sdk
    from housesitter.core.context import ModuleContext

    class _Mod(sdk.Module):
        id = "demo_sensor"
        title = "Demo"
        version = "0.1.0"
        config = {}
        http_allow = (Allow("GET", r"/stat/sta"),)
        commands = ()

    cert_path, key_path, pin = cert
    routes = {("GET", "/stat/sta"): Canned(body=b"{}")}
    with ScriptedServer(canned_handler(routes), tls_cert=cert_path,
                        tls_key=key_path) as server:
        found = {}
        for flag in (False, True):
            ctx = ModuleContext(
                _Mod(), {}, secrets_dir="/nonexistent",
                deadline_monotonic=time.monotonic() + 10,
                record_https_peers=flag,
            )
            for _ in range(20):
                session = ctx.http(f"https://127.0.0.1:{server.port}",
                                   tls={"fingerprint_sha256": pin})
                session.get("/stat/sta")
                session.close()
            found[flag] = ctx.https_endpoints()
    assert found[False] == []
    assert found[True] == [{
        "address": "127.0.0.1", "port": server.port, "scope_id": 0,
        "server_hostname": None, "pin": pin,
    }]



def test_context_stores_at_most_sixteen_peers():
    import time

    from housesitter import sdk
    from housesitter.core.context import ModuleContext

    class _Mod(sdk.Module):
        id = "demo_sensor"
        title = "Demo"
        version = "0.1.0"
        config = {}
        http_allow = (Allow("GET", r"/stat/sta"),)
        commands = ()

    class _FakeClient:
        """Reports a new distinct peer on every request, like a real one."""

        count = 0

        def __init__(self, *args, **kwargs):
            self.peer_sink = None

        def request(self, *args, **kwargs):
            _FakeClient.count += 1
            if self.peer_sink is not None:
                self.peer_sink({"address": "192.0.2.1",
                                "port": 1000 + _FakeClient.count,
                                "scope_id": 0, "server_hostname": None})
            from housesitter.core.http import Response
            return Response(status=200, headers={}, body=b"{}")

        def close(self):
            pass

    ctx = ModuleContext(
        _Mod(), {}, secrets_dir="/nonexistent",
        deadline_monotonic=time.monotonic() + 10,
        client_factory=_FakeClient, record_https_peers=True,
    )
    for _ in range(17):
        session = ctx.http("https://192.0.2.1")
        session.get("/stat/sta")
        session.close()
    ports = [item["port"] for item in ctx.https_endpoints()]
    assert ports == list(range(1001, 1017))
