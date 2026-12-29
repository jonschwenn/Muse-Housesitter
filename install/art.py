#!/usr/bin/env python3
"""Terminal art for the Housesitter installer.

install.sh runs this as the owner (never via sudo) to say hello at the
start of an install, upgrade or uninstall, and to sign off with the
mascot when a real install or upgrade finishes.

Usage: python3 -I install/art.py hello|done

The pixel maps below are the design files: one character per pixel,
"." is transparent, other letters are xterm-256 colours (see PALETTE),
so a reviewer can see the art in the source. Rows render as half-block
characters, two pixel rows per text line.

The art prints only when the terminal can show it: stdout is a
terminal, NO_COLOR is unset or empty, TERM names a 256-colour terminal,
stdout's encoding holds the block characters, and the terminal is wide
enough for the picture. Otherwise this prints nothing and exits 0. It
never raises: any failure prints nothing and exits 0. An unknown
argument prints nothing and exits 2.
"""

from __future__ import annotations

import os
import sys

# --- pixel maps: one character per pixel, "." is transparent ----------------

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

# xterm-256 colour number for each pixel letter.
PALETTE = {
    "k": 16, "r": 161, "t": 180, "c": 223, "g": 95, "p": 210,
    "v": 141, "w": 231, "G": 28, "y": 222, "b": 234, "i": 230,
    "q": 210,
}

# --- rendering ---------------------------------------------------------------

# Half-block characters. The escape byte is built from its code point:
# no raw escape bytes appear in this file.
TOP_HALF = "▀"  # U+2580 upper half block
BOTTOM_HALF = "▄"  # U+2584 lower half block
_ESC = "\x1b"
RESET = _ESC + "[0m"

HELLO_TAGLINE = "keeping an eye on the house for Muse"
DONE_TAGLINE = "the house is in good hands"

_GAP = 2  # text columns between the picture and the wordmark/caption
_WORD_TOP_LINE = 2  # hello: wordmark art sits on logo text lines 2-4
_HELLO_TAGLINE_LINE = 6  # hello: tagline under the wordmark
_DONE_TAGLINE_LINE = 8  # done: caption at about face height
_HELLO_TAGLINE_COL = len(LOGO[0]) + _GAP
_DONE_TAGLINE_COL = len(MASCOT[0]) + _GAP
HELLO_MIN_WIDTH = _HELLO_TAGLINE_COL + len(WORD[0])
DONE_MIN_WIDTH = _DONE_TAGLINE_COL + len(DONE_TAGLINE)


def _cells(top_row: str, bottom_row: str) -> list:
    """Turn two pixel rows into (character, fg, bg) cells per column."""
    cells = []
    for top, bottom in zip(top_row, bottom_row):
        if top == "." and bottom == ".":
            cells.append((" ", None, None))
        elif bottom == ".":
            cells.append((TOP_HALF, PALETTE[top], None))
        elif top == ".":
            cells.append((BOTTOM_HALF, PALETTE[bottom], None))
        else:
            cells.append((TOP_HALF, PALETTE[top], PALETTE[bottom]))
    return cells


def _render(cells: list, text: str = "", text_col: int = 0) -> str:
    """Render cells, plus optional plain text, into one visible line.

    Colours are reset before any transparent cell that follows a
    background, and at the end of every coloured line, so no colour
    bleeds. Lines never end with spaces.
    """
    parts: list[str] = []
    fore = back = None
    width = 0
    for char, fg, bg in cells:
        width += 1
        if fg is None:
            if fore is not None or back is not None:
                parts.append(RESET)
                fore = back = None
            parts.append(char)
            continue
        if back is not None and bg is None:
            parts.append(RESET)
            fore = back = None
        seq = []
        if fg != fore:
            seq.append(f"38;5;{fg}")
        if bg != back:
            seq.append(f"48;5;{bg}")
        if seq:
            parts.append(_ESC + "[" + ";".join(seq) + "m")
        fore, back = fg, bg
        parts.append(char)
    raw = "".join(parts)
    line = raw.rstrip(" ")
    visible = width - (len(raw) - len(line))
    if text:
        if fore is not None or back is not None:
            line += RESET
        line += " " * (text_col - visible) + text
    elif fore is not None or back is not None:
        line += RESET
    return line


def _hello_lines() -> list[str]:
    """The logo with the wordmark to its right and a tagline under it."""
    lines = []
    for num in range(len(LOGO) // 2):
        cells = _cells(LOGO[2 * num], LOGO[2 * num + 1])
        if _WORD_TOP_LINE <= num < _WORD_TOP_LINE + len(WORD) // 2:
            first = 2 * (num - _WORD_TOP_LINE)
            pair = _cells(WORD[first], WORD[first + 1])
            cells += [(" ", None, None)] * _GAP + pair
            lines.append(_render(cells))
        elif num == _HELLO_TAGLINE_LINE:
            lines.append(_render(cells, HELLO_TAGLINE, _HELLO_TAGLINE_COL))
        else:
            lines.append(_render(cells))
    return lines


def _done_lines() -> list[str]:
    """The mascot with a caption to its right at about face height."""
    lines = []
    for num in range(len(MASCOT) // 2):
        cells = _cells(MASCOT[2 * num], MASCOT[2 * num + 1])
        if num == _DONE_TAGLINE_LINE:
            lines.append(_render(cells, DONE_TAGLINE, _DONE_TAGLINE_COL))
        else:
            lines.append(_render(cells))
    return lines


def _compose(which: str) -> str:
    if which == "hello":
        return "".join(line + "\n" for line in _hello_lines()) + "\n"
    return "\n" + "".join(line + "\n" for line in _done_lines()) + "\n"


# --- gates: every one must pass before anything prints -----------------------


def _has_256_colours() -> bool:
    try:
        import curses
    except ImportError:
        return False
    try:
        curses.setupterm()
        return curses.tigetnum("colors") >= 256
    except Exception:
        return False


def _blocks_encodable() -> bool:
    encoding = getattr(sys.stdout, "encoding", None)
    if not encoding:
        return False
    try:
        (TOP_HALF + BOTTOM_HALF).encode(encoding)
    except (LookupError, TypeError, UnicodeError):
        return False
    return True


def _terminal_width() -> int:
    """Stdout's terminal width from the window size, else 0.

    COLUMNS is ignored on purpose: it is a user override, and the
    window size is the ground truth for whether a picture fits.
    """
    try:
        return os.get_terminal_size(sys.stdout.fileno()).columns
    except (AttributeError, OSError, ValueError):
        return 0


def _should_print(width: int) -> bool:
    if not sys.stdout.isatty():
        return False
    if os.environ.get("NO_COLOR"):
        return False
    term = os.environ.get("TERM")
    if not term or term == "dumb":
        return False
    if not _has_256_colours():
        return False
    if not _blocks_encodable():
        return False
    return _terminal_width() >= width


def _main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in ("hello", "done"):
        return 2
    width = HELLO_MIN_WIDTH if argv[0] == "hello" else DONE_MIN_WIDTH
    if not _should_print(width):
        return 0
    try:
        sys.stdout.write(_compose(argv[0]))
    except Exception:
        # A dead or closed stdout: fall silent, and point stdout at
        # /dev/null so the shutdown flush cannot complain either.
        try:
            sys.stdout = open(os.devnull, "w")
        except Exception:
            pass
        return 0
    return 0


def main(argv: list[str]) -> int:
    """Run the helper. argv holds the arguments without the program name."""
    try:
        return _main(argv)
    except Exception:
        return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
