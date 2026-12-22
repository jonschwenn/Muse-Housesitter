"""Tests for scripts/test_results.py. Invented JUnit fixtures only, no real data."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load():
    spec = importlib.util.spec_from_file_location(
        "test_results", ROOT / "scripts" / "test_results.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["test_results"] = module
    spec.loader.exec_module(module)
    return module


test_results = _load()


def _suite(
    name="python-3.9.25",
    tests=3,
    failures=0,
    errors=0,
    skipped=0,
    cases=(
        ("tests/test_alpha.py", "test_one"),
        ("tests/test_alpha.py", "test_two"),
        ("tests/test_beta.py", "test_three"),
    ),
    failing=(),
    extra="",
):
    body = []
    for classname, testname in cases:
        if (classname, testname) in failing:
            body.append(
                f'<testcase classname="{classname}" name="{testname}">'
                "<failure message=\"boom\">trace</failure></testcase>"
            )
        else:
            body.append(
                f'<testcase classname="{classname}" name="{testname}"/>'
            )
    return (
        f'<testsuite name="{name}" tests="{tests}" failures="{failures}" '
        f'errors="{errors}" skipped="{skipped}">{"".join(body)}{extra}</testsuite>'
    ).encode()


def _wrap(inner: bytes, root="testsuite") -> bytes:
    if root == "testsuite":
        return b'<?xml version="1.0" encoding="utf-8"?>' + inner
    return b'<?xml version="1.0" encoding="utf-8"?><testsuites>' + inner + b"</testsuites>"


# Parsing: happy paths --------------------------------------------------------


def test_parse_all_passing():
    parsed = test_results.parse_junit(_wrap(_suite()))
    assert parsed["python"] == "3.9.25"
    assert parsed["tests"] == 3
    assert parsed["failures"] == 0
    assert parsed["errors"] == 0
    assert parsed["skipped"] == 0
    assert parsed["passed"] == 3
    assert parsed["failed_names"] == []
    assert parsed["hidden"] == 0


def test_parse_failures_and_errors():
    data = _wrap(
        _suite(
            name="python-3.14.1",
            tests=4,
            failures=1,
            errors=1,
            skipped=1,
            cases=(
                ("tests/test_alpha.py", "test_one"),
                ("tests/test_alpha.py", "test_two"),
                ("tests/test_beta.py", "test_three"),
                ("tests/test_beta.py", "test_four"),
            ),
            failing=(
                ("tests/test_alpha.py", "test_two"),
                ("tests/test_beta.py", "test_four"),
            ),
        )
    )
    parsed = test_results.parse_junit(data)
    assert parsed["python"] == "3.14.1"
    assert parsed["passed"] == 1
    assert sorted(parsed["failed_names"]) == [
        "tests/test_alpha.py::test_two",
        "tests/test_beta.py::test_four",
    ]
    assert parsed["hidden"] == 0


def test_parse_testsuites_root_sums_children():
    first = _suite(
        name="python-3.9.25", tests=2, failures=1,
        cases=(("tests/test_a.py", "test_one"), ("tests/test_a.py", "test_two")),
        failing=(("tests/test_a.py", "test_two"),),
    )
    second = _suite(
        name="python-3.9.25", tests=1,
        cases=(("tests/test_b.py", "test_three"),),
    )
    parsed = test_results.parse_junit(_wrap(first + second, root="testsuites"))
    assert parsed["tests"] == 3
    assert parsed["failures"] == 1
    assert parsed["failed_names"] == ["tests/test_a.py::test_two"]


def test_parse_skipped_cases_are_not_failing():
    data = _wrap(
        _suite(
            tests=2,
            skipped=1,
            cases=(("tests/test_a.py", "test_one"), ("tests/test_a.py", "test_two")),
            extra='<testcase classname="tests/test_a.py" name="test_two"><skipped/></testcase>',
        )
    )
    parsed = test_results.parse_junit(data)
    assert parsed["skipped"] == 1
    assert parsed["failed_names"] == []


def test_parse_error_child_counts_as_failing():
    data = (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<testsuite name="python-3.9.25" tests="1" failures="0" errors="1" skipped="0">'
        b'<testcase classname="tests/test_a.py" name="test_setup">'
        b"<error>bad fixture</error></testcase></testsuite>"
    )
    parsed = test_results.parse_junit(data)
    assert parsed["failed_names"] == ["tests/test_a.py::test_setup"]


def test_parse_accepts_long_versions():
    parsed = test_results.parse_junit(_wrap(_suite(name="python-3.10.12")))
    assert parsed["python"] == "3.10.12"


def test_parse_refuses_bare_3x_suite_name():
    # CI always sets an exact version (e.g. python-3.14.1), even on the
    # "3.x" job; a bare python-3.x suite name is not a real report.
    with pytest.raises(ValueError):
        test_results.parse_junit(_wrap(_suite(name="python-3.x")))


# Parsing: refusals ------------------------------------------------------------


def test_parse_refuses_doctype_without_parsing():
    evil = (
        b'<?xml version="1.0"?><!DOCTYPE suite [<!ENTITY x "boom">]>'
        b'<testsuite name="python-3.9.25" tests="0" failures="0" errors="0" skipped="0"/>'
    )
    with pytest.raises(ValueError) as excinfo:
        test_results.parse_junit(evil)
    assert "boom" not in str(excinfo.value)


@pytest.mark.parametrize("tag", [b"<!doctype", b"<!DOCTYPE", b"<!ENTITY", b"<!entity"])
def test_parse_refuses_doctype_case_insensitive(tag):
    with pytest.raises(ValueError):
        test_results.parse_junit(
            tag + b' x><testsuite name="python-3.9.25" tests="0"/>'
        )


def test_parse_refuses_oversized_input():
    big = (
        b'<?xml version="1.0"?><testsuite name="python-3.9.25" '
        b'tests="0" failures="0" errors="0" skipped="0">'
        + b"<!-- " + b"y" * (test_results.MAX_JUNIT_BYTES + 1) + b" -->"
        + b"</testsuite>"
    )
    assert len(big) > test_results.MAX_JUNIT_BYTES
    with pytest.raises(ValueError) as excinfo:
        test_results.parse_junit(big)
    assert "y" * 16 not in str(excinfo.value)


def test_parse_refuses_malformed_xml():
    with pytest.raises(ValueError):
        test_results.parse_junit(b"<testsuite name=\"python-3.9.25\" tests=\"oops")


def test_parse_refuses_too_many_elements():
    many = b"".join(b'<testcase classname="a" name="b"/>' for _ in range(60_000))
    data = (
        b'<?xml version="1.0"?><testsuite name="python-3.9.25" '
        b'tests="60000" failures="0" errors="0" skipped="0">' + many + b"</testsuite>"
    )
    with pytest.raises(ValueError):
        test_results.parse_junit(data)


@pytest.mark.parametrize(
    "name",
    ["junit", "python-2.7", "python-3", "python-3.9.25" + ".1", "3.9.25", "", "python-3.9;rm"],
)
def test_parse_refuses_bad_suite_name(name):
    with pytest.raises(ValueError):
        test_results.parse_junit(_wrap(_suite(name=name)))


def test_parse_refuses_mismatched_suite_names():
    first = _suite(name="python-3.9.25", tests=1, cases=(("tests/test_a.py", "test_one"),))
    second = _suite(name="python-3.14.1", tests=1, cases=(("tests/test_b.py", "test_two"),))
    with pytest.raises(ValueError):
        test_results.parse_junit(_wrap(first + second, root="testsuites"))


@pytest.mark.parametrize(
    "attrs",
    [
        'tests="-1" failures="0" errors="0" skipped="0"',
        'tests="3" failures="many" errors="0" skipped="0"',
        'tests="3.5" failures="0" errors="0" skipped="0"',
        'tests="3" failures="0" errors="0" skipped="-2"',
    ],
)
def test_parse_refuses_bad_counts(attrs):
    data = (
        f'<?xml version="1.0"?><testsuite name="python-3.9.25" {attrs}/>'.encode()
    )
    with pytest.raises(ValueError):
        test_results.parse_junit(data)


# Hostile names ----------------------------------------------------------------


HOSTILE = "x" * 10_000
EVIL_NAMES = [
    ("tests/test_a.py", "test_`code`"),
    ("tests/test_a.py", "test_<b>bold</b>"),
    ("tests/test_a.py", "test_[link](http://x)"),
    ("tests/test_a.py", "test_line\nbreak"),
    ("tests/test_a.py", HOSTILE),
    ("tests/test_a.py", "test_\r_carriage"),
    ("tests/test_a.py", "test_*star*"),
]


def _hostile_doc():
    # Well-formed XML whose names still defeat the allow-list: backticks,
    # brackets, stars, an entity-decoded <b> tag, a newline (XML normalises
    # it to a space, and spaces are not allow-listed), and a 10k blob.
    names = [
        "test_`code`",
        "test_[link](http://x)",
        "test_*star*",
        "test_&lt;b&gt;bold&lt;/b&gt;",
        "test_line\nbreak",
        HOSTILE,
    ]
    attrs = (
        f'tests="{len(names)}" failures="{len(names)}" '
        'errors="0" skipped="0"'
    )
    body = "".join(
        f'<testcase classname="tests/test_a.py" name="{n}">'
        "<failure>boom</failure></testcase>"
        for n in names
    )
    return body, attrs, len(names)


def test_hostile_names_never_shown_and_counted():
    names = [n for _, n in EVIL_NAMES]
    parsed_names = []
    hidden = 0
    for name in names:
        if test_results.NAME_RE.fullmatch(name) and len(name) <= 200:
            parsed_names.append(name)
        else:
            hidden += 1
    assert parsed_names == []
    assert hidden == len(names)
    table = test_results.render_job_summary(
        {
            "python": "3.9.25", "tests": len(names), "failures": len(names),
            "errors": 0, "skipped": 0, "passed": 0,
            "failed_names": [], "hidden": hidden,
        }
    )
    for name in names:
        assert name not in table
    assert f"{hidden} failing name(s) not shown." in table


def test_parse_counts_unlisted_names_as_hidden():
    body, attrs, count = _hostile_doc()
    data = (
        f'<?xml version="1.0"?><testsuite name="python-3.9.25" {attrs}>'.encode()
        + body.encode()
        + b"</testsuite>"
    )
    parsed = test_results.parse_junit(data)
    assert parsed["failed_names"] == []
    assert parsed["hidden"] == count


def test_parse_refuses_raw_markup_in_names():
    # A raw "<" inside an attribute is not well-formed XML at all.
    data = (
        b'<?xml version="1.0"?><testsuite name="python-3.9.25" '
        b'tests="1" failures="1" errors="0" skipped="0">'
        b'<testcase classname="tests/test_a.py" name="test_<b>">'
        b"<failure>boom</failure></testcase></testsuite>"
    )
    with pytest.raises(ValueError):
        test_results.parse_junit(data)


def test_parse_error_text_is_never_echoed():
    # Assembled at runtime so the literal never appears in the repo.
    marker = "failure-payload-" + "not-echoed-4821"
    data = (
        b'<?xml version="1.0"?><testsuite name="python-3.9.25" '
        b'tests="1" failures="1" errors="0" skipped="0">'
        b'<testcase classname="tests/test_a.py" name="test_one">'
        b"<failure>" + marker.encode() + b"</failure></testcase></testsuite>"
    )
    with pytest.raises(ValueError) as excinfo:
        test_results.parse_junit(b"<!DOCTYPE x>" + data)
    assert marker not in str(excinfo.value)
    parsed = test_results.parse_junit(data)
    assert marker not in repr(parsed)
    assert marker not in test_results.render_job_summary(parsed)


# Summary table ----------------------------------------------------------------


def test_render_job_summary_table():
    parsed = test_results.parse_junit(
        _wrap(_suite(name="python-3.14.1", tests=4, failures=1, errors=1,
                      skipped=1,
                      cases=(("tests/test_a.py", "test_one"),
                             ("tests/test_a.py", "test_two"),
                             ("tests/test_b.py", "test_three"),
                             ("tests/test_b.py", "test_four")),
                      failing=(("tests/test_a.py", "test_two"),
                               ("tests/test_b.py", "test_four"))))
    )
    table = test_results.render_job_summary(parsed)
    assert "| Python | passed | failed | errors | skipped |" in table
    assert "3.14.1" in table
    assert "`tests/test_a.py::test_two`" in table
    assert "`tests/test_b.py::test_four`" in table


def test_render_job_summary_all_passing_has_no_names():
    table = test_results.render_job_summary(test_results.parse_junit(_wrap(_suite())))
    assert "3.9.25" in table
    assert "`" not in table


# CLI --------------------------------------------------------------------------


def test_summary_cli_prints_table(tmp_path, capsys):
    junit = tmp_path / "junit.xml"
    junit.write_bytes(_wrap(_suite()))
    rc = test_results.main(["summary", "--junit", str(junit)])
    assert rc == 0
    assert "3.9.25" in capsys.readouterr().out


def test_summary_cli_bad_file_prints_notice_and_exits_zero(tmp_path, capsys):
    junit = tmp_path / "junit.xml"
    junit.write_bytes(b"not xml at all")
    rc = test_results.main(["summary", "--junit", str(junit)])
    assert rc == 0
    out = capsys.readouterr().out
    assert len(out.strip().splitlines()) == 1


def test_summary_cli_missing_file_prints_notice_and_exits_zero(tmp_path, capsys):
    rc = test_results.main(["summary", "--junit", str(tmp_path / "absent.xml")])
    assert rc == 0
    assert capsys.readouterr().out.strip()


# Regression tests for the adversarial review ----------------------------------

EVIL_DOCTYPE = (
    '<!DOCTYPE x [<!ENTITY e "BOOM">]>'
    '<testsuite name="python-3.9.25" tests="0" failures="0" '
    'errors="0" skipped="0"/>'
)


@pytest.mark.parametrize(
    "encoding", ["utf-16-le", "utf-16-be", "utf-16", "utf-32", "utf-32-le", "utf-32-be"]
)
def test_parse_refuses_non_utf8_before_parsing(encoding):
    # A non-UTF-8 document can smuggle markup past a raw-byte scan, and the
    # XML parser would sniff the encoding and parse it anyway. Refuse first.
    data = ('<?xml version="1.0"?>' + EVIL_DOCTYPE).encode(encoding)
    with pytest.raises(ValueError) as excinfo:
        test_results.parse_junit(data)
    assert "not well-formed" not in str(excinfo.value)


def test_parse_refuses_utf16_declaration_before_parsing():
    data = (
        '<?xml version="1.0" encoding="utf-16"?>' + EVIL_DOCTYPE
    ).encode("utf-16")
    with pytest.raises(ValueError) as excinfo:
        test_results.parse_junit(data)
    assert "not well-formed" not in str(excinfo.value)


def test_parse_refuses_latin1_declaration_before_parsing():
    # Latin-1 bytes that are not valid UTF-8, naming their own encoding.
    data = (
        '<?xml version="1.0" encoding="latin-1"?>'
        '<testsuite name="python-3.9.25" tests="0" failures="0" '
        'errors="0" skipped="0"><!-- caf\xe9 --></testsuite>'
    ).encode("latin-1")
    with pytest.raises(ValueError) as excinfo:
        test_results.parse_junit(data)
    assert "not well-formed" not in str(excinfo.value)


def test_parse_accepts_utf8_bom():
    parsed = test_results.parse_junit(b"\xef\xbb\xbf" + _wrap(_suite()))
    assert parsed["python"] == "3.9.25"
    assert parsed["passed"] == 3


def test_job_summary_still_renders_inconsistent_counts():
    # The summary table is a convenience view: it renders what the
    # file says, even when the counts don't add up.
    parsed = test_results.parse_junit(_suite(tests=1, failures=1, skipped=1,
                                             failing=(("tests/test_alpha.py", "test_one"),)))
    table = test_results.render_job_summary(parsed)
    assert "3.9.25" in table


# CI wiring ------------------------------------------------------------------
#
# Restored from the deleted publisher suite: the test job writes JUnit XML
# and publishes this module's table to the step summary, always. A helper
# over the workflow text, so a mutated copy proves it fails when removed.


def _check_ci_test_job_publishes_results(workflow: str) -> None:
    job = workflow[workflow.index("\n  test:\n"):workflow.index("\n  evidence:\n")]
    for needle in (
        "--junitxml=junit.xml",
        "junit_suite_name=python-",
        "scripts/test_results.py summary",
        '"$GITHUB_STEP_SUMMARY"',
    ):
        assert needle in job, needle
    step = job[job.index("- name: Test results summary"):]
    step = step.split("\n      - ", 1)[0]
    assert "if: always()" in step
    assert "GITHUB_STEP_SUMMARY" in step


def test_ci_test_job_writes_junit_and_publishes_the_summary():
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    _check_ci_test_job_publishes_results(workflow)
