"""Two northern night scenes for abc's opening, drawn like `land.py`'s: a lighthouse on a cliff under the Milky Way,
and an aurora over a fjord. Same size, tools and frame count; `land.frames_of` composes them.

    uv run --with pillow python scripts/scenes/preview.py coast_north "Lighthouse" OUT_DIR --gif
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from land import FRAMES, H, W, fbm, h, layer, ramp  # noqa: E402

TAU = 2 * math.pi


def mix(a: str, b: str, t: float) -> str:
    """The colour t of the way from a to b."""
    ca = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    cb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(u + (v - u) * t):02X}" for u, v in zip(ca, cb, strict=True))


# --- scene 1: lighthouse -------------------------------------------------------------------------------------
def lighthouse(p: dict) -> dict:
    hz = 19
    back, front = layer(), layer()
    lamp = (75.5, 7.5)
    # sky: slate teal at the top, a green glow over the sea; the Milky Way rising from the horizon, leaning right
    ax, ay, bx, by = 20, 24, 52, -6
    lx, ly = bx - ax, by - ay
    ln = math.hypot(lx, ly)
    stars: list[tuple[int, int, str]] = []
    for y in range(hz):
        for x in range(W):
            glow = max(0.0, 1 - math.hypot((x - 30) * 0.4, (y - hz) * 1.2) / 24) ** 1.3
            v = 0.08 + 0.55 * (y / hz) ** 1.6 + 0.4 * glow
            c = ramp(p["sky"], v, x, y)
            d = ((x - ax) * ly - (y - ay) * lx) / ln
            along = ((x - ax) * lx + (y - ay) * ly) / ln / ln
            core = 0.6 + 0.75 * math.exp(-(((along - 0.22) / 0.26) ** 2))
            b = math.exp(-((d / 6.5) ** 2)) * (0.3 + 0.85 * fbm(x * 0.15, y * 0.2, 161, 4)) * core
            b -= 0.55 * math.exp(-(((d + 1.0) / 1.5) ** 2)) * fbm(x * 0.28, y * 0.28, 162) * (0.4 + core * 0.6)
            if b > 0.22:
                c = ramp(p["band"], (b - 0.22) / 0.75, x, y)
            back[y][x] = c
            chance = 0.955 - 0.06 * math.exp(-((d / 6) ** 2))
            if h(x, y, 163) > chance and y < hz - 1:
                tier = h(x, y, 164)
                col = p["star"][0] if tier > 0.9 else p["star"][1] if tier > 0.55 else p["star"][2]
                back[y][x] = col
                stars.append((x, y, col))

    # sea: a pale line at the horizon, misty long-exposure water, darker towards us
    for y in range(hz, H):
        for x in range(W):
            t = (y - hz) / (H - 1 - hz)
            streak = fbm(x * 0.03, y * 0.5, 181, 2)
            glow = math.exp(-(((x - 27) / 11) ** 2)) * (1 - t) ** 2
            v = 0.6 - 0.5 * t ** 0.7 + 0.25 * (streak - 0.5) + 0.3 * glow
            if y == hz:
                v = 0.74 + 0.2 * math.exp(-(((x - 27) / 14) ** 2))
            front[y][x] = ramp(p["sea"], v, x, y)

    # the cliff: a flat grassy top from x 64, a rugged face falling left into the sea
    def cliff_top(x: int) -> float:
        if x >= 63:
            return 20 + 0.7 * fbm(x * 0.2, 3, 171)
        return 20 + (63 - x) * 1.15 + 3.2 * (fbm(x * 0.22, 4, 172) - 0.5) + 0.8 * (h(x // 2, 0, 173) - 0.5)

    # the rock's relief, lit from the upper left by the sky: blocks, ledges that step down, a few cracks
    def relief(x: float, y: float) -> float:
        r = fbm(x * 0.22, y * 0.3, 176, 3)
        band = (y + 3 * fbm(x * 0.1, 0, 191)) / 3.6
        f = band - math.floor(band)
        return r + 0.12 * f * f

    land = [[False] * W for _ in range(H)]
    for x in range(W):
        top = cliff_top(x)
        for y in range(hz, H):
            if y >= top:
                land[y][x] = True
                depth = y - top
                grass = (1.4 + 1.8 * fbm(x * 0.2, 0, 178)) if x > 58 else 1.3
                if depth < 1:
                    c = p["grasslit"] if h(x, y, 177) > 0.35 else p["grass"][3]
                elif depth < grass:
                    c = ramp(p["grass"], 0.85 - depth * 0.3 + 0.3 * (h(x, y, 179) - 0.5), x, y)
                elif depth < grass + 1 and h(x, y, 180) > 0.5:
                    c = p["grass"][0]
                else:
                    light = max(-0.35, min(0.35, (relief(x, y) - relief(x + 1, y + 1)) * 4.5))
                    v = 0.56 + light - 0.03 * (y - 20) + 0.1 * (fbm(x * 0.5, y * 0.5, 193) - 0.5)
                    v -= 0.3 * max(0.0, (y - 23) / 8) * max(0.0, 1 - (x - 50) / 22)
                    # ledges: a lit shelf with a shadow under it
                    for ly0 in (23.5, 26.5, 29.5):
                        ly = ly0 + 1.5 * (fbm(x * 0.15, ly0, 194) - 0.5) + (63 - x) * 0.3 * (x < 63)
                        if fbm(x * 0.12, ly0, 195) > 0.45:
                            if 0 <= y - ly < 1:
                                v = 0.88 - 0.03 * (y - 20)
                            elif 1 <= y - ly < 2:
                                v = 0.12
                    if abs(fbm(x * 0.13, y * 0.18, 192, 2) - 0.5) < 0.03 and h(x, y, 196) > 0.2:
                        v = 0.05
                    c = ramp(p["cliff"], v, x, y)
                front[y][x] = c

    # rocks: rounded lumps sitting in the water, and a dark ledge across the bottom left, lit on top
    lumps = ((43, 27, 5, 3.6), (34, 29.2, 3.5, 2.8), (50, 24.6, 2.5, 2.4), (26, 30.6, 2.6, 2.0), (14, 25.4, 1.8, 1.5))
    for cx, cy, rx, ry in lumps:
        for x in range(math.floor(cx - rx), math.ceil(cx + rx) + 1):
            q = 1 - ((x - cx) / rx) ** 2
            if q <= 0 or not 0 <= x < W:
                continue
            top = cy - ry * math.sqrt(q) - 0.6 * (fbm(x * 0.6, cy, 184) - 0.5)
            for y in range(max(hz + 1, math.floor(top + 0.5)), min(H, math.floor(cy) + 1)):
                if land[y][x]:
                    continue
                land[y][x] = True
                down = y - top
                if down < 1:
                    c = p["rocklit"] if x < cx + rx * 0.4 else p["rock"][4]
                else:
                    v = 0.75 - 0.22 * down + 0.3 * (cx - x) / rx + 0.25 * (fbm(x * 0.5, y * 0.5, 186) - 0.5)
                    c = ramp(p["rock"], v, x, y)
                front[y][x] = c
    for x in range(0, 30):
        top = 29.2 + 1.3 * math.sin(x * 0.19 + 1) + 1.2 * (fbm(x * 0.3, 5, 183) - 0.5) + max(0, x - 20) * 0.3
        for y in range(max(hz + 1, math.floor(top + 0.5)), H):
            land[y][x] = True
            lit = y == math.floor(top + 0.5) and h(x, y, 185) > 0.25
            v = 0.45 * fbm(x * 0.35, y * 0.5, 187) - 0.1 * (y - top)
            front[y][x] = p["rocklit"] if lit else ramp(p["rock"], v, x, y)

    sea = [(x, y) for y in range(hz + 1, H) for x in range(W) if not land[y][x]]
    sea_set = set(sea)
    for x, y in sea:
        mist = 0.0
        for dx in range(-6, 7):
            for dy in range(-1, 1):
                q = (x + dx, y + dy)
                if 0 <= q[0] < W and hz + 1 < q[1] < H and q not in sea_set:
                    mist = max(mist, 1 - math.hypot(dx / 6, dy / 1.5))
        if mist > 0:
            t = (y - hz) / (H - 1 - hz)
            streak = fbm(x * 0.04, y * 0.7, 181)
            v = 0.62 - 0.5 * t ** 0.7 + 0.45 * (streak - 0.5) + 0.45 * mist * fbm(x * 0.1, y * 0.8, 188)
            front[y][x] = ramp(p["sea"], v, x, y)

    # the lighthouse: a white tower tapering up, a soft shadow side; gallery rail, glass band with the lamp, dark cap
    tower = {}
    for y in range(10, 22):
        left = 73 if y >= 21 else 74
        right = 78 if y >= 16 else 77
        for x in range(left, right + 1):
            k = x - 74
            if x == left and left == 73:
                c = p["tower"][1]
            elif k <= 1:
                c = p["tower"][0]
            elif x == right:
                c = p["tower"][3]
            elif x == right - 1:
                c = ramp(p["tower"][1:4], 0.55, x, y)
            else:
                c = p["tower"][1]
            tower[(x, y)] = c
    for x in range(72, 80):
        tower[(x, 9)] = p["ironlit"] if x < 75 else p["iron"]
    for y in (7, 8):
        tower[(74, y)] = p["glass"]
        tower[(77, y)] = p["iron"]
        tower[(75, y)] = p["lamp"][0]
        tower[(76, y)] = p["lamp"][0] if y == 7 else p["lamp"][1]
    for x in range(74, 78):
        tower[(x, 6)] = p["iron"]
    tower[(75, 5)] = p["iron"]
    tower[(76, 5)] = p["iron"]
    tower[(75, 4)] = p["iron"]
    tower[(75, 13)] = p["iron"]
    tower[(76, 17)] = p["iron"]
    # keeper's house: small, white walls, a dull red roof
    for y in range(18, 22):
        for x in range(79, 86):
            tower[(x, y)] = p["wall"] if x < 84 else p["wallshade"]
    for x in range(80, 85):
        tower[(x, 15)] = p["roof"][1]
    for x in range(79, 86):
        tower[(x, 16)] = p["roof"][2] if x < 82 else p["roof"][1]
    for x in range(78, 87):
        tower[(x, 17)] = p["roof"][0]
    tower[(84, 14)] = p["iron"]
    tower[(81, 19)] = p["window"]
    tower[(83, 20)] = p["iron"]
    tower[(83, 21)] = p["iron"]
    for (x, y), c in tower.items():
        front[y][x] = c

    # how near each sea pixel is to rock or cliff, for the foam: beside and below it, not behind it
    near: dict[tuple[int, int], float] = {}
    for x, y in sea:
        best = 9.0
        for dx in range(-3, 4):
            for dy in range(-2, 0):
                q = (x + dx, y + dy)
                if 0 <= q[0] < W and hz + 1 < q[1] < H and q not in sea_set:
                    best = min(best, math.hypot(dx * 0.45, (dy + 0.6) * 1.8))
        for cx, cy, rx, ry in lumps:
            if y >= cy:
                best = min(best, math.hypot(max(0.0, abs(x - cx) - rx + 0.8) * 0.6, (y - cy) * 1.6))
        if best < 3.2:
            near[(x, y)] = best

    bright = [(14, 4), (60, 3), (31, 13), (88, 5), (6, 15)]

    def extra(f: int, put) -> None:
        for i, (x, y, col) in enumerate(stars):
            if (f // 3 + i * 7) % 16 == 0:
                put(x, y, p["star"][2], False)
        for i, (x, y) in enumerate(bright):
            put(x, y, p["star"][0], False)
            if (f // 4 + i * 2) % 6 < 4:
                for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    put(x + dx, y + dy, p["star"][2], True)
        # foam: breathes in and out along the rocks
        swell = 0.5 + 0.5 * math.sin(TAU * f / 96)
        for (x, y), dist in near.items():
            reach = (0.5 + 1.8 * swell) * (0.5 + 1.0 * fbm(x * 0.12, y * 0.9, 182))
            if dist < reach:
                v = (1 - dist / reach) ** 1.1 * (0.35 + 0.55 * swell)
                c = ramp([front[y][x]] + p["foam"], v, x, y)
                put(x, y, c, False)
        # the beam: two opposite beams turning once per loop; long and bright when pointing left and towards us
        theta = TAU * f / FRAMES
        flare = 0.0
        for k in (0, math.pi):
            a = theta + k
            side, toward = math.cos(a), math.sin(a)
            flare = max(flare, toward)
            if abs(side) < 0.08:
                continue
            length = 70 * abs(side) ** 0.7
            strength = 0.55 + 0.45 * max(0.0, toward)
            dirx, diry = (-1 if side < 0 else 1), -0.14
            nrm = math.hypot(dirx, diry)
            ux, uy = dirx / nrm, diry / nrm
            spread = 0.08 + 0.06 * max(0.0, toward)
            x_end = round(lamp[0] + dirx * length)
            for x in range(max(0, min(round(lamp[0]), x_end)), min(W, max(round(lamp[0]), x_end) + 1)):
                run = abs(x - lamp[0])
                mid = lamp[1] + run * diry
                reach = 2 + run * spread * 1.2
                for y in range(max(0, math.floor(mid - reach)), min(hz, math.ceil(mid + reach) + 1)):
                    rx, ry = x - lamp[0], y - lamp[1]
                    t = rx * ux + ry * uy
                    if t < 1.5 or t > length:
                        continue
                    d = abs(-rx * uy + ry * ux)
                    hw = 0.7 + t * spread
                    if d > hw:
                        continue
                    v = strength * math.exp(-2.4 * t / length) * (1 - (d / hw) ** 2) ** 0.7 * 1.6
                    if v > 0.06:
                        put(x, y, ramp([back[y][x]] + p["beam"], v, x, y), True)
        # the lamp's halo, biggest when a beam faces us
        r = 1.8 + 2.8 * max(0.0, flare) ** 4
        for y in range(1, 13):
            for x in range(70, 82):
                d = math.hypot(x - lamp[0], (y - lamp[1]) * 1.1)
                if d < r:
                    put(x, y, ramp([back[y][x]] + p["beam"], (1 - d / r) ** 0.8 * 1.3, x, y), True)

    return {"back": back, "front": front, "clouds": None, "shade": None, "extra": extra}


LIGHTHOUSE = {
    "Night": dict(
        sky=["#060B12", "#09111A", "#0D1820", "#111F27", "#15272D", "#1A3034", "#203A3A", "#284640", "#335246",
             "#42604E"],
        band=["#22403F", "#2E4C4A", "#3E5A54", "#52695F", "#6C7E70", "#8E9A86", "#B4BAA2", "#DCDCC4"],
        star=["#F4FAF6", "#8CA6A2", "#4A6262"],
        sea=["#0E1A20", "#12202A", "#172830", "#1D3138", "#243A40", "#2E464A", "#3A5456", "#4C6464", "#647A78", "#8AA09C"],
        foam=["#3E5456", "#5E7474", "#8AA09E", "#B8C8C6", "#E2EAE8", "#FAFCFA"],
        rock=["#05080A", "#0A0F11", "#121A1C", "#1C2628", "#283436", "#34444A"], rocklit="#506870",
        cliff=["#06090A", "#0D1211", "#151C18", "#1F271E", "#2C3424", "#3E4630", "#545A3C", "#6E6E4A"],
        grass=["#122016", "#1A2C1C", "#243A22", "#30482A"], grasslit="#46603A",
        tower=["#F4F6F0", "#DCE2DE", "#AEB8B6", "#7C8A8C"], iron="#141A1E", ironlit="#4A5458",
        lamp=["#FFFFFF", "#FFF2B8"], glass="#E8D890",
        wall="#D2D8D2", wallshade="#8E9A98", roof=["#4A1A18", "#74302A", "#94463A"], window="#FFCC6E",
        beam=["#24464E", "#36606A", "#58848C", "#8AB0B4", "#C6E0E0", "#F4FCFA"]),
}


# --- scene 2: aurora fjord -----------------------------------------------------------------------------------
def aurora(p: dict) -> dict:
    hz = 23  # the far shore of the lake
    back, front = layer(), layer()
    stars: list[tuple[int, int]] = []
    for y in range(H):
        for x in range(W):
            v = 0.1 + 0.55 * (y / hz) ** 1.3 + 0.25 * max(0.0, 1 - math.hypot(x - 46, (y - 12) * 1.6) / 40)
            back[y][x] = ramp(p["sky"], v, x, y)
            if y < 16 and h(x, y, 201) > 0.982:
                back[y][x] = p["star"][1] if h(x, y, 202) > 0.6 else p["star"][2]
                stars.append((x, y))

    # mountains: snow lit from the upper left, rock showing in gullies that run down from each peak
    ranges = [  # (peak x, peak y, left slope, right slope, seed, distance 0 near .. 1 far)
        (41, 15, 0.9, 0.8, 207, 1.6), (57, 13, 0.9, 1.0, 208, 1.6), (76, 12.5, 0.9, 0.8, 209, 1.6),
        (51, 15.5, 0.8, 0.9, 211, 1.0), (60, 16.5, 0.8, 0.7, 212, 1.0), (70, 14.5, 0.9, 0.75, 213, 1.0),
        (11, 8.5, 0.55, 0.45, 214, 0.4), (27, 14, 0.6, 0.5, 215, 0.4),
        (91, 6.5, 0.75, 0.9, 217, 0.0), (80, 12.5, 0.7, 0.6, 218, 0.0),
    ]
    rock = [[False] * W for _ in range(H)]
    for far in (1.6, 1.0, 0.4, 0.0):
        peaks = [r for r in ranges if r[5] == far]
        for x in range(W):
            best, owner = 99.0, None
            for px, py, ls, rs, seed, _ in peaks:
                top = py + (px - x) * ls if x < px else py + (x - px) * rs
                top += 2.4 * (fbm(x * 0.28, py, seed) - 0.5) * min(1.0, abs(x - px) / 4)
                top += 0.7 * (h(x, 1, seed) - 0.5) * min(1.0, abs(x - px) / 3)
                if top < best:
                    best, owner = top, (px, py, ls, rs, seed)
            if owner is None:
                continue
            px, py, ls, rs, seed = owner
            for y in range(max(0, math.floor(best + 0.5)), hz + 1):
                depth = y - best
                side = (x - px) / (1 + y - py)
                gully = fbm(side * 3.5 + 7, y * 0.12, seed + 50, 3)
                # the faces turned towards the aurora, in the middle, take its light; the others are blue-grey
                lit_face = (x - px) * (50 - px) >= 0
                toward = abs(side)
                if lit_face:
                    lit = 1.0 - 0.28 * min(1.0, toward) - 0.02 * depth
                else:
                    lit = 0.42 - 0.08 * min(1.0, toward) - 0.012 * depth
                lit += 0.2 * (fbm(x * 0.25, y * 0.25, seed + 60) - 0.5) - 0.12 * far
                if far > 1:
                    lit = 0.36 + 0.14 * lit_face + 0.1 * (fbm(x * 0.3, y * 0.3, seed) - 0.5) - 0.01 * depth
                spur = abs(gully - 0.5) < 0.04
                stony = abs(gully - 0.64) < 0.035 + 0.004 * depth and depth > 1.5 and far <= 1
                if depth < 0.8:
                    c = ramp(p["snow"], (1.0 if lit_face else 0.6) - 0.12 * far - 0.25 * max(0.0, far - 1), x, y)
                elif stony:
                    c = ramp(p["rock"], 0.3 + lit * 0.6, x, y)
                elif spur and lit_face:
                    c = ramp(p["snow"], lit + 0.12, x, y)
                else:
                    c = ramp(p["snow"], lit, x, y)
                if y >= hz - 1:
                    c = ramp(p["rock"], 0.2 + 0.3 * h(x, y, 219), x, y)
                front[y][x] = c
                rock[y][x] = True

    # the dark slope at the left and the road along the shore
    def slope_top(x: int) -> float:
        return 14 + x * 0.45 + 0.012 * x * x + 1.5 * (fbm(x * 0.2, 0, 221) - 0.5)

    for x in range(W):
        top = slope_top(x)
        for y in range(H):
            if y >= top:
                v = 0.25 + 0.4 * fbm(x * 0.3, y * 0.3, 222) - 0.04 * (y - top)
                front[y][x] = p["slopelit"] if y - top < 1 and x < 25 else ramp(p["slope"], v, x, y)
                rock[y][x] = True

    # the lake: the scene mirrored, darker and bluer, broken by gentle ripples; squeezed so the peaks show in it
    lum = lambda c: sum(int(c[i:i + 2], 16) for i in (1, 3, 5))

    def mirror(y: int) -> int:
        return max(0, round(hz - (y - hz) * 1.9))

    picture = [[front[y][x] or back[y][x] for x in range(W)] for y in range(H)]
    lake: list[tuple[int, int]] = []
    for y in range(hz + 1, H):
        for x in range(W):
            if front[y][x] is not None:
                continue
            sy = mirror(y)
            sx = min(W - 1, max(0, x + round(0.7 * math.sin(y * 2.1 + x * 0.09))))
            near = [picture[min(hz, sy + dy)][min(W - 1, sx + dx)] for dy in (0, 1) for dx in (0, 1)]
            bright = sum(lum(c) for c in near) / 4 / 765
            front[y][x] = ramp(p["lake"], bright * 1.25 - 0.03 * (y - hz), x, y)
            if h(x // 4, y, 232) > 0.96 and y % 2:
                front[y][x] = p["ripple"]
            lake.append((x, y))

    # the shore in front: a strip of rocks curving from the road out into the lake
    for x in range(14, 58):
        top = 27 + (x - 14) * 0.12 + 1.2 * (fbm(x * 0.3, 1, 241) - 0.5) + 0.004 * (x - 30) ** 2
        for y in range(math.floor(top), H):
            front[y][x] = ramp(p["slope"], 0.3 + 0.4 * h(x, y, 242), x, y)
    # the road, pale under the sky, curving in from the bottom left along the foot of the slope
    for y in range(22, H):
        t = (y - 22) / (H - 1 - 22)
        cx = 20 - 17 * t ** 0.8
        hw = 1.0 + 5.5 * t ** 1.2
        for x in range(max(0, math.floor(cx - hw)), min(W, math.ceil(cx + hw) + 1)):
            if abs(x - cx) <= hw:
                v = 0.35 + 0.45 * (1 - t) + 0.25 * (1 - abs(x - cx) / hw) + 0.2 * (h(x, y, 243) - 0.5)
                front[y][x] = ramp(p["road"], v, x, y)
    lake = [(x, y) for x, y in lake if front[y][x] not in p["slope"] and front[y][x] not in p["road"]]
    # where the water mirrors dark things, the aurora's light lies on it in broken horizontal streaks
    shimmer = {(x, y): fbm(x * 0.18, y * 1.7, 233) for x, y in lake if lum(front[y][x]) < 150}

    # aurora: curtains with a lower edge; rays run up from it; brightness drifts along them
    curtains = [  # points of the lower edge, height, brightness, where it is brightest, where its pink fringe is
        ([(20, 3), (30, 8), (40, 11), (47, 13.5), (51, 17), (54, 14), (57, 9), (60, 4), (63, -1)], 5.5, 1.0, 50, (24, 46)),
        ([(50, 13), (60, 10), (72, 6.5), (84, 3.5), (96, 1.5)], 3.2, 0.62, 62, None),
        ([(0, 2.5), (10, 4), (20, 3)], 2.6, 0.42, 10, (2, 16)),
    ]

    def edge(points, x):
        for (x0, y0), (x1, y1) in zip(points, points[1:]):
            if x0 <= x <= x1:
                t = (x - x0) / (x1 - x0)
                t = t * t * (3 - 2 * t)
                return y0 + (y1 - y0) * t
        return None

    edges = [[edge(c[0], x) for x in range(W)] for c in curtains]
    rays = [(9, 1, 0.0, 0.16), (14, -2, 1.3, 0.14), (23, 3, 2.1, 0.1), (37, -1, 0.7, 0.08)]

    def extra(f: int, put) -> None:
        for i, (x, y) in enumerate(stars):
            if (f // 4 + i * 5) % 12 == 0:
                put(x, y, p["star"][0], True)
        ray = [0.78 + sum(a * math.sin(TAU * (k * x / W + s * f / FRAMES) + ph) for k, s, ph, a in rays)
               for x in range(W)]
        sky: dict[tuple[int, int], tuple[float, list[str]]] = {}
        for ci, (pts, tall, power, peak, pink) in enumerate(curtains):
            for x in range(W):
                e = edges[ci][x]
                if e is None:
                    continue
                e += 0.8 * math.sin(TAU * (x / 40 - f / FRAMES) + ci)
                env = 0.55 + 0.45 * math.exp(-(((x - peak) / 14) ** 2))
                b = power * env * ray[x] * (0.88 + 0.12 * math.sin(TAU * (2 * f / FRAMES + x / 32)))
                fringe = pink is not None and pink[0] <= x <= pink[1]
                for y in range(max(0, math.floor(e - tall * 3.5)), min(hz, math.ceil(e + 3))):
                    up = e - y
                    if up >= 0:
                        v = b * math.exp(-up / tall) * (1 + 0.6 * math.exp(-up / 1.3)) * 1.1
                        cols = p["aurora"]
                    elif fringe and up > -3.2:
                        v = b * 1.0 * (1 + up / 3.2) ** 0.7 * min(1.0, (x - pink[0]) / 5, (pink[1] - x) / 5)
                        cols = p["pink"]
                    elif up > -0.8:
                        v = b * 0.5
                        cols = p["aurora"]
                    else:
                        continue
                    if v > 0.1 and v > sky.get((x, y), (0, None))[0]:
                        sky[(x, y)] = (v, cols)
        for (x, y), (v, cols) in sky.items():
            if front[y][x] is None:
                put(x, y, ramp([back[y][x]] + cols, v, x, y), True)
        column = [0.0] * W
        for (x, y), (v, cols) in sky.items():
            if cols is p["aurora"]:
                column[x] = max(column[x], v)
        for (x, y), n in shimmer.items():
            sy = mirror(y)
            if (x, sy) in sky and front[sy][x] is None:
                v = sky[(x, sy)][0] * (0.45 + 0.7 * n)
            else:
                v = column[x] * (n - 0.45) * 2.2 * (1 - (y - hz) / (H - hz) * 0.5)
            if v > 0.12:
                put(x, y, ramp([front[y][x]] + p["glint"], v, x, y), False)

    return {"back": back, "front": front, "clouds": None, "shade": None, "extra": extra}


AURORA = {
    "Night": dict(
        sky=["#03070C", "#050C14", "#07121B", "#0A1822", "#0D1F2A", "#112631", "#152E38", "#1A363E"],
        star=["#FFFFFF", "#BFE6DA", "#6A948C"],
        aurora=["#0E3E3C", "#10584A", "#137A58", "#19A068", "#2AC67E", "#52E49C", "#9CF6C8", "#E6FFF4"],
        pink=["#3E2650", "#64347A", "#904A98", "#C064B4", "#E88ACC"],
        snow=["#22324A", "#34486A", "#4C6488", "#6A84A8", "#90A8C8", "#B8CCE2", "#DEE8F4", "#F6FAFE"],
        rock=["#0A1018", "#121A26", "#1C2636", "#283448"],
        slope=["#04070A", "#080D12", "#0E151C", "#151E26"], slopelit="#24323C",
        road=["#2E3C4C", "#4A5A6E", "#66788E", "#8496AC", "#A6B6C8"],
        lake=["#04101C", "#081828", "#0C2032", "#122A3E", "#1A364C", "#24445C", "#32566E", "#466C84", "#5E829A"],
        ripple="#4A6A86",
        glint=["#164A4A", "#1C6A5C", "#2A8C70", "#4AB088"]),
}

SCENES = [("Lighthouse", lighthouse, LIGHTHOUSE), ("Aurora fjord", aurora, AURORA)]
