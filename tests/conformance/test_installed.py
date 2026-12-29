"""Tests for the conformance ``installed`` key and pre-cleaned hostile text.

A small test-only module reads ``ctx.installed()``; hostile variants
clean their feed text before returning it, like a module that keeps
sanitised facts in its state file.
"""

import json
import re
import unicodedata
from datetime import datetime, timezone

import checks
import harness
import pytest

from housesitter import sdk
from housesitter.core.store import FileStore


class InstalledProbe(sdk.Module):
    """Test-only reader of other modules' versions."""

    id = "installed_probe"
    title = "Installed probe (test only)"
    version = "0.1.0"
    config = {}
    http_allow = ()
    reads_installed = True
    commands = (
        sdk.Command(
            name="read",
            handler="read",
            description="Read installed versions from other modules.",
            fields=(
                sdk.Field("data.modules[]", "string"),
                sdk.Field("data.titles[]", "string", untrusted=True),
                sdk.Field("data.models[]", "string"),
                sdk.Field("data.versions[]", "string"),
                sdk.Field("data.counts[]", "integer"),
                sdk.Field("data.problems[]", "string"),
                sdk.Field("data.stamps[]", "string"),
            ),
        ),
    )

    def read(self, ctx, params):
        from housesitter.core.activity import format_stamp

        modules = []
        titles = []
        models = []
        versions = []
        counts = []
        problems = []
        stamps = []
        for entry in ctx.installed():
            for row in entry.versions:
                modules.append(entry.module_id)
                titles.append(row.title)
                models.append(row.model)
                versions.append(row.version)
                counts.append(row.count)
                problems.append(entry.problem or "none")
                stamps.append(
                    format_stamp(entry.collected_at)
                    if entry.collected_at is not None
                    else None
                )
        return sdk.Result(
            data={
                "modules": modules,
                "titles": titles,
                "models": models,
                "versions": versions,
                "counts": counts,
                "problems": problems,
                "stamps": stamps,
            }
        )


def _probe_manifest(cases, installed=None):
    manifest = {
        "config": {},
        "secrets": {},
        "spec": "tests/conformance/demo_module/SPEC.md",
        "cases": cases,
    }
    if installed is not None:
        manifest["installed"] = installed
    return manifest


def _read_case():
    return {
        "name": "read-typical",
        "fixture": "typical",
        "command": "read",
        "routes": [
            {
                "method": "GET",
                "path": "/unused-example",
                "status": 200,
                "body": "{}",
            }
        ],
        "expect": "ok",
    }


def _session_for(module_cls, manifest, tmp_path, name="case"):
    """Write the manifest, validate it, and build a session for it."""
    fdir = tmp_path / f"fdir_{name}"
    fdir.mkdir(exist_ok=True)
    (fdir / "conformance.json").write_text(json.dumps(manifest))
    loaded = harness.load_manifest(module_cls.id, fdir)
    session = harness.CaseSession(module_cls, loaded, tmp_path / name, fdir)
    return session, loaded, fdir


def test_rows_arrive_as_written(tmp_path):
    installed = {
        "beta_mod": [
            {"title": "Beta Suite", "version": None, "count": 3},
        ],
        "alpha_mod": [
            {"title": "Alpha App", "model": "A1", "version": "1.2.3", "count": 2},
            {"title": "Alpha Plugin", "version": "4.5", "count": 1},
        ],
    }
    session, _, _ = _session_for(
        InstalledProbe, _probe_manifest([_read_case()], installed), tmp_path
    )
    run = session.run_case("read-typical")
    assert run.outcome.exit_code == 0
    data = run.outcome.envelope["data"]
    assert data["modules"] == ["alpha_mod", "alpha_mod", "beta_mod"]
    assert data["titles"] == ["Alpha App", "Alpha Plugin", "Beta Suite"]
    assert data["models"] == ["A1", None, None]
    assert data["versions"] == ["1.2.3", "4.5", None]
    assert data["counts"] == [2, 1, 3]
    assert data["problems"] == ["none", "none", "none"]
    for stamp in data["stamps"]:
        moment = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )
        age = (datetime.now(timezone.utc) - moment).total_seconds()
        assert 0 <= age < 600


def test_saves_are_written_before_the_first_command(tmp_path):
    installed = {
        "alpha_mod": [{"title": "Alpha App", "model": "A1", "version": "1", "count": 1}],
    }
    session, _, _ = _session_for(
        InstalledProbe, _probe_manifest([_read_case()], installed), tmp_path
    )
    store = FileStore("alpha_mod", env=session.env)
    page = store.list("versions", limit=1)
    assert page.total == 1
    saved = store.load(page.items[0].id)
    assert saved["data"]["versions"] == installed["alpha_mod"]
    datetime.strptime(saved["collected_at"], "%Y-%m-%dT%H:%M:%SZ")


def test_manifest_without_the_key_behaves_as_before(tmp_path):
    session, loaded, fdir = _session_for(
        InstalledProbe, _probe_manifest([_read_case()]), tmp_path
    )
    assert session.stub_classes == []
    assert [entry.id for entry in session.run_registry.modules] == ["installed_probe"]
    run = session.run_case("read-typical")
    assert run.outcome.exit_code == 0
    assert run.outcome.envelope["data"]["titles"] == []
    config = json.loads(session.config_path.read_text(encoding="utf-8"))
    assert set(config["modules"]) == {"installed_probe"}
    assert harness.planted_strings(loaded, fdir) == set()
    assert harness.installed_strings(loaded.get("installed")) == []


def test_empty_installed_behaves_as_before(tmp_path):
    session, _, _ = _session_for(
        InstalledProbe, _probe_manifest([_read_case()], {}), tmp_path
    )
    assert session.stub_classes == []
    run = session.run_case("read-typical")
    assert run.outcome.envelope["data"]["titles"] == []


def test_stubs_never_count_as_modules_under_test(tmp_path):
    installed = {
        "alpha_mod": [{"title": "Alpha App", "version": "1", "count": 1}],
    }
    session, _, _ = _session_for(
        InstalledProbe, _probe_manifest([_read_case()], installed), tmp_path
    )
    under_test = [cls.id for cls, _ in harness.modules_under_test()]
    assert "alpha_mod" not in under_test
    assert [entry.id for entry in session.registry.modules] == ["installed_probe"]
    assert sorted(entry.id for entry in session.run_registry.modules) == [
        "alpha_mod",
        "installed_probe",
    ]
    assert checks.check_names(InstalledProbe).problems == []


def test_installed_text_is_harvested_like_fixture_text(tmp_path):
    planted = "PLANTED-SECRET-installed-row-1"
    installed = {
        "alpha_mod": [
            {"title": f"Alpha {planted}", "version": "Distinctive Title 7", "count": 1},
        ],
    }
    _, loaded, fdir = _session_for(
        InstalledProbe, _probe_manifest([_read_case()], installed), tmp_path
    )
    found = harness.planted_strings(loaded, fdir)
    assert f"Alpha {planted}" in found
    assert "Distinctive Title 7" in harness.upstream_string_leaves(loaded, fdir)
    case = loaded["cases"][0]
    assert "Distinctive Title 7" in harness.case_string_leaves(
        case, fdir, loaded["installed"]
    )
    assert "Distinctive Title 7" not in harness.case_string_leaves(case, fdir)


def test_secret_leaked_from_installed_is_caught(tmp_path):
    planted = "PLANTED-SECRET-installed-row-2"
    installed = {
        "alpha_mod": [{"title": planted, "version": "1", "count": 1}],
    }
    session, loaded, fdir = _session_for(
        InstalledProbe, _probe_manifest([_read_case()], installed), tmp_path
    )
    bad = session.run_case("read-typical")
    found = harness.planted_strings(loaded, fdir)
    assert planted in found
    assert checks.check_secrets(bad, found).problems != []

    clean_session, clean_loaded, clean_dir = _session_for(
        InstalledProbe,
        _probe_manifest(
            [_read_case()],
            {"alpha_mod": [{"title": "Alpha App", "version": "1", "count": 1}]},
        ),
        tmp_path,
        name="clean",
    )
    good = clean_session.run_case("read-typical")
    clean_found = harness.planted_strings(clean_loaded, clean_dir)
    assert checks.check_secrets(good, clean_found).problems == []


def _good_row():
    return {"title": "Alpha App", "model": "A1", "version": "1.2.3", "count": 2}


BAD_INSTALLED = [
    ("not-an-object", ["alpha_mod"]),
    ("id-with-space", {"bad id": []}),
    ("id-empty", {"": []}),
    ("id-uppercase", {"Alpha": []}),
    ("id-reserved", {"housesitter": []}),
    ("id-under-test", {"installed_probe": []}),
    ("id-too-long", {"a" * 44: []}),
    ("rows-not-a-list", {"alpha_mod": {}}),
    ("too-many-rows", {"alpha_mod": [_good_row()] * 501}),
    ("row-not-an-object", {"alpha_mod": ["title"]}),
    ("row-none", {"alpha_mod": [None]}),
    (
        "row-unknown-key",
        {"alpha_mod": [{**_good_row(), "mac": "02:00:00:00:00:01"}]},
    ),
    ("row-missing-title", {"alpha_mod": [{"version": "1", "count": 1}]}),
    ("row-missing-version", {"alpha_mod": [{"title": "T", "count": 1}]}),
    ("row-missing-count", {"alpha_mod": [{"title": "T", "version": "1"}]}),
    ("row-title-int", {"alpha_mod": [{"title": 42, "version": "1", "count": 1}]}),
    ("row-title-null", {"alpha_mod": [{"title": None, "version": "1", "count": 1}]}),
    ("row-model-int", {"alpha_mod": [{**_good_row(), "model": 42}]}),
    ("row-version-int", {"alpha_mod": [{**_good_row(), "version": 42}]}),
    ("row-count-str", {"alpha_mod": [{**_good_row(), "count": "1"}]}),
    ("row-count-null", {"alpha_mod": [{**_good_row(), "count": None}]}),
    ("row-count-zero", {"alpha_mod": [{**_good_row(), "count": 0}]}),
    ("row-count-negative", {"alpha_mod": [{**_good_row(), "count": -1}]}),
    ("row-count-bool", {"alpha_mod": [{**_good_row(), "count": True}]}),
    ("row-count-float", {"alpha_mod": [{**_good_row(), "count": 1.5}]}),
]


@pytest.mark.parametrize(
    "installed", [item[1] for item in BAD_INSTALLED],
    ids=[item[0] for item in BAD_INSTALLED],
)
def test_bad_installed_is_refused(tmp_path, installed):
    fdir = tmp_path / "fdir_bad"
    fdir.mkdir()
    (fdir / "conformance.json").write_text(
        json.dumps(_probe_manifest([_read_case()], installed))
    )
    with pytest.raises(ValueError, match="installed"):
        harness.load_manifest("installed_probe", fdir)


def test_session_rejects_an_unvalidated_bad_block(tmp_path):
    manifest = _probe_manifest(
        [_read_case()], {"alpha_mod": [{"title": "T", "count": 1}]}
    )
    with pytest.raises(ValueError, match="installed"):
        harness.CaseSession(InstalledProbe, manifest, tmp_path / "raw", tmp_path)


DIRTY_TITLE = "Security\u202e Update   for Home-Example"


def _clean_text(title):
    """Clean feed text the way a state-keeping module does before storing."""
    cleaned = "".join(
        char
        for char in title
        if unicodedata.category(char) not in ("Cc", "Cf", "Cs")
    )
    return re.sub(r"\s+", " ", cleaned).strip()[:64].strip()


class CleanProbe(sdk.Module):
    """Returns its feed's dirty title cleaned, in an untrusted field."""

    id = "clean_probe"
    title = "Clean probe (test only)"
    version = "0.1.0"
    config = {"base_url": sdk.Setting(type="string", default="http://192.0.2.10")}
    http_allow = (sdk.Allow("GET", r"/api/title-example"),)
    commands = (
        sdk.Command(
            name="read",
            handler="read",
            description="Read a title.",
            fields=(sdk.Field("data.title", "string", untrusted=True),),
        ),
    )

    def read(self, ctx, params):
        with ctx.http(ctx.config["base_url"]) as session:
            payload = session.get("/api/title-example").json()
        title = payload.get("title")
        if not isinstance(title, str):
            title = ""
        return sdk.Result(data={"title": _clean_text(title)})


class DropProbe(CleanProbe):
    """Fetches the dirty title but drops it."""

    id = "drop_probe"

    def read(self, ctx, params):
        with ctx.http(ctx.config["base_url"]) as session:
            session.get("/api/title-example")
        return sdk.Result(data={"title": "Fixed Title"})


class WrongFieldProbe(sdk.Module):
    """Emits the cleaned title only in a trusted field."""

    id = "wrong_field_probe"
    title = "Wrong field probe (test only)"
    version = "0.1.0"
    config = {"base_url": sdk.Setting(type="string", default="http://192.0.2.10")}
    http_allow = (sdk.Allow("GET", r"/api/title-example"),)
    commands = (
        sdk.Command(
            name="read",
            handler="read",
            description="Read a title.",
            fields=(
                sdk.Field("data.title", "string"),
                sdk.Field("data.note", "string", untrusted=True),
            ),
        ),
    )

    def read(self, ctx, params):
        with ctx.http(ctx.config["base_url"]) as session:
            payload = session.get("/api/title-example").json()
        title = payload.get("title")
        if not isinstance(title, str):
            title = ""
        return sdk.Result(data={"title": _clean_text(title), "note": "ok"})


class XmlCleanProbe(sdk.Module):
    """Returns a dirty XML element's text cleaned, in an untrusted field."""

    id = "xml_clean_probe"
    title = "XML clean probe (test only)"
    version = "0.1.0"
    config = {"base_url": sdk.Setting(type="string", default="http://192.0.2.10")}
    http_allow = (sdk.Allow("GET", r"/api/title-example"),)
    commands = (
        sdk.Command(
            name="read",
            handler="read",
            description="Read a title.",
            fields=(sdk.Field("data.title", "string", untrusted=True),),
        ),
    )

    def read(self, ctx, params):
        with ctx.http(ctx.config["base_url"]) as session:
            text = session.get("/api/title-example").body.decode("utf-8")
        match = re.search(r"<title>(.*)</title>", text)
        title = match.group(1) if match else ""
        return sdk.Result(data={"title": _clean_text(title)})


class InstalledCleanProbe(sdk.Module):
    """Returns a dirty installed row's title cleaned, in an untrusted field."""

    id = "installed_clean_probe"
    title = "Installed clean probe (test only)"
    version = "0.1.0"
    config = {}
    http_allow = ()
    reads_installed = True
    commands = (
        sdk.Command(
            name="read",
            handler="read",
            description="Read a title.",
            fields=(sdk.Field("data.title", "string", untrusted=True),),
        ),
    )

    def read(self, ctx, params):
        titles = [
            row.title for entry in ctx.installed() for row in entry.versions
        ]
        first = titles[0] if titles else ""
        return sdk.Result(data={"title": _clean_text(first)})


def _hostile_manifest(body, installed=None):
    manifest = {
        "config": {"base_url": "http://127.0.0.1:{port}"},
        "secrets": {},
        "spec": "tests/conformance/demo_module/SPEC.md",
        "cases": [
            {
                "name": "read-hostile",
                "fixture": "hostile",
                "command": "read",
                "routes": [
                    {
                        "method": "GET",
                        "path": "/api/title-example",
                        "status": 200,
                        "body": body,
                    }
                ],
                "expect": "ok",
            }
        ],
    }
    if installed is not None:
        manifest["installed"] = installed
    return manifest


def _hostile_result(module_cls, manifest, tmp_path):
    session, loaded, fdir = _session_for(module_cls, manifest, tmp_path)
    run = session.run_case("read-hostile")
    assert run.outcome.exit_code == 0
    result = checks.check_hostile_names(
        run,
        require_dirty=True,
        case=run.case,
        fixture_dir=fdir,
        installed=loaded.get("installed"),
    )
    return run, result


def test_module_that_cleans_its_text_passes(tmp_path):
    body = json.dumps({"title": DIRTY_TITLE})
    run, result = _hostile_result(
        CleanProbe, _hostile_manifest(body), tmp_path
    )
    assert run.raw_results[0].data["title"] == "Security Update for Home-Example"
    assert result.problems == []
    # Without the fixtures the same run is vacuous: nothing raw is dirty.
    assert checks.check_hostile_names(run, require_dirty=True).problems != []


def test_module_that_drops_the_dirty_string_fails(tmp_path):
    body = json.dumps({"title": DIRTY_TITLE})
    _, result = _hostile_result(DropProbe, _hostile_manifest(body), tmp_path)
    assert any("vacuous" in problem for problem in result.problems)


def test_dirty_text_only_in_a_trusted_field_fails(tmp_path):
    body = json.dumps({"title": DIRTY_TITLE})
    _, result = _hostile_result(
        WrongFieldProbe, _hostile_manifest(body), tmp_path
    )
    assert any("vacuous" in problem for problem in result.problems)


def test_dirty_xml_element_text_cleaned_passes(tmp_path):
    body = f"<feed><title>{DIRTY_TITLE}</title></feed>"
    _, result = _hostile_result(XmlCleanProbe, _hostile_manifest(body), tmp_path)
    assert result.problems == []


def test_dirty_installed_row_cleaned_passes(tmp_path):
    installed = {
        "alpha_mod": [{"title": DIRTY_TITLE, "version": "1", "count": 1}],
    }
    manifest = _probe_manifest([_read_case()], installed)
    manifest["cases"][0]["fixture"] = "hostile"
    manifest["cases"][0]["name"] = "read-hostile"
    session, loaded, fdir = _session_for(
        InstalledCleanProbe, manifest, tmp_path
    )
    run = session.run_case("read-hostile")
    assert run.outcome.exit_code == 0
    result = checks.check_hostile_names(
        run,
        require_dirty=True,
        case=run.case,
        fixture_dir=fdir,
        installed=loaded.get("installed"),
    )
    assert result.problems == []
    without = checks.check_hostile_names(
        run, require_dirty=True, case=run.case, fixture_dir=fdir
    )
    assert any("vacuous" in problem for problem in without.problems)
