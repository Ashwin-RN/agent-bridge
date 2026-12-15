"""Two night scenes for abc's opening, drawn as pixels with the tools of `land.py`: a rainy neon street between tower
blocks, and violet alien badlands under a spiral galaxy. Same form as `land.SCENES`: W x 32 pixels, 192 frames.

Each picture is drawn in a middle 96 pixels wide (x 0 to 95 below, `X0` to `X0 + 95` on the scene) and carried on,
calmer, to both edges of the scene: the code works in the middle's own x, which runs below 0 and past 95 on the sides.
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from land import FRAMES, H, W, fbm, h, layer, ramp

MID = 96
X0 = (W - MID) // 2  # where the middle starts on the scene; a multiple of 4, so the dither matches
L, R = -X0, W - X0  # the scene's edges in the middle's x


class Grid:
    """A layer read and written in the middle's x."""

    def __init__(self, rows: list[list]) -> None:
        self.rows = rows

    def get(self, x: int, y: int):
        return self.rows[y][x + X0]

    def set(self, x: int, y: int, c) -> None:
        self.rows[y][x + X0] = c


def side(x: float) -> float:
    """How far out on a side a place is: 0 in the middle, 1 at the scene's edge."""
    return max(0.0, -x / X0, (x - MID + 1) / (R - MID)) if X0 else 0.0


def shifted(put):
    def at(x: int, y: int, c: str, sky_only: bool) -> None:
        put(x + X0, y, c, sky_only)

    return at


# --- scene 1: rain city ------------------------------------------------------------------------------------------
def rain_city(p: dict) -> dict:
    vx, vy = 44, 16  # the vanishing point, a little left of the middle
    back_rows = layer()
    back = Grid(back_rows)
    sx0, sx1, sy0, sy1 = 32, 58, 9, 13  # the neon bar across the street

    def halo(x: float, y: float) -> float:
        dx = max(sx0 - x, 0, x - sx1)
        dy = max(sy0 - y, 0, y - sy1)
        return math.exp(-math.hypot(dx * 0.6, dy) / 3.0)

    def top_l(x: float) -> float:
        return vy - (vx - x) * 0.64

    def bot_l(x: float) -> float:
        return vy + (vx - x) * 0.2

    def top_r(x: float) -> float:
        return vy - (x - vx) * 0.52

    def bot_r(x: float) -> float:
        return vy + (x - vx) * 0.14

    # sky, then the far towers at the end of the street: dark, hazy, few windows
    for y in range(H):
        for x in range(L, R):
            back.set(x, y, ramp(p["sky"], y / 14, x, y))
    for x0, x1, top in ((33, 39, 3), (38, 45, 1), (44, 50, 4), (49, 56, 2)):
        for y in range(top, vy + 1):
            for x in range(x0, x1):
                v = 0.35 + 0.3 * (y / vy) + (0.12 if x == x0 else 0) + 0.8 * halo(x, y)
                c = ramp(p["haze"], v, x, y)
                if (x - x0) % 2 == 1 and y % 2 == 0 and y < vy - 3 and h(x, y, 3) < 0.12:
                    c = p["warm"][3]
                back.set(x, y, c)
    # the two building masses flanking the street, window grids running back to the vanishing point; on the sides
    # they rise past the top of the picture and darken, their ledges running on, a few small warm windows in clusters
    lit_px: list[tuple[int, int]] = []
    for sd in ("l", "r"):
        for x in range(L, R):
            if sd == "l" and x > 36 or sd == "r" and x < 53:
                continue
            top, bot = (top_l(x), bot_l(x)) if sd == "l" else (top_r(x), bot_r(x))
            z = (vx / (vx - x)) if sd == "l" else ((MID - 1 - vx) / (x - vx))  # depth: 1 at the middle's edge
            col_w = 1 / (7 * (vx / (vx - x) ** 2 if sd == "l" else (MID - 1 - vx) / (x - vx) ** 2))
            far = max(0.0, min(1.0, (z - 1) / 2.2))  # 0 near, 1 at the far end
            out = side(x)
            for y in range(max(0, math.ceil(top)), min(H, math.ceil(bot))):
                v = (y - top) / (bot - top)
                fl = v * 11
                floor_h = (bot - top) / 11
                base = 0.32 - 0.12 * far + 0.9 * halo(x, y) - 0.2 * out ** 0.6
                c = ramp(p["wall"], base, x, y)
                ledge = int(fl) % 2 == 0 and fl % 1 < 1 / floor_h + 0.01
                grid = floor_h >= 1.5 and col_w >= 1.3 and fl % 1 > 0.4 and (z * 7) % 1 < 0.5 and fl < 10.5
                if ledge:
                    c = ramp(p["wall"], base + 0.22, x, y)
                elif grid and not out:
                    cell_c, cell_f = int(z * 7), int(fl)
                    cluster = fbm(cell_c * 0.45, cell_f * 0.45, 5 if sd == "l" else 6)
                    if cluster > 0.54 and h(cell_c, cell_f, 7) < 0.85:
                        c = p["warm"][int(h(cell_c, cell_f, 8) * 3)]
                        lit_px.append((x, y))
                    else:
                        c = p["window"]
                elif grid and h(int(z * 7), int(fl), 9) < 1 - out * 9:  # the grid thins out just past the middle
                    c = p["window"]
                back.set(x, y, c)
            if (sd == "l" and x == 36) or (sd == "r" and x == 53):
                for y in range(max(0, math.ceil(top)), min(H, math.ceil(bot))):
                    back.set(x, y, p["wall"][1])
    # small warm windows in a few clusters on the sides, set on the floors' lines so they share the perspective
    for x in list(range(L + 2, -2)) + list(range(MID + 1, R - 2)):
        top, bot = (top_l(x), bot_l(x)) if x < vx else (top_r(x), bot_r(x))
        cl = fbm(x * 0.11, 3.5, 12)
        if cl < 0.55 or x % 3 == 2:
            continue
        for k in range(1, 22, 2):
            y = round(top + (bot - top) * (k + 0.5) / 22)
            if 1 <= y < H - 1 and h(x // 3, k, 13) < 0.5 and back.get(x, y) not in p["warm"]:
                back.set(x, y, p["warm"][1 + int(h(x // 3, k, 14) * 3)])
    # ledges and rooflines drawn as clean lines to the vanishing point, and the lit foot of each facade
    for x in range(L, R):
        if x <= 36:
            top, bot = top_l(x), bot_l(x)
        elif x >= 53:
            top, bot = top_r(x), bot_r(x)
        else:
            continue
        for k in range(2, 11, 2):
            y = round(top + (bot - top) * k / 11)
            if 0 <= y < H and back.get(x, y) not in p["warm"]:
                back.set(x, y, p["ledge"])
        if 0 <= round(top) < H:
            back.set(x, round(top), p["roof"])
        if 0 <= math.ceil(bot) - 1 < H:
            back.set(x, math.ceil(bot) - 1, p["foot"])
    # a low lit shopfront at street level at the vanishing point: a warm window either side of a dark door
    for y in range(vy - 1, vy + 1):
        for x in range(40, 48):
            back.set(x, y, p["shop"][2] if x in (43, 44) else p["shop"][0] if y == vy - 1 else p["shop"][1])
    # the gantry and the sign spanning the street above the vanishing point
    for x in range(29, 62):
        back.set(x, 7, p["pipe"][1])
        back.set(x, 8, p["pipe"][2] if halo(x, 8) > 0.4 else p["pipe"][0])
    for px, foot in ((29, 19), (61, 19)):
        for y in range(7, foot):
            back.set(px, y, p["pipe"][1])
    for x in (35, 55):
        back.set(x, 8, p["pipe"][2])
    for y in range(sy0, sy1 + 1):
        for x in range(sx0, sx1 + 1):
            frame = y in (sy0, sy1) or x in (sx0, sx1)
            back.set(x, y, p["neon"][2] if frame else p["panel"])
    cells = []
    for i in range(6):
        cx = sx0 + 2 + i * 4
        for dy in range(3):
            for dx in range(3):
                x, y = cx + dx, sy0 + 1 + dy
                back.set(x, y, p["neon"][0] if dy < 2 else p["neon"][1])
                cells.append((x, y, i))
    back.set(61, 11, p["red"][2])  # the red light on the right post
    back.set(61, 10, p["red"][0])

    # the street: dark, the pavements past the kerbs drier, the kerbs and a lane line running to the vanishing point
    front_rows = layer()
    front = Grid(front_rows)
    street = Grid([[False] * W for _ in range(H)])
    prev = {}
    for y in range(vy + 1, H):
        d = y - vy
        lk, rk = vx - d / 0.36, vx + d / 0.36
        for x in range(L, R):
            if x < vx and y < bot_l(x) or x > vx and y < bot_r(x):
                continue
            amb = 0.4 * math.exp(-(((x - 45) / 16) ** 2)) * min(1.0, d / 8)
            if lk <= x <= rk:
                front.set(x, y, ramp(p["street"], 0.18 + 0.12 * d / 15 + 0.35 * amb, x, y))
                street.set(x, y, True)
            else:
                front.set(x, y, ramp(p["pave"], 0.3 + 0.25 * d / 15 - 0.2 * side(x), x, y))
        for sd, kx in (("l", lk), ("r", rk)):
            a = prev.get(sd, round(kx))
            for k in range(min(a, round(kx)), max(a, round(kx)) + 1):
                if L <= k < R and (k != a or a == round(kx)):
                    front.set(k, y, p["kerb"])
                    street.set(k, y, False)
            prev[sd] = round(kx)
        lane = vx + 1 + d * 0.75
        if d > 2 and d % 3 != 0:
            front.set(round(lane), y, p["lane"])
            street.set(round(lane), y, False)
    # long clean reflection streaks: the sign's cells in cyan, the shop in warm, the post light and tail light in red
    streak = Grid([[None] * W for _ in range(H)])

    def run(x: int, kind: str, y0: int, y1: int, dim: int = 0) -> None:
        """One thin streak, brightest at its top, fading downward, broken here and there by a ripple."""
        cols = p["refl_" + kind]
        for y in range(y0, min(H, y1)):
            if not (L <= x < R) or front.get(x, y) is None or front.get(x, y) in (p["kerb"], p["lane"]):
                continue
            if h(x, y, 21) < 0.16:
                continue
            k = 1 - 0.85 * (y - y0) / (y1 - y0)
            i = round(k * (len(cols) - 1)) - dim
            if i > 0:
                streak.set(x, y, cols[i])

    for i in range(6):  # one streak under each cell of the sign
        run(sx0 + 3 + 4 * i, "cyan", 21, H)
    for x in (41, 46):  # the shop's two windows
        run(x, "warm", 17, 21)
    run(61, "red", 20, 28)
    run(85, "red", 29, H)
    run(92, "red", 29, H)
    # on the wet pavements of the sides, a few dim streaks under the window clusters
    for x in list(range(L + 3, -3)) + list(range(MID + 3, R - 3)):
        if fbm(x * 0.11, 3.5, 12) > 0.6 and x % 5 == 0:
            top = math.ceil(bot_l(x) if x < vx else bot_r(x))
            if top < H - 2:
                run(x, "warm" if h(x, 0, 15) < 0.6 else "cyan", top, min(H, top + 6), dim=2)
    for y in range(H):
        for x in range(L, R):
            if streak.get(x, y):
                front.set(x, y, streak.get(x, y))
    # cars at the right edge of the middle, dark shapes seen from behind, one tail light lit
    for x0, y0, art in ((74, 18, ("..LLLL.", ".KKKKKK", "rKKKKKr", "KKKKKKK")),
                        (82, 22, ("...LLLLLLLL..", "..LKKKKKKKKL.", ".KKKKKKKKKKKK", "LLLLLLLLLLLLL",
                                  "RKKKKKKKKKKR.", "KKKKKKKKKKKKK", "KK.......KK..."))):
        for dy, row in enumerate(art):
            for dx, ch in enumerate(row):
                x, y = x0 + dx, y0 + dy
                if ch != "." and x < R:
                    front.set(x, y, {"K": p["car"], "L": p["carlit"], "R": p["red"][2], "r": p["red"][0]}[ch])
                    street.set(x, y, False)
    base = Grid([row[:] for row in front_rows])
    for y in range(H):
        for x in range(L, R):
            if streak.get(x, y) and front.get(x, y) == streak.get(x, y):
                base.set(x, y, ramp(p["street"], 0.3, x, y))
    # the waver, worked out once: for each row and each slide of a pixel, the pixels that change
    slide = {}
    for s in (-1, 1):
        for y in range(vy + 2, H):
            row = []
            for x in range(L, R):
                if not street.get(x, y):
                    continue
                src = x - s
                ok = L <= src < R and street.get(src, y) and streak.get(src, y)
                c = streak.get(src, y) if ok else base.get(x, y)
                if c != front.get(x, y):
                    row.append((x, c))
            slide[s, y] = row
    drops = [(h(i, 0, 41) * MID, h(i, 1, 41) * H) for i in range(12)]
    side_drops = [(h(i, 0, 43) * MID, h(i, 1, 43) * H, i % 2) for i in range(4)]
    mid_lit = [q for q in lit_px if 0 <= q[0] < MID]
    switch = [mid_lit[int(h(i, 0, 42) * len(mid_lit))] for i in range(2)] if mid_lit else []

    def extra(f: int, put_scene) -> None:
        put = shifted(put_scene)
        f %= FRAMES
        # the streaks waver: a row slides a pixel now and then
        for y in range(vy + 2, H):
            s = round(0.65 * math.sin(2 * math.pi * f / 48 + y * 2.3))
            if s:
                for x, c in slide[s, y]:
                    put(x, y, c, False)
        # the sign: one cell stutters now and then
        for x, y, i in cells:
            if i == 3 and (f % 64) in (20, 21, 23):
                put(x, y, p["neon"][2], False)
        for i, (wx, wy) in enumerate(switch):
            if (f + 96 * i) % FRAMES < 70:
                put(wx, wy, p["window"], False)
        # sparse fine rain: in the middle, and fewer on the sides
        for x0, y0 in drops:
            x = round(x0 - 2 * f) % MID
            y = round(y0 + 2 * f) % H
            put(x, y, p["rain"][0], False)
            put(x + 1, y - 1, p["rain"][1], False)
        for x0, y0, right in side_drops:
            x = round(x0 - 2 * f) % MID
            y = round(y0 + 2 * f) % H
            if x < X0 - 1:
                x = (MID + 1 + x) if right else (-X0 + x)
                put(x, y, p["rain"][1], False)

    return {"back": back_rows, "front": front_rows, "clouds": None, "shade": None, "extra": extra}


# --- scene 2: alien world ----------------------------------------------------------------------------------------
def alien(p: dict) -> dict:
    hz = 15
    back_rows, front_rows = layer(), layer()
    back, front = Grid(back_rows), Grid(front_rows)
    gx, gy = 50, 7.0  # the galaxy's core, top middle

    def polar(x: float, y: float) -> tuple[float, float]:
        dx, dy = (x - gx) * 0.5, (y - gy) * 0.95
        return math.hypot(dx, dy) + 1e-6, math.atan2(dy, dx)

    def arms(r: float, a: float) -> float:
        """How much of a spiral arm is at this place: two wide, soft arms wound loosely."""
        return (0.5 + 0.5 * math.cos(2 * a - 2.8 * math.log(r))) ** 2.4

    def galaxy(r: float, a: float, wave: float, pulse: float) -> float:
        disc = math.exp(-r / 8.0)
        core = math.exp(-((r / (2.0 + 0.35 * pulse)) ** 2))
        return 0.12 * disc + 1.3 * disc * arms(r, a) * (0.75 + 0.5 * wave) + 1.3 * core

    for y in range(H):
        for x in range(L, R):
            r, _ = polar(x, y)
            glow = max(0.0, 1 - r / 14) ** 1.6
            v = 0.95 * (y / hz) ** 2.2 + 0.4 * glow
            back.set(x, y, ramp(p["sky"], v, x, y))
            if y < hz - 2 and r > 9 and h(x, y, 71) > 0.978:
                back.set(x, y, p["star"][int(h(x, y, 72) * 2)])
    # the ringed planet at the left: a dark disc and a crescent lit from the galaxy's side
    pc, pr = (16.0, 8.5), 9.5
    for y in range(H):
        for x in range(L, R):
            d = math.hypot(x - pc[0], y - pc[1])
            if d < pr:
                lit = math.hypot(x - pc[0] + 3.0, y - pc[1] + 1.4)
                back.set(x, y, ramp(p["planet"], 0.6 * (1 - d / pr) + 0.2, x, y))
                if lit >= pr + 0.2:
                    back.set(x, y, p["crescent"][2] if lit > pr + 1.6 else p["crescent"][1])
                elif lit >= pr - 0.9:
                    back.set(x, y, p["crescent"][0])
    # its ring, almost edge on: one thin clean line through the disc, fading out to the left
    for x in range(L, R):
        y = pc[1] + (x - pc[0]) / 3
        d = abs(x - pc[0])
        if 0 <= round(y) < hz and d < 30 and (d < 22 or x % 2 == 0):
            back.set(x, round(y), p["ring"][1] if d < pr + 5 else p["ring"][0])

    # the galaxy itself is drawn into the back, still; only a wave of light along its arms and the core move
    def fade(x: int) -> float:  # the arms die out before the planet, leaving it on dark sky
        t = min(1.0, max(0.0, (x - 30) / 9))
        return t * t * (3 - 2 * t)

    gal = []
    for y in range(hz + 1):
        for x in range(MID):
            if math.hypot(x - pc[0], y - pc[1]) <= pr + 0.5:
                continue
            r, a = polar(x, y)
            g = galaxy(r, a, 0.5, 0.5) * fade(x)
            if g > 0.16:
                back.set(x, y, ramp(p["galaxy"], (g - 0.16) / 1.05, x, y))
                disc = math.exp(-r / 8.0)  # what the frames need of `galaxy`, worked out once
                gal.append((x, y, 2.2 * math.log(r), 0.12 * disc, 1.3 * disc * arms(r, a), r * r, fade(x)))
    for x in range(MID):  # a thin flare line through the core
        k = 1 - abs(x - gx) / 30
        if k > 0 and h(x, 0, 89) < k:
            back.set(x, round(gy), p["galaxy"][4] if k > 0.55 else p["galaxy"][2])

    # the land: a hazy far range, low mesas, two broad plateaus split by a canyon, needles
    for x in range(L, R):
        r1 = hz - 0.4 - 2.6 * fbm(x * 0.045, 1, 73) ** 2 - 0.6 * fbm(x * 0.3, 2, 74)
        for y in range(int(r1), H):
            front.set(x, y, ramp(p["far"], 0.9 - 0.28 * (y - r1), x, y))

    def plateau(x0: int, x1: int, top, lit_rows: float, seed: int, y_end: int = H) -> None:
        """A broad flat top, brightest along its far lip that faces the galaxy, then a dark cliff."""
        for x in range(max(L, x0), min(R, x1 + 1)):
            t0 = top(x)
            for y in range(max(0, int(t0)), y_end):
                d = y - t0
                if y == int(t0) and lit_rows > 1:
                    c = p["rim"][0] if fbm(x * 0.15, 0.5, seed) > 0.5 else p["rim"][1]
                elif y == int(t0):
                    c = p["rim"][1] if fbm(x * 0.15, 0.5, seed) > 0.55 else ramp(p["mesa"], 0.5, x, y)
                elif d < lit_rows:
                    tex = fbm(x * 0.2, y * 0.5, seed) - 0.5
                    c = ramp(p["ground"], 0.8 - 0.7 * d / lit_rows + 0.35 * tex, x, y)
                else:
                    streak = fbm(x * 0.8, y * 0.1, seed + 1) - 0.5
                    c = ramp(p["mesa"], 0.55 - 0.025 * (d - lit_rows) + 0.5 * streak, x, y)
                front.set(x, y, c)

    # low mesas: the middle's two, and a few more out on the sides
    for cx, half, top, seed in ((24, 8, 16.4, 76), (74, 7, 16.0, 77), (-48, 9, 16.6, 78), (-14, 5, 16.8, 79),
                                (112, 6, 16.7, 70), (146, 9, 16.4, 69)):
        plateau(cx - half, cx + half, lambda x, c=cx, hf=half, t=top, s=seed: t + 0.4 * fbm(x * 0.5, 0, s)
                + 2.0 * max(0, abs(x - c) - hf + 2) ** 1.2, 1.0, seed, 25)  # the near plateaus cover the rest

    def needle(sx: float, top: float, base: float, wb: float) -> None:
        lit_right = sx < gx  # the side facing the galaxy catches its light
        for y in range(int(top), min(H, int(base) + 1)):
            t = max(0.0, (y - top) / (base - top))
            half = 0.3 + wb * t ** 1.8
            l, r = round(sx - half), round(sx + half)
            for x in range(max(L, l), min(R, r + 1)):
                edge = x == (r if lit_right else l) and r > l
                if edge and t < 0.55:
                    c = p["rim"][0] if t < 0.5 else p["rim"][1]
                else:
                    c = ramp(p["mesa"], 0.1 + 0.15 * (fbm(x * 0.9, y * 0.2, 90) - 0.5), x, y)
                front.set(x, y, c)

    needle(31, 5.0, 19, 1.8)
    needle(39, 9.0, 19, 1.4)
    needle(61, 12.0, 17, 0.8)
    needle(83, 11.5, 17, 0.9)
    for sx, top in ((-58, 12.5), (-27, 11.5), (-8, 13.0), (118, 12.0), (139, 13.0), (158, 12.5)):  # distant ones
        needle(sx, top, 17, 0.7)

    def canyon(y: int) -> tuple[float, float]:
        return 48 + (y - 19) * 1.3, 0.6 + (y - 19) * 0.5

    plateau(L, 50, lambda x: 20.5 + 2.4 * fbm(x * 0.06, 4, 80) - 2.6 * math.exp(-(((x - 10) / 8) ** 2))
            + 0.06 * max(0, x - 30), 4.0, 81)
    plateau(46, R - 1, lambda x: 21.5 + 2.2 * fbm(x * 0.06, 5, 82) - 2.0 * math.exp(-(((x - 88) / 7) ** 2))
            + 0.9 * math.exp(-(((x - 60) / 6) ** 2)), 3.4, 83)

    def cut(y0: int, c0: float, slope: float, w0: float, grow: float) -> None:
        """A canyon cut: its left wall faces the light, its depths dark."""
        for y in range(y0, H):
            cx, w = c0 + (y - y0) * slope, w0 + (y - y0) * grow
            for x in range(max(L, math.floor(cx - w)), min(R, math.ceil(cx + w) + 1)):
                u = (x - (cx - w)) / (2 * w)
                v = 0.5 - 0.03 * (y - y0) - 0.7 * u if u < 0.3 else 0.08
                front.set(x, y, ramp(p["mesa"], v + 0.25 * (fbm(x * 0.7, y * 0.15, 91) - 0.5), x, y))
            lx = math.floor(cx - w)
            if L <= lx < R:
                front.set(lx, y, p["rim"][1])

    cut(19, 48, 1.3, 0.6, 0.5)  # the middle's canyon
    cut(23, -34, -1.1, 0.5, 0.3)  # narrower cuts out on the sides
    cut(24, 128, 1.0, 0.5, 0.3)
    needle(72, 14.0, 31.5, 2.0)
    # small glowing crystals, each with a soft glow around it
    one = (".g.", "gWg", "gBg", ".g.")
    two = (".g.g.", "gWgWg", "gBbBg", ".ggg.")
    crystals = ((5, 26, two), (28, 23, one), (40, 27, two), (63, 25, one), (85, 23, two), (18, 29, one),
                (90, 28, one))
    out_crystals = ((-52, 27, one), (-20, 24, one), (110, 27, one), (150, 25, one))
    key = {"W": p["crystal"][0], "B": p["crystal"][1], "b": p["crystal"][2], "g": p["crystal"][4]}
    tips = []
    for cx, cy, art in crystals + out_crystals:
        for dy, row in enumerate(art):
            for dx, ch in enumerate(row):
                x, y = cx + dx, cy + dy
                if ch != "." and L <= x < R and y < H:
                    front.set(x, y, key[ch])
                    if ch == "W":
                        tips.append((x, y))
    specks = [(int(h(i, 0, 87) * MID), 21 + int(h(i, 1, 87) * 11)) for i in range(30)]
    out_specks = [(L + int(h(i, 0, 86) * (R - L)), 21 + int(h(i, 1, 86) * 11)) for i in range(20)]
    specks += [(x, y) for x, y in out_specks if x < 0 or x >= MID]
    specks = [(x, y) for x, y in specks if front.get(x, y) in p["ground"]]
    motes = [(cx + 3 + 4 * h(i, 0, 88), cy - 3 - 3 * h(i, 1, 88), h(i, 2, 88) * 6.28)
             for i, (cx, cy, _) in enumerate(crystals[:4])]

    lit_galaxy: dict[int, list] = {}

    def extra(f: int, put_scene) -> None:
        put = shifted(put_scene)
        f %= FRAMES
        pulse = 0.5 + 0.5 * math.cos(2 * math.pi * f / 96)
        if f % 96 not in lit_galaxy:  # wave and pulse both repeat every 96 frames
            turn = 2 * math.pi * f / 96
            core_r2 = (2.0 + 0.35 * pulse) ** 2
            shown = []
            for x, y, lr, disc, arm, r2, fd in gal:
                wave = 0.5 + 0.5 * math.cos(lr - turn)
                g = (disc + arm * (0.75 + 0.5 * wave) + 1.3 * math.exp(-r2 / core_r2)) * fd
                shown.append((x, y, ramp(p["galaxy"], (g - 0.16) / 1.05, x, y) if g > 0.16 else back.get(x, y)))
            lit_galaxy[f % 96] = shown
        for x, y, c in lit_galaxy[f % 96]:
            put(x, y, c, True)
        for i, (x, y) in enumerate(specks):
            on = (f // 8 + i * 5) % 12
            put(x, y, p["speck"][0] if on < 3 else p["speck"][1], False)
        for i, (x, y) in enumerate(tips):
            if (f // 3 + i * 5) % 16 < 2:
                put(x, y - 1, p["crystal"][1], False)
        for i, (mx, my, ph) in enumerate(motes):
            a = 2 * math.pi * f / FRAMES * (1 + i % 2) + ph
            put(round(mx + 3 * math.sin(a)) % MID, round(my - 1.5 * math.sin(2 * a + ph)), p["mote"], False)

    return {"back": back_rows, "front": front_rows, "clouds": None, "shade": None, "extra": extra}


# --- palettes ----------------------------------------------------------------------------------------------------
RAIN = {
    "Neon": dict(
        sky=["#04060C", "#070B16", "#0A1020"],
        haze=["#070B14", "#0A101C", "#0E1626", "#121C30", "#16243C", "#1C3050", "#24426E"],
        wall=["#030509", "#06090F", "#090D17", "#0C1220", "#10182A", "#152036", "#1A2C4C", "#22406E", "#2C5890"],
        window="#0E1626", warm=["#FFD98A", "#F2A84C", "#C47E3E", "#6A4428"],
        shop=["#FFEAC0", "#EEB868", "#8A5A34"],
        pipe=["#070A12", "#182230", "#2E6A9A"],
        neon=["#F4FFFF", "#A8F0FF", "#38B4F0"], panel="#0E3E74",
        red=["#5A1420", "#D8363E", "#FF5A50"],
        street=["#020408", "#04070E", "#060B16", "#0A1220", "#0E1A2E", "#142640"],
        pave=["#05070C", "#080B12", "#0B1018"], kerb="#4A6A8C", lane="#3A5674",
        refl_cyan=["#0A1A30", "#0E2A4C", "#164070", "#1E5E96", "#2E86C0", "#62C2EA", "#B8F2FF"],
        refl_warm=["#140E10", "#3A2A22", "#6A4A2E", "#A87440", "#E0A860"],
        refl_red=["#140A0E", "#4E1620", "#902630", "#E0403E"],
        car="#080C14", carlit="#3A5878", ledge="#1A2A44", roof="#22385A", foot="#1E3E66", rain=["#9AB4D0", "#4A6482"],
    ),
}

ALIEN = {
    "Violet": dict(
        sky=["#0C0620", "#140A30", "#1E1044", "#2A1858", "#38226C", "#482E80", "#5C3C94", "#744EA8", "#9068BC",
             "#B08CD0"],
        star=["#E8DCFF", "#A890D8"],
        galaxy=["#6A48A8", "#8460C0", "#A27ED6", "#C2A0E8", "#DEC4F6", "#F4E8FF", "#FFFFFF"],
        planet=["#120A28", "#1A1036", "#241646"], crescent=["#6A4EA8", "#B89EEA", "#F4ECFF"],
        ring=["#5A4496", "#A890DA"],
        far=["#30224E", "#46326E", "#5E4690", "#7A60AC", "#9A80C4"],
        mesa=["#08040E", "#0E0818", "#160C24", "#201232", "#2C1A44", "#3A2458"],
        rim=["#B898E8", "#6E52A6"],
        ground=["#0E0818", "#180E2C", "#24163E", "#322052", "#422C68", "#563C80", "#6E5098", "#8A6AB0"],
        crystal=["#FFF4FF", "#F0B8FF", "#BC70F0", "#8040C0", "#5A2C90"],
        speck=["#E4B0FF", "#7A4CB8"], mote="#D8B0FF",
    ),
}

SCENES = [("Rain city", rain_city, RAIN), ("Alien world", alien, ALIEN)]
