"""Tests for scripts/fake_feeds.py: the offline stand-in for named hosts."""

import importlib.util
import json
import re
import socket
from pathlib import Path

import pytest

from housesitter import sdk
from housesitter.core import http as http_core
from housesitter.core.context import ModuleContext

ROOT = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location(
    "fake_feeds", ROOT / "scripts" / "fake_feeds.py"
)
fake_feeds = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(fake_feeds)

HOST = "feeds-example.com"
_ALLOW = (
    sdk.Allow("GET", r"/feed-example", host=HOST),
    sdk.Allow("GET", r"/missing-example", host=HOST),
)


@pytest.fixture(autouse=True)
def _clean_stand_in():
    routes, real = fake_feeds._ROUTES, fake_feeds._REAL_CLIENT
    yield
    fake_feeds._ROUTES = routes
    fake_feeds._REAL_CLIENT = real


def _write_set(tmp_path, routes, name="demo", extra=None):
    feed_dir = tmp_path / "feeds"
    feed_dir.mkdir(exist_ok=True)
    doc = {"routes": routes, "installed": {}, "modules": {}}
    doc.update(extra or {})
    (feed_dir / f"{name}.json").write_text(json.dumps(doc))
    return feed_dir


def _client(routes, host=HOST, scheme="https", port=443):
    fake_feeds._ROUTES = routes
    return fake_feeds.StandInClient(scheme, host, port, allow=_ALLOW)


def test_listed_request_gets_the_fixture_answer(tmp_path):
    feed_dir = _write_set(
        tmp_path,
        [
            {
                "host": HOST,
                "path": "/feed-example",
                "status": 200,
                "body": '{"items": []}',
                "headers": {"ETag": '"abc-example"'},
            }
        ],
    )
    routes = fake_feeds.load_fixture_set(feed_dir, "demo")
    response = _client(routes).request("GET", "/feed-example")
    assert response.status == 200
    assert response.body == b'{"items": []}'
    assert response.headers == {"etag": '"abc-example"'}


def test_query_string_is_ignored_when_matching(tmp_path):
    feed_dir = _write_set(
        tmp_path,
        [
            {
                "host": HOST,
                "path": "/feed-example",
                "status": 200,
                "body": "{}",
            }
        ],
    )
    routes = fake_feeds.load_fixture_set(feed_dir, "demo")
    allow = (sdk.Allow("GET", r"/feed-example", host=HOST, allow_query=True),)
    fake_feeds._ROUTES = routes
    client = fake_feeds.StandInClient("https", HOST, 443, allow=allow)
    assert client.request("GET", "/feed-example?since=2026-01-01").status == 200


def test_no_match_answers_404(tmp_path):
    feed_dir = _write_set(
        tmp_path,
        [{"host": HOST, "path": "/feed-example", "status": 200, "body": "{}"}],
    )
    routes = fake_feeds.load_fixture_set(feed_dir, "demo")
    response = _client(routes).request("GET", "/missing-example")
    assert response.status == 404
    assert response.body == b""


def test_off_list_path_host_method_scheme_query_are_refused(tmp_path):
    feed_dir = _write_set(
        tmp_path,
        [
            {"host": HOST, "path": "/feed-example", "status": 200, "body": "{}"},
            {"host": "other-example.com", "path": "/feed-example", "status": 200,
             "body": "{}"},
        ],
    )
    routes = fake_feeds.load_fixture_set(feed_dir, "demo")
    client = _client(routes)
    with pytest.raises(http_core.NotAllowed):
        client.request("GET", "/elsewhere-example")
    other = _client(routes, host="other-example.com")
    with pytest.raises(http_core.NotAllowed):
        other.request("GET", "/feed-example")
    with pytest.raises(http_core.NotAllowed):
        client.request("POST", "/feed-example")
    plain = _client(routes, scheme="http", port=80)
    with pytest.raises(http_core.NotAllowed):
        plain.request("GET", "/feed-example")
    with pytest.raises(http_core.NotAllowed):
        client.request("GET", "/feed-example?since=2026-01-01")


def test_network_barrier_refuses_connections():
    real_socket, real_gai = socket.socket, socket.getaddrinfo
    try:
        fake_feeds.install_network_barrier()
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            with pytest.raises(AssertionError, match="network is disabled"):
                sock.connect(("192.0.2.1", 443))
            with pytest.raises(AssertionError, match="network is disabled"):
                sock.connect_ex(("192.0.2.1", 443))
        finally:
            sock.close()
        with pytest.raises(AssertionError, match="network is disabled"):
            socket.getaddrinfo("feeds-example.com", 443)
    finally:
        socket.socket, socket.getaddrinfo = real_socket, real_gai


@pytest.mark.parametrize("status", [304, 401, 403, 500])
def test_statuses_behave_as_with_the_real_client(status, tmp_path):
    from core.helpers import Canned, ScriptedServer, canned_handler

    routes = fake_feeds.load_fixture_set(
        _write_set(
            tmp_path,
            [{"host": HOST, "path": "/feed-example", "status": status,
              "body": "hello-example"}],
        ),
        "demo",
    )
    stand_in = _client(routes)
    handler = canned_handler({("GET", "/x"): Canned(status=status,
                                                   body=b"hello-example")})
    with ScriptedServer(handler) as server:
        real = http_core.Client(
            "http", "127.0.0.1", server.port, allow=[sdk.Allow("GET", r"/x")]
        )
        try:
            expected = real.request("GET", "/x")
            expected_error = None
        except http_core.UpstreamError as exc:
            expected, expected_error = None, exc
        try:
            actual = stand_in.request("GET", "/feed-example")
            actual_error = None
        except http_core.UpstreamError as exc:
            actual, actual_error = None, exc
    if expected_error is not None:
        assert actual_error is not None
        assert actual_error.code == expected_error.code
        assert actual_error.status == expected_error.status
        assert actual_error.message == expected_error.message
    else:
        assert actual_error is None
        assert actual.status == expected.status == status
        assert actual.body == expected.body == b"hello-example"


def test_redirect_raises_like_the_real_client(tmp_path):
    routes = fake_feeds.load_fixture_set(
        _write_set(
            tmp_path,
            [{"host": HOST, "path": "/feed-example", "status": 301,
              "body": "moved-example"}],
        ),
        "demo",
    )
    with pytest.raises(http_core.UpstreamError) as caught:
        _client(routes).request("GET", "/feed-example")
    assert caught.value.code == "upstream_unexpected"
    assert caught.value.status == 301
    assert caught.value.message == "unexpected redirect (status 301)"


def test_auth_statuses_reach_the_context_mapping(tmp_path):
    import time

    class FeedsProbe(sdk.Module):
        id = "feeds_probe"
        title = "Feeds probe (test only)"
        version = "0.1.0"
        config = {}
        http_allow = _ALLOW
        commands = ()

    routes = fake_feeds.load_fixture_set(
        _write_set(
            tmp_path,
            [{"host": HOST, "path": "/feed-example", "status": 403,
              "body": "denied-example"}],
        ),
        "demo",
    )
    fake_feeds._ROUTES = routes
    ctx = ModuleContext(
        FeedsProbe(),
        {},
        secrets_dir=tmp_path,
        deadline_monotonic=time.monotonic() + 60,
        client_factory=fake_feeds.StandInClient,
    )
    with ctx.http(f"https://{HOST}") as session:
        with pytest.raises(http_core.UpstreamError) as caught:
            session.get("/feed-example")
    assert caught.value.code == "upstream_auth"
    assert caught.value.status == 403


def test_days_ago_works_in_json_and_xml(tmp_path):
    feed_dir = _write_set(
        tmp_path,
        [
            {
                "host": HOST,
                "path": "/feed-example",
                "status": 200,
                "body": '{"published": "{days_ago:0}", "old": "{days_ago:30}"}',
            },
            {
                "host": HOST,
                "path": "/missing-example",
                "status": 200,
                "body": "<feed><updated>{days_ago:1}</updated></feed>",
            },
        ],
    )
    routes = fake_feeds.load_fixture_set(feed_dir, "demo")
    client = _client(routes)
    payload = json.loads(client.request("GET", "/feed-example").body.decode())
    assert payload == {
        "published": fake_feeds.midnight_utc(0),
        "old": fake_feeds.midnight_utc(30),
    }
    assert re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T00:00:00Z", payload["published"]
    )
    xml = client.request("GET", "/missing-example").body.decode()
    assert xml == f"<feed><updated>{fake_feeds.midnight_utc(1)}</updated></feed>"


def test_date_ago_gives_the_date_alone():
    text = fake_feeds.apply_days_ago('["{date_ago:3}", "{days_ago:3}"]')
    date, stamp = json.loads(text)
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", date)
    assert stamp == date + "T00:00:00Z"


def test_days_ago_works_from_a_body_file(tmp_path):
    feed_dir = tmp_path / "feeds"
    feed_dir.mkdir()
    (feed_dir / "feed.xml").write_text("<feed><updated>{days_ago:2}</updated></feed>")
    (feed_dir / "demo.json").write_text(
        json.dumps(
            {
                "routes": [
                    {
                        "host": HOST,
                        "path": "/feed-example",
                        "status": 200,
                        "body_file": "feed.xml",
                    }
                ],
                "installed": {},
                "modules": {},
            }
        )
    )
    routes = fake_feeds.load_fixture_set(feed_dir, "demo")
    xml = _client(routes).request("GET", "/feed-example").body.decode()
    assert xml == f"<feed><updated>{fake_feeds.midnight_utc(2)}</updated></feed>"


def test_output_is_exactly_the_cli_output(tmp_path, capsys):
    import io

    from housesitter.core import cli as cli_mod

    real_client, real_socket, real_gai = (
        http_core.Client,
        socket.socket,
        socket.getaddrinfo,
    )
    feed_dir = _write_set(tmp_path, [])
    try:
        code = fake_feeds.main(["--fixture-dir", str(feed_dir), "--set", "demo", "--"])
        out, err = capsys.readouterr()
        assert code == 0
        direct_out = io.StringIO()
        direct_err = io.StringIO()
        direct = cli_mod.main([], stdout=direct_out, stderr=direct_err)
        assert direct == 0
    finally:
        http_core.Client = real_client
        socket.socket = real_socket
        socket.getaddrinfo = real_gai
        fake_feeds._ROUTES, fake_feeds._REAL_CLIENT = [], None
    assert out == direct_out.getvalue()
    assert err == direct_err.getvalue() == ""


def test_unknown_fixture_set_is_refused(tmp_path, capsys):
    feed_dir = tmp_path / "feeds"
    feed_dir.mkdir()
    code = fake_feeds.main(
        ["--fixture-dir", str(feed_dir), "--set", "missing", "--", "--version"]
    )
    out, err = capsys.readouterr()
    assert code == 2
    assert out == ""
    assert "unknown fixture set" in err


@pytest.mark.parametrize("name", ["../escape", "a/b", "", "has space", None, 42])
def test_bad_set_names_are_refused(tmp_path, name):
    with pytest.raises(fake_feeds.FixtureError, match="unknown fixture set"):
        fake_feeds.load_fixture_set(tmp_path, name)


def test_missing_separator_is_refused(capsys):
    assert fake_feeds.main(["--version"]) == 2
    assert "usage" in capsys.readouterr().err


BAD_ROUTES = [
    ("not-an-object", ["nope"]),
    ("unknown-key", [{"host": HOST, "path": "/x", "status": 200, "body": "",
                      "method": "GET"}]),
    ("missing-path", [{"host": HOST, "status": 200, "body": ""}]),
    ("empty-host", [{"host": "", "path": "/x", "status": 200, "body": ""}]),
    ("relative-path", [{"host": HOST, "path": "x", "status": 200, "body": ""}]),
    ("bad-status", [{"host": HOST, "path": "/x", "status": 99, "body": ""}]),
    ("bool-status", [{"host": HOST, "path": "/x", "status": True, "body": ""}]),
    ("both-bodies", [{"host": HOST, "path": "/x", "status": 200, "body": "",
                      "body_file": "f"}]),
    ("no-body", [{"host": HOST, "path": "/x", "status": 200}]),
    ("body-not-a-string", [{"host": HOST, "path": "/x", "status": 200,
                             "body": 42}]),
    ("body-file-missing", [{"host": HOST, "path": "/x", "status": 200,
                             "body_file": "gone.xml"}]),
    ("body-file-escapes", [{"host": HOST, "path": "/x", "status": 200,
                             "body_file": "../gone.xml"}]),
    ("headers-not-an-object", [{"host": HOST, "path": "/x", "status": 200,
                                 "body": "", "headers": []}]),
]


@pytest.mark.parametrize("routes", [item[1] for item in BAD_ROUTES],
                         ids=[item[0] for item in BAD_ROUTES])
def test_bad_routes_are_refused(tmp_path, routes):
    feed_dir = _write_set(tmp_path, routes)
    with pytest.raises(fake_feeds.FixtureError):
        fake_feeds.load_fixture_set(feed_dir, "demo")
