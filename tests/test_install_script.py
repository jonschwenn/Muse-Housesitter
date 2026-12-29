"""Hermetic installer tests with temporary homes and fake system tools.

Dry-run tests check plans without executing sudo. Partial real installs
execute only the two home setup commands, then refuse venv creation.
Full real installs execute the home setup commands and then stand a stub
binary in for the venv and pip build, which the lab cannot perform, and
check the closing summary. Real upgrades stop before the pip build and
use a pre-planted stub binary; uninstall executes only allow-listed
removals under the temporary system root. No real sudo or network is
used. The real venv/pip build and privileged ownership changes remain
untested.
"""

from __future__ import annotations

import os
import shlex
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "install" / "install.sh"

USER = "alice"


def write_shim(path, body):
    # type: (Path, str) -> None
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


@pytest.fixture
def lab(tmp_path, monkeypatch):
    shim = tmp_path / "shim" / "bin"
    shim.mkdir(parents=True)
    root = tmp_path / "root"
    home = tmp_path / "home" / USER
    home.mkdir(parents=True)
    sudo_log = tmp_path / "sudo.log"
    sudo_log.write_text("", encoding="utf-8")
    systemctl_log = tmp_path / "systemctl.log"
    systemctl_log.write_text("", encoding="utf-8")
    sleep_log = tmp_path / "sleep.log"
    sleep_log.write_text("", encoding="utf-8")

    write_shim(
        shim / "sudo",
        'printf "%s\\n" "$*" >> "$FAKE_SUDO_LOG"\n'
        'if [ "${FAKE_SUDO_FAIL_RESTART:-0}" = "1" ]; then\n'
        '  case "$*" in\n'
        '    "systemctl restart housesitter-serve") exit 1 ;;\n'
        "  esac\n"
        "fi\n"
        # Real sudo install reads its piped input; a fake that exits
        # first breaks the pipe at random under pipefail.
        'case " $* " in *" /dev/stdin "*) cat >/dev/null ;; esac\n'
        "exit 0\n",
    )
    write_shim(
        shim / "id",
        'known="${FAKE_USER:-alice}"\n'
        'if [ "$1" = "-u" ] && [ $# -eq 1 ]; then echo "${FAKE_EUID:-1000}"; exit 0; fi\n'
        'if [ "$1" = "-un" ] && [ $# -eq 1 ]; then echo "${FAKE_INVOKER:-owner}"; exit 0; fi\n'
        'if [ "$1" = "-u" ] && [ "$2" = "$known" ]; then echo "${FAKE_UID:-1000}"; exit 0; fi\n'
        'if [ "$1" = "-nG" ] && [ "$2" = "$known" ]; then\n'
        '  echo "${FAKE_GROUPS:-alice}"; exit 0\n'
        "fi\n"
        'if [ "$1" = "-gn" ] && [ "$2" = "$known" ]; then echo "$known"; exit 0; fi\n'
        "exit 1\n",
    )
    write_shim(
        shim / "getent",
        'if [ "$1" = "passwd" ] && [ "$2" = "${FAKE_USER:-alice}" ]; then\n'
        '  printf "%s:x:%s:%s::%s:/bin/bash\\n" "$2" "${FAKE_UID:-1000}" \\\n'
        '    "${FAKE_UID:-1000}" "$FAKE_HOME"\n'
        "  exit 0\n"
        "fi\n"
        "exit 2\n",
    )
    # systemctl: log every call. is-active prints a state word and exits
    # 0 only for "active", like the real one. FAKE_SYSTEMCTL_STATES, when
    # set, is a comma-separated cycle of answers, one word per is-active
    # call; otherwise FAKE_SYSTEMCTL_ACTIVE=1 answers "active" and
    # anything else answers "inactive".
    write_shim(
        shim / "systemctl",
        'printf "%s\\n" "$*" >> "$FAKE_SYSTEMCTL_LOG"\n'
        'if [ "$1" = "is-active" ]; then\n'
        '  if [ -n "${FAKE_SYSTEMCTL_STATES:-}" ]; then\n'
        '    seq_file="${FAKE_SYSTEMCTL_LOG}.idx"\n'
        '    idx=$(cat "$seq_file" 2>/dev/null || echo 0)\n'
        '    case "$idx" in "" | *[!0-9]*) idx=0 ;; esac\n'
        '    count=1; rest="$FAKE_SYSTEMCTL_STATES"\n'
        '    while [ "${rest#*,}" != "$rest" ]; do\n'
        '      count=$((count + 1)); rest="${rest#*,}"\n'
        "    done\n"
        '    pick=$((idx % count))\n'
        '    rest="$FAKE_SYSTEMCTL_STATES"\n'
        '    while [ "$pick" -gt 0 ]; do\n'
        '      rest="${rest#*,}"; pick=$((pick - 1))\n'
        "    done\n"
        '    word="${rest%%,*}"\n'
        '    echo $((idx + 1)) > "$seq_file"\n'
        '    printf "%s\\n" "$word"\n'
        '    [ "$word" = "active" ] && exit 0 || exit 3\n'
        "  fi\n"
        '  if [ "${FAKE_SYSTEMCTL_ACTIVE:-0}" = "1" ]; then\n'
        '    printf "active\\n"; exit 0\n'
        "  else\n"
        '    printf "inactive\\n"; exit 3\n'
        "  fi\n"
        "fi\n"
        "exit 0\n",
    )

    # sleep: instant, but logged, so the stays-up polls stay fast and
    # their count is observable.
    write_shim(
        shim / "sleep",
        'printf "%s\\n" "$*" >> "$FAKE_SLEEP_LOG"\n'
        "exit 0\n",
    )

    # ss: log the query; print FAKE_SS_OUTPUT (a listener) if set; fail
    # when FAKE_SS_FAIL=1, as a missing or broken ss would; print
    # FAKE_SS_STDERR to stderr (real ss can do that and still exit 0).
    write_shim(
        shim / "ss",
        'printf "%s\\n" "$*" >> "$FAKE_SS_LOG"\n'
        'if [ "${FAKE_SS_FAIL:-0}" = "1" ]; then exit 1; fi\n'
        'if [ -n "${FAKE_SS_STDERR:-}" ]; then printf "%s\\n" "$FAKE_SS_STDERR" >&2; fi\n'
        'if [ -n "${FAKE_SS_OUTPUT:-}" ]; then printf "%s\\n" "$FAKE_SS_OUTPUT"; fi\n'
        "exit 0\n",
    )

    env = {
        "PATH": str(shim) + os.pathsep + os.environ["PATH"],
        "FAKE_SS_LOG": str(tmp_path / "ss.log"),
        "HOUSESITTER_TEST_ROOT": str(root),
        "FAKE_USER": USER,
        "FAKE_HOME": str(home),
        "FAKE_SUDO_LOG": str(sudo_log),
        "FAKE_SYSTEMCTL_LOG": str(systemctl_log),
        "FAKE_SLEEP_LOG": str(sleep_log),
        "FAKE_SYSTEMCTL_STATES": "",
        "FAKE_SUDO_FAIL_RESTART": "0",
        "FAKE_UID": "1000",
        "FAKE_EUID": "1000",
        "FAKE_GROUPS": USER,
        # Pin the ss stand-in's knobs so inherited settings cannot leak in.
        "FAKE_SS_OUTPUT": "",
        "FAKE_SS_STDERR": "",
        "FAKE_SS_FAIL": "0",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return {
        "root": root,
        "home": home,
        "sudo_log": sudo_log,
        "systemctl_log": systemctl_log,
        "sleep_log": sleep_log,
        "ss_log": tmp_path / "ss.log",
    }


def run_script(*argv, stdin=""):
    # type: (*str, str) -> subprocess.CompletedProcess
    return subprocess.run(
        ["bash", str(SCRIPT), *argv],
        input=stdin,
        capture_output=True,
        text=True,
        timeout=60,
    )


def sudo_calls(lab):
    # type: (dict) -> str
    return lab["sudo_log"].read_text(encoding="utf-8")


def is_active_calls(lab):
    # type: (dict) -> int
    lines = lab["systemctl_log"].read_text(encoding="utf-8").splitlines()
    return sum(1 for line in lines if line.startswith("is-active"))


def sleep_calls(lab):
    # type: (dict) -> list
    return lab["sleep_log"].read_text(encoding="utf-8").splitlines()


def test_help_and_no_args():
    assert run_script("-h").returncode == 0
    assert "Usage:" in run_script("-h").stdout
    assert run_script("install", "--help").returncode == 0
    assert run_script().returncode != 0


def test_refuses_root(lab, monkeypatch):
    monkeypatch.setenv("FAKE_EUID", "0")
    proc = run_script("install", "--run-as", USER, "--dry-run")
    assert proc.returncode != 0
    assert proc.stderr.startswith("install.sh: ")
    assert "root" in proc.stderr


@pytest.mark.parametrize("name", ["Root", "a b", "-x", "x" * 33, "root"])
def test_rejects_bad_run_as(lab, name):
    proc = run_script("install", "--run-as", name, "--dry-run")
    assert proc.returncode != 0
    assert proc.stderr.startswith("install.sh: ")


def test_rejects_unknown_user(lab, monkeypatch):
    monkeypatch.setenv("FAKE_USER", "someone-else")
    proc = run_script("install", "--run-as", "ghost", "--dry-run")
    assert proc.returncode != 0
    assert proc.stderr.startswith("install.sh: ")


def test_install_dry_run_changes_nothing(lab):
    home = lab["home"]
    proc = run_script("install", "--run-as", USER, "--with-dashboard", "--dry-run")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert "would run: sudo python3 -m venv" in out
    assert "pip install --no-cache-dir" in out
    assert USER in out  # the sudo -u account setup is planned
    assert "config.json" in out
    assert "unifi_password" in out  # the hand-made secret step is named
    assert "install-commands --exec" in out
    assert "--no-restart-hint" in out
    assert "would run: sudo install -o root -g root -m 644 <rendered unit>" in out
    assert "would run: sudo systemctl daemon-reload" in out
    assert "next step: sudo systemctl enable --now housesitter-serve" in out
    assert "next step: sudo systemctl restart musegadget" in out
    assert "warning: restarting musegadget stops any command" in out
    assert out.splitlines()[-1] == "dry run: nothing was changed"
    assert sudo_calls(lab) == ""
    assert not (lab["root"] / "opt").exists()
    assert not (home / ".config").exists()


def test_install_dry_run_shows_commands_dir_creation(lab):
    root = lab["root"]
    commands_d = root / "etc" / "musegadget" / "commands.d"
    expected = (
        f"would create: {commands_d} "
        "(owner root, mode 755; install-commands creates it)"
    )
    missing = run_script("install", "--run-as", USER, "--dry-run")
    assert missing.returncode == 0, missing.stderr
    assert expected in missing.stdout
    assert missing.stdout.index("would create: ") < missing.stdout.index(
        "install-commands --exec"
    )
    commands_d.mkdir(parents=True)
    present = run_script("install", "--run-as", USER, "--dry-run")
    assert present.returncode == 0, present.stderr
    assert "would create: " not in present.stdout
    assert "install-commands --exec" in present.stdout


@pytest.mark.parametrize("kind", ["symlink", "broken-symlink", "file"])
@pytest.mark.parametrize("command", ["install", "upgrade"])
def test_bad_commands_dir_refused_before_anything_installs(lab, kind, command):
    root = lab["root"]
    parent = root / "etc" / "musegadget"
    parent.mkdir(parents=True)
    path = parent / "commands.d"
    if kind == "symlink":
        real = root / "elsewhere.d"
        real.mkdir()
        path.symlink_to(real)
    elif kind == "broken-symlink":
        path.symlink_to(root / "nowhere.d")
    else:
        path.write_text("", encoding="utf-8")
    if command == "upgrade":
        (root / "opt" / "housesitter").mkdir(parents=True)
        proc = run_script("upgrade", "--dry-run")
    else:
        proc = run_script("install", "--run-as", USER, "--dry-run")
    assert proc.returncode != 0
    assert f"{path} is not a real directory" in proc.stderr
    assert "would run:" not in proc.stdout


def _fake_sdk(root, source):
    pkg = (root / "opt" / "musegadget" / "venv" / "lib" / "python3.11"
           / "site-packages" / "musegadget")
    pkg.mkdir(parents=True)
    (pkg / "service.py").write_text(source, encoding="utf-8")


def test_install_warns_when_sdk_missing(lab):
    proc = run_script("install", "--run-as", USER, "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert "Muse SDK not found in" in proc.stderr


def test_install_warns_when_sdk_predates_dropins(lab):
    _fake_sdk(lab["root"], "BUILTINS = ('system.run', 'file.write')\n")
    proc = run_script("install", "--run-as", USER, "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert "predates drop-in commands" in proc.stderr
    assert "Muse SDK not found" not in proc.stderr


def test_install_quiet_when_sdk_supports_dropins(lab):
    _fake_sdk(
        lab["root"],
        'DEFAULT_COMMANDS_DIR = Path("/etc/musegadget/commands.d")\n',
    )
    proc = run_script("install", "--run-as", USER, "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert "Muse SDK not found" not in proc.stderr
    assert "predates drop-in commands" not in proc.stderr


def test_install_repeats_old_sdk_as_a_next_step_before_restart(lab):
    # First-install feedback: the up-front warning scrolled away. Say it
    # again, plainly, with the next steps and before the drop-ins land.
    _fake_sdk(lab["root"], "BUILTINS = ('system.run', 'file.write')\n")
    proc = run_script("install", "--run-as", USER, "--dry-run")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    line = "next step: update the Muse SDK first (re-run its install.sh)"
    assert line in out
    assert out.index("next step: as alice, create") < out.index(line)
    assert out.index(line) < out.index("install-commands --exec")
    assert out.index(line) < out.index("next step: sudo systemctl restart musegadget")
    assert sudo_calls(lab) == ""


# A stand-in installed binary for real (not dry) runs: the sudo shim
# runs no pip build, so a stub supplies install-commands output and the
# version line. Upgrades pre-plant it; installs plant it when the venv
# step runs (see installing_lab).
SUCCESS_STUB_BODY = (
    '#!/bin/sh\n'
    'if [ "$1" = "install-commands" ]; then\n'
    '  echo "installed housesitter.describe.json"\n'
    '  echo "installed housesitter.doctor.json"\n'
    '  echo "installed housesitter.unifi_wifi.get.json"\n'
    '  echo "installed housesitter.unifi_wifi.snapshot.json"\n'
    '  echo "removed retired drop-in housesitter.note.json"\n'
    '  exit 0\n'
    'fi\n'
    'echo "housesitter 0.1.0"\n'
)


def write_stub_binary(binary, body=SUCCESS_STUB_BODY):
    # type: (Path, str) -> None
    binary.parent.mkdir(parents=True, exist_ok=True)
    binary.write_text(body, encoding="utf-8")
    binary.chmod(0o755)


def make_upgrade_stub(prefix):
    write_stub_binary(prefix / "bin" / "housesitter")


def write_serve_unit(root):
    unit = root / "etc" / "systemd" / "system"
    unit.mkdir(parents=True, exist_ok=True)
    (unit / "housesitter-serve.service").write_text(
        "[Service]\nUser=alice\nExecStart=/opt/housesitter/bin/housesitter serve\n",
        encoding="utf-8",
    )


def test_real_upgrade_puts_old_sdk_step_before_the_summary(lab):
    # A real (not dry) run: install-commands runs with --no-restart-hint
    # and prints no restart step; the summary owns the ending.
    make_upgrade_stub(lab["root"] / "opt" / "housesitter")
    _fake_sdk(lab["root"], "BUILTINS = ('system.run',)\n")
    proc = run_script("upgrade")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    line = "next step: update the Muse SDK first"
    assert line in out
    assert out.index(line) < out.index("done: upgrade complete")
    assert "restart with: sudo systemctl restart musegadget" not in out
    assert "not restarted: musegadget (run: sudo systemctl restart musegadget)" in out
    assert "would run:" not in out


def test_real_upgrade_summary_with_restarts(lab, monkeypatch):
    make_upgrade_stub(lab["root"] / "opt" / "housesitter")
    write_serve_unit(lab["root"])
    monkeypatch.setenv("FAKE_SYSTEMCTL_ACTIVE", "1")
    proc = run_script("upgrade", "--restart-musegadget")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert "installed housesitter.describe.json" in out
    assert "removed retired drop-in housesitter.note.json" in out
    assert out.splitlines()[-4:] == [
        "done: upgrade complete",
        "version: housesitter 0.1.0 -> housesitter 0.1.0",
        "drop-ins: installed 4, removed retired 1",
        "restarted: housesitter-serve, musegadget",
    ]
    assert "not restarted" not in out
    # The restart warning appears once, before the restart itself.
    assert out.count("warning: restarting musegadget stops any command") == 1
    # Both restarts ran (through sudo, so they land in the sudo log).
    privileged = sudo_calls(lab)
    assert "systemctl restart housesitter-serve" in privileged
    assert "systemctl restart musegadget" in privileged


def test_real_upgrade_summary_without_restarts(lab, monkeypatch):
    make_upgrade_stub(lab["root"] / "opt" / "housesitter")
    write_serve_unit(lab["root"])
    monkeypatch.setenv("FAKE_SYSTEMCTL_ACTIVE", "0")
    proc = run_script("upgrade")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert out.splitlines()[-6:] == [
        "done: upgrade complete",
        "version: housesitter 0.1.0 -> housesitter 0.1.0",
        "drop-ins: installed 4, removed retired 1",
        "housesitter-serve: not running; left stopped",
        "not restarted: musegadget (run: sudo systemctl restart musegadget)",
        "warning: restarting musegadget stops any command Muse is running right now",
    ]
    privileged = sudo_calls(lab)
    assert "systemctl restart housesitter-serve" not in privileged
    assert "systemctl restart musegadget" not in privileged


def test_real_upgrade_summary_without_unit(lab):
    make_upgrade_stub(lab["root"] / "opt" / "housesitter")
    proc = run_script("upgrade")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert out.splitlines()[-5:] == [
        "done: upgrade complete",
        "version: housesitter 0.1.0 -> housesitter 0.1.0",
        "drop-ins: installed 4, removed retired 1",
        "not restarted: musegadget (run: sudo systemctl restart musegadget)",
        "warning: restarting musegadget stops any command Muse is running right now",
    ]


STALE_STUB_BODY = (
    '#!/bin/sh\n'
    'if [ "$1" = "install-commands" ]; then\n'
    '  echo "installed housesitter.describe.json"\n'
    # The real install-commands prints this to stdout (core/cli.py), so
    # install.sh shows it through with the installed lines.
    '  echo "warning: stale drop-in file housesitter.x.json is not '
    'generated; left in place"\n'
    '  exit 0\n'
    'fi\n'
    'echo "housesitter 0.1.0"\n'
)

FAILING_STUB_BODY = (
    '#!/bin/sh\n'
    'if [ "$1" = "install-commands" ]; then\n'
    # The retired drop-in is a directory, so the removal fails loudly.
    '  echo "housesitter: housesitter: config_invalid: could not remove '
    'retired drop-in housesitter.note.json" >&2\n'
    '  exit 1\n'
    'fi\n'
    'echo "housesitter 0.1.0"\n'
)


def test_real_upgrade_shows_stale_dropin_warning(lab):
    write_stub_binary(
        lab["root"] / "opt" / "housesitter" / "bin" / "housesitter",
        STALE_STUB_BODY,
    )
    proc = run_script("upgrade")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert (
        "warning: stale drop-in file housesitter.x.json is not generated; "
        "left in place"
    ) in out
    # The warning is shown through, not counted as an install.
    assert "drop-ins: installed 1\n" in out
    assert "done: upgrade complete" in out


def test_real_upgrade_failing_install_commands(lab):
    write_stub_binary(
        lab["root"] / "opt" / "housesitter" / "bin" / "housesitter",
        FAILING_STUB_BODY,
    )
    proc = run_script("upgrade")
    assert proc.returncode != 0
    assert (
        "could not remove retired drop-in housesitter.note.json"
    ) in proc.stderr
    assert "install-commands failed; fix the error above" in proc.stderr
    assert (
        "(for a retired drop-in, remove the file it names)"
    ) in proc.stderr
    assert "done:" not in proc.stdout
    assert "done:" not in proc.stderr


def test_upgrade_repeats_old_sdk_as_a_next_step(lab):
    make_installed_housesitter(lab["root"] / "opt" / "housesitter")
    _fake_sdk(lab["root"], "BUILTINS = ('system.run',)\n")
    proc = run_script("upgrade", "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert "next step: update the Muse SDK first" in proc.stdout


def test_install_notes_missing_sdk_after_install(lab):
    proc = run_script("install", "--run-as", USER, "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert "next step: install the Muse SDK (none found in" in proc.stdout
    assert "update the Muse SDK" not in proc.stdout


def test_install_no_sdk_note_when_sdk_supports_dropins(lab):
    _fake_sdk(lab["root"], 'DEFAULT = "/etc/musegadget/commands.d"\n')
    proc = run_script("install", "--run-as", USER, "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert "Muse SDK" not in proc.stdout


LISTENER = "LISTEN 0      5      0.0.0.0:8080      0.0.0.0:*"


@pytest.mark.parametrize("dashboard", [False, True])
def test_install_warns_when_status_port_is_listening(lab, monkeypatch, dashboard):
    monkeypatch.setenv("FAKE_SS_OUTPUT", LISTENER)
    argv = ["install", "--run-as", USER, "--dry-run"]
    if dashboard:
        argv.insert(3, "--with-dashboard")
    proc = run_script(*argv)
    assert proc.returncode == 0, proc.stderr
    assert "something already listens on port 8080; it may stop" in proc.stderr
    assert "housesitter.dashboard.port" in proc.stderr
    assert "-Hltn sport = :8080" in lab["ss_log"].read_text(encoding="utf-8")
    assert sudo_calls(lab) == ""
    assert not (lab["root"] / "opt").exists()


def test_install_quiet_when_status_port_is_free(lab):
    proc = run_script("install", "--run-as", USER, "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert "something already listens" not in proc.stderr
    assert "could not check" not in proc.stderr
    assert lab["ss_log"].read_text(encoding="utf-8").strip() == "-Hltn sport = :8080"


def test_install_notes_when_port_cannot_be_checked(lab, monkeypatch):
    monkeypatch.setenv("FAKE_SS_FAIL", "1")
    proc = run_script("install", "--run-as", USER, "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert "could not check whether port 8080 is free" in proc.stderr


@pytest.mark.parametrize(
    "stdout, stderr",
    [
        ("", "Cannot open netlink socket: Operation not permitted"),
        (LISTENER, "Cannot open netlink socket: Operation not permitted"),
        ("garbage that is not a listener row", ""),
    ],
    ids=["stderr-only", "stderr-and-listener", "unexpected-stdout"],
)
def test_failed_ss_that_exits_zero_is_not_a_free_port(lab, monkeypatch, stdout, stderr):
    # Real ss can print a diagnostic and still exit 0 with no rows.
    monkeypatch.setenv("FAKE_SS_OUTPUT", stdout)
    monkeypatch.setenv("FAKE_SS_STDERR", stderr)
    proc = run_script("install", "--run-as", USER, "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert "could not check whether port 8080 is free" in proc.stderr
    assert "something already listens" not in proc.stderr
    assert "Cannot open netlink" not in proc.stderr
    assert sudo_calls(lab) == ""


def _write_run_as_config(lab, text):
    config = lab["home"] / ".config" / "housesitter" / "config.json"
    config.parent.mkdir(parents=True)
    config.write_text(text, encoding="utf-8")


def test_port_check_uses_a_readable_run_as_config(lab, monkeypatch):
    _write_run_as_config(lab, '{"housesitter": {"dashboard": {"port": 9090}}}')
    monkeypatch.setenv("FAKE_SS_OUTPUT", LISTENER.replace("8080", "9090"))
    proc = run_script("install", "--run-as", USER, "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert "something already listens on port 9090" in proc.stderr
    assert "sport = :9090" in lab["ss_log"].read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[]",
        '{"housesitter": []}',
        '{"housesitter": {"dashboard": {"port": "9090"}}}',
        '{"housesitter": {"dashboard": {"port": true}}}',
        '{"housesitter": {"dashboard": {"port": 0}}}',
        '{"housesitter": {"dashboard": {"port": 65536}}}',
        '{"housesitter": {"dashboard": {"port": 1e400}}}',
        '{"housesitter": {"dashboard": {"port": NaN}}}',
        '{"housesitter": {"dashboard": {"port": 9090.0}}}',
        '{"housesitter": {"dashboard": {"port": ' + "9" * 5000 + "}}}",
        '{"housesitter": {"dashboard": {"port": "80; touch /tmp/x\\n"}}}',
    ],
    ids=["not-json", "list", "section-list", "string", "bool", "zero",
         "too-big", "inf", "nan", "float", "huge-int", "injection"],
)
def test_port_check_falls_back_to_default_on_a_bad_config(lab, text):
    _write_run_as_config(lab, text)
    proc = run_script("install", "--run-as", USER, "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert lab["ss_log"].read_text(encoding="utf-8").strip() == "-Hltn sport = :8080"


def test_port_check_ignores_an_oversized_config(lab):
    # Over config.py's 1 MiB cap: not read into memory, default port used.
    _write_run_as_config(
        lab,
        '{"housesitter": {"dashboard": {"port": 9090}}, "pad": "'
        + "x" * (1024 * 1024) + '"}',
    )
    proc = run_script("install", "--run-as", USER, "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert lab["ss_log"].read_text(encoding="utf-8").strip() == "-Hltn sport = :8080"


@pytest.mark.parametrize("deadline", ["real", "pass-through"])
def test_port_check_does_not_block_on_a_fifo_config(lab, deadline):
    # The run-as account may control its config: a FIFO there must not
    # hang the installer waiting for a writer. "pass-through" replaces
    # timeout(1) with a stand-in that runs the command with no deadline,
    # so the open itself must not block (the outer 20 s limit catches it).
    if deadline == "pass-through":
        write_shim(
            lab["home"].parents[1] / "shim" / "bin" / "timeout",
            'while [ $# -gt 0 ]; do\n'
            '  case "$1" in -k) shift 2 ;; -*) shift ;; [0-9]*) shift; break ;; *) break ;; esac\n'
            'done\n'
            'exec "$@"\n',
        )
    config = lab["home"] / ".config" / "housesitter" / "config.json"
    config.parent.mkdir(parents=True)
    os.mkfifo(str(config))
    proc = subprocess.run(
        ["bash", str(SCRIPT), "install", "--run-as", USER, "--dry-run"],
        capture_output=True, text=True, timeout=20,
    )
    assert proc.returncode == 0, proc.stderr
    assert lab["ss_log"].read_text(encoding="utf-8").strip() == "-Hltn sport = :8080"
    assert stat.S_ISFIFO(config.lstat().st_mode)


@pytest.mark.parametrize("target", ["/dev/zero", "/dev/null"])
def test_port_check_ignores_a_config_symlinked_to_a_device(lab, target):
    config = lab["home"] / ".config" / "housesitter" / "config.json"
    config.parent.mkdir(parents=True)
    config.symlink_to(target)
    proc = subprocess.run(
        ["bash", str(SCRIPT), "install", "--run-as", USER, "--dry-run"],
        capture_output=True, text=True, timeout=20,
    )
    assert proc.returncode == 0, proc.stderr
    assert lab["ss_log"].read_text(encoding="utf-8").strip() == "-Hltn sport = :8080"


def test_port_check_never_needs_sudo_to_read_config(lab):
    # Another account's config may be unreadable (Bookworm homes are 700):
    # the check reads only what this account can, and never via sudo.
    _write_run_as_config(lab, '{"housesitter": {"dashboard": {"port": 9090}}}')
    config = lab["home"] / ".config" / "housesitter" / "config.json"
    config.chmod(0)
    try:
        proc = run_script("install", "--run-as", USER, "--dry-run")
    finally:
        config.chmod(0o600)
    assert proc.returncode == 0, proc.stderr
    if os.geteuid() != 0:
        assert "sport = :8080" in lab["ss_log"].read_text(encoding="utf-8")
    assert sudo_calls(lab) == ""


def test_install_dry_run_restarts_musegadget_with_flag(lab):
    proc = run_script(
        "install", "--run-as", USER, "--dry-run", "--restart-musegadget"
    )
    assert proc.returncode == 0, proc.stderr
    assert "would run: sudo systemctl restart musegadget" in proc.stdout
    assert sudo_calls(lab) == ""


def test_install_refuses_existing_prefix(lab):
    (lab["root"] / "opt" / "housesitter").mkdir(parents=True)
    proc = run_script("install", "--run-as", USER, "--dry-run")
    assert proc.returncode != 0
    assert "upgrade" in proc.stderr


def test_upgrade_needs_an_install(lab):
    proc = run_script("upgrade", "--dry-run")
    assert proc.returncode != 0
    assert "install --run-as" in proc.stderr


def make_installed_housesitter(prefix):
    # type: (Path) -> None
    binary = prefix / "bin" / "housesitter"
    binary.parent.mkdir(parents=True)
    binary.write_text('#!/bin/sh\necho "housesitter 0.1.0"\n', encoding="utf-8")
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR)


def test_upgrade_dry_run(lab, monkeypatch):
    prefix = lab["root"] / "opt" / "housesitter"
    make_installed_housesitter(prefix)
    proc = run_script("upgrade", "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert "would run: sudo" in proc.stdout
    assert "pip install --no-cache-dir --upgrade" in proc.stdout
    assert "install-commands --exec" in proc.stdout
    assert "--no-restart-hint" in proc.stdout
    assert "next step: sudo systemctl restart musegadget" in proc.stdout
    # A dry run claims no version and no restart: it ends with the footer.
    assert "version:" not in proc.stdout
    assert "done: upgrade complete" not in proc.stdout
    assert proc.stdout.splitlines()[-1] == "dry run: nothing was changed"
    assert sudo_calls(lab) == ""


def test_upgrade_rerenders_unit_and_restarts_only_when_active(lab, monkeypatch):
    prefix = lab["root"] / "opt" / "housesitter"
    make_installed_housesitter(prefix)
    unit = lab["root"] / "etc" / "systemd" / "system"
    unit.mkdir(parents=True)
    (unit / "housesitter-serve.service").write_text(
        "[Service]\nUser=alice\nExecStart=/opt/housesitter/bin/housesitter serve\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("FAKE_SYSTEMCTL_ACTIVE", "1")
    active = run_script("upgrade", "--dry-run")
    assert active.returncode == 0, active.stderr
    assert "would run: sudo systemctl restart housesitter-serve" in active.stdout
    monkeypatch.setenv("FAKE_SYSTEMCTL_ACTIVE", "0")
    idle = run_script("upgrade", "--dry-run")
    assert idle.returncode == 0, idle.stderr
    assert "would run: sudo systemctl restart housesitter-serve" not in idle.stdout
    assert "left stopped" in idle.stdout
    assert sudo_calls(lab) == ""


def seed_uninstall_target(lab):
    prefix = lab["root"] / "opt" / "housesitter"
    make_installed_housesitter(prefix)
    unit_dir = lab["root"] / "etc" / "systemd" / "system"
    unit_dir.mkdir(parents=True)
    (unit_dir / "housesitter-serve.service").write_text(
        "[Service]\nUser=alice\n", encoding="utf-8"
    )
    dropins = lab["root"] / "etc" / "musegadget" / "commands.d"
    dropins.mkdir(parents=True)
    (dropins / "housesitter.unifi_wifi.snapshot.json").write_text("{}\n", encoding="utf-8")
    link_dir = lab["root"] / "usr" / "local" / "bin"
    link_dir.mkdir(parents=True)
    (link_dir / "housesitter").symlink_to(prefix / "bin" / "housesitter")


def test_uninstall_dry_run(lab):
    seed_uninstall_target(lab)
    root = lab["root"]
    proc = run_script("uninstall", "--dry-run")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert "would run: sudo systemctl stop housesitter-serve" in out
    assert "would run: sudo systemctl disable housesitter-serve" in out
    assert f"would run: sudo rm -f {root}/etc/systemd/system/housesitter-serve.service" in out
    assert "would run: sudo systemctl daemon-reload" in out
    assert "housesitter.unifi_wifi.snapshot.json" in out
    assert f"would run: sudo rm -f {root}/usr/local/bin/housesitter" in out
    assert f"would run: sudo rm -rf {root}/opt/housesitter" in out
    assert "reminder: delete the View Only UniFi account" in out
    assert sudo_calls(lab) == ""
    # Dry-run changed nothing: every seeded path is still there.
    assert (root / "opt" / "housesitter").is_dir()
    assert (root / "etc" / "systemd" / "system" / "housesitter-serve.service").exists()
    assert (root / "usr" / "local" / "bin" / "housesitter").is_symlink()


def test_uninstall_purge_needs_user_and_flag(lab):
    assert run_script("uninstall", "--purge", "--dry-run").returncode != 0
    assert run_script("uninstall", "--run-as", USER, "--dry-run").returncode != 0


def test_uninstall_purge_runs_as_the_run_as_account(lab):
    # Purge deletes inside the run-as account's home, which that account
    # (Muse) controls. Root must never do it: a planted symlink would
    # redirect a root rm. The account deletes its own files.
    seed_uninstall_target(lab)
    home = lab["home"]
    yes = run_script(
        "uninstall", "--purge", "--run-as", USER, "--yes", "--dry-run"
    )
    assert yes.returncode == 0, yes.stderr
    assert (
        f"would run: sudo -u {USER} -H rm -rf -- {home}/.config/housesitter "
        f"{home}/.local/share/housesitter"
    ) in yes.stdout
    assert f"sudo rm -rf {home}" not in yes.stdout
    assert sudo_calls(lab) == ""
    assert not (home / ".config").exists()


def test_uninstall_purge_dry_run_does_not_prompt(lab):
    seed_uninstall_target(lab)
    proc = run_script("uninstall", "--purge", "--run-as", USER, "--dry-run", stdin="n\n")
    assert proc.returncode == 0, proc.stderr
    assert "would ask: Remove" in proc.stdout
    assert "[y/N] " not in proc.stdout.replace("would ask: ", "")
    assert sudo_calls(lab) == ""


def test_run_as_account_in_sudo_group_keeps_its_home(lab, monkeypatch):
    # The SDK's default run-as account is the installing account, which
    # usually has sudo. The note about it must not end up in the home path.
    monkeypatch.setenv("FAKE_GROUPS", f"{USER} sudo")
    proc = run_script("install", "--run-as", USER, "--with-dashboard", "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert "can use sudo" in proc.stderr
    home = str(lab["home"])
    assert "-H sh -c umask 077; mkdir -p" in proc.stdout
    assert f" sh {home}\n" in proc.stdout
    assert "note:" not in proc.stdout


def test_install_never_touches_the_run_as_home_as_root(lab):
    proc = run_script("install", "--run-as", USER, "--dry-run")
    assert proc.returncode == 0, proc.stderr
    home = str(lab["home"])
    for line in proc.stdout.splitlines():
        if line.startswith("would run: sudo ") and home in line:
            assert line.startswith(f"would run: sudo -u {USER} -H "), line


def test_script_handles_no_secrets():
    text = SCRIPT.read_text(encoding="utf-8")
    lowered = text.lower()
    for line in lowered.splitlines():
        if "password" in line:
            assert "unifi_password" in line, line
    assert "read -s" not in lowered
    assert "--password" not in lowered
    assert "getpass" not in lowered


def test_install_warns_when_run_as_is_the_installing_account(lab, monkeypatch):
    # The SDK's default run-as account is the installing account. Then Muse
    # can change the checkout root installs from: say so, don't hide it.
    monkeypatch.setenv("FAKE_INVOKER", USER)
    proc = run_script("install", "--run-as", USER, "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert "is both the run-as account" in proc.stderr
    assert sudo_calls(lab) == ""


def test_install_plans_the_checkout_write_check(lab):
    proc = run_script("install", "--run-as", USER, "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert "is both the run-as account" not in proc.stderr
    assert f"would check: sudo -u {USER} test -w {ROOT}" in proc.stdout
    assert sudo_calls(lab) == ""


def test_install_builds_from_a_root_owned_copy(lab):
    proc = run_script("install", "--run-as", USER, "--dry-run")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert "would run: sudo mktemp -d /tmp/housesitter-src.XXXXXX" in out
    assert f"pip install --no-cache-dir {ROOT}" not in out
    # Run-as home steps come before anything is installed system-wide.
    assert out.index("-H sh -c umask 077; mkdir -p") < out.index("python3 -m venv")
    assert out.index("cat > ") < out.index("python3 -m venv")


def test_home_with_percent_is_refused(lab, monkeypatch, tmp_path):
    odd = tmp_path / "home%h"
    odd.mkdir()
    monkeypatch.setenv("FAKE_HOME", str(odd))
    proc = run_script("install", "--run-as", USER, "--with-dashboard", "--dry-run")
    assert proc.returncode != 0
    assert "%" in proc.stderr


@pytest.mark.parametrize("command", ["install", "upgrade", "uninstall"])
def test_dry_run_plan_is_idempotent(lab, command):
    # The plan is a pure function of the checkout and the temp root:
    # a second dry run prints the same bytes and still changes nothing.
    if command == "install":
        argv = ("install", "--run-as", USER, "--with-dashboard", "--dry-run")
    elif command == "upgrade":
        make_installed_housesitter(lab["root"] / "opt" / "housesitter")
        argv = ("upgrade", "--dry-run")
    else:
        seed_uninstall_target(lab)
        argv = ("uninstall", "--dry-run")
    first = run_script(*argv)
    second = run_script(*argv)
    assert first.returncode == 0, first.stderr
    assert second.returncode == 0, second.stderr
    assert first.stdout == second.stdout
    assert sudo_calls(lab) == ""


@pytest.mark.parametrize(
    "argv",
    [
        ("install", "--dry-run"),  # missing --run-as
        ("install", "--run-as", USER, "--purge", "--dry-run"),
        ("install", "--run-as", USER, "--yes", "--dry-run"),
        ("install", "--run-as", USER, "--dry-run", "--bogus"),
        ("upgrade", "--run-as", USER, "--dry-run"),
        ("upgrade", "--with-dashboard", "--dry-run"),
        ("upgrade", "--purge", "--dry-run"),
        ("upgrade", "--yes", "--dry-run"),
        ("uninstall", "--with-dashboard", "--dry-run"),
        ("install", "--run-as"),  # missing value
    ],
)
def test_bad_option_sets_are_refused(lab, argv):
    proc = run_script(*argv)
    assert proc.returncode != 0
    assert proc.stderr.startswith("install.sh: ")
    assert "would run:" not in proc.stdout
    assert sudo_calls(lab) == ""


def test_unknown_command_prints_usage(lab):
    proc = run_script("frobnicate", "--dry-run")
    assert proc.returncode != 0
    assert "Usage:" in proc.stderr
    assert "would run:" not in proc.stdout
    assert sudo_calls(lab) == ""


def test_relative_test_root_is_refused(lab, monkeypatch):
    monkeypatch.setenv("HOUSESITTER_TEST_ROOT", "relative/path")
    proc = run_script("install", "--run-as", USER, "--dry-run")
    assert proc.returncode != 0
    assert "HOUSESITTER_TEST_ROOT must be absolute" in proc.stderr


def test_test_root_with_whitespace_is_refused(lab, monkeypatch, tmp_path):
    monkeypatch.setenv("HOUSESITTER_TEST_ROOT", str(tmp_path / "with space"))
    proc = run_script("install", "--run-as", USER, "--dry-run")
    assert proc.returncode != 0
    assert "must not hold whitespace" in proc.stderr


def test_install_without_dashboard_plans_no_unit(lab):
    proc = run_script("install", "--run-as", USER, "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert "rendered unit" not in proc.stdout
    assert "housesitter-serve" not in proc.stdout
    assert "install-commands --exec" in proc.stdout
    assert sudo_calls(lab) == ""


def test_install_refuses_a_symlinked_prefix(lab):
    real = lab["root"] / "real-dir"
    real.mkdir(parents=True)
    (lab["root"] / "opt").mkdir(parents=True)
    (lab["root"] / "opt" / "housesitter").symlink_to(real)
    proc = run_script("install", "--run-as", USER, "--dry-run")
    assert proc.returncode != 0
    assert "already exists" in proc.stderr
    assert "would run:" not in proc.stdout
    assert sudo_calls(lab) == ""


def test_upgrade_dry_run_without_unit_file(lab):
    make_installed_housesitter(lab["root"] / "opt" / "housesitter")
    proc = run_script("upgrade", "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert "rendered unit" not in proc.stdout
    assert "housesitter-serve" not in proc.stdout
    assert "install-commands --exec" in proc.stdout
    assert "version:" not in proc.stdout
    assert proc.stdout.splitlines()[-1] == "dry run: nothing was changed"
    assert sudo_calls(lab) == ""


def test_uninstall_dry_run_with_nothing_installed(lab):
    root = lab["root"]
    proc = run_script("uninstall", "--dry-run")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert f"no unit file at {root}/etc/systemd/system/housesitter-serve.service" in out
    assert f"no housesitter drop-ins in {root}/etc/musegadget/commands.d" in out
    assert f"no {root}/usr/local/bin/housesitter; skipping" in out
    assert f"{root}/opt/housesitter is not installed; skipping" in out
    assert "would run:" not in out
    assert sudo_calls(lab) == ""


def test_uninstall_dry_run_leaves_a_foreign_symlink(lab):
    root = lab["root"]
    link_dir = root / "usr" / "local" / "bin"
    link_dir.mkdir(parents=True)
    link = link_dir / "housesitter"
    link.symlink_to("/usr/bin/something-else")
    proc = run_script("uninstall", "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert "does not point into" in proc.stdout
    assert f"would run: sudo rm -f {link}" not in proc.stdout
    assert link.is_symlink()
    assert os.readlink(link) == "/usr/bin/something-else"


# The two home setup commands install.sh runs as the run-as account
# (exact strings, allow-listed by the executing shims below).
HOME_COMMANDS = (
    'umask 077; mkdir -p "$1/.config/housesitter/secrets" && chmod 700 '
    '"$1/.config/housesitter" "$1/.config/housesitter/secrets"',
    'umask 077; f="$1/.config/housesitter/config.json"; '
    'if [ -e "$f" ] || [ -L "$f" ]; then exit 0; fi; set -C; cat > "$f"',
)


@pytest.fixture
def executing_lab(lab):
    """Execute only reviewed home setup and temporary uninstall removals."""
    shim = lab["home"].parents[1] / "shim" / "bin" / "sudo"
    allowed = "|".join(shlex.quote(command) for command in HOME_COMMANDS)
    write_shim(
        shim,
        'printf "%s\\n" "$*" >> "$FAKE_SUDO_LOG"\n'
        'if [ "$#" -eq 8 ] && [ "$1" = "-u" ] && [ "$2" = "$FAKE_USER" ] '
        '&& [ "$3" = "-H" ] && [ "$4" = "sh" ] && [ "$5" = "-c" ] '
        '&& [ "$7" = "sh" ] && [ "$8" = "$FAKE_HOME" ]; then\n'
        f'  case "$6" in {allowed}) shift 3; exec "$@" ;; esac\n'
        'fi\n'
        'if [ "$#" -eq 3 ] && [ "$1" = "rm" ]; then\n'
        '  case "$2:$3" in\n'
        '    "-rf:$HOUSESITTER_TEST_ROOT/opt/housesitter"|'
        '"-f:$HOUSESITTER_TEST_ROOT/usr/local/bin/housesitter"|'
        '"-f:$HOUSESITTER_TEST_ROOT/etc/musegadget/commands.d/housesitter.example.json") '
        'exec /bin/rm "$2" "$3" ;;\n'
        '  esac\n'
        'fi\n'
        'echo "test shim refused privileged build or unexpected command" >&2\n'
        'exit 97\n',
    )
    return lab


@pytest.mark.parametrize("existing", [False, True])
def test_real_install_sets_private_home_and_preserves_config(executing_lab, existing):
    lab = executing_lab
    config_dir = lab["home"] / ".config/housesitter"
    config = config_dir / "config.json"
    original = b'{"owner_setting": true}\n'
    if existing:
        config_dir.mkdir(parents=True)
        config.write_bytes(original)
        config.chmod(0o600)
    proc = run_script("install", "--run-as", USER)
    assert proc.returncode == 1, proc.stderr
    assert "could not create the venv" in proc.stderr
    assert config.read_bytes() == (original if existing else
                                   (ROOT / "install/config.example.json").read_bytes())
    assert stat.S_IMODE(config.stat().st_mode) == 0o600
    for directory in (config_dir, config_dir / "secrets"):
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert not (lab["root"] / "opt/housesitter").exists()
    calls = sudo_calls(lab).splitlines()
    assert len(calls) == 4  # trust check, two home commands, refused venv
    assert all(call.startswith(f"-u {USER} -H sh -c ") for call in calls[1:3])
    assert calls[-1] == f"python3 -m venv {lab['root']}/opt/housesitter"


@pytest.mark.parametrize("command", ["upgrade", "uninstall"])
def test_real_upgrade_or_uninstall_keeps_owner_files(executing_lab, command):
    lab = executing_lab
    files = {}
    for relative in (".config/housesitter/config.json",
                     ".config/housesitter/secrets/unifi_password",
                     ".local/share/housesitter/snapshots/example.json"):
        path = lab["home"] / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"PLANTED-SECRET-owner-file\n")
        path.chmod(0o600)
        files[path] = (path.read_bytes(), path.stat().st_mode)
    prefix = lab["root"] / "opt/housesitter"
    prefix.mkdir(parents=True)
    (prefix / "installed-marker").write_text("installed", encoding="utf-8")
    link = lab["root"] / "usr/local/bin/housesitter"
    link.parent.mkdir(parents=True)
    link.symlink_to(prefix / "bin/housesitter")
    dropin = lab["root"] / "etc/musegadget/commands.d/housesitter.example.json"
    dropin.parent.mkdir(parents=True)
    dropin.write_text("{}", encoding="utf-8")
    proc = run_script(command)
    if command == "upgrade":
        assert proc.returncode == 1, proc.stderr
        assert "could not upgrade Housesitter" in proc.stderr
        assert "mktemp -d /tmp/housesitter-src." in sudo_calls(lab)
        assert prefix.is_dir() and link.is_symlink() and dropin.is_file()
    else:
        assert proc.returncode == 0, proc.stderr
        assert not prefix.exists()
        assert not link.is_symlink()
        assert not dropin.exists()
    for path, (content, mode) in files.items():
        assert path.read_bytes() == content
        assert path.stat().st_mode == mode


@pytest.fixture
def installing_lab(lab, tmp_path, monkeypatch):
    """A lab where a real install runs through to its summary.

    The sudo shim executes the two reviewed home setup commands for
    real, plants the stub binary from FAKE_STUB_SRC when install.sh
    creates the venv (the lab cannot build a real venv or run pip, so
    the stub stands in for both, the same way the upgrade tests stub
    the installed binary), and logs every other privileged call
    without running it.
    """
    stub_src = tmp_path / "stub-housesitter"
    stub_src.write_text(SUCCESS_STUB_BODY, encoding="utf-8")
    stub_src.chmod(0o755)
    monkeypatch.setenv("FAKE_STUB_SRC", str(stub_src))
    shim = lab["home"].parents[1] / "shim" / "bin" / "sudo"
    allowed = "|".join(shlex.quote(command) for command in HOME_COMMANDS)
    write_shim(
        shim,
        'printf "%s\\n" "$*" >> "$FAKE_SUDO_LOG"\n'
        'if [ "$#" -eq 4 ] && [ "$1" = "python3" ] && [ "$2" = "-m" ] '
        '&& [ "$3" = "venv" ] '
        '&& [ "$4" = "$HOUSESITTER_TEST_ROOT/opt/housesitter" ]; then\n'
        '  mkdir -p "$4/bin" && cp "$FAKE_STUB_SRC" "$4/bin/housesitter" '
        '&& chmod 755 "$4/bin/housesitter"\n'
        '  exit $?\n'
        'fi\n'
        'if [ "$#" -eq 8 ] && [ "$1" = "-u" ] && [ "$2" = "$FAKE_USER" ] '
        '&& [ "$3" = "-H" ] && [ "$4" = "sh" ] && [ "$5" = "-c" ] '
        '&& [ "$7" = "sh" ] && [ "$8" = "$FAKE_HOME" ]; then\n'
        f'  case "$6" in {allowed}) shift 3; exec "$@" ;; esac\n'
        'fi\n'
        # Real sudo install reads its piped input; a fake that exits
        # first breaks the pipe at random under pipefail.
        'case " $* " in *" /dev/stdin "*) cat >/dev/null ;; esac\n'
        'exit 0\n',
    )
    return lab


def test_real_install_summary_without_restart(installing_lab):
    proc = run_script("install", "--run-as", USER)
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert "installed housesitter.describe.json" in out
    assert out.splitlines()[-5:] == [
        "done: install complete",
        "version: housesitter 0.1.0",
        "drop-ins: installed 4, removed retired 1",
        "not restarted: musegadget (run: sudo systemctl restart musegadget)",
        "warning: restarting musegadget stops any command Muse is running right now",
    ]
    # Next steps first, then the drop-in output, then the summary.
    assert out.index("next step: as alice, create") < out.index(
        "installed housesitter.describe.json"
    )
    assert out.index("removed retired drop-in housesitter.note.json") < out.index(
        "done: install complete"
    )
    assert "would run:" not in out
    assert "systemctl restart musegadget" not in sudo_calls(installing_lab)
    # The venv step planted the stub the summary read.
    binary = installing_lab["root"] / "opt" / "housesitter" / "bin" / "housesitter"
    assert binary.is_file()


def test_real_install_summary_with_restart(installing_lab):
    proc = run_script("install", "--run-as", USER, "--restart-musegadget")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert out.splitlines()[-4:] == [
        "done: install complete",
        "version: housesitter 0.1.0",
        "drop-ins: installed 4, removed retired 1",
        "restarted: musegadget",
    ]
    assert "not restarted" not in out
    assert out.count("warning: restarting musegadget stops any command") == 1
    assert "systemctl restart musegadget" in sudo_calls(installing_lab)


def test_real_install_with_dashboard(installing_lab):
    lab = installing_lab
    proc = run_script("install", "--run-as", USER, "--with-dashboard")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert out.splitlines()[-5:] == [
        "done: install complete",
        "version: housesitter 0.1.0",
        "drop-ins: installed 4, removed retired 1",
        "not restarted: musegadget (run: sudo systemctl restart musegadget)",
        "warning: restarting musegadget stops any command Muse is running right now",
    ]
    enable = "next step: sudo systemctl enable --now housesitter-serve"
    assert enable in out
    # The unit lands after the drop-ins and before the summary.
    assert out.index("removed retired drop-in housesitter.note.json") < out.index(enable)
    assert out.index(enable) < out.index("done: install complete")
    privileged = sudo_calls(lab)
    unit = lab["root"] / "etc" / "systemd" / "system" / "housesitter-serve.service"
    assert f"install -o root -g root -m 644 /dev/stdin {unit}" in privileged
    assert "systemctl daemon-reload" in privileged


# -- build stamp ---------------------------------------------------------------
#
# install_code stamps its root-owned source copy with the checkout's git
# commit before the pip build. A fake git stand-in makes the checkout's
# state deterministic; it answers rev-parse and status only.

FAKE_COMMIT = "abcdef0123456789abcdef0123456789abcdef01"

STAMP_WARNING = (
    "could not read the git commit; "
    "the installed build will show commit unknown"
)


def write_fake_git(lab, monkeypatch, commit=FAKE_COMMIT, dirty=False, fail=False):
    shim = lab["home"].parents[1] / "shim" / "bin" / "git"
    monkeypatch.setenv("FAKE_GIT_COMMIT", commit)
    monkeypatch.setenv("FAKE_GIT_DIRTY", "1" if dirty else "0")
    monkeypatch.setenv("FAKE_GIT_FAIL", "1" if fail else "0")
    write_shim(
        shim,
        'if [ "${GIT_OPTIONAL_LOCKS:-}" != "0" ]; then\n'
        '  echo "unexpected git call without GIT_OPTIONAL_LOCKS=0: $*" >&2; exit 1\n'
        "fi\n"
        'if [ "$1" = "--no-pager" ] && [ "$2" = "-c" ] '
        '&& [ "$3" = "core.fsmonitor=false" ] && [ "$4" = "-c" ] '
        '&& [ "$5" = "core.untrackedCache=false" ] && [ "$6" = "-C" ] '
        '&& [ "$8" = "rev-parse" ] && [ "$9" = "HEAD" ]; then\n'
        '  if [ "${FAKE_GIT_FAIL:-0}" = "1" ]; then\n'
        '    echo "fatal: not a git repository" >&2; exit 128\n'
        "  fi\n"
        '  printf "%s\\n" "$FAKE_GIT_COMMIT"; exit 0\n'
        "fi\n"
        'if [ "$1" = "--no-pager" ] && [ "$2" = "-c" ] '
        '&& [ "$3" = "core.fsmonitor=false" ] && [ "$4" = "-c" ] '
        '&& [ "$5" = "core.untrackedCache=false" ] && [ "$6" = "-C" ] '
        '&& [ "$8" = "status" ] && [ "$9" = "--porcelain" ] '
        '&& [ "${10}" = "--untracked-files=no" ]; then\n'
        '  if [ "${FAKE_GIT_DIRTY:-0}" = "1" ]; then\n'
        '    echo " M src/housesitter/core/cli.py"\n'
        "  fi\n"
        "  exit 0\n"
        "fi\n"
        'echo "unexpected git call: $*" >&2; exit 1\n',
    )


def test_upgrade_dry_run_stamps_a_clean_checkout(lab, monkeypatch):
    write_fake_git(lab, monkeypatch)
    make_installed_housesitter(lab["root"] / "opt" / "housesitter")
    proc = run_script("upgrade", "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert "would stamp build: commit abcdef012345" in proc.stdout
    assert "would stamp build: commit abcdef012345 modified" not in proc.stdout
    assert STAMP_WARNING not in proc.stderr
    assert proc.stdout.splitlines()[-1] == "dry run: nothing was changed"
    assert sudo_calls(lab) == ""
    assert not (ROOT / "src" / "housesitter" / "_build.json").exists()


def test_upgrade_dry_run_marks_a_dirty_checkout(lab, monkeypatch):
    write_fake_git(lab, monkeypatch, dirty=True)
    make_installed_housesitter(lab["root"] / "opt" / "housesitter")
    proc = run_script("upgrade", "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert "would stamp build: commit abcdef012345 modified" in proc.stdout
    assert STAMP_WARNING not in proc.stderr


def test_install_dry_run_stamps_too(lab, monkeypatch):
    write_fake_git(lab, monkeypatch)
    proc = run_script("install", "--run-as", USER, "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert "would stamp build: commit abcdef012345" in proc.stdout


@pytest.mark.parametrize(
    "commit",
    [
        "not-hex-at-all",
        "ABCDEF0123456789ABCDEF0123456789ABCDEF01",
        "abcdef012345",
        "abcdef0123456789abcdef0123456789abcdef012",
        "",
        "abcdef0123456789abcdef0123456789abcdef01\nabcdef0123456789abcdef0123456789abcdef01",
    ],
    ids=["non-hex", "uppercase", "short", "long-41", "empty", "two-lines"],
)
def test_dry_run_warns_when_the_commit_fails_validation(lab, monkeypatch, commit):
    write_fake_git(lab, monkeypatch, commit=commit)
    make_installed_housesitter(lab["root"] / "opt" / "housesitter")
    proc = run_script("upgrade", "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert STAMP_WARNING in proc.stderr
    assert "would stamp build:" not in proc.stdout
    assert proc.stdout.splitlines()[-1] == "dry run: nothing was changed"


def test_dry_run_warns_when_git_fails(lab, monkeypatch):
    # Not a checkout, or git itself failing: the install still plans.
    write_fake_git(lab, monkeypatch, fail=True)
    make_installed_housesitter(lab["root"] / "opt" / "housesitter")
    proc = run_script("upgrade", "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert STAMP_WARNING in proc.stderr
    assert "would stamp build:" not in proc.stdout
    assert "not a git repository" not in proc.stderr


def test_dry_run_warns_when_git_is_missing(lab, monkeypatch, tmp_path):
    # A PATH with only the lab shims and the real tools the dry run
    # needs: no git anywhere on it.
    import shutil as shutil_mod

    bindir = tmp_path / "bindir"
    bindir.mkdir()
    for tool in ("bash", "python3", "uname", "grep", "cut", "dirname"):
        found = shutil_mod.which(tool)
        assert found, tool
        (bindir / tool).symlink_to(found)
    shim = lab["home"].parents[1] / "shim" / "bin"
    assert not (shim / "git").exists()
    monkeypatch.setenv("PATH", str(shim) + os.pathsep + str(bindir))
    missing = subprocess.run(
        ["bash", "-c", "command -v git || echo MISSING"],
        capture_output=True, text=True, timeout=30,
    )
    assert missing.stdout.strip() == "MISSING"
    make_installed_housesitter(lab["root"] / "opt" / "housesitter")
    proc = run_script("upgrade", "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert STAMP_WARNING in proc.stderr
    assert "would stamp build:" not in proc.stdout
    assert proc.stdout.splitlines()[-1] == "dry run: nothing was changed"


@pytest.fixture
def stamping_lab(lab, tmp_path, monkeypatch):
    """A lab where a real upgrade stamps its source copy.

    The sudo shim really runs mktemp, the checkout copy, the stale
    stamp clearing, the stamp write, and the temp-dir removal, but
    fakes the pip build: at pip time it copies the stamp out to
    FAKE_STAMP_CAPTURE (or touches FAKE_STAMP_ABSENT when there is
    none), so the test sees exactly what pip would have installed.
    Anything else privileged is refused.
    """
    capture = tmp_path / "stamp-captured.json"
    absent = tmp_path / "stamp-absent"
    monkeypatch.setenv("FAKE_STAMP_CAPTURE", str(capture))
    monkeypatch.setenv("FAKE_STAMP_ABSENT", str(absent))
    shim = lab["home"].parents[1] / "shim" / "bin" / "sudo"
    write_shim(
        shim,
        'printf "%s\\n" "$*" >> "$FAKE_SUDO_LOG"\n'
        'if [ "$1" = "mktemp" ] && [ "$2" = "-d" ] '
        '&& [ "$3" = "/tmp/housesitter-src.XXXXXX" ]; then\n'
        "  exec mktemp -d /tmp/housesitter-src.XXXXXX\n"
        "fi\n"
        'if [ "$1" = "cp" ] && [ "$2" = "-R" ] && [ -d "$3" ]; then\n'
        '  case "$3:$4" in\n'
        "    */.:/tmp/housesitter-src.*/)"
        ' exec cp -R "$3" "$4" ;;\n'
        "  esac\n"
        "fi\n"
        'if [ "$1" = "install" ] && [ "$2" = "-m" ] && [ "$3" = "644" ] '
        '&& [ "$4" = "/dev/stdin" ]; then\n'
        '  case "$5" in\n'
        "    /tmp/housesitter-src.*/src/housesitter/_build.json)"
        ' exec install -m 644 /dev/stdin "$5" ;;\n'
        "  esac\n"
        "fi\n"
        'case "$1" in\n'
        "  */bin/pip)\n"
        '    srcdir=""; for arg in "$@"; do srcdir=$arg; done\n'
        '    case "$srcdir" in\n'
        "      /tmp/housesitter-src.*)\n"
        '        if [ -f "$srcdir/src/housesitter/_build.json" ]; then\n'
        '          cp "$srcdir/src/housesitter/_build.json" '
        '"$FAKE_STAMP_CAPTURE"\n'
        "        else\n"
        '          : > "$FAKE_STAMP_ABSENT"\n'
        "        fi\n"
        "        exit 0 ;;\n"
        "    esac ;;\n"
        "esac\n"
        'if [ "$1" = "rm" ] && [ "$2" = "-f" ] && [ "$3" = "--" ]; then\n'
        '  case "$4" in\n'
        "    /tmp/housesitter-src.*/src/housesitter/_build.json)\n"
        '      exec rm -f -- "$4" ;;\n'
        "  esac\n"
        "fi\n"
        'if [ "$1" = "rm" ] && [ "$2" = "-rf" ]; then\n'
        '  case "$3" in\n'
        "    /tmp/housesitter-src.*) exec rm -rf \"$3\" ;;\n"
        "  esac\n"
        "fi\n"
        'echo "test shim refused: $*" >&2\n'
        "exit 97\n",
    )
    return lab


def _temp_copies(sudo_log):
    # type: (str) -> list
    import re as re_mod

    return sorted(
        set(re_mod.findall(r"/tmp/housesitter-src\.[A-Za-z0-9]+", sudo_log))
    )


@pytest.mark.parametrize("dirty", [False, True])
def test_real_upgrade_stamps_the_temp_copy(stamping_lab, monkeypatch, dirty):
    import json as json_mod

    lab = stamping_lab
    write_fake_git(lab, monkeypatch, dirty=dirty)
    make_upgrade_stub(lab["root"] / "opt" / "housesitter")
    proc = run_script("upgrade")
    assert proc.returncode == 0, proc.stderr
    assert STAMP_WARNING not in proc.stderr
    capture = Path(os.environ["FAKE_STAMP_CAPTURE"])
    assert capture.is_file()
    assert json_mod.loads(capture.read_text(encoding="utf-8")) == {
        "commit": FAKE_COMMIT,
        "dirty": dirty,
    }
    # The stamp went into the temp copy only: the checkout is untouched.
    assert not (ROOT / "src" / "housesitter" / "_build.json").exists()
    # Git ran as the invoking admin, never via sudo.
    assert "git " not in sudo_calls(lab)
    # The temp copy is removed afterwards.
    copies = _temp_copies(sudo_calls(lab))
    assert copies
    for copied in copies:
        assert not os.path.exists(copied)
    # The upgrade itself completed as usual.
    assert "done: upgrade complete" in proc.stdout


def test_real_upgrade_without_git_installs_unstamped(stamping_lab, monkeypatch):
    lab = stamping_lab
    write_fake_git(lab, monkeypatch, fail=True)
    make_upgrade_stub(lab["root"] / "opt" / "housesitter")
    proc = run_script("upgrade")
    assert proc.returncode == 0, proc.stderr
    assert STAMP_WARNING in proc.stderr
    assert Path(os.environ["FAKE_STAMP_ABSENT"]).is_file()
    assert not Path(os.environ["FAKE_STAMP_CAPTURE"]).exists()
    assert not (ROOT / "src" / "housesitter" / "_build.json").exists()
    assert "done: upgrade complete" in proc.stdout


def test_real_upgrade_with_stale_stamp_and_git_failing_installs_unstamped(
    stamping_lab, monkeypatch, tmp_path
):
    import json as json_mod
    import shutil as shutil_mod

    lab = stamping_lab
    write_fake_git(lab, monkeypatch, fail=True)
    # A lab copy of the checkout with a planted stale stamp: the real
    # checkout must stay clean, and install.sh derives REPO_ROOT from
    # its own path, so run a copy.
    checkout = tmp_path / "checkout"
    (checkout / "install").mkdir(parents=True)
    (checkout / "src" / "housesitter").mkdir(parents=True)
    shutil_mod.copy2(
        ROOT / "install" / "install.sh", checkout / "install" / "install.sh"
    )
    shutil_mod.copy2(
        ROOT / "install" / "config.example.json",
        checkout / "install" / "config.example.json",
    )
    shutil_mod.copy2(
        ROOT / "install" / "housesitter-serve.service.in",
        checkout / "install" / "housesitter-serve.service.in",
    )
    stale = {"commit": "f" * 40, "dirty": False}
    (checkout / "src" / "housesitter" / "_build.json").write_text(
        json_mod.dumps(stale), encoding="utf-8"
    )
    make_upgrade_stub(lab["root"] / "opt" / "housesitter")
    proc = subprocess.run(
        ["bash", str(checkout / "install" / "install.sh"), "upgrade"],
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    assert STAMP_WARNING in proc.stderr
    assert Path(os.environ["FAKE_STAMP_ABSENT"]).is_file()
    assert not Path(os.environ["FAKE_STAMP_CAPTURE"]).exists()
    assert not (ROOT / "src" / "housesitter" / "_build.json").exists()
    assert "done: upgrade complete" in proc.stdout


# -- serve restart check -------------------------------------------------------
#
# Upgrades restart housesitter-serve when it is running, then check it
# stays up. A crash-looping unit answers "activating" between restarts,
# which the old is-active --quiet check read as stopped and left alone.

STAYING_UP_LINE = "checking that housesitter-serve stays up"
NOT_STAYING_UP_LINE = (
    "housesitter-serve: restarted, but not staying up "
    "(see: sudo journalctl -u housesitter-serve -n 20)"
)


def seed_restartable_upgrade(lab):
    # type: (dict) -> None
    make_upgrade_stub(lab["root"] / "opt" / "housesitter")
    write_serve_unit(lab["root"])


@pytest.mark.parametrize("state", ["active", "activating", "reloading"])
def test_real_upgrade_restarts_a_running_serve(lab, monkeypatch, state):
    # A unit waiting for its automatic restart answers "activating": it
    # is running and must be restarted, never left stopped.
    seed_restartable_upgrade(lab)
    monkeypatch.setenv(
        "FAKE_SYSTEMCTL_STATES", ",".join([state] + ["active"] * 5)
    )
    proc = run_script("upgrade")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert "systemctl restart housesitter-serve" in sudo_calls(lab)
    assert STAYING_UP_LINE in out
    assert "restarted: housesitter-serve" in out
    assert "left stopped" not in out
    assert NOT_STAYING_UP_LINE not in out
    # One state read, then five polls to reach five in a row.
    assert is_active_calls(lab) == 6
    assert sleep_calls(lab) == ["1"] * 4


@pytest.mark.parametrize(
    "state", ["inactive", "failed", "unknown", "deactivating"]
)
def test_real_upgrade_leaves_a_stopped_serve_stopped(lab, monkeypatch, state):
    # Never start a unit the owner stopped: only active, activating and
    # reloading are restarted. Anything else keeps the old text.
    seed_restartable_upgrade(lab)
    monkeypatch.setenv("FAKE_SYSTEMCTL_STATES", state)
    proc = run_script("upgrade")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert "systemctl restart housesitter-serve" not in sudo_calls(lab)
    assert "housesitter-serve: not running; left stopped" in out
    assert STAYING_UP_LINE not in out
    assert NOT_STAYING_UP_LINE not in out
    assert is_active_calls(lab) == 1
    assert sleep_calls(lab) == []


def test_real_upgrade_reports_a_flapping_serve(lab, monkeypatch):
    # active/activating forever is never five in a row: the upgrade
    # still finishes with the full summary and exit 0, and the polls
    # stop after 20.
    seed_restartable_upgrade(lab)
    monkeypatch.setenv("FAKE_SYSTEMCTL_STATES", "active,activating")
    proc = run_script("upgrade", "--restart-musegadget")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert "done: upgrade complete" in out
    assert "version: housesitter 0.1.0 -> housesitter 0.1.0" in out
    assert "drop-ins: installed 4, removed retired 1" in out
    assert "restarted: musegadget" in out.splitlines()
    assert "restarted: housesitter-serve" not in out
    assert NOT_STAYING_UP_LINE in out
    assert "left stopped" not in out
    assert is_active_calls(lab) == 21
    assert sleep_calls(lab) == ["1"] * 19


def test_real_upgrade_counts_five_consecutive_active(lab, monkeypatch):
    # Four actives, a wobble that resets the count, then five: up, after
    # ten polls and nine one-second waits.
    seed_restartable_upgrade(lab)
    monkeypatch.setenv(
        "FAKE_SYSTEMCTL_STATES",
        ",".join(
            ["active"] + ["active"] * 4 + ["activating"] + ["active"] * 5
        ),
    )
    proc = run_script("upgrade")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert "restarted: housesitter-serve" in out
    assert NOT_STAYING_UP_LINE not in out
    assert is_active_calls(lab) == 11
    assert sleep_calls(lab) == ["1"] * 9


@pytest.mark.parametrize(
    "polls, up",
    [
        (["activating"] * 15 + ["active"] * 5, True),
        (["activating"] * 16 + ["active"] * 4, False),
    ],
    ids=["fifth-active-on-poll-20", "four-active-at-poll-20"],
)
def test_real_upgrade_poll_limit_boundary(lab, monkeypatch, polls, up):
    # Exactly at the poll limit: the fifth consecutive active landing on
    # poll 20 counts as up; only four by then does not.
    seed_restartable_upgrade(lab)
    monkeypatch.setenv(
        "FAKE_SYSTEMCTL_STATES", ",".join(["activating"] + polls)
    )
    proc = run_script("upgrade")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert STAYING_UP_LINE in out
    assert is_active_calls(lab) == 21
    assert sleep_calls(lab) == ["1"] * 19
    if up:
        assert "restarted: housesitter-serve" in out
        assert NOT_STAYING_UP_LINE not in out
    else:
        assert NOT_STAYING_UP_LINE in out
        assert "restarted: housesitter-serve" not in out


def test_real_upgrade_survives_a_failing_restart(lab, monkeypatch):
    # The restart itself failing must not abort the script under set -e:
    # full summary, exit 0, serve omitted from the restarted line.
    seed_restartable_upgrade(lab)
    monkeypatch.setenv("FAKE_SYSTEMCTL_ACTIVE", "1")
    monkeypatch.setenv("FAKE_SUDO_FAIL_RESTART", "1")
    proc = run_script("upgrade", "--restart-musegadget")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert "systemctl restart housesitter-serve" in sudo_calls(lab)
    assert "done: upgrade complete" in out
    assert "restarted: musegadget" in out.splitlines()
    assert (
        "housesitter-serve: restart failed "
        "(run: sudo systemctl restart housesitter-serve)"
    ) in out.splitlines()
    assert NOT_STAYING_UP_LINE not in out
    assert STAYING_UP_LINE not in out
    assert "left stopped" not in out
    assert is_active_calls(lab) == 1
    assert sleep_calls(lab) == []


def test_upgrade_dry_run_with_activating_plans_the_restart(lab, monkeypatch):
    # A dry run plans the restart for an activating unit but never polls.
    make_installed_housesitter(lab["root"] / "opt" / "housesitter")
    write_serve_unit(lab["root"])
    monkeypatch.setenv("FAKE_SYSTEMCTL_STATES", "activating")
    proc = run_script("upgrade", "--dry-run")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert "would run: sudo systemctl restart housesitter-serve" in out
    assert "left stopped" not in out
    assert STAYING_UP_LINE not in out
    assert is_active_calls(lab) == 1
    assert sleep_calls(lab) == []
    assert proc.stdout.splitlines()[-1] == "dry run: nothing was changed"
    assert sudo_calls(lab) == ""


def test_real_upgrade_without_systemctl_leaves_serve_stopped(
    lab, monkeypatch, tmp_path
):
    # No systemctl on PATH: the unit counts as not running and is left
    # stopped, never started.
    import shutil as shutil_mod

    seed_restartable_upgrade(lab)
    bindir = tmp_path / "bindir"
    bindir.mkdir()
    for tool in ("bash", "python3", "uname", "grep", "cut", "dirname", "sleep"):
        found = shutil_mod.which(tool)
        assert found, tool
        (bindir / tool).symlink_to(found)
    nosys = tmp_path / "nosys"
    nosys.mkdir()
    shim = lab["home"].parents[1] / "shim" / "bin"
    for entry in shim.iterdir():
        if entry.name != "systemctl":
            (nosys / entry.name).symlink_to(entry)
    monkeypatch.setenv("PATH", str(nosys) + os.pathsep + str(bindir))
    missing = subprocess.run(
        ["bash", "-c", "command -v systemctl || echo MISSING"],
        capture_output=True, text=True, timeout=30,
    )
    assert missing.stdout.strip() == "MISSING"
    proc = run_script("upgrade")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert "housesitter-serve: not running; left stopped" in out
    assert "systemctl restart housesitter-serve" not in sudo_calls(lab)
    assert STAYING_UP_LINE not in out
    assert NOT_STAYING_UP_LINE not in out
