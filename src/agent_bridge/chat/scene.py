"""The opening scene: a moving pixel-art landscape at the top of a new window, and the small picture beside the header.

A scene is 96 x 32 pixels drawn as 96 columns by 16 rows of text, two pixels a cell: the upper half block with the top
pixel as its colour and the bottom one as its background. It was drawn once (`scripts/scenes/`) and is kept in
`scene_data/<look>.bin`: the first frame, then the pixels each frame changes, about 45 of 3,072. Playing it costs only
those cells: a frame draws again only the rows it changes, from a timer of its own that stops for good on the first
key, when a turn starts, or when the conversation has a message. Then the scene stays as a still picture and scrolls
up with the conversation. Nothing of it is read before the window is up, and nothing at all with `scene` off
(`theme.OFF`), in a window too small (`fits`), or on a terminal without 24-bit colour.

Which landscape, the colours over the palette and the working glyphs come from the look (`theme.LOOKS`).
"""

from __future__ import annotations

import struct
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources

from rich.segment import Segment
from rich.style import Style
from textual.geometry import Region
from textual.strip import Strip
from textual.timer import Timer
from textual.widget import Widget

from agent_bridge.chat import theme

FRAME_SECONDS = 0.05  # 20 frames a second: a scene's 192 frames are a 9.6 s loop
CUT_FROM = 58  # from this width (the transcript's) a scene shows: whole, or cut around its subject (`FOCUS`)
ROWS_FROM = 32  # and only in a window this tall: the scene takes 16 rows
MIDDLE = 96  # a scene's picture is this wide, in the middle of the art; the art carries it on to each side
# The column each landscape is cut around, in its middle picture: where the sun, the river's bend, the galaxy's core
# are.
FOCUS = {"blossom": 50, "meadow": 46, "night": 52, "lighthouse": 66, "fjord": 52, "rain": 44, "alien": 50, "fireflies": 48, "deer": 62, "cabin": 42,
         "desert": 50}
HALF = "▀"


@dataclass(frozen=True)
class Art:
    """A scene as it is kept: size in pixels, its colours, its first frame (one colour index a pixel, row by row), and
    for each frame the pixels it changes from the one before, as (place, colour index); the first frame's are from the
    last one, so the frames loop."""

    width: int
    height: int
    colours: tuple[str, ...]
    first: bytes
    changes: tuple[tuple[tuple[int, int], ...], ...]


@lru_cache(maxsize=2)
def art(look: str) -> Art:
    """The scene of a look, read from the package (`scene_data`); raises OSError or ValueError on a file that is
    missing or not of this form."""
    data = zlib.decompress(resources.files("agent_bridge.chat.scene_data").joinpath(f"{look}.bin").read_bytes())
    if data[:4] != b"ABCS":
        raise ValueError(f"{look}.bin is not a scene")
    version, width, height, count, ncolours = struct.unpack_from("<BBBHB", data, 4)
    if version != 1:
        raise ValueError(f"{look}.bin: version {version}")
    at = 10
    colours = tuple(f"#{data[at + 3 * n:at + 3 * n + 3].hex().upper()}" for n in range(ncolours))
    at += 3 * ncolours
    first = data[at:at + width * height]
    at += width * height
    changes = []
    for _ in range(count):
        (many,) = struct.unpack_from("<H", data, at)
        at += 2
        changes.append(tuple(struct.iter_unpack("<HB", data[at:at + 3 * many])))
        at += 3 * many
    # the frame after the last is the first: its changes are kept first, as frame 0's
    return Art(width, height, colours, first, (changes[-1], *changes[:-1]))


def fits(columns: int, rows: int) -> bool:
    """Whether a scene shows in a transcript this wide, in a window this tall."""
    return rows >= ROWS_FROM and columns >= CUT_FROM


def columns_of(width: int, focus: int, columns: int) -> tuple[int, ...]:
    """The art's column (pixel x) drawn in each of `columns` cells. As wide as the art or narrower: the art cut down
    around `focus`, at the middle of what shows. Wider: the art whole in the middle and, beyond each of its edges, the
    art again turned round, so the landscape runs on to the window's edges."""
    if columns <= width:
        start = min(max(focus - columns // 2, 0), width - columns)
        return tuple(range(start, start + columns))
    left = (columns - width) // 2
    out = []
    for cell in range(columns):
        x = cell - left
        while not 0 <= x < width:  # turned round at each edge
            x = -x - 1 if x < 0 else 2 * width - x - 1
        out.append(x)
    return tuple(out)


class SceneView(Widget):
    """The scene, playing until `stop`. `moving` says whether it still plays; `frames` counts the frames drawn."""

    DEFAULT_CSS = """
    SceneView {
        height: auto;
        width: 1fr;
    }
    """

    def __init__(self, look: str) -> None:
        super().__init__(classes="scene")
        self.look = look
        self.family = theme.LOOKS[look].family
        self.art = art(look)
        self.pixels = bytearray(self.art.first)
        self.frame = 0
        self.frames = 0
        self.moving = True
        self._timer: Timer | None = None
        self._styles: dict[tuple[int, int], Style] = {}
        self._strips: dict[int, Strip] = {}
        self._xs: tuple[int, ...] | None = None  # the art's column drawn in each cell, by `columns_of`
        self._at: dict[int, list[int]] = {}  # and the other way: the cells that draw each column
        self._xs_width = -1  # the width they were worked out at
        self.on_frame: Callable[[int], None] | None = None  # told each frame, for the header's picture

    # --- size ---

    def get_content_height(self, container, viewport, width: int) -> int:
        return self.art.height // 2 if self._shows(width) else 0

    def _shows(self, width: int) -> bool:
        size = self.app.size if self.is_attached else None
        return fits(width, size.height if size is not None else ROWS_FROM)

    def _columns_now(self) -> tuple[int, ...] | None:
        """The art's column in each cell, worked out again whenever the width differs from the one they were worked
        out at. Read as each line is drawn, so the first drawing at a width is always whole: a frame draws only the
        cells it changes, and a cell no frame changes would keep forever what an earlier drawing gave it."""
        width = self.size.width
        if width != self._xs_width:
            self._xs_width = width
            self._xs = None
            self._at = {}
            if self._shows(width):
                focus = FOCUS[self.family] + (self.art.width - MIDDLE) // 2
                self._xs = columns_of(self.art.width, focus, width)
                for cell, x in enumerate(self._xs):
                    self._at.setdefault(x, []).append(cell)
            self._strips.clear()
        return self._xs

    def on_resize(self) -> None:
        self.refresh()

    # --- playing ---

    def on_mount(self) -> None:
        if self.moving:
            self._timer = self.set_interval(FRAME_SECONDS, self.step)

    def stop(self) -> None:
        """Stops the scene for good: it stays as it is now."""
        self.moving = False
        if self._timer is not None:
            self._timer.stop()
            self._timer = None

    def step(self) -> None:
        """The next frame: its changed pixels, and only the cells they are in drawn again, so a frame writes to the
        terminal a few dozen cells, not whole rows."""
        if not self.moving:
            return
        self.frame = (self.frame + 1) % len(self.art.changes)
        self.frames += 1
        width = self.art.width
        cells: set[tuple[int, int]] = set()
        for place, value in self.art.changes[self.frame]:
            self.pixels[place] = value
            cells.add((place // width // 2, place % width))
        if self._columns_now() is not None:
            at = self._at
            shown = [Region(cell, row, 1, 1) for row, x in cells for cell in at.get(x, ())]
            for row in {row for row, x in cells if x in at}:
                self._strips.pop(row, None)
            if shown:
                self.refresh(*shown)
        if self.on_frame is not None:
            self.on_frame(self.frames)

    # --- drawing ---

    def _style(self, top: int, bottom: int) -> Style:
        found = self._styles.get((top, bottom))
        if found is None:
            colours = self.art.colours
            found = self._styles[(top, bottom)] = Style(color=colours[top], bgcolor=colours[bottom])
        return found

    def render_line(self, y: int) -> Strip:
        xs = self._columns_now()
        if xs is None or y >= self.art.height // 2:
            return Strip.blank(self.size.width)
        found = self._strips.get(y)
        if found is None:
            width, pixels = self.art.width, self.pixels
            top, bottom = 2 * y * width, (2 * y + 1) * width
            segments = [Segment(HALF, self._style(pixels[top + x], pixels[bottom + x])) for x in xs]
            found = self._strips[y] = Strip(Segment.simplify(segments)).extend_cell_length(self.size.width)
        return found


# --- the header's picture ---------------------------------------------------------------------------------------
# Nine pixels by six, three lines of the header: a blossom tree with a falling petal, a sun whose rays turn, a crescent
# moon with two stars that twinkle. Letters are colours: "a" the look's BRAND, "b" its BRAND_SHIMMER, "c" its third;
# "." is nothing. 16 frames, taken from the scene's frame count.

AVATAR_FRAMES = 16
_TREE = ("..aaaa...", ".aabaaaa.", "aabaaabaa", ".aaaaaaa.", "....c....", "...cc....")
_SUN = ("c...c...c", ".c.aaa.c.", "c.abbaa.c", "c.abaaa.c", ".c.aaa.c.", "c...c...c")
_SUN_TURNED = ("..c...c..", "c..aaa..c", "..abbaa..", "..abaaa..", "c..aaa..c", "..c...c..")
_MOON = ("..bbbb...", ".bba.....", "bba......", "bba......", ".bba.....", "..bbbb...")
TRUNK = {"dark": "#8A5A4A", "light": "#6A3A2A"}

# The pictures of the scenes from photographs, each frame's rows by family; their colours are the look's own
# (`Look.marks_dark`, `marks_light`).
_TOWER = ("b....c...", ".bbbbb...", ".....a...", ".....a.cc", ".....a.aa", "....aaaaa")
_TOWER_SHORT = (".....c...", "...bbb...") + _TOWER[2:]
_TOWER_FLARE = ("....bcb..", "...bbbbb.") + _TOWER[2:]
_TOWER_DARK = (".....c...", ".....b...") + _TOWER[2:]
_LIGHTS = ("a.ab.a..a", "aabbaa.aa", ".a.b..a..")
_PEAKS = ("....c....", "...ccc.c.", "..ccccccc")
_SIGN = (".c..c.c..", "aaaaaaaaa", "abbabbaba", "aaaaaaaaa", ".a.b.a.b.", "..a.b.a..")
_GALAXY = ("...aba...", "..abbba..", "...aba...")
_GALAXY_TURNED = ("..a...a..", "..abbba..", "..a...a..")
_SPIRES = (".c.....c.", "cc..b..cc", "ccccccccc")
_STAG = ("a.a...a.a", ".aa...aa.", "..aa.aa..", "...aaa...", "..caaac..", "....a....")
_STAG_EARS = ("a.a...a.a", ".aa...aa.", ".aaa.aaa.", "...aaa...", "...aaa...", "....a....")
_CABIN = ("......b..", "....bba..", "..bbbbbb.", "..acaaca.", "..aaaaaa.", "bbbbbbbbb")
_DUNE = ("......b..", ".....bbb.", "......b..", "....cca..", "..ccaaaa.", "ccaaaaaaa")
_WOOD = ("a.......a", "a.......a", "a.......a", "a.......a", "a.......a", "aa.....aa")
_FIREFLIES = ((3, 0, 0), (6, 1, 5), (2, 2, 9), (4, 2, 3), (5, 3, 12), (2, 4, 7))  # x, y, beat


def _shift(row: str, by: int) -> str:
    """The row turned round by `by` pixels, right when positive."""
    return row[-by:] + row[:-by]


def _rows(family: str, frame: int) -> tuple[str, ...]:
    if family == "lighthouse":  # the beam long, short, a flare as it faces us, dark, and back
        return (_TOWER, _TOWER, _TOWER, _TOWER, _TOWER, _TOWER, _TOWER_SHORT, _TOWER_SHORT, _TOWER_FLARE, _TOWER_DARK,
                _TOWER_DARK, _TOWER_DARK, _TOWER_SHORT, _TOWER_SHORT, _TOWER, _TOWER)[frame]
    if family == "fjord":  # the curtains drift a pixel either way
        by = (0, 1, 0, -1)[frame // 4]
        return tuple(_shift(row, by) for row in _LIGHTS) + _PEAKS
    if family == "rain":  # a sign's glyph goes out, a window goes dark, the reflection wavers
        rows = list(_SIGN)
        if frame in (5, 6):
            rows[2] = "abbabaaba"
        if frame == 8:
            rows[0] = ".c..c...."
        if (frame // 4) % 2:
            rows[4], rows[5] = _shift(rows[4], 1), _shift(rows[5], -1)
        return tuple(rows)
    if family == "alien":  # the galaxy's arms turn, the crystal glints
        spires = _SPIRES if frame < 12 else (_SPIRES[0], "cc.....cc", _SPIRES[2])
        return (_GALAXY if (frame // 4) % 2 == 0 else _GALAXY_TURNED) + spires
    if family == "deer":  # a mote of light drifts past; the ears lift
        rows = [list(row) for row in (_STAG_EARS if frame in (6, 7) else _STAG)]
        x, y = 8 - (frame // 4) % 3, 3 - (frame // 6)
        if rows[y][x] == ".":
            rows[y][x] = "b"
        return tuple("".join(row) for row in rows)
    if family == "cabin":  # the smoke drifts off and goes, the window flickers
        rows = [list(row) for row in _CABIN]
        rows[0][6] = "."
        if frame < 12:
            rows[0][6 + frame // 6] = "b"
        if frame in (7, 13):
            rows[3][3] = rows[3][6] = "a"
        return tuple("".join(row) for row in rows)
    if family == "desert":  # the star's cross pulses; a grain of sand blows off the crest
        rows = [list(row) for row in _DUNE]
        if (frame // 2) % 4 == 3:
            rows[0][6] = rows[2][6] = rows[1][5] = rows[1][7] = "."
        x = 4 - frame // 4
        if 0 <= x and rows[2][x] == ".":
            rows[2][x] = "c"
        return tuple("".join(row) for row in rows)
    if family == "fireflies":  # each light blinks on its own beat between the trunks; one rises a row
        rows = [list(row) for row in _WOOD]
        for n, (x, y, beat) in enumerate(_FIREFLIES):
            if n == 1 and frame >= 8:
                y -= 1
            on = (frame + beat) % 16
            if on < 10:
                rows[y][x] = "b" if on < 5 else "c"
        return tuple("".join(row) for row in rows)
    raise KeyError(family)


def avatar(family: str, frame: int) -> list[list[str | None]]:
    """The picture's pixels at a frame, as colours of the look in use (None where there is nothing)."""
    light = theme.current() == "light"
    keys = {"a": theme.BRAND, "b": theme.BRAND_SHIMMER, "c": theme.BRAND}
    look = theme.look()
    if look is not None and theme.LOOKS[look].family == family:
        keys.update(theme.LOOKS[look].marks_light if light else theme.LOOKS[look].marks_dark)
    if family not in ("blossom", "meadow", "night"):
        return [[keys.get(c) for c in row] for row in _rows(family, frame)]
    if family == "blossom":
        keys["c"] = TRUNK["light" if light else "dark"]
        rows = _TREE
    elif family == "meadow":
        rows = _SUN if frame % 8 < 4 else _SUN_TURNED
    else:
        rows = _MOON
    grid = [[keys.get(c) for c in row] for row in rows]
    if family == "blossom":  # a petal falls beside the tree
        x, y = 7 + (frame // 4) % 2, 3 + (frame // 3) % 3
        if grid[y][x] is None:
            grid[y][x] = theme.BRAND_SHIMMER
    elif family == "night":
        for n, (x, y) in enumerate(((7, 1), (5, 3))):
            on = (frame // 2 + n * 4) % 8
            if on:
                grid[y][x] = theme.TEXT if on > 4 else theme.DIM
    return grid


def avatar_lines(family: str, frame: int) -> list[list[tuple[str, str]]]:
    """The picture as three lines of (text, style), two pixels a cell."""
    grid = avatar(family, frame % AVATAR_FRAMES)
    lines = []
    for y in range(0, len(grid), 2):
        line: list[tuple[str, str]] = []
        for top, bottom in zip(grid[y], grid[y + 1], strict=True):
            if top and bottom:
                line.append(("▀", f"{top} on {bottom}"))
            elif top:
                line.append(("▀", top))
            elif bottom:
                line.append(("▄", bottom))
            else:
                line.append((" ", ""))
        lines.append(line)
    return lines
