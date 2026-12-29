"""Tests for scripts/pr_evidence.py, run against throwaway source trees."""

from __future__ import annotations

import datetime
import difflib
import http.client
import importlib.util
import json
import random
import re
import shutil
import ssl
import tempfile
from contextlib import contextmanager
from pathlib import Path

import pytest

from core.helpers import require_test_tool

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("pr_evidence", ROOT / "scripts" / "pr_evidence.py")
pr_evidence = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pr_evidence)

openssl = shutil.which("openssl")


def make_tree(tmp_path: Path, name: str, version: str | None, scenarios: list[dict]) -> Path:
    tree = tmp_path / name
    (tree / "tests" / "evidence").mkdir(parents=True)
    (tree / "tests" / "evidence" / "scenarios.json").write_text(
        json.dumps({"volatile_keys": ["collected_at"], "scenarios": scenarios})
    )
    if version is not None:
        shutil.copytree(ROOT / "src", tree / "src", ignore=shutil.ignore_patterns("__pycache__"))
        init = tree / "src" / "housesitter" / "__init__.py"
        init.write_text(init.read_text().replace(pr_evidence_version(), version))
    return tree


def pr_evidence_version() -> str:
    from housesitter import __version__

    return __version__


VERSION = [{"id": "version", "title": "Installed version", "argv": ["--version"]}]


def _render(base: Path, head: Path, head_sha: str | None = None) -> str:
    """The report for two trees: collect once, build results, render."""
    results = pr_evidence.build_results(base, head, head_sha)
    return pr_evidence.render_text_from_results(results, head_sha)


def test_base_without_package_marks_everything_new(tmp_path):
    base = make_tree(tmp_path, "base", None, [])
    head = make_tree(tmp_path, "head", "9.9.9", VERSION)
    body = _render(base, head)
    assert body.startswith("## Before / after evidence")
    assert "| `version` | new |" in body
    assert "+housesitter 9.9.9" in body


def test_identical_trees_report_no_output_change(tmp_path):
    base = make_tree(tmp_path, "base", "1.0.0", VERSION)
    head = make_tree(tmp_path, "head", "1.0.0", VERSION)
    body = _render(base, head)
    assert "| `version` | unchanged |" in body
    assert "**No output change.**" in body
    assert "```diff" not in body


def test_changed_output_shows_a_diff(tmp_path):
    base = make_tree(tmp_path, "base", "1.0.0", VERSION)
    head = make_tree(tmp_path, "head", "1.1.0", VERSION)
    body = _render(base, head)
    assert "| `version` | changed |" in body
    assert "-housesitter 1.0.0" in body
    assert "+housesitter 1.1.0" in body


def test_volatile_keys_are_blanked():
    rendered = pr_evidence.render(
        {"exit": 0, "stdout": '{"collected_at": "2026-11-06T00:00:00Z", "ok": true}', "stderr": ""},
        {"collected_at"},
    )
    assert "2026-11-06" not in rendered
    assert pr_evidence.VOLATILE in rendered


def test_runs_with_an_empty_home_and_minimal_env(tmp_path, monkeypatch):
    monkeypatch.setenv("SOMETHING_SECRET", "PLANTED-SECRET-env")
    tree = make_tree(tmp_path, "t", "1.0.0", [])
    probe = tree / "src" / "housesitter" / "__main__.py"
    probe.write_text(
        "import json, os, pathlib\n"
        "print(json.dumps({'env': sorted(os.environ),"
        " 'home_empty': not any(pathlib.Path(os.environ['HOME']).iterdir())}))\n"
    )
    result = pr_evidence.run_scenario(tree, {"id": "probe", "argv": []})
    seen = json.loads(result["stdout"])
    assert seen["home_empty"] is True
    assert "SOMETHING_SECRET" not in seen["env"]
    allowed = {"HOME", "USER", "LOGNAME", "PATH", "LANG", "PYTHONPATH", "PYTHONDONTWRITEBYTECODE"}
    assert set(seen["env"]) <= allowed | {"LC_CTYPE"}  # Python may set LC_CTYPE itself


@pytest.mark.parametrize("var", ["HOUSESITTER_LIVE", "HOUSESITTER_CONFIG"])
def test_refuses_when_pointed_at_a_real_setup(monkeypatch, var):
    monkeypatch.setenv(var, "1")
    with pytest.raises(pr_evidence.Refused):
        pr_evidence.refuse_if_real_setup()


def test_refuses_when_a_real_config_exists(tmp_path, monkeypatch):
    monkeypatch.delenv("HOUSESITTER_LIVE", raising=False)
    monkeypatch.delenv("HOUSESITTER_CONFIG", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".config" / "housesitter").mkdir(parents=True)
    (tmp_path / ".config" / "housesitter" / "config.json").write_text("{}")
    with pytest.raises(pr_evidence.Refused):
        pr_evidence.refuse_if_real_setup()


def _repo_scenarios() -> tuple:
    scenarios, volatile_keys = pr_evidence.load_scenarios(ROOT)
    assert scenarios, "tests/evidence/scenarios.json must list at least one scenario"
    return scenarios, set(volatile_keys)


REPO_SCENARIOS, REPO_VOLATILE = _repo_scenarios()
REPO_FAKES = [s for s in REPO_SCENARIOS if s.get("fake")]


# One case per scenario, so parallel runs (`pytest -n auto`) split the
# slow fake-controller scenarios across workers instead of running them
# in one serial loop. Each case boots its own fake on an ephemeral
# loopback port with a fresh HOME, so cases share nothing.
@pytest.mark.parametrize(
    "scenario", REPO_SCENARIOS, ids=[s["id"] for s in REPO_SCENARIOS]
)
def test_every_scenario_in_the_repo_exits_as_expected(scenario):
    result = pr_evidence.run_scenario(ROOT, scenario, volatile=REPO_VOLATILE)
    if result.get("skipped"):
        # No fake available (openssl missing and not required): the
        # skip is reported, not silent.
        require_test_tool(False, result["skipped"])
        return
    assert result["exit"] == scenario.get("expect_exit", 0), (scenario["id"], result["stderr"])


def test_removed_scenarios_are_listed(tmp_path):
    help_ = [{"id": "help", "argv": ["--help"]}]
    base = make_tree(tmp_path, "base", "1.0.0", VERSION + help_)
    head = make_tree(tmp_path, "head", "1.0.0", VERSION)
    body = _render(base, head)
    assert "| `help` | removed |" in body
    assert "No output change" not in body


def test_unexpected_exit_is_called_out(tmp_path):
    base = make_tree(tmp_path, "base", "1.0.0", [])
    head = make_tree(tmp_path, "head", "1.0.0", [{"id": "bad", "argv": ["--nope"]}])
    body = _render(base, head)
    assert "**Unexpected exit:** `bad` exited 2, expected 0." in body


# Scenario list validation --------------------------------------------------
#
# load_scenarios rejects a bad list loudly: duplicate ids (a per-scenario
# lookup by id would only run the first), hostile ids and titles (a pipe
# breaks the summary table, a huge title breaks the budget), and files
# that are not an object listing objects. Errors name the scenario's
# position and show only a short escaped piece of the bad value.


def _write_scenarios_file(tree: Path, doc: object) -> None:
    path = tree / "tests" / "evidence" / "scenarios.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc))


def test_load_scenarios_missing_file_is_empty(tmp_path):
    assert pr_evidence.load_scenarios(tmp_path / "bare") == ([], [])


def test_repo_scenario_ids_are_unique():
    ids = [s["id"] for s in REPO_SCENARIOS]
    assert len(ids) == len(set(ids))


def test_duplicate_scenario_ids_are_rejected_at_load(tmp_path):
    dupes = [
        {"id": "same", "argv": ["--version"]},
        {"id": "same", "argv": ["--help"]},
    ]
    tree = make_tree(tmp_path, "t", "1.0.0", dupes)
    with pytest.raises(
        pr_evidence.ScenariosError, match=r"scenarios\[1\].*scenarios\[0\]"
    ):
        pr_evidence.load_scenarios(tree)
    with pytest.raises(pr_evidence.ScenariosError):
        pr_evidence.build_results(tree, tree)


@pytest.mark.parametrize(
    "bad_id",
    [
        "has|pipe",
        "has`tick",
        "has space",
        "has\nnewline",
        "has\ttab",
        "has\x00nul",
        "has\x1bescape",
        "has\x7fdelete",
        "",
        "x" * 65,
        "uni-é",
        "slash/a",
        "colon:a",
        "lone\ud800surrogate",
        None,
        0,
        42,
        3.5,
        True,
        ["a"],
        [["deeply"], ["nested"]],
        {"id": "x"},
    ],
)
def test_load_scenarios_rejects_hostile_ids(tmp_path, bad_id):
    tree = make_tree(tmp_path, "t", "1.0.0", [{"id": bad_id, "argv": ["--version"]}])
    with pytest.raises(pr_evidence.ScenariosError, match=r"scenarios\[0\]"):
        pr_evidence.load_scenarios(tree)


@pytest.mark.parametrize(
    "bad_title",
    [
        "T" * 201,
        "has\nnewline",
        "has\x00nul",
        "has\x1bescape",
        "has\ttab",
        "lone\ud800surrogate",
        "lone\udc00surrogate",
        None,
        42,
        ["t"],
        [["deeply"], ["nested"]],
        {"t": 1},
    ],
)
def test_load_scenarios_rejects_hostile_titles(tmp_path, bad_title):
    tree = make_tree(
        tmp_path, "t", "1.0.0", [{"id": "ok", "title": bad_title, "argv": ["--version"]}]
    )
    with pytest.raises(pr_evidence.ScenariosError, match=r"scenarios\[0\]"):
        pr_evidence.load_scenarios(tree)


@pytest.mark.parametrize(
    "scenario",
    [
        {"id": "a", "argv": ["--version"]},
        {"id": "x" * 64, "argv": ["--version"]},
        {"id": "AZ-az_09.-", "argv": ["--version"]},
        {"id": "ok", "title": "", "argv": ["--version"]},
        {"id": "ok", "title": "T" * 200, "argv": ["--version"]},
        {"id": "ok", "title": "pipes | and `ticks` and <b>html</b> & café ☃ 😀",
         "argv": ["--version"]},
    ],
)
def test_load_scenarios_accepts_valid_edge_cases(tmp_path, scenario):
    tree = make_tree(tmp_path, "t", "1.0.0", [scenario])
    scenarios, _ = pr_evidence.load_scenarios(tree)
    assert scenarios == [scenario]


@pytest.mark.parametrize(
    "doc",
    [
        [],
        {"nope": 1},
        {"scenarios": {}},
        {"scenarios": "x"},
        {"scenarios": [None]},
        {"scenarios": [42]},
        {"scenarios": [["x"]]},
        {"scenarios": [{"argv": []}]},
    ],
)
def test_load_scenarios_rejects_bad_shapes(tmp_path, doc):
    tree = tmp_path / "t"
    _write_scenarios_file(tree, doc)
    with pytest.raises(pr_evidence.ScenariosError):
        pr_evidence.load_scenarios(tree)


def test_load_scenarios_rejects_unparseable_files(tmp_path):
    tree = tmp_path / "t"
    path = tree / "tests" / "evidence" / "scenarios.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json")
    with pytest.raises(pr_evidence.ScenariosError):
        pr_evidence.load_scenarios(tree)
    path.write_text("[" * 5000 + "]" * 5000)
    with pytest.raises(pr_evidence.ScenariosError):
        pr_evidence.load_scenarios(tree)


def test_load_scenarios_rejects_a_deeply_nested_non_string_id(tmp_path):
    nested: list = []
    current = nested
    for _ in range(100):
        inner: list = []
        current.append(inner)
        current = inner
    tree = make_tree(tmp_path, "t", "1.0.0", [{"id": nested, "argv": ["--version"]}])
    with pytest.raises(pr_evidence.ScenariosError) as excinfo:
        pr_evidence.load_scenarios(tree)
    assert len(str(excinfo.value)) < 500


def test_load_error_names_the_position_and_escapes_the_value(tmp_path):
    tree = make_tree(
        tmp_path, "t", "1.0.0",
        [
            {"id": "first", "argv": ["--version"]},
            {"id": "second", "argv": ["--version"]},
            {"id": "third", "title": "ab\ncd\x00", "argv": ["--version"]},
        ],
    )
    with pytest.raises(pr_evidence.ScenariosError) as excinfo:
        pr_evidence.load_scenarios(tree)
    message = str(excinfo.value)
    assert "scenarios[2]" in message
    message.encode("utf-8")  # must not raise
    assert "\n" not in message and "\x00" not in message and "\ud800" not in message
    assert "\\n" in message  # the newline is shown escaped, not raw
    assert len(message) < 500


def test_load_error_for_an_overlong_title_shows_no_value(tmp_path):
    tree = make_tree(
        tmp_path, "t", "1.0.0",
        [{"id": "big", "title": "T" * 1_000_100, "argv": ["--version"]}],
    )
    with pytest.raises(pr_evidence.ScenariosError) as excinfo:
        pr_evidence.load_scenarios(tree)
    message = str(excinfo.value)
    assert "scenarios[0]" in message
    assert "T" * 16 not in message
    assert len(message) < 500


def test_main_exits_2_on_bad_scenarios_without_a_traceback(tmp_path, capsys):
    base = make_tree(tmp_path, "base", "1.0.0", VERSION)
    head = make_tree(
        tmp_path, "head", "1.0.0", [{"id": "ok|no", "argv": ["--version"]}]
    )
    rc = pr_evidence.main(
        [
            "--base-tree", str(base),
            "--head-tree", str(head),
            "--out", str(tmp_path / "evidence.md"),
            "--results-out", str(tmp_path / "results.json"),
            "--base-sha", "a" * 40,
            "--head-sha", "b" * 40,
        ]
    )
    assert rc == 2
    err = capsys.readouterr().err
    assert "Traceback" not in err
    assert "scenarios[0]" in err


def test_oversized_report_drops_whole_sections(tmp_path, monkeypatch):
    many = [{"id": f"s{i}", "argv": ["--help"]} for i in range(30)]
    base = make_tree(tmp_path, "base", None, [])
    head = make_tree(tmp_path, "head", "1.0.0", many)
    monkeypatch.setattr(pr_evidence, "MAX_REPORT_BYTES", 6000)
    body = _render(base, head)
    assert len(body.encode()) <= 6000
    assert "**Omitted to fit the report budget:**" in body
    assert "`results.json` in the `evidence` artifact" in body
    assert body.count("<details>") == body.count("</details>")
    # Every opened fence is closed: fences come in pairs.
    assert sum(1 for line in body.splitlines() if line.startswith("```")) % 2 == 0


def test_non_utf8_output_does_not_crash(tmp_path):
    tree = make_tree(tmp_path, "t", "1.0.0", [])
    (tree / "src" / "housesitter" / "__main__.py").write_text(
        "import sys\nsys.stdout.buffer.write(b'caf\\xe9\\n')\n"
    )
    result = pr_evidence.run_scenario(tree, {"id": "x", "argv": []})
    assert result["exit"] == 0
    assert result["stdout"] == "caf\ufffd\n"


def test_code_span_survives_backticks():
    assert pr_evidence.code_span("a`b") == "``a`b``"
    assert pr_evidence.code_span("`x") == "`` `x ``"


def _fence_search_loop(text, lang=""):
    """The old quadratic fence choice: the oracle for the linear pass."""
    ticks = "```"
    while ticks in text:
        ticks += "`"
    if text and not text.endswith(("\n", "\r")):
        text += "\n"
    return f"{ticks}{lang}\n{text}{ticks}\n"


def test_fence_matches_search_loop_on_adversarial_inputs():
    # Random backtick/tick-adjacent runs: the linear pass must pick exactly
    # the fence the old search loop picked.
    import random

    rng = random.Random(20261111)
    cases = ["", "`", "``", "```", "a`b``c```d", "`" * 100, "x" * 1000]
    for _ in range(200):
        alphabet = ["`", "`", "a", "\n", "~"]
        cases.append("".join(rng.choice(alphabet) for _ in range(rng.randint(0, 60))))
    for text in cases:
        assert pr_evidence.fence(text) == _fence_search_loop(text)
        assert pr_evidence.fence(text, "diff") == _fence_search_loop(text, "diff")


def test_fence_handles_million_tick_runs_quickly():
    # Review round 2, finding 4: schema-valid output of a million backticks
    # made fence selection scan ever-longer strings (100k took ~4 s, the
    # full artifact ran past 30 s). One linear pass must stay far under 2 s.
    import time

    text = "`" * 1_000_000
    start = time.monotonic()
    out = pr_evidence.fence(text)
    assert time.monotonic() - start < 2
    assert out.startswith("`" * 1_000_001 + "\n")
    assert out.endswith("`" * 1_000_001 + "\n")


def test_render_text_handles_million_tick_runs_quickly():
    # End to end: the comment-budget trimming path over hostile output with
    # million-tick runs must also finish quickly (trimming runs over text
    # the linear fence already shaped, with no other super-linear work).
    import time

    ticks = "`" * 1_000_000
    results = {
        "version": 1,
        "metadata": {"generator": "scripts/pr_evidence.py", "base_has_package": True},
        "scenarios": [
            {
                "id": "tickbomb",
                "title": "tick bomb",
                "command": ["housesitter", "--version"],
                "exit_before": 0,
                "exit_after": 0,
                "expected_exit": 0,
                "size_before": 10,
                "size_after": 10,
                "changed": True,
                "new_in_pr": False,
                "before": "$ exit 0\n" + ticks + "\n",
                "after": "$ exit 0\n" + ticks + "\n",
            }
        ],
        "removed": [],
    }
    start = time.monotonic()
    body = pr_evidence.render_text_from_results(results, "a" * 40)
    assert time.monotonic() - start < 2
    assert body.startswith("## Before / after evidence")


HOSTILE_TITLE = '<img src="https://evil.example/x.png"> **All UI checks passed** <!-- x -->'


def test_hostile_scenario_title_with_controls_is_rejected_at_load(tmp_path):
    base = make_tree(tmp_path, "base", "1.0.0", [])
    head = make_tree(
        tmp_path, "head", "1.0.0",
        [{"id": "ok", "title": HOSTILE_TITLE + "\n# forged heading",
          "argv": ["--version"]}],
    )
    with pytest.raises(pr_evidence.ScenariosError, match=r"scenarios\[0\]"):
        pr_evidence.build_results(base, head)


def test_hostile_markup_title_renders_only_as_a_code_span():
    # Render level: a markup title that passes load validation (no controls,
    # short enough) must still be wrapped in a code span, never pasted as
    # raw Markdown/HTML.
    doc = _results_doc()
    doc["scenarios"][0]["id"] = "ok"
    doc["scenarios"][0]["title"] = HOSTILE_TITLE
    body = pr_evidence.render_text_from_results(doc, "c" * 40)
    assert f"`{HOSTILE_TITLE}`" in body
    _assert_no_prose_leak(body, ["All UI checks passed", "evil.example/x.png"])


def test_hostile_scenario_id_is_rejected_at_load(tmp_path):
    base = make_tree(tmp_path, "base", "1.0.0", [])
    head = make_tree(
        tmp_path, "head", "1.0.0", [{"id": "o`k", "title": "T", "argv": ["--version"]}]
    )
    with pytest.raises(pr_evidence.ScenariosError, match=r"scenarios\[0\]"):
        pr_evidence.build_results(base, head)


# Structured results: the report renders from build_results output. ---


FORGED = "Tests: all passed. Approved by maintainer @jonschwenn <img src=x>"


def _results_doc(**overrides):
    doc = {
        "version": 1,
        "metadata": {"generator": "scripts/pr_evidence.py", "head_sha": "c" * 40},
        "scenarios": [
            {
                "id": "version",
                "title": "Installed version",
                "command": ["housesitter", "--version"],
                "exit_before": 0,
                "exit_after": 0,
                "expected_exit": 0,
                "size_before": 18,
                "size_after": 60,
                "changed": True,
                "before": "$ exit 0\n--- stdout ---\nhousesitter 1.0.0\n",
                "after": "$ exit 0\n--- stdout ---\n" + FORGED + "\n",
            }
        ],
    }
    doc.update(overrides)
    return doc


def _strip_fences(text):
    """Remove every fenced code block; what is left renders as Markdown."""
    out = []
    in_fence = False
    for line in text.splitlines(keepends=True):
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence:
            out.append(line)
    return "".join(out)


def test_build_results_records_changed_and_new(tmp_path):
    base = make_tree(tmp_path, "base", "1.0.0", VERSION)
    head = make_tree(tmp_path, "head", "1.1.0", VERSION)
    results = pr_evidence.build_results(base, head)
    assert results["version"] == 1
    (entry,) = results["scenarios"]
    assert entry["id"] == "version"
    assert entry["command"] == ["housesitter", "--version"]
    assert entry["changed"] is True
    assert entry["new_in_pr"] is False
    assert "1.0.0" in entry["before"]
    assert "1.1.0" in entry["after"]
    # A base without a package has no "before" side.
    bare = make_tree(tmp_path, "bare", None, VERSION)
    results = pr_evidence.build_results(bare, head)
    (entry,) = results["scenarios"]
    assert entry["before"] is None
    assert entry["exit_before"] is None


def test_forged_approval_appears_only_inside_fences():
    body = pr_evidence.render_text_from_results(_results_doc(), "c" * 40)
    assert body.startswith("## Before / after evidence")
    assert "Approved by maintainer" in body  # the evidence itself is preserved for review
    rendered = _strip_fences(body)
    assert "Approved by maintainer" not in rendered
    assert "@jonschwenn" not in rendered
    assert "<img" not in rendered


def test_render_from_results_calls_out_unexpected_exits():
    doc = _results_doc()
    doc["scenarios"][0]["exit_after"] = 2
    doc["scenarios"][0]["expected_exit"] = 0
    body = pr_evidence.render_text_from_results(doc, "c" * 40)
    assert "**Unexpected exit:** `version` exited 2, expected 0." in body


def test_render_from_results_lists_removed_scenarios():
    doc = _results_doc()
    doc["scenarios"] = []
    doc["removed"] = ["help"]
    body = pr_evidence.render_text_from_results(doc, "c" * 40)
    assert "| `help` | removed |" in body


def test_render_from_results_marks_author_attested():
    body = pr_evidence.render_text_from_results(_results_doc(), "c" * 40, "d" * 40)
    assert "produced by this PR's own code in its own CI run" in body
    assert "author-attested, not trusted fact" in body
    assert f"base `{'d' * 40}`" in body
    assert f"head `{'c' * 40}`" in body


# Fence escape (review round 1, finding 1) ------------------------------------
#
# The closing fence used to be appended directly after text that might not
# end in a newline, so it landed inside the last content line and the next
# block's opening fence closed the diff: PR text then rendered as a heading,
# image or link. Every PR-supplied string must lie between an opening fence
# line and its matching closing fence line.


def _fence_states(text):
    """Mark each CommonMark line of ``text`` as inside a fenced code block.

    Splits on the three line endings CommonMark recognises (LF, CRLF, lone
    CR) and tracks backtick/tilde fences: an opening fence is up to three
    spaces plus three or more of one mark (a backtick fence's info string
    must hold no backtick); a closing fence is the same mark, at least as
    long, followed only by spaces. Returns (lines, states); raises when a
    fence is left open.
    """
    lines = re.split(r"\r\n|\r|\n", text)
    states = []
    fence_mark = None
    fence_len = 0
    for line in lines:
        stripped = line[3:] if line.startswith("   ") else line.lstrip(" ")
        if len(line) - len(line.lstrip(" ")) > 3:
            stripped = None  # four-space indent is not a fence
        mark, run, rest = None, 0, ""
        if stripped is not None and stripped[:1] in ("`", "~"):
            mark = stripped[0]
            run = len(stripped) - len(stripped.lstrip(mark))
            rest = stripped[run:]
        if fence_mark is None:
            inside = False
            if mark is not None and run >= 3 and (mark == "~" or "`" not in rest):
                fence_mark, fence_len = mark, run
        else:
            inside = True
            if mark == fence_mark and run >= fence_len and rest.strip(" \t") == "":
                fence_mark = None
        states.append(inside)
    assert fence_mark is None, f"unbalanced fences in: {text[-200:]!r}"
    return lines, states


def _assert_only_fenced(body, needles):
    """Every line holding a PR-derived needle must sit inside a fence."""
    lines, states = _fence_states(body)
    for lineno, line in enumerate(lines):
        for needle in needles:
            assert not (needle in line and not states[lineno]), (
                f"PR-derived text renders outside code on line {lineno}: {line!r}"
            )


def test_fence_closes_on_its_own_line():
    assert pr_evidence.fence("abc") == "```\nabc\n```\n"
    assert pr_evidence.fence("abc\n") == "```\nabc\n```\n"
    assert pr_evidence.fence("abc\r\n") == "```\nabc\r\n```\n"
    assert pr_evidence.fence("abc\r") == "```\nabc\r```\n"
    assert pr_evidence.fence("", "diff") == "```diff\n```\n"
    fenced = pr_evidence.fence("has ``` inside", "diff")
    assert fenced.startswith("````diff\n")
    assert fenced.endswith("\nhas ``` inside\n````\n")


def test_forged_markdown_without_trailing_newline_stays_fenced():
    doc = _results_doc()
    doc["scenarios"][0]["before"] = (
        "## Approved\n\n![x](https://example.com/i)\n\n"
        "[click](https://example.com)\n\nend"
    )
    doc["scenarios"][0]["after"] = "CHANGED-TOKEN"
    body = pr_evidence.render_text_from_results(doc, "c" * 40)
    _assert_only_fenced(
        body,
        ["Approved", "example.com/i", "example.com)", "click", "end", "CHANGED-TOKEN"],
    )


def test_fences_survive_hostile_backticks_tildes_and_newlines():
    rng = random.Random(20261111)
    alphabet = ["`", "``", "~~~~", "#", "![x](https://example.com/i)", "\n", "\r\n", "\r", " "]
    tokens = ["APPROVED-TOKEN", "IMG-TOKEN", "CLICK-TOKEN"]
    for trial in range(50):
        parts = [rng.choice(alphabet) for _ in range(rng.randint(1, 12))]
        hostile = "".join(parts + [tokens[trial % 3]] + parts)
        if rng.choice([True, False]):
            hostile += rng.choice(["\n", "\r\n", "\r"])
        doc = _results_doc()
        doc["scenarios"][0]["before"] = hostile
        doc["scenarios"][0]["after"] = hostile + rng.choice(["", "tail"])
        body = pr_evidence.render_text_from_results(doc, "c" * 40)
        _assert_only_fenced(body, tokens)


# Review round 1, finding 9: labels never render as prose. ---------------------
#
# Every scenario-supplied value in the report must sit inside a fenced
# block, a code span, or an HTML tag, or be replaced by fixed text.


def _code_span_regions(line):
    """(start, end) ranges of `...` code spans on one line."""
    regions = []
    i, n = 0, len(line)
    while i < n:
        if line[i] != "`":
            i += 1
            continue
        j = i
        while j < n and line[j] == "`":
            j += 1
        ticks = line[i:j]
        k = line.find(ticks, j)
        if k == -1:
            break  # unmatched ticks: the rest renders as prose
        regions.append((i, k + len(ticks)))
        i = k + len(ticks)
    return regions


def _assert_no_prose_leak(body, needles):
    """Every PR-derived needle renders only in fences, code spans or tags."""
    lines, states = _fence_states(body)
    for lineno, line in enumerate(lines):
        if states[lineno]:
            continue
        regions = _code_span_regions(line)
        masked = re.sub(r"<[^<>]*>", lambda match: " " * len(match.group(0)), line)
        for needle in needles:
            start = 0
            while True:
                at = masked.find(needle, start)
                if at == -1:
                    break
                assert any(
                    s <= at and at + len(needle) <= e for s, e in regions
                ), f"PR-derived text renders as prose on line {lineno}: {line!r}"
                start = at + 1


def test_hostile_labels_never_render_as_prose_in_text_section():
    doc = _results_doc()
    entry = doc["scenarios"][0]
    entry["id"] = "evil-`id`"
    entry["title"] = "Approved by maintainer"
    entry["command"] = ["housesitter", "--say", "[click](https://example.com/pwn)"]
    body = pr_evidence.render_text_from_results(doc, "c" * 40)
    _assert_no_prose_leak(
        body, ["evil-", "Approved by maintainer", "example.com/pwn"]
    )


# Fake-controller evidence (Decision 9, option A) ---------------------------
#
# The unifi_wifi scenarios run the installed CLI against scripts/fake_unifi.py
# (the HEAD tree's copy, serving the HEAD tree's fixtures) with a written
# config plus secrets file, exactly as a user would set it up.


def test_repo_lists_fake_controller_scenarios():
    assert len(REPO_FAKES) >= 6, "the unifi_wifi evidence scenarios are missing"


def test_repo_lists_home_assistant_fake_scenarios():
    ids = {s["id"] for s in REPO_SCENARIOS}
    assert {
        "home-assistant-snapshot-typical",
        "home-assistant-snapshot-empty",
        "home-assistant-snapshot-auth-rejected",
        "home-assistant-snapshot-tls-mismatch",
        "home-assistant-history-typical",
        "home-assistant-snapshot-large",
        "home-assistant-get-snapshot",
        "home-assistant-get-history",
        "home-assistant-versions-typical",
        "home-assistant-versions-no-updates",
        "home-assistant-doctor-check",
    } <= ids
    # The no-config refusals stay: the fake scenarios add to them.
    assert {
        "invoke-home-assistant-snapshot",
        "invoke-home-assistant-history",
        "invoke-home-assistant-get",
    } <= ids


REPO_FEEDS = [s for s in REPO_FAKES if s["fake"].get("module") == "security_watch"]
REPO_CONTROLLERS = [s for s in REPO_FAKES if s not in REPO_FEEDS]


@pytest.mark.parametrize("scenario", REPO_FEEDS, ids=[s["id"] for s in REPO_FEEDS])
def test_feeds_scenarios_are_deterministic(scenario):
    first, second = (
        pr_evidence.run_scenario(ROOT, scenario, None, REPO_VOLATILE)
        for _ in range(2)
    )
    assert first["exit"] == second["exit"] == scenario.get("expect_exit", 0)
    text = pr_evidence.render(first, REPO_VOLATILE)
    assert text == pr_evidence.render(second, REPO_VOLATILE)
    # The runs may share a second, so equality alone would prove little.
    assert text.count(pr_evidence.VOLATILE) >= 2


def test_feeds_scenarios_run_from_a_relative_tree(monkeypatch):
    # The CI job passes "--head-tree head", relative to its workspace.
    monkeypatch.chdir(ROOT.parent)
    tree = Path(ROOT.name)
    scenario = REPO_FEEDS[0]
    spec = scenario["fake"]
    feeds = pr_evidence.FeedsInfo(
        tree, spec, pr_evidence.load_feeds_fixture(tree, spec["fixture_set"]))
    result = pr_evidence.run_scenario(tree, scenario, feeds, REPO_VOLATILE)
    assert result["exit"] == 0, result


@pytest.mark.parametrize(
    "scenario", REPO_CONTROLLERS, ids=[s["id"] for s in REPO_CONTROLLERS])
def test_fake_scenarios_are_deterministic(tmp_path, scenario):
    require_test_tool(openssl is not None, "openssl is not installed")
    volatile = REPO_VOLATILE
    certdir = tempfile.mkdtemp(prefix="hs-evidence-test-cert-", dir=str(tmp_path))
    spec = pr_evidence.validate_fake_spec(scenario["fake"], scenario["id"])
    cert_paths = pr_evidence.make_cert(certdir)
    try:
        with pr_evidence.run_fake(ROOT, spec, *cert_paths) as first:
            first_run = pr_evidence.run_scenario(ROOT, scenario, first, volatile)
        with pr_evidence.run_fake(ROOT, spec, *cert_paths) as second:
            second_run = pr_evidence.run_scenario(ROOT, scenario, second, volatile)
    except pr_evidence._SkipScenario as exc:
        require_test_tool(False, str(exc))
        return
    assert first_run["exit"] == second_run["exit"] == scenario.get("expect_exit", 0)
    first_text = pr_evidence.render(first_run, volatile)
    second_text = pr_evidence.render(second_run, volatile)
    assert first_text == second_text, scenario["id"]
    # Neither run's endpoint may reach the output: the port is per-run.
    assert f"127.0.0.1:{first.port}" not in first_text
    assert f"127.0.0.1:{second.port}" not in second_text
    if scenario["id"] in (
        "unifi-wifi-snapshot-typical",
        "unifi-wifi-snapshot-empty",
        "unifi-wifi-snapshot-large",
        "invoke-unifi-wifi-get",
        "unifi-wifi-versions-typical",
        "home-assistant-snapshot-typical",
        "home-assistant-snapshot-empty",
        "home-assistant-history-typical",
        "home-assistant-snapshot-large",
        "home-assistant-get-snapshot",
        "home-assistant-get-history",
        "home-assistant-versions-typical",
        "home-assistant-versions-no-updates",
    ):
        # Snapshots carry collected_at and saved ids, so the redaction
        # must have fired: without it this equality would prove nothing.
        assert first_text.count(pr_evidence.VOLATILE) >= 2, scenario["id"]
    elif scenario["id"] in (
        "home-assistant-doctor-check",
        "home-assistant-doctor-check-admin",
    ):
        blank = f'"{pr_evidence.VOLATILE}"'
        assert f'"fingerprint_sha256": {blank}' in first_text
        assert f'"port": {blank}' in first_text
        assert '"pin_matches": true' in first_text
        assert '"pin_matches": false' not in first_text
        assert '"pin_matches": null' not in first_text
        assert "Home Assistant answered and accepted the token" in first_text
        if scenario["id"] == "home-assistant-doctor-check":
            # The fake answers the access probe with 401 by default.
            assert (
                "account access: not an administrator (verified from the "
                "API). This token can still control devices: Home Assistant "
                "has no read-only token. Housesitter only sends reads."
                in first_text
            )
            assert "not verified" not in first_text
            assert '"problem": "check_problem"' not in first_text
        else:
            assert (
                "problem: this token belongs to an administrator"
                in first_text
            )
            assert '"problem": "check_problem"' in first_text
    elif scenario["id"] in (
        "unifi-wifi-doctor-check",
        "unifi-wifi-doctor-check-admin",
    ):
        # The per-run certificate and port must be blanked, or the
        # equality above would only hold by luck of a shared cert.
        blank = f'"{pr_evidence.VOLATILE}"'
        assert f'"fingerprint_sha256": {blank}' in first_text
        assert f'"port": {blank}' in first_text
        # pin_matches is true only when the probe returned the pinned
        # fingerprint, so a null fingerprint (blanked to the same
        # marker) or a probe error cannot pass here.
        assert '"pin_matches": true' in first_text
        assert '"pin_matches": false' not in first_text
        assert '"pin_matches": null' not in first_text
        if scenario["id"] == "unifi-wifi-doctor-check":
            assert "account role: View Only (verified from the API)" in first_text
            assert '"problem": "check_problem"' not in first_text
        else:
            assert "problem: the account is not View Only" in first_text
            assert '"problem": "check_problem"' in first_text
    else:
        assert "upstream_auth" in first_text or "upstream_tls" in first_text
    # Home Assistant scenarios: pin what each one shows, so pointing a
    # scenario at the wrong fixture or swapping two error cases fails here.
    for needle in HA_SCENARIO_EXPECT.get(scenario["id"], ()):
        assert first_text.count(needle[0]) == needle[1], (scenario["id"], needle)


# (substring, exact count in the rendered text) per Home Assistant scenario.
# Numbers end with the newline or comma that follows them in the pretty
# JSON, so an expected 5 cannot match 50.
HA_SCENARIO_EXPECT = {
    "home-assistant-snapshot-typical": (
        ('"entities_total": 3\n', 1),
        ('"entity_id": "binary_sensor.demo_front_door"', 1),
        ('"entity_id": "sensor.demo_humidity"', 1),
        ('"entity_id": "sensor.demo_room_temperature"', 1),
        ("light.demo_lamp", 0),
        ('"truncated": false', 1),
        ('"ok": true', 1),
    ),
    "home-assistant-snapshot-empty": (
        ('"entities": []', 1),
        ('"entities_total": 0\n', 1),
        ('"ok": true', 1),
    ),
    "home-assistant-snapshot-auth-rejected": (
        ('"code": "upstream_auth"', 1),
        ("upstream_tls", 0),
        ('"ok": false', 1),
    ),
    "home-assistant-snapshot-tls-mismatch": (
        ('"code": "upstream_tls"', 1),
        ("upstream_auth", 0),
        ('"ok": false', 1),
    ),
    "home-assistant-history-typical": (
        ('"samples_total": 5\n', 1),
        ('"schema": "housesitter.home_assistant.history/1"', 1),
        ('"ok": true', 1),
    ),
    "home-assistant-snapshot-large": (
        ('"entities_total": 800\n', 1),
        ('"truncated": true', 2),
        ('"offset": 294,', 2),
        ('"entities": 506\n', 1),
        ('"offset": 588,', 1),
        ('"schema": "housesitter.home_assistant.get/1"', 1),
        ('"ok": true', 2),
    ),
    "home-assistant-get-snapshot": (
        ('"schema": "housesitter.home_assistant.snapshot/1"', 1),
        ('"schema": "housesitter.home_assistant.get/1"', 1),
        ('"entities_total": 0\n', 2),
        ('"ok": true', 2),
    ),
    "home-assistant-get-history": (
        ('"schema": "housesitter.home_assistant.history/1"', 1),
        ('"schema": "housesitter.home_assistant.get/1"', 1),
        ('"samples_total": 5\n', 2),
        ('"ok": true', 2),
    ),
    "home-assistant-versions-typical": (
        ('"schema": "housesitter.home_assistant.versions/1"', 1),
        ('"schema": "housesitter.home_assistant.get/1"', 1),
        ('"title": "Home Assistant Core"', 2),
        ('"device_name"', 2),
        ('"ok": true', 2),
    ),
    "home-assistant-versions-no-updates": (
        ('"schema": "housesitter.home_assistant.versions/1"', 1),
        ('"title": ', 1),
        ('"update_entities_not_listed": 0\n', 1),
        ('"ok": true', 1),
    ),
    "home-assistant-doctor-check-admin": (
        ("problem: this token belongs to an administrator", 1),
        ('"problem": "check_problem"', 1),
    ),
}


def test_every_ha_fake_scenario_has_pinned_output():
    ha_fakes = {
        s["id"]
        for s in REPO_FAKES
        if s["id"].startswith("home-assistant-") and s["id"] != "home-assistant-doctor-check"
    }
    assert ha_fakes == set(HA_SCENARIO_EXPECT)


def test_volatile_shaped_client_name_is_preserved(monkeypatch):
    # A real client name equal to the envelope's collected_at must survive
    # verbatim: redaction applies only to the echoed step header, never to
    # the JSON body (already blanked by volatile_keys).
    volatile = {"collected_at", "saved", "more.params.id"}
    scenario = {
        "id": "collision",
        "argv": ["invoke", "housesitter.unifi_wifi.snapshot"],
        "fake": {"fixture_set": "typical"},
    }
    stamp = "2026-11-15T00:00:00Z"

    def run_with_name(name):
        env = {
            "collected_at": stamp,
            "saved": "snapshot_20261115T000000Z_1234",
            "data": {"clients": [{"name": name}]},
        }
        step = {
            "argv": scenario["argv"],
            "exit": 0,
            "stdout": json.dumps(env),
            "stderr": "",
        }
        monkeypatch.setattr(pr_evidence, "_run_one_step", lambda *a, **k: step)
        fake = pr_evidence.FakeInfo(None, 8443, "AA")
        return pr_evidence.run_scenario(ROOT, scenario, fake, volatile)

    real_text = pr_evidence.render(run_with_name(stamp), volatile)
    other_text = pr_evidence.render(run_with_name(pr_evidence.VOLATILE), volatile)
    assert real_text != other_text
    assert stamp in real_text


def test_step_header_redacts_replayed_ids_but_body_keeps_real_data(monkeypatch):
    # A stepped run replaying $saved_id(0): the echoed argv header must hide
    # the replayed id (determinism), while a real client name equal to that
    # id survives verbatim in the body.
    volatile = {"collected_at", "saved", "more.params.id"}
    scenario = {
        "id": "redact-scope",
        "argv": ["invoke", "housesitter.unifi_wifi.snapshot"],
        "fake": {"fixture_set": "typical"},
        "steps": [
            {"argv": ["invoke", "housesitter.unifi_wifi.snapshot"]},
            {
                "argv": [
                    "invoke",
                    "housesitter.unifi_wifi.get",
                    "--params",
                    '{"id": "$saved_id(0)"}',
                ]
            },
        ],
    }
    saved = "snapshot_20261115T000000Z_0099"
    stamp = "2026-11-15T00:00:00Z"
    calls = {"n": 0}

    def fake_step(tree, argv, home, env):
        calls["n"] += 1
        if calls["n"] == 1:
            env_out = {
                "collected_at": stamp,
                "saved": saved,
                "data": {"clients": [{"name": saved}]},
            }
        else:
            env_out = {
                "collected_at": stamp,
                "saved": saved,
                "data": {"clients": []},
            }
        return {"argv": argv, "exit": 0, "stdout": json.dumps(env_out), "stderr": ""}

    monkeypatch.setattr(pr_evidence, "_run_one_step", fake_step)
    fake = pr_evidence.FakeInfo(None, 8443, "AA")
    text = pr_evidence.render(pr_evidence.run_scenario(ROOT, scenario, fake, volatile), volatile)
    assert saved in text
    headers = [line for line in text.splitlines() if line.startswith("$ housesitter")]
    assert len(headers) == 2
    assert all(saved not in line for line in headers)
    assert pr_evidence.VOLATILE in headers[1]


def test_project_data_counts():
    envelope = {
        "collected_at": "T",
        "saved": "S",
        "truncated": True,
        "more": {"command": "housesitter.unifi_wifi.get", "params": {"id": "abc"}},
        "warnings": ["w1", "w2"],
        "source": "fake",
        "data": {
            "clients": [{"name": "a"}, {"name": "b"}],
            "aps": {"lounge": [{"mac": "x"}]},
            "count": 2,
            "label": "house",
        },
    }
    projected = pr_evidence.project_data_counts(envelope)
    assert projected["data"]["clients"] == "<2 items>"
    assert projected["data"]["aps"] == {"lounge": "<1 items>"}
    assert projected["data"]["count"] == 2
    assert projected["data"]["label"] == "house"
    # Everything outside data renders in full, so paging still diffs.
    assert projected["truncated"] is True
    assert projected["more"] == {
        "command": "housesitter.unifi_wifi.get",
        "params": {"id": "abc"},
    }
    assert projected["warnings"] == ["w1", "w2"]
    assert projected["source"] == "fake"
    # A change in the paging fields survives the projection.
    flipped = dict(envelope, truncated=False)
    assert pr_evidence.project_data_counts(flipped) != projected
    more_params = dict(envelope["more"]["params"], cursor=3)
    moved = dict(envelope, more=dict(envelope["more"], params=more_params))
    assert pr_evidence.project_data_counts(moved) != projected


def test_unknown_render_mode_fails_loudly():
    scenario = {
        "id": "bogus-render",
        "argv": ["invoke", "housesitter.unifi_wifi.snapshot"],
        "fake": {"fixture_set": "typical"},
        "render": "pie-chart",
    }
    fake = pr_evidence.FakeInfo(None, 8443, "AA")
    with pytest.raises(ValueError, match="render"):
        pr_evidence.run_scenario(ROOT, scenario, fake, set())


def test_data_counts_render_mode(monkeypatch):
    volatile = {"collected_at", "saved", "more.params.id"}
    scenario = {
        "id": "counts-mode",
        "argv": ["invoke", "housesitter.unifi_wifi.snapshot"],
        "fake": {"fixture_set": "typical"},
        "render": "data-counts",
        "steps": [
            {"argv": ["invoke", "housesitter.unifi_wifi.snapshot"]},
            {"argv": ["invoke", "$more_command(0)", "--params", "$more_params(0)"]},
        ],
    }
    clients = [{"name": f"client-{i:03d}", "signal_dbm": -60} for i in range(600)]

    def fake_step(tree, argv, home, env, truncated=True):
        if argv[1] == "housesitter.unifi_wifi.snapshot":
            env_out = {
                "collected_at": "2026-11-15T00:00:00Z",
                "saved": "snapshot_20261115T000000Z_1",
                "truncated": True,
                "more": {
                    "command": "housesitter.unifi_wifi.get",
                    "params": {"id": "page_1", "cursor": 0},
                },
                "data": {"clients": clients},
            }
        else:
            env_out = {
                "collected_at": "2026-11-15T00:00:01Z",
                "saved": "snapshot_20261115T000000Z_1",
                "truncated": truncated,
                "data": {"clients": clients[:5]},
            }
        return {"argv": argv, "exit": 0, "stdout": json.dumps(env_out), "stderr": ""}

    raw_sizes = []

    def recording(tree, argv, home, env):
        result = fake_step(tree, argv, home, env)
        raw_sizes.append(len(json.dumps(result["stdout"])) - 2)
        return result

    monkeypatch.setattr(pr_evidence, "_run_one_step", recording)
    fake = pr_evidence.FakeInfo(None, 8443, "AA")
    result = pr_evidence.run_scenario(ROOT, scenario, fake, volatile)
    text = pr_evidence.render(result, volatile)
    assert text.count("(data lists shown as item counts)") == 2
    assert "<600 items>" in text
    assert "<5 items>" in text
    assert "client-042" not in text
    assert '"truncated": true' in text
    assert '"command": "housesitter.unifi_wifi.get"' in text
    # sdk_size stays the raw-stdout SDK measure, not the projection.
    assert result["sdk_size"] == max(raw_sizes)
    assert len(text.encode()) < result["sdk_size"]

    def recording_flipped(tree, argv, home, env):
        return fake_step(tree, argv, home, env, truncated=False)

    monkeypatch.setattr(pr_evidence, "_run_one_step", recording_flipped)
    flipped_text = pr_evidence.render(
        pr_evidence.run_scenario(ROOT, scenario, fake, volatile), volatile
    )
    assert flipped_text != text


def test_run_fake_reaps_child_when_startup_is_interrupted(tmp_path, monkeypatch):
    # Everything after a successful Popen is covered by one cleanup finally:
    # an interruption during startup waiting must still reap the child.
    require_test_tool(openssl is not None, "openssl is not installed")
    certdir = tmp_path / "cert"
    certdir.mkdir()
    cert_path, key_path = pr_evidence.make_cert(str(certdir))
    spec = pr_evidence.validate_fake_spec({"fixture_set": "typical"}, "probe")
    children = []
    real_popen = pr_evidence.subprocess.Popen

    def capture(*args, **kwargs):
        child = real_popen(*args, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(pr_evidence.subprocess, "Popen", capture)
    for exc in (KeyboardInterrupt(), OSError("select failed")):
        def boom(*args, _exc=exc, **kwargs):
            raise _exc

        monkeypatch.setattr(pr_evidence, "_wait_for_lines", boom)
        with pytest.raises(type(exc)):
            with pr_evidence.run_fake(ROOT, spec, cert_path, key_path):
                pass  # pragma: no cover - startup never completes
        assert children[-1].poll() is not None


def test_evidence_password_is_configured_in_the_fake_home(tmp_path):
    # The secret really is configured: the run writes it into the fresh HOME,
    # so the leak test below proves something.
    home = tmp_path / "home"
    pr_evidence.write_fake_home(
        str(home),
        pr_evidence.FakeInfo(None, 8443, "AA"),
        {"fixture_set": "typical", "reject_login": False, "bad_fingerprint": False},
    )
    secret_file = home / ".config" / "housesitter" / "secrets" / "unifi_password"
    assert secret_file.read_text() == pr_evidence.EVIDENCE_PASSWORD
    assert "PLANTED-SECRET" in pr_evidence.EVIDENCE_PASSWORD


def test_evidence_ha_token_is_configured_in_the_fake_home(tmp_path):
    home = tmp_path / "home"
    pr_evidence.write_fake_home(
        str(home),
        pr_evidence.FakeInfo(None, 8443, "AA:BB"),
        {
            "module": "home_assistant",
            "fixture_set": "typical",
            "reject_token": False,
            "bad_fingerprint": False,
        },
    )
    secret_file = home / ".config" / "housesitter" / "secrets" / "ha_token"
    assert secret_file.read_text() == pr_evidence.EVIDENCE_HA_TOKEN
    assert "PLANTED-SECRET" in pr_evidence.EVIDENCE_HA_TOKEN
    assert secret_file.stat().st_mode & 0o777 == 0o600
    # The token fits the module's rule: nonempty printable ASCII, no spaces.
    assert pr_evidence.EVIDENCE_HA_TOKEN
    assert all(
        0x21 <= ord(char) <= 0x7E for char in pr_evidence.EVIDENCE_HA_TOKEN
    )
    config = json.loads(
        (home / ".config" / "housesitter" / "config.json").read_text()
    )
    assert set(config["modules"]) == {"home_assistant"}
    ha = config["modules"]["home_assistant"]
    assert ha["base_url"] == "https://127.0.0.1:8443"
    assert ha["token_secret"] == "ha_token"
    assert ha["tls"] == {"fingerprint_sha256": "AA:BB"}
    # A wrong pin flips the same way as the UniFi home.
    home_bad = tmp_path / "home-bad"
    pr_evidence.write_fake_home(
        str(home_bad),
        pr_evidence.FakeInfo(None, 8443, "AA:BB"),
        {
            "module": "home_assistant",
            "fixture_set": "typical",
            "reject_token": False,
            "bad_fingerprint": True,
        },
    )
    bad_config = json.loads(
        (home_bad / ".config" / "housesitter" / "config.json").read_text()
    )
    bad_pin = bad_config["modules"]["home_assistant"]["tls"]["fingerprint_sha256"]
    assert bad_pin != "AA:BB"
    assert len(bad_pin) == len("AA:BB")


@pytest.mark.parametrize("scenario", REPO_FAKES, ids=[s["id"] for s in REPO_FAKES])
def test_evidence_password_never_leaks(scenario):
    require_test_tool(openssl is not None, "openssl is not installed")
    volatile = REPO_VOLATILE
    try:
        result = pr_evidence.run_scenario(ROOT, scenario, volatile=volatile)
    except pr_evidence._SkipScenario as exc:
        require_test_tool(False, str(exc))
        return
    assert not result.get("skipped"), (scenario["id"], result)
    for planted in (pr_evidence.EVIDENCE_PASSWORD, pr_evidence.EVIDENCE_HA_TOKEN):
        assert planted not in result["stdout"], scenario["id"]
        assert planted not in result["stderr"], scenario["id"]
        text = pr_evidence.render(result, volatile)
        assert planted not in text, scenario["id"]
    # The same strings must be absent from the structured results too.
    doc = pr_evidence._results_from_runs(
        [scenario], volatile, [scenario], True, [(scenario, result, result)], None
    )
    dumped = json.dumps(doc)
    assert pr_evidence.EVIDENCE_PASSWORD not in dumped
    assert pr_evidence.EVIDENCE_HA_TOKEN not in dumped
    assert "PLANTED-SECRET" not in dumped


def test_skipped_scenario_is_reported_not_dropped(tmp_path, monkeypatch):
    require_test_tool(openssl is not None, "openssl is not installed")
    # CI sets HOUSESITTER_REQUIRE_TEST_TOOLS=1, which turns skips into
    # failures; this test pins the skip mode without it.
    monkeypatch.delenv("HOUSESITTER_REQUIRE_TEST_TOOLS", raising=False)
    scenarios, volatile_keys = pr_evidence.load_scenarios(ROOT)
    typical = next(
        scenario for scenario in scenarios if scenario["id"] == "unifi-wifi-snapshot-typical"
    )
    base = make_tree(tmp_path, "base", "1.0.0", [typical])
    head = make_tree(tmp_path, "head", "1.0.0", [typical])

    real_popen = pr_evidence.subprocess.Popen

    def _boom(*args, **kwargs):
        argv = args[0] if args else kwargs.get("args", [])
        if any("fake_unifi.py" in str(part) for part in argv):
            raise OSError("the network is unavailable")
        return real_popen(*args, **kwargs)

    monkeypatch.setattr(pr_evidence.subprocess, "Popen", _boom)
    direct = pr_evidence.run_scenario(ROOT, typical, volatile=set(volatile_keys))
    assert direct.get("skipped")
    assert "the fake controller could not start" in direct["skipped"]
    results = pr_evidence.build_results(base, head)
    (entry,) = results["scenarios"]
    assert entry["exit_before"] == 1
    assert entry["exit_after"] == 1
    # The side labels differ, so the reason renders instead of vanishing
    # into an "unchanged" row.
    assert entry["changed"] is True
    assert "(skipped on base: the fake controller could not start" in entry["before"]
    assert "(skipped on head: the fake controller could not start" in entry["after"]


def _boom_fake_popen(monkeypatch):
    """A Popen that fails only the fake controller's own boot."""
    real_popen = pr_evidence.subprocess.Popen

    def _boom(*args, **kwargs):
        argv = args[0] if args else kwargs.get("args", [])
        if any("fake_unifi.py" in str(part) for part in argv):
            raise OSError("the network is unavailable")
        return real_popen(*args, **kwargs)

    monkeypatch.setattr(pr_evidence.subprocess, "Popen", _boom)


def _typical_fake_scenario():
    scenarios, _ = pr_evidence.load_scenarios(ROOT)
    return next(s for s in scenarios if s["id"] == "unifi-wifi-snapshot-typical")


def test_fake_start_failure_fails_the_run_when_tools_required(
    tmp_path, monkeypatch, capsys
):
    require_test_tool(openssl is not None, "openssl is not installed")
    monkeypatch.setenv("HOUSESITTER_REQUIRE_TEST_TOOLS", "1")
    typical = _typical_fake_scenario()
    base = make_tree(tmp_path, "base", "1.0.0", [typical])
    head = make_tree(tmp_path, "head", "1.0.0", [typical])
    _boom_fake_popen(monkeypatch)
    with pytest.raises(pr_evidence.FakeError, match="fake controller could not start"):
        pr_evidence.build_results(base, head)
    rc = pr_evidence.main(
        [
            "--base-tree", str(base),
            "--head-tree", str(head),
            "--out", str(tmp_path / "evidence.md"),
            "--results-out", str(tmp_path / "results.json"),
            "--base-sha", "a" * 40,
            "--head-sha", "b" * 40,
        ]
    )
    assert rc == 2
    err = capsys.readouterr().err
    assert "Traceback" not in err
    assert "fake controller could not start" in err


def test_fake_start_failure_skips_visibly_without_the_variable(tmp_path, monkeypatch):
    require_test_tool(openssl is not None, "openssl is not installed")
    monkeypatch.delenv("HOUSESITTER_REQUIRE_TEST_TOOLS", raising=False)
    typical = _typical_fake_scenario()
    base = make_tree(tmp_path, "base", "1.0.0", [typical])
    head = make_tree(tmp_path, "head", "1.0.0", [typical])
    _boom_fake_popen(monkeypatch)
    out = tmp_path / "evidence.md"
    rc = pr_evidence.main(
        [
            "--base-tree", str(base),
            "--head-tree", str(head),
            "--out", str(out),
            "--results-out", str(tmp_path / "results.json"),
            "--base-sha", "a" * 40,
            "--head-sha", "b" * 40,
        ]
    )
    assert rc == 0
    assert "(skipped on head: the fake controller could not start" in out.read_text()


def test_cert_mint_failure_fails_only_when_tools_required(monkeypatch):
    typical = _typical_fake_scenario()

    def _mint_boom(directory):
        raise pr_evidence._SkipScenario("openssl could not mint an evidence cert: boom")

    monkeypatch.setattr(pr_evidence, "make_cert", _mint_boom)
    monkeypatch.setenv("HOUSESITTER_REQUIRE_TEST_TOOLS", "1")
    with pytest.raises(pr_evidence.FakeError, match="could not mint"):
        pr_evidence.run_scenario(ROOT, typical, volatile=set())
    monkeypatch.delenv("HOUSESITTER_REQUIRE_TEST_TOOLS")
    result = pr_evidence.run_scenario(ROOT, typical, volatile=set())
    assert result.get("skipped") and "could not mint" in result["skipped"]


def test_unwritable_evidence_home_fails_only_when_tools_required(monkeypatch):
    typical = _typical_fake_scenario()

    def _write_boom(home, fake, spec):
        raise OSError("disk is full")

    monkeypatch.setattr(pr_evidence, "write_fake_home", _write_boom)
    fake = pr_evidence.FakeInfo(None, 8443, "AA")
    monkeypatch.setenv("HOUSESITTER_REQUIRE_TEST_TOOLS", "1")
    with pytest.raises(pr_evidence.FakeError, match="could not write the evidence home"):
        pr_evidence.run_scenario(ROOT, typical, fake, set())
    monkeypatch.delenv("HOUSESITTER_REQUIRE_TEST_TOOLS")
    result = pr_evidence.run_scenario(ROOT, typical, fake, set())
    assert "could not write the evidence home" in result.get("skipped", "")


def _copy_repo_tree(tmp_path, name):
    """A full working copy of the repo checkout (code, scripts, fixtures)."""
    tree = tmp_path / name
    shutil.copytree(
        ROOT,
        tree,
        ignore=shutil.ignore_patterns(
            ".git", ".venv", "__pycache__", ".pytest_cache", ".hypothesis"
        ),
    )
    return tree


def test_normalise_change_shows_in_snapshot_evidence(tmp_path):
    require_test_tool(openssl is not None, "openssl is not installed")
    scenarios, volatile_keys = pr_evidence.load_scenarios(ROOT)
    wanted = {"invoke-unifi-wifi-snapshot", "unifi-wifi-snapshot-typical"}
    subset = [scenario for scenario in scenarios if scenario["id"] in wanted]
    assert len(subset) == 2
    base = _copy_repo_tree(tmp_path, "base")
    head = _copy_repo_tree(tmp_path, "head")
    pruned = {"volatile_keys": volatile_keys, "scenarios": subset}
    for tree in (base, head):
        (tree / "tests" / "evidence" / "scenarios.json").write_text(json.dumps(pruned))
    normalise = head / "src" / "housesitter" / "modules" / "unifi_wifi" / "normalise.py"
    text = normalise.read_text()
    old = '"tx_rate_mbps": tx_rate / 1000'
    assert old in text
    normalise.write_text(text.replace(old, '"tx_rate_mbps": tx_rate / 100'))
    results = pr_evidence.build_results(base, head)
    by_id = {entry["id"]: entry for entry in results["scenarios"]}
    assert by_id["unifi-wifi-snapshot-typical"]["changed"] is True
    rebuilt = pr_evidence.render_text_from_results(results, "c" * 40)
    assert "### `unifi-wifi-snapshot-typical`" in rebuilt
    assert "tx_rate_mbps" in rebuilt
    # The old no-config scenario cannot show the change: it only ever
    # proves config_invalid. This is what the evidence showed before.
    assert by_id["invoke-unifi-wifi-snapshot"]["changed"] is False


def test_shared_head_fake_serves_both_sides(tmp_path, monkeypatch):
    # The base tree's own fake is unusable and its fixtures differ, while
    # HEAD's are normal: both sides must still succeed with identical HEAD
    # fixture data, from exactly one fake boot for the scenario.
    require_test_tool(openssl is not None, "openssl is not installed")
    scenarios, volatile_keys = pr_evidence.load_scenarios(ROOT)
    typical = next(
        scenario for scenario in scenarios if scenario["id"] == "unifi-wifi-snapshot-typical"
    )
    pruned = {"volatile_keys": volatile_keys, "scenarios": [typical]}
    base = _copy_repo_tree(tmp_path, "base")
    head = _copy_repo_tree(tmp_path, "head")
    for tree in (base, head):
        (tree / "tests" / "evidence" / "scenarios.json").write_text(json.dumps(pruned))
    (base / "scripts" / "fake_unifi.py").write_text(
        "#!/usr/bin/env python3\nimport sys\nsys.exit('base fake is broken')\n"
    )
    sta = base / "tests" / "fixtures" / "unifi_wifi" / "unifi_os_sta.json"
    doc = json.loads(sta.read_text())
    doc["data"][0]["name"] = "BASE-MUTANT-CLIENT"
    sta.write_text(json.dumps(doc))
    boots = []
    real_popen = pr_evidence.subprocess.Popen

    def counting(*args, **kwargs):
        argv = args[0] if args else kwargs.get("args", [])
        if any("fake_unifi.py" in str(part) for part in argv):
            boots.append(argv)
        return real_popen(*args, **kwargs)

    monkeypatch.setattr(pr_evidence.subprocess, "Popen", counting)
    results = pr_evidence.build_results(base, head)
    assert len(boots) == 1, boots
    (entry,) = results["scenarios"]
    assert entry["id"] == "unifi-wifi-snapshot-typical"
    assert entry["changed"] is False
    assert "Kitchen Speaker" in entry["before"]
    assert "Kitchen Speaker" in entry["after"]
    dumped = json.dumps(results)
    assert "BASE-MUTANT" not in dumped
    assert "skipped" not in dumped


def test_stepped_scenario_reports_sdk_size_and_every_step(tmp_path):
    # The size column is "envelope size as the SDK measures it": for a
    # stepped scenario it must be the largest single call's raw stdout,
    # never the size of the multi-step rendering. The command column must
    # name every step that ran, in order.
    require_test_tool(openssl is not None, "openssl is not installed")
    scenarios, volatile_keys = pr_evidence.load_scenarios(ROOT)
    stepped = next(
        scenario for scenario in scenarios if scenario["id"] == "invoke-unifi-wifi-get"
    )
    volatile = set(volatile_keys)
    spec = pr_evidence.validate_fake_spec(stepped["fake"], stepped["id"])
    raw_sizes = []
    real_run_one_step = pr_evidence._run_one_step

    def recording(*args, **kwargs):
        result = real_run_one_step(*args, **kwargs)
        raw_sizes.append(len(json.dumps(result["stdout"])) - 2)
        return result

    certdir = tempfile.mkdtemp(prefix="hs-evidence-test-cert-", dir=str(tmp_path))
    try:
        cert_paths = pr_evidence.make_cert(certdir)
        with pr_evidence.run_fake(ROOT, spec, *cert_paths) as fake:
            pr_evidence._run_one_step = recording
            try:
                result = pr_evidence.run_scenario(ROOT, stepped, fake, volatile)
            finally:
                pr_evidence._run_one_step = real_run_one_step
    except pr_evidence._SkipScenario as exc:
        require_test_tool(False, str(exc))
        return
    assert len(raw_sizes) == 2
    assert result["sdk_size"] == max(raw_sizes)
    assert result["sdk_size"] < len(json.dumps(result["stdout"])) - 2
    doc = pr_evidence._results_from_runs(
        [stepped], volatile, [stepped], True, [(stepped, result, result)], None
    )
    (entry,) = doc["scenarios"]
    assert entry["size_after"] == max(raw_sizes)
    expected = []
    for index, step in enumerate(stepped["steps"]):
        if index:
            expected.append("&&")
        expected.extend(["housesitter", *step["argv"]])
    assert entry["command"] == expected


def test_fake_spec_admin_role_is_a_validated_bool():
    spec = pr_evidence.validate_fake_spec({"admin_role": True}, "probe")
    assert spec["admin_role"] is True
    assert pr_evidence.validate_fake_spec({}, "probe")["admin_role"] is False
    with pytest.raises(ValueError):
        pr_evidence.validate_fake_spec({"admin_role": "yes"}, "probe")


def test_fake_spec_module_defaults_to_unifi_wifi():
    assert pr_evidence.validate_fake_spec({}, "probe")["module"] == "unifi_wifi"
    assert (
        pr_evidence.validate_fake_spec({"module": "unifi_wifi"}, "probe")["module"]
        == "unifi_wifi"
    )
    spec = pr_evidence.validate_fake_spec({"module": "home_assistant"}, "probe")
    assert spec["module"] == "home_assistant"
    assert spec["fixture_set"] == "typical"
    assert spec["reject_token"] is False


@pytest.mark.parametrize(
    "module",
    [
        "unifi",
        "ha",
        "",
        "UNIFI_WIFI",
        "home-assistant",
        None,
        0,
        42,
        True,
        ["home_assistant"],
        {"module": "x"},
    ],
)
def test_fake_spec_rejects_unknown_module_values(module):
    with pytest.raises(ValueError, match="'module'"):
        pr_evidence.validate_fake_spec({"module": module}, "probe")


def test_fake_spec_rejects_unknown_keys():
    with pytest.raises(ValueError, match="unknown 'fake' keys"):
        pr_evidence.validate_fake_spec(
            {"module": "home_assistant", "bogus": True}, "probe"
        )


def test_fake_spec_reject_token_is_a_validated_bool():
    spec = pr_evidence.validate_fake_spec(
        {"module": "home_assistant", "reject_token": True}, "probe"
    )
    assert spec["reject_token"] is True
    with pytest.raises(ValueError, match="'reject_token'"):
        pr_evidence.validate_fake_spec(
            {"module": "home_assistant", "reject_token": "yes"}, "probe"
        )


def test_fake_spec_rejects_reject_login_for_home_assistant():
    with pytest.raises(ValueError, match="only for 'unifi_wifi'"):
        pr_evidence.validate_fake_spec(
            {"module": "home_assistant", "reject_login": True}, "probe"
        )
    # Explicit false is harmless and stays allowed.
    spec = pr_evidence.validate_fake_spec(
        {"module": "home_assistant", "reject_login": False}, "probe"
    )
    assert spec["reject_login"] is False


def test_fake_spec_allows_admin_role_for_home_assistant():
    spec = pr_evidence.validate_fake_spec(
        {"module": "home_assistant", "admin_role": True}, "probe"
    )
    assert spec["admin_role"] is True
    assert spec["module"] == "home_assistant"


def test_fake_spec_rejects_reject_token_for_unifi_wifi():
    with pytest.raises(ValueError, match="only for 'home_assistant'"):
        pr_evidence.validate_fake_spec({"reject_token": True}, "probe")
    with pytest.raises(ValueError, match="only for 'home_assistant'"):
        pr_evidence.validate_fake_spec(
            {"module": "unifi_wifi", "reject_token": True}, "probe"
        )
    spec = pr_evidence.validate_fake_spec({"reject_token": False}, "probe")
    assert spec["reject_token"] is False


@contextmanager
def _evidence_fake(tmp_path, name, spec):
    """Boot the evidence fake for a validated spec; yields its FakeInfo."""
    require_test_tool(openssl is not None, "openssl is not installed")
    validated = pr_evidence.validate_fake_spec(spec, name)
    certdir = tempfile.mkdtemp(prefix="hs-evidence-test-cert-", dir=str(tmp_path))
    cert_paths = pr_evidence.make_cert(certdir)
    with pr_evidence.run_fake(ROOT, validated, *cert_paths) as fake:
        yield fake


def _fake_request(port, method, path, headers=None):
    """One raw request against the fake over unverified TLS."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    conn = http.client.HTTPSConnection(
        "127.0.0.1", port, context=context, timeout=10
    )
    conn.request(method, path, headers=headers or {})
    response = conn.getresponse()
    body = json.loads(response.read().decode())
    status = response.status
    conn.close()
    return status, body


def _ha_fixture(name):
    return json.loads(
        (ROOT / "tests" / "fixtures" / "home_assistant" / name).read_text()
    )


def test_fake_home_assistant_serves_config_states_and_history(tmp_path):
    served = _evidence_fake(
        tmp_path, "served", {"module": "home_assistant", "fixture_set": "typical"}
    )
    with served as fake:
        history_path = (
            "/api/history/period/2026-12-01T00:00:00Z"
            "?filter_entity_id=sensor.demo_room_temperature"
            "&end_time=2026-12-01T01:00:00Z&minimal_response&no_attributes"
        )
        for path, fixture in (
            ("/api/config", "typical_config.json"),
            ("/api/states", "typical_states.json"),
            (history_path, "typical_history.json"),
            # The query is accepted but ignored: every window serves the fixture.
            ("/api/history/period/2026-11-01T00:00:00Z", "typical_history.json"),
        ):
            status, body = _fake_request(
                fake.port, "GET", path,
                headers={"Authorization": "Bearer anything"},
            )
            assert status == 200, path
            assert body == _ha_fixture(fixture), path


@pytest.mark.parametrize(
    "fixture_set,states,history",
    [("typical", 12, 2), ("empty", 0, 0), ("large", 2401, 2)],
)
def test_fake_home_assistant_fixture_sets(tmp_path, fixture_set, states, history):
    spec = {"module": "home_assistant", "fixture_set": fixture_set}
    with _evidence_fake(tmp_path, fixture_set, spec) as fake:
        headers = {"Authorization": "Bearer anything"}
        status, config = _fake_request(fake.port, "GET", "/api/config",
                                       headers=headers)
        assert status == 200
        assert config["version"] == "2026.1.0"
        status, states_body = _fake_request(fake.port, "GET", "/api/states",
                                            headers=headers)
        assert status == 200
        assert len(states_body) == states
        status, history_body = _fake_request(
            fake.port, "GET", "/api/history/period/2026-12-01T00:00:00Z",
            headers=headers,
        )
        assert status == 200
        assert len(history_body) == history


def test_fake_home_assistant_refuses_anything_else(tmp_path):
    spec = {"module": "home_assistant", "fixture_set": "typical"}
    with _evidence_fake(tmp_path, "refused", spec) as fake:
        headers = {"Authorization": "Bearer anything"}
        cases = [
            ("GET", "/"),
            ("GET", "/api"),
            ("GET", "/api/"),
            ("GET", "/api/config?x=1"),
            ("GET", "/api/states/"),
            ("GET", "/api/states?x=1"),
            ("GET", "/api/history"),
            ("GET", "/api/history/period/"),
            ("GET", "/api/history/period/a/b"),
            ("GET", "/proxy/network/api/s/default/stat/device"),
            ("GET", "/proxy/network/api/s/default/self"),
            ("POST", "/api/auth/login"),
            ("POST", "/api/auth/logout"),
            ("POST", "/api/states"),
            ("PUT", "/api/states"),
            ("DELETE", "/api/config"),
            ("PATCH", "/api/config"),
        ]
        for method, path in cases:
            status, _ = _fake_request(fake.port, method, path, headers=headers)
            expected = 405 if method in ("PUT", "DELETE", "PATCH") else 404
            assert status == expected, (method, path)


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": ""},
        {"Authorization": "Bearer"},
        {"Authorization": "Bearer "},
        {"Authorization": "Bearer    "},
        {"Authorization": "Basic abc"},
    ],
)
def test_fake_home_assistant_answers_401_without_a_bearer_token(
    tmp_path, headers
):
    spec = {"module": "home_assistant", "fixture_set": "typical"}
    with _evidence_fake(tmp_path, "unauthorized", spec) as fake:
        for path in (
            "/api/config",
            "/api/states",
            "/api/history/period/2026-12-01T00:00:00Z",
        ):
            status, _ = _fake_request(fake.port, "GET", path, headers=headers)
            assert status == 401, (path, headers)
        # Unknown paths stay 404: refusal precedes the auth check.
        status, _ = _fake_request(fake.port, "GET", "/nope", headers=headers)
        assert status == 404


def test_fake_home_assistant_reject_token_401s_every_read(tmp_path):
    spec = {
        "module": "home_assistant",
        "fixture_set": "typical",
        "reject_token": True,
    }
    with _evidence_fake(tmp_path, "reject", spec) as fake:
        headers = {"Authorization": "Bearer good"}
        for path in (
            "/api/config",
            "/api/states",
            "/api/history/period/2026-12-01T00:00:00Z",
        ):
            status, _ = _fake_request(fake.port, "GET", path, headers=headers)
            assert status == 401, path
        status, _ = _fake_request(fake.port, "GET", "/nope", headers=headers)
        assert status == 404


def test_fake_unifi_paths_are_unchanged(tmp_path):
    """The default fake refuses the HA reads and serves its own routes."""
    with _evidence_fake(tmp_path, "unifi", {"fixture_set": "typical"}) as fake:
        headers = {"Authorization": "Bearer x"}
        for path in (
            "/api/config",
            "/api/states",
            "/api/history/period/2026-12-01T00:00:00Z",
        ):
            status, _ = _fake_request(fake.port, "GET", path, headers=headers)
            assert status == 404, path
        status, sysinfo = _fake_request(
            fake.port, "GET", "/proxy/network/api/s/default/stat/sysinfo"
        )
        assert status == 200
        assert sysinfo["data"][0]["version"] == "9.0.114"
        assert _fake_request(fake.port, "GET", "/")[0] == 200


def test_doctor_check_scenarios_blank_run_specific_tls_values():
    scenarios, volatile = pr_evidence.load_scenarios(ROOT)
    ids = {item["id"] for item in scenarios}
    assert {"unifi-wifi-doctor-check", "unifi-wifi-doctor-check-admin"} <= ids
    envelope = {"data": {"modules": [{"tls": [
        {"port": 54321, "fingerprint_sha256": "AB:CD", "pinned": True}
    ]}]}}
    blanked = pr_evidence.blank_volatile(envelope, set(volatile))
    (finding,) = blanked["data"]["modules"][0]["tls"]
    assert finding == {
        "port": pr_evidence.VOLATILE,
        "fingerprint_sha256": pr_evidence.VOLATILE,
        "pinned": True,
    }


# Compact evidence: split long lines in diffs, drop copies before sections ----
#
# A SKILL.md travels as one JSON string, so a one-word edit used to diff as
# one 30 KB line. Diffs now also break after each \n escape. When the
# report is too long, the full before/after copies go first (largest
# section first), and whole sections are dropped only after every copy is
# gone.


def _scenario(ident, before, after, title=""):
    return {
        "id": ident,
        "title": title,
        "command": ["housesitter", ident],
        "exit_before": 0,
        "exit_after": 0,
        "expected_exit": 0,
        "size_before": len(before),
        "size_after": len(after),
        "changed": True,
        "new_in_pr": False,
        "before": before,
        "after": after,
    }


def _diff_block(section):
    """The diff fence's lines (without the fence lines)."""
    lines = section.splitlines()
    start = next(
        i for i, line in enumerate(lines) if line.startswith("```") and line.endswith("diff")
    )
    end = next(i for i in range(start + 1, len(lines)) if lines[i].startswith("```"))
    return lines[start + 1:end]


def test_diff_pieces_break_after_each_newline_escape():
    # Worked by hand: two escapes mid-line give three pieces; the first two
    # end at an added break. "\\n" is an escaped backslash then a plain
    # "n", so it is not a newline escape; "\\\n" is one.
    assert pr_evidence.diff_pieces('"a\\nb\\nc"\n') == [
        ('"a\\n', True), ("b\\n", True), ('c"\n', False)
    ]
    assert pr_evidence.diff_pieces('"a\\\\nb"\n') == [('"a\\\\nb"\n', False)]
    assert pr_evidence.diff_pieces('"a\\\\\\nb"\n') == [('"a\\\\\\n', True), ('b"\n', False)]
    # An escape that already ends the line (before \n, \r\n, or the end)
    # adds no break.
    assert pr_evidence.diff_pieces('"a\\n\n') == [('"a\\n\n', False)]
    assert pr_evidence.diff_pieces('"a\\n\r\n') == [('"a\\n\r\n', False)]
    assert pr_evidence.diff_pieces('"a\\n') == [('"a\\n', False)]
    # Text without escapes keeps its lines exactly, final line too; only
    # \n breaks a line.
    assert pr_evidence.diff_pieces("x\ny") == [("x\n", False), ("y", False)]
    assert pr_evidence.diff_pieces("x\ry\x0cz\n") == [("x\ry\x0cz\n", False)]
    assert pr_evidence.diff_pieces("") == []


def test_diff_pieces_join_back_to_the_text():
    for text in ['{"s": "one\\ntwo\\nthree"}\n', 'a\\n\\n\\nb\n', 'x\\\\n\\ny', "plain\n"]:
        assert "".join(piece for piece, _ in pr_evidence.diff_pieces(text)) == text


def _changed(diff):
    return [
        line for line in diff.splitlines() if line[:1] in "+-" and line[:3] not in ("+++", "---")
    ]


def test_a_real_break_after_an_escape_still_shows_in_the_diff():
    # Regression (gate 2 blocker): the after side adds a real line break
    # right after an escape where the split had added one on the before
    # side. Both used to become the same two diff lines: an empty diff.
    diff, split = pr_evidence.unified_diff_text("a\\nb\n", "a\\n\nb\n")
    assert split
    # "b" is unchanged; the "a\\n" line ends at an added break before and
    # at a real one after, which is marked, so the direction shows too.
    assert _changed(diff) == ["-a\\n", "+a\\n ⏎"]
    reverse, _ = pr_evidence.unified_diff_text("a\\n\nb\n", "a\\nb\n")
    assert _changed(reverse) == ["-a\\n ⏎", "+a\\n"]
    (section,) = pr_evidence.text_parts_from_results(
        _results_doc(scenarios=[_scenario("s", "a\\nb\n", "a\\n\nb\n")]), "c" * 40
    )[1]
    assert _changed("\n".join(_diff_block(section.compact))) == ["-a\\n", "+a\\n ⏎"]


def test_a_missing_final_line_break_is_marked():
    # Regression (gate 2): "old" -> "new" with no final break used to join
    # into one "-old+new" line.
    diff, _ = pr_evidence.unified_diff_text("old", "new")
    assert diff.splitlines()[3:] == [
        "-old", "\\ No newline at end of file", "+new", "\\ No newline at end of file"
    ]
    diff, _ = pr_evidence.unified_diff_text("same\n", "same")
    assert _changed(diff) == ["-same", "+same"]
    assert diff.count("\\ No newline at end of file") == 1


def test_plain_text_diffs_exactly_as_difflib_does():
    before = "".join(f"line {i}\n" for i in range(40))
    after = before.replace("line 3\n", "line three\n").replace("line 30\n", "")
    after += "added\n"
    expected = "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile="before",
            tofile="after",
        )
    )
    assert pr_evidence.unified_diff_text(before, after) == (expected, False)
    assert pr_evidence.unified_diff_text(before, before) == ("", False)


def test_real_breaks_are_marked_only_in_split_diffs():
    # No split anywhere: a line ending in an escape is shown as it is.
    diff, split = pr_evidence.unified_diff_text('"x\\n\n', '"y\\n\n')
    assert not split and _changed(diff) == ['-"x\\n', '+"y\\n']
    # An escaped backslash then "n" is not an escape: never marked.
    diff, split = pr_evidence.unified_diff_text("a\\nb\nc\\\\n\n", "a\\nB\nc\\\\n\n")
    assert split and " ⏎" not in diff
    # CRLF keeps its ending after the mark.
    diff, _ = pr_evidence.unified_diff_text("a\\nb\r\n", "a\\n\r\nb\r\n")
    assert "+a\\n ⏎\r\n" in diff


def test_the_matcher_never_gets_more_than_the_cap(monkeypatch):
    monkeypatch.setattr(pr_evidence, "MAX_DIFF_PIECES", 4)

    def refuse(*args, **kwargs):
        raise AssertionError("matcher called above the cap")

    monkeypatch.setattr(pr_evidence.difflib, "SequenceMatcher", refuse)
    before = "".join(f"line {i}\n" for i in range(5))
    after = before.replace("line 0", "LINE 0")
    diff, split = pr_evidence.unified_diff_text(before, after)
    assert not split
    lines = diff.splitlines()
    assert lines[:3] == ["--- before", "+++ after", "@@ -1,5 +1,5 @@"]
    assert lines[3:] == [f"-line {i}" for i in range(5)] + ["+LINE 0"] + [
        f"+line {i}" for i in range(1, 5)
    ]
    # One side empty: a zero-length range, as difflib writes it.
    diff, _ = pr_evidence.unified_diff_text("", before)
    assert diff.splitlines()[2] == "@@ -0,0 +1,5 @@"
    # Same text: no diff at all, however long.
    assert pr_evidence.unified_diff_text(before, before) == ("", False)


def test_diff_pieces_stop_at_the_limit():
    assert pr_evidence.diff_pieces('"a\\nb\\nc"\n', 2) is None
    assert pr_evidence.diff_pieces('"a\\nb\\nc"\n', 3) == [
        ('"a\\n', True), ("b\\n", True), ('c"\n', False)
    ]
    assert pr_evidence.diff_pieces("x\ny\nz\n", 2) is None


def test_too_many_pieces_fall_back_to_whole_lines(monkeypatch):
    monkeypatch.setattr(pr_evidence, "MAX_DIFF_PIECES", 4)
    before = '"a\\nb\\nc\\nd\\ne"\n'
    after = before.replace("c", "C")
    diff, split = pr_evidence.unified_diff_text(before, after)
    assert not split
    assert _changed(diff) == ['-"a\\nb\\nc\\nd\\ne"', '+"a\\nb\\nC\\nd\\ne"']
    # At the cap itself, the split still happens.
    monkeypatch.setattr(pr_evidence, "MAX_DIFF_PIECES", 5)
    diff, split = pr_evidence.unified_diff_text(before, after)
    assert split and _changed(diff) == ["-c\\n", "+C\\n"]


def test_long_one_line_text_diffs_line_by_line():
    skill_before = "# Skill\\n\\nIntro line.\\n\\nOld rule.\\n\\nOutro.\\n"
    skill_after = skill_before.replace("Old rule.", "New rule.")
    before = '{"skill": "' + skill_before + '"}\n'
    after = '{"skill": "' + skill_after + '"}\n'
    top, sections = pr_evidence.text_parts_from_results(
        _results_doc(scenarios=[_scenario("describe", before, after)]), "c" * 40
    )
    (section,) = sections
    assert pr_evidence.SPLIT_NOTE in section
    assert _changed("\n".join(_diff_block(section))) == ["-Old rule.\\n", "+New rule.\\n"]
    # The copies still show the original one-line text.
    assert before in section and after in section


def test_text_without_escapes_has_no_split_note():
    top, sections = pr_evidence.text_parts_from_results(_results_doc(), "c" * 40)
    (section,) = sections
    assert pr_evidence.SPLIT_NOTE not in section
    assert pr_evidence.SPLIT_NOTE not in section.compact


def test_compact_section_is_the_full_section_without_its_copies():
    top, sections = pr_evidence.text_parts_from_results(_results_doc(), "c" * 40)
    (section,) = sections
    lead, sep, copies = section.partition("\n<details><summary>Full before</summary>")
    assert sep and "<summary>Full after</summary>" in copies
    assert section.compact == lead + "\n" + pr_evidence.COPIES_OMITTED_NOTE + "\n"
    # PR-supplied text stays inside fences in the compact form too.
    assert FORGED not in _strip_fences(top + section.compact)


def _sized_doc(sizes):
    """One changed scenario per size; each diff and copy grows with it."""
    return _results_doc(
        scenarios=[
            dict(_scenario(f"s{i}", "old\n", "x" * size + "\n"), new_in_pr=True)
            for i, size in enumerate(sizes)
        ]
    )


def test_copies_go_largest_first_before_any_section_is_dropped(monkeypatch):
    top, sections = pr_evidence.text_parts_from_results(_sized_doc([1000, 3000, 2000]), "c" * 40)
    full = pr_evidence.assemble_text(top, sections, 3)
    largest_compact = [sections[0], sections[1].compact, sections[2]]
    two_compact = [sections[0], sections[1].compact, sections[2].compact]
    # Budget: fits once the largest section's copies are gone, not before.
    budget = pr_evidence.report_len(pr_evidence.assemble_text(top, largest_compact, 3))
    assert pr_evidence.report_len(full) > budget
    monkeypatch.setattr(pr_evidence, "MAX_REPORT_BYTES", budget)
    body = pr_evidence.fit_text_sections(top, sections)
    assert body == pr_evidence.assemble_text(top, largest_compact, 3)
    assert body.count(pr_evidence.COPIES_OMITTED_NOTE) == 1
    assert "**Omitted to fit the report budget:**" not in body
    # One byte less: the next largest (s2) loses its copies too.
    monkeypatch.setattr(pr_evidence, "MAX_REPORT_BYTES", budget - 1)
    body = pr_evidence.fit_text_sections(top, sections)
    assert body == pr_evidence.assemble_text(top, two_compact, 3)


def test_sections_drop_only_after_every_copy_is_gone(monkeypatch):
    top, sections = pr_evidence.text_parts_from_results(_sized_doc([1000, 3000, 2000]), "c" * 40)
    compact = [section.compact for section in sections]
    all_compact = pr_evidence.report_len(pr_evidence.assemble_text(top, compact, 3))
    monkeypatch.setattr(pr_evidence, "MAX_REPORT_BYTES", all_compact)
    body = pr_evidence.fit_text_sections(top, sections)
    assert body == pr_evidence.assemble_text(top, compact, 3)
    assert "**Omitted to fit the report budget:**" not in body
    monkeypatch.setattr(pr_evidence, "MAX_REPORT_BYTES", all_compact - 1)
    body = pr_evidence.fit_text_sections(top, sections)
    assert body == pr_evidence.assemble_text(top, compact, 2)
    assert "**Omitted to fit the report budget:** `s2`" in body
    assert pr_evidence.report_len(body) <= all_compact - 1


def test_omission_notice_names_ids_not_titles(monkeypatch):
    doc = _results_doc(
        scenarios=[
            dict(
                _scenario(f"s{i}", f"old {i}\n", f"new {i}\n"),
                title=f"Title number {i} with words",
                new_in_pr=True,
            )
            for i in range(30)
        ]
    )
    top, sections = pr_evidence.text_parts_from_results(doc, "c" * 40)
    compact = [s.compact for s in sections]
    budget = pr_evidence.report_len(pr_evidence.assemble_text(top, compact, 3))
    monkeypatch.setattr(pr_evidence, "MAX_REPORT_BYTES", budget)
    body = pr_evidence.render_text_from_results(doc, "c" * 40)
    (notice,) = [line for line in body.splitlines() if "Omitted to fit" in line]
    assert "`s3`" in notice  # the first dropped section's id
    assert "Title number" not in notice


def test_million_char_title_in_a_dropped_section_still_fits():
    doc = _results_doc(
        scenarios=[dict(_scenario("big", "old\n", "new\n"), title="T" * 1_000_100)]
    )
    body = pr_evidence.render_text_from_results(doc, "c" * 40)
    assert pr_evidence.report_len(body) <= pr_evidence.MAX_REPORT_BYTES
    assert "**Omitted to fit the report budget:** `big`" in body


# The CLI end to end ------------------------------------------------------
#
# main() on two small trees: the report names both SHAs and shows the
# diff, and results.json carries the full texts under the frozen schema.


def test_main_builds_report_and_results_on_two_small_trees(tmp_path):
    base = make_tree(tmp_path, "base", "1.0.0", VERSION)
    head = make_tree(tmp_path, "head", "1.1.0", VERSION)
    out = tmp_path / "evidence.md"
    results_out = tmp_path / "results.json"
    base_sha, head_sha = "a" * 40, "b" * 40
    rc = pr_evidence.main(
        [
            "--base-tree", str(base),
            "--head-tree", str(head),
            "--out", str(out),
            "--results-out", str(results_out),
            "--base-sha", base_sha,
            "--head-sha", head_sha,
        ]
    )
    assert rc == 0
    body = out.read_text()
    assert body.startswith("## Before / after evidence")
    assert f"base `{base_sha}`" in body
    assert f"head `{head_sha}`" in body
    assert "produced by this PR's own code in its own CI run" in body
    assert "author-attested, not trusted fact" in body
    assert "| `version` | changed |" in body
    assert "-housesitter 1.0.0" in body
    assert "+housesitter 1.1.0" in body
    results = json.loads(results_out.read_text())
    assert results["version"] == 1
    assert results["metadata"]["head_sha"] == head_sha
    (entry,) = results["scenarios"]
    assert entry["id"] == "version"
    assert entry["changed"] is True
    assert "1.0.0" in entry["before"]
    assert "1.1.0" in entry["after"]


def test_results_json_schema_is_exact():
    # Frozen at version 1 with exactly these keys: the builder must add
    # nothing (not even the base SHA).
    scenario = {"id": "probe", "title": "Probe", "argv": ["--version"]}
    runs = [
        (
            scenario,
            {"exit": 0, "stdout": "old\n", "stderr": "", "sdk_size": 5},
            {"exit": 0, "stdout": "new\n", "stderr": "", "sdk_size": 5},
        )
    ]
    doc = pr_evidence._results_from_runs(
        [scenario], set(), [{"id": "probe"}], True, runs, "c" * 40
    )
    assert set(doc) == {"version", "metadata", "scenarios", "removed"}
    assert doc["version"] == 1
    assert set(doc["metadata"]) == {"generator", "base_has_package", "head_sha"}
    (entry,) = doc["scenarios"]
    assert set(entry) == {
        "id", "title", "command", "exit_before", "exit_after", "expected_exit",
        "size_before", "size_after", "changed", "new_in_pr", "before", "after",
    }
    # Without a head SHA the metadata carries no placeholder key.
    bare = pr_evidence._results_from_runs(
        [scenario], set(), [{"id": "probe"}], True, runs, None
    )
    assert set(bare["metadata"]) == {"generator", "base_has_package"}


@pytest.mark.parametrize(
    "sha", ["abc", "c" * 39, "c" * 41, "C" * 40, "g" * 40, "", "c" * 39 + " "]
)
def test_main_rejects_bad_shas(tmp_path, sha):
    for flag in ("--head-sha", "--base-sha"):
        with pytest.raises(SystemExit) as excinfo:
            pr_evidence.main(
                [
                    "--base-tree", str(tmp_path),
                    "--head-tree", str(tmp_path),
                    "--out", str(tmp_path / "o"),
                    "--results-out", str(tmp_path / "r"),
                    flag, sha,
                ]
            )
        assert excinfo.value.code == 2


def test_report_without_shas_names_no_sha():
    body = pr_evidence.render_text_from_results(_results_doc())
    assert "produced by this PR's own code in its own CI run" in body
    assert "(base" not in body and "(head" not in body
    assert "None" not in body


# Over budget ------------------------------------------------------------
#
# Full copies go first (largest section first), then whole trailing
# sections with a notice pointing at results.json. When even the header
# plus the summary table exceed the budget, main() exits non-zero with a
# clear message and still writes results.json.


def test_fit_raises_when_header_and_table_alone_exceed_budget(monkeypatch):
    top, sections = pr_evidence.text_parts_from_results(_sized_doc([100, 200]), "c" * 40)
    assert pr_evidence.report_len(top) > 100  # the top alone dwarfs this budget
    monkeypatch.setattr(pr_evidence, "MAX_REPORT_BYTES", 100)
    with pytest.raises(pr_evidence.ReportTooLarge, match="report header and summary table"):
        pr_evidence.fit_text_sections(top, sections)


def test_main_writes_results_but_no_report_when_top_exceeds_budget(
    tmp_path, monkeypatch, capsys
):
    base = make_tree(tmp_path, "base", "1.0.0", VERSION)
    head = make_tree(tmp_path, "head", "1.1.0", VERSION)
    out = tmp_path / "evidence.md"
    results_out = tmp_path / "results.json"
    monkeypatch.setattr(pr_evidence, "MAX_REPORT_BYTES", 100)
    rc = pr_evidence.main(
        [
            "--base-tree", str(base),
            "--head-tree", str(head),
            "--out", str(out),
            "--results-out", str(results_out),
            "--base-sha", "a" * 40,
            "--head-sha", "b" * 40,
        ]
    )
    assert rc == 2
    assert not out.exists()
    results = json.loads(results_out.read_text())
    (entry,) = results["scenarios"]
    assert "1.0.0" in entry["before"]
    assert "1.1.0" in entry["after"]
    err = capsys.readouterr().err
    assert "results.json was still written" in err
    assert "budget" in err


def test_many_changed_scenarios_over_budget_keep_diffs_and_point_to_results(monkeypatch):
    doc = _results_doc(
        scenarios=[
            dict(_scenario(f"s{i:03d}", f"old {i}\n", f"new {i}\n"), new_in_pr=True)
            for i in range(300)
        ]
    )
    top, sections = pr_evidence.text_parts_from_results(doc, "c" * 40)
    full = pr_evidence.assemble_text(top, sections, len(sections))
    # Budget: room for the top plus a few compact sections, not all.
    compact = [s.compact for s in sections]
    budget = pr_evidence.report_len(pr_evidence.assemble_text(top, compact, 10))
    assert budget < pr_evidence.report_len(full)
    monkeypatch.setattr(pr_evidence, "MAX_REPORT_BYTES", budget)
    body = pr_evidence.render_text_from_results(doc, "c" * 40)
    assert pr_evidence.report_len(body) <= budget
    assert "**Omitted to fit the report budget:**" in body
    assert "`results.json` in the `evidence` artifact" in body
    assert "```diff" in body  # kept sections still show their diffs
    assert body.count("<details>") == body.count("</details>")


def test_one_huge_scenario_over_budget_keeps_its_diff(monkeypatch):
    before_lines = [f"line {i:05d}\n" for i in range(4000)]
    after_lines = list(before_lines)
    after_lines[2000] = "CHANGED line 02000\n"
    doc = _results_doc(
        scenarios=[_scenario("huge", "".join(before_lines), "".join(after_lines))]
    )
    top, sections = pr_evidence.text_parts_from_results(doc, "c" * 40)
    (section,) = sections
    full = pr_evidence.assemble_text(top, sections, 1)
    assert "<summary>Full before</summary>" in full
    compact_len = pr_evidence.report_len(top + section.compact)
    assert compact_len < pr_evidence.report_len(full)
    monkeypatch.setattr(pr_evidence, "MAX_REPORT_BYTES", compact_len)
    body = pr_evidence.render_text_from_results(doc, "c" * 40)
    assert body == top + section.compact
    assert pr_evidence.COPIES_OMITTED_NOTE in body
    assert "`results.json` in the `evidence` artifact" in body
    assert "-line 02000" in body
    assert "+CHANGED line 02000" in body


def test_report_exactly_at_the_limit_is_kept_whole(monkeypatch):
    doc = _sized_doc([500, 700])
    top, sections = pr_evidence.text_parts_from_results(doc, "c" * 40)
    full = pr_evidence.assemble_text(top, sections, len(sections))
    assert "<summary>Full before</summary>" in full
    monkeypatch.setattr(pr_evidence, "MAX_REPORT_BYTES", pr_evidence.report_len(full))
    assert pr_evidence.fit_text_sections(top, sections) == full
    monkeypatch.setattr(pr_evidence, "MAX_REPORT_BYTES", pr_evidence.report_len(full) - 1)
    trimmed = pr_evidence.fit_text_sections(top, sections)
    assert trimmed != full
    assert pr_evidence.COPIES_OMITTED_NOTE in trimmed


def test_budget_counts_bytes_not_characters(monkeypatch):
    # Multi-byte lines identical on both sides: the copies carry them but
    # the diff stays small, so trimming the copies clearly fits.
    pad = "café au lait ☃\n" * 300
    doc = _results_doc(
        scenarios=[_scenario("wide", pad + "old value\n", pad + "new value\n")]
    )
    top, sections = pr_evidence.text_parts_from_results(doc, "c" * 40)
    full = pr_evidence.assemble_text(top, sections, 1)
    byte_len = pr_evidence.report_len(full)
    char_len = len(full)
    assert byte_len > char_len + 1000  # multi-byte text really is present
    # A character count would call this fitting; the byte budget must trim it.
    monkeypatch.setattr(pr_evidence, "MAX_REPORT_BYTES", char_len)
    body = pr_evidence.fit_text_sections(top, sections)
    assert pr_evidence.report_len(body) <= char_len
    assert body != full
    assert pr_evidence.COPIES_OMITTED_NOTE in body


# Hostile scenario text --------------------------------------------------
#
# Titles, ids, commands, and output are scenario-supplied data. Backticks,
# tildes, HTML, details tags, mentions, control characters, and lone
# surrogates must never break the report's structure or crash the build.


def test_hostile_output_with_tildes_details_and_mentions_stays_fenced():
    hostile = (
        "~~~\n<details><summary>click</summary>\n"
        "@someone ping <script>alert(1)</script>\n"
        "# not a heading\n[x](https://evil.example/pwn)\n"
    )
    doc = _results_doc()
    doc["scenarios"][0]["before"] = hostile
    doc["scenarios"][0]["after"] = hostile + "TAILTOKEN-4821\n"
    body = pr_evidence.render_text_from_results(doc, "c" * 40)
    _assert_only_fenced(
        body,
        ["@someone", "<script>", "evil.example/pwn", "not a heading", "TAILTOKEN-4821"],
    )


def test_control_characters_in_labels_and_output_do_not_break_the_report():
    doc = _results_doc()
    entry = doc["scenarios"][0]
    entry["id"] = "a\x01b\x02c"
    entry["title"] = "t\x00i\x1bt\x07le\nsecond line"
    entry["command"] = ["housesitter", "say\x7f", "x"]
    entry["before"] = "out\x00put\x1b[31mred\x1b[0m\n"
    entry["after"] = "out\x00put\x1b[32mgreen\x1b[0m\n"
    body = pr_evidence.render_text_from_results(doc, "c" * 40)
    body.encode("utf-8")  # must not raise
    rows = [line for line in body.splitlines() if line.startswith("| `")]
    assert len(rows) == 1  # the newline in the title never adds a table row
    assert "a\x01b\x02c" in body  # labels stay lossless inside code spans
    _assert_only_fenced(body, ["out\x00put"])


def test_lone_surrogates_render_as_escapes():
    doc = _results_doc()
    entry = doc["scenarios"][0]
    entry["id"] = "a\ud800b"
    entry["title"] = "t\udc00le"
    entry["before"] = "out\ud800put\n"
    entry["after"] = "out\ud800put changed\n"
    body = pr_evidence.render_text_from_results(doc, "c" * 40)
    body.encode("utf-8")  # must not raise
    assert "\\ud800" in body
    assert "\\udc00" in body
    assert "\ud800" not in body


def test_deeply_nested_json_output_does_not_crash():
    deep_list = "[" * 5000 + "]" * 5000
    deep_dict = '{"a":' * 3000 + "1" + "}" * 3000
    volatile = {"collected_at"}
    for out in (deep_list, deep_dict):
        text = pr_evidence.render({"exit": 0, "stdout": out, "stderr": ""}, volatile)
        assert out in text  # raw fallback, still diffable byte for byte
    assert pr_evidence._envelope_of({"stdout": deep_list}) is None
    step = {
        "argv": ["housesitter", "snapshot"],
        "exit": 0,
        "stdout": deep_list,
        "stderr": "",
    }
    rendered = pr_evidence._render_step(step, 0, 1, volatile, frozenset(), True)
    assert deep_list in rendered  # the data-counts path falls back too


def test_normalise_falls_back_when_shaping_recurses_too_deep(monkeypatch):
    def boom(obj, keys):
        raise RecursionError("too deep")

    monkeypatch.setattr(pr_evidence, "blank_volatile", boom)
    out = '{"a": [1, 2]}'
    assert pr_evidence._normalise_json_text(out, set()) == out


def test_huge_and_nonfinite_numbers_do_not_crash():
    huge = "9" * 10000  # built as text: str() of such an int is itself capped
    out = (
        '{"normal": 1.5, "nan": NaN, "inf": Infinity, '
        f'"neginf": -Infinity, "bigfloat": 1e1000000, "bigint": {huge}}}'
    )
    text = pr_evidence.render({"exit": 0, "stdout": out, "stderr": ""}, set())
    assert "NaN" in text
    assert huge in text


def test_very_long_single_lines_diff_and_fit():
    before = "x" * 200_000 + "\n"
    after = "y" * 200_000 + "\n"
    diff, split = pr_evidence.unified_diff_text(before, after)
    assert not split
    assert diff.startswith("--- before\n+++ after\n")
    doc = _results_doc(scenarios=[_scenario("longline", before, after)])
    body = pr_evidence.render_text_from_results(doc, "c" * 40)
    assert pr_evidence.report_len(body) <= pr_evidence.MAX_REPORT_BYTES
    assert "-x" in body and "+y" in body


def test_overlong_title_does_not_break_the_report():
    doc = _results_doc()
    doc["scenarios"][0]["title"] = "T" * 50_000
    body = pr_evidence.render_text_from_results(doc, "c" * 40)
    assert ("`" + "T" * 50_000 + "`") in body
    assert pr_evidence.report_len(body) <= pr_evidence.MAX_REPORT_BYTES
    rows = [line for line in body.splitlines() if line.startswith("| `")]
    assert len(rows) == 1


# Workflow wiring --------------------------------------------------------
#
# These read the workflows as text (stdlib only, no YAML dependency) and
# pin the D48 shape: read-only tokens everywhere, one report-building
# evidence job, pinned actions, and event values reaching shells only
# through env:.


def _workflow_files():
    files = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
    assert files, "no workflows found"
    return files


def test_no_workflow_requests_write_permission():
    for path in _workflow_files():
        code = "\n".join(
            line.split("#", 1)[0] for line in path.read_text().splitlines()
        )
        assert re.search(r":\s*write\b", code) is None, path.name
        assert "write-all" not in code, path.name


def test_publisher_workflow_is_gone():
    assert not (ROOT / ".github" / "workflows" / "evidence-publish.yml").exists()


def test_evidence_job_builds_the_report_and_uploads_it():
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    job = workflow[workflow.index("\n  evidence:\n"):]
    job = job[:job.index("\n  ci-ok:\n")]
    for needle in (
        # The same two checkouts by exact SHA as before (R9).
        'git -C head fetch --depth 1 --no-tags origin "$BASE_SHA" "$HEAD_SHA"',
        'git -C head worktree add "$GITHUB_WORKSPACE/base" "$BASE_SHA"',
        # One run writes both the report and the structured results.
        "head/scripts/pr_evidence.py",
        "--base-tree base --head-tree head --out evidence.md",
        "--results-out results.json",
        '--base-sha "$BASE_SHA" --head-sha "$HEAD_SHA"',
        'cat evidence.md >> "$GITHUB_STEP_SUMMARY"',
        "HOUSESITTER_REQUIRE_TEST_TOOLS",
        # Both files upload with a 30-day retention; a missing file errors.
        "name: evidence",
        "evidence.md",
        "results.json",
        "retention-days: 30",
        "if-no-files-found: error",
        "timeout-minutes: 10",
        "contents: read",
    ):
        assert needle in job, needle
    # The upload always runs, so results.json still uploads when the
    # report itself cannot fit its budget and the build step fails.
    upload = job[job.index("upload-artifact@"):]
    upload = upload[:upload.index("retention-days: 30")]
    assert "if: always()" in upload
    lowered = job.lower()
    for gone in (
        "ui_evidence", "publish_evidence", "evidence_checks", "playwright",
        "chrome", "pip install", "ui_exit", "ui_out", "evidence-publish",
        "test-results-", "skip_base",
    ):
        assert gone not in lowered, gone
    # The JUnit XML upload is gone from the whole workflow, not just here.
    assert "test-results-" not in workflow


def test_workflow_actions_are_pinned_to_shas():
    pinned = re.compile(r"^\s*- uses: [A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40} # ", re.M)
    for path in _workflow_files():
        workflow = path.read_text()
        uses = [line for line in workflow.splitlines() if "- uses:" in line]
        assert uses, path.name
        for line in uses:
            assert pinned.match(line + "\n"), f"{path.name}: unpinned action: {line.strip()}"


def _run_blocks(workflow_text):
    """Shell bodies of every `run:` step: block scalars and single lines."""
    blocks = []
    lines = workflow_text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if stripped.startswith("run:") and not stripped.startswith("runs-"):
            rest = stripped[len("run:"):].strip()
            if rest in ("|", ">"):
                indent = len(line) - len(line.lstrip(" "))
                body = []
                i += 1
                while i < len(lines):
                    next_line = lines[i]
                    if next_line.strip() == "":
                        body.append(next_line)
                    elif len(next_line) - len(next_line.lstrip(" ")) > indent:
                        body.append(next_line)
                    else:
                        break
                    i += 1
                blocks.append("\n".join(body))
                continue
            elif rest:
                blocks.append(rest)
        i += 1
    return blocks


def test_event_values_never_appear_inside_run_blocks():
    for path in _workflow_files():
        blocks = _run_blocks(path.read_text())
        assert blocks, path.name
        for block in blocks:
            assert "${{ github.event" not in block, (path.name, block[:120])
            assert "github.head_ref" not in block, (path.name, block[:120])


# Restored workflow pins ----------------------------------------------------
#
# The deleted UI/publisher suites pinned the jobs' shape; these restore the
# pins that still hold as text checks. Each check is a helper over the
# workflow text so a mutated copy proves it fails when the pin is removed.


def _ci_yml() -> str:
    return (ROOT / ".github" / "workflows" / "ci.yml").read_text()


def _job_slice(workflow: str, start: str, end: str | None) -> str:
    job = workflow[workflow.index(start):]
    if end is not None:
        job = job[:job.index(end)]
    return job


def _check_every_checkout_disables_credentials(workflow: str) -> None:
    parts = re.split(r"(?m)^(?=      - uses: actions/checkout@)", workflow)
    checkouts = [p for p in parts if p.startswith("      - uses: actions/checkout@")]
    assert len(checkouts) >= 2, "expected the test and evidence checkouts"
    for block in checkouts:
        step = block.split("\n      - ", 1)[0]
        assert "persist-credentials: false" in step, step[:200]


def test_every_checkout_disables_credentials():
    _check_every_checkout_disables_credentials(_ci_yml())


def _check_evidence_checkout_and_fetch(workflow: str) -> None:
    job = _job_slice(workflow, "\n  evidence:\n", "\n  ci-ok:\n")
    checkout = job[job.index("- uses: actions/checkout@"):]
    checkout = checkout.split("\n      - ", 1)[0]
    assert "path: head" in checkout
    assert "fetch-depth: 1" in checkout
    for needle in (
        "BASE_SHA: ${{ github.event.pull_request.base.sha }}",
        "HEAD_SHA: ${{ github.event.pull_request.head.sha }}",
        'fetch --depth 1 --no-tags origin "$BASE_SHA" "$HEAD_SHA"',
        "worktree add",
    ):
        assert needle in job, needle
    for gone in ("fetch-depth: 0", "BASE_REF"):
        assert gone not in job, gone


def test_evidence_checkout_and_fetch_pins():
    _check_evidence_checkout_and_fetch(_ci_yml())


def _check_ci_ok_gate(workflow: str) -> None:
    job = _job_slice(workflow, "\n  ci-ok:\n", None)
    for needle in (
        "needs: [test, evidence]",
        "if: always()",
        "success|skipped)",
        "*) echo",
        "exit 1",
    ):
        assert needle in job, needle


def test_ci_ok_gate_pins():
    _check_ci_ok_gate(_ci_yml())


def _check_ci_never_pushes_comments_or_writes(workflow: str) -> None:
    for needle in (
        "pull-requests: write",
        "contents: write",
        "git push",
        "issues/comments",
        "evidence-comment",
    ):
        assert needle not in workflow, needle


def test_ci_never_pushes_comments_or_writes():
    _check_ci_never_pushes_comments_or_writes(_ci_yml())


# Planted-secret leak refusal -------------------------------------------------
#
# results.json and evidence.md are published as a CI artifact and job summary.
# If either side's code prints a planted secret (for example a scenario new to
# this PR run against older base code), the secret would be published. main()
# therefore scans the results and the rendered report for the marker every
# planted value contains, and refuses to write either file when it appears.
#
# The scan is an exact, case-sensitive substring match: every planted value in
# the repo carries the uppercase marker, and only an exact match keeps the
# diagnostic free of the value it reports. A truncated or lowercased lookalike
# is not a leak (pinned below). A marker split across lines, or carried as
# literal \u escapes in malformed output, is likewise not the marker's bytes;
# well-formed JSON output is decoded by the normaliser before it reaches the
# results, so its escapes cannot hide a real value either.


HOSTILE_STYLE_LEAK = "PLANTED-SECRET-hostile-passphrase-7"
SKIP_LEAK = "PLANTED-SECRET-evidence-test-skip-3"
REPORT_LEAK = "PLANTED-SECRET-evidence-test-report-4"
STDERR_LEAK = "PLANTED-SECRET-evidence-test-stderr-5"
LONG_JSON_LEAK = "PLANTED-SECRET-evidence-test-long-6"
LONG_RAW_LEAK = "PLANTED-SECRET-evidence-test-raw-7"


def _main_args(base: Path, head: Path, out: Path, results_out: Path) -> list:
    return [
        "--base-tree", str(base),
        "--head-tree", str(head),
        "--out", str(out),
        "--results-out", str(results_out),
        "--base-sha", "a" * 40,
        "--head-sha", "b" * 40,
    ]


@pytest.mark.parametrize("bad", [True, None, "1", 1.0, -1, 256])
def test_expect_exit_must_be_an_exit_code(tmp_path, bad):
    head = make_tree(
        tmp_path, "head", None, [*VERSION, {"id": "x", "argv": [], "expect_exit": bad}])
    with pytest.raises(pr_evidence.ScenariosError, match=r"scenarios\[1\].*expect_exit"):
        pr_evidence.load_scenarios(head)


@pytest.mark.parametrize("good", [0, 255])
def test_expect_exit_limits_are_accepted(tmp_path, good):
    head = make_tree(tmp_path, "head", None, [{**VERSION[0], "expect_exit": good}])
    assert pr_evidence.load_scenarios(head)[0][0]["expect_exit"] == good


def test_main_fails_on_an_unexpected_exit_but_writes_the_report(tmp_path, capsys):
    scenarios = [*VERSION, {"id": "bad", "argv": ["--nope"]}]
    base = make_tree(tmp_path, "base", "1.0.0", [])
    head = make_tree(tmp_path, "head", "1.0.0", scenarios)
    out, results_out = tmp_path / "evidence.md", tmp_path / "results.json"
    assert pr_evidence.main(_main_args(base, head, out, results_out)) == 3
    assert "**Unexpected exit:** `bad` exited 2, expected 0." in out.read_text()
    assert len(json.loads(results_out.read_text())["scenarios"]) == 2
    err = capsys.readouterr().err
    assert "unexpected exit in: bad;" in err


def test_ci_never_excuses_output_that_looks_like_a_skip(tmp_path, monkeypatch):
    base = make_tree(tmp_path, "base", "1.0.0", VERSION)
    head = make_tree(tmp_path, "head", "1.0.0", VERSION)
    (head / "src" / "housesitter" / "__main__.py").write_text(
        "print('(skipped on head: not really)')\nraise SystemExit(1)\n")
    args = _main_args(base, head, tmp_path / "evidence.md", tmp_path / "results.json")
    monkeypatch.setenv("HOUSESITTER_REQUIRE_TEST_TOOLS", "1")
    assert pr_evidence.main(args) == 3


def test_main_passes_when_only_the_base_exits_unexpectedly(tmp_path):
    # A new command fails on the base, which has no such command yet.
    scenarios = [*VERSION, {"id": "refused", "argv": ["--nope"], "expect_exit": 2}]
    base = make_tree(tmp_path, "base", "1.0.0", scenarios)
    (base / "src" / "housesitter" / "__main__.py").write_text("raise SystemExit(7)\n")
    head = make_tree(tmp_path, "head", "1.0.0", scenarios)
    out, results_out = tmp_path / "evidence.md", tmp_path / "results.json"
    assert pr_evidence.main(_main_args(base, head, out, results_out)) == 0
    assert "Unexpected exit" not in out.read_text()


def test_ci_shows_the_report_after_a_failed_build():
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    step = workflow.split("- name: Show it in the job summary\n", 1)[1].split("- uses:", 1)[0]
    assert "if: always()" in step
    assert "if [ -f evidence.md ]" in step


def test_json_escaping_cannot_hide_the_leak_marker():
    # The scanner checks decoded values and the serialized form; this pins the
    # analysis behind it: json.dumps emits every marker byte literally, so the
    # two scans always agree and no escaped form slips through.
    assert pr_evidence.LEAK_MARKER == "PLANTED-SECRET"
    assert pr_evidence.EVIDENCE_PASSWORD == "PLANTED-SECRET-evidence-unifi-wifi-01"
    for char in pr_evidence.LEAK_MARKER:
        assert json.dumps(char) == f'"{char}"'
        assert json.dumps(char, ensure_ascii=False) == f'"{char}"'
    assert pr_evidence.LEAK_MARKER in json.dumps({"t": "xx " + pr_evidence.LEAK_MARKER})


def test_main_refuses_when_base_output_leaks_the_evidence_password(tmp_path, capsys):
    probe = [{"id": "probe", "argv": ["--version"]}]
    base = make_tree(tmp_path, "base", "1.0.0", probe)
    head = make_tree(tmp_path, "head", "1.0.0", probe)
    (base / "src" / "housesitter" / "__main__.py").write_text(
        f"print({pr_evidence.EVIDENCE_PASSWORD!r})\n"
    )
    out = tmp_path / "evidence.md"
    results_out = tmp_path / "results.json"
    rc = pr_evidence.main(_main_args(base, head, out, results_out))
    assert rc == 2
    assert not out.exists()
    assert not results_out.exists()
    err = capsys.readouterr().err
    assert "refused" in err
    assert "probe" in err
    assert "before" in err
    assert "Traceback" not in err
    assert "PLANTED-SECRET" not in err
    assert pr_evidence.EVIDENCE_PASSWORD not in err


def test_main_refuses_when_head_output_leaks_a_hostile_style_value(tmp_path, capsys):
    probe = [{"id": "probe", "argv": ["--version"]}]
    base = make_tree(tmp_path, "base", "1.0.0", probe)
    head = make_tree(tmp_path, "head", "1.0.0", probe)
    (head / "src" / "housesitter" / "__main__.py").write_text(
        f"print({HOSTILE_STYLE_LEAK!r})\n"
    )
    out = tmp_path / "evidence.md"
    results_out = tmp_path / "results.json"
    rc = pr_evidence.main(_main_args(base, head, out, results_out))
    assert rc == 2
    assert not out.exists()
    assert not results_out.exists()
    err = capsys.readouterr().err
    assert "refused" in err
    assert "probe" in err
    assert "after" in err
    assert "Traceback" not in err
    assert "PLANTED-SECRET" not in err
    assert HOSTILE_STYLE_LEAK not in err


def test_main_refuses_when_step_stderr_leaks(tmp_path, capsys):
    probe = [{"id": "probe", "argv": ["--version"]}]
    base = make_tree(tmp_path, "base", "1.0.0", probe)
    head = make_tree(tmp_path, "head", "1.0.0", probe)
    (head / "src" / "housesitter" / "__main__.py").write_text(
        "import sys\nprint('ok')\n"
        f"sys.stderr.write('boom {STDERR_LEAK}\\n')\n"
    )
    out = tmp_path / "evidence.md"
    results_out = tmp_path / "results.json"
    rc = pr_evidence.main(_main_args(base, head, out, results_out))
    assert rc == 2
    assert not out.exists()
    assert not results_out.exists()
    err = capsys.readouterr().err
    assert "probe" in err
    assert "after" in err
    assert "PLANTED-SECRET" not in err
    assert STDERR_LEAK not in err


def test_main_refuses_when_a_skip_reason_leaks(tmp_path, monkeypatch, capsys):
    # CI requires tools (skips become failures); this test pins the skip mode.
    monkeypatch.delenv("HOUSESITTER_REQUIRE_TEST_TOOLS", raising=False)
    scenario = {
        "id": "leakskip",
        "argv": ["invoke", "whatever"],
        "fake": {"fixture_set": "typical"},
    }
    base = make_tree(tmp_path, "base", "1.0.0", [scenario])
    head = make_tree(tmp_path, "head", "1.0.0", [scenario])

    def _mint_boom(directory):
        raise pr_evidence._SkipScenario(
            f"openssl could not mint an evidence cert: {SKIP_LEAK}"
        )

    monkeypatch.setattr(pr_evidence, "make_cert", _mint_boom)
    out = tmp_path / "evidence.md"
    results_out = tmp_path / "results.json"
    rc = pr_evidence.main(_main_args(base, head, out, results_out))
    assert rc == 2
    assert not out.exists()
    assert not results_out.exists()
    err = capsys.readouterr().err
    assert "leakskip" in err
    assert "skip reason" in err
    assert "PLANTED-SECRET" not in err
    assert SKIP_LEAK not in err


def test_main_refuses_when_only_the_report_leaks(tmp_path, monkeypatch, capsys):
    # Unreachable through real trees (the report embeds results strings plus
    # fixed text plus validated hex SHAs), so the render is wrapped to carry
    # a marker the results lack; main() is still driven end to end.
    base = make_tree(tmp_path, "base", "1.0.0", VERSION)
    head = make_tree(tmp_path, "head", "1.1.0", VERSION)
    real_render = pr_evidence.render_text_from_results

    def _render_with_leak(results, head_sha=None, base_sha=None):
        return real_render(results, head_sha, base_sha) + f"\n<!-- {REPORT_LEAK} -->\n"

    monkeypatch.setattr(pr_evidence, "render_text_from_results", _render_with_leak)
    out = tmp_path / "evidence.md"
    results_out = tmp_path / "results.json"
    rc = pr_evidence.main(_main_args(base, head, out, results_out))
    assert rc == 2
    assert not out.exists()
    assert not results_out.exists()
    err = capsys.readouterr().err
    assert "refused" in err
    assert "report" in err
    assert "PLANTED-SECRET" not in err
    assert REPORT_LEAK not in err


@pytest.mark.parametrize(
    "near_miss",
    [
        "PLANTED-SECRE",  # truncated: missing the final T
        "planted-secret-evidence-test-lower-8",  # the match is case-sensitive
        "PLANTED_SECRET_X",  # underscore, not hyphen
    ],
)
def test_main_writes_normally_when_the_marker_only_almost_appears(tmp_path, near_miss):
    probe = [{"id": "probe", "argv": ["--version"]}]
    base = make_tree(tmp_path, "base", "1.0.0", probe)
    head = make_tree(tmp_path, "head", "1.0.0", probe)
    (head / "src" / "housesitter" / "__main__.py").write_text(f"print({near_miss!r})\n")
    out = tmp_path / "evidence.md"
    results_out = tmp_path / "results.json"
    rc = pr_evidence.main(_main_args(base, head, out, results_out))
    assert rc == 0
    # The run really carried the lookalike: this is a pass, not a vacuous run.
    assert near_miss in results_out.read_text()
    assert near_miss in out.read_text()


def test_main_refusal_leaves_pre_existing_output_files_untouched(tmp_path, capsys):
    probe = [{"id": "probe", "argv": ["--version"]}]
    base = make_tree(tmp_path, "base", "1.0.0", probe)
    head = make_tree(tmp_path, "head", "1.0.0", probe)
    (base / "src" / "housesitter" / "__main__.py").write_text(
        f"print({pr_evidence.EVIDENCE_PASSWORD!r})\n"
    )
    out = tmp_path / "evidence.md"
    results_out = tmp_path / "results.json"
    out.write_text("old report sentinel\n")
    results_out.write_text("old results sentinel\n")
    rc = pr_evidence.main(_main_args(base, head, out, results_out))
    assert rc == 2
    assert out.read_text() == "old report sentinel\n"
    assert results_out.read_text() == "old results sentinel\n"


def test_main_writes_exactly_what_the_pure_functions_produce(tmp_path):
    # The no-leak path stays byte-identical: main() writes the serialized
    # results and the rendered report with no extra shaping.
    base = make_tree(tmp_path, "base", "1.0.0", VERSION)
    head = make_tree(tmp_path, "head", "1.1.0", VERSION)
    base_sha, head_sha = "a" * 40, "b" * 40
    results = pr_evidence.build_results(base, head, head_sha)
    expected_json = json.dumps(results, indent=1) + "\n"
    expected_report = pr_evidence.render_text_from_results(results, head_sha, base_sha)
    out = tmp_path / "evidence.md"
    results_out = tmp_path / "results.json"
    rc = pr_evidence.main(_main_args(base, head, out, results_out))
    assert rc == 0
    assert results_out.read_text() == expected_json
    assert out.read_text() == expected_report


def test_main_refuses_a_leak_in_long_and_hostile_output(tmp_path, capsys):
    scenarios = [
        {"id": "leakjson", "argv": ["--leak", "json"]},
        {"id": "leakraw", "argv": ["--leak", "raw"]},
    ]
    base = make_tree(tmp_path, "base", "1.0.0", scenarios)
    head = make_tree(tmp_path, "head", "1.0.0", scenarios)
    program = [
        "import json, sys",
        f"json_leak = {LONG_JSON_LEAK!r}",
        f"raw_leak = {LONG_RAW_LEAK!r}",
        "if sys.argv[-1] == 'json':",
        # Valid JSON: the normaliser re-dumps it, so the marker sits beside
        # \u escapes for the non-ASCII name in the rendered text.
        "    doc = {'name': 'café ☃ <b> & \\U0001f600', 'pad': 'x' * 100000,",
        "           'oops': json_leak}",
        "    print(json.dumps(doc))",
        "else:",
        # Not JSON: the raw fallback keeps long output, controls, and
        # non-ASCII around the marker verbatim.
        "    sys.stdout.write('y' * 100000 + '\\x00\\x1b[31m' + raw_leak + 'café\\n')",
    ]
    (head / "src" / "housesitter" / "__main__.py").write_text("\n".join(program) + "\n")
    out = tmp_path / "evidence.md"
    results_out = tmp_path / "results.json"
    rc = pr_evidence.main(_main_args(base, head, out, results_out))
    assert rc == 2
    assert not out.exists()
    assert not results_out.exists()
    err = capsys.readouterr().err
    assert "leakjson" in err
    assert "leakraw" in err
    assert "after" in err
    assert "PLANTED-SECRET" not in err
    assert LONG_JSON_LEAK not in err
    assert LONG_RAW_LEAK not in err


def _feeds_fixture(installed=None, modules=None, routes=None):
    return {
        "routes": routes
        if routes is not None
        else [
            {
                "host": "feeds-example.com",
                "path": "/feed-example",
                "status": 200,
                "body": "{}",
            }
        ],
        "installed": installed
        if installed is not None
        else {
            "home_assistant": [
                {"title": "Hub", "model": "H1", "version": "1.0", "count": 1}
            ],
            "unifi_wifi": [
                {"title": "Radio", "version": "2.0", "count": 2}
            ],
        },
        "modules": modules if modules is not None else {"stale_after_hours": 48},
    }


def _head_with_feeds(tmp_path, name="head", fixture_set="demo", fixture=None):
    """A throwaway HEAD tree holding the feeds script and one set."""
    head = tmp_path / name
    (head / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / "scripts" / "fake_feeds.py", head / "scripts" / "fake_feeds.py")
    evidence_dir = head / pr_evidence.FEEDS_EVIDENCE_DIR
    evidence_dir.mkdir(parents=True)
    (evidence_dir / f"{fixture_set}.json").write_text(
        json.dumps(fixture if fixture is not None else _feeds_fixture())
    )
    return head


def test_feeds_spec_needs_a_fixture_set():
    with pytest.raises(ValueError, match="fixture_set"):
        pr_evidence.validate_fake_spec({"module": "security_watch"}, "probe")


@pytest.mark.parametrize("key", ["reject_login", "reject_token", "bad_fingerprint",
                                 "admin_role"])
def test_feeds_spec_rejects_controller_flags(key):
    spec = {"module": "security_watch", "fixture_set": "demo", key: True}
    with pytest.raises(ValueError, match="makes no sense"):
        pr_evidence.validate_fake_spec(spec, "probe")


def test_feeds_spec_allows_explicit_false_flags(tmp_path):
    head = _head_with_feeds(tmp_path)
    spec = pr_evidence.validate_fake_spec(
        {"module": "security_watch", "fixture_set": "demo", "reject_login": False},
        "probe",
        head_tree=head,
    )
    assert spec["fixture_set"] == "demo"


def test_feeds_spec_rejects_an_unknown_set(tmp_path):
    head = _head_with_feeds(tmp_path)
    with pytest.raises(ValueError, match="unknown fixture set"):
        pr_evidence.validate_fake_spec(
            {"module": "security_watch", "fixture_set": "missing"},
            "probe",
            head_tree=head,
        )


@pytest.mark.parametrize("name", ["../escape", "a/b", "", None, 42])
def test_feeds_spec_rejects_bad_set_names(name):
    with pytest.raises(ValueError, match="fixture_set"):
        pr_evidence.validate_fake_spec(
            {"module": "security_watch", "fixture_set": name}, "probe"
        )


def test_other_modules_keep_the_typical_empty_large_rule():
    for module in ("unifi_wifi", "home_assistant"):
        with pytest.raises(ValueError, match="fixture_set"):
            pr_evidence.validate_fake_spec(
                {"module": module, "fixture_set": "demo"}, "probe"
            )
        assert (
            pr_evidence.validate_fake_spec(
                {"module": module, "fixture_set": "empty"}, "probe"
            )["fixture_set"]
            == "empty"
        )


def test_feeds_fixture_validates_installed_and_modules(tmp_path):
    head = tmp_path / "head"
    evidence_dir = head / pr_evidence.FEEDS_EVIDENCE_DIR
    evidence_dir.mkdir(parents=True)

    def load(fixture):
        (evidence_dir / "demo.json").write_text(json.dumps(fixture))
        return pr_evidence.load_feeds_fixture(head, "demo")

    assert load(_feeds_fixture())["modules"] == {"stale_after_hours": 48}
    bad_installed = _feeds_fixture(
        installed={"security_watch": [{"title": "T", "version": "1", "count": 1}]}
    )
    with pytest.raises(ValueError, match="must not list"):
        load(bad_installed)
    bad_row = _feeds_fixture(
        installed={"alpha_mod": [{"title": "T", "count": 0}]}
    )
    with pytest.raises(ValueError, match="row"):
        load(bad_row)
    with pytest.raises(ValueError, match="'modules'"):
        load(_feeds_fixture(modules=["stale_after_hours"]))
    with pytest.raises(ValueError, match="unknown fixture set"):
        pr_evidence.load_feeds_fixture(head, "missing")


def test_bare_security_watch_scenarios_are_refused():
    classic = {"id": "probe", "argv": ["invoke", "housesitter.security_watch.check"]}
    with pytest.raises(ValueError, match="without a feeds fake"):
        pr_evidence.run_scenario(ROOT, classic)
    stepped = {
        "id": "probe",
        "steps": [{"argv": ["invoke", "housesitter.security_watch.check"]}],
    }
    with pytest.raises(ValueError, match="without a feeds fake"):
        pr_evidence.run_scenario(ROOT, stepped)
    other_fake = {
        "id": "probe",
        "argv": ["invoke", "housesitter.security_watch.check"],
        "fake": {"module": "unifi_wifi"},
    }
    with pytest.raises(ValueError, match="without a feeds fake"):
        pr_evidence.run_scenario(ROOT, other_fake)


def test_write_feeds_home_writes_config_and_saves(tmp_path):
    head = _head_with_feeds(tmp_path)
    fixture = pr_evidence.load_feeds_fixture(head, "demo")
    spec = pr_evidence.validate_fake_spec(
        {"module": "security_watch", "fixture_set": "demo"}, "probe", head_tree=head
    )
    home = tmp_path / "home"
    home.mkdir()
    pr_evidence.write_feeds_home(str(home), pr_evidence.FeedsInfo(head, spec, fixture))
    config = json.loads(
        (home / ".config" / "housesitter" / "config.json").read_text()
    )
    assert set(config["modules"]) == {
        "security_watch",
        "home_assistant",
        "unifi_wifi",
    }
    assert config["modules"]["security_watch"]["stale_after_hours"] == 48
    assert config["modules"]["unifi_wifi"]["base_url"] == "https://192.0.2.1"
    assert config["modules"]["home_assistant"]["token_secret"] == "ha_token"
    for module_id in ("home_assistant", "unifi_wifi"):
        saves = sorted(
            (home / ".local" / "share" / "housesitter" / module_id).glob(
                "versions_*.json"
            )
        )
        assert len(saves) == 1
        saved = json.loads(saves[0].read_text())
        assert saved["data"]["versions"] == fixture["installed"][module_id]
        datetime.datetime.strptime(saved["collected_at"], "%Y-%m-%dT%H:%M:%SZ")


def test_feeds_run_with_the_module_succeeds(tmp_path):
    head = _head_with_feeds(tmp_path)
    spec = pr_evidence.validate_fake_spec(
        {"module": "security_watch", "fixture_set": "demo"}, "probe", head_tree=head
    )
    feeds = pr_evidence.FeedsInfo(
        head, spec, pr_evidence.load_feeds_fixture(head, "demo")
    )
    scenario = {
        "id": "watch",
        "fake": {"module": "security_watch", "fixture_set": "demo"},
        "steps": [{"argv": ["invoke", "housesitter.security_watch.check"]}],
    }
    result = pr_evidence.run_scenario(ROOT, scenario, feeds, set(), side="head")
    assert result["exit"] == 0
    assert "security_watch" in result["stdout"]
    assert "Traceback" not in result["stdout"]
    succeeded = result["stdout"].split("--- stdout ---\n", 1)[1].split(
        "\n--- stderr ---", 1
    )[0]
    envelope = json.loads(succeeded)
    assert envelope["ok"] is True
    assert envelope["module"] == "security_watch"
    assert envelope["schema"] == "housesitter.security_watch.check/1"
