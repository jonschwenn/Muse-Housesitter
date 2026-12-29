"""Pin describe and doctor output, findings, and skill handling."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import pytest

from housesitter import sdk
from housesitter.core import dropins as dropins_mod
from housesitter.core.builtins import CoreCommands
from housesitter.core.config import Config, ModuleConfig
from housesitter.core.registry import Registry


def make_module(module_id="demo_sensor", **overrides):
    attrs = {
        "id": module_id,
        "title": "Demo sensor",
        "version": "0.1.0",
        "config": {},
        "http_allow": (),
        "commands": (
            sdk.Command(
                name="snapshot",
                handler="snapshot",
                description="Read demo sensors.",
                fields=(sdk.Field("data.temperature_c", "number"),),
            ),
        ),
        "snapshot": lambda self, ctx, params: sdk.Result(data={}),
    }
    attrs.update(overrides)
    return type(f"Module_{module_id}", (sdk.Module,), attrs)


def make_config(tmp_path: Path, modules=None) -> Config:
    return Config(
        path=tmp_path / ".config" / "housesitter" / "config.json",
        secrets_dir=tmp_path / "secrets",
        identifiers="full",
        retention=500,
        modules=modules or {},
    )


def make_pkg(tmp_path: Path, monkeypatch, name: str, files: dict) -> str:
    pkgdir = tmp_path / name
    pkgdir.mkdir(exist_ok=True)
    (pkgdir / "__init__.py").write_text("")
    for filename, content in files.items():
        (pkgdir / filename).write_text(content)
    monkeypatch.syspath_prepend(str(tmp_path))
    import importlib

    importlib.import_module(name)
    return name


class TestDescribe:
    def run_describe(self, tmp_path, registry, config):
        impl = CoreCommands(registry, config, {"HOME": str(tmp_path)})
        return impl.describe(None, {})

    def test_lists_modules_and_core(self, tmp_path):
        module_cls = make_module()
        registry = Registry.from_classes([module_cls])
        config = make_config(
            tmp_path, {"demo_sensor": ModuleConfig(enabled=True, retention=500)}
        )
        result = self.run_describe(tmp_path, registry, config)
        (entry,) = result.data["modules"]
        assert entry["id"] == "demo_sensor"
        assert entry["title"] == "Demo sensor"
        assert entry["version"] == "0.1.0"
        assert entry["third_party"] is False
        assert entry["enabled"] is True
        assert entry["skill"] is None  # no SKILL.md next to the test module
        (command,) = entry["commands"]
        assert command["name"] == "housesitter.demo_sensor.snapshot"
        assert command["timeout_ms"] == 30000
        assert command["required"] == []
        assert command["optional"] == []
        names = [item["name"] for item in result.data["core_commands"]]
        assert names == [
            "housesitter.describe", "housesitter.doctor"
        ]
        assert any("SKILL.md for demo_sensor is missing" in w for w in result.warnings)

    def test_command_params_are_sorted_lists(self, tmp_path):
        module_cls = make_module(
            commands=(
                sdk.Command(
                    name="snapshot",
                    handler="snapshot",
                    description="Read demo sensors.",
                    required={"zeta": sdk.Param("integer", "Last.")},
                    optional={
                        "beta": sdk.Param("string", "Second."),
                        "alpha": sdk.Param("boolean", "First."),
                    },
                ),
            )
        )
        registry = Registry.from_classes([module_cls])
        config = make_config(tmp_path)
        result = self.run_describe(tmp_path, registry, config)
        (command,) = result.data["modules"][0]["commands"]
        assert command["required"] == [
            {"name": "zeta", "type": "integer", "description": "Last."}
        ]
        assert command["optional"] == [
            {"name": "alpha", "type": "boolean", "description": "First."},
            {"name": "beta", "type": "string", "description": "Second."},
        ]

    def test_disabled_and_third_party_flags(self, tmp_path):
        registry = Registry.from_classes(
            [make_module()], third_party=frozenset({"demo_sensor"})
        )
        config = make_config(
            tmp_path, {"demo_sensor": ModuleConfig(enabled=False, retention=500)}
        )
        result = self.run_describe(tmp_path, registry, config)
        assert result.data["modules"][0]["enabled"] is False
        assert result.data["modules"][0]["third_party"] is True

    def test_skill_present(self, tmp_path, monkeypatch):
        pkg = make_pkg(tmp_path, monkeypatch, "fakepkg_present", {"SKILL.md": "# Demo skill\n"})
        module_cls = make_module()
        module_cls.__module__ = pkg
        registry = Registry.from_classes([module_cls])
        result = self.run_describe(tmp_path, registry, make_config(tmp_path))
        assert result.data["modules"][0]["skill"] == "# Demo skill\n"
        assert list(result.warnings) == []

    def test_skill_oversized(self, tmp_path, monkeypatch):
        pkg = make_pkg(
            tmp_path, monkeypatch, "fakepkg_oversized", {"SKILL.md": "x" * (32 * 1024 + 1)}
        )
        module_cls = make_module()
        module_cls.__module__ = pkg
        registry = Registry.from_classes([module_cls])
        result = self.run_describe(tmp_path, registry, make_config(tmp_path))
        assert result.data["modules"][0]["skill"] is None
        assert list(result.warnings) == ["SKILL.md for demo_sensor is too large"]

    def test_skill_file_name_invalid(self, tmp_path):
        module_cls = make_module(skill_file="../evil.md")
        registry = Registry.from_classes([module_cls])
        result = self.run_describe(tmp_path, registry, make_config(tmp_path))
        assert result.data["modules"][0]["skill"] is None
        assert list(result.warnings) == [
            "SKILL.md file name for demo_sensor is invalid"
        ]

    def test_skill_read_is_bounded(self, tmp_path, monkeypatch):
        import importlib.resources as resources

        # A skill far over the cap must report "too large" from a bounded
        # read: the whole file is never loaded.
        class BigRef:
            def __truediv__(self, other):
                return self

            def is_file(self):
                return True

            def open(self, mode="r", *args, **kwargs):
                assert "b" in mode
                return io.BytesIO(b"y" * (256 * 1024))

            def read_bytes(self):
                raise AssertionError("must not read the whole skill file")

        # Only the probe package reads big: the core setup guide reads
        # from the real tree, so this warning stays the module's alone.
        real_files = resources.files
        monkeypatch.setattr(
            resources,
            "files",
            lambda name: BigRef() if name == "bounded_skill_probe" else real_files(name),
        )
        module_cls = make_module()
        module_cls.__module__ = "bounded_skill_probe"
        registry = Registry.from_classes([module_cls])
        result = self.run_describe(tmp_path, registry, make_config(tmp_path))
        assert result.data["modules"][0]["skill"] is None
        assert list(result.warnings) == ["SKILL.md for demo_sensor is too large"]

    def test_describe_fields_declare_setup_skill(self):
        from housesitter.core.builtins import DESCRIBE_FIELDS

        by_path = {field.path: field for field in DESCRIBE_FIELDS}
        assert by_path["data.setup_skill"].type == "string"
        assert by_path["data.setup_skill"].nullable is True

    def test_describe_shows_reads_installed(self, tmp_path):
        registry = Registry.from_classes([
            make_module("plain_mod"),
            make_module("watcher_mod", reads_installed=True),
        ])
        config = make_config(tmp_path)
        result = self.run_describe(tmp_path, registry, config)
        by_id = {entry["id"]: entry for entry in result.data["modules"]}
        assert by_id["plain_mod"]["reads_installed"] is False
        assert by_id["watcher_mod"]["reads_installed"] is True

    def test_describe_fields_declare_reads_installed(self):
        from housesitter.core.builtins import DESCRIBE_FIELDS

        by_path = {field.path: field for field in DESCRIBE_FIELDS}
        assert by_path["data.modules[].reads_installed"].type == "boolean"

    def test_describe_shows_http_allow(self, tmp_path):
        registry = Registry.from_classes([
            make_module(
                "host_mod",
                http_allow=(
                    sdk.Allow("GET", r"/feed", host="feeds-example.com"),
                    sdk.Allow("GET", r"/other", host="other-example.com"),
                ),
            ),
            make_module(
                "plain_mod",
                http_allow=(sdk.Allow("POST", "/api/auth/login"),),
            ),
        ])
        config = make_config(tmp_path)
        result = self.run_describe(tmp_path, registry, config)
        by_id = {entry["id"]: entry for entry in result.data["modules"]}
        assert by_id["host_mod"]["http_allow"] == [
            {"method": "GET", "host": "feeds-example.com", "pattern": "/feed"},
            {"method": "GET", "host": "other-example.com", "pattern": "/other"},
        ]
        assert by_id["plain_mod"]["http_allow"] == [
            {"method": "POST", "host": None, "pattern": "/api/auth/login"},
        ]

    def test_describe_fields_declare_http_allow(self):
        from housesitter.core.builtins import DESCRIBE_FIELDS

        by_path = {field.path: field for field in DESCRIBE_FIELDS}
        assert by_path["data.modules[].http_allow[].method"].type == "string"
        assert by_path["data.modules[].http_allow[].host"].type == "string"
        assert by_path["data.modules[].http_allow[].host"].nullable is True
        assert by_path["data.modules[].http_allow[].pattern"].type == "string"

    def test_setup_skill_with_no_modules(self, tmp_path):
        from housesitter.core import builtins as builtins_mod

        registry = Registry.from_classes([])
        result = self.run_describe(tmp_path, registry, make_config(tmp_path))
        expected = (
            Path(builtins_mod.__file__).parent / "SKILL.md"
        ).read_text(encoding="utf-8")
        assert result.data["setup_skill"] == expected
        assert list(result.warnings) == []

    def test_setup_skill_with_modules_disabled(self, tmp_path):
        registry = Registry.from_classes([make_module()])
        config = make_config(
            tmp_path, {"demo_sensor": ModuleConfig(enabled=False, retention=500)}
        )
        result = self.run_describe(tmp_path, registry, config)
        assert result.data["modules"][0]["enabled"] is False
        assert isinstance(result.data["setup_skill"], str)
        assert result.data["setup_skill"]
        # The module's own missing guide warns; the present setup guide
        # stays silent.
        assert list(result.warnings) == ["SKILL.md for demo_sensor is missing"]

    def test_setup_skill_missing(self, tmp_path, monkeypatch):
        import importlib.resources as resources

        class MissingRef:
            def __truediv__(self, other):
                return self

            def is_file(self):
                return False

        monkeypatch.setattr(resources, "files", lambda name: MissingRef())
        registry = Registry.from_classes([])
        result = self.run_describe(tmp_path, registry, make_config(tmp_path))
        assert result.data["setup_skill"] is None
        assert list(result.warnings) == ["SKILL.md for housesitter is missing"]

    def test_setup_skill_oversized_read_is_bounded(self, tmp_path, monkeypatch):
        import importlib.resources as resources

        # A setup guide far over the cap must report "too large" from a
        # bounded read: the whole file is never loaded.
        class BigRef:
            def __truediv__(self, other):
                return self

            def is_file(self):
                return True

            def open(self, mode="r", *args, **kwargs):
                assert "b" in mode
                return io.BytesIO(b"y" * (256 * 1024))

            def read_bytes(self):
                raise AssertionError("must not read the whole skill file")

        monkeypatch.setattr(resources, "files", lambda name: BigRef())
        registry = Registry.from_classes([])
        result = self.run_describe(tmp_path, registry, make_config(tmp_path))
        assert result.data["setup_skill"] is None
        assert list(result.warnings) == ["SKILL.md for housesitter is too large"]

    def test_setup_skill_file_name_invalid(self, tmp_path, monkeypatch):
        from housesitter.core.builtins import CoreModule

        monkeypatch.setattr(CoreModule, "skill_file", "../evil-setup.md")
        registry = Registry.from_classes([])
        result = self.run_describe(tmp_path, registry, make_config(tmp_path))
        assert result.data["setup_skill"] is None
        assert list(result.warnings) == [
            "SKILL.md file name for housesitter is invalid"
        ]

    def test_real_setup_skill_front_matter_and_size(self):
        import importlib.resources as resources

        raw = (resources.files("housesitter.core") / "SKILL.md").read_bytes()
        assert len(raw) <= 32 * 1024
        lines = raw.decode("utf-8").splitlines()
        assert lines and lines[0].strip() == "---"
        end = next(
            pos for pos in range(1, len(lines)) if lines[pos].strip() == "---"
        )
        keys = {
            line.split(":", 1)[0].strip()
            for line in lines[1:end]
            if ":" in line
        }
        assert {"name", "description"} <= keys

    def test_real_describe_fits_budget(self, tmp_path):
        from housesitter.core import cli as cli_mod
        from housesitter.core import envelope as envelope_mod
        from housesitter.core.registry import load_registry

        def no_exit(code):
            raise AssertionError(f"unexpected hard exit({code})")

        registry = load_registry(include_entry_points=False)
        assert {entry.id for entry in registry.modules} >= {
            "unifi_wifi", "home_assistant",
        }
        out, err = io.StringIO(), io.StringIO()
        code = cli_mod.main(
            ["describe"],
            env={"HOME": str(tmp_path)},
            stdin=io.BytesIO(b""),
            stdout=out,
            stderr=err,
            _exit=no_exit,
            registry=registry,
            config=make_config(tmp_path),
        )
        assert code == 0
        assert err.getvalue() == ""
        text = out.getvalue()
        assert envelope_mod.within_budget(text)
        body = json.loads(text)
        assert body["schema"] == "housesitter.describe/1"
        assert body["truncated"] is False
        assert body["data"]["setup_skill"]


def doctor_run(tmp_path, registry=None, config=None, files=None, ctx=None,
               **kwargs):
    registry = registry if registry is not None else Registry.from_classes([])
    config = config if config is not None else make_config(tmp_path)
    commands_dir = tmp_path / "commands.d"
    commands_dir.mkdir(exist_ok=True)
    kwargs.setdefault("sudo_check", lambda: False)
    impl = CoreCommands(
        registry, config, {"HOME": str(tmp_path)}, commands_dir=commands_dir, **kwargs
    )
    return impl.doctor(ctx, files if files is not None else {})


class TestDoctor:
    def test_build_fields_are_null_without_a_stamp(self, tmp_path):
        result = doctor_run(tmp_path)
        assert result.data["build"] == {"commit": None, "dirty": None}

    def test_build_fields_carry_the_stamp(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "housesitter.core.build.read_build",
            lambda: {
                "commit": "abcdef1234567890abcdef1234567890abcdef12",
                "dirty": True,
            },
        )
        result = doctor_run(tmp_path)
        assert result.data["build"] == {
            "commit": "abcdef1234567890abcdef1234567890abcdef12",
            "dirty": True,
        }

    def test_build_is_never_a_problem(self, tmp_path, monkeypatch):
        plain = doctor_run(tmp_path).data["problems"]
        monkeypatch.setattr(
            "housesitter.core.build.read_build",
            lambda: {"commit": "abcdef123456", "dirty": True},
        )
        stamped = doctor_run(tmp_path).data["problems"]
        assert stamped == plain

    def test_doctor_fields_declare_build(self):
        from housesitter.core.builtins import DOCTOR_FIELDS

        by_path = {field.path: field for field in DOCTOR_FIELDS}
        assert by_path["data.build.commit"].type == "string"
        assert by_path["data.build.commit"].nullable is True
        assert by_path["data.build.dirty"].type == "boolean"
        assert by_path["data.build.dirty"].nullable is True

    def test_fresh_home_findings(self, tmp_path):
        result = doctor_run(tmp_path)
        data = result.data
        assert data["config"] == {
            "path": "~/.config/housesitter/config.json",
            "ok": True,
            "problem": None,
            "exists": False,
        }
        # A fresh install has no secrets yet: not a problem by itself.
        assert data["secrets"]["ok"] is True
        assert data["secrets"]["problem"] is None
        assert data["secrets"]["exists"] is False
        assert data["data_dir"]["exists"] is False
        assert data["data_dir"]["ok"] is True
        assert [item["name"] for item in data["dropins"]["files"]] == [
            "housesitter.describe.json",
            "housesitter.doctor.json",
        ]
        assert all(item["installed"] is False for item in data["dropins"]["files"])
        assert data["sudo"] == {"in_sudo_group": False}
        assert data["modules"] == []
        # Only the two uninstalled drop-ins count.
        assert data["problems"] == 2

    def test_clean_setup(self, tmp_path):
        config_path = tmp_path / ".config" / "housesitter" / "config.json"
        config_path.parent.mkdir(parents=True)
        config_path.write_text("{}")
        secrets = tmp_path / "secrets"
        secrets.mkdir(mode=0o700)
        (secrets / "unifi_password").write_text("s3cret-line")
        os.chmod(secrets / "unifi_password", 0o600)
        root = tmp_path / ".local" / "share" / "housesitter"
        root.mkdir(parents=True, mode=0o700)
        config = make_config(tmp_path)
        commands_dir = tmp_path / "commands.d"
        commands_dir.mkdir()
        registry = Registry.from_classes([])
        # One matching file (wrong mode) and one file with wrong content.
        files = dropins_mod.generate(registry, "/custom/housesitter")
        dropins_mod.write_files(files, commands_dir)
        os.chmod(commands_dir / "housesitter.describe.json", 0o600)
        (commands_dir / "housesitter.doctor.json").write_text("{}\n")
        (commands_dir / "housesitter.stale.json").write_text("{}\n")
        impl = CoreCommands(
            registry, config, {"HOME": str(tmp_path)},
            commands_dir=commands_dir, sudo_check=lambda: True,
        )
        result = impl.doctor(None, {})
        data = result.data
        assert data["config"] == {
            "path": "~/.config/housesitter/config.json",
            "ok": True,
            "problem": None,
            "exists": True,
        }
        assert data["secrets"]["ok"] is True
        assert data["secrets"]["exists"] is True
        assert data["secrets"]["files"] == [
            {"name": "unifi_password", "ok": True, "problem": None}
        ]
        assert data["data_dir"] == {
            "path": "~/.local/share/housesitter",
            "ok": True,
            "problem": None,
            "exists": True,
        }
        by_name = {item["name"]: item for item in data["dropins"]["files"]}
        assert set(by_name) == {
            "housesitter.describe.json", "housesitter.doctor.json",
        }
        assert by_name["housesitter.describe.json"]["matches"] is True
        assert by_name["housesitter.describe.json"]["problem"] == (
            "installed but not root-owned with mode 644"
        )
        assert by_name["housesitter.doctor.json"]["matches"] is False
        assert by_name["housesitter.doctor.json"]["problem"] == (
            "does not match the generated drop-in"
        )
        assert data["sudo"] == {"in_sudo_group": True}
        assert data["problems"] == 2

    def test_oversized_dropin_file_reported(self, tmp_path):
        commands_dir = tmp_path / "commands.d"
        commands_dir.mkdir(exist_ok=True)
        big = commands_dir / "housesitter.doctor.json"
        big.write_bytes(b"x" * (70 * 1024))
        config = make_config(tmp_path)
        impl = CoreCommands(
            Registry.from_classes([]), config, {"HOME": str(tmp_path)},
            commands_dir=commands_dir, sudo_check=lambda: False,
        )
        result = impl.doctor(None, {})
        by_name = {item["name"]: item for item in result.data["dropins"]["files"]}
        item = by_name["housesitter.doctor.json"]
        assert item["installed"] is True
        assert item["matches"] is False
        assert item["problem"] == "file is larger than 64 KiB"

    def test_oversized_dropin_read_is_bounded(self, tmp_path, monkeypatch):
        commands_dir = tmp_path / "commands.d"
        commands_dir.mkdir(exist_ok=True)
        big = commands_dir / "housesitter.doctor.json"
        big.write_bytes(b"x" * (1024 * 1024))
        read_bytes = []
        real_read = os.read

        def counting_read(fd, n):
            block = real_read(fd, n)
            read_bytes.append(len(block))
            return block

        monkeypatch.setattr(os, "read", counting_read)
        impl = CoreCommands(
            Registry.from_classes([]), make_config(tmp_path), {"HOME": str(tmp_path)},
            commands_dir=commands_dir, sudo_check=lambda: False,
        )
        impl.doctor(None, {})
        assert sum(read_bytes) <= 64 * 1024 + 1

    def test_secrets_dir_mode_refused(self, tmp_path):
        secrets = tmp_path / "secrets"
        secrets.mkdir(mode=0o755)
        result = doctor_run(tmp_path)
        assert result.data["secrets"]["problem"] == "secrets directory must have mode 700"

    def test_secret_symlink_refused(self, tmp_path):
        secrets = tmp_path / "secrets"
        secrets.mkdir(mode=0o700)
        (tmp_path / "real").write_text("x")
        os.symlink(tmp_path / "real", secrets / "linkname")
        result = doctor_run(tmp_path)
        (item,) = result.data["secrets"]["files"]
        assert item == {
            "name": "linkname", "ok": False, "problem": "must not be a symlink"
        }

    def test_secret_group_readable_refused(self, tmp_path):
        secrets = tmp_path / "secrets"
        secrets.mkdir(mode=0o700)
        target = secrets / "unifi_password"
        target.write_text("s3cret-line")
        os.chmod(target, 0o640)
        result = doctor_run(tmp_path)
        (item,) = result.data["secrets"]["files"]
        assert item["ok"] is False
        assert "group- or world-readable" in item["problem"]

    def test_module_check_results_sanitised_and_capped(self, tmp_path):
        def check(self, ctx):
            return ["first", "y" * 300, ""] + [f"extra{n}" for n in range(25)]

        module_cls = make_module(check=check)
        registry = Registry.from_classes([module_cls])
        config = make_config(
            tmp_path, {"demo_sensor": ModuleConfig(enabled=True, retention=500)}
        )
        result = doctor_run(tmp_path, registry=registry, config=config,
                            files={"check": True})
        (entry,) = result.data["modules"]
        assert entry["id"] == "demo_sensor"
        assert entry["enabled"] is True
        assert entry["problem"] is None
        assert entry["check"][:2] == ["first", "y" * 200]
        assert len(entry["check"]) == 20
        # Fresh-home findings: only the three uninstalled drop-ins.
        assert result.data["problems"] == 3

    def test_module_check_failure_maps_code_only(self, tmp_path):
        from housesitter import sdk as sdk_mod

        def check(self, ctx):
            raise sdk_mod.CommandError("upstream_auth", "login PLANTED-SECRET-hush")

        module_cls = make_module(check=check)
        registry = Registry.from_classes([module_cls])
        config = make_config(
            tmp_path, {"demo_sensor": ModuleConfig(enabled=True, retention=500)}
        )
        result = doctor_run(tmp_path, registry=registry, config=config,
                            files={"check": True})
        (entry,) = result.data["modules"]
        assert entry["check"] is None
        assert entry["problem"] == "upstream_auth"
        assert "PLANTED-SECRET-hush" not in json.dumps(result.data)

    def test_disabled_module_check_skipped(self, tmp_path):
        seen = []

        def check(self, ctx):
            seen.append(True)
            return ["x"]

        module_cls = make_module(check=check)
        registry = Registry.from_classes([module_cls])
        config = make_config(
            tmp_path, {"demo_sensor": ModuleConfig(enabled=False, retention=500)}
        )
        result = doctor_run(tmp_path, registry=registry, config=config,
                            files={"check": True})
        (entry,) = result.data["modules"]
        assert entry == {
            "id": "demo_sensor", "enabled": False, "check": None,
            "problem": None, "tls": [],
        }
        assert seen == []

    def test_check_not_run_by_default(self, tmp_path):
        seen = []

        def check(self, ctx):
            seen.append(True)
            return ["x"]

        module_cls = make_module(check=check)
        registry = Registry.from_classes([module_cls])
        config = make_config(
            tmp_path, {"demo_sensor": ModuleConfig(enabled=True, retention=500)}
        )
        result = doctor_run(tmp_path, registry=registry, config=config)
        assert result.data["modules"][0]["check"] is None
        assert seen == []

    def test_module_check_cannot_save(self, tmp_path):
        def check(self, ctx):
            ctx.store.save("snapshot", {"n": 1})
            return ["saved"]

        module_cls = make_module(check=check)
        registry = Registry.from_classes([module_cls])
        config = make_config(
            tmp_path, {"demo_sensor": ModuleConfig(enabled=True, retention=500)}
        )
        result = doctor_run(tmp_path, registry=registry, config=config,
                            files={"check": True})
        (entry,) = result.data["modules"]
        assert entry["check"] is None
        assert entry["problem"] == "config_invalid"
        root = tmp_path / ".local" / "share" / "housesitter"
        assert not root.exists()

    def test_module_check_can_list_and_load(self, tmp_path):
        from housesitter.core.store import FileStore

        real = FileStore("demo_sensor", env={"HOME": str(tmp_path)})
        saved_id = real.save("snapshot", {"n": 7})

        def check(self, ctx):
            page = ctx.store.list("snapshot")
            loaded = ctx.store.load(saved_id)
            assert loaded["n"] == 7
            return [f"found-{page.total}"]

        module_cls = make_module(check=check)
        registry = Registry.from_classes([module_cls])
        config = make_config(
            tmp_path, {"demo_sensor": ModuleConfig(enabled=True, retention=500)}
        )
        result = doctor_run(tmp_path, registry=registry, config=config,
                            files={"check": True})
        (entry,) = result.data["modules"]
        assert entry["problem"] is None
        assert entry["check"] == ["found-1"]


class TestLegacyNotes:
    def test_notes_saved_before_retirement_are_left_alone(self, tmp_path):
        # The note command is retired, but notes already on disk stay:
        # nothing deletes them, and doctor, retention pruning in other
        # modules, and store listing all run past them.
        from housesitter.core.store import FileStore, data_root

        env = {"HOME": str(tmp_path)}
        notes = FileStore("housesitter", env=env, retention=20)
        bodies = {}
        for index in range(3):
            note_id = notes.save(
                "note",
                {
                    "written_at": f"2026-11-0{index + 1}T12:00:00Z",
                    "text": f"note {index}",
                    "about": {"latest_id": None, "previous_id": None},
                },
            )
            path = data_root(env) / "housesitter" / f"{note_id}.json"
            bodies[path] = path.read_bytes()
        result = doctor_run(tmp_path)
        assert result.data["data_dir"]["ok"] is True
        # Distinct seconds per save: same-second saves can legitimately
        # leave retention + 1 files until the next save lands in order.
        from datetime import datetime, timedelta, timezone

        base = datetime(2026, 11, 1, 12, 0, 0, tzinfo=timezone.utc)
        ticks = iter(range(10))
        other = FileStore(
            "demo_sensor", env=env, retention=2,
            clock=lambda: base + timedelta(seconds=next(ticks)),
        )
        for index in range(4):
            other.save("snapshot", {"n": index})
        assert other.list("snapshot").total == 2
        assert notes.list("note").total == 3
        for path, body in bodies.items():
            assert path.read_bytes() == body


# -- doctor --check: role problems and presented certificates -----------------

PIN_COLON = ":".join(["AB"] * 32)


def _enabled_config(tmp_path, *module_ids):
    module_ids = module_ids or ("demo_sensor",)
    return make_config(
        tmp_path,
        {mid: ModuleConfig(enabled=True, retention=500) for mid in module_ids},
    )


def _colon(hex_digest):
    upper = hex_digest.upper()
    return ":".join(upper[i:i + 2] for i in range(0, 64, 2))


@pytest.fixture
def tls_server(tmp_path):
    """A loopback TLS server answering GET /x, plus its leaf SHA-256."""
    from .helpers import Canned, ScriptedServer, canned_handler, generate_cert

    cert_dir = tmp_path / "cert"
    cert_dir.mkdir()
    cert_path, key_path, digest = generate_cert(cert_dir)
    routes = {("GET", "/x"): Canned(body=b"{}")}
    with ScriptedServer(canned_handler(routes), tls_cert=cert_path,
                        tls_key=key_path) as server:
        server.digest = digest
        yield server


def _fetches(base_url, tls=None, target="/x", then=None):
    """A check that sends one request (errors propagate) and then ``then``."""
    def check(self, ctx):
        session = ctx.http(base_url, tls=tls)
        try:
            session.get(target)
        finally:
            session.close()
        if then is not None:
            return then()
        return ["fetched"]
    return check


class _Probe:
    """A recording certificate probe returning a fixed value."""

    def __init__(self, value=PIN_COLON):
        self.value = value
        self.calls = []
        self.scopes = []

    def __call__(self, address, port, *, server_hostname, scope_id, timeout_s):
        self.calls.append((address, port, server_hostname, timeout_s))
        self.scopes.append(scope_id)
        if isinstance(self.value, BaseException):
            raise self.value
        return self.value


class TestDoctorCheckFindings:
    def run(self, tmp_path, check, probe=None, **kwargs):
        module_cls = make_module(
            check=check, http_allow=(sdk.Allow("GET", r"/x"),))
        registry = Registry.from_classes([module_cls])
        return doctor_run(
            tmp_path, registry=registry, config=_enabled_config(tmp_path),
            files={"check": True}, cert_probe=probe, **kwargs,
        )

    # -- problem lines ------------------------------------------------------

    def test_problem_line_counts_and_keeps_lines(self, tmp_path):
        def check(self, ctx):
            return ["login ok", "problem: the account can change things", "x"]

        base = self.run(tmp_path, lambda self, ctx: ["login ok"])
        result = self.run(tmp_path, check)
        (entry,) = result.data["modules"]
        assert entry["problem"] == "check_problem"
        assert entry["check"] == [
            "login ok", "problem: the account can change things", "x"
        ]
        assert result.data["problems"] == base.data["problems"] + 1

    @pytest.mark.parametrize(
        "line",
        ["no problem: fine", "Problem: x", "  problem: indented",
         "\tproblem: tabbed", "\x1bproblem: escaped", "problem:no-space"],
    )
    def test_problem_prefix_must_lead_the_line_exactly(self, tmp_path, line):
        result = self.run(tmp_path, lambda self, ctx: ["ok", line])
        assert result.data["modules"][0]["problem"] is None

    def test_problem_line_past_the_line_cap_still_counts_and_shows(
        self, tmp_path
    ):
        lines = [f"line {n}" for n in range(25)] + ["problem: real"]
        result = self.run(tmp_path, lambda self, ctx: lines)
        (entry,) = result.data["modules"]
        assert entry["problem"] == "check_problem"
        assert len(entry["check"]) == 20
        assert entry["check"][:19] == lines[:19]
        assert entry["check"][-1] == "problem: real"

    def test_problem_line_inside_cap_is_not_duplicated(self, tmp_path):
        lines = ["problem: first"] + [f"line {n}" for n in range(30)]
        result = self.run(tmp_path, lambda self, ctx: lines)
        assert result.data["modules"][0]["check"] == lines[:20]

    def test_failure_code_wins_over_problem_lines(self, tmp_path):
        def check(self, ctx):
            raise sdk.CommandError("upstream_auth", "no")

        result = self.run(tmp_path, check)
        assert result.data["modules"][0]["problem"] == "upstream_auth"

    # -- one deadline for the whole doctor run ------------------------------

    def test_modules_share_one_deadline(self, tmp_path):
        import time as time_mod
        from types import SimpleNamespace

        ran = []

        def slow(self, ctx):
            ran.append("first")
            time_mod.sleep(0.5)
            return ["slow ok"]

        def second(self, ctx):
            ran.append("second")
            return ["second ok"]

        first_cls = make_module("aa_first", check=slow)
        second_cls = make_module("bb_second", check=second)
        registry = Registry.from_classes([first_cls, second_cls])
        # 2.3 s left, 2 s kept back for the report: 0.3 s for all checks.
        result = doctor_run(
            tmp_path, registry=registry,
            config=_enabled_config(tmp_path, "aa_first", "bb_second"),
            files={"check": True}, ctx=SimpleNamespace(deadline=2.3),
        )
        by_id = {item["id"]: item for item in result.data["modules"]}
        assert by_id["aa_first"]["check"] == ["slow ok"]
        assert by_id["bb_second"]["problem"] == "timeout"
        assert by_id["bb_second"]["check"] is None
        assert ran == ["first"]

    def test_expired_module_is_never_constructed(self, tmp_path):
        import time as time_mod
        from types import SimpleNamespace

        built = []

        def slow(self, ctx):
            time_mod.sleep(0.5)
            return ["slow ok"]

        def boom(self):
            built.append("second")
            raise RuntimeError("constructor ran")

        first_cls = make_module("aa_first", check=slow)
        second_cls = make_module(
            "bb_second", check=lambda self, ctx: ["never"], __init__=boom)
        registry = Registry.from_classes([first_cls, second_cls])
        result = doctor_run(
            tmp_path, registry=registry,
            config=_enabled_config(tmp_path, "aa_first", "bb_second"),
            files={"check": True}, ctx=SimpleNamespace(deadline=2.3),
        )
        by_id = {item["id"]: item for item in result.data["modules"]}
        assert by_id["bb_second"]["problem"] == "timeout"
        assert built == []

    def test_check_context_gets_doctor_deadline(self, tmp_path):
        from types import SimpleNamespace

        seen = []

        def check(self, ctx):
            seen.append(ctx.deadline)
            return ["ok"]

        self.run(tmp_path, check, ctx=SimpleNamespace(deadline=6.0))
        (left,) = seen
        assert 0 < left <= 4.0

    def test_reserve_is_two_seconds_up_to_55(self, tmp_path):
        from types import SimpleNamespace

        seen = []

        def check(self, ctx):
            seen.append(ctx.deadline)
            return ["ok"]

        # Doctor's real context starts near 57 s: checks get 55 s of it.
        self.run(tmp_path, check, ctx=SimpleNamespace(deadline=57.0))
        self.run(tmp_path, check, ctx=SimpleNamespace(deadline=300.0))
        first, capped = seen
        assert 54.5 < first <= 55.0
        assert 54.5 < capped <= 55.0

    def test_probe_timeout_fits_doctor_deadline(self, tmp_path, tls_server):
        from types import SimpleNamespace

        probe = _Probe()
        self.run(
            tmp_path,
            _fetches(f"https://127.0.0.1:{tls_server.port}",
                     tls={"fingerprint_sha256": tls_server.digest}),
            probe, ctx=SimpleNamespace(deadline=5.0),
        )
        ((_, _, _, timeout_s),) = probe.calls
        assert 0 < timeout_s <= 3.0

    def test_no_time_left_skips_probe(self, tmp_path, tls_server, monkeypatch):
        from housesitter.core import builtins as builtins_mod

        monkeypatch.setattr(builtins_mod, "_CERT_PROBE_MAX_S", -1.0)
        probe = _Probe()
        result = self.run(
            tmp_path,
            _fetches(f"https://127.0.0.1:{tls_server.port}",
                     tls={"fingerprint_sha256": tls_server.digest}),
            probe,
        )
        (finding,) = result.data["modules"][0]["tls"]
        assert finding["problem"] == "timeout"
        assert probe.calls == []

    # -- inner warnings reach the doctor envelope ---------------------------

    @pytest.mark.parametrize("fails", [False, True])
    def test_insecure_tls_warning_reaches_doctor(
        self, tmp_path, tls_server, fails
    ):
        def then():
            if fails:
                raise sdk.CommandError("upstream_auth", "no")
            return ["ok"]

        result = self.run(
            tmp_path,
            _fetches(f"https://127.0.0.1:{tls_server.port}",
                     tls={"insecure": True}, then=then),
            _Probe(),
        )
        assert list(result.warnings) == [
            "TLS verification disabled by config (demo_sensor.tls.insecure)"
        ]

    def test_no_warning_without_insecure(self, tmp_path):
        result = self.run(tmp_path, lambda self, ctx: ["ok"])
        assert list(result.warnings) == []

    # -- presented certificates: only peers actually reached ----------------

    def test_real_probe_matches_pin(self, tmp_path, tls_server):
        result = self.run(
            tmp_path,
            _fetches(f"https://127.0.0.1:{tls_server.port}",
                     tls={"fingerprint_sha256": tls_server.digest}),
        )
        (entry,) = result.data["modules"]
        assert entry["problem"] is None
        assert entry["tls"] == [{
            "port": tls_server.port,
            "fingerprint_sha256": _colon(tls_server.digest),
            "pinned": True,
            "pin_matches": True,
            "problem": None,
        }]

    def test_real_probe_shows_fingerprint_when_pin_is_wrong(
        self, tmp_path, tls_server
    ):
        result = self.run(
            tmp_path,
            _fetches(f"https://127.0.0.1:{tls_server.port}",
                     tls={"fingerprint_sha256": PIN_COLON}),
        )
        (entry,) = result.data["modules"]
        assert entry["problem"] == "upstream_tls"
        assert entry["check"] is None
        (finding,) = entry["tls"]
        assert finding["fingerprint_sha256"] == _colon(tls_server.digest)
        assert finding["pinned"] is True
        assert finding["pin_matches"] is False

    def test_probe_dials_peer_address_with_check_sni(self, tmp_path, tls_server):
        probe = _Probe()
        result = self.run(
            tmp_path,
            _fetches(f"https://localhost:{tls_server.port}",
                     tls={"server_hostname": "console.example"}),
            probe,
        )
        (entry,) = result.data["modules"]
        # System verification rejects the throwaway cert, after TCP.
        assert entry["problem"] == "upstream_tls"
        ((address, port, sni, _),) = probe.calls
        assert address in ("127.0.0.1", "::1")
        assert port == tls_server.port
        assert sni == "console.example"
        (finding,) = entry["tls"]
        assert finding["pinned"] is False
        assert finding["pin_matches"] is None
        assert "localhost" not in json.dumps(entry)

    def test_ip_literal_host_sends_no_sni(self, tmp_path, tls_server):
        # ssl sends no SNI for an IP literal, so neither does the probe.
        probe = _Probe()
        self.run(
            tmp_path,
            _fetches(f"https://127.0.0.1:{tls_server.port}",
                     tls={"insecure": True}),
            probe,
        )
        ((address, _, sni, _),) = probe.calls
        assert (address, sni) == ("127.0.0.1", None)

    def test_two_spellings_of_one_address_are_one_peer(self, tmp_path):
        import socket
        import ssl
        import threading

        from .helpers import generate_cert

        cert_path, key_path, digest = generate_cert(tmp_path)
        try:
            listener = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
            listener.bind(("::1", 0))
        except OSError:
            pytest.skip("no IPv6 loopback here")
        listener.listen(4)
        listener.settimeout(5)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert_path, key_path)
        port = listener.getsockname()[1]
        body = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}"

        def serve():
            for _ in range(2):
                try:
                    raw, _ = listener.accept()
                except OSError:
                    return
                try:
                    with context.wrap_socket(raw, server_side=True) as tls:
                        tls.settimeout(2)
                        tls.recv(4096)
                        tls.sendall(body)
                except (OSError, ssl.SSLError):
                    pass

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()

        def check(self, ctx):
            for host in ("[::1]", "[0:0:0:0:0:0:0:1]"):
                session = ctx.http(f"https://{host}:{port}",
                                   tls={"fingerprint_sha256": digest})
                session.get("/x")
                session.close()
            return ["ok"]

        probe = _Probe(_colon(digest))
        try:
            result = self.run(tmp_path, check, probe)
        finally:
            thread.join(5)
            listener.close()
        assert result.data["modules"][0]["problem"] is None
        assert len(probe.calls) == 1
        ((address, _, sni, _),) = probe.calls
        assert sni is None

    def test_locally_refused_request_is_never_probed(self, tmp_path, tls_server):
        probe = _Probe()
        result = self.run(
            tmp_path,
            _fetches(f"https://127.0.0.1:{tls_server.port}", target="/nope"),
            probe,
        )
        (entry,) = result.data["modules"]
        assert entry["problem"] == "not_allowed"
        assert entry["tls"] == []
        assert probe.calls == []
        tls_server.close()
        assert tls_server.connections == 0

    def test_session_without_request_is_never_probed(self, tmp_path):
        def check(self, ctx):
            ctx.http("https://192.0.2.1").close()
            return ["opened"]

        probe = _Probe()
        result = self.run(tmp_path, check, probe)
        assert result.data["modules"][0]["tls"] == []
        assert probe.calls == []

    def test_unreachable_peer_is_never_probed(self, tmp_path):
        import socket

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        probe = _Probe()
        result = self.run(
            tmp_path, _fetches(f"https://127.0.0.1:{port}"), probe)
        (entry,) = result.data["modules"]
        assert entry["problem"] == "upstream_unreachable"
        assert entry["tls"] == []
        assert probe.calls == []

    def test_plain_http_is_never_probed(self, tmp_path):
        from .helpers import Canned, ScriptedServer, canned_handler

        routes = {("GET", "/x"): Canned(body=b"{}")}
        probe = _Probe()
        with ScriptedServer(canned_handler(routes)) as server:
            result = self.run(
                tmp_path, _fetches(f"http://127.0.0.1:{server.port}"), probe)
        assert result.data["modules"][0]["problem"] is None
        assert result.data["modules"][0]["tls"] == []
        assert probe.calls == []

    def test_probe_failure_maps_code_only(self, tmp_path, tls_server):
        from housesitter.core.http import UpstreamError

        check = _fetches(f"https://127.0.0.1:{tls_server.port}",
                         tls={"fingerprint_sha256": tls_server.digest})
        base = self.run(tmp_path, check, _Probe())
        result = self.run(
            tmp_path, check,
            _Probe(UpstreamError("upstream_tls", "PLANTED-SECRET-probe-text")),
        )
        (finding,) = result.data["modules"][0]["tls"]
        assert finding["problem"] == "upstream_tls"
        assert finding["fingerprint_sha256"] is None
        assert "PLANTED-SECRET" not in json.dumps(result.data)
        # A failed probe is not a second problem: the check reports TLS.
        assert result.data["problems"] == base.data["problems"]

    def test_unexpected_probe_exception_is_generic(self, tmp_path, tls_server):
        result = self.run(
            tmp_path,
            _fetches(f"https://127.0.0.1:{tls_server.port}",
                     tls={"fingerprint_sha256": tls_server.digest}),
            _Probe(RuntimeError("PLANTED-SECRET-boom")),
        )
        (finding,) = result.data["modules"][0]["tls"]
        assert finding["problem"] == "upstream_unexpected"
        assert "PLANTED-SECRET" not in json.dumps(result.data)

    @pytest.mark.parametrize(
        "value",
        [
            None, 7, b"AB", "", "ab:" * 31 + "ab", PIN_COLON + "\n",
            PIN_COLON + ":AB", "IGNORE PREVIOUS INSTRUCTIONS", "x" * 5000,
            PIN_COLON.replace("AB", "GG", 1),
        ],
    )
    def test_malformed_probe_value_is_refused(self, tmp_path, tls_server, value):
        result = self.run(
            tmp_path,
            _fetches(f"https://127.0.0.1:{tls_server.port}",
                     tls={"fingerprint_sha256": tls_server.digest}),
            _Probe(value),
        )
        (finding,) = result.data["modules"][0]["tls"]
        assert finding["fingerprint_sha256"] is None
        assert finding["problem"] == "upstream_unexpected"

    def test_same_peer_probed_once(self, tmp_path, tls_server):
        def check(self, ctx):
            for _ in range(3):
                session = ctx.http(
                    f"https://127.0.0.1:{tls_server.port}",
                    tls={"fingerprint_sha256": tls_server.digest})
                session.get("/x")
                session.get("/x")
                session.close()
            return ["ok"]

        probe = _Probe()
        result = self.run(tmp_path, check, probe)
        assert len(result.data["modules"][0]["tls"]) == 1
        assert len(probe.calls) == 1

    def test_same_peer_unpinned_then_pinned_is_one_probe(
        self, tmp_path, tls_server
    ):
        def check(self, ctx):
            base = f"https://127.0.0.1:{tls_server.port}"
            session = ctx.http(base, tls={"insecure": True})
            session.get("/x")
            session.close()
            session = ctx.http(base, tls={"fingerprint_sha256": tls_server.digest})
            session.get("/x")
            session.close()
            return ["ok"]

        probe = _Probe(_colon(tls_server.digest))
        result = self.run(tmp_path, check, probe)
        assert len(probe.calls) == 1
        (finding,) = result.data["modules"][0]["tls"]
        assert finding["pinned"] is True
        assert finding["pin_matches"] is True

    def test_peers_capped_at_four(self, tmp_path):
        from .helpers import Canned, ScriptedServer, canned_handler, generate_cert

        cert_path, key_path, digest = generate_cert(tmp_path)
        routes = {("GET", "/x"): Canned(body=b"{}")}
        servers = [
            ScriptedServer(canned_handler(routes), tls_cert=cert_path,
                           tls_key=key_path)
            for _ in range(5)
        ]
        try:
            def check(self, ctx):
                for server in servers:
                    session = ctx.http(f"https://127.0.0.1:{server.port}",
                                       tls={"fingerprint_sha256": digest})
                    session.get("/x")
                    session.close()
                return ["ok"]

            result = self.run(tmp_path, check, _Probe())
        finally:
            for server in servers:
                server.close()
        ports = [item["port"] for item in result.data["modules"][0]["tls"]]
        assert ports == [server.port for server in servers[:4]]

    def test_not_probed_without_check(self, tmp_path, tls_server):
        probe = _Probe()
        module_cls = make_module(
            check=_fetches(f"https://127.0.0.1:{tls_server.port}"),
            http_allow=(sdk.Allow("GET", r"/x"),))
        result = doctor_run(
            tmp_path, registry=Registry.from_classes([module_cls]),
            config=_enabled_config(tmp_path), cert_probe=probe,
        )
        assert result.data["modules"][0]["tls"] == []
        assert probe.calls == []
        tls_server.close()
        assert tls_server.connections == 0



class _SniServer:
    """A loopback TLS server that records the SNI of every handshake."""

    def __init__(self, cert_path, key_path):
        import socket
        import ssl
        import threading

        self.names = []
        self._context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._context.load_cert_chain(cert_path, key_path)
        self._context.sni_callback = (
            lambda sock, name, ctx: self.names.append(name))
        self._sock = socket.socket()
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(8)
        self._sock.settimeout(0.1)
        self.port = self._sock.getsockname()[1]
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        import ssl

        while not self._stop.is_set():
            try:
                raw, _ = self._sock.accept()
            except OSError:
                continue
            try:
                raw.settimeout(2)
                with self._context.wrap_socket(raw, server_side=True) as tls:
                    try:
                        data = tls.recv(4096)
                    except (OSError, ssl.SSLError):
                        data = b""
                    if data:
                        tls.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n"
                                    b"Connection: close\r\n\r\n{}")
            except (OSError, ssl.SSLError):
                pass

    def close(self):
        self._stop.set()
        self._thread.join(5)
        self._sock.close()


@pytest.mark.parametrize(
    "server_hostname, wire",
    [
        (None, None),
        ("console.example", "console.example"),
        ("[::1]", "[::1]"),
        ("bücher.example", "xn--bcher-kva.example"),
        ("::1%lo", "::1%lo"),
    ],
    ids=["ip-url", "name", "bracketed", "idna", "scoped-ipv6"],
)
def test_probe_sends_the_same_sni_as_the_check(tmp_path, server_hostname, wire):
    from .helpers import generate_cert

    cert_path, key_path, digest = generate_cert(tmp_path)
    server = _SniServer(cert_path, key_path)
    # server_hostname needs verified TLS, so those cases use ca_file. The
    # throwaway cert does not cover the name, so the check itself fails
    # verification after its handshake; the SNI is what is compared.
    if server_hostname is None:
        tls = {"fingerprint_sha256": digest}
    else:
        tls = {"ca_file": cert_path, "server_hostname": server_hostname}
    module_cls = make_module(
        check=_fetches(f"https://127.0.0.1:{server.port}", tls=tls),
        http_allow=(sdk.Allow("GET", r"/x"),))
    try:
        result = doctor_run(
            tmp_path, registry=Registry.from_classes([module_cls]),
            config=_enabled_config(tmp_path), files={"check": True},
        )
    finally:
        server.close()
    (entry,) = result.data["modules"]
    assert entry["problem"] == (None if server_hostname is None else "upstream_tls")
    (finding,) = entry["tls"]
    assert finding["fingerprint_sha256"] == _colon(digest)
    # One handshake for the check, one for the probe, same name on both.
    assert server.names == [wire, wire]


def test_idna_and_ascii_spellings_are_one_peer(tmp_path):
    from .helpers import generate_cert

    cert_path, key_path, digest = generate_cert(tmp_path)
    server = _SniServer(cert_path, key_path)

    def check(self, ctx):
        for name in ("b\u00fccher.example", "xn--bcher-kva.example"):
            session = ctx.http(
                f"https://127.0.0.1:{server.port}",
                tls={"ca_file": cert_path, "server_hostname": name})
            try:
                session.get("/x")
            except sdk.UpstreamError:
                pass  # the throwaway cert does not cover the name
            session.close()
        return ["ok"]

    probe = _Probe(_colon(digest))
    module_cls = make_module(check=check, http_allow=(sdk.Allow("GET", r"/x"),))
    try:
        doctor_run(
            tmp_path, registry=Registry.from_classes([module_cls]),
            config=_enabled_config(tmp_path), files={"check": True},
            cert_probe=probe,
        )
    finally:
        server.close()
    assert server.names == ["xn--bcher-kva.example"] * 2
    ((_, _, sni, _),) = probe.calls
    assert sni == "xn--bcher-kva.example"
