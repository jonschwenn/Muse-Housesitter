#!/usr/bin/env python3
"""Build the before/after evidence report for a PR (docs/REVIEW.md, "Evidence").

Runs every scenario in the head tree's scenarios file against two source
trees, the PR's base and its head, and writes one Markdown report: a summary
table, then a diff for every scenario whose output changed. The structured
results (results.json) carry each scenario's full rendered before and after
text; the report's omission notices point at it.

Safety: each run gets a fresh, empty HOME and a minimal environment (the same
variables the Muse SDK gives drop-in commands), so no real config, secret, or
saved snapshot can be read. The script refuses to start if it looks like it
is running on a machine with a real Housesitter setup. Before writing
anything, it scans the results and the rendered report for the planted-secret
marker that every planted test value contains. If the marker appears anywhere,
it writes neither file and exits 2, so a bug that prints a planted secret can
never publish it.

When a scenario's head run exits with a code it doesn't expect, both files are
still written, and the script exits 3 so the job fails with the report to read.

Usage:
    python scripts/pr_evidence.py --base-tree BASE --head-tree HEAD \
        --out evidence.md --results-out results.json \
        --base-sha <40 hex> --head-sha <40 hex>
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import secrets
import select
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

SCENARIOS = Path("tests/evidence/scenarios.json")
# GitHub caps a step summary at 1,048,576 bytes; the report stays under
# 1,000,000 so it always fits the evidence job's summary page.
MAX_REPORT_BYTES = 1_000_000
RUN_TIMEOUT_S = 60
VOLATILE = "<volatile>"


class ReportTooLarge(Exception):
    """The report cannot fit its budget: even the header plus the summary
    table, with no scenario section included, is over MAX_REPORT_BYTES."""

# Fake-controller evidence (Decision 9, option A). A scenario with a "fake"
# key runs the HEAD tree's scripts/fake_unifi.py on 127.0.0.1 with an
# ephemeral port, serving the HEAD tree's fixtures, and points the run's
# fresh HOME at it with a written config plus secrets file — the same files
# a user would set up (install/config.example.json). Both the base and the
# head run see the SAME fake, so the diff shows only code changes. The base
# tree's fake and fixtures are never used.
#
#   "fake": {"module": "unifi_wifi",                # or "home_assistant"
#            "fixture_set": "typical",              # typical|empty|large
#            "reject_login": false,                 # 401 on every login (UniFi)
#            "reject_token": false,                 # 401 on every HA read
#            "bad_fingerprint": false,              # pin a wrong fingerprint
#            "admin_role": false},                  # UniFi: self is an admin;
#                                                 # HA: access probe is 400
#   "steps": [{"argv": [...]}, ...]                 # sharing one HOME
#   "render": "data-counts"                        # optional: project every
#                                                 # list inside "data" to an
#                                                 # "<N items>" count string
#                                                 # (default "full" renders
#                                                 # every record)
#
# A scenario with ``"fake": {"module": "security_watch",
# "fixture_set": NAME}`` instead runs every step through the HEAD tree's
# scripts/fake_feeds.py, which answers the module's fixed public hosts
# from HEAD's ``tests/fixtures/security_watch/evidence/NAME.json``
# without touching the network. No certificate or server is started.
# The builder writes the config (security_watch plus the fixture's
# ``installed`` modules, enabled) and one ``versions`` save per listed
# module into the scenario's HOME once, before the first step. Base and
# head share the HEAD script and fixtures. Any scenario touching
# security_watch without this block is refused.
#
# Without "steps", one step runs scenario["argv"]. Every step's argv may
# carry $saved_id(N), $more_command(N), or $more_params(N), replaying step
# N's envelope (the follow-up page replays step 0's "more" call exactly).
# Steps render with one header each, so a reviewer can tell which step
# produced which output. "data-counts" keeps scalars, dicts, and everything
# outside "data" (truncated, more, warnings, source, schema) in full, so
# summary counts and paging behaviour still diff; the step header says so.
# Every planted secret value in the repo contains this marker: the evidence
# password and Home Assistant token below, the UniFi hostile fixtures, and
# any future planted token. Any appearance in published output is treated as
# a leak (see _refuse_leak).
LEAK_MARKER = "PLANTED-SECRET"
EVIDENCE_PASSWORD = LEAK_MARKER + "-evidence-unifi-wifi-01"
EVIDENCE_HA_TOKEN = LEAK_MARKER + "-evidence-home-assistant-01"
FAKE_SCRIPT = Path("scripts/fake_unifi.py")
FEEDS_SCRIPT = Path("scripts/fake_feeds.py")
FEEDS_EVIDENCE_DIR = Path("tests/fixtures/security_watch/evidence")
FAKE_BOOT_TIMEOUT_S = 30
FIXTURE_SETS = ("typical", "empty", "large")
FAKE_MODULES = ("unifi_wifi", "home_assistant", "security_watch")
_FEEDS_FLAGS = ("reject_login", "reject_token", "bad_fingerprint", "admin_role")
_FEEDS_ROW_KEYS = frozenset({"title", "model", "version", "count"})
_FEEDS_MODULE_ID_RE = re.compile(r"[a-z][a-z0-9_]*")


class FakeError(Exception):
    """The evidence run itself cannot proceed (a missing prerequisite or a
    fake that cannot start under HOUSESITTER_REQUIRE_TEST_TOOLS=1).
    Unlike a skip, this aborts the run."""


class _SkipScenario(Exception):
    """A single scenario's fake could not be provided; the scenario reports
    as skipped with this reason instead of being dropped."""


def tools_required() -> bool:
    """True when a missing test prerequisite must fail instead of skip."""
    return os.environ.get("HOUSESITTER_REQUIRE_TEST_TOOLS") == "1"


def report_len(body: str) -> int:
    """Byte length of the report as written: the budget is in bytes, so a
    character count would under-measure multi-byte text."""
    return len(body.encode())


# Omission notices name the dropped sections, so their length is bounded by
# construction: at most this many headings, then "and N more". Every
# fitting decision below measures the notice itself, so an unbounded
# heading list can never push the report over budget on its own
# (review round 4, finding 1).
MAX_OMITTED_SHOWN = 5


def omission_notice(omitted: list[str]) -> str:
    """Bounded notice naming the dropped sections."""
    shown = omitted[:MAX_OMITTED_SHOWN]
    text = "**Omitted to fit the report budget:** " + ", ".join(shown)
    if len(omitted) > len(shown):
        text += f", and {len(omitted) - len(shown)} more"
    return (
        "\n"
        + text
        + ". See `results.json` in the `evidence` artifact for the full text.\n"
    )


def _section_heading(section: str) -> str:
    # Sections built by scenario_section carry their id-only label, so the
    # omission notice names ids, not whole titles (a huge title would
    # otherwise blow the notice itself over budget). Plain strings fall
    # back to the heading line.
    label = getattr(section, "label", None)
    if label is not None:
        return label
    return section.split("\n", 1)[0].removeprefix("### ")


def assemble_text(top: str, sections: list[str], keep: int) -> str:
    """The top plus the first ``keep`` sections and the omission notice."""
    body = top + "\n".join(sections[:keep])
    if keep != len(sections):
        omitted = [_section_heading(s) for s in sections[keep:]]
        body += omission_notice(omitted)
    return body


class TextSection(str):
    """One scenario's evidence section, in full.

    It is a plain string (the full form: diff plus the full before and
    after copies) that also carries ``compact``: the same heading, command
    and diff without the copies. Shrinking swaps a section for its compact
    form before any section is dropped.
    """

    compact: str
    label: str | None

    def __new__(
        cls, full: str, compact: str, label: str | None = None
    ) -> TextSection:
        section = super().__new__(cls, full)
        section.compact = compact
        section.label = label
        return section


# A JSON string escape for a newline: a backslash-n preceded by an even
# number of backslashes (so an escaped backslash followed by "n" is not one).
_NEWLINE_ESCAPE_RE = re.compile(r"(?<!\\)(?:\\\\)*\\n")

SPLIT_NOTE = (
    "In the diff below, lines are also broken after each `\\n` escape, so "
    "long one-line text (such as a SKILL.md inside JSON) diffs line by line. "
    "A line ending in `\\n ⏎` has a real line break after the escape."
)
COPIES_OMITTED_NOTE = (
    "Full before and after copies omitted to fit the report budget. "
    "See `results.json` in the `evidence` artifact for the full text."
)
# No side hands the matcher more than this many lines. Above it, split
# pieces fall back to whole physical lines; above it again, the diff shows
# every before line removed and every after line added, with no matching.
MAX_DIFF_PIECES = 20_000
NO_NEWLINE_MARK = "\\ No newline at end of file"
REAL_BREAK_MARK = " ⏎"
_ENDS_WITH_ESCAPE_RE = re.compile(r"(?<!\\)(?:\\\\)*\\n\Z")


def physical_lines(text: str) -> list[str]:
    """Lines split on "\\n" only, each keeping its "\\n" (the last may lack one)."""
    lines = text.split("\n")
    out = [line + "\n" for line in lines[:-1]]
    if lines[-1]:
        out.append(lines[-1])
    return out


def diff_pieces(text: str, limit: int | None = None) -> list[tuple[str, bool]] | None:
    """Pieces for diffing: each line is also split after every \\n escape.

    Each piece is ``(text, added_break)``. ``added_break`` is True when the
    piece ends at an escape where this split, not ``text``, breaks the
    line; such a piece is shown with a line break after it. Comparing the
    pairs, not the shown lines, keeps an added break from ever matching a
    real one, so a change of only a real line break still shows. Joining
    the texts gives back ``text`` exactly. With ``limit``, returns None as
    soon as there would be more than ``limit`` pieces.
    """
    pieces = []
    for line in physical_lines(text):
        content_end = len(line)
        if line.endswith("\n"):
            content_end -= 2 if line.endswith("\r\n") else 1
        start = 0
        for match in _NEWLINE_ESCAPE_RE.finditer(line, 0, content_end):
            if match.end() < content_end:
                pieces.append((line[start:match.end()], True))
                start = match.end()
                if limit is not None and len(pieces) > limit:
                    return None
        pieces.append((line[start:], False))
        if limit is not None and len(pieces) > limit:
            return None
    return pieces


def _shown(piece: tuple[str, bool], split: bool) -> str:
    """One piece as a diff line body. In a split diff, a real line break
    right after a \\n escape is marked, so it can't be read as an added one."""
    text, added_break = piece
    if added_break:
        return text + "\n"
    if not text.endswith("\n"):
        return text + "\n" + NO_NEWLINE_MARK + "\n"
    if split:
        ending = "\r\n" if text.endswith("\r\n") else "\n"
        content = text[: -len(ending)]
        if _ENDS_WITH_ESCAPE_RE.search(content):
            return content + REAL_BREAK_MARK + ending
    return text


def _range(start: int, stop: int) -> str:
    """A unified diff hunk range, as difflib writes it."""
    length = stop - start
    if length == 1:
        return str(start + 1)
    if length == 0:
        return f"{start},0"
    return f"{start + 1},{length}"


def unified_diff_text(before_text: str, after_text: str) -> tuple[str, bool]:
    """A unified diff of the two texts, and whether lines were split.

    Lines are split after \\n escapes (see diff_pieces) unless either side
    would exceed MAX_DIFF_PIECES pieces; then whole physical lines are
    compared, as before splitting existed. If either side has more than
    MAX_DIFF_PIECES physical lines too, nothing is matched: one hunk
    removes every before line and adds every after line. A missing final
    line break is marked as git marks it, so a joined last line can't hide
    a change.
    """
    if before_text == after_text:
        return "", False
    before = diff_pieces(before_text, MAX_DIFF_PIECES)
    after = diff_pieces(after_text, MAX_DIFF_PIECES)
    if before is None or after is None:
        before = [(line, False) for line in physical_lines(before_text)]
        after = [(line, False) for line in physical_lines(after_text)]
    split = any(added for _, added in before) or any(added for _, added in after)
    if len(before) > MAX_DIFF_PIECES or len(after) > MAX_DIFF_PIECES:
        groups = [[("replace", 0, len(before), 0, len(after))]]
    else:
        groups = difflib.SequenceMatcher(None, before, after).get_grouped_opcodes(3)
    out = []
    for group in groups:
        if not out:
            out += ["--- before\n", "+++ after\n"]
        first, last = group[0], group[-1]
        out.append(f"@@ -{_range(first[1], last[2])} +{_range(first[3], last[4])} @@\n")
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                out += [" " + _shown(piece, split) for piece in before[i1:i2]]
                continue
            out += ["-" + _shown(piece, split) for piece in before[i1:i2]]
            out += ["+" + _shown(piece, split) for piece in after[j1:j2]]
    return "".join(out), split


def scenario_section(
    heading: str,
    command: str,
    before_text: str,
    after_text: str,
    label: str | None = None,
) -> TextSection:
    """Build one changed scenario's section from already-safe parts.

    ``heading`` and ``command`` must already be code-spanned; the texts are
    shown only inside fences. ``label`` is the id-only name the omission
    notice uses when this section is dropped.
    """
    diff, split = unified_diff_text(before_text, after_text)
    lead = heading + "\n\n" + command + "\n\n"
    if split:
        lead += SPLIT_NOTE + "\n\n"
    lead += fence(diff, "diff")
    full = (
        lead
        + "\n<details><summary>Full before</summary>\n\n"
        + fence(before_text)
        + "\n</details>\n<details><summary>Full after</summary>\n\n"
        + fence(after_text)
        + "\n</details>\n"
    )
    compact_text = lead + "\n" + COPIES_OMITTED_NOTE + "\n"
    compact = TextSection(compact_text, compact_text, label)
    return TextSection(full, compact, label)


def compaction_steps(sections: list) -> list[list[str]]:
    """Section lists from fullest to leanest, every section still present.

    The first list is every section in full. Each next list swaps one more
    section for its compact form, largest full section first (ties keep
    their order), so the copies that cost the most go first and diffs are
    never dropped while a copy could go instead. Plain strings have no
    compact form and stay as they are.
    """
    order = sorted(
        (i for i, s in enumerate(sections) if isinstance(s, TextSection)),
        key=lambda i: -len(sections[i].encode()),
    )
    steps = [list(sections)]
    current = list(sections)
    for i in order:
        current = list(current)
        current[i] = sections[i].compact
        steps.append(current)
    return steps


def fit_text_sections(top: str, sections: list[str]) -> str:
    """Fit the sections: drop full copies first, then trailing sections.

    Copies go largest section first (see compaction_steps). If every
    section is compact and it still does not fit, keep the longest prefix
    of compact sections whose length fits. Whole sections only, so a cut
    never leaves a code fence open. The omission notice is part of the
    measured body, so what is returned always fits MAX_REPORT_BYTES —
    unless even the top with no section fits, in which case ReportTooLarge
    is raised and the caller reports it instead of writing a report.
    """
    steps = compaction_steps(sections)
    for step in steps:
        body = assemble_text(top, step, len(step))
        if report_len(body) <= MAX_REPORT_BYTES:
            return body
    leanest = steps[-1]
    for keep in range(len(leanest) - 1, -1, -1):
        body = assemble_text(top, leanest, keep)
        if report_len(body) <= MAX_REPORT_BYTES:
            return body
    raise ReportTooLarge(
        "the report header and summary table alone leave no room for any "
        f"scenario section ({report_len(top):,} bytes of header and table "
        f"against a {MAX_REPORT_BYTES:,}-byte budget)"
    )

class Refused(Exception):
    pass


def refuse_if_real_setup() -> None:
    if os.environ.get("HOUSESITTER_LIVE"):
        raise Refused("HOUSESITTER_LIVE is set; evidence uses the fixture house only")
    if os.environ.get("HOUSESITTER_CONFIG"):
        raise Refused("HOUSESITTER_CONFIG is set; evidence uses the fixture house only")
    real = Path.home() / ".config" / "housesitter" / "config.json"
    if real.exists():
        raise Refused(f"{real} exists; run evidence on a machine without a real setup")


class ScenariosError(ValueError):
    """The scenarios file cannot be used: bad shape, id, title, or duplicate."""


ID_RE = re.compile(r"[A-Za-z0-9_.-]{1,64}")
MAX_TITLE_LEN = 200


def _preview(value: object) -> str:
    """A short single-line rendering of a hostile value for error messages.

    ``ascii`` escapes newlines, controls, and lone surrogates, so the
    message stays one safe line; the caps keep huge values short.
    """
    if isinstance(value, str):
        text = ascii(value if len(value) <= 64 else value[:64] + "…")
    else:
        try:
            text = ascii(value)
        except RecursionError:
            return "<value too deep to show>"
    if len(text) > 80:
        text = text[:80] + "…"
    return text


def _check_title(where: str, title: object) -> None:
    if not isinstance(title, str):
        raise ScenariosError(
            f"{where} has a bad title: must be a string, got {_preview(title)}"
        )
    if len(title) > MAX_TITLE_LEN:
        raise ScenariosError(
            f"{where} has a bad title: at most {MAX_TITLE_LEN} characters, "
            f"got {len(title)}"
        )
    if any(unicodedata.category(char) in ("Cc", "Cs") for char in title):
        raise ScenariosError(
            f"{where} has a bad title: no control characters or lone "
            f"surrogates, got {_preview(title)}"
        )


def load_scenarios(tree: Path) -> tuple[list[dict], list[str]]:
    """Read the tree's scenario list, rejecting hostile or duplicate entries.

    Every scenario must be an object with an id matching
    ``[A-Za-z0-9_.-]{1,64}`` and, if present, a string title of at most 200
    characters with no control characters or lone surrogates; ids must be
    unique; ``expect_exit`` is a whole number from 0 to 255.
    Errors name the scenario's position and show only a short escaped piece
    of the bad value.
    """
    path = tree / SCENARIOS
    if not path.exists():
        return [], []
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError as exc:
        raise ScenariosError(
            f"{SCENARIOS}: invalid JSON at line {exc.lineno}, column {exc.colno}"
        ) from exc
    except (UnicodeDecodeError, RecursionError) as exc:
        raise ScenariosError(
            f"{SCENARIOS}: cannot be read as JSON ({type(exc).__name__})"
        ) from exc
    if not isinstance(data, dict):
        raise ScenariosError(
            f"{SCENARIOS}: top level must be an object, got {_preview(data)}"
        )
    if "scenarios" not in data:
        raise ScenariosError(f'{SCENARIOS}: top level must have a "scenarios" list')
    if not isinstance(data["scenarios"], list):
        raise ScenariosError(
            f'{SCENARIOS}: "scenarios" must be a list, got '
            f"{_preview(data['scenarios'])}"
        )
    scenarios = data["scenarios"]
    seen: dict[str, int] = {}
    for index, scenario in enumerate(scenarios):
        where = f"{SCENARIOS}: scenarios[{index}]"
        if not isinstance(scenario, dict):
            raise ScenariosError(
                f"{where} must be an object, got {_preview(scenario)}"
            )
        ident = scenario.get("id")
        if not isinstance(ident, str) or not ID_RE.fullmatch(ident):
            raise ScenariosError(
                f"{where} has a bad id: must match [A-Za-z0-9_.-]{{1,64}}, "
                f"got {_preview(ident)}"
            )
        if ident in seen:
            raise ScenariosError(
                f"{where} reuses the id of scenarios[{seen[ident]}]: "
                f"{_preview(ident)}"
            )
        seen[ident] = index
        if "title" in scenario:
            _check_title(where, scenario["title"])
        # A boolean is refused too: True == 1, so it would accept exit 1.
        expected = scenario.get("expect_exit", 0)
        if type(expected) is not int or not 0 <= expected <= 255:
            raise ScenariosError(
                f"{where} has a bad expect_exit: must be a whole number from "
                f"0 to 255, got {_preview(expected)}"
            )
    return scenarios, data.get("volatile_keys", [])


def has_package(tree: Path) -> bool:
    return (tree / "src" / "housesitter" / "__init__.py").exists()


def _touches_security_watch(scenario: dict) -> bool:
    """True when a scenario's argv or steps mention security_watch."""
    arglists = [scenario.get("argv", [])]
    for step in scenario.get("steps", []) or []:
        if isinstance(step, dict):
            arglists.append(step.get("argv", []))
    for argv in arglists:
        if isinstance(argv, list) and any(
            isinstance(arg, str) and "security_watch" in arg for arg in argv
        ):
            return True
    return False


def _refuse_bare_security_watch(scenario: dict) -> None:
    """Refuse a scenario touching security_watch without a feeds fake.

    Feeds scenarios must set ``'fake': {'module': 'security_watch',
    'fixture_set': NAME}`` so the run answers from fixtures and never
    contacts the real internet.
    """
    fake = scenario.get("fake")
    if _touches_security_watch(scenario) and not (
        isinstance(fake, dict) and fake.get("module") == "security_watch"
    ):
        raise ValueError(
            f"scenario {scenario.get('id', '?')!r} touches security_watch "
            "without a feeds fake"
        )


def run_scenario(
    tree: Path,
    scenario: dict,
    fake: FakeInfo | FeedsInfo | None = None,
    volatile: set | frozenset = frozenset(),
    side: str | None = None,
) -> dict:
    """Run one scenario against one tree. Scenarios without a "fake" key
    behave exactly as before. A scenario with one needs the shared fake
    (collect_runs passes it so base and head share one); when fake is None
    the run starts its own from this tree's script (tests and local use —
    never the base tree's script in collect_runs). Feeds scenarios take a
    FeedsInfo instead of a FakeInfo and need no server."""
    _refuse_bare_security_watch(scenario)
    if scenario.get("fake") is None:
        return _run_classic(tree, scenario)
    # A shared fake/feeds was already validated and loaded against the
    # HEAD tree; only self-contained runs check their own tree for sets.
    spec = validate_fake_spec(
        scenario.get("fake"), scenario["id"], head_tree=None if fake is not None else tree
    )
    if spec["module"] == "security_watch":
        if fake is None:
            fixture = load_feeds_fixture(tree, spec["fixture_set"])
            feeds = FeedsInfo(tree, spec, fixture)
        elif isinstance(fake, FeedsInfo):
            feeds = fake
        else:
            raise ValueError(
                f"scenario {scenario['id']!r}: a feeds scenario needs its "
                "feeds fixture, not a fake controller"
            )
        return _run_feeds_scenario(tree, scenario, feeds, volatile, side)
    if fake is None:
        try:
            with _self_contained_fake(tree, scenario) as own:
                return _run_fake_scenario(tree, scenario, own, volatile, side=None)
        except _SkipScenario as exc:
            return _skip_or_fail(None, str(exc))
    return _run_fake_scenario(tree, scenario, fake, volatile, side)


def _run_classic(tree: Path, scenario: dict) -> dict:
    with tempfile.TemporaryDirectory(prefix="hs-evidence-") as home:
        env = {
            "HOME": home,
            "USER": "evidence",
            "LOGNAME": "evidence",
            "PATH": "/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "PYTHONPATH": str((tree / "src").resolve()),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        stdin = scenario.get("stdin")
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "housesitter", *scenario["argv"]],
                cwd=home,
                env=env,
                input=(json.dumps(stdin) if stdin is not None else "").encode(),
                capture_output=True,
                timeout=RUN_TIMEOUT_S,
            )
        except subprocess.TimeoutExpired as exc:
            return {
                "exit": "timeout",
                "stdout": decode(exc.stdout),
                "stderr": decode(exc.stderr),
                "sdk_size": None,
            }
    stdout = decode(proc.stdout)
    return {
        "exit": proc.returncode,
        "stdout": stdout,
        "stderr": decode(proc.stderr),
        # The Muse SDK's own output-size measure (executor.py _clip).
        "sdk_size": len(json.dumps(stdout)) - 2,
    }


def _skip_result(side: str | None, reason: str) -> dict:
    """A visibly skipped scenario: it keeps its table row and an
    unexpected-exit line, and the reason reaches results.json, so a skip is
    reported, never missing. The side label ("base"/"head") makes the two
    texts differ honestly, so the reason also renders in the report."""
    label = f" on {side}" if side else ""
    stdout = f"(skipped{label}: {reason})\n"
    return {
        "exit": 1,
        "stdout": stdout,
        "stderr": "",
        "sdk_size": len(json.dumps(stdout)) - 2,
        "skipped": reason,
    }


def _skip_or_fail(side: str | None, reason: str) -> dict:
    """A skipped scenario, or a failed run when tools are required.

    Without HOUSESITTER_REQUIRE_TEST_TOOLS=1 a fake that cannot be
    provided is a visible skip; with it, every skip cause fails the run,
    like a missing openssl does.
    """
    if tools_required():
        raise FakeError(reason)
    return _skip_result(side, reason)


def validate_fake_spec(
    spec: object, scenario_id: str, head_tree: Path | None = None
) -> dict:
    """Check a scenario's "fake" block; authoring bugs fail loudly.

    ``head_tree`` is only used for feeds scenarios: their fixture set
    must name an existing file under that tree.
    """
    if not isinstance(spec, dict):
        raise ValueError(f"scenario {scenario_id!r}: 'fake' must be an object")
    unknown = set(spec) - {
        "module", "fixture_set", "reject_login", "reject_token",
        "bad_fingerprint", "admin_role",
    }
    if unknown:
        raise ValueError(
            f"scenario {scenario_id!r}: unknown 'fake' keys: {sorted(unknown)}"
        )
    module = spec.get("module", "unifi_wifi")
    if module not in FAKE_MODULES:
        raise ValueError(
            f"scenario {scenario_id!r}: 'module' must be one of "
            f"{list(FAKE_MODULES)}, got {module!r}"
        )
    for key in ("reject_login", "reject_token", "bad_fingerprint", "admin_role"):
        if key in spec and type(spec[key]) is not bool:
            raise ValueError(f"scenario {scenario_id!r}: {key!r} must be a bool")
    if module == "security_watch":
        return _validate_feeds_spec(spec, scenario_id, head_tree)
    fixture_set = spec.get("fixture_set", "typical")
    if fixture_set not in FIXTURE_SETS:
        raise ValueError(
            f"scenario {scenario_id!r}: 'fixture_set' must be one of "
            f"{list(FIXTURE_SETS)}, got {fixture_set!r}"
        )
    # A reject flag for the other module would silently do nothing: the fake
    # only reads its own module's flags, so setting the wrong one is loud.
    # admin_role works for both: the UniFi self record, or the HA probe.
    if module == "home_assistant":
        if spec.get("reject_login", False):
            raise ValueError(
                f"scenario {scenario_id!r}: 'reject_login' is only for "
                "'unifi_wifi'"
            )
    elif spec.get("reject_token", False):
        raise ValueError(
            f"scenario {scenario_id!r}: 'reject_token' is only for 'home_assistant'"
        )
    return {
        "module": module,
        "fixture_set": fixture_set,
        "reject_login": bool(spec.get("reject_login", False)),
        "reject_token": bool(spec.get("reject_token", False)),
        "bad_fingerprint": bool(spec.get("bad_fingerprint", False)),
        "admin_role": bool(spec.get("admin_role", False)),
    }


def _validate_feeds_spec(spec: dict, scenario_id: str, head_tree) -> dict:
    """Check a feeds "fake" block: a real set, no controller flags."""
    if "fixture_set" not in spec:
        raise ValueError(
            f"scenario {scenario_id!r}: 'fixture_set' is required for "
            "'security_watch'"
        )
    fixture_set = spec["fixture_set"]
    if not isinstance(fixture_set, str) or ID_RE.fullmatch(fixture_set) is None:
        raise ValueError(
            f"scenario {scenario_id!r}: 'fixture_set' must match "
            f"[A-Za-z0-9_.-]{{1,64}}, got {_preview(fixture_set)}"
        )
    for key in _FEEDS_FLAGS:
        if spec.get(key, False):
            raise ValueError(
                f"scenario {scenario_id!r}: {key!r} makes no sense for "
                "'security_watch'"
            )
    if head_tree is not None and not (
        Path(head_tree) / FEEDS_EVIDENCE_DIR / (fixture_set + ".json")
    ).is_file():
        raise ValueError(
            f"scenario {scenario_id!r}: unknown fixture set: {fixture_set!r}"
        )
    return {
        "module": "security_watch",
        "fixture_set": fixture_set,
        "reject_login": False,
        "reject_token": False,
        "bad_fingerprint": False,
        "admin_role": False,
    }


def load_feeds_fixture(head_tree: Path, fixture_set: str) -> dict:
    """Load a feeds fixture set's ``installed`` and ``modules`` blocks.

    The routes are the feeds script's business; this validates what the
    builder writes (the config and the ``versions`` saves).
    """
    path = Path(head_tree) / FEEDS_EVIDENCE_DIR / (fixture_set + ".json")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(f"unknown fixture set: {fixture_set!r}") from None
    except (UnicodeDecodeError, ValueError):
        raise ValueError(f"fixture set {fixture_set!r} is not valid JSON") from None
    if not isinstance(doc, dict):
        raise ValueError(f"fixture set {fixture_set!r} must hold an object")
    _validate_feeds_installed(doc.get("installed"), fixture_set)
    modules = doc.get("modules")
    if not isinstance(modules, dict) or not all(
        isinstance(key, str) for key in modules
    ):
        raise ValueError(f"fixture set {fixture_set!r} 'modules' must be an object")
    return doc


def _validate_feeds_installed(installed: object, fixture_set: str) -> None:
    """The fixture's ``installed`` block, same shape as the harness key.

    Mirrors ``tests/conformance/harness.py``: known row keys, right
    types, valid ids, never the module under test.
    """
    if not isinstance(installed, dict):
        raise ValueError(
            f"fixture set {fixture_set!r} 'installed' must be an object"
        )
    for stub_id, rows in installed.items():
        if (
            not isinstance(stub_id, str)
            or _FEEDS_MODULE_ID_RE.fullmatch(stub_id) is None
        ):
            raise ValueError(
                f"fixture set {fixture_set!r} holds an invalid module id: "
                f"{stub_id!r}"
            )
        if stub_id in ("housesitter", "security_watch"):
            raise ValueError(
                f"fixture set {fixture_set!r} must not list {stub_id!r}"
            )
        if not isinstance(rows, list):
            raise ValueError(
                f"fixture set {fixture_set!r} {stub_id!r} must hold a list of rows"
            )
        if len(rows) > 500:
            raise ValueError(
                f"fixture set {fixture_set!r} {stub_id!r} holds more than 500 rows"
            )
        for row in rows:
            _validate_feeds_row(row, stub_id, fixture_set)


def _validate_feeds_row(row: object, stub_id: str, fixture_set: str) -> None:
    if not isinstance(row, dict):
        raise ValueError(
            f"fixture set {fixture_set!r} {stub_id!r} row must hold an object"
        )
    unknown = set(row) - _FEEDS_ROW_KEYS
    if unknown:
        raise ValueError(
            f"fixture set {fixture_set!r} {stub_id!r} row holds unknown keys: "
            f"{sorted(unknown)}"
        )
    for key in ("title", "version", "count"):
        if key not in row:
            raise ValueError(
                f"fixture set {fixture_set!r} {stub_id!r} row is missing {key!r}"
            )
    if not isinstance(row["title"], str):
        raise ValueError(
            f"fixture set {fixture_set!r} {stub_id!r} row title must be a string"
        )
    model = row.get("model")
    if model is not None and not isinstance(model, str):
        raise ValueError(
            f"fixture set {fixture_set!r} {stub_id!r} row model must be "
            "a string or null"
        )
    version = row["version"]
    if version is not None and not isinstance(version, str):
        raise ValueError(
            f"fixture set {fixture_set!r} {stub_id!r} row version must be "
            "a string or null"
        )
    count = row["count"]
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise ValueError(
            f"fixture set {fixture_set!r} {stub_id!r} row count must be "
            "an integer >= 1"
        )


class FeedsInfo:
    """A feeds fixture: the HEAD tree, the validated spec, the loaded doc."""

    def __init__(self, head_tree: Path, spec: dict, fixture: dict):
        # Absolute: CI passes relative trees, and steps run in a scratch HOME.
        self.head_tree = Path(head_tree).resolve()
        self.spec = spec
        self.fixture = fixture


# Harmless invented settings so the other modules' config sections load:
# documentation IPs nothing can route to, secret names only (never read,
# since evidence never invokes those modules), and the feeds wrapper
# blocks the network anyway.
_FEEDS_DUMMY_UNIFI = {
    "base_url": "https://192.0.2.1",
    "auth": {
        "username": "housesitter-example",
        "password_secret": "unifi_password",
    },
}
_FEEDS_DUMMY_HA = {
    "base_url": "https://192.0.2.2",
    "token_secret": "ha_token",
}


def write_feeds_home(home: str, feeds: FeedsInfo) -> None:
    """Write config.json plus one ``versions`` save per installed module."""
    cfg_dir = Path(home) / ".config" / "housesitter"
    secrets_dir = cfg_dir / "secrets"
    secrets_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(secrets_dir, 0o700)
    modules = {
        "security_watch": {"enabled": True, **feeds.fixture.get("modules", {})}
    }
    modules["security_watch"]["enabled"] = True
    for stub_id in feeds.fixture.get("installed", {}):
        if stub_id == "unifi_wifi":
            modules[stub_id] = {"enabled": True, **_FEEDS_DUMMY_UNIFI}
        elif stub_id == "home_assistant":
            modules[stub_id] = {"enabled": True, **_FEEDS_DUMMY_HA}
        else:
            modules[stub_id] = {"enabled": True}
    (cfg_dir / "config.json").write_text(
        json.dumps(
            {
                "housesitter": {"identifiers": "full", "retention": 500},
                "modules": modules,
            },
            indent=2,
            sort_keys=True,
        )
    )
    now = datetime.now(timezone.utc)
    collected = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    for stub_id, rows in feeds.fixture.get("installed", {}).items():
        module_dir = Path(home) / ".local" / "share" / "housesitter" / stub_id
        module_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
        os.chmod(module_dir, 0o700)
        obj = {
            "schema": f"housesitter.{stub_id}.versions/1",
            "module": stub_id,
            "collected_at": collected,
            "label": None,
            "source": {},
            "data": {"versions": rows},
            "warnings": [],
        }
        path = module_dir / f"versions_{stamp}_{secrets.token_hex(2)}.json"
        path.write_text(json.dumps(obj))
        os.chmod(path, 0o600)


RENDER_MODES = ("full", "data-counts")


def validate_render_mode(value: object, scenario_id: str) -> str:
    """Check a scenario's "render" option; authoring bugs fail loudly."""
    mode = "full" if value is None else value
    if mode not in RENDER_MODES:
        raise ValueError(
            f"scenario {scenario_id!r}: 'render' must be one of "
            f"{list(RENDER_MODES)}, got {value!r}"
        )
    return mode


def _lists_to_counts(node: object) -> object:
    if isinstance(node, list):
        return f"<{len(node)} items>"
    if isinstance(node, dict):
        return {key: _lists_to_counts(value) for key, value in node.items()}
    return node


def project_data_counts(envelope: object) -> object:
    """Project an envelope for "data-counts" rendering: every list inside
    "data" (recursively) becomes an "<N items>" string. Scalars, dicts, and
    everything outside "data" pass through untouched."""
    if not isinstance(envelope, dict) or "data" not in envelope:
        return envelope
    projected = dict(envelope)
    projected["data"] = _lists_to_counts(envelope["data"])
    return projected


def scenario_steps(scenario: dict) -> list:
    """The step list a fake scenario runs; authoring bugs fail loudly."""
    steps = scenario.get("steps")
    if steps is None:
        return [{"argv": scenario["argv"]}]
    if not isinstance(steps, list) or not steps:
        raise ValueError(f"scenario {scenario['id']!r}: 'steps' must be a non-empty list")
    for step in steps:
        if not isinstance(step, dict) or set(step) != {"argv"}:
            raise ValueError(
                f"scenario {scenario['id']!r}: each step must be exactly "
                f"{{'argv': [...]}}, got {step!r}"
            )
        argv = step["argv"]
        if (
            not isinstance(argv, list)
            or not argv
            or any(not isinstance(arg, str) for arg in argv)
        ):
            raise ValueError(
                f"scenario {scenario['id']!r}: step argv must be a non-empty "
                f"list of strings, got {argv!r}"
            )
    return steps


class FakeInfo:
    """A running fake controller: its port and the fingerprint it prints."""

    def __init__(self, proc: subprocess.Popen[bytes], port: int, fingerprint: str):
        self.proc = proc
        self.port = port
        self.fingerprint = fingerprint


def make_cert(directory: str) -> tuple:
    """Mint a throwaway self-signed cert with openssl (never committed).

    Returns (cert_path, key_path). Missing openssl fails the run when
    HOUSESITTER_REQUIRE_TEST_TOOLS=1 demands tools, else the caller turns
    it into a per-scenario skip.
    """
    openssl = shutil.which("openssl")
    if openssl is None:
        reason = "openssl is not installed: cannot mint a throwaway evidence cert"
        if tools_required():
            raise FakeError(reason)
        raise _SkipScenario(reason)
    cert_path = str(Path(directory) / "evidence-cert.pem")
    key_path = str(Path(directory) / "evidence-key.pem")
    proc = subprocess.run(
        [
            openssl, "req", "-x509", "-newkey", "rsa:2048",
            "-keyout", key_path, "-out", cert_path, "-days", "1",
            "-nodes", "-subj", "/CN=127.0.0.1",
        ],
        capture_output=True,
        timeout=120,
    )
    if proc.returncode != 0:
        tail = decode(proc.stderr)[-300:]
        raise _SkipScenario(f"openssl could not mint an evidence cert: {tail}")
    return cert_path, key_path


def _wait_for_lines(proc: subprocess.Popen[bytes], needles: list, timeout: float) -> dict:
    """Read the child's stdout until every needle has appeared (select so a
    silent child cannot hang the evidence run past the timeout)."""
    found: dict = {}
    buf = ""
    fd = proc.stdout.fileno()
    deadline = time.monotonic() + timeout
    while len(found) < len(needles):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        ready, _, _ = select.select([fd], [], [], remaining)
        if not ready:
            break
        chunk = os.read(fd, 4096)
        if not chunk:
            break  # EOF: the child is gone
        buf += chunk.decode("utf-8", errors="replace")
        while "\n" in buf:
            line, buf = buf.split("\n", 1)
            for needle in needles:
                if needle in line and needle not in found:
                    found[needle] = line
    missing = [needle for needle in needles if needle not in found]
    if missing:
        raise _SkipScenario(
            "the fake controller did not start "
            f"(never saw {missing[0]!r} on its stdout)"
        )
    return found


def _stop_fake(proc: subprocess.Popen[bytes]) -> None:
    try:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
    except OSError:
        pass
    finally:
        try:
            if proc.stdout:
                proc.stdout.close()
        except OSError:
            pass


@contextmanager
def run_fake(head_tree: Path, spec: dict, cert_path: str, key_path: str):
    """Boot the HEAD tree's fake for one scenario; both trees share it."""
    argv = [
        sys.executable,
        str(head_tree / FAKE_SCRIPT),
        "--cert", cert_path,
        "--key", key_path,
        "--bind", "127.0.0.1",
        "--port", "0",
        "--module", spec.get("module", "unifi_wifi"),
        "--fixture-set", spec["fixture_set"],
    ]
    if spec["reject_login"]:
        argv.append("--reject-login")
    if spec.get("reject_token"):
        argv.append("--reject-token")
    if spec.get("admin_role"):
        argv.append("--admin-role")
    try:
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError as exc:
        raise _SkipScenario(f"the fake controller could not start: {exc}") from exc
    # One cleanup for everything after a successful Popen: startup-wait
    # failures (including KeyboardInterrupt and unexpected OSError, which
    # are not _SkipScenario), unparseable startup lines, and exceptions or
    # interrupts during the run all reap the child.
    try:
        lines = _wait_for_lines(
            proc,
            ["listening on https://127.0.0.1:", "fingerprint_sha256:"],
            FAKE_BOOT_TIMEOUT_S,
        )
        try:
            port = int(lines["listening on https://127.0.0.1:"].rsplit(":", 1)[1].strip())
            fingerprint = lines["fingerprint_sha256:"].split("fingerprint_sha256:", 1)[1].strip()
            if not 1 <= port <= 65535 or not fingerprint:
                raise ValueError("unparseable startup line")
        except (ValueError, IndexError) as exc:
            raise _SkipScenario(
                f"the fake controller printed an unparseable startup line: {exc}"
            ) from exc
        yield FakeInfo(proc, port, fingerprint)
    finally:
        _stop_fake(proc)


@contextmanager
def _self_contained_fake(tree: Path, scenario: dict):
    """A fake from this tree's own script, for direct run_scenario calls."""
    spec = validate_fake_spec(scenario.get("fake"), scenario["id"])
    with tempfile.TemporaryDirectory(prefix="hs-evidence-cert-") as certdir:
        cert_path, key_path = make_cert(certdir)
        with run_fake(tree, spec, cert_path, key_path) as fake:
            yield fake


def write_fake_home(home: str, fake: FakeInfo, spec: dict) -> None:
    """Write config.json plus the secrets file into the run's fresh HOME —
    the same two files a user sets up (install/config.example.json)."""
    cfg_dir = Path(home) / ".config" / "housesitter"
    secrets_dir = cfg_dir / "secrets"
    secrets_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(secrets_dir, 0o700)
    fingerprint = fake.fingerprint
    if spec["bad_fingerprint"]:
        first = "0" if not fingerprint.startswith("0") else "1"
        fingerprint = first + fingerprint[1:]
    if spec.get("module", "unifi_wifi") == "home_assistant":
        config = {
            "housesitter": {"identifiers": "full", "retention": 500},
            "modules": {
                "home_assistant": {
                    "enabled": True,
                    "base_url": f"https://127.0.0.1:{fake.port}",
                    "token_secret": "ha_token",
                    "tls": {"fingerprint_sha256": fingerprint},
                    "request_timeout_s": 15,
                }
            },
        }
        (cfg_dir / "config.json").write_text(
            json.dumps(config, indent=2, sort_keys=True)
        )
        secret_path = secrets_dir / "ha_token"
        secret_path.write_text(EVIDENCE_HA_TOKEN)
        os.chmod(secret_path, 0o600)
        return
    config = {
        "housesitter": {"identifiers": "full", "retention": 500},
        "modules": {
            "unifi_wifi": {
                "enabled": True,
                "base_url": f"https://127.0.0.1:{fake.port}",
                "site": "default",
                "flavor": "unifi_os",
                "auth": {
                    "username": "housesitter-readonly",
                    "password_secret": "unifi_password",
                },
                "tls": {"fingerprint_sha256": fingerprint},
                "request_timeout_s": 15,
            }
        },
    }
    (cfg_dir / "config.json").write_text(json.dumps(config, indent=2, sort_keys=True))
    secret_path = secrets_dir / "unifi_password"
    secret_path.write_text(EVIDENCE_PASSWORD)
    os.chmod(secret_path, 0o600)


_SAVED_REF_RE = re.compile(r"\$saved_id\((\d+)\)")
_MORE_COMMAND_REF_RE = re.compile(r"\$more_command\((\d+)\)")
_MORE_PARAMS_REF_RE = re.compile(r"\$more_params\((\d+)\)")


class _BadStepReference(Exception):
    """A step replays a value an earlier step never produced."""


def _envelope_of(step_result: dict):
    """The step's stdout parsed as an envelope, else None."""
    try:
        parsed = json.loads(step_result["stdout"])
    except (ValueError, RecursionError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _replay_value(envelopes: list, step_index: int, match: re.Match, kind: str) -> str:
    number = int(match.group(1))
    if number >= len(envelopes):
        raise _BadStepReference(
            f"step {step_index} replays step {number}, which has not run yet"
        )
    envelope = envelopes[number]
    if not isinstance(envelope, dict):
        raise _BadStepReference(
            f"step {step_index} replays step {number}, whose output is not JSON"
        )
    if kind == "saved":
        value = envelope.get("saved")
        if not isinstance(value, str) or not value:
            raise _BadStepReference(
                f"step {step_index} replays step {number}'s saved id, "
                "which that step never produced"
            )
        return value
    more = envelope.get("more")
    if not isinstance(more, dict):
        raise _BadStepReference(
            f"step {step_index} replays step {number}'s follow-up page, "
            "which that step has none of (not truncated)"
        )
    if kind == "command":
        command = more.get("command")
        if not isinstance(command, str) or not command:
            raise _BadStepReference(
                f"step {number}'s follow-up page has no command to replay"
            )
        return command
    params = more.get("params")
    if not isinstance(params, dict):
        raise _BadStepReference(
            f"step {number}'s follow-up page has no params to replay"
        )
    return json.dumps(params, sort_keys=True)


def _resolve_step_argv(argv: list, envelopes: list, step_index: int) -> list:
    """Substitute $saved_id(N)/$more_command(N)/$more_params(N)."""
    resolved = []
    for token in argv:
        token = _SAVED_REF_RE.sub(
            lambda match: _replay_value(envelopes, step_index, match, "saved"), token
        )
        token = _MORE_COMMAND_REF_RE.sub(
            lambda match: _replay_value(envelopes, step_index, match, "command"), token
        )
        token = _MORE_PARAMS_REF_RE.sub(
            lambda match: _replay_value(envelopes, step_index, match, "params"), token
        )
        resolved.append(token)
    return resolved


def _spawn(command: list, home: str, env: dict):
    """Run one step command; return (proc, None) or (None, expired)."""
    try:
        proc = subprocess.run(
            command,
            cwd=home,
            env=env,
            input=b"",
            capture_output=True,
            timeout=RUN_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired as exc:
        return None, exc
    return proc, None


def _step_result(argv: list, proc, expired) -> dict:
    """One step's stored result; transport failures never raise."""
    if expired is not None:
        return {
            "argv": argv,
            "exit": "timeout",
            "stdout": decode(expired.stdout),
            "stderr": decode(expired.stderr),
        }
    return {
        "argv": argv,
        "exit": proc.returncode,
        "stdout": decode(proc.stdout),
        "stderr": decode(proc.stderr),
    }


def _run_one_step(tree: Path, argv: list, home: str, env: dict) -> dict:
    proc, expired = _spawn(
        [sys.executable, "-m", "housesitter", *argv], home, env
    )
    return _step_result(argv, proc, expired)


def _run_one_feeds_step(
    script: str, fixture_dir: str, fixture_set: str, argv: list, home: str, env: dict
) -> dict:
    """Run one step through the feeds script; the stored ``argv`` stays
    the housesitter argv so the report reads like any other scenario."""
    proc, expired = _spawn(
        [
            sys.executable,
            script,
            "--fixture-dir",
            fixture_dir,
            "--set",
            fixture_set,
            "--",
            *argv,
        ],
        home,
        env,
    )
    return _step_result(argv, proc, expired)


def _collect_redactions(step_results: list) -> set:
    """Volatile strings the run produced (saved ids, collection times):
    redacting the exact strings in the echoed step headers keeps runs
    deterministic without touching real module output."""
    values = set()
    for step in step_results:
        envelope = _envelope_of(step)
        if not isinstance(envelope, dict):
            continue
        for key in ("saved", "collected_at"):
            value = envelope.get(key)
            if isinstance(value, str) and len(value) >= 8:
                values.add(value)
        more = envelope.get("more")
        if isinstance(more, dict) and isinstance(more.get("params"), dict):
            value = more["params"].get("id")
            if isinstance(value, str) and len(value) >= 8:
                values.add(value)
    return values


def _normalise_json_text(out: str, volatile: set, data_counts: bool = False) -> str:
    """Parse, blank volatile values, and re-dump; else the raw text.

    Pathological stdout (nesting thousands deep, gigantic or non-finite
    numbers) must not crash the run: anything the parser or the recursive
    shaping cannot handle falls back to the raw text, which still diffs
    byte for byte.
    """
    try:
        parsed = json.loads(out)
    except (ValueError, RecursionError):
        return out
    try:
        blanked = blank_volatile(parsed, volatile)
        if data_counts:
            blanked = project_data_counts(blanked)
        return json.dumps(blanked, indent=2, sort_keys=True) + "\n"
    except (ValueError, RecursionError):
        return out


def _render_step(
    step: dict,
    index: int,
    count: int,
    volatile: set,
    redactions: set | frozenset = frozenset(),
    data_counts: bool = False,
) -> str:
    out = _normalise_json_text(step["stdout"], volatile, data_counts)
    # Redaction applies ONLY to the echoed argv header: the replayed saved
    # and follow-up ids must not leak run-specific values into the diff, but
    # the JSON body is already blanked by volatile_keys and any real module
    # datum that happens to equal a volatile string (a client name matching
    # collected_at, say) must survive verbatim, or a real change to that
    # datum would compare as unchanged. Stderr renders verbatim: module logs
    # below WARNING never reach it (only fixed info strings exist), and the
    # determinism test pins two real runs byte-identical, which would fail
    # if stderr carried anything volatile.
    header_argv = " ".join(step["argv"])
    if redactions:
        header_argv = _redact_known_values(header_argv, redactions)
    notice = "(data lists shown as item counts)\n" if data_counts else ""
    text = (
        f"--- step {index + 1}/{count} ---\n"
        f"{notice}"
        f"$ housesitter {header_argv}\n"
        f"$ exit {step['exit']}\n--- stdout ---\n{out}"
    )
    if step["stderr"]:
        text += f"--- stderr ---\n{step['stderr']}"
    if not text.endswith("\n"):
        text += "\n"
    return text


def _run_fake_scenario(
    tree: Path, scenario: dict, fake: FakeInfo, volatile: set | frozenset, side: str | None
) -> dict:
    spec = validate_fake_spec(scenario.get("fake"), scenario["id"])
    return _run_stepped_scenario(
        tree,
        scenario,
        volatile,
        side,
        write_home=lambda home: write_fake_home(home, fake, spec),
        run_one=lambda argv, home, env: _run_one_step(tree, argv, home, env),
    )


def _run_feeds_scenario(
    tree: Path, scenario: dict, feeds: FeedsInfo, volatile: set | frozenset, side: str | None
) -> dict:
    """Run a feeds scenario: config and saves once, every step via the
    HEAD tree's feeds script with this tree's code on PYTHONPATH."""
    script = str(feeds.head_tree / FEEDS_SCRIPT)
    fixture_dir = str(feeds.head_tree / FEEDS_EVIDENCE_DIR)
    fixture_set = feeds.spec["fixture_set"]
    return _run_stepped_scenario(
        tree,
        scenario,
        volatile,
        side,
        write_home=lambda home: write_feeds_home(home, feeds),
        run_one=lambda argv, home, env: _run_one_feeds_step(
            script, fixture_dir, fixture_set, argv, home, env
        ),
    )


def _run_stepped_scenario(
    tree: Path,
    scenario: dict,
    volatile: set | frozenset,
    side: str | None,
    write_home,
    run_one,
) -> dict:
    """Run a fake or feeds scenario's steps sharing one prepared HOME.

    ``write_home`` prepares config, secrets, and saves once, before the
    first step; ``run_one`` runs one resolved step argv.
    """
    steps = scenario_steps(scenario)
    data_counts = validate_render_mode(scenario.get("render"), scenario["id"]) == "data-counts"
    with tempfile.TemporaryDirectory(prefix="hs-evidence-") as home:
        env = {
            "HOME": home,
            "USER": "evidence",
            "LOGNAME": "evidence",
            "PATH": "/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "PYTHONPATH": str((tree / "src").resolve()),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        try:
            write_home(home)
        except OSError as exc:
            return _skip_or_fail(side, f"could not write the evidence home: {exc}")
        step_results = []
        envelopes: list = []
        for index, step in enumerate(steps):
            try:
                argv = _resolve_step_argv(step["argv"], envelopes, index)
            except _BadStepReference as exc:
                step_results.append(
                    {
                        "argv": step["argv"],
                        "exit": 1,
                        "stdout": f"(bad step reference: {exc})\n",
                        "stderr": "",
                    }
                )
                envelopes.append(None)
                continue
            result = run_one(argv, home, env)
            step_results.append(result)
            envelopes.append(_envelope_of(result))
    volatile_set = set(volatile)
    redactions = _collect_redactions(step_results)
    combined = "".join(
        _render_step(step, index, len(step_results), volatile_set, redactions, data_counts)
        for index, step in enumerate(step_results)
    )
    exit_code: object = 0
    for step in step_results:
        if step["exit"] != 0:
            exit_code = step["exit"]
            break
    else:
        exit_code = step_results[-1]["exit"]
    return {
        "exit": exit_code,
        "stdout": combined,
        "stderr": "",
        # The SDK measures each call's raw stdout, not this rendering; a
        # stepped scenario reports its largest call, the one closest to the
        # budget.
        "sdk_size": max(len(json.dumps(step["stdout"])) - 2 for step in step_results),
        "stepped": True,
    }


def _redact_known_values(text: str, values: set) -> str:
    for value in sorted(values, key=len, reverse=True):
        text = text.replace(value, VOLATILE)
    return text


def decode(data: bytes | str | None) -> str:
    if data is None:
        return ""
    if isinstance(data, str):
        return data
    return data.decode("utf-8", errors="replace")


def blank_volatile(obj: object, keys: set) -> object:
    """Blank volatile values: a bare key matches at any depth (as before);
    a dotted key ("more.params.id") matches that path from the envelope
    root only, so real module output that shares a leaf name stays."""
    names = {key for key in keys if "." not in key}
    paths = [tuple(key.split(".")) for key in keys if "." in key]
    return _blank_volatile(obj, names, paths, ())


def _blank_volatile(obj: object, names: set, paths: list, prefix: tuple) -> object:
    if isinstance(obj, dict):
        return {
            key: (
                VOLATILE
                if key in names or prefix + (key,) in paths
                else _blank_volatile(value, names, paths, prefix + (key,))
            )
            for key, value in obj.items()
        }
    if isinstance(obj, list):
        return [_blank_volatile(value, names, paths, prefix) for value in obj]
    return obj


def render(result: dict | None, volatile: set) -> str:
    """Stable text form of one run, used for diffing and display."""
    if result is None:
        return "(not present)\n"
    if result.get("stepped"):
        # Multi-step runs are already rendered per step (with volatile
        # bodies and redacted headers); emit verbatim.
        text = result["stdout"]
        if result["stderr"]:
            text += f"--- stderr ---\n{result['stderr']}"
        if not text.endswith("\n"):
            text += "\n"
        return text
    out = _normalise_json_text(result["stdout"], volatile)
    text = f"$ exit {result['exit']}\n--- stdout ---\n{out}"
    if result["stderr"]:
        text += f"--- stderr ---\n{result['stderr']}"
    if not text.endswith("\n"):
        text += "\n"
    return text


def code_span(text: str) -> str:
    ticks = "`"
    while ticks in text:
        ticks += "`"
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{ticks}{pad}{text}{pad}{ticks}"


def _longest_run(text: str, char: str) -> int:
    """Length of the longest run of ``char`` in ``text`` (one linear pass)."""
    best = run = 0
    for ch in text:
        if ch == char:
            run += 1
            if run > best:
                best = run
        else:
            run = 0
    return best


def fence(text: str, lang: str = "") -> str:
    # One linear pass for the fence: one tick longer than the longest
    # backtick run (at least three) is exactly what the old search loop
    # computed, without its quadratic rescanning of ever-longer strings.
    ticks = "`" * max(3, _longest_run(text, "`") + 1)
    # The closing fence must start its own CommonMark line, or it becomes
    # part of the last content line and a later opening fence closes the
    # block instead: PR text would then render as Markdown. CommonMark
    # recognises LF, CRLF and lone CR as line endings, so only a text
    # without any of those endings needs one added.
    if text and not text.endswith(("\n", "\r")):
        text += "\n"
    return f"{ticks}{lang}\n{text}{ticks}\n"


def collect_runs(base_tree: Path, head_tree: Path) -> tuple:
    """Run every head scenario against both trees. Returns
    (scenarios, volatile, base_scenarios, base_ok, runs) where runs is a list
    of (scenario, before, after); before is None when the base has no
    package. One collection feeds both outputs, so the report and the
    structured results describe the same runs.

    Fake scenarios share one fake per scenario (booted from the HEAD tree,
    serving the HEAD tree's fixtures) for the base and head runs, and one
    throwaway cert for the whole collection. A fake that cannot be provided
    becomes a visible skip on both sides, never a dropped scenario."""
    scenarios, volatile_keys = load_scenarios(head_tree)
    volatile = set(volatile_keys)
    base_scenarios = load_scenarios(base_tree)[0]
    base_ok = has_package(base_tree)
    runs = []
    with tempfile.TemporaryDirectory(prefix="hs-evidence-cert-") as certdir:
        cert_paths: tuple | None = None
        for scenario in scenarios:
            if scenario.get("fake") is None:
                before = run_scenario(base_tree, scenario) if base_ok else None
                after = run_scenario(head_tree, scenario)
                runs.append((scenario, before, after))
                continue
            spec = validate_fake_spec(
                scenario.get("fake"), scenario["id"], head_tree=head_tree
            )
            if spec["module"] == "security_watch":
                feeds = FeedsInfo(
                    head_tree, spec, load_feeds_fixture(head_tree, spec["fixture_set"])
                )
                before = (
                    run_scenario(base_tree, scenario, feeds, volatile, side="base")
                    if base_ok
                    else None
                )
                after = run_scenario(head_tree, scenario, feeds, volatile, side="head")
                runs.append((scenario, before, after))
                continue
            try:
                if cert_paths is None:
                    cert_paths = make_cert(certdir)
                with run_fake(head_tree, spec, *cert_paths) as fake:
                    before = (
                        run_scenario(base_tree, scenario, fake, volatile, side="base")
                        if base_ok
                        else None
                    )
                    after = run_scenario(head_tree, scenario, fake, volatile, side="head")
            except _SkipScenario as exc:
                before = _skip_or_fail("base", str(exc)) if base_ok else None
                after = _skip_or_fail("head", str(exc))
            runs.append((scenario, before, after))
    return scenarios, volatile, base_scenarios, base_ok, runs


def build_results(
    base_tree: Path, head_tree: Path, head_sha: str | None = None
) -> dict:
    """Run every scenario and return the structured results.

    ``before``/``after`` hold the normalised texts ``render`` produces (the
    same strings the report diffs); ``before`` is None when the base has no
    package to run against. The format is version 1 with exactly these
    keys; add nothing."""
    scenarios, volatile, base_scenarios, base_ok, runs = collect_runs(base_tree, head_tree)
    return _results_from_runs(scenarios, volatile, base_scenarios, base_ok, runs, head_sha)


def _results_from_runs(
    scenarios: list,
    volatile: set,
    base_scenarios: list,
    base_ok: bool,
    runs: list,
    head_sha: str | None,
) -> dict:
    base_ids = {s["id"] for s in base_scenarios}
    head_ids = {s["id"] for s in scenarios}
    entries = []
    for scenario, before, after in runs:
        before_text = render(before, volatile) if before is not None else None
        after_text = render(after, volatile)
        new = before is None or scenario["id"] not in base_ids
        command = ["housesitter", *scenario["argv"]]
        if scenario.get("fake") is not None and scenario.get("steps"):
            # Show every step in order, as authored (replay references
            # unresolved), so the table names what actually ran.
            command = []
            for index, step in enumerate(scenario["steps"]):
                if index:
                    command.append("&&")
                command.extend(["housesitter", *step["argv"]])
        entries.append(
            {
                "id": scenario["id"],
                "title": scenario.get("title", ""),
                "command": command,
                "exit_before": before["exit"] if before is not None else None,
                "exit_after": after["exit"],
                "expected_exit": scenario.get("expect_exit", 0),
                "size_before": before["sdk_size"] if before is not None else None,
                "size_after": after["sdk_size"],
                "changed": new or before_text != after_text,
                "new_in_pr": scenario["id"] not in base_ids,
                "before": before_text,
                "after": after_text,
            }
        )
    metadata: dict = {"generator": "scripts/pr_evidence.py", "base_has_package": base_ok}
    if head_sha is not None:
        metadata["head_sha"] = head_sha
    return {
        "version": 1,
        "metadata": metadata,
        "scenarios": entries,
        "removed": sorted(base_ids - head_ids),
    }


def _safe_text(text: object) -> str:
    """``str`` that always encodes as UTF-8.

    A scenarios file can plant a lone surrogate in an id or title through
    a ``\\ud800`` escape, and lone surrogates crash both the budget
    measurement and the report write. They render here as ``\\ud800``
    escapes (backslashreplace touches nothing else in UTF-8), so the
    report still shows exactly what was there.
    """
    return str(text).encode("utf-8", "backslashreplace").decode("utf-8")


def _inline(text: object) -> str:
    """Single-line form of scenario-supplied text for headings and table cells."""
    return _safe_text(" ".join(str(text).split()))


def render_text_from_results(
    results: dict, head_sha: str | None = None, base_sha: str | None = None
) -> str:
    """Render the report from structured results (the single renderer).

    Every scenario-supplied string appears only inside fenced code blocks
    (whose fence outgrows any backtick run in the content) or single-line
    code spans, so a forged "Approved by maintainer" can never render as a
    heading, prose, link, or image. The fixed header says the outputs came
    from this PR's own code in its own CI run: they are author-attested,
    not trusted fact.
    """
    top, sections = text_parts_from_results(results, head_sha, base_sha)
    return fit_text_sections(top, sections)


def text_parts_from_results(
    results: dict, head_sha: str | None = None, base_sha: str | None = None
) -> tuple:
    """Build the report's (top, sections) before any budget fitting."""
    scenarios = results["scenarios"]
    removed = results.get("removed", [])
    base_ok = results.get("metadata", {}).get("base_has_package", True)

    def size(value: object) -> str:
        return "—" if value is None else f"{value:,} B"

    def exit_(value: object) -> str:
        return "—" if value is None else str(value)

    rows, sections, unexpected = [], [], []
    for entry in scenarios:
        before_text = entry["before"] if entry["before"] is not None else "(not present)\n"
        after_text = entry["after"]
        before_text, after_text = _safe_text(before_text), _safe_text(after_text)
        if entry.get("new_in_pr"):
            status = "new"
        elif not entry["changed"]:
            status = "unchanged"
        else:
            status = "changed"
        if _exit_is_unexpected(entry):
            unexpected.append(
                f"{code_span(_inline(entry['id']))} exited "
                f"{entry['exit_after']}, expected {entry['expected_exit']}"
            )
        rows.append(
            f"| {code_span(_inline(entry['id']))} | {status} "
            f"| {exit_(entry['exit_before'])} → {exit_(entry['exit_after'])} "
            f"| {size(entry['size_before'])} → {size(entry['size_after'])} |"
        )
        if status == "unchanged":
            continue
        ident = code_span(_inline(entry["id"]))
        heading = f"### {ident}"
        if entry.get("title", ""):
            heading += f": {code_span(_inline(entry['title']))}"
        command = " ".join(_inline(arg) for arg in entry["command"])
        sections.append(
            scenario_section(heading, code_span(command), before_text, after_text, ident)
        )
    for ident in removed:
        rows.append(f"| {code_span(_inline(ident))} | removed | — | — |")

    provenance = "The outputs below were produced by this PR's own code in its own CI run"
    shas = []
    if base_sha is not None:
        shas.append(f"base `{base_sha}`")
    if head_sha is not None:
        shas.append(f"head `{head_sha}`")
    if shas:
        provenance += " (" + ", ".join(shas) + ")"
    provenance += ": they are author-attested, not trusted fact."
    head = [
        "## Before / after evidence",
        "",
        "Fixture house only. Generated by `scripts/pr_evidence.py` from "
        "`tests/evidence/scenarios.json`; see docs/REVIEW.md, \"Evidence\". "
        + provenance
        + " Size is the Muse SDK's measure of stdout (limit 96 KiB; budget 88 KiB).",
        "",
    ]
    if not base_ok:
        head += ["The base has no `housesitter` package yet, so every scenario is new.", ""]
    if not scenarios:
        head += ["**The head has no scenarios.** Every PR must keep at least one.", ""]
    for line in unexpected:
        head += [f"**Unexpected exit:** {line}.", ""]
    head += [
        "| Scenario | Status | Exit before → after | Size before → after |",
        "|----------|--------|---------------------|---------------------|",
        *rows,
        "",
    ]
    if not sections and not any("| removed |" in r for r in rows):
        head += ["**No output change.**", ""]
    top = "\n".join(head) + "\n"
    return top, sections


SHA_RE = re.compile(r"[0-9a-f]{40}")


def _validate_sha(parser: argparse.ArgumentParser, value: str | None, flag: str) -> None:
    if value is not None and not SHA_RE.fullmatch(value):
        parser.error(f"{flag} must be 40 lowercase hex, got {value!r}")


def _leak_label(value: object) -> str:
    """A scenario-supplied value for the leak diagnostic: one short escaped
    line that never carries the marker itself (a scenario id may contain it,
    and the diagnostic must not leak what it reports)."""
    return _preview(value).replace(LEAK_MARKER, "<planted-marker>")


def _results_leak_hits(results: dict) -> list[str]:
    """Where the leak marker appears in the results document.

    Scans every string the version-1 results carry: each scenario's rendered
    before/after text (the only place stdout, stderr, and skip or failure
    reasons reach the document) plus ids, titles, commands, metadata, and
    removed ids. The match is an exact, case-sensitive substring: every
    planted value carries the uppercase marker. Each hit names the scenario
    and the field; values are never included.
    """
    hits: list[str] = []

    def check_side(ident: object, side: str, text: object) -> None:
        if not isinstance(text, str) or LEAK_MARKER not in text:
            return
        # A skipped run's text is only its "(skipped...)" line, so naming
        # the skip reason attributes the hit exactly.
        where = "skip reason" if "(skipped" in text else f"rendered {side} text"
        hits.append(f"scenario {_leak_label(ident)}, side {side}, {where}")

    for entry in results.get("scenarios", []):
        if not isinstance(entry, dict):
            continue
        ident = entry.get("id")
        check_side(ident, "before", entry.get("before"))
        check_side(ident, "after", entry.get("after"))
        if isinstance(entry.get("id"), str) and LEAK_MARKER in entry["id"]:
            hits.append(f"scenario {_leak_label(ident)}, scenario id")
        if isinstance(entry.get("title"), str) and LEAK_MARKER in entry["title"]:
            hits.append(f"scenario {_leak_label(ident)}, scenario title")
        command = entry.get("command")
        if isinstance(command, list) and any(
            isinstance(arg, str) and LEAK_MARKER in arg for arg in command
        ):
            hits.append(f"scenario {_leak_label(ident)}, scenario command")
    metadata = results.get("metadata")
    if isinstance(metadata, dict) and any(
        isinstance(value, str) and LEAK_MARKER in value for value in metadata.values()
    ):
        hits.append("results metadata")
    removed = results.get("removed")
    if isinstance(removed, list):
        for ident in removed:
            if isinstance(ident, str) and LEAK_MARKER in ident:
                hits.append(
                    f"removed scenario {_leak_label(ident)}, removed scenario list"
                )
    return hits


def _refuse_leak(out: Path, results_out: Path, hits: list[str]) -> int:
    """Refuse to publish: name every hit without echoing any value."""
    detail = "; ".join(hits)
    print(
        f"pr_evidence: refused: planted-secret marker found in the evidence "
        f"output ({len(hits)} place(s)); writing neither {out} nor "
        f"{results_out}: {detail}",
        file=sys.stderr,
    )
    return 2


def _exit_is_unexpected(entry: dict) -> bool:
    return entry["exit_after"] != entry["expected_exit"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base-tree", type=Path, required=True)
    parser.add_argument("--head-tree", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--results-out",
        type=Path,
        required=True,
        help="write the structured scenario results here as JSON "
        "(each scenario's full rendered before and after text)",
    )
    parser.add_argument(
        "--head-sha", default=None, help="head commit SHA, 40 lowercase hex"
    )
    parser.add_argument(
        "--base-sha", default=None, help="base commit SHA, 40 lowercase hex"
    )
    args = parser.parse_args(argv)
    _validate_sha(parser, args.head_sha, "--head-sha")
    _validate_sha(parser, args.base_sha, "--base-sha")
    try:
        refuse_if_real_setup()
    except Refused as exc:
        print(f"pr_evidence: refused: {exc}", file=sys.stderr)
        return 2
    try:
        results = build_results(args.base_tree, args.head_tree, args.head_sha)
    except FakeError as exc:
        print(f"pr_evidence: cannot run fake-controller evidence: {exc}", file=sys.stderr)
        return 2
    except ScenariosError as exc:
        print(f"pr_evidence: bad scenarios file: {exc}", file=sys.stderr)
        return 2
    # The exact bytes results.json would carry. Both it and the decoded
    # values above are scanned: json.dumps emits every marker byte (letters
    # and a hyphen) literally, so the two always agree and an escaped form
    # cannot hide the marker in either. Both scans run before any write, so a
    # leak never leaves a half-written pair behind.
    serialized = json.dumps(results, indent=1) + "\n"
    hits = _results_leak_hits(results)
    if LEAK_MARKER in serialized and not hits:
        # Unreachable while the scan above covers every results string (the
        # version-1 schema is frozen): a backstop, not a diagnosis.
        hits.append("serialized results.json")
    if hits:
        return _refuse_leak(args.out, args.results_out, hits)
    try:
        report = render_text_from_results(results, args.head_sha, args.base_sha)
    except ReportTooLarge as exc:
        # results.json first: it is written even when the report itself
        # cannot fit its budget, so the full texts are never lost with a
        # failing run. The results were scanned clean above.
        args.results_out.write_text(serialized, encoding="utf-8")
        print(
            f"pr_evidence: cannot write the report: {exc}; "
            f"results.json was still written to {args.results_out}",
            file=sys.stderr,
        )
        return 2
    if LEAK_MARKER in report:
        return _refuse_leak(args.out, args.results_out, ["side report, report text"])
    args.results_out.write_text(serialized, encoding="utf-8")
    args.out.write_text(report, encoding="utf-8")
    strict = tools_required()
    wrong = [
        entry["id"]
        for entry in results["scenarios"]
        if _exit_is_unexpected(entry)
        # A missing local tool is a visible skip. In CI it already failed the
        # build above, so nothing is excused there.
        and (strict or "\n(skipped" not in entry["after"])
    ]
    if wrong:
        print(
            "pr_evidence: unexpected exit in: "
            + ", ".join(_inline(ident) for ident in wrong)
            + "; the report was still written",
            file=sys.stderr,
        )
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
