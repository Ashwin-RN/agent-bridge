"""Two woodland scenes for abc's opening, drawn with the tools of `land.py`: a log cabin in the snow at dawn, by day
and by night, and fireflies over a stone path in a forest at dusk. Same size, frames and form as the scenes there.

Each picture is drawn in its own coordinates, x 0 to 95, and sits in the middle of the wide strip (`X0`); the sides,
x -72 to -1 and 96 to 167 in those coordinates, carry the scene on, calmer and with little that moves.
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from land import FRAMES, H, W, fbm, h, ramp, vnoise

MW = 96                       # the picture itself
X0 = (W - MW) // 2            # where it sits in the strip
L0, L1 = -X0, W - X0          # the strip's ends, in the picture's coordinates


class _Row(list):
    """A row of the strip indexed in the picture's coordinates; a write outside the strip is dropped."""

    def __getitem__(self, x: int) -> str | None:  # type: ignore[override]
        if not L0 <= x < L1:
            raise IndexError(x)
        return list.__getitem__(self, x + X0)

    def __setitem__(self, x: int, value: str | None) -> None:  # type: ignore[override]
        if L0 <= x < L1:
            list.__setitem__(self, x + X0, value)


def layer() -> list[_Row]:
    return [_Row([None] * W) for _ in range(H)]


def flat(img: list[_Row]) -> list[list[str | None]]:
    return [list(row) for row in img]


def side_dist(x: int) -> int:
    """How far a column lies out in a side, 0 inside the picture."""
    return -x if x < 0 else x - (MW - 1) if x >= MW else 0


# --- shared: a snow-laden spruce --------------------------------------------------------------------------
def spruce(img: list[list[str | None]], cx: float, top: int, base: int, hw: float, c: dict, seed: int,
           step: float = 3.2) -> None:
    """A spruce of overlapping drooping tiers, each a small cone whose upper face carries snow, lit from the left.
    Tiers are drawn top to bottom, so each lower tier's snow lies over the shadowed underside of the one above."""
    n = max(2, round((base - top) / step))
    for j in range(n):
        yt = top + j * (base - top) / n - 0.6
        th = (base - top) / n * 1.5
        wb = hw * (0.2 + 0.8 * (j + 1) / n) * (0.85 + 0.3 * h(j, 0, seed))
        jx = (h(j, 1, seed) - 0.5) * 0.8
        for y in range(max(0, math.ceil(yt)), min(H, math.floor(yt + th) + 1)):
            d = (y - yt) / th
            w = wb * d ** 0.8
            for x in range(round(cx + jx - w - 0.3), round(cx + jx + w + 0.3) + 1):
                if not L0 <= x < L1:
                    continue
                u = (x - cx - jx) / max(wb, 0.6)
                ridge = yt + abs(u) ** 1.15 * th * 0.92
                # tips droop at the bottom edge, ragged
                if d > 0.86 and abs(u) < 0.5 * (1 - d) and h(x, y, seed + 3) < 0.6:
                    continue
                below = y - ridge
                r = h(x, y, seed + 1)
                if below < 0.6 + 0.7 * r:
                    col = c["snow2"] if u < -0.3 else c["snow1"] if u < 0.2 else c["snow0"]
                elif below < 2.0 and r < 0.18:
                    col = c["snow0"]
                elif r < 0.04:
                    col = c["snow1"] if u < 0 else c["snow0"]
                else:
                    col = c["mid"] if (u < -0.25 and r < 0.55) else c["dark"]
                img[y][x] = col
    if 0 <= top < H and L0 <= round(cx) < L1:
        img[top][round(cx)] = c["snow1"]


def edge_spruce(img: list[list[str | None]], cx: float, top: int, base: int, hw: float, c: dict, step: float) -> None:
    """A framing spruce: a few broad tiers, each a clean dark cone under a thick cap of snow, no small detail."""
    n = max(2, round((base - top) / step))
    for j in range(n):
        yt = top + j * (base - top) / n - 0.5
        th = (base - top) / n * 1.3
        wb = hw * (0.3 + 0.7 * (j + 1) / n)
        for y in range(max(0, math.ceil(yt)), min(H, math.floor(yt + th) + 1)):
            d = (y - yt) / th
            w = wb * d ** 0.75
            for x in range(round(cx - w), round(cx + w) + 1):
                if not L0 <= x < L1:
                    continue
                u = (x - cx) / max(wb, 0.6)
                below = y - (yt + abs(u) * th * 0.8)
                if below < 1.6 - 0.8 * abs(u):
                    col = c["snow2"] if u < -0.15 else c["snow1"] if u < 0.4 else c["snow0"]
                elif d > 0.9 and abs(u) > 0.55:
                    col = c["snow0"]
                else:
                    col = c["dark"]
                img[y][x] = col


# --- scene 1: snow cabin ---------------------------------------------------------------------------------
def cabin(p: dict) -> dict:
    back, front = layer(), layer()
    hz = 20
    stars: list[tuple[int, int, str]] = []
    for y in range(H):
        for x in range(L0, L1):
            back[y][x] = ramp(p["sky"], y / p["skyh"], x, y)
            if p.get("stars") and y < 16 and h(x, y, 201) > 0.968:
                tier = h(x, y, 202)
                col = p["star"][0] if tier > 0.75 else p["star"][1] if tier > 0.35 else p["star"][2]
                back[y][x] = col
                stars.append((x, y, col))
    moon = p.get("moon")
    if moon:
        mx, my = moon
        for y in range(H):
            for x in range(L0, L1):
                d = math.hypot(x - mx, (y - my) * 1.0)
                if d < 2.4:
                    back[y][x] = p["moonc"][0] if math.hypot(x - mx + 0.7, y - my + 0.7) < 2.0 else p["moonc"][1]
                elif d < 5.5 and h(x, y, 203) < (5.5 - d) / 6:
                    back[y][x] = p["moonc"][2]

    # mountains: a range of peaks, lit on the left faces, shaded on the right, fading into the haze below
    peaks = ((6, 9, 0.7), (19, 7, 0.6), (34, 4, 0.62), (47, 9, 0.6), (57, 7, 0.7), (66, 4, 0.6), (78, 8, 0.6),
             (90, 6, 0.6),
             # the range going on behind the sides, a little lower
             (-66, 8, 0.6), (-52, 6, 0.62), (-38, 9, 0.6), (-24, 7, 0.6), (-11, 10, 0.65),
             (106, 10, 0.65), (119, 7, 0.6), (133, 9, 0.6), (147, 6, 0.62), (161, 8, 0.6))

    def ridge(x: int) -> tuple[float, int]:
        best, k = 99.0, 0
        for i, (px, py, s) in enumerate(peaks):
            v = py + abs(x - px) * s
            if v < best:
                best, k = v, i
        return best + 1.4 * (fbm(x * 0.3, 0.5, 211) - 0.5), k

    for x in range(L0, L1):
        top, k = ridge(x)
        px = peaks[k][0]
        for y in range(int(top), hz + 1):
            depth = (y - top) / max(1.0, hz - top)
            lit = x < px or (x - px) < 1 and h(x, y, 212) < 0.5
            gully = fbm(x * 0.45 + y * 0.12 * (1 if lit else -1), y * 0.2, 213) > 0.6
            if lit:
                col = ramp(p["mlit"], 1 - depth * 1.2, x, y)
                if gully and depth > 0.15:
                    col = p["mshade"][1]
            else:
                col = ramp(p["mshade"], 1 - depth * 1.2, x, y)
                if gully and depth > 0.1:
                    col = p["mrock"]
            if y == int(top) and lit:
                col = p["mrim"]
            front[y][x] = col

    # far forest: a ragged line of narrow dark spruces behind the clearing, a little snow on their left sides
    x = 12.0
    i = 0
    while x < 88:
        tall = 4 + int(h(i, 0, 221) * 4) + round(9 * math.exp(-(((x - 42) / 11) ** 2)))
        top = hz + 1 - tall
        for y in range(top, hz + 2):
            d = y - top
            w = d * 0.3 + 0.2 + (0.5 if d % 2 else 0) * min(1, d / 3)
            for xx in range(round(x - w), round(x + w) + 1):
                if L0 <= xx < L1:
                    lit = xx < x and h(xx, y, 223) < 0.4
                    if lit:
                        col = p["far"][3] if d % 2 else p["far"][2]
                    else:
                        col = p["far"][1] if xx <= x and h(xx, y, 224) < 0.4 else p["far"][0]
                    front[y][xx] = col
        x += 1.8 + h(i, 1, 221) * 2.4
        i += 1
    for start, stop, seed in ((L0 + 1, -4, 225), (MW + 3, L1, 226)):   # and the same line along the sides
        x, i = float(start), 0
        while x < stop:
            tall = 4 + int(h(i, 0, seed) * 5)
            top = hz + 1 - tall
            for y in range(top, hz + 2):
                d = y - top
                w = d * 0.3 + 0.2 + (0.5 if d % 2 else 0) * min(1, d / 3)
                for xx in range(round(x - w), round(x + w) + 1):
                    if L0 <= xx < L1 and (xx < 0 or xx >= MW):
                        lit = xx < x and h(xx, y, 223) < 0.4
                        if lit:
                            col = p["far"][3] if d % 2 else p["far"][2]
                        else:
                            col = p["far"][1] if xx <= x and h(xx, y, 224) < 0.4 else p["far"][0]
                        front[y][xx] = col
            x += 1.8 + h(i, 1, seed) * 2.4
            i += 1
    for x in range(L0, L1):
        for y in range(hz, hz + 2):
            if front[y][x] is None or front[y][x] in p["mlit"] + p["mshade"] + [p["mrock"], p["mrim"]]:
                front[y][x] = p["far"][0]

    # the clearing: smooth deep snow, soft drifts lit from the left, a trodden track from the bottom to the door
    gy0 = hz + 2
    ax, ay = 47, 11
    gw, sd, k = 9, 8, 0.58
    base = 26
    door = ax + 4

    def drift(x: float, y: float) -> float:
        return fbm(x * 0.05, y * 0.16, 241, 3) + 0.25 * fbm(x * 0.14, y * 0.4, 242, 2)

    def path(y: float) -> tuple[float, float]:
        t = (y - base) / (H - 1 - base)
        return door + 0.5 + (40 - door) * t ** 1.2 + 4 * math.sin(t * math.pi), 1.5 + 3.6 * t

    for x in range(L0, L1):
        sl = gy0 + round(0.6 * math.sin(x * 0.09 + 1))
        for y in range(sl, H):
            t = (y - sl) / (H - sl)
            slope = drift(x - 1, y) - drift(x + 1, y) + 0.6 * (drift(x, y - 1) - drift(x, y + 1))
            v = 0.8 - 0.14 * t + slope * 1.8
            if y >= base:
                pc, hw = path(y)
                u = (x - pc) / hw
                if abs(u) <= 1:            # trodden snow in shadow, darkest on the left wall of the track
                    tv = 0.25 + 0.4 * (u + 1) - (0.35 if h(x // 2, y // 2, 243) < 0.2 else 0)
                    front[y][x] = ramp(p["track"], tv, x, y)
                    continue
                if 1 < u < 1 + 1.2 / hw:  # the lit lip on the right
                    v = 1.0
                elif -1 - 1.2 / hw < u < -1:
                    v = 0.55
            if y == sl:
                v = max(v, 0.9)
            front[y][x] = ramp(p["snow"], v, x, y)
    # a mound of buried something in the snow
    mx0, my0 = 66, 28.4
    for y in range(25, 31):
        for x in range(59, 74):
            q = ((x - mx0) / 3.4) ** 2 + ((y - my0) / 1.5) ** 2
            if q < 1:
                v = 1.0 - 0.6 * ((x - mx0 + 2) / 5 + (y - my0 + 1) / 2.4)
                front[y][x] = ramp(p["snow"], v, x, y)
            elif q < 1.9 and x > mx0 - 1 and y > my0:
                front[y][x] = ramp(p["snow"], 0.45, x, y)

    # the cabin: its gable faces us on the right, the side wall in shade on the left, a thick round roof of snow
    eave = ay + round(gw * k)
    left = ax - gw - sd

    def rake(x: int) -> float:
        return ay + abs(x - ax) * k

    for y in range(eave + 1, base):           # side wall: logs in shade, a dark seam under each
        for x in range(left + 1, ax - gw):
            front[y][x] = p["side"][1] if (y - eave) % 2 else p["side"][0]
    for x in range(ax - gw, ax + gw + 1):     # gable wall: boards up top, logs below
        for y in range(math.ceil(rake(x)) + 1, base):
            if y <= eave:
                col = p["board"][x % 2]
            else:
                col = p["log"][1] if (y - eave) % 2 else p["log"][0]
            front[y][x] = col
    for y in range(eave + 1, base):           # log ends at the corners, one pixel proud
        if (y - eave) % 2:
            for x in (left, ax - gw - 1, ax + gw + 1):
                front[y][x] = p["logend"]
    wins = [(ax - 6, eave + 3), (left + 3, eave + 3)]   # a window on each wall, four by three in a frame
    for n, (wx, wy) in enumerate(wins):
        for y in range(wy - 1, wy + 4):
            for x in range(wx - 1, wx + 5):
                edge = y in (wy - 1, wy + 3) or x in (wx - 1, wx + 4)
                front[y][x] = (p["frame"] if n == 0 else p["side"][1]) if edge else p["window"][0 if y == wy else 1]
        for x in range(wx - 1, wx + 5):       # a ledge of snow on the sill
            front[wy + 4][x] = p["rsnow"][1] if wx <= x < wx + 3 else p["rsnow"][0]
    for y in range(eave + 2, base):
        for x in range(door - 1, door + 3):
            front[y][x] = p["frame"] if x in (door - 1, door + 2) or y == eave + 2 else p["door"]
    chim = ax - 5                             # a stone chimney through the roof, capped with snow
    for y in range(ay - 4, ay + 1):
        for x in (chim, chim + 1):
            front[y][x] = p["chim"][(x - chim + y) % 2 if y % 2 else x - chim]
    for x in range(chim - 1, chim + 3):
        front[ay - 5][x] = p["rsnow"][2] if x < chim + 2 else p["rsnow"][1]
    front[ay - 6][chim] = p["rsnow"][2]
    front[ay - 6][chim + 1] = p["rsnow"][2]
    for y in range(ay - 2, eave + 1):         # the roof's snow, a thick round slab, lit along its top
        xr = ax - (y - ay) / k
        x0, x1 = math.floor(xr - sd - 0.5), math.ceil(xr)
        if y == ay - 2:                       # rounded crown
            x0, x1 = x0 + 2, x1 - 2
        for x in range(x0, x1 + 1):
            if not left - 2 <= x <= ax or (x in (chim, chim + 1) and y <= ay):
                continue
            down = (y - ay + 2) / (eave - ay + 3)
            col = p["rsnow"][2] if down < 0.45 else p["rsnow"][1] if down < 0.85 else p["rsnow"][0]
            if y == ay - 2 or (x == x0 and y < eave - 1):
                col = p["rlit"]
            front[y][x] = col
    for x in range(left - 2, ax - gw + 1):   # the slab's thick lip, rounded, hanging over the side wall
        front[eave + 1][x] = p["rsnow"][0] if left - 1 <= x else p["snow"][2]
        if left <= x < ax - gw - 1 and h(x, 0, 251) < 0.4:
            front[eave + 2][x] = p["rsnow"][0]
    for x in range(ax - gw - 1, ax + gw + 3):        # snow along both rakes: lit top, thick body, shaded underside
        r = math.floor(rake(x))
        if x > ax + gw + 1:
            r -= 1
        front[r - 2][x] = p["rlit"] if x <= ax + 1 else p["rsnow"][2]
        front[r - 1][x] = p["rsnow"][2]
        front[r][x] = p["rsnow"][2] if x < ax else p["rsnow"][1]
        front[r + 1][x] = p["rsnow"][0]
    for x in range(left - 1, ax + gw + 3):   # snow banked against the walls
        front[base][x] = ramp(p["snow"], 0.75, x, base)
        if h(x, 1, 252) < 0.5 and not door - 2 <= x <= door + 3:
            front[base - 1][x] = ramp(p["snow"], 0.88, x, base - 1)
    glow = p.get("lit_window")
    if glow:
        # warm light from the windows pools on the snow in front, a smooth dithered fall-off
        pool = p["pool"]
        for y in range(base - 1, H):
            for x in range(L0, L1):
                g = 0.0
                for wx, wy in wins:
                    d = math.hypot((x - wx - 1.5) / 7.5, (y - base) / 3.2)
                    g = max(g, (1 - d) * (1.0 if wx > left + 3 else 0.6))
                if g > 0 and front[y][x] in p["snow"]:
                    front[y][x] = ramp(pool, g * 1.15, x, y) if g * 1.15 > 0.12 else front[y][x]
        for x in range(door - 2, door + 4):    # a faint warm rim on the snow by the door
            if (x + base) % 2 or door <= x <= door + 1:
                front[base][x] = p["rim"]

    # the sides: a calm, darker spruce wood, a row of middling trees and a few tall ones framing the strip's ends
    calm = {"dark": p["etree"], "snow0": p["ssnow"][0], "snow1": p["ssnow"][1], "snow2": p["ssnow"][2]}
    rows = []
    for start, stop, seed in ((L0 - 2, -9, 301), (MW + 9, L1 + 2, 302)):
        x, i = float(start), 0
        while x < stop:
            tall = 8 + int(h(i, 0, seed) * 6)
            rows.append((x, 25 - int(h(i, 2, seed) * 2) - tall, 25 - int(h(i, 2, seed) * 2), 2.2 + tall * 0.12))
            x += 5 + h(i, 1, seed) * 4
            i += 1
    for tx, top, b, hw in rows:
        edge_spruce(front, tx, top, b, hw, calm, 4.0)
    for tx, top, b, hw in ((-46, 5, 30, 6.0), (-70, -3, 31, 7.5), (142, 4, 30, 6.0), (166, -4, 31, 7.5)):
        edge_spruce(front, tx, top, b, hw, calm, 6.0)

    # near spruces: the edges framed by big dark trees of a few broad tiers, two smaller ones by the cabin
    near = {"dark": p["tree"][0], "mid": p["tree"][1], "snow0": p["tsnow"][0], "snow1": p["tsnow"][1],
            "snow2": p["tsnow"][2]}
    edge = {"dark": p["etree"], "snow0": p["esnow"][0], "snow1": p["esnow"][1], "snow2": p["esnow"][2]}
    for tx, top, b, hw, s in ((26, 16, 27, 2.4, 261), (63, 15, 26, 2.6, 264)):
        spruce(front, tx, top, b, hw, near, s, 2.8)
        for x in range(round(tx - hw * 0.7), round(tx + hw * 0.7) + 1):
            front[b + 1][x] = ramp(p["snow"], 0.55, x, b + 1)
    for tx, top, b, hw, step in ((20, 8, 28, 5.0, 5.0), (73, 7, 28, 5.4, 5.0), (11, 0, 29, 7.0, 5.8),
                                 (84, -1, 29, 7.5, 5.8), (3, -6, 31, 8.5, 6.5), (93, -8, 31, 9.0, 6.5)):
        edge_spruce(front, tx, top, b, hw, edge, step)


    clouds = None
    if p.get("clouds"):                       # a field that repeats every 48 px: the drift of 96 a loop closes
        clouds = [[0.0] * W for _ in range(H)]
        for y in range(1, 12):
            band = math.sin(math.pi * (y - 1) / 11)
            for x in range(W):
                clouds[y][x] = fbm(x * 3 / 48, y * 0.32, 271, 3, 3) * (0.55 + 0.45 * band) - p["cloud_thr"]

    def shade(d: list[list[float]], x: int, y: int) -> str | None:
        thin = side_dist(x - X0) * 0.03        # the clouds thin out over the sides, so few edges move there
        if d[y][x] <= thin:
            return None
        if d[y - 1][x] <= thin:
            return p["clouds"][2]
        if y + 1 < H and d[y + 1][x] <= thin:
            return p["clouds"][0]
        return p["clouds"][1]

    flakes = [(h(i, 0, 281) * MW, h(i, 1, 281) * H, 1 + int(h(i, 2, 281) * 3), h(i, 3, 281)) for i in range(54)]
    # a few slow flakes on the sides, so the snow goes on without much to draw
    for i in range(8):
        sx = h(i, 0, 282) * X0
        flakes.append((sx - X0 if i % 2 else MW + sx, h(i, 1, 282) * H, 1 + int(h(i, 2, 282) * 2), h(i, 3, 282)))
    smoke = p["smoke"]

    def extra(f: int, wide_put) -> None:
        def put(x: int, y: int, c: str, sky_only: bool) -> None:
            wide_put(x + X0, y, c, sky_only)

        for i, (x, y, col) in enumerate(stars):
            if side_dist(x) and i % 3:            # on the sides only one star in three twinkles
                continue
            if (f // 4 + i * 5) % 16 == 0:
                put(x, y, p["star"][2], True)
            elif (f // 4 + i * 5) % 16 == 8 and col != p["star"][0]:
                put(x, y, p["star"][0], True)
        if glow:
            # the fire inside: a soft flicker of the whole window, now and then one pane dimmer
            lv = 0.5 + 0.3 * math.sin(2 * math.pi * f / 64) + 0.35 * (h((f // 4) % 48, 0, 291) - 0.5)
            for n, (wx, wy) in enumerate(wins):
                for y in range(wy, wy + 3):
                    for x in range(wx, wx + 4):
                        v = lv - 0.15 * n + (0.25 if y == wy + 1 and 0 < x - wx < 3 else 0)
                        v -= 0.25 if y == wy + 2 else 0
                        v -= 0.3 if h((f // 6) % 32, x + y * 5, 293) < 0.08 else 0
                        put(x, y, p["window"][2] if v < 0.3 else p["window"][0] if v < 0.75 else p["window"][1], False)
        # smoke: a thin plume from the chimney, swaying, leaning on the wind and thinning out as it rises
        for k in range(12):
            q = k / 11
            sx = chim + 0.5 + k * 0.8 + 1.0 * q * math.sin(2 * math.pi * f / 48 - k * 0.55)
            sy = ay - 7 - k * 0.55 - 0.6 * q * math.cos(2 * math.pi * f / 96 - k * 0.4)
            if k > 6 and h(k, (f // 4) % 48, 292) < (k - 6) / 7:
                continue
            put(round(sx), round(sy), smoke[min(len(smoke) - 1, int(q * len(smoke)))], False)
            if 0.3 < q < 0.75:
                put(round(sx), round(sy) - 1, smoke[-1], False)
        # falling snow, three speeds, swaying
        for i, (x0, y0, sp, ph) in enumerate(flakes):
            y = (y0 + f * sp * H / FRAMES) % H
            x = x0 + 1.4 * math.sin(2 * math.pi * (f / 64 + ph))
            if 0 <= x0 < MW:
                x %= MW
            put(round(x) % MW if 0 <= x0 < MW else round(x), int(y), p["flake"][0] if sp == 1 else p["flake"][1], False)

    return {"back": flat(back), "front": flat(front), "clouds": clouds, "shade": shade, "extra": extra}


# --- scene 2: fireflies ----------------------------------------------------------------------------------
def fireflies(p: dict) -> dict:
    back, front = layer(), layer()
    vx, vy = 45, 17                           # where the path goes into the mist
    gx, gy = 41, 16                           # the heart of the glow

    def mist(x: float, y: float) -> float:
        d = math.hypot((x - vx) / 34, (y - vy + 5) / 15)
        return 0.4 + 0.6 * max(0.0, 1 - d) ** 1.3 + 0.14 * (fbm(x * 0.08, y * 0.12, 301) - 0.5) - 0.014 * max(0, 12 - y)

    for y in range(H):
        for x in range(L0, L1):
            back[y][x] = ramp(p["mist"], mist(x, y), x, y)

    # trunks, far to near: the far ones pale shapes in the mist, the near ones dark, thick, mossy on the left
    def trunk(x0: float, wid: float, foot: int, fade: float | None, seed: int) -> None:
        lean = (h(seed, 0, 311) - 0.5) * 0.08
        for y in range(min(H, foot + 1)):
            cx = x0 + lean * (foot - y)
            wv = wid + max(0, y - foot + 3) * 0.5 * min(1.0, wid / 2)
            for x in range(round(cx - wv / 2), round(cx + wv / 2)):
                if not L0 <= x < L1:
                    continue
                u = (x + 0.5 - (cx - wv / 2)) / wv
                if fade is not None:
                    v = mist(x, y) - fade - (0.06 if u > 0.6 and wid > 1 else 0)
                    front[y][x] = ramp(p["mist"], v, x, y)
                else:
                    moss = u < 0.3 and fbm(x * 0.5, y * 0.25, seed) > 0.45
                    front[y][x] = p["bark"][2] if moss else p["bark"][1] if u < 0.55 else p["bark"][0]

    rnd = 0
    for x0 in (4, 9, 14, 19, 24, 28, 31, 35, 37, 53, 56, 59, 63, 67, 71, 76, 81, 86, 90, 94):
        trunk(x0 + (h(rnd, 0, 321) - 0.5) * 2, 1, vy + 1, 0.16, 330 + rnd)
        rnd += 1
    for x0, wid in ((6, 2), (16, 2), (27, 2.5), (34, 1.5), (58, 2), (66, 2.5), (80, 2), (88, 2.5)):
        trunk(x0, wid, vy + 3, 0.34, 340 + rnd)
        rnd += 1
    for x0, wid, foot in ((2, 4, 31), (12, 3, 27), (22, 2, 24), (69, 3, 26), (77, 5, 31), (92, 4, 31)):
        trunk(x0, wid, foot, None, 350 + rnd)
        rnd += 1
    # the sides: the same wood going on, mostly far trunks in the mist, a few nearer, two dark ones
    for k, (start, stop) in enumerate(((L0 + 2, -2), (MW + 2, L1 - 1))):
        x0, i = float(start), 0
        while x0 < stop:
            trunk(x0, 1, vy + 1, 0.16, 360 + i + 40 * k)
            x0 += 3.5 + h(i, k, 361) * 3
            i += 1
    for x0, wid in ((-64, 2), (-41, 2.5), (-13, 2), (110, 2), (131, 2.5), (156, 2)):
        trunk(x0, wid, vy + 3, 0.34, 370 + rnd)
        rnd += 1
    for x0, wid, foot in ((-30, 3, 29), (-58, 4, 31), (126, 3, 29), (153, 4, 31)):
        trunk(x0, wid, foot, None, 380 + rnd)
        rnd += 1
    # canopy: leaves across the top, darker where the trunks are near, a few lit by the glow below
    for y in range(9):
        for x in range(L0, L1):
            v = fbm(x * 0.16, y * 0.32, 361) - y * 0.07 - 0.2 * max(0.0, 1 - abs(x - vx) / 18)
            v += 0.006 * max(0, side_dist(x) - 30)          # thicker towards the strip's far corners
            if v > 0.45:
                front[y][x] = p["leaf"][0] if v > 0.56 else p["leaf"][1] if h(x, y, 362) < 0.65 else p["leaf"][2]

    # ground: undergrowth both sides; ferns and moss glowing yellow-green in a band across the middle
    for y in range(vy - 5, H):
        for x in range(L0, L1):
            bush = fbm(x * 0.14, y * 0.3, 371)
            top = vy - 0.5 - 4.5 * bush * min(1.0, abs(x - vx) / 10)
            if y < top:
                continue
            glow = math.exp(-(((x - gx) / 15) ** 2) - (((y - gy) / 2.8) ** 2))
            glow += 0.55 * math.exp(-(((x - 66) / 9) ** 2) - (((y - 20) / 2.5) ** 2))
            leafy = fbm(x * 0.3, y * 0.55, 372)
            v = 0.22 + 0.85 * glow * (0.5 + 0.7 * leafy) + 0.22 * (h(x, y, 373) - 0.5) - 0.012 * max(0, y - vy)
            if y - top < 1 and glow < 0.3:
                v += 0.12
            front[y][x] = ramp(p["moss"], v, x, y)

    # the path of flat stones, set in rows that widen towards us, dark seams between them
    def path(y: float) -> tuple[float, float]:
        t = (y - vy) / (H - 1 - vy)
        return vx - 2 - 5 * t + 3 * math.sin(t * 2.6), 1.2 + 20 * t ** 1.5

    def row_at(x: int, y: int) -> int:
        d = y - vy + 1.5
        d *= 1 + 0.18 * (vnoise(x * 0.35, d * 0.5, 390) - 0.5)
        return int(math.log(max(d, 1.5) / 1.5) / math.log(1.32))

    def col_at(x: int, y: int, row: int) -> int:
        pc, hw = path(y)
        return math.floor(((x - pc) / hw + 1) * 2.1 + 0.5 * (row % 2) + 0.4 * (h(row, 0, 382) - 0.5))

    for y in range(vy + 1, H):
        pc, hw = path(y)
        for x in range(L0, L1):
            u = (x - pc) / hw
            edge = 1 + 0.4 * (fbm(x * 0.35, y * 0.35, 381) - 0.5)
            if abs(u) > edge or (y < vy + 3 and h(x, y, 380) < 0.5):
                continue
            row = row_at(x, y)
            ci = col_at(x, y, row)
            tone = h(row, ci, 383)
            v = 0.2 + 0.32 * tone + 0.15 * (fbm(x * 0.3, y * 0.5, 384) - 0.5) + 0.1 * (1 - abs(u))
            col = ramp(p["stone"], v, x, y)
            near = y - vy > 3
            if near and (row_at(x, y - 1) != row or (col_at(x - 1, y, row) != ci and h(x, y, 385) < 0.85)):
                col = p["stone"][0] if h(x, y, 386) < 0.85 else p["moss"][2]
            elif near and row_at(x, y - 2) != row and h(x, y, 386) < 0.6:
                col = ramp(p["stone"], v + 0.22, x, y)
            elif abs(u) > edge - 0.15 and h(x, y, 387) < 0.7:
                col = p["moss"][2 if y > 24 else 3]
            elif h(x, y, 388) < 0.035 + 0.04 * (abs(u) > 0.6):
                col = p["leafbit"][int(h(x, y, 389) * 2)]
            front[y][x] = col
    # near leaves, dark and soft, in the lower corners
    for y in range(17, H):
        for x in range(L0, L1):
            d = side_dist(x)
            side = min(x, MW - 1 - x) if not d else 0.6 * min(d, 25) - 1.1 * max(0, d - 45)
            v = fbm(x * 0.14, y * 0.28, 391) + (y - 17) * 0.028 - side * 0.02
            if v > 0.56:
                front[y][x] = p["near"][0] if v > 0.68 else p["near"][1] if h(x, y, 392) < 0.7 else p["near"][2]

    # fireflies: thick in the glowing band, scattered through the trees and over the path
    flies = []
    for i in range(110):
        if i < 64:
            x0 = gx + math.tan((h(i, 0, 401) - 0.5) * 2.4) * 12
            y0 = gy - 1 + (h(i, 1, 401) - 0.5) * 7
        else:
            x0 = h(i, 0, 401) * MW
            y0 = 1 + h(i, 1, 401) * (H - 3)
        per = (48, 64, 96)[int(h(i, 2, 401) * 3)]
        on = int(per * (0.3 + 0.35 * h(i, 3, 401)))
        big = i >= 64 and y0 > 12 and h(i, 4, 401) < 0.45
        flies.append((x0, y0, per, on, int(h(i, 5, 401) * per), h(i, 6, 401), h(i, 7, 401), big))
    for i in range(16):                       # a few on the sides, small, mostly low over the ferns
        sx = h(i, 0, 402) * (X0 - 6)
        x0 = -6 - sx if i % 2 else MW + 5 + sx
        y0 = 11 + h(i, 1, 402) * 12
        per = (64, 96)[int(h(i, 2, 402) * 2)]
        flies.append((x0, y0, per, int(per * 0.3), int(h(i, 5, 402) * per), h(i, 6, 402), h(i, 7, 402), False))

    def extra(f: int, wide_put) -> None:
        def put(x: int, y: int, c: str, sky_only: bool) -> None:
            wide_put(x + X0, y, c, sky_only)

        for x0, y0, per, on, off, a, b, big in flies:
            q = (f + off) % per
            if q >= on:
                continue
            lv = min(1.0, 2.2 * (1 - abs(2 * q / on - 1)))
            x = round(x0 + 1.5 * math.sin(2 * math.pi * (f / 192 + a)) + 0.7 * math.sin(2 * math.pi * (f / 64 + b)))
            y = round(y0 + 1.1 * math.sin(2 * math.pi * (f / 96 + b)))
            if lv > 0.75:
                if big:
                    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                        put(x + dx, y + dy, p["fly"][2], False)
                put(x, y, p["fly"][0], False)
            elif lv > 0.35:
                put(x, y, p["fly"][1], False)
            else:
                put(x, y, p["fly"][2], False)

    return {"back": flat(back), "front": flat(front), "clouds": None, "shade": None, "extra": extra}


# --- palettes ---------------------------------------------------------------------------------------------
CABIN = {
    "Dawn": dict(
        skyh=13, sky=["#8C90BC", "#A39CC4", "#BCA6C8", "#D4B0C4", "#E8BCBC", "#F4C8B4", "#FAD8BC", "#FCE6CC"],
        clouds=["#9C90B4", "#B6A2C0", "#E8C2C4"], cloud_thr=0.54,
        mlit=["#C8C0D8", "#E4DAE6", "#FAF0F0"], mshade=["#9A9CC2", "#B0B2D4", "#C8C8E2"], mrock="#7E7EA4",
        mrim="#FFF6F2", far=["#243440", "#344652", "#8E96BA", "#BCC0DA"],
        snow=["#8E94C2", "#A8ACD2", "#C2C2E0", "#DAD6EA", "#EDE6F0", "#F8F0F4", "#FFFAF8"],
        rsnow=["#B4B6D8", "#E6E0EE", "#FFFAF8"],
        side=["#2E2420", "#3A2E28"], board=["#4E3E32", "#5E4A3A"], log=["#4A3A2E", "#6A5240"], logend="#8A6E52",
        frame="#7A6450", window=["#8A86A8", "#5E5A7C", "#8A86A8"], door="#2A201A", chim=["#5A5060", "#6E6474"],
        tree=["#14242A", "#22383C"], tsnow=["#9294BC", "#D6D4E8", "#FFF8F6"],
        rlit="#FFE8DC", track=["#7478A8", "#8A8EBE", "#A4A6CE"],
        etree="#0C161C", esnow=["#8A8CB4", "#CECCE2", "#F4EEF2"], ssnow=["#7A7CA4", "#B0B0CC", "#D2D0E4"],
        smoke=["#ECE4F0", "#D8D0E4", "#C4BED8"], flake=["#E0DCEC", "#FFFFFF"]),
    "Day": dict(
        skyh=15, sky=["#2A64B0", "#3474BC", "#4284C6", "#5496D0", "#6AA8DA", "#84BAE2", "#A2CCEA", "#C4DEF2"],
        clouds=None,
        mlit=["#B8CCE4", "#DCE6F2", "#FFFFFF"], mshade=["#7E9AC4", "#94AED2", "#AEC2E0"], mrock="#5C6E8E",
        mrim="#FFFFFF", far=["#1E3A36", "#2C4C46", "#8CA6CC", "#C4D4EA"],
        snow=["#7C9CCC", "#96B2DA", "#B2C8E6", "#CCDCF0", "#E2ECF8", "#F2F7FC", "#FFFFFF"],
        rsnow=["#A2BADE", "#E4EEF8", "#FFFFFF"],
        side=["#3A2A20", "#46342A"], board=["#5E4432", "#704F38"], log=["#5A3E2C", "#7E5A3E"], logend="#A07A54",
        frame="#8E6E50", window=["#A8C4E0", "#5A78A4", "#A8C4E0"], door="#30221A", chim=["#5E5A60", "#767278"],
        tree=["#122A26", "#1E4036"], tsnow=["#82A0CC", "#D6E4F4", "#FFFFFF"],
        rlit="#FFFFFF", track=["#5E80B4", "#7494C6", "#8CA8D6"],
        etree="#0A1A18", esnow=["#7898C4", "#CCDCF0", "#F4F8FC"], ssnow=["#6886B2", "#AEC0DC", "#D2DEEE"],
        smoke=["#A8B0BC", "#9AA2B0", "#8C94A4"], flake=["#DCE8F6", "#FFFFFF"]),
    "Night": dict(
        skyh=18, sky=["#040818", "#070E24", "#0B1630", "#10203E", "#162A4C", "#1E365C", "#28446C", "#34527A"],
        stars=True, star=["#FFFFFF", "#C8D6FF", "#6A7EB0"], moon=(60, 4),
        moonc=["#FFF8E0", "#D8D4C0", "#22304E"], clouds=None,
        mlit=["#2E4270", "#435A8A", "#5E78A8"], mshade=["#18244A", "#202E56", "#2A3A64"], mrock="#121C3A",
        mrim="#8AA0CC", far=["#050A12", "#0A121C", "#24345A", "#3C4E7E"],
        snow=["#1C2A50", "#24365E", "#2E426C", "#3A507C", "#4A628E", "#5E76A2", "#788EB8"],
        rsnow=["#2E426C", "#5E76A2", "#8AA0C8"],
        side=["#0E0C12", "#161218"], board=["#1E1820", "#261E24"], log=["#1C161A", "#2A2024"], logend="#3A2E2C",
        frame="#4A3424", window=["#FFC46A", "#FFE6A0", "#F09A40"], door="#100C0E", chim=["#1A1A26", "#242432"],
        tree=["#03070C", "#08121A"], tsnow=["#1C2848", "#4A5E8C", "#7C92C0"],
        rlit="#A8B8DC", track=["#121C3C", "#18264A", "#202E56"],
        etree="#020408", esnow=["#0E1630", "#26365E", "#4C6294"], ssnow=["#0A1028", "#1E2C50", "#38486E"],
        smoke=["#8A9AC0", "#6A7AA4", "#4E5E88"], flake=["#5A6E9A", "#A8B8DC"],
        lit_window=True, rim="#8A7478",
        pool=["#3A507C", "#4A5480", "#5E5C80", "#76667E", "#90727A", "#AC8078", "#C89276", "#E0A878"]),
}
FIREFLY = {
    "Dusk": dict(
        mist=["#020C08", "#05160F", "#0A2218", "#102E20", "#163C2A", "#1E4C36", "#285E44", "#367254", "#4A8A66",
              "#68A47E"],
        bark=["#030806", "#0A1610", "#24401E"],
        leaf=["#020604", "#08180E", "#1A3C1E"],
        moss=["#030A06", "#081A0E", "#0E2A14", "#18401A", "#2A5A1E", "#4A7C22", "#7AA82A", "#B4D23A", "#E8F46A"],
        stone=["#080E0E", "#1A2424", "#283636", "#384A46", "#4C5E56", "#627468", "#7A8A7A"],
        leafbit=["#4A2E16", "#6E4A22"],
        near=["#010402", "#04100A", "#0A2210"],
        fly=["#FCFFB8", "#DCF25A", "#86B02C"]),
}
SCENES = [("Snow cabin", cabin, CABIN), ("Fireflies", fireflies, FIREFLY)]
