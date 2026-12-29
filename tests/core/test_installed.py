"""Pin ctx.installed(): the opt-in, the cleaned cross-module copy, damage."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

from housesitter import sdk
from housesitter.core import installed as installed_mod
from housesitter.core.config import Config, ModuleConfig
from housesitter.core.context import ModuleContext
from housesitter.core.http import NotAllowed
from housesitter.core.registry import Registry
from housesitter.core.runner import run_command
from housesitter.core.store import FileStore


def _snapshot_cmd():
    return sdk.Command(
        name="snapshot",
        handler="snapshot",
        description="Read demo sensors.",
        fields=(sdk.Field("data.seen", "integer"),),
    )


def _versions_cmd():
    return sdk.Command(
        name="versions",
        handler="versions",
        description="Read installed versions.",
    )


def make_module(module_id, *, versions=False, reads_installed=False):
    commands = [_snapshot_cmd()]
    if versions:
        commands.append(_versions_cmd())
    attrs = {
        "id": module_id,
        "title": f"{module_id} sensor",
        "version": "0.1.0",
        "config": {},
        "http_allow": (),
        "commands": tuple(commands),
        "reads_installed": reads_installed,
        "snapshot": lambda self, ctx, params: sdk.Result(data={}),
        "versions": lambda self, ctx, params: sdk.Result(data={}),
    }
    return type(f"Module_{module_id}", (sdk.Module,), attrs)


def make_config(tmp_path: Path, modules: dict) -> Config:
    return Config(
        path=tmp_path / ".config" / "housesitter" / "config.json",
        secrets_dir=tmp_path / "secrets",
        identifiers="full",
        retention=500,
        modules=modules,
    )


def enabled(retention: int = 500) -> ModuleConfig:
    return ModuleConfig(enabled=True, retention=retention, settings={})


def disabled() -> ModuleConfig:
    return ModuleConfig(enabled=False, retention=500, settings={})


def save_versions(home: Path, module_id: str, obj: dict, second: int = 0) -> str:
    fixed = datetime(2026, 11, 4, 15, 15, second, tzinfo=timezone.utc)
    store = FileStore(
        module_id, env={"HOME": str(home)},
        clock=lambda: fixed, suffix=lambda: "0001",
    )
    return store.save("versions", obj)


def raw_versions_file(
    home: Path, module_id: str, raw: bytes, stamp: str = "20261104T151500Z",
    suffix: str = "0001",
) -> Path:
    module_dir = home / ".local" / "share" / "housesitter" / module_id
    module_dir.mkdir(parents=True, exist_ok=True)
    path = module_dir / f"versions_{stamp}_{suffix}.json"
    path.write_bytes(raw)
    os.chmod(path, 0o600)
    return path


def versions_obj(rows: list, collected_at: str = "2026-11-04T15:15:00Z") -> dict:
    return {
        "schema": "housesitter.demo.versions/1",
        "module": "demo",
        "collected_at": collected_at,
        "label": None,
        "source": {},
        "data": {"versions": rows},
        "warnings": [],
    }


def unifi_row(title="UniFi Network", model=None, version="10.5.67", count=1):
    return {"title": title, "model": model, "version": version, "count": count}


def read(home, caller, registry, config):
    return installed_mod.read_installed(
        caller, registry, config, {"HOME": str(home)}
    )


class TestReadInstalled:
    def test_one_entry_per_other_enabled_versions_module(self, tmp_path):
        caller = make_module("caller_mod", reads_installed=True)
        alpha = make_module("alpha_mod", versions=True)
        beta = make_module("beta_mod", versions=True)
        registry = Registry.from_classes([caller, alpha, beta])
        config = make_config(
            tmp_path,
            {"caller_mod": enabled(), "alpha_mod": enabled(), "beta_mod": enabled()},
        )
        save_versions(tmp_path, "alpha_mod", versions_obj([unifi_row()]))
        save_versions(
            tmp_path, "beta_mod",
            versions_obj([unifi_row(title="UniFi OS", model="UDMPRO")]),
        )
        found = read(tmp_path, "caller_mod", registry, config)
        assert [entry.module_id for entry in found] == ["alpha_mod", "beta_mod"]
        assert found[0].problem is None
        assert found[0].collected_at == datetime(
            2026, 11, 4, 15, 15, 0, tzinfo=timezone.utc
        )
        assert found[0].versions == (
            sdk.InstalledVersion(
                title="UniFi Network", model=None, version="10.5.67", count=1
            ),
        )
        assert found[1].versions[0].model == "UDMPRO"

    def test_skips_disabled_module(self, tmp_path):
        caller = make_module("caller_mod", reads_installed=True)
        other = make_module("other_mod", versions=True)
        registry = Registry.from_classes([caller, other])
        config = make_config(
            tmp_path, {"caller_mod": enabled(), "other_mod": disabled()}
        )
        save_versions(tmp_path, "other_mod", versions_obj([unifi_row()]))
        assert read(tmp_path, "caller_mod", registry, config) == ()

    def test_skips_module_without_versions_command(self, tmp_path):
        caller = make_module("caller_mod", reads_installed=True)
        other = make_module("other_mod")
        registry = Registry.from_classes([caller, other])
        config = make_config(
            tmp_path, {"caller_mod": enabled(), "other_mod": enabled()}
        )
        save_versions(tmp_path, "other_mod", versions_obj([unifi_row()]))
        assert read(tmp_path, "caller_mod", registry, config) == ()

    def test_caller_excluded_even_with_save(self, tmp_path):
        caller = make_module("caller_mod", versions=True, reads_installed=True)
        registry = Registry.from_classes([caller])
        config = make_config(tmp_path, {"caller_mod": enabled()})
        save_versions(tmp_path, "caller_mod", versions_obj([unifi_row()]))
        assert read(tmp_path, "caller_mod", registry, config) == ()

    def test_no_save_reads_as_missing(self, tmp_path):
        caller = make_module("caller_mod", reads_installed=True)
        other = make_module("other_mod", versions=True)
        registry = Registry.from_classes([caller, other])
        config = make_config(
            tmp_path, {"caller_mod": enabled(), "other_mod": enabled()}
        )
        (found,) = read(tmp_path, "caller_mod", registry, config)
        assert found.module_id == "other_mod"
        assert found.problem == "missing"
        assert found.collected_at is None
        assert found.versions == ()

    def test_damaged_newest_with_good_older_is_unreadable(self, tmp_path):
        caller = make_module("caller_mod", reads_installed=True)
        other = make_module("other_mod", versions=True)
        registry = Registry.from_classes([caller, other])
        config = make_config(
            tmp_path, {"caller_mod": enabled(), "other_mod": enabled()}
        )
        save_versions(tmp_path, "other_mod", versions_obj([unifi_row()]), second=0)
        raw_versions_file(
            tmp_path, "other_mod", b"{damaged", stamp="20261104T151501Z"
        )
        (found,) = read(tmp_path, "caller_mod", registry, config)
        assert found.problem == "unreadable"
        assert found.collected_at is None
        assert found.versions == ()

    def test_extra_keys_and_identifiers_never_returned(self, tmp_path):
        caller = make_module("caller_mod", reads_installed=True)
        other = make_module("other_mod", versions=True)
        registry = Registry.from_classes([caller, other])
        config = make_config(
            tmp_path, {"caller_mod": enabled(), "other_mod": enabled()}
        )
        obj = versions_obj([
            {
                "title": "UniFi device",
                "model": "U7PRO",
                "version": "2.3.4",
                "count": 2,
                "mac": "02:00:00:aa:bb:cc",
                "ip": "192.0.2.1",
            }
        ])
        obj["data"]["extra"] = "02:00:00:aa:bb:cc"
        obj["top_extra"] = "192.0.2.1"
        save_versions(tmp_path, "other_mod", obj)
        (found,) = read(tmp_path, "caller_mod", registry, config)
        assert found.problem is None
        assert found.versions == (
            sdk.InstalledVersion(
                title="UniFi device", model="U7PRO", version="2.3.4",
                count=2,
            ),
        )
        assert "02:00:00:aa:bb:cc" not in repr(found)
        assert "192.0.2.1" not in repr(found)

    def test_missing_model_reads_as_null(self, tmp_path):
        # Home Assistant rows have no model key: that reads as null,
        # and a null version is legal.
        caller = make_module("caller_mod", reads_installed=True)
        other = make_module("other_mod", versions=True)
        registry = Registry.from_classes([caller, other])
        config = make_config(
            tmp_path, {"caller_mod": enabled(), "other_mod": enabled()}
        )
        save_versions(
            tmp_path, "other_mod",
            versions_obj([
                {"title": "Home Assistant Core", "version": None, "count": 1},
            ]),
        )
        (found,) = read(tmp_path, "caller_mod", registry, config)
        assert found.problem is None
        assert found.versions == (
            sdk.InstalledVersion(
                title="Home Assistant Core", model=None, version=None,
                count=1,
            ),
        )

    @pytest.mark.parametrize(
        "row",
        [
            {"model": "UDMPRO", "version": "1.0", "count": 1},
            {"title": "T", "model": "UDMPRO", "count": 1},
            {"title": "T", "model": "UDMPRO", "version": "1.0"},
            {"title": 42, "version": "1.0", "count": 1},
            {"title": None, "version": "1.0", "count": 1},
            {"title": "T", "model": 42, "version": "1.0", "count": 1},
            {"title": "T", "version": 42, "count": 1},
            {"title": "T", "version": ["1.0"], "count": 1},
            {"title": "T", "version": "1.0", "count": "1"},
            {"title": "T", "version": "1.0", "count": None},
            {"title": "T", "version": "1.0", "count": [1]},
            "not-an-object",
            42,
            None,
            ["title"],
        ],
    )
    def test_bad_rows_are_unreadable(self, tmp_path, row):
        caller = make_module("caller_mod", reads_installed=True)
        other = make_module("other_mod", versions=True)
        registry = Registry.from_classes([caller, other])
        config = make_config(
            tmp_path, {"caller_mod": enabled(), "other_mod": enabled()}
        )
        save_versions(tmp_path, "other_mod", versions_obj([unifi_row(), row]))
        (found,) = read(tmp_path, "caller_mod", registry, config)
        assert found.problem == "unreadable"

    @pytest.mark.parametrize("count", [True, 0, -1, 1.5])
    def test_bad_counts_are_unreadable(self, tmp_path, count):
        caller = make_module("caller_mod", reads_installed=True)
        other = make_module("other_mod", versions=True)
        registry = Registry.from_classes([caller, other])
        config = make_config(
            tmp_path, {"caller_mod": enabled(), "other_mod": enabled()}
        )
        save_versions(
            tmp_path, "other_mod",
            versions_obj([unifi_row(count=count)]),
        )
        (found,) = read(tmp_path, "caller_mod", registry, config)
        assert found.problem == "unreadable"

    @pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity"])
    def test_non_finite_counts_are_unreadable(self, tmp_path, literal):
        caller = make_module("caller_mod", reads_installed=True)
        other = make_module("other_mod", versions=True)
        registry = Registry.from_classes([caller, other])
        config = make_config(
            tmp_path, {"caller_mod": enabled(), "other_mod": enabled()}
        )
        raw_versions_file(
            tmp_path, "other_mod",
            (
                '{"collected_at": "2026-11-04T15:15:00Z", "data": {"versions": ['
                '{"title": "T", "version": "1.0", "count": ' + literal + "}]}}"
            ).encode("utf-8"),
        )
        (found,) = read(tmp_path, "caller_mod", registry, config)
        assert found.problem == "unreadable"

    def test_huge_count_passes_through(self, tmp_path):
        # Any integer of at least 1 is a legal count, however large.
        caller = make_module("caller_mod", reads_installed=True)
        other = make_module("other_mod", versions=True)
        registry = Registry.from_classes([caller, other])
        config = make_config(
            tmp_path, {"caller_mod": enabled(), "other_mod": enabled()}
        )
        big = 10**400
        save_versions(
            tmp_path, "other_mod", versions_obj([unifi_row(count=big)])
        )
        (found,) = read(tmp_path, "caller_mod", registry, config)
        assert found.problem is None
        assert found.versions[0].count == big

    @pytest.mark.parametrize("data", ["nope", ["versions"], None, 42])
    def test_wrong_data_type_is_unreadable(self, tmp_path, data):
        caller = make_module("caller_mod", reads_installed=True)
        other = make_module("other_mod", versions=True)
        registry = Registry.from_classes([caller, other])
        config = make_config(
            tmp_path, {"caller_mod": enabled(), "other_mod": enabled()}
        )
        obj = versions_obj([unifi_row()])
        obj["data"] = data
        save_versions(tmp_path, "other_mod", obj)
        (found,) = read(tmp_path, "caller_mod", registry, config)
        assert found.problem == "unreadable"

    def test_missing_data_is_unreadable(self, tmp_path):
        caller = make_module("caller_mod", reads_installed=True)
        other = make_module("other_mod", versions=True)
        registry = Registry.from_classes([caller, other])
        config = make_config(
            tmp_path, {"caller_mod": enabled(), "other_mod": enabled()}
        )
        obj = versions_obj([unifi_row()])
        del obj["data"]
        save_versions(tmp_path, "other_mod", obj)
        (found,) = read(tmp_path, "caller_mod", registry, config)
        assert found.problem == "unreadable"

    @pytest.mark.parametrize(
        "rows", [{"title": "T"}, "nope", None, 42]
    )
    def test_wrong_versions_type_is_unreadable(self, tmp_path, rows):
        caller = make_module("caller_mod", reads_installed=True)
        other = make_module("other_mod", versions=True)
        registry = Registry.from_classes([caller, other])
        config = make_config(
            tmp_path, {"caller_mod": enabled(), "other_mod": enabled()}
        )
        obj = versions_obj([unifi_row()])
        obj["data"]["versions"] = rows
        save_versions(tmp_path, "other_mod", obj)
        (found,) = read(tmp_path, "caller_mod", registry, config)
        assert found.problem == "unreadable"

    def test_missing_versions_is_unreadable(self, tmp_path):
        caller = make_module("caller_mod", reads_installed=True)
        other = make_module("other_mod", versions=True)
        registry = Registry.from_classes([caller, other])
        config = make_config(
            tmp_path, {"caller_mod": enabled(), "other_mod": enabled()}
        )
        obj = versions_obj([unifi_row()])
        del obj["data"]["versions"]
        save_versions(tmp_path, "other_mod", obj)
        (found,) = read(tmp_path, "caller_mod", registry, config)
        assert found.problem == "unreadable"

    def test_501_rows_are_unreadable(self, tmp_path):
        caller = make_module("caller_mod", reads_installed=True)
        other = make_module("other_mod", versions=True)
        registry = Registry.from_classes([caller, other])
        config = make_config(
            tmp_path, {"caller_mod": enabled(), "other_mod": enabled()}
        )
        rows = [unifi_row(title=f"Device {n}") for n in range(501)]
        save_versions(tmp_path, "other_mod", versions_obj(rows))
        (found,) = read(tmp_path, "caller_mod", registry, config)
        assert found.problem == "unreadable"

    def test_500_rows_are_allowed(self, tmp_path):
        caller = make_module("caller_mod", reads_installed=True)
        other = make_module("other_mod", versions=True)
        registry = Registry.from_classes([caller, other])
        config = make_config(
            tmp_path, {"caller_mod": enabled(), "other_mod": enabled()}
        )
        rows = [unifi_row(title=f"Device {n}") for n in range(500)]
        save_versions(tmp_path, "other_mod", versions_obj(rows))
        (found,) = read(tmp_path, "caller_mod", registry, config)
        assert found.problem is None
        assert len(found.versions) == 500

    def test_hostile_titles_are_cleaned(self, tmp_path):
        caller = make_module("caller_mod", reads_installed=True)
        other = make_module("other_mod", versions=True)
        registry = Registry.from_classes([caller, other])
        config = make_config(
            tmp_path, {"caller_mod": enabled(), "other_mod": enabled()}
        )
        obj = versions_obj([
            unifi_row(title="a\x00b\u202ec\u200bd\u00ade"),
            unifi_row(title="  spaced   out  "),
            unifi_row(title="lone-\udc00-surrogate"),
        ])
        # Written raw: the store's own save path cannot encode a lone
        # surrogate, but a hand-edited file can carry its escape.
        raw_versions_file(
            tmp_path, "other_mod",
            json.dumps(obj, ensure_ascii=True).encode("utf-8"),
        )
        (found,) = read(tmp_path, "caller_mod", registry, config)
        assert found.problem is None
        assert [row.title for row in found.versions] == [
            "abcde",
            "spaced out",
            "lone--surrogate",
        ]

    def test_long_title_is_capped(self, tmp_path):
        caller = make_module("caller_mod", reads_installed=True)
        other = make_module("other_mod", versions=True)
        registry = Registry.from_classes([caller, other])
        config = make_config(
            tmp_path, {"caller_mod": enabled(), "other_mod": enabled()}
        )
        save_versions(
            tmp_path, "other_mod",
            versions_obj([unifi_row(title="t" * 10_000)]),
        )
        (found,) = read(tmp_path, "caller_mod", registry, config)
        assert found.problem is None
        assert found.versions[0].title == "t" * 64

    @pytest.mark.parametrize(
        "collected_at",
        ["not-a-date", "2026-02-30T15:15:00Z", "2026-13-45T99:99:99Z", ""],
    )
    def test_bad_collected_at_is_unreadable(self, tmp_path, collected_at):
        caller = make_module("caller_mod", reads_installed=True)
        other = make_module("other_mod", versions=True)
        registry = Registry.from_classes([caller, other])
        config = make_config(
            tmp_path, {"caller_mod": enabled(), "other_mod": enabled()}
        )
        save_versions(
            tmp_path, "other_mod",
            versions_obj([unifi_row()], collected_at=collected_at),
        )
        (found,) = read(tmp_path, "caller_mod", registry, config)
        assert found.problem == "unreadable"

    def test_missing_collected_at_is_unreadable(self, tmp_path):
        caller = make_module("caller_mod", reads_installed=True)
        other = make_module("other_mod", versions=True)
        registry = Registry.from_classes([caller, other])
        config = make_config(
            tmp_path, {"caller_mod": enabled(), "other_mod": enabled()}
        )
        obj = versions_obj([unifi_row()])
        del obj["collected_at"]
        save_versions(tmp_path, "other_mod", obj)
        (found,) = read(tmp_path, "caller_mod", registry, config)
        assert found.problem == "unreadable"

    def test_deeply_nested_json_is_unreadable(self, tmp_path):
        caller = make_module("caller_mod", reads_installed=True)
        other = make_module("other_mod", versions=True)
        registry = Registry.from_classes([caller, other])
        config = make_config(
            tmp_path, {"caller_mod": enabled(), "other_mod": enabled()}
        )
        nested = "[" * 6000 + "]" * 6000
        raw_versions_file(
            tmp_path, "other_mod",
            (
                '{"collected_at": "2026-11-04T15:15:00Z", "data": {"versions": '
                + nested + "}}"
            ).encode("utf-8"),
        )
        (found,) = read(tmp_path, "caller_mod", registry, config)
        assert found.problem == "unreadable"

    def test_symlinked_save_is_unreadable(self, tmp_path):
        caller = make_module("caller_mod", reads_installed=True)
        other = make_module("other_mod", versions=True)
        registry = Registry.from_classes([caller, other])
        config = make_config(
            tmp_path, {"caller_mod": enabled(), "other_mod": enabled()}
        )
        good = save_versions(
            tmp_path, "other_mod", versions_obj([unifi_row()]), second=0
        )
        module_dir = tmp_path / ".local" / "share" / "housesitter" / "other_mod"
        link = module_dir / "versions_20261104T151501Z_0002.json"
        link.symlink_to(module_dir / (good + ".json"))
        (found,) = read(tmp_path, "caller_mod", registry, config)
        assert found.problem == "unreadable"

    @pytest.mark.parametrize("raw", [b"", b"{damaged", b"[1, 2]", b"42", b"null"])
    def test_damaged_files_are_unreadable(self, tmp_path, raw):
        caller = make_module("caller_mod", reads_installed=True)
        other = make_module("other_mod", versions=True)
        registry = Registry.from_classes([caller, other])
        config = make_config(
            tmp_path, {"caller_mod": enabled(), "other_mod": enabled()}
        )
        raw_versions_file(tmp_path, "other_mod", raw)
        (found,) = read(tmp_path, "caller_mod", registry, config)
        assert found.problem == "unreadable"

    def test_unsafe_directory_is_unreadable(self, tmp_path):
        caller = make_module("caller_mod", reads_installed=True)
        other = make_module("other_mod", versions=True)
        registry = Registry.from_classes([caller, other])
        config = make_config(
            tmp_path, {"caller_mod": enabled(), "other_mod": enabled()}
        )
        root = tmp_path / ".local" / "share" / "housesitter"
        root.mkdir(parents=True)
        (tmp_path / "real").mkdir()
        (root / "other_mod").symlink_to(tmp_path / "real")
        (found,) = read(tmp_path, "caller_mod", registry, config)
        assert found.problem == "unreadable"


class TestContextInstalled:
    def _context(self, module_cls, **kwargs):
        import time

        return ModuleContext(
            module_cls(),
            {},
            secrets_dir="/nonexistent",
            deadline_monotonic=time.monotonic() + 60,
            **kwargs,
        )

    def test_without_opt_in_raises_not_allowed(self):
        ctx = self._context(make_module("plain_mod"))
        with pytest.raises(NotAllowed):
            ctx.installed()

    def test_without_reader_raises_not_implemented(self):
        ctx = self._context(make_module("opt_mod", reads_installed=True))
        with pytest.raises(NotImplementedError):
            ctx.installed()

    def test_returns_reader_tuple(self):
        entry = sdk.InstalledVersions("other_mod", None, (), "missing")
        ctx = self._context(
            make_module("opt_mod", reads_installed=True),
            installed_reader=lambda: (entry,),
        )
        assert ctx.installed() == (entry,)

    def test_runner_wires_installed(self, tmp_path):
        def snapshot(self, ctx, params):
            return sdk.Result(data={"seen": len(ctx.installed())})

        watcher = make_module("watcher_mod", reads_installed=True)
        watcher.snapshot = snapshot
        other = make_module("other_mod", versions=True)
        registry = Registry.from_classes([watcher, other])
        (tmp_path / ".config" / "housesitter").mkdir(parents=True)
        (tmp_path / ".config" / "housesitter" / "config.json").write_text(
            json.dumps({
                "modules": {"watcher_mod": {}, "other_mod": {}},
            })
        )
        save_versions(tmp_path, "other_mod", versions_obj([unifi_row()]))
        outcome = run_command(
            "housesitter.watcher_mod.snapshot", {},
            registry=registry, env={"HOME": str(tmp_path)},
        )
        assert outcome.exit_code == 0
        assert outcome.envelope["data"] == {"seen": 1}

    def test_runner_maps_missing_opt_in_to_not_allowed(self, tmp_path):
        def snapshot(self, ctx, params):
            ctx.installed()
            return sdk.Result(data={"seen": 0})  # pragma: no cover

        watcher = make_module("watcher_mod")
        watcher.snapshot = snapshot
        registry = Registry.from_classes([watcher])
        (tmp_path / ".config" / "housesitter").mkdir(parents=True)
        (tmp_path / ".config" / "housesitter" / "config.json").write_text(
            json.dumps({"modules": {"watcher_mod": {}}})
        )
        outcome = run_command(
            "housesitter.watcher_mod.snapshot", {},
            registry=registry, env={"HOME": str(tmp_path)},
        )
        assert outcome.exit_code == 1
        assert outcome.envelope["error"]["code"] == "not_allowed"


class TestInstalledDataclasses:
    def test_version_freezes_and_validates(self):
        row = sdk.InstalledVersion(title="T", model=None, version="1", count=1)
        with pytest.raises(AttributeError):
            row.count = 2  # frozen
        with pytest.raises(ValueError):
            sdk.InstalledVersion(title=42, model=None, version="1", count=1)
        with pytest.raises(ValueError):
            sdk.InstalledVersion(title="T", model=42, version="1", count=1)
        with pytest.raises(ValueError):
            sdk.InstalledVersion(title="T", model=None, version="1", count=0)
        with pytest.raises(ValueError):
            sdk.InstalledVersion(title="T", model=None, version="1", count=True)

    def test_versions_freezes_and_validates(self):
        row = sdk.InstalledVersion(title="T", model=None, version="1", count=1)
        entry = sdk.InstalledVersions(
            "other_mod", datetime(2026, 11, 4, 15, 15, tzinfo=timezone.utc),
            [row], None,
        )
        assert entry.versions == (row,)
        with pytest.raises(ValueError):
            sdk.InstalledVersions("other_mod", None, ["nope"], None)
        with pytest.raises(ValueError):
            sdk.InstalledVersions("other_mod", None, (), "bogus")
        naive = datetime(2026, 11, 4, 15, 15, 0)
        with pytest.raises(ValueError):
            sdk.InstalledVersions("other_mod", naive, (), None)


def test_wiring_failure_is_not_an_empty_answer(tmp_path):
    # An empty tuple means "nothing else is enabled". A broken registry
    # must not look like that, or a watch would go blind silently.
    class Broken:
        @property
        def modules(self):
            raise RuntimeError("broken")

    with pytest.raises(RuntimeError):
        read(tmp_path, "caller_mod", Broken(), None)
