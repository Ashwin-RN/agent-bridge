"""Pictures of a scene as a terminal would show it, to look at while drawing one. Each pixel of the 96 x 32 scene is
drawn as a block of SCALE x SCALE, so a terminal cell (one column, two pixels) is SCALE wide and 2 x SCALE tall.

    uv run --with pillow python scripts/scenes/preview.py MODULE SCENE OUT_DIR [--frames 0,48,96,144] [--gif]

MODULE is a file in this folder (`land`, or a new one), SCENE the title in its `SCENES`, OUT_DIR where the pictures go:
one PNG a palette with the frames asked for side by side, and with --gif a GIF of the whole loop at 20 frames a second.
"""

from __future__ import annotations

import argparse
import importlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import land
from PIL import Image

SCALE = 4


def picture(img: list[list[str]], scale: int = SCALE) -> Image.Image:
    out = Image.new("RGB", (len(img[0]) * scale, len(img) * scale))
    for y, row in enumerate(img):
        for x, colour in enumerate(row):
            rgb = tuple(int(colour[i:i + 2], 16) for i in (1, 3, 5))
            out.paste(rgb, (x * scale, y * scale, (x + 1) * scale, (y + 1) * scale))
    return out


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("module")
    parser.add_argument("scene")
    parser.add_argument("out")
    parser.add_argument("--frames", default="0,48,96,144")
    parser.add_argument("--gif", action="store_true")
    args = parser.parse_args()
    module = importlib.import_module(args.module)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    wanted = [int(n) for n in args.frames.split(",")]
    for title, make, palettes in module.SCENES:
        if title != args.scene:
            continue
        for name, palette in palettes.items():
            frames = land.frames_of(make(palette))
            shots = [picture(frames[n % len(frames)]) for n in wanted]
            # one above the other: a wide scene's frames side by side would be too wide to look at
            sheet = Image.new("RGB", (shots[0].width, sum(s.height for s in shots) + 8 * (len(shots) - 1)), "white")
            y = 0
            for shot in shots:
                sheet.paste(shot, (0, y))
                y += shot.height + 8
            stem = f"{title}-{name}".replace(" ", "_").lower()
            sheet.save(out / f"{stem}.png")
            print(out / f"{stem}.png")
            if args.gif:
                gif = [picture(f, 4) for f in frames]
                gif[0].save(out / f"{stem}.gif", save_all=True, append_images=gif[1:], duration=50, loop=0)
                print(out / f"{stem}.gif")


if __name__ == "__main__":
    main()
