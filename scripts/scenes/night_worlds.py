"""Two night scenes for abc's opening, drawn as pixels with the tools of `land.py`: a rainy neon street between tower
blocks, and violet alien badlands under a spiral galaxy. Same form as `land.SCENES`: 96 x 32 pixels, 192 frames.
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from land import FRAMES, H, W, fbm, h, layer, ramp


# --- scene 1: rain city ------------------------------------------------------------------------------------------
def rain_city(p: dict) -> dict:
    vx, vy = 44, 16  # the vanishing point, a little left of the middle
    back = layer()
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
        for x in range(W):
            back[y][x] = ramp(p["sky"], y / 14, x, y)
    for x0, x1, top in ((33, 39, 3), (38, 45, 1), (44, 50, 4), (49, 56, 2)):
        for y in range(top, vy + 1):
            for x in range(x0, x1):
                v = 0.35 + 0.3 * (y / vy) + (0.12 if x == x0 else 0) + 0.8 * halo(x, y)
                c = ramp(p["haze"], v, x, y)
                if (x - x0) % 2 == 1 and y % 2 == 0 and y < vy - 3 and h(x, y, 3) < 0.12:
                    c = p["warm"][3]
                back[y][x] = c
    # the two building masses flanking the street, window grids running back to the vanishing point
    lit_px: list[tuple[int, int]] = []
    for side in ("l", "r"):
        for x in range(W):
            if side == "l" and x > 36 or side == "r" and x < 53:
                continue
            top, bot = (top_l(x), bot_l(x)) if side == "l" else (top_r(x), bot_r(x))
            z = (vx / (vx - x)) if side == "l" else ((W - 1 - vx) / (x - vx))  # depth: 1 at the near edge
            col_w = 1 / (7 * (vx / (vx - x) ** 2 if side == "l" else (W - 1 - vx) / (x - vx) ** 2))
            far = min(1.0, (z - 1) / 2.2)  # 0 near, 1 at the far end
            for y in range(max(0, math.ceil(top)), min(H, math.ceil(bot))):
                v = (y - top) / (bot - top)
                fl = v * 11
                floor_h = (bot - top) / 11
                base = 0.32 - 0.12 * far + 0.9 * halo(x, y)
                c = ramp(p["wall"], base, x, y)
                ledge = int(fl) % 2 == 0 and fl % 1 < 1 / floor_h + 0.01
                if ledge:
                    c = ramp(p["wall"], base + 0.22, x, y)
                elif floor_h >= 1.5 and col_w >= 1.3 and fl % 1 > 0.4 and (z * 7) % 1 < 0.5 and fl < 10.5:
                    cell_c, cell_f = int(z * 7), int(fl)
                    cluster = fbm(cell_c * 0.45, cell_f * 0.45, 5 if side == "l" else 6)
                    if cluster > 0.54 and h(cell_c, cell_f, 7) < 0.85:
                        c = p["warm"][int(h(cell_c, cell_f, 8) * 3)]
                        lit_px.append((x, y))
                    else:
                        c = p["window"]
                back[y][x] = c
            edge_x = round(x)
            if (side == "l" and x == 36) or (side == "r" and x == 53):
                for y in range(max(0, math.ceil(top)), min(H, math.ceil(bot))):
                    back[y][edge_x] = p["wall"][1]
    # ledges and rooflines drawn as clean lines to the vanishing point, and the lit foot of each facade
    for x in range(W):
        if x <= 36:
            top, bot = top_l(x), bot_l(x)
        elif x >= 53:
            top, bot = top_r(x), bot_r(x)
        else:
            continue
        for k in range(2, 11, 2):
            y = round(top + (bot - top) * k / 11)
            if 0 <= y < H and back[y][x] not in p["warm"]:
                back[y][x] = p["ledge"]
        if 0 <= round(top) < H:
            back[round(top)][x] = p["roof"]
        if 0 <= math.ceil(bot) - 1 < H:
            back[math.ceil(bot) - 1][x] = p["foot"]
    # a low lit shopfront at street level at the vanishing point: a warm window either side of a dark door
    for y in range(vy - 1, vy + 1):
        for x in range(40, 48):
            back[y][x] = p["shop"][2] if x in (43, 44) else p["shop"][0] if y == vy - 1 else p["shop"][1]
    # the gantry and the sign spanning the street above the vanishing point
    for x in range(29, 62):
        back[7][x] = p["pipe"][1]
        back[8][x] = p["pipe"][2] if halo(x, 8) > 0.4 else p["pipe"][0]
    for px, foot in ((29, 19), (61, 19)):
        for y in range(7, foot):
            back[y][px] = p["pipe"][1]
    for x in (35, 55):
        back[8][x] = p["pipe"][2]
    for y in range(sy0, sy1 + 1):
        for x in range(sx0, sx1 + 1):
            frame = y in (sy0, sy1) or x in (sx0, sx1)
            back[y][x] = p["neon"][2] if frame else p["panel"]
    cells = []
    for i in range(6):
        cx = sx0 + 2 + i * 4
        for dy in range(3):
            for dx in range(3):
                x, y = cx + dx, sy0 + 1 + dy
                back[y][x] = p["neon"][0] if dy < 2 else p["neon"][1]
                cells.append((x, y, i))
    back[11][61] = p["red"][2]  # the red light on the right post
    back[10][61] = p["red"][0]

    # the street: dark, the pavements past the kerbs drier, the kerbs and a lane line running to the vanishing point
    front = layer()
    street = [[False] * W for _ in range(H)]
    prev = {}
    for y in range(vy + 1, H):
        d = y - vy
        lk, rk = vx - d / 0.36, vx + d / 0.36
        for x in range(W):
            if x < vx and y < bot_l(x) or x > vx and y < bot_r(x):
                continue
            amb = 0.4 * math.exp(-(((x - 45) / 16) ** 2)) * min(1.0, d / 8)
            if lk <= x <= rk:
                front[y][x] = ramp(p["street"], 0.18 + 0.12 * d / 15 + 0.35 * amb, x, y)
                street[y][x] = True
            else:
                front[y][x] = ramp(p["pave"], 0.3 + 0.25 * d / 15, x, y)
        for side, kx in (("l", lk), ("r", rk)):
            a = prev.get(side, round(kx))
            for k in range(min(a, round(kx)), max(a, round(kx)) + 1):
                if 0 <= k < W and (k != a or a == round(kx)):
                    front[y][k] = p["kerb"]
                    street[y][k] = False
            prev[side] = round(kx)
        lane = vx + 1 + d * 0.75
        if d > 2 and d % 3 != 0:
            front[y][round(lane)] = p["lane"]
            street[y][round(lane)] = False
    # long clean reflection streaks: the sign's cells in cyan, the shop in warm, the post light and tail light in red
    streak: list[list[str | None]] = [[None] * W for _ in range(H)]

    def run(x: int, kind: str, y0: int, y1: int) -> None:
        """One thin streak, brightest at its top, fading downward, broken here and there by a ripple."""
        cols = p["refl_" + kind]
        for y in range(y0, min(H, y1)):
            if not (0 <= x < W) or front[y][x] is None or front[y][x] in (p["kerb"], p["lane"]):
                continue
            if h(x, y, 21) < 0.16:
                continue
            k = 1 - 0.85 * (y - y0) / (y1 - y0)
            i = round(k * (len(cols) - 1))
            if i > 0:
                streak[y][x] = cols[i]

    for i in range(6):  # one streak under each cell of the sign
        run(sx0 + 3 + 4 * i, "cyan", 21, H)
    for x in (41, 46):  # the shop's two windows
        run(x, "warm", 17, 21)
    run(61, "red", 20, 28)
    run(85, "red", 29, H)
    run(92, "red", 29, H)
    for y in range(H):
        for x in range(W):
            if streak[y][x]:
                front[y][x] = streak[y][x]
    # cars at the right edge, dark shapes seen from behind, one tail light lit
    for x0, y0, art in ((74, 18, ("..LLLL.", ".KKKKKK", "rKKKKKr", "KKKKKKK")),
                        (82, 22, ("...LLLLLLLL..", "..LKKKKKKKKL.", ".KKKKKKKKKKKK", "LLLLLLLLLLLLL",
                                  "RKKKKKKKKKKR.", "KKKKKKKKKKKKK", "KK.......KK..."))):
        for dy, row in enumerate(art):
            for dx, ch in enumerate(row):
                x, y = x0 + dx, y0 + dy
                if ch != "." and x < W:
                    front[y][x] = {"K": p["car"], "L": p["carlit"], "R": p["red"][2], "r": p["red"][0]}[ch]
                    street[y][x] = False
    base = [[front[y][x] for x in range(W)] for y in range(H)]
    for y in range(H):
        for x in range(W):
            if streak[y][x] and front[y][x] == streak[y][x]:
                base[y][x] = ramp(p["street"], 0.3, x, y)
    drops = [(h(i, 0, 41) * W, h(i, 1, 41) * H) for i in range(14)]
    switch = [lit_px[int(h(i, 0, 42) * len(lit_px))] for i in range(2)] if lit_px else []

    def extra(f: int, put) -> None:
        f %= FRAMES
        # the streaks waver: a row slides a pixel now and then
        for y in range(vy + 2, H):
            s = round(0.65 * math.sin(2 * math.pi * f / 48 + y * 2.3))
            if not s:
                continue
            for x in range(W):
                if not street[y][x]:
                    continue
                src = x - s
                c = streak[y][src] if 0 <= src < W and street[y][src] and streak[y][src] else base[y][x]
                if c != front[y][x]:
                    put(x, y, c, False)
        # the sign: one cell stutters, and once a loop the bar dims a moment
        for x, y, i in cells:
            if i == 3 and (f % 64) in (20, 21, 23):
                put(x, y, p["neon"][2], False)
            elif f in (130, 132):
                put(x, y, p["neon"][1], False)
        for i, (wx, wy) in enumerate(switch):
            if (f + 96 * i) % FRAMES < 70:
                put(wx, wy, p["window"], False)
        # sparse fine rain
        for x0, y0 in drops:
            x = round(x0 - 2 * f) % W
            y = round(y0 + 2 * f) % H
            put(x, y, p["rain"][0], False)
            put(x + 1, y - 1, p["rain"][1], False)

    return {"back": back, "front": front, "clouds": None, "shade": None, "extra": extra}


# --- scene 2: alien world ----------------------------------------------------------------------------------------
def alien(p: dict) -> dict:
    hz = 15
    back, front = layer(), layer()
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
        for x in range(W):
            r, _ = polar(x, y)
            glow = max(0.0, 1 - r / 14) ** 1.6
            v = 0.95 * (y / hz) ** 2.2 + 0.4 * glow
            back[y][x] = ramp(p["sky"], v, x, y)
            if y < hz - 2 and r > 9 and h(x, y, 71) > 0.978:
                back[y][x] = p["star"][int(h(x, y, 72) * 2)]
    # the ringed planet at the left: a dark disc and a crescent lit from the galaxy's side
    pc, pr = (16.0, 8.5), 9.5
    for y in range(H):
        for x in range(W):
            d = math.hypot(x - pc[0], y - pc[1])
            if d < pr:
                lit = math.hypot(x - pc[0] + 3.0, y - pc[1] + 1.4)
                back[y][x] = ramp(p["planet"], 0.6 * (1 - d / pr) + 0.2, x, y)
                if lit >= pr + 0.2:
                    back[y][x] = p["crescent"][2] if lit > pr + 1.6 else p["crescent"][1]
                elif lit >= pr - 0.9:
                    back[y][x] = p["crescent"][0]
    # its ring, almost edge on: one thin clean line through the disc, fading out to the left
    for x in range(W):
        y = pc[1] + (x - pc[0]) / 3
        d = abs(x - pc[0])
        if 0 <= round(y) < hz and d < 30 and (d < 22 or x % 2 == 0):
            back[round(y)][x] = p["ring"][1] if d < pr + 5 else p["ring"][0]
    # the galaxy itself is drawn into the back, still; only a wave of light along its arms and the core move
    def fade(x: int) -> float:  # the arms die out before the planet, leaving it on dark sky
        t = min(1.0, max(0.0, (x - 30) / 9))
        return t * t * (3 - 2 * t)

    gal = []
    for y in range(hz + 1):
        for x in range(W):
            if math.hypot(x - pc[0], y - pc[1]) <= pr + 0.5:
                continue
            r, a = polar(x, y)
            g = galaxy(r, a, 0.5, 0.5) * fade(x)
            if g > 0.16:
                back[y][x] = ramp(p["galaxy"], (g - 0.16) / 1.05, x, y)
                gal.append((x, y, r, a))
    for x in range(W):  # a thin flare line through the core
        k = 1 - abs(x - gx) / 30
        if k > 0 and h(x, 0, 89) < k:
            back[round(gy)][x] = p["galaxy"][4] if k > 0.55 else p["galaxy"][2]

    # the land: a hazy far range, low mesas, two broad plateaus split by a canyon, needles
    for x in range(W):
        r1 = hz - 0.4 - 2.6 * fbm(x * 0.045, 1, 73) ** 2 - 0.6 * fbm(x * 0.3, 2, 74)
        for y in range(int(r1), H):
            front[y][x] = ramp(p["far"], 0.9 - 0.28 * (y - r1), x, y)

    def plateau(x0: int, x1: int, top, lit_rows: float, seed: int) -> None:
        """A broad flat top, brightest along its far lip that faces the galaxy, then a dark cliff."""
        for x in range(max(0, x0), min(W, x1 + 1)):
            t0 = top(x)
            for y in range(max(0, int(t0)), H):
                d = y - t0
                tex = fbm(x * 0.2, y * 0.5, seed) - 0.5
                if y == int(t0) and lit_rows > 1:
                    c = p["rim"][0] if fbm(x * 0.15, 0.5, seed) > 0.5 else p["rim"][1]
                elif y == int(t0):
                    c = p["rim"][1] if fbm(x * 0.15, 0.5, seed) > 0.55 else ramp(p["mesa"], 0.5, x, y)
                elif d < lit_rows:
                    c = ramp(p["ground"], 0.8 - 0.7 * d / lit_rows + 0.35 * tex, x, y)
                else:
                    streak = fbm(x * 0.8, y * 0.1, seed + 1) - 0.5
                    c = ramp(p["mesa"], 0.55 - 0.025 * (d - lit_rows) + 0.5 * streak, x, y)
                front[y][x] = c

    for cx, half, top, seed in ((24, 8, 16.4, 76), (74, 7, 16.0, 77)):
        plateau(cx - half, cx + half, lambda x, c=cx, hf=half, t=top, s=seed: t + 0.4 * fbm(x * 0.5, 0, s)
                + 2.0 * max(0, abs(x - c) - hf + 2) ** 1.2, 1.0, seed)

    def needle(sx: float, top: float, base: float, wb: float) -> None:
        lit_right = sx < gx  # the side facing the galaxy catches its light
        for y in range(int(top), min(H, int(base) + 1)):
            t = max(0.0, (y - top) / (base - top))
            half = 0.3 + wb * t ** 1.8
            l, r = round(sx - half), round(sx + half)
            for x in range(max(0, l), min(W, r + 1)):
                edge = x == (r if lit_right else l) and r > l
                if edge and t < 0.55:
                    c = p["rim"][0] if t < 0.5 else p["rim"][1]
                else:
                    c = ramp(p["mesa"], 0.1 + 0.15 * (fbm(x * 0.9, y * 0.2, 90) - 0.5), x, y)
                front[y][x] = c

    needle(31, 5.0, 19, 1.8)
    needle(39, 9.0, 19, 1.4)
    needle(61, 12.0, 17, 0.8)
    needle(83, 11.5, 17, 0.9)

    def canyon(y: int) -> tuple[float, float]:
        return 48 + (y - 19) * 1.3, 0.6 + (y - 19) * 0.5

    plateau(0, 50, lambda x: 20.5 + 2.4 * fbm(x * 0.06, 4, 80) - 2.6 * math.exp(-(((x - 10) / 8) ** 2))
            + 0.06 * max(0, x - 30), 4.0, 81)
    plateau(46, W - 1, lambda x: 21.5 + 2.2 * fbm(x * 0.06, 5, 82) - 2.0 * math.exp(-(((x - 88) / 7) ** 2))
            + 0.9 * math.exp(-(((x - 60) / 6) ** 2)), 3.4, 83)
    for y in range(19, H):  # the canyon cut: its left wall faces the light, its depths dark
        cx, w = canyon(y)
        for x in range(max(0, math.floor(cx - w)), min(W, math.ceil(cx + w) + 1)):
            u = (x - (cx - w)) / (2 * w)
            v = 0.5 - 0.03 * (y - 19) - 0.7 * u if u < 0.3 else 0.08
            front[y][x] = ramp(p["mesa"], v + 0.25 * (fbm(x * 0.7, y * 0.15, 91) - 0.5), x, y)
        lx = math.floor(cx - w)
        if 0 <= lx < W:
            front[y][lx] = p["rim"][1]
    needle(72, 14.0, 31.5, 2.0)
    # small glowing crystals, each with a soft glow around it
    one = (".g.", "gWg", "gBg", ".g.")
    two = (".g.g.", "gWgWg", "gBbBg", ".ggg.")
    crystals = ((5, 26, two), (28, 23, one), (40, 27, two), (63, 25, one), (85, 23, two), (18, 29, one),
                (90, 28, one))
    key = {"W": p["crystal"][0], "B": p["crystal"][1], "b": p["crystal"][2], "g": p["crystal"][4]}
    tips = []
    for cx, cy, art in crystals:
        for dy, row in enumerate(art):
            for dx, ch in enumerate(row):
                x, y = cx + dx, cy + dy
                if ch != "." and 0 <= x < W and y < H:
                    front[y][x] = key[ch]
                    if ch == "W":
                        tips.append((x, y))
    specks = [(int(h(i, 0, 87) * W), 21 + int(h(i, 1, 87) * 11)) for i in range(30)]
    specks = [(x, y) for x, y in specks if front[y][x] in p["ground"]]
    motes = [(cx + 3 + 4 * h(i, 0, 88), cy - 3 - 3 * h(i, 1, 88), h(i, 2, 88) * 6.28)
             for i, (cx, cy, _) in enumerate(crystals[:4])]

    def extra(f: int, put) -> None:
        f %= FRAMES
        pulse = 0.5 + 0.5 * math.cos(2 * math.pi * f / 96)
        for x, y, r, a in gal:
            wave = 0.5 + 0.5 * math.cos(2.2 * math.log(r) - 2 * math.pi * f / 96)
            g = galaxy(r, a, wave, pulse) * fade(x)
            put(x, y, ramp(p["galaxy"], (g - 0.16) / 1.05, x, y) if g > 0.16 else back[y][x], True)
        for i, (x, y) in enumerate(specks):
            on = (f // 8 + i * 5) % 12
            put(x, y, p["speck"][0] if on < 3 else p["speck"][1], False)
        for i, (x, y) in enumerate(tips):
            if (f // 3 + i * 5) % 16 < 2:
                put(x, y - 1, p["crystal"][1], False)
        for i, (mx, my, ph) in enumerate(motes):
            a = 2 * math.pi * f / FRAMES * (1 + i % 2) + ph
            put(round(mx + 3 * math.sin(a)) % W, round(my - 1.5 * math.sin(2 * a + ph)), p["mote"], False)

    return {"back": back, "front": front, "clouds": None, "shade": None, "extra": extra}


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
        far=["#30224E", "#46326E", "#5E4690", "#7A60AC", "#9A80C4"], mesa=["#08040E", "#0E0818", "#160C24", "#201232", "#2C1A44", "#3A2458"],
        rim=["#B898E8", "#6E52A6"],
        ground=["#0E0818", "#180E2C", "#24163E", "#322052", "#422C68", "#563C80", "#6E5098", "#8A6AB0"],
        crystal=["#FFF4FF", "#F0B8FF", "#BC70F0", "#8040C0", "#5A2C90"],
        speck=["#E4B0FF", "#7A4CB8"], mote="#D8B0FF",
    ),
}

SCENES = [("Rain city", rain_city, RAIN), ("Alien world", alien, ALIEN)]
