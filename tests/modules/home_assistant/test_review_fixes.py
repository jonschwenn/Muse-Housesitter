"""Regression tests for the gate 3 review of the home_assistant module.

Each test reproduces one finding: a token split by a character the
runner strips from labels, a cookie set by the first response being
sent with the second, and a token pasted into ``token_secret``.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core.helpers import Canned, ScriptedServer, canned_handler  # noqa: E402
from housesitter.core import http as http_core
from housesitter.core import runner
from housesitter.core.registry import Registry
from housesitter.modules.home_assistant import HomeAssistant

TOKEN = "PLANTED-SECRET-ha-review-0123456789"
CONFIG_BODY = json.dumps({"version": "2026.12.1", "time_zone": "Etc/UTC"}).encode()
STATES_BODY = json.dumps([
    {"entity_id": "sensor.demo_room_temperature", "state": "21.5",
     "attributes": {}, "last_changed": "2026-12-01T10:00:00Z"},
]).encode()
END = "2026-12-01T01:00:00Z"
HISTORY_PATH = (
    "/api/history/period/2026-12-01T00:00:00Z"
    "?filter_entity_id=sensor.demo_room_temperature"
    f"&end_time={END}&minimal_response&no_attributes"
)


class Home:
    def __init__(self, tmp_path, routes, token_secret="ha_token"):
        self.server = ScriptedServer(canned_handler(routes))
        self.home = tempfile.mkdtemp(dir=tmp_path)
        secrets = Path(self.home) / ".config" / "housesitter" / "secrets"
        secrets.mkdir(parents=True)
        secret = secrets / "ha_token"
        secret.write_text(TOKEN, encoding="utf-8")
        os.chmod(secret, 0o600)
        (Path(self.home) / ".config" / "housesitter" / "config.json").write_text(
            json.dumps({"modules": {"home_assistant": {
                "enabled": True,
                "base_url": f"https://192.0.2.1:{self.server.port}",
                "token_secret": token_secret,
                "tls": {},
            }}}),
            encoding="utf-8",
        )

    def factory(self, scheme, host, port, **kwargs):
        return http_core.Client(
            "http", "127.0.0.1", self.server.port,
            allow=kwargs.get("allow"),
            default_timeout_s=kwargs.get("default_timeout_s"),
        )

    def run(self, name, params):
        return runner.run_command(
            name, params, registry=Registry.from_classes([HomeAssistant]),
            env={"HOME": self.home}, client_factory=self.factory,
        )

    def data_files(self):
        root = Path(self.home) / ".local" / "share" / "housesitter"
        return [p for p in root.rglob("*") if p.is_file()] if root.is_dir() else []

    def close(self):
        self.server.close()


def _routes(config_headers=None):
    return {
        ("GET", "/api/config"): Canned(
            status=200, body=CONFIG_BODY, headers=config_headers or {}),
        ("GET", "/api/states"): Canned(status=200, body=STATES_BODY),
        ("GET", HISTORY_PATH): Canned(status=200, body=b"[]"),
    }


SPLIT_LABELS = [
    TOKEN[:10] + "\u200b" + TOKEN[10:],
    TOKEN[:10] + "\u202e" + TOKEN[10:],
    TOKEN[:10] + "\x00" + TOKEN[10:],
    "note: " + TOKEN[:5] + "\ufeff" + TOKEN[5:] + " end",
]


@pytest.mark.parametrize("label", SPLIT_LABELS)
@pytest.mark.parametrize("command,params", [
    ("snapshot", {}),
    ("history", {"entity_ids": ["sensor.demo_room_temperature"], "hours": 1,
                 "end_time": END}),
])
def test_label_token_hidden_by_stripped_character(tmp_path, label, command, params):
    home = Home(tmp_path, _routes())
    try:
        out = home.run(f"housesitter.home_assistant.{command}",
                       dict(params, label=label))
        assert out.envelope["ok"] is False
        assert out.envelope["error"]["code"] == "bad_params"
        assert home.server.requests == []
        text = json.dumps(out.envelope, ensure_ascii=False)
        assert TOKEN not in text
        for path in home.data_files():
            assert TOKEN not in path.read_text(encoding="utf-8", errors="replace")
        assert not any(p.name.startswith(("snapshot_", "history_"))
                       for p in home.data_files())
    finally:
        home.close()


def test_cookie_from_config_not_sent_with_states(tmp_path):
    home = Home(tmp_path, _routes(
        config_headers={"Set-Cookie": f"session={TOKEN}; Path=/"}))
    try:
        out = home.run("housesitter.home_assistant.snapshot", {})
        assert out.envelope["ok"] is True, out.envelope
        states = [r for r in home.server.requests if r.target == "/api/states"]
        assert len(states) == 1
        headers = {k.lower(): v for k, v in states[0].headers.items()}
        assert headers.get("authorization") == "Bearer " + TOKEN
        assert "cookie" not in headers
    finally:
        home.close()


# Home Assistant long-lived tokens are JSON web tokens of about 180
# characters, so a pasted token cannot pass the 64-character name rule.
PASTED = "PLANTED-SECRET." + "a" * 80 + "." + "b" * 80


@pytest.mark.parametrize("value", [
    PASTED, "x" * 65, "ha token", "../ha_token", "", ".hidden",
])
def test_token_secret_must_be_a_short_file_name(tmp_path, value):
    home = Home(tmp_path, _routes(), token_secret=value)
    try:
        out = home.run("housesitter.home_assistant.snapshot", {})
        assert out.envelope["ok"] is False
        assert out.envelope["error"]["code"] == "config_invalid"
        assert home.server.requests == []
        line = runner.format_error_line(out)
        if len(value) > 8:
            assert value not in json.dumps(out.envelope) and value not in line
    finally:
        home.close()


def test_token_secret_name_up_to_64_characters_ok(tmp_path):
    name = "h" * 64
    home = Home(tmp_path, _routes(), token_secret=name)
    try:
        secrets = Path(home.home) / ".config" / "housesitter" / "secrets"
        (secrets / "ha_token").rename(secrets / name)
        out = home.run("housesitter.home_assistant.snapshot", {})
        assert out.envelope["ok"] is True, out.envelope
    finally:
        home.close()
