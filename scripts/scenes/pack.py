"""Draws abc's nine opening scenes (`land.py`) and stores each in `src/agent_bridge/chat/scene_data/<key>.bin`, the
form `chat/scene.py` reads. Run from the repository's root: python scripts/scenes/pack.py [KEY ...] (no packages needed; with keys, only those).

A file is zlib-compressed: b"ABCS", the version (1 byte), the width and height in pixels (1 byte each), the number of
frames (2 bytes), the number of colours (1 byte) and each colour as 3 bytes of red, green and blue; then the first frame,
one colour index a pixel, row by row; then, for each frame from the second and last for the first again, the pixels that
change from the frame before: their count (2 bytes), then each pixel's place (2 bytes) and new colour index (1 byte).
Numbers are little-endian. About 45 pixels change a frame, so a frame is drawn again in only the cells it changes.
"""

from __future__ import annotations

import struct
import sys
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import importlib

import land

# The modules that draw scenes, each with `SCENES` as `land.SCENES`.
MODULES = ("land", "coast_north", "night_worlds", "woods", "open_land")
OUT = Path(__file__).resolve().parents[2] / "src" / "agent_bridge" / "chat" / "scene_data"

# The key of each scene, as `chat/scene.py` names it, from its landscape and palette in `land.py`.
KEYS = {
    ("Blossom river", "Sakura"): "sakura",
    ("Blossom river", "Mint lagoon"): "mint",
    ("Blossom river", "Autumn"): "autumn",
    ("Meadow at sunset", "Golden hour"): "golden",
    ("Meadow at sunset", "Navy tide"): "navy",
    ("Meadow at sunset", "Lavender dusk"): "lavender",
    ("Milky Way", "Violet"): "violet",
    ("Milky Way", "Aurora teal"): "aurora",
    ("Milky Way", "Rose"): "rose",
    ("Lighthouse", "Night"): "lighthouse",
    ("Aurora fjord", "Night"): "fjord",
    ("Rain city", "Neon"): "rain",
    ("Alien world", "Violet"): "alien",
    ("Snow cabin", "Dawn"): "cabin-dawn",
    ("Snow cabin", "Day"): "cabin-day",
    ("Snow cabin", "Night"): "cabin-night",
    ("Fireflies", "Dusk"): "fireflies",
    ("Desert", "Day"): "desert-day",
    ("Desert", "Twilight"): "desert-twilight",
    ("Desert", "Night"): "desert-night",
    ("Deer in mist", "Golden"): "deer",
}


def pack(frames: list[list[list[str]]]) -> bytes:
    colours: dict[str, int] = {}
    images = [bytes(colours.setdefault(c, len(colours)) for row in img for c in row) for img in frames]
    if len(colours) > 255:
        raise ValueError(f"{len(colours)} colours: at most 255")
    out = bytearray(b"ABCS")
    out += struct.pack("<BBBHB", 1, len(frames[0][0]), len(frames[0]), len(images), len(colours))
    for colour in colours:
        out += bytes.fromhex(colour[1:])
    out += images[0]
    for index in range(1, len(images) + 1):
        before, now = images[index - 1], images[index % len(images)]
        changed = [(place, value) for place, (old, value) in enumerate(zip(before, now, strict=True)) if old != value]
        out += struct.pack("<H", len(changed))
        for place, value in changed:
            out += struct.pack("<HB", place, value)
    return zlib.compress(bytes(out), 9)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    only = set(sys.argv[1:])  # keys to pack; all with none named
    for module in MODULES:
        try:
            scenes = importlib.import_module(module).SCENES
        except ModuleNotFoundError:
            continue
        for title, make, palettes in scenes:
            for name, palette in palettes.items():
                key = KEYS[(title, name)]
                if only and key not in only:
                    continue
                pack_one(key, make, palette)


def pack_one(key: str, make, palette: dict) -> None:  # noqa: ANN001 - a scene function of a module
    data = pack(land.frames_of(make(palette)))
    (OUT / f"{key}.bin").write_bytes(data)
    print(f"{key}: {len(data):,} bytes")


if __name__ == "__main__":
    main()
