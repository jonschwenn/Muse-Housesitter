"""Tests for the installer's terminal art (install/art.py and show_art).

Rendering tests run art.py under a real pty with a 256-colour TERM and
decode the output back to pixels, comparing against independent copies
of the design maps. Gate tests cover each reason for printing nothing,
including hostile environments. Integration tests check install.sh
shows hello and done on a terminal and stays byte-identical without
one. Tests needing a 256-colour terminfo entry skip cleanly without it.
"""

from __future__ import annotations

import fcntl
import importlib.util
import io
import os
import re
import struct
import subprocess
import sys
import termios
from pathlib import Path

import pytest

import test_install_script as installer

lab = installer.lab  # reuse the hermetic lab: shims, temp root, homes
installing_lab = installer.installing_lab  # real installs through the summary

ART = Path(__file__).resolve().parent.parent / "install" / "art.py"

HELLO_TAGLINE = "keeping an eye on the house for Muse"
DONE_TAGLINE = "the house is in good hands"
HELLO_MIN_WIDTH = 66  # 23-wide logo, 2-column gap, 41-wide wordmark
DONE_MIN_WIDTH = 51  # 23-wide mascot, 2-column gap, 26-char caption

PALETTE = {
    "k": 16, "r": 161, "t": 180, "c": 223, "g": 95, "p": 210,
    "v": 141, "w": 231, "G": 28, "y": 222, "b": 234, "i": 230,
    "q": 210,
}

# Independent copies of the design maps, one character per pixel.
LOGO = """\
..........GGG..........
.........GGGGG.........
........GGGyGGG..GGG...
.......GGGGyGGGG.GGG...
......GyGGGyGGGyGGGG...
.....GGGyGGyGGyGGGGG...
....GGGbbbbbbbbbGGGG...
...GGyybbibbbibbyyGG...
..GGGGGbbibbbibbGGGGG..
GGGGGyybbbbbbbbbyyGGGGG
GGGGGGGbqibbbiqbGGGGGGG
..GGGyybbbiiibbbyyGGG..
..GGGGGbbbbbbbbbGGGGG..
..GGGGGGyGGyGGyGGGGGG..
..GGGGGyGGGyGGGyGGGGG..
..GGGGGGGGGGGGGGGGGGG..
""".splitlines()

WORD = """\
G.G.GGG.G.G.GGG.GGG.GGG.G.GGG.GGG.GGG.GG.
G.G.G.G.G.G.G...G...G...G..G...G..G...G.G
GGG.G.G.G.G.GGG.GG..GGG.G..G...G..GG..GG.
G.G.G.G.G.G...G.G.....G.G..G...G..G...G.G
G.G.GGG.GGG.GGG.GGG.GGG.G..G...G..GGG.G.G
.........................................
""".splitlines()

MASCOT = """\
.................vv.vv.
................vvvvvvv
.................vvvvv.
..................vvv..
..........kkk......v...
.........kkrkk...kkkkk.
.......kkrrrrrkk.krrrk.
......krrrrrrrrrkkkkkk.
.....krrrrkkkrrrrkttk..
....krrrrktttkrrrrktk..
..kkrrrrktttttkrrrrkk..
.krrrrkktttttttkkrrrrk.
.krrrktgggggggggtkrrrk.
.kkkktgcccccccccgtkkkk.
...ktgcccccccccccgtk...
..kttgcwkkcccwkkcgttk..
..kttgckkkccckkkcgttk..
..kttgckkwccckkwcgttk..
..kttgppcckckccppgttk..
..kttgppccckcccppgttk..
.kktttgggggggggggtttkk.
kkkktttttttttttttttkkkk
kcckktttttttttttttkkcck
kvcckttttttttttttvkccck
kkccktttttttttttvtkcckk
.kkkktttttttttvvttkkkk.
...kktttttttttttttkk...
....kkkkkkkkkkkkkkk....
....kccck.....kccck....
....kkkkk.....kkkkk....
""".splitlines()


def load_art_module():
    # type: () -> object
    spec = importlib.util.spec_from_file_location("installer_art", str(ART))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_helper_holds_the_design_maps_exactly():
    art = load_art_module()
    assert art.LOGO == LOGO
    assert art.WORD == WORD
    assert art.MASCOT == MASCOT
    assert art.PALETTE == PALETTE
    assert art.HELLO_TAGLINE == HELLO_TAGLINE
    assert art.DONE_TAGLINE == DONE_TAGLINE
    assert art.HELLO_MIN_WIDTH == HELLO_MIN_WIDTH
    assert art.DONE_MIN_WIDTH == DONE_MIN_WIDTH


@pytest.mark.parametrize("name", ["art.py", "install.sh"])
def test_no_raw_escape_bytes(name):
    assert b"\x1b" not in (ART.parent / name).read_bytes()


def run_on_pty(argv, env, cols, rows=40):
    # type: (list, dict, int, int) -> tuple
    """Run argv with stdout on a fresh pty sized cols x rows.

    Returns (returncode, normalised stdout text).
    """
    primary, replica = os.openpty()
    try:
        fcntl.ioctl(
            replica, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0)
        )
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=replica,
            stderr=subprocess.DEVNULL,
            env=env,
        )
        os.close(replica)
        chunks = []
        try:
            while True:
                chunk = os.read(primary, 65536)
                if not chunk:
                    break
                chunks.append(chunk)
        except OSError:
            pass  # EIO: the replica side is fully closed
        try:
            proc.wait(timeout=120)
        except subprocess.TimeoutExpired:
            proc.kill()
            raise
        out = b"".join(chunks).decode("utf-8", "replace")
        return proc.returncode, out.replace("\r\n", "\n")
    finally:
        for fd in (replica, primary):
            try:
                os.close(fd)
            except OSError:
                pass


def art_env(**overrides):
    # type: (**str) -> dict
    """A terminal-capable environment: 256 colours, UTF-8, no NO_COLOR."""
    env = dict(os.environ)
    env["TERM"] = "xterm-256color"
    env["LANG"] = "C.UTF-8"
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("NO_COLOR", None)
    env.pop("LC_ALL", None)
    for key, value in overrides.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    return env


def terminfo_colors(term):
    # type: (str) -> object
    """tigetnum("colors") for TERM, or None when it cannot be read.

    Each probe runs in a fresh interpreter: curses.setupterm only takes
    effect once per process, so in-process probes would stick to
    whichever entry was set up first.
    """
    try:
        proc = subprocess.run(
            [
                sys.executable, "-c",
                "import curses, sys; curses.setupterm(sys.argv[1]); "
                "print(curses.tigetnum('colors'))",
                term,
            ],
            capture_output=True, text=True, timeout=30,
        )
    except Exception:
        return None
    if proc.returncode != 0:
        return None
    try:
        return int(proc.stdout.strip())
    except ValueError:
        return None


def has_256color_terminfo():
    # type: () -> bool
    colors = terminfo_colors("xterm-256color")
    return colors is not None and colors >= 256


def low_color_term():
    # type: () -> object
    """A TERM whose entry reports fewer than 256 colours, if any."""
    for name in ("vt100", "xterm", "ansi"):
        colors = terminfo_colors(name)
        if colors is not None and colors < 256:
            return name
    return None


@pytest.fixture(scope="module")
def need_256color():
    if not has_256color_terminfo():
        pytest.skip("256-colour terminfo entry missing")


_SGR = re.compile(r"\x1b\[([0-9;]*)m")
_TOP, _BOTTOM = "▀", "▄"  # U+2580, U+2584, the renderer's block characters


def decode_line(raw):
    # type: (str) -> tuple
    """Decode one rendered line into (pixels, trailing plain text).

    Pixels are (top, bottom) xterm colour numbers, None when
    transparent. Numbers, not letters, are compared: p and q share
    colour 210, so they render identically. Fails on malformed
    sequences, colour left set at the end of the art region, or escapes
    in the text region.
    """
    fg = bg = None
    pixels = []
    pos, end = 0, len(raw)
    while pos < end:
        char = raw[pos]
        if char == "\x1b":
            match = _SGR.match(raw, pos)
            assert match is not None, raw
            codes = match.group(1).split(";")
            idx = 0
            while idx < len(codes):
                code = codes[idx]
                if code in ("0", ""):
                    fg = bg = None
                    idx += 1
                elif (
                    code in ("38", "48")
                    and codes[idx + 1:idx + 2] == ["5"]
                    and idx + 2 < len(codes)
                ):
                    if code == "38":
                        fg = int(codes[idx + 2])
                    else:
                        bg = int(codes[idx + 2])
                    idx += 3
                else:
                    raise AssertionError(
                        f"unexpected SGR {match.group(0)!r}"
                    )
            pos = match.end()
        elif char in (" ", _TOP, _BOTTOM):
            if char == " ":
                pixels.append((None, None))
            elif char == _TOP:
                pixels.append((fg, bg))
            else:
                pixels.append((bg, fg))
            pos += 1
        else:
            text = raw[pos:]
            assert "\x1b" not in text, raw
            assert (fg, bg) == (None, None), raw
            return pixels, text
    assert (fg, bg) == (None, None), raw
    return pixels, ""


def visible_width(raw):
    # type: (str) -> int
    return len(_SGR.sub("", raw))


def expected_cells(top_row, bottom_row):
    # type: (str, str) -> list
    cells = []
    for top, bottom in zip(top_row, bottom_row):
        fg = PALETTE[top] if top != "." else None
        bg = PALETTE[bottom] if bottom != "." else None
        cells.append((fg, bg))
    return cells


def padded(pixels, width):
    # type: (list, int) -> list
    """Pad decoded pixels (trailing blanks are stripped) to full width."""
    return pixels + [(None, None)] * max(width - len(pixels), 0)


def check_hello(text):
    # type: (str) -> None
    lines = text.split("\n")
    assert lines[-2:] == ["", ""]
    art_lines = lines[:-2]
    assert len(art_lines) == 8
    assert text.count(HELLO_TAGLINE) == 1
    for num, raw in enumerate(art_lines):
        assert raw == raw.rstrip(" "), num
        assert visible_width(raw) <= HELLO_MIN_WIDTH, num
        if raw == "":
            raise AssertionError(f"blank art line {num}")
        pixels, trailing = decode_line(raw)
        want = expected_cells(LOGO[2 * num], LOGO[2 * num + 1])
        if 2 <= num <= 4:
            first = 2 * (num - 2)
            want += [(None, None)] * 2 + expected_cells(
                WORD[first], WORD[first + 1]
            )
            assert trailing == "", num
        elif num == 6:
            # The decoded art region runs to the tagline column: logo
            # cells plus the 2-column gap.
            want += [(None, None)] * 2
            assert trailing == HELLO_TAGLINE, num
            assert visible_width(raw) == 25 + len(HELLO_TAGLINE), num
        else:
            assert trailing == "", num
        assert padded(pixels, len(want)) == want, num
    assert max(visible_width(line) for line in art_lines) == HELLO_MIN_WIDTH


def check_done(text):
    # type: (str) -> None
    lines = text.split("\n")
    assert lines[0] == ""
    assert lines[-2:] == ["", ""]
    art_lines = lines[1:-2]
    assert len(art_lines) == 15
    assert text.count(DONE_TAGLINE) == 1
    for num, raw in enumerate(art_lines):
        assert raw == raw.rstrip(" "), num
        assert visible_width(raw) <= DONE_MIN_WIDTH, num
        if raw == "":
            raise AssertionError(f"blank art line {num}")
        pixels, trailing = decode_line(raw)
        want = expected_cells(MASCOT[2 * num], MASCOT[2 * num + 1])
        if num == 8:
            # The decoded art region runs to the caption column: mascot
            # cells plus the 2-column gap.
            want += [(None, None)] * 2
            assert trailing == DONE_TAGLINE, num
        else:
            assert trailing == "", num
        assert padded(pixels, len(want)) == want, num
    captioned = art_lines[8]
    assert visible_width(captioned) == 25 + len(DONE_TAGLINE) == DONE_MIN_WIDTH
    assert max(visible_width(line) for line in art_lines) == DONE_MIN_WIDTH


_CHECKS = {"hello": check_hello, "done": check_done}


@pytest.mark.parametrize("which", ["hello", "done"])
def test_renders_on_a_capable_terminal(need_256color, which):
    code, out = run_on_pty(
        [sys.executable, "-I", str(ART), which], art_env(), 100
    )
    assert code == 0
    _CHECKS[which](out)


@pytest.mark.parametrize("which", ["hello", "done"])
def test_prints_nothing_without_a_terminal(which):
    proc = subprocess.run(
        [sys.executable, "-I", str(ART), which],
        capture_output=True, text=True, timeout=60, env=art_env(),
    )
    assert proc.returncode == 0
    assert proc.stdout == ""


@pytest.mark.parametrize("which", ["hello", "done"])
@pytest.mark.parametrize(
    "change",
    [{"NO_COLOR": "1"}, {"TERM": None}, {"TERM": "dumb"}],
    ids=["no-color", "term-unset", "term-dumb"],
)
def test_prints_nothing_when_a_gate_fails(need_256color, which, change):
    code, out = run_on_pty(
        [sys.executable, "-I", str(ART), which], art_env(**change), 100
    )
    assert code == 0
    assert out == ""


def test_empty_no_color_still_shows_art(need_256color):
    code, out = run_on_pty(
        [sys.executable, "-I", str(ART), "hello"], art_env(NO_COLOR=""), 100
    )
    assert code == 0
    check_hello(out)


def test_installer_runs_the_helper_isolated():
    script = installer.SCRIPT.read_text(encoding="utf-8")
    assert 'python3 -I "$SCRIPT_DIR/art.py"' in script


@pytest.mark.parametrize("which", ["hello", "done"])
def test_prints_nothing_on_a_low_colour_terminal(need_256color, which):
    term = low_color_term()
    if term is None:
        pytest.skip("no low-colour terminfo entry available")
    code, out = run_on_pty(
        [sys.executable, "-I", str(ART), which], art_env(TERM=term), 100
    )
    assert code == 0
    assert out == ""


@pytest.mark.parametrize("which", ["hello", "done"])
def test_prints_nothing_when_blocks_are_not_encodable(need_256color, which):
    # -I ignores PYTHONIOENCODING, so this runs without it; the gate is
    # the same either way.
    code, out = run_on_pty(
        [sys.executable, str(ART), which],
        art_env(PYTHONIOENCODING="ascii"),
        100,
    )
    assert code == 0
    assert out == ""


@pytest.mark.parametrize(
    "which, narrow, wide",
    [
        ("hello", HELLO_MIN_WIDTH - 1, HELLO_MIN_WIDTH),
        ("done", DONE_MIN_WIDTH - 1, DONE_MIN_WIDTH),
    ],
)
def test_prints_only_when_wide_enough(need_256color, which, narrow, wide):
    argv = [sys.executable, "-I", str(ART), which]
    code, out = run_on_pty(argv, art_env(), narrow)
    assert (code, out) == (0, "")
    code, out = run_on_pty(argv, art_env(), wide)
    assert code == 0
    _CHECKS[which](out)


@pytest.mark.parametrize("argv", [[], ["bogus"], ["hello", "extra"], ["--help"]])
def test_unknown_arguments_exit_2_with_no_output(argv):
    proc = subprocess.run(
        [sys.executable, "-I", str(ART), *argv],
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 2
    assert proc.stdout == ""


def test_unknown_argument_exits_2_on_a_terminal(need_256color):
    code, out = run_on_pty(
        [sys.executable, "-I", str(ART), "bogus"], art_env(), 100
    )
    assert code == 2
    assert out == ""


@pytest.mark.parametrize("which", ["hello", "done"])
@pytest.mark.parametrize(
    "term",
    ["xterm-\x01\x02bogus", "A" * 10000, "\x1b[38;5;28m"],
    ids=["control-chars", "very-long", "escape-sequence"],
)
def test_hostile_term_prints_nothing(need_256color, which, term):
    code, out = run_on_pty(
        [sys.executable, "-I", str(ART), which], art_env(TERM=term), 100
    )
    assert code == 0
    assert out == ""


@pytest.mark.parametrize("which", ["hello", "done"])
@pytest.mark.parametrize(
    "columns",
    ["99999999999999999999", "-5", "wide", ""],
    ids=["huge", "negative", "non-numeric", "empty"],
)
def test_hostile_columns_is_ignored(need_256color, which, columns):
    # The window size rules; COLUMNS cannot break or shrink the art.
    code, out = run_on_pty(
        [sys.executable, "-I", str(ART), which],
        art_env(COLUMNS=columns),
        100,
    )
    assert code == 0
    _CHECKS[which](out)


@pytest.mark.parametrize("which", ["hello", "done"])
def test_zero_sized_window_prints_nothing(need_256color, which):
    code, out = run_on_pty(
        [sys.executable, "-I", str(ART), which], art_env(), 0, rows=0
    )
    assert code == 0
    assert out == ""


def test_closed_stdout_prints_nothing(monkeypatch):
    art = load_art_module()
    closed = io.StringIO()
    closed.close()
    monkeypatch.setattr(sys, "stdout", closed)
    assert art.main(["hello"]) == 0


# -- install.sh integration ----------------------------------------------------


def run_script_bytes(*argv):
    # type: (*str) -> subprocess.CompletedProcess
    return subprocess.run(
        ["bash", str(installer.SCRIPT), *argv],
        input=b"",
        capture_output=True,
        timeout=60,
    )


def run_script_on_pty(lab, *argv, cols=100):
    # type: (dict, *str, int) -> tuple
    """Run install.sh with stdout on a pty; lab env plus terminal knobs."""
    return run_on_pty(
        ["bash", str(installer.SCRIPT), *argv], art_env(), cols
    )


@pytest.mark.parametrize(
    "argv",
    [
        ("install", "--run-as", installer.USER, "--dry-run"),
        ("upgrade", "--dry-run"),
        ("uninstall", "--dry-run"),
    ],
    ids=["install", "upgrade", "uninstall"],
)
def test_piped_output_has_no_escapes(lab, argv):
    if argv[0] == "upgrade":
        installer.make_installed_housesitter(
            lab["root"] / "opt" / "housesitter"
        )
    proc = run_script_bytes(*argv)
    assert proc.returncode == 0
    assert b"\x1b" not in proc.stdout


def test_piped_real_upgrade_has_no_escapes(lab, monkeypatch):
    installer.seed_restartable_upgrade(lab)
    monkeypatch.setenv("FAKE_SYSTEMCTL_ACTIVE", "1")
    proc = run_script_bytes("upgrade", "--restart-musegadget")
    assert proc.returncode == 0
    assert b"\x1b" not in proc.stdout


def test_pty_upgrade_shows_hello_and_done(lab, monkeypatch, need_256color):
    installer.seed_restartable_upgrade(lab)
    monkeypatch.setenv("FAKE_SYSTEMCTL_ACTIVE", "1")
    code, out = run_script_on_pty(lab, "upgrade", "--restart-musegadget")
    assert code == 0
    assert out.count(HELLO_TAGLINE) == 1
    assert out.count(DONE_TAGLINE) == 1
    assert out.index(HELLO_TAGLINE) < out.index(
        "installed housesitter.describe.json"
    )
    assert out.index(
        "checking that housesitter-serve stays up"
    ) < out.index(DONE_TAGLINE)
    assert "\n\ndone: upgrade complete" in out


def test_pty_upgrade_hides_done_when_restart_fails(lab, monkeypatch, need_256color):
    installer.seed_restartable_upgrade(lab)
    monkeypatch.setenv("FAKE_SYSTEMCTL_ACTIVE", "1")
    monkeypatch.setenv("FAKE_SUDO_FAIL_RESTART", "1")
    code, out = run_script_on_pty(lab, "upgrade")
    assert code == 0
    assert DONE_TAGLINE not in out
    assert "done: upgrade complete" in out


def test_pty_upgrade_hides_done_when_serve_flaps(lab, monkeypatch, need_256color):
    installer.seed_restartable_upgrade(lab)
    monkeypatch.setenv("FAKE_SYSTEMCTL_STATES", "active,activating")
    code, out = run_script_on_pty(lab, "upgrade")
    assert code == 0
    assert out.count(HELLO_TAGLINE) == 1
    assert DONE_TAGLINE not in out
    assert installer.NOT_STAYING_UP_LINE in out
    assert (
        "checking that housesitter-serve stays up\n"
        "done: upgrade complete" in out
    )


def test_pty_real_install_shows_hello_and_done(installing_lab, need_256color):
    code, out = run_script_on_pty(
        installing_lab, "install", "--run-as", installer.USER
    )
    assert code == 0
    assert out.count(HELLO_TAGLINE) == 1
    assert out.count(DONE_TAGLINE) == 1
    assert "\n\ndone: install complete" in out


@pytest.mark.parametrize(
    "argv",
    [
        ("install", "--run-as", installer.USER, "--dry-run"),
        ("upgrade", "--dry-run"),
        ("uninstall", "--dry-run"),
    ],
    ids=["install", "upgrade", "uninstall"],
)
def test_pty_dry_runs_show_hello_but_no_done(lab, need_256color, argv):
    if argv[0] == "upgrade":
        installer.make_installed_housesitter(
            lab["root"] / "opt" / "housesitter"
        )
    elif argv[0] == "uninstall":
        installer.seed_uninstall_target(lab)
    code, out = run_script_on_pty(lab, *argv)
    assert code == 0
    assert out.count(HELLO_TAGLINE) == 1
    assert DONE_TAGLINE not in out
    assert out.index(HELLO_TAGLINE) < out.index("would ")


@pytest.mark.parametrize(
    "argv", [("install", "--run-as"), ("frobnicate", "--dry-run")]
)
def test_pty_errors_show_no_hello(lab, need_256color, argv):
    code, out = run_script_on_pty(lab, *argv)
    assert code != 0
    assert HELLO_TAGLINE not in out


def test_install_survives_a_broken_helper(lab, tmp_path):
    """show_art tolerates a missing helper and a failing one silently."""
    checkout = tmp_path / "checkout"
    (checkout / "install").mkdir(parents=True)
    for name in ("install.sh", "config.example.json",
                 "housesitter-serve.service.in"):
        (checkout / "install" / name).write_bytes(
            (installer.ROOT / "install" / name).read_bytes()
        )
    script = checkout / "install" / "install.sh"
    argv = ("install", "--run-as", installer.USER, "--dry-run")
    # Missing helper: no art.py in the copy.
    proc = subprocess.run(
        ["bash", str(script), *argv],
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0
    assert proc.stdout.splitlines()[-1] == "dry run: nothing was changed"
    # Failing helper that shouts on stderr: skipped, stderr hidden.
    (checkout / "install" / "art.py").write_text(
        'import sys; sys.stderr.write("BOOM\\n"); sys.exit(3)\n',
        encoding="utf-8",
    )
    proc = subprocess.run(
        ["bash", str(script), *argv],
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0
    assert "BOOM" not in proc.stdout
    assert "BOOM" not in proc.stderr
