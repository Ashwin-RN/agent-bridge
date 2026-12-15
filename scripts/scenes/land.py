"""The pixel-art landscapes of abc's opening scenes (`chat/scene.py`), drawn as pixels; `pack.py` stores them.

Each scene is W x 32 pixels (240 wide: a 96-wide picture at x 72 to 167, the land carried on to each side): W terminal
columns by 16 rows, two pixels a cell (upper half block, fg = top, bg =
bottom). Colours come from short ramps, blended with a 4 x 4 ordered dither, the 8-bit way. A scene is a static back
(sky, sun), a drifting cloud field, a static front (land, trees, water) and a few moving things drawn each frame.
192 frames at 50 ms: a 9.6 s loop at 20 frames a second. Needs no packages.
"""

from __future__ import annotations

import math

W, H, FRAMES = 240, 32, 192  # the middle 96 (x 72 to 167) is the picture; the sides carry it on
BAYER = [[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]]


# --- tools -------------------------------------------------------------------------------------------
def dith(x: int, y: int) -> float:
    return (BAYER[y % 4][x % 4] + 0.5) / 16


def ramp(cols: list[str], v: float, x: int, y: int) -> str:
    v = min(1.0, max(0.0, v))
    p = v * (len(cols) - 1)
    i = int(p)
    if i >= len(cols) - 1:
        return cols[-1]
    return cols[i + 1] if p - i > dith(x, y) else cols[i]


def h(ix: int, iy: int, seed: int) -> float:
    n = (ix * 374761393 + iy * 668265263 + seed * 1442695041) & 0xFFFFFFFF
    n = ((n ^ (n >> 13)) * 1274126177) & 0xFFFFFFFF
    return ((n ^ (n >> 16)) & 0xFFFFFFFF) / 2**32


def vnoise(x: float, y: float, seed: int, period: int | None = None) -> float:
    x0, y0 = math.floor(x), math.floor(y)
    fx, fy = x - x0, y - y0
    sx, sy = fx * fx * (3 - 2 * fx), fy * fy * (3 - 2 * fy)

    def at(ix: int, iy: int) -> float:
        return h(ix % period if period else ix, iy, seed)

    a = at(x0, y0) + (at(x0 + 1, y0) - at(x0, y0)) * sx
    b = at(x0, y0 + 1) + (at(x0 + 1, y0 + 1) - at(x0, y0 + 1)) * sx
    return a + (b - a) * sy


def fbm(x: float, y: float, seed: int, octaves: int = 3, period: int | None = None) -> float:
    total, amp, norm = 0.0, 0.5, 0.0
    for o in range(octaves):
        total += amp * vnoise(x * 2**o, y * 2**o, seed + o * 31, period * 2**o if period else None)
        norm += amp
        amp *= 0.5
    return total / norm


def layer() -> list[list[str | None]]:
    return [[None] * W for _ in range(H)]


def cloud_field(seed: int, y0: int, y1: int, scale_y: float, thr: float) -> list[list[float]]:
    """Cloud density, periodic across the width so the drift loops: one lattice cell every 16 pixels (6 over 96, 15
    over 240), whatever the width."""
    cells = W // 16
    f = [[0.0] * W for _ in range(H)]
    for y in range(y0, y1):
        band = math.sin(math.pi * (y - y0) / (y1 - y0))
        for x in range(W):
            f[y][x] = fbm(x * cells / W, y * scale_y, seed, 3, cells) * (0.55 + 0.45 * band) - thr
    return f


# --- placing the 96-pixel picture in the wide scene ------------------------------------------------------------
X0 = (W - 96) // 2  # the picture's left edge; a multiple of 4, so the dither falls as it did at 96 wide
TAU = 2 * math.pi


def outside(u: float, ease: float = 24) -> float:
    """0 inside the picture (u 0 to 95), rising smoothly to 1 over `ease` pixels out on either side."""
    s = min(1.0, max(0.0, -u, u - 95) / ease)
    return s * s * (3 - 2 * s)


def rolled(field: list[list[float]]) -> list[list[float]]:
    """A cloud field moved so that its column 0 sits at the picture's left edge, as it did at 96 wide."""
    return [[row[(x - X0) % W] for x in range(W)] for row in field]


# --- scene 1: meadow at sunset -------------------------------------------------------------------------
def meadow(p: dict) -> dict:
    hz = 20
    sun = (X0 + 30, 15.5)
    back, front = layer(), layer()
    for y in range(H):
        for x in range(W):
            d = math.hypot((x - sun[0]) * 0.8, y - sun[1])
            glow = max(0.0, 1 - d / 26) ** 1.6
            v = 0.82 * (y / hz) ** 1.25 + 0.55 * glow
            back[y][x] = ramp(p["sky"], v, x, y)
            if d < 3.0:
                back[y][x] = p["sun"] if d < 2.2 else p["sunglow"]
    # far hills on the sides, in the haze of the sky, behind the treeline
    for x in range(W):
        u = x - X0
        out = outside(u, 30)
        if out:
            top = hz - out * (1.5 + 4.5 * fbm(u * 0.025, 4, 13))
            for y in range(int(top), hz + 1):
                front[y][x] = p["sky"][3] if y > top + 1.5 or h(u, y, 14) < 0.5 else p["sky"][2]
    # distant treeline, left, lit at the top near the sun; on the right it rises again past the big trees
    for x in range(W):
        u = x - X0
        if u < 58:
            top = hz - 0.5 - 2.6 * fbm(u * 0.18, 3, 11) * min(1.3, 1 - u / 70)
        elif u > 95:
            top = hz + 0.5 - outside(u, 16) * (1.0 + 2.2 * fbm(u * 0.18, 3, 11))
        else:
            continue
        for y in range(int(top), hz + 1):
            near = max(0.0, 1 - abs(x - sun[0]) / 14)
            far = p["haze2"] if fbm(u * 0.3, y * 0.6, 12) > 0.55 else p["haze"]
            front[y][x] = p["rim"] if (y == int(top) and near > 0.2 and h(u, y, 3) < near) else far

    # big trees, right: a pine and broad crowns
    def crown(u: int, y: int) -> bool:
        for cx, cy, rx, ry, s in ((61, 14, 4, 3, 5), (84, 6, 7, 5, 3), (93, 10, 5, 6, 4), (78, 13, 4, 3, 6)):
            if ((u - cx) / rx) ** 2 + ((y - cy) / ry) ** 2 < 1 + 0.7 * (fbm(u * 0.35, y * 0.35, s) - 0.5):
                return True
        for top, cx, k in ((1, 70, 0.36), (8, 56, 0.3)):
            if top <= y < hz - 1:
                tier = ((y - top) % 4) / 3
                if abs(u - cx) <= (y - top) * k * (0.55 + 0.45 * tier) + 0.5:
                    return True
        return False

    for y in range(H):
        for u in range(54, 112):
            x = X0 + u
            if y < hz + 1 and crown(u, y):
                if not crown(u - 1, y) or not crown(u, y - 1):
                    front[y][x] = p["rim"]
                elif not crown(u - 2, y):
                    front[y][x] = p["rim2"]
                else:
                    front[y][x] = p["tree2"] if fbm(u * 0.4, y * 0.4, 21) > 0.58 else p["tree"]
    for tx in (56, 61, 70, 78, 84, 93):
        for y in range(10, hz + 1):
            if front[y][X0 + tx] is None or front[y][X0 + tx] in (p["tree"], p["tree2"]):
                front[y][X0 + tx] = p["tree"]
    # grass
    for x in range(W):
        u = x - X0
        gy = hz + round(0.8 * math.sin(u * 0.07))
        for y in range(gy, H):
            t = (y - gy) / (H - gy)
            sunlit = max(0.0, 1 - abs(x - sun[0]) / 26) * max(0.0, 1 - t * 1.8)
            v = t * 1.05 - 0.55 * sunlit + (h(u, y, 5) - 0.5) * 0.28
            front[y][x] = ramp(p["grass"], v, x, y)

    # fence in perspective, from the middle out to the right, ending at a post just past the picture
    def rail_y(u: float) -> tuple[float, float, float]:
        g = hz + 0.6 + (u - 40) * 0.1
        ph = 1.2 + (u - 40) * 0.1
        return g, g - ph * 0.95, g - ph * 0.5

    for u in range(40, 100):
        g, top, mid = rail_y(u)
        for ry in (top, mid):
            front[int(ry)][X0 + u] = p["fence"]
    u = 40.0
    while u < 100:
        g, top, _ = rail_y(u)
        wide = 2 if u > 72 else 1
        for uu in range(int(u), int(u) + wide):
            for y in range(int(top) - 1, int(g) + 1):
                front[y][X0 + uu] = p["fence"]
            front[int(top) - 1][X0 + uu] = p["fencelit"]
        u += 2.6 + (u - 40) * 0.22
    clouds = rolled(cloud_field(17, 1, 15, 0.22, 0.52))
    thin = [0.15 * outside(x - X0, 20) for x in range(W)]  # fewer clouds on the sides

    def shade(d: list[list[float]], x: int, y: int) -> str | None:
        k = thin[x]
        if d[y][x] <= k:
            return None
        below = y + 1 < H and d[y + 1][x] <= k
        above = d[y - 1][x] <= k
        near = max(0.0, 1 - math.hypot(x - sun[0], y - sun[1]) / 48)
        if below:
            return p["cloudrim"] if near > 0.45 else p["cloudlit"] if near > 0.12 else p["cloudmid"]
        if above:
            return p["cloudmid"]
        return p["cloud"] if d[y][x] > 0.06 + k else p["cloudmid"]

    blades = [u for u in range(-X0, W - X0, 2) if h(u, 1, 41) > 0.45 + 0.4 * outside(u, 16)]
    motes = [(i, 0, 96) for i in range(12)] + [(12, -X0, X0 - 20), (13, 116, X0 - 20)]  # two out on the sides

    def extra(f: int, put) -> None:
        # rays, flickering
        for k in range(7):
            a = math.pi * (1.12 + k * 0.127)
            n = (3, 4, 5, 6, 7, 5)[(f // 4 + k * 3) % 6]
            for r in range(5, 5 + n, 2):
                put(round(sun[0] + math.cos(a) * r * 1.2), round(sun[1] + math.sin(a) * r), p["sunglow"], True)
        # three birds, out from behind the big trees and away off the left edge
        for i, (oy, start) in enumerate(((7, 80), (9, 85), (8, 90))):
            bx = X0 + start - (f * (start + X0 + 4)) // FRAMES
            up = (f // 3 + i) % 2
            put(bx, oy + up, p["bird"], True)
            put(bx + 1, oy + 1 - up, p["bird"], True)
            put(bx + 2, oy + up, p["bird"], True)
        # blades swaying in the foreground, and pollen drifting
        for u in blades:
            lean = round(math.sin(TAU * (f / 48 + u * 0.05)) * 0.9 * (1 - outside(u, 12)))
            tall = 2 + int(h(u, 2, 41) * 3)
            for k in range(tall):
                put(X0 + u + (lean if k == tall - 1 else 0), H - 1 - k, p["blade"] if k < tall - 1 else p["bladetip"], False)
        for i, left, span in motes:
            age, life = (f + i * 13) % 96, ((f + i * 13) // 96) % 2
            px = X0 + left + h(i, 2 * life, 51) * span + age * 0.3
            py = 22 + h(i, 2 * life + 1, 51) * 7 + math.sin(TAU * f / 48 + i) * 1.2
            if 4 <= age < 92 and (f // 4 + i) % 6:
                put(round(px), round(py), p["pollen"], False)

    return {"back": back, "front": front, "clouds": clouds, "shade": shade, "extra": extra}


# --- scene 2: the milky way -------------------------------------------------------------------------------
def night(p: dict) -> dict:
    back, front = layer(), layer()
    ax, ay, bx, by = 14, 33, 86, -3
    lx, ly = bx - ax, by - ay
    ln = math.hypot(lx, ly)

    def across(u: int, y: int) -> float:
        """Signed distance from the band's middle line: straight across the picture, then over in an arch, turning
        within 18 pixels, whose far leg comes down the right of the sky at a gentle slope."""
        if u <= 95:
            return ((u - ax) * ly - (y - ay) * lx) / ln
        q, turn, bend = u - 95, 18, 0.75
        if q <= turn:
            z = q / turn
            mid, slope = -7.5 - 0.5 * q + bend * turn * (z ** 3 - z ** 4 / 2), -0.5 + bend * z * z * (3 - 2 * z)
        else:
            mid, slope = -7.5 - 0.5 * turn + bend * turn / 2 + (bend - 0.5) * (q - turn), bend - 0.5
        return -(y - mid) / math.hypot(1, slope)

    for y in range(H):
        for x in range(W):
            u = x - X0
            glow = max(0.0, 1 - math.hypot((u - 48) * 0.5, (y - 31) * 1.4) / 18) ** 1.5
            v = 0.85 * (y / 30) ** 1.6 + 0.5 * glow
            c = ramp(p["sky"], v, x, y)
            d = across(u, y)
            b = math.exp(-((d / 6.5) ** 2)) * (0.45 + 0.75 * fbm(u * 0.14, y * 0.14, 61, 4))
            b -= 0.42 * math.exp(-(((d - 1.2) / 1.6) ** 2)) * fbm(u * 0.25, y * 0.25, 62)
            b *= 1 - 0.4 * outside(u, 40)  # the far leg of the arch, fainter
            if b > 0.22:
                c = ramp(p["band"], (b - 0.22) / 0.75, x, y)
            back[y][x] = c
            chance = 0.972 - 0.04 * math.exp(-((d / 7) ** 2))
            if h(u, y, 63) > chance:
                tier = h(u, y, 64)
                back[y][x] = p["star"][0] if tier > 0.7 else p["star"][1] if tier > 0.35 else p["star"][2]
    # hills, rising a little higher out on the sides
    for x in range(W):
        u = x - X0
        top = 28 + 2.4 * fbm(u * 0.05, 9, 71) - 1.2 * math.exp(-(((u - 70) / 9) ** 2))
        top -= outside(u, 30) * (1.0 + 4.0 * fbm(u * 0.022, 5, 73))
        for y in range(int(top), H):
            front[y][x] = p["ground"]
        if h(u, 0, 72) < 0.5:
            front[int(top)][x] = p["groundrim"]
    # a lone pine on the hill
    for y in range(18, 29):
        half = (y - 18) * 0.38 + 0.3 - 0.9 * (((y - 18) % 3) / 3)
        for x in range(round(X0 + 80 - half), round(X0 + 80 + half) + 1):
            front[y][x] = p["ground"]
    # stars that twinkle: only those in the open sky, fewer out on the sides
    stars = [(x, y, 12 if outside(x - X0, 8) < 0.5 else 32) for y in range(H) for x in range(W)
             if front[y][x] is None and back[y][x] in p["star"]]
    bright = [(X0 + u, y) for u, y in ((22, 5), (58, 4), (40, 15), (88, 12), (8, 20))]

    def extra(f: int, put) -> None:
        for i, (x, y, every) in enumerate(stars):
            if (f // 2 + i * 7) % every == 0:
                put(x, y, p["star"][2], True)
        for i, (x, y) in enumerate(bright):
            hot = (f // 4 + i) % 6 != 0
            put(x, y, p["star"][0], True)
            if hot:
                for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    put(x + dx, y + dy, p["star"][1], True)
        for start, sx, sy in ((50, X0 + 84, 2), (140, X0 + 46, 1)):
            t = f - start
            if 0 <= t < 16:
                for k, col in enumerate(p["trail"]):
                    q = t - k
                    if q >= 0:
                        put(sx - 2 * q, sy + q, col, True)

    return {"back": back, "front": front, "clouds": None, "shade": None, "extra": extra}


# --- scene 3: blossom river ----------------------------------------------------------------------------------
def blossom(p: dict) -> dict:
    hz = 17
    back, front = layer(), layer()
    for y in range(H):
        for x in range(W):
            back[y][x] = ramp(p["sky"], (y / hz) ** 1.1, x, y)
    trees = ((4, 8, 8, 6, 1), (18, 11, 5, 4, 2), (29, 12, 4, 3, 3), (40, 13, 3, 2.5, 7), (64, 12, 4, 3, 4),
             (76, 10, 6, 4.5, 5), (91, 7, 9, 6.5, 6),
             # smaller ones along the far bank on the sides, thinning out away from the picture
             (-15, 12, 4, 3, 8), (-27, 13.5, 2.5, 2, 9), (-52, 12.5, 3.5, 2.6, 10),
             (111, 12.5, 3.5, 2.6, 11), (122, 13.5, 2.5, 2, 12), (149, 13, 3, 2.3, 13))

    def crown(u: int, y: int) -> tuple[float, float] | None:
        for cx, cy, rx, ry, s in trees:
            q = ((u - cx) / rx) ** 2 + ((y - cy) / ry) ** 2
            if q < 1 + 1.0 * (fbm(u * 0.4, y * 0.4, s) - 0.5):
                return (y - (cy - ry)) / (2 * ry), (u - cx) / rx
        return None

    # far hills on the sides, in the haze of the sky
    for x in range(W):
        u = x - X0
        out = outside(u, 28)
        if out:
            far = hz - 1 - out * (2 + 5 * fbm(u * 0.03, 2, 87))
            near = hz - 1 - out * (1 + 3 * fbm(u * 0.05, 6, 88))
            for y in range(int(far), hz):
                front[y][x] = p["sky"][2] if y >= near else p["sky"][3]
    # far bank, then trunks, then crowns
    for x in range(W):
        for y in range(hz - 1, hz + 1):
            front[y][x] = p["bank"]
    for cx, cy, rx, ry, s in trees:
        for y in range(int(cy + ry * 0.4), hz):
            front[y][X0 + cx] = p["trunk"]
            if y > hz - 3:
                front[y][X0 + cx - 1] = p["trunk"]
    for y in range(hz):
        for x in range(W):
            u = x - X0
            c = crown(u, y)
            if c:
                down, side = c
                v = 0.95 - 0.55 * down - 0.2 * side + 0.35 * (fbm(u * 0.5, y * 0.5, 81) - 0.5)
                front[y][x] = ramp(p["bloom"], v, x, y)

    # river and banks
    def river(y: int) -> tuple[float, float]:
        t = (y - hz) / (H - 1 - hz)
        return 52 - 28 * t ** 1.3, 1.5 + 21 * t ** 1.5

    picture = [[front[y][x] or back[y][x] for x in range(W)] for y in range(H)]
    for y in range(hz + 1, H):
        cx, hw = river(y)
        t = (y - hz) / (H - 1 - hz)
        for x in range(W):
            u = x - X0
            if abs(u - cx) <= hw:
                sy = 2 * hz - y
                sx = min(W - 1, max(0, x + (1 if y % 2 else -1) * (1 if h(u // 3, y, 91) > 0.5 else 0)))
                src = picture[sy][sx] if sy >= 0 else p["sky"][0]
                if src in p["bloom"]:
                    c = p["bloom"][max(0, p["bloom"].index(src) - 1)]
                elif src in p["sky"]:
                    c = ramp(p["water"], 1 - p["sky"].index(src) / (len(p["sky"]) - 1) * 0.9 + t * 0.1, x, y)
                else:
                    c = p["water"][0]
                front[y][x] = c
            else:
                edge = abs(abs(u - cx) - hw) < 1.2
                v = 0.25 + 0.6 * t + (h(u, y, 92) - 0.5) * 0.35
                c = p["bankedge"] if edge else ramp(p["grass"], v, x, y)
                far = abs(u - cx) - hw
                patch = fbm(u * 0.12, y * 0.3, 97) > 0.56
                dense = (0.55 if patch else 0.03) * (0.4 + 0.6 * t) * min(1.0, far / 6) * (1 - 0.45 * outside(u, 30))
                if not edge and h(u, y, 93) < dense:
                    c = p["flowers"][int(h(u, y, 94) * len(p["flowers"]))]
                front[y][x] = c
    clouds = rolled(cloud_field(101, 1, 11, 0.3, 0.55))
    thin = [0.16 * outside(x - X0, 20) for x in range(W)]  # fewer clouds on the sides

    def shade(d: list[list[float]], x: int, y: int) -> str | None:
        k = thin[x]
        if d[y][x] <= k:
            return None
        if d[y - 1][x] <= k:
            return p["cloudlit"]
        if y + 1 < H and d[y + 1][x] <= k:
            return p["cloudshadow"]
        return p["cloud"]

    # ripples run down the river, each row a whole number of its widths a loop, about half a pixel a frame
    ripples = []
    for i in range(20):
        y = hz + 2 + (i * 5) % (H - hz - 2)
        cx, hw = river(y)
        span = 2 * hw + 1
        ripples.append((y, cx, hw, span, max(1, round(96 / span)), h(i, 0, 95)))
    # petals fall across the scene, one pass a loop, out of sight above and below; fewer out on the sides
    petals = [(X0 - 10 + h(i, 0, 96) * 190, h(i, 1, 96)) for i in range(12)]
    petals += [(h(i, 0, 96) * (W + 86), h(i, 1, 96)) for i in range(12, 18)]

    def extra(f: int, put) -> None:
        for y, cx, hw, span, laps, off in ripples:
            u = round(cx - hw + (off * 2 * hw + f * laps * span / FRAMES) % span)
            if abs(u - cx) <= hw - 1:
                put(X0 + u, y, p["ripple"], False)
                put(X0 + u + 1, y, p["ripple"], False)
        for i, (x0, off) in enumerate(petals):
            q = (f / FRAMES + off) % 1
            x = x0 - q * 86 + math.sin(TAU * f / 64 + i) * 1.5
            put(round(x), round(-5 + q * 42), p["petal"][i % 2], False)

    return {"back": back, "front": front, "clouds": clouds, "shade": shade, "extra": extra}


# --- palettes: three for each scene ---------------------------------------------------------------------------
MEADOW = {
    "Golden hour": dict(
        sky=["#1E2547", "#323A63", "#4E4A73", "#7B5878", "#B0647A", "#DA7A62", "#F0A256", "#FFD07A"],
        sun="#FFF8D6", sunglow="#FFE79A", haze="#2C3530", haze2="#38403A", rim="#F2B25A", rim2="#D9823A",
        tree="#121812", tree2="#1D2716", fence="#2A1D14", fencelit="#D9944E",
        grass=["#F0DC6E", "#C2C64C", "#8CAA3C", "#5C842E", "#3A6024", "#22401A"],
        cloud="#3B3050", cloudmid="#6A4A62", cloudlit="#E48A5C", cloudrim="#FFC46E",
        bird="#1A1420", blade="#4E7A2A", bladetip="#C8D45A", pollen="#FFE08A"),
    "Navy tide": dict(
        sky=["#081428", "#0D2240", "#14345E", "#1E4F80", "#2E78A4", "#5AA8C2", "#FF9AA8", "#FFD6C2"],
        sun="#FFF4EC", sunglow="#FFC2B8", haze="#0A1A2C", haze2="#10243A", rim="#FF8FA3", rim2="#4FDCEE",
        tree="#050D18", tree2="#0A1A2A", fence="#061020", fencelit="#4FDCEE",
        grass=["#7FE0C8", "#3FB8A8", "#1F8A8A", "#14606E", "#0E4256", "#082C40"],
        cloud="#14284A", cloudmid="#2A4A78", cloudlit="#FF8FA3", cloudrim="#FFD0C0",
        bird="#06101D", blade="#1F7A80", bladetip="#7FE0C8", pollen="#A9F1FA"),
    "Lavender dusk": dict(
        sky=["#1C1438", "#2E2058", "#48307A", "#6A4294", "#9458A8", "#C474B0", "#EE9AB4", "#FFD2C4"],
        sun="#FFF2F0", sunglow="#FFC8D8", haze="#2A1E3E", haze2="#36284E", rim="#FFB0C8", rim2="#C88AE0",
        tree="#140E22", tree2="#20163A", fence="#1A1028", fencelit="#FFB0C8",
        grass=["#D8C8F0", "#A8A0E0", "#7A7CC4", "#545CA0", "#363E78", "#222852"],
        cloud="#2E2050", cloudmid="#5A3E7A", cloudlit="#F08AB8", cloudrim="#FFD0DC",
        bird="#140E22", blade="#545CA0", bladetip="#D8C8F0", pollen="#FFE0F0"),
}
NIGHT = {
    "Violet": dict(
        sky=["#050820", "#0A1038", "#121A56", "#1E2674", "#30348C", "#4C40A0", "#7A52AA", "#B06C9E", "#E08A84"],
        band=["#3A3C9A", "#5650BC", "#7A66D4", "#A07EE2", "#C89AEC", "#E8C4F4", "#FFFFFF"],
        star=["#FFFFFF", "#CFE0FF", "#8A9AE0"], ground="#04050A", groundrim="#1C1236",
        trail=["#FFFFFF", "#CFE0FF", "#8A9AE0", "#5650BC"]),
    "Aurora teal": dict(
        sky=["#020A12", "#04141F", "#06202E", "#0A2E3E", "#0E3E4C", "#125054", "#1A6A5A", "#2E8A62", "#5AB070"],
        band=["#0E5A5A", "#147A6E", "#1E9C80", "#3CC296", "#7EE0B4", "#C4F6DC", "#FFFFFF"],
        star=["#FFFFFF", "#C4F6F0", "#6AA6B0"], ground="#010406", groundrim="#0A2A26",
        trail=["#FFFFFF", "#C4F6F0", "#6AA6B0", "#147A6E"]),
    "Rose": dict(
        sky=["#0E0410", "#1E0A22", "#2E1036", "#44164A", "#5E1E5A", "#7C2A66", "#A03C6E", "#C85A70", "#F08A6E"],
        band=["#6A2A6A", "#8E3A80", "#B45494", "#D878A8", "#F2A2C0", "#FFD4E0", "#FFFFFF"],
        star=["#FFFFFF", "#FFD8E8", "#B07AA0"], ground="#070207", groundrim="#2A0E28",
        trail=["#FFFFFF", "#FFD8E8", "#B07AA0", "#8E3A80"]),
}
BLOSSOM = {
    "Sakura": dict(
        sky=["#2A7CC4", "#4492D0", "#62A8DA", "#86BEE4", "#AED4EE", "#D6EAF6"],
        bloom=["#7E1A48", "#A82C62", "#CE4A82", "#E8709E", "#F7A0C0", "#FFD0E2"],
        trunk="#4A2A30", bank="#5E8E62", bankedge="#3E6E46",
        grass=["#8CC45A", "#68A846", "#4A8A38", "#326A2A"],
        water=["#3E6EA8", "#5A8CC4", "#7EAAD8", "#A8C8E8", "#D6E8F6"],
        flowers=["#FF5FA2", "#FF94C4", "#C77DFF", "#FFFFFF", "#E04A8A"],
        cloud="#F4F8FC", cloudlit="#FFFFFF", cloudshadow="#C6D4E6", ripple="#F0F8FF", petal=["#FFC4DC", "#FFFFFF"]),
    "Mint lagoon": dict(
        sky=["#0E2E4E", "#164466", "#1E5E7E", "#2E7E96", "#56A6B4", "#9AD2D4"],
        bloom=["#0A4E5A", "#0E6E76", "#18948E", "#3EBCA8", "#7EDCC4", "#C4F4E4"],
        trunk="#1A2A36", bank="#14404A", bankedge="#0E2E3A",
        grass=["#2A706E", "#1C5458", "#14444A", "#0C3038"],
        water=["#081E36", "#0E2E4E", "#1A4A6A", "#2E6E8A", "#5AA0B4"],
        flowers=["#4FDCEE", "#FF8FA3", "#A9F1FA", "#FFFFFF", "#9B87FF"],
        cloud="#D4ECF2", cloudlit="#F4FCFF", cloudshadow="#8EB8C8", ripple="#A9F1FA", petal=["#A9F1FA", "#FFFFFF"]),
    "Autumn": dict(
        sky=["#3A5A8A", "#5A72A0", "#8A8AA8", "#C0A0A0", "#E8B890", "#FFD8A0"],
        bloom=["#6A1A10", "#9A2E14", "#C8481C", "#E8702A", "#F8A040", "#FFD070"],
        trunk="#3A2218", bank="#6A6A3A", bankedge="#4A4A28",
        grass=["#C8B460", "#A89040", "#86702E", "#5E5020"],
        water=["#2A3E5E", "#3E5A7E", "#6A7E96", "#A8A0A0", "#E8C8A0"],
        flowers=["#FF8A3A", "#FFD070", "#E84A2A", "#FFFFFF", "#C86A2A"],
        cloud="#FCEEDC", cloudlit="#FFFFFF", cloudshadow="#D8B8A8", ripple="#FFF0D8", petal=["#F8A040", "#E8702A"]),
}
SCENES = [("Meadow at sunset", meadow, MEADOW), ("Milky Way", night, NIGHT), ("Blossom river", blossom, BLOSSOM)]


def frames_of(s: dict) -> list[list[list[str]]]:
    out = []
    clouds = s["clouds"]
    # The clouds drift half a pixel a frame, FRAMES // 2 pixels a loop, odd rows a frame after even ones so that only
    # half the rows step at a time. When the drift is not a whole number of widths the field seen at the end of the
    # loop is fed in from the start, density for density, so the last frame runs into the first: same speed and size
    # as at 96 wide, no jump and no repeat across the width.
    lag = FRAMES // 2
    blend = bool(clouds) and lag % W != 0
    mean = [sum(row) / W for row in clouds] if clouds else []

    def drifted(y: int, f: int) -> list[float]:
        row, shift = clouds[y], (f + (y & 1)) // 2
        if not blend:
            return [row[(x + shift) % W] for x in range(W)]
        t = math.pi / 2 * shift / lag
        ca, cb, m = math.cos(t), math.sin(t), mean[y]
        return [m + (row[(x + shift) % W] - m) * ca + (row[(x + shift - lag) % W] - m) * cb for x in range(W)]

    for f in range(FRAMES):
        img = [row[:] for row in s["back"]]
        if clouds:
            d = [drifted(y, f) for y in range(H)]
            for y in range(1, H):
                for x in range(W):
                    c = s["shade"](d, x, y)
                    if c:
                        img[y][x] = c
        sky_mask = [[s["front"][y][x] is None for x in range(W)] for y in range(H)]
        for y in range(H):
            for x in range(W):
                if s["front"][y][x]:
                    img[y][x] = s["front"][y][x]

        def put(x: int, y: int, c: str, sky_only: bool) -> None:
            if 0 <= x < W and 0 <= y < H and (not sky_only or sky_mask[y][x]):
                img[y][x] = c

        s["extra"](f, put)
        out.append(img)
    return out
