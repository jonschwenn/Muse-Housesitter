"""The installed build stamp (``housesitter/_build.json``).

The installer writes the stamp into the source copy it builds from, so
an installed copy records the git commit it came from and whether that
checkout had uncommitted changes. The file is never committed: a dev
checkout or CI tree has no stamp. ``--version``, doctor, and the status
page all read through :func:`read_build`.
"""

from __future__ import annotations

import importlib.resources
import json
import re

_BUILD_FILE = "_build.json"

# The stamp is two short fields; anything bigger is not ours.
_BUILD_MAX_BYTES = 1024

_COMMIT_RE = re.compile(r"[0-9a-f]{7,40}")


def _no_duplicates(pairs: list) -> dict:
    """``object_pairs_hook`` that rejects duplicate keys."""
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate key: {key!r}")
        obj[key] = value
    return obj


def _reject_constant(value: str) -> object:
    """``parse_constant`` that rejects NaN and Infinity."""
    raise ValueError(f"invalid JSON constant: {value}")


def read_build() -> dict | None:
    """``{"commit": hex, "dirty": bool}``, or None with no valid stamp.

    Never raises and never reports file contents: a missing file, a
    symlink, an oversize file, bad JSON, wrong keys, or bad values all
    read as "no stamp".
    """
    try:
        ref = importlib.resources.files("housesitter") / _BUILD_FILE
    except Exception:
        return None
    try:
        if not ref.is_file():
            return None
    except Exception:
        return None
    try:
        with importlib.resources.as_file(ref) as path:
            try:
                if path.is_symlink():
                    return None
                with path.open("rb") as handle:
                    raw = handle.read(_BUILD_MAX_BYTES + 1)
            except OSError:
                return None
    except Exception:
        return None
    if len(raw) > _BUILD_MAX_BYTES:
        return None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    try:
        obj = json.loads(
            text,
            object_pairs_hook=_no_duplicates,
            parse_constant=_reject_constant,
        )
    except Exception:
        return None
    if not isinstance(obj, dict) or set(obj) != {"commit", "dirty"}:
        return None
    commit = obj["commit"]
    dirty = obj["dirty"]
    if not isinstance(commit, str) or _COMMIT_RE.fullmatch(commit) is None:
        return None
    if not isinstance(dirty, bool):
        return None
    return {"commit": commit, "dirty": dirty}
