"""Pin the installed build stamp reader (``housesitter.core.build``).

The stamp file is never planted in the real checkout: parallel test
workers share the filesystem, so a planted ``_build.json`` would leak
into other tests' ``--version``/doctor/status runs. These tests point
``importlib.resources`` at a per-test directory instead.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
from pathlib import Path

import pytest

from housesitter.core import build as build_mod

COMMIT40 = "0123456789abcdef0123456789abcdef01234567"


class _Files:
    """Stub for ``importlib.resources.files`` rooted at a directory."""

    def __init__(self, root):
        self._root = Path(root)

    def __truediv__(self, name):
        return _Ref(self._root / name)


class _Ref:
    """Stub for the ``_build.json`` traversable."""

    def __init__(self, path):
        self._path = path

    def is_file(self):
        return self._path.is_file()

    @property
    def _stub_path(self):
        return self._path


@pytest.fixture
def stamp_dir(tmp_path, monkeypatch):
    root = tmp_path / "pkg"
    root.mkdir()
    monkeypatch.setattr(
        build_mod.importlib.resources,
        "files",
        lambda package: _Files(root),
    )
    monkeypatch.setattr(
        build_mod.importlib.resources,
        "as_file",
        lambda ref: contextlib.nullcontext(ref._stub_path),
    )
    return root


def write_stamp(root, raw):
    # type: (Path, bytes) -> None
    (root / "_build.json").write_bytes(raw)


def test_valid_stamp(stamp_dir):
    write_stamp(stamp_dir, b'{"commit": "%s", "dirty": false}' % COMMIT40.encode())
    assert build_mod.read_build() == {"commit": COMMIT40, "dirty": False}


def test_valid_stamp_dirty_true_and_short_commit(stamp_dir):
    write_stamp(stamp_dir, b'{"commit": "abcdef1", "dirty": true}')
    assert build_mod.read_build() == {"commit": "abcdef1", "dirty": True}


def test_valid_stamp_whitespace_and_key_order(stamp_dir):
    write_stamp(
        stamp_dir,
        b'{\n  "dirty" : true ,\n  "commit" : "abcdef123456" \n}\n',
    )
    assert build_mod.read_build() == {"commit": "abcdef123456", "dirty": True}


def test_missing_file_is_no_stamp(stamp_dir):
    assert build_mod.read_build() is None


def test_directory_at_stamp_path_is_no_stamp(stamp_dir):
    (stamp_dir / "_build.json").mkdir()
    assert build_mod.read_build() is None


def test_symlink_is_no_stamp(stamp_dir):
    target = stamp_dir / "real.json"
    target.write_bytes(b'{"commit": "%s", "dirty": false}' % COMMIT40.encode())
    (stamp_dir / "_build.json").symlink_to(target)
    assert build_mod.read_build() is None


def test_broken_symlink_is_no_stamp(stamp_dir):
    (stamp_dir / "_build.json").symlink_to(stamp_dir / "nowhere.json")
    assert build_mod.read_build() is None


def test_oversized_file_is_no_stamp(stamp_dir):
    write_stamp(stamp_dir, b'{"commit": "%s", "dirty": false, "pad": "%s"}'
                % (COMMIT40.encode(), b"x" * 2048))
    assert build_mod.read_build() is None


def test_size_cap_boundary(stamp_dir):
    body = b'{"commit": "abcdef123456", "dirty": false}'
    assert len(body) < 1024
    write_stamp(stamp_dir, body + b" " * (1024 - len(body)))
    assert (stamp_dir / "_build.json").stat().st_size == 1024
    assert build_mod.read_build() == {"commit": "abcdef123456", "dirty": False}
    write_stamp(stamp_dir, body + b" " * (1025 - len(body)))
    assert (stamp_dir / "_build.json").stat().st_size == 1025
    assert build_mod.read_build() is None


@pytest.mark.parametrize("raw", [
    b"not json",
    b"",
    b"   ",
    b"null",
    b"[]",
    b'"just a string"',
    b"42",
    b'{"commit": "abcdef123456", "dirty": false} trailing',
    b'{"commit": "abcdef123456", "dirty": NaN}',
    b'{"commit": "abcdef123456", "dirty": Infinity}',
    b'\xef\xbb\xbf{"commit": "abcdef123456", "dirty": false}',
    b'{"commit": "abcdef123456", "dirty": false,',
    b'{"commit": "ab\x01cd", "dirty": false}',
    b"\xff\xfe\x00not-utf8",
])
def test_malformed_json_is_no_stamp(stamp_dir, raw):
    write_stamp(stamp_dir, raw)
    assert build_mod.read_build() is None


@pytest.mark.parametrize("obj", [
    {},
    {"commit": "abcdef123456"},
    {"dirty": False},
    {"commit": "abcdef123456", "dirty": False, "extra": 1},
    {"commit": "abcdef123456", "dirty": False, "COMMIT": "x"},
])
def test_wrong_keys_are_no_stamp(stamp_dir, obj):
    write_stamp(stamp_dir, json.dumps(obj).encode())
    assert build_mod.read_build() is None


def test_duplicate_keys_are_no_stamp(stamp_dir):
    write_stamp(
        stamp_dir,
        b'{"commit": "abcdef123456", "commit": "abcdef123457", "dirty": false}',
    )
    assert build_mod.read_build() is None


@pytest.mark.parametrize("commit", [
    "ABCDEF123456",
    "abcdef",
    "a" * 41,
    "abcdef12345g",
    " abcdef123456",
    "abcdef123456 ",
    "",
    "../etc/passwd",
    "<script>alert(1)</script>",
    "0123456789abcdef0123456789abcdef0123456\n",
])
def test_bad_commit_values_are_no_stamp(stamp_dir, commit):
    write_stamp(
        stamp_dir, json.dumps({"commit": commit, "dirty": False}).encode()
    )
    assert build_mod.read_build() is None


@pytest.mark.parametrize("dirty", [0, 1, "false", "true", None, [], {}])
def test_non_bool_dirty_is_no_stamp(stamp_dir, dirty):
    write_stamp(
        stamp_dir, json.dumps({"commit": "abcdef123456", "dirty": dirty}).encode()
    )
    assert build_mod.read_build() is None


@pytest.mark.parametrize("commit", [None, 123, True, ["abcdef123456"], {"hex": "abcdef123456"}])
def test_non_string_commit_is_no_stamp(stamp_dir, commit):
    write_stamp(
        stamp_dir, json.dumps({"commit": commit, "dirty": False}).encode()
    )
    assert build_mod.read_build() is None


def test_hostile_content_never_surfaces(stamp_dir):
    # Even a hostile file reads as "no stamp": the reader returns None
    # and reports nothing of the file's bytes.
    hostile = (
        b'{"commit": "<script>alert(document.cookie)</script>", '
        b'"dirty": false, "x": "' + b"A" * 900 + b'"}'
    )
    write_stamp(stamp_dir, hostile)
    assert build_mod.read_build() is None


def test_files_lookup_failure_is_no_stamp(monkeypatch):
    def boom(package):
        raise RuntimeError("resources gone")

    monkeypatch.setattr(build_mod.importlib.resources, "files", boom)
    assert build_mod.read_build() is None


def test_as_file_failure_is_no_stamp(stamp_dir, monkeypatch):
    def boom(ref):
        raise RuntimeError("cannot materialise")

    monkeypatch.setattr(build_mod.importlib.resources, "as_file", boom)
    write_stamp(stamp_dir, b'{"commit": "abcdef123456", "dirty": false}')
    assert build_mod.read_build() is None


def test_unreadable_file_is_no_stamp(stamp_dir):
    if os.geteuid() == 0:
        pytest.skip("root reads through mode 0")
    path = stamp_dir / "_build.json"
    write_stamp(stamp_dir, b'{"commit": "abcdef123456", "dirty": false}')
    path.chmod(0)
    try:
        assert build_mod.read_build() is None
    finally:
        path.chmod(0o600)


def test_read_build_with_real_resources(tmp_path, monkeypatch):
    # No stubbing of importlib.resources.files or as_file: a temp
    # housesitter package on sys.path holds the stamp, so a
    # package-data or resource-path change breaks this test.
    pkgdir = tmp_path / "realpkg" / "housesitter"
    pkgdir.mkdir(parents=True)
    (pkgdir / "__init__.py").write_text("# temp housesitter\n", encoding="utf-8")
    (pkgdir / "_build.json").write_text(
        '{"commit": "abcdef123456", "dirty": true}', encoding="utf-8"
    )
    monkeypatch.syspath_prepend(str(tmp_path / "realpkg"))
    saved = {
        key: mod
        for key, mod in sys.modules.items()
        if key == "housesitter" or key.startswith("housesitter.")
    }
    for key in saved:
        del sys.modules[key]
    try:
        assert build_mod.read_build() == {
            "commit": "abcdef123456",
            "dirty": True,
        }
    finally:
        for key in list(sys.modules.keys()):
            if key == "housesitter" or key.startswith("housesitter."):
                del sys.modules[key]
        sys.modules.update(saved)
