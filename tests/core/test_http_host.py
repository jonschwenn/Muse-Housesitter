"""Pin host-pinned allow-lists: validation, enforcement, refused TLS."""

from __future__ import annotations

import json
import socket
import time
from datetime import datetime, timezone

import pytest

from housesitter import sdk
from housesitter.core.context import ModuleContext
from housesitter.core.http import Allow, Client, NotAllowed, TlsConfig, UpstreamError
from housesitter.core.registry import Registry

FEED = "feeds-example.com"
OTHER = "other-example.com"


@pytest.fixture()
def no_network(monkeypatch):
    """Explode on any socket or name lookup; return the attempt log.

    An allowed request tries to connect (proving it passed the
    allow-list) and fails with ``upstream_unreachable``; a refused one
    raises ``NotAllowed`` with the log still empty.
    """
    attempted: list = []

    def fake_socket(*args, **kwargs):
        attempted.append("socket")
        raise OSError("no real sockets in this test")

    def fake_getaddrinfo(*args, **kwargs):
        attempted.append("dns")
        raise socket.gaierror("no real DNS in this test")

    monkeypatch.setattr(socket, "socket", fake_socket)
    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    return attempted


def pinned(path="/feed", host=FEED, **kwargs):
    return Allow("GET", path, host=host, **kwargs)


def client_for(host, path="/feed", scheme="https", port=443, **kwargs):
    allow = kwargs.pop("allow", (pinned(path),))
    return Client(scheme, host, port, allow=allow, **kwargs)


class TestAllowHostValidation:
    @pytest.mark.parametrize(
        "host",
        [
            "feeds-example.com",
            "www.feeds-example.com",
            "a",
            "localhost",
            "a0-9.x9-y.example",
            "x" * 63 + ".example",
            "a." * 126 + "a",
        ],
    )
    def test_valid_hosts_accepted(self, host):
        assert len("a." * 126 + "a") == 253
        assert Allow("GET", r"/feed", host=host).host == host

    def test_no_host_by_default(self):
        assert Allow("GET", r"/feed").host is None

    @pytest.mark.parametrize(
        "host",
        [
            "",
            "FEEDS-EXAMPLE.COM",
            "Feeds-Example.com",
            "feeds-example.com.",
            ".example",
            "a..b",
            "-a.example",
            "a-.example",
            "a_.example",
            "*.example",
            "feeds-example.com:443",
            "user@example",
            "192.0.2.1",
            "2001:db8::1",
            "::1",
            "a b",
            "a/b",
            "a?b",
            "a#b",
            "münchen.example",
            "x" * 64 + ".example",
            "a" * 254,
            123,
            True,
            b"bytes",
        ],
    )
    def test_invalid_hosts_refused(self, host):
        with pytest.raises(ValueError, match="invalid allow-list host"):
            Allow("GET", r"/feed", host=host)


class TestHostEnforcement:
    def test_allowed_request_attempts_connection(self, no_network):
        client = client_for(FEED)
        with pytest.raises(UpstreamError) as exc:
            client.request("GET", "/feed")
        assert exc.value.code == "upstream_unreachable"
        assert no_network != []

    def test_refusal_message_names_no_host(self, no_network):
        client = client_for(OTHER)
        with pytest.raises(NotAllowed) as exc:
            client.request("GET", "/feed")
        assert str(exc.value) == "not allowed: GET /feed"
        assert no_network == []

    @pytest.mark.parametrize(
        "scheme,host,port",
        [
            ("https", OTHER, 443),
            ("https", FEED + ".evil-example", 443),
            ("https", "evil-" + FEED, 443),
            ("https", FEED + "x", 443),
            ("https", "x" + FEED, 443),
            ("http", FEED, 80),
            ("http", FEED, 443),
            ("https", FEED, 80),
            ("https", FEED, 8443),
            ("https", FEED + ".", 443),
            ("https", FEED.upper(), 443),
            ("https", "192.0.2.1", 443),
            ("https", "2001:db8::1", 443),
            ("https", "*.example", 443),
            ("https", "münchen.example", 443),
        ],
    )
    def test_wrong_binding_refused_without_network(
        self, no_network, scheme, host, port
    ):
        client = client_for(host, scheme=scheme, port=port)
        with pytest.raises(NotAllowed):
            client.request("GET", "/feed")
        assert no_network == []

    def test_off_list_path_on_right_host_refused(self, no_network):
        client = client_for(FEED)
        with pytest.raises(NotAllowed):
            client.request("GET", "/other")
        assert no_network == []

    @pytest.mark.parametrize(
        "target", ["/feed/../x", "/feed/%2e/x", "/feed?a=1"]
    )
    def test_path_checks_still_apply(self, no_network, target):
        client = client_for(FEED)
        with pytest.raises(NotAllowed):
            client.request("GET", target)
        assert no_network == []

    def test_write_method_on_right_host_refused(self, no_network):
        client = client_for(FEED)
        with pytest.raises(NotAllowed):
            client.request("POST", "/feed")
        assert no_network == []

    def test_allowed_query_on_right_host_attempts(self, no_network):
        client = Client(
            "https", FEED, 443,
            allow=(Allow("GET", r"/q", allow_query=True, host=FEED),),
        )
        with pytest.raises(UpstreamError) as exc:
            client.request("GET", "/q?a=1")
        assert exc.value.code == "upstream_unreachable"
        assert no_network != []

    def test_path_allowed_on_one_host_refused_on_another(self, no_network):
        allow = (
            Allow("GET", r"/from-a", host="a-example.com"),
            Allow("GET", r"/from-b", host="b-example.com"),
        )
        cross = Client("https", "b-example.com", 443, allow=allow)
        with pytest.raises(NotAllowed):
            cross.request("GET", "/from-a")
        assert no_network == []
        home = Client("https", "a-example.com", 443, allow=allow)
        with pytest.raises(UpstreamError) as exc:
            home.request("GET", "/from-a")
        assert exc.value.code == "upstream_unreachable"
        assert no_network != []

    def test_post_entry_with_host(self, no_network):
        allow = (Allow("POST", "/api/auth/login", host=FEED),)
        home = Client("https", FEED, 443, allow=allow)
        with pytest.raises(UpstreamError) as exc:
            home.request("POST", "/api/auth/login")
        assert exc.value.code == "upstream_unreachable"
        assert no_network != []
        before = len(no_network)
        away = Client("https", OTHER, 443, allow=allow)
        with pytest.raises(NotAllowed):
            away.request("POST", "/api/auth/login")
        assert len(no_network) == before

    def test_tuple_entry_with_host(self, no_network):
        allow = [("GET", "/feed", False, FEED)]
        home = Client("https", FEED, 443, allow=allow)
        with pytest.raises(UpstreamError):
            home.request("GET", "/feed")
        before = len(no_network)
        away = Client("https", OTHER, 443, allow=allow)
        with pytest.raises(NotAllowed):
            away.request("GET", "/feed")
        assert len(no_network) == before

    def test_hostless_entry_in_mixed_list_still_matches(self, no_network):
        # The registry refuses mixes for real modules; a directly
        # built client matches each entry on its own terms.
        allow = (
            Allow("GET", r"/pinned", host=FEED),
            Allow("GET", r"/open"),
        )
        client = Client("http", "127.0.0.1", 80, allow=allow)
        with pytest.raises(UpstreamError):
            client.request("GET", "/open")
        with pytest.raises(NotAllowed):
            client.request("GET", "/pinned")


class TestHostTlsRefused:
    @pytest.mark.parametrize(
        "options",
        [
            {"insecure": True},
            {"fingerprint_sha256": "ab" * 32},
            {"ca_file": "/nonexistent-example-ca.pem"},
            {"server_hostname": "other-example.com"},
        ],
    )
    def test_tls_options_refused_with_hosts(self, options):
        with pytest.raises(ValueError, match="names hosts"):
            Client(
                "https", FEED, 443, allow=(pinned(),),
                tls=TlsConfig(**options),
            )

    def test_inert_tls_options_allowed_with_hosts(self):
        Client("https", FEED, 443, allow=(pinned(),), tls=TlsConfig())
        Client(
            "https", FEED, 443, allow=(pinned(),),
            tls=TlsConfig(insecure=False),
        )

    def test_tls_options_allowed_without_hosts(self):
        allow = (Allow("GET", r"/feed"),)
        Client(
            "https", FEED, 443, allow=allow, tls=TlsConfig(insecure=True)
        )
        Client(
            "https", FEED, 443, allow=allow,
            tls=TlsConfig(fingerprint_sha256="ab" * 32),
        )


def _host_module():
    return type(
        "Module_hostmod",
        (sdk.Module,),
        {
            "id": "host_mod",
            "title": "Host Mod",
            "version": "0.1.0",
            "config": {},
            "http_allow": (Allow("GET", r"/feed", host=FEED),),
            "commands": (
                sdk.Command(
                    name="snapshot",
                    handler="snapshot",
                    description="Read demo sensors.",
                ),
            ),
            "snapshot": lambda self, ctx, params: sdk.Result(data={}),
        },
    )


class TestContextHost:
    def _context(self, tmp_path):
        return ModuleContext(
            _host_module()(),
            {},
            secrets_dir=tmp_path / "secrets",
            deadline_monotonic=time.monotonic() + 60,
        )

    def test_upper_case_base_allowed(self, tmp_path, no_network):
        ctx = self._context(tmp_path)
        session = ctx.http(f"https://{FEED.upper()}/")
        with pytest.raises(UpstreamError) as exc:
            session.get("/feed")
        assert exc.value.code == "upstream_unreachable"
        assert no_network != []

    def test_explicit_443_allowed(self, tmp_path, no_network):
        ctx = self._context(tmp_path)
        session = ctx.http(f"https://{FEED}:443/")
        with pytest.raises(UpstreamError) as exc:
            session.get("/feed")
        assert exc.value.code == "upstream_unreachable"
        assert no_network != []

    @pytest.mark.parametrize(
        "base",
        [
            f"https://{OTHER}/",
            f"http://{FEED}/",
            f"https://{FEED}:8443/",
            f"https://{FEED}./",
            "https://192.0.2.1/",
            "https://[2001:db8::1]/",
            "https://*.example/",
            "https://münchen.example/",
        ],
    )
    def test_wrong_base_refused_without_network(
        self, tmp_path, no_network, base
    ):
        ctx = self._context(tmp_path)
        session = ctx.http(base)
        with pytest.raises(NotAllowed):
            session.get("/feed")
        assert no_network == []

    @pytest.mark.parametrize(
        "base",
        [
            f"https://user@{FEED}/",
            "https:///",
            f"https://{FEED}/has-path",
            f"https://{FEED}/?q=1",
            "https://white space.example/",
        ],
    )
    def test_malformed_base_rejected(self, tmp_path, base):
        ctx = self._context(tmp_path)
        with pytest.raises(ValueError):
            ctx.http(base)

    @pytest.mark.parametrize(
        "options",
        [
            {"insecure": True},
            {"fingerprint_sha256": "ab" * 32},
            {"ca_file": "/nonexistent-example-ca.pem"},
            {"server_hostname": "other-example.com"},
        ],
    )
    def test_tls_options_refused(self, tmp_path, options):
        ctx = self._context(tmp_path)
        with pytest.raises(ValueError, match="names hosts"):
            ctx.http(f"https://{FEED}/", tls=options)


class TestStatusHostColumn:
    def test_host_shown_beside_path(self, tmp_path):
        from housesitter.core import status as status_mod
        from housesitter.core.config import load_config

        plain = type(
            "Module_plainmod",
            (sdk.Module,),
            {
                "id": "plain_mod",
                "title": "Plain Mod",
                "version": "0.1.0",
                "config": {},
                "http_allow": (Allow("GET", r"/api/status-example"),),
                "commands": (
                    sdk.Command(
                        name="snapshot",
                        handler="snapshot",
                        description="Read demo sensors.",
                    ),
                ),
                "snapshot": lambda self, ctx, params: sdk.Result(data={}),
            },
        )
        registry = Registry.from_classes([_host_module(), plain])
        home = tmp_path / "home"
        config_dir = home / ".config" / "housesitter"
        config_dir.mkdir(parents=True)
        (config_dir / "config.json").write_text(
            json.dumps({"modules": {"host_mod": {}, "plain_mod": {}}})
        )
        env = {"HOME": str(home)}
        config = load_config(registry, env=env)
        now = datetime(2026, 11, 4, 15, 15, 0, tzinfo=timezone.utc)
        code, html = status_mod.render(registry, config, env, "/", now)
        assert code == 200
        assert "<th>Host</th>" in html
        assert FEED in html
        assert "—" in html


@pytest.mark.parametrize(
    "host", ["127.1", "2130706433", "0x7f.1", "0x7f000001", "192.0.2.0x1"]
)
def test_legacy_numeric_addresses_are_not_names(host):
    # System resolvers read these as IPv4 addresses.
    with pytest.raises(ValueError):
        Allow("GET", r"/feed", host=host)
