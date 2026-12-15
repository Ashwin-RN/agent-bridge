"""Two more of abc's opening scenes, drawn from the owner's reference photos with the tools of `land.py`: a desert of
dunes in three times of day (abc picks one by the hour) and a stag in golden forest mist.

    uv run --with pillow python scripts/scenes/preview.py open_land "Desert" OUT_DIR --gif
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from land import FRAMES, H, W, dith, fbm, h, layer, ramp

TAU = 2 * math.pi


# --- scene 4: desert ---------------------------------------------------------------------------------------------
def ramp_i(cols: list[str], v: float, x: int, y: int) -> int:
    """`ramp`, but the index of the colour, so that a ripple can step it up or down by one."""
    return cols.index(ramp(cols, v, x, y))


MOON = ["..###..", "...###.", "....###", "....###", "....###", "...###.", "..###.."]


def banded(cols: list[str], v: float, x: int, y: int, width: float = 0.35) -> str:
    """`ramp` in wide flat bands: dithered only within `width` of a step between two colours."""
    q = min(1.0, max(0.0, v)) * (len(cols) - 1)
    i = min(int(q), len(cols) - 2)
    t = min(1.0, max(0.0, (q - i - 0.5) / width + 0.5))
    return cols[i + 1] if t > dith(x, y) else cols[i]


def desert(p: dict) -> dict:
    """The far dunes come from a height field, rendered column by column (the voxel-space way) from a camera on a high
    point; the near dune is painted: its sharp ridge runs from the left edge up to its peak, its slip face dark on the
    left, its long windward face lit and rippled, with footprints climbing it and going over the top."""
    hz, fl, cam = 12.5, 48.0, 9.0  # horizon line, focal length (pixels), camera height (metres)
    back, front = layer(), layer()
    star = (66, 4)
    for y in range(H):
        for x in range(W):
            t = min(1.0, y / 12)
            v = p["skyblue"] * t ** 1.3 + (1 - p["skyblue"]) * t ** p["skypow"]
            back[y][x] = ramp(p["sky"], v, x, y)
    stars: list[tuple[int, int, int]] = []
    if p["stars"]:
        ax, ay, bx, by = 6, 15, 46, -6
        lx, ly = bx - ax, by - ay
        ln = math.hypot(lx, ly)
        for y in range(10):
            for x in range(W):
                band = 0.0
                if p["milky"]:
                    d = ((x - ax) * ly - (y - ay) * lx) / ln
                    band = math.exp(-((d / 3.6) ** 2)) * (0.35 + 0.85 * fbm(x * 0.16, y * 0.25, 7, 4))
                    band -= 0.4 * math.exp(-(((d - 0.6) / 1.1) ** 2)) * fbm(x * 0.3, y * 0.3, 8)
                    if band > 0.32:
                        back[y][x] = ramp(p["band"], (band - 0.32) / 0.6, x, y)
                if math.hypot(x - star[0], (y - star[1]) * 1.5) < 4:
                    continue
                if h(x, y, 9) > 1 - p["stars"] * (0.3 + 0.7 * (1 - y / 10)) - 0.05 * max(0.0, band):
                    r = h(x, y, 10)
                    tier = 0 if r > 0.88 else 1 if r > 0.55 else 2
                    back[y][x] = p["star"][tier]
                    stars.append((x, y, tier))
    if p.get("sun"):
        sx, sy = p["sun"]
        for y in range(13):
            for x in range(W):
                d = math.hypot(x - sx, y - sy)
                t = y / 12
                base = p["skyblue"] * t ** 1.3 + (1 - p["skyblue"]) * t ** p["skypow"]
                if d < 12:
                    back[y][x] = ramp(p["sky"], base + 0.75 * (1 - d / 12) ** 2, x, y)
                if d < 4.3 and d >= 3.1 and dith(x, y) < 1.1 - (d - 3.1) / 1.2:
                    back[y][x] = p["sunglow"]
                if d < 3.1:
                    back[y][x] = p["sundisc"]
    if p.get("moon"):
        mx, my = p["moon"]
        for y in range(13):
            for x in range(W):
                d = math.hypot(x - mx, y - my)
                if 3 < d < 7 and back[y][x] not in p["star"]:
                    t = y / 12
                    base = p["skyblue"] * t ** 1.3 + (1 - p["skyblue"]) * t ** p["skypow"]
                    back[y][x] = ramp(p["sky"], base + 0.4 * (1 - d / 7) ** 2, x, y)
        for j, row in enumerate(MOON):
            for i, ch in enumerate(row):
                if ch == "#":
                    back[my - 3 + j][mx - 3 + i] = p["moonlit"]
    # far mountains, low, on the right
    for x in range(W):
        rise = max(max(0.0, 1 - abs(x - cx) / w) * ht for cx, w, ht in
                   ((58, 5, 1.2), (66, 7, 2.4), (72, 6, 3.4), (80, 5, 1.8), (87, 7, 2.6), (94, 5, 1.6)))
        top = 12.9 - rise * (0.85 + 0.3 * fbm(x * 0.4, 1, 21))
        for y in range(int(top + 0.5), 13):
            back[y][x] = p["mtn"]

    # the dunes beyond: layered crests, each face lit or in shadow by which way its crest slopes there (sampled along
    # a diagonal, so a face is cut cleanly from its peak), paler and flatter towards the horizon
    sand = p["sand"]

    def layer_crest(k: int, x: float) -> float:
        base, amp, f1, p1, f2, p2 = ((13.7, 0.5, 0.09, 1.0, 0.21, 0.0), (15.4, 1.0, 0.07, 2.0, 0.17, 0.5),
                                     (17.8, 1.7, 0.055, 0.3, 0.13, 1.7))[k]
        return base + amp * (0.7 * math.sin(x * f1 + p1) + 0.3 * math.sin(x * f2 + p2))

    for k in range(3):
        lit, dark = p["layers"][k]
        for x in range(W):
            c = layer_crest(k, x)
            top = int(c + 0.5)
            for y in range(top, H):
                xs = x + (y - c) * 1.8
                slope = layer_crest(k, xs + 1) - layer_crest(k, xs - 1)
                shaded = slope < -0.02
                i = dark if shaded else lit
                if y == top and not shaded:
                    i = lit + 1
                front[y][x] = sand[i]

    # the near dune: its sharp crest an S-curve from the lower left up to the right; the slip face behind the crest in
    # shadow, cut cleanly at the ridge; the windward face in front lit, lighter towards the crest, a few soft ripples
    def smooth(u: float) -> float:
        u = max(0.0, min(1.0, u))
        return u * u * (3 - 2 * u)

    def crest(x: float) -> float:
        return 28.6 - 11.6 * smooth((x - 2) / 74) + 0.9 * smooth((x - 76) / 20)

    def foot(x: float) -> float:  # the top edge of the slip face, where it meets the dunes beyond
        return crest(x) - 6.5 * (1 - smooth(x / 72)) - 0.4

    cr = [crest(x) for x in range(W)]
    ripples = (3.2, 6.8, 11.0)
    for x in range(W):
        for y in range(int(foot(x) + 0.5), H):
            if y < cr[x] - 0.5:
                u = (y - foot(x)) / max(1.0, cr[x] - foot(x))
                front[y][x] = ramp(sand, p["slip"][0] + (p["slip"][1] - p["slip"][0]) * u, x, y)
            else:
                d = y - cr[x]
                v = p["face"][1] - (p["face"][1] - p["face"][0]) * min(1.0, d / 11)
                c = banded(sand, v, x, y)
                for r in ripples:
                    wob = 0.35 * math.sin(x * 0.16 + r)
                    if abs(d - r * (1 + 0.004 * x) - wob) < 0.5 and 4 < x < 92 - 6 * r:
                        c = sand[max(0, int(v * (len(sand) - 1)) - 1)]
                front[y][x] = c
        top = int(cr[x] + 0.5)
        front[top][x] = sand[p["ridge"]]
        if top + 0.5 - cr[x] > 0.55 and top - 1 >= foot(x):  # a softer step where the crest climbs a row
            front[top - 1][x] = sand[p["ridge"] - 3]

    # footprints walking up along the crest, a little below it, and over the top
    side, x = 1, 9.0
    while x < 77:
        y = cr[int(x)] + 0.6 + 2.4 * (1 - smooth((x - 9) / 64)) + side * 0.35
        px, py = round(x), round(y)
        if py < H:
            front[py][px] = p["print"]
            if py > 26:
                front[py][px + 1] = p["print"]
                if py + 1 < H:
                    front[py + 1][px] = p["printlit"]
        x += 1.5 + 0.38 * (py - 17)
        side = -side

    composed = [[front[y][x] or back[y][x] for x in range(W)] for y in range(H)]
    # wisps of sand lifting off the crests and drifting right: from the crest row of a few columns
    wisps = [(x0, cr[x0] - 0.5, k * 13) for k, x0 in enumerate((62, 70, 77, 84, 91))] + [
        (x0, layer_crest(2, x0) - 0.5, 70 + k * 17) for k, x0 in enumerate((14, 36))]

    def extra(f: int, put) -> None:
        f %= FRAMES
        for i, (x, y, tier) in enumerate(stars):
            k = (f // 4 + i * 7) % 12
            if k == 0:
                put(x, y, p["star"][2] if tier < 2 else back[y][x - 1], True)
            elif k == 1 and tier == 0:
                put(x, y, p["star"][1], True)
        if p["bigstar"]:
            sx, sy = star
            pulse = 0.5 + 0.5 * math.sin(TAU * f / 96)
            arm = p["bigstar"] + int(pulse * 2.99)
            flare = p["flare"]
            for d in range(1, arm + 1):
                c = flare[min(len(flare) - 1, (d - 1) * len(flare) // arm)]
                put(sx + d, sy, c, True)
                put(sx - d, sy, c, True)
                if d < arm:
                    put(sx, sy + d, c, True)
                    put(sx, sy - d, c, True)
            put(sx, sy, p["star"][0], True)
            for dx, dy in ((1, 1), (-1, -1), (1, -1), (-1, 1)):
                put(sx + dx, sy + dy, flare[-1] if pulse > 0.35 else flare[-2], True)
        if p["haze"]:
            for y in range(9, 15):
                s = round(0.75 * math.sin(TAU * (f / 64 + y * 0.29)))
                if s:
                    for x in range(36, W):
                        c = composed[y][min(W - 1, max(0, x + s))]
                        if c != composed[y][x]:
                            put(x, y, c, False)
        for x0, cy, off in wisps:
            for j in range(2):
                a = (f + off + j * 32) % 64
                if a >= 44:
                    continue
                x = x0 + a * 0.3
                y = cy - a * 0.045 - 0.7 * math.sin(a / 44 * math.pi)
                c = p["wisp"][min(len(p["wisp"]) - 1, a * len(p["wisp"]) // 44)]
                put(round(x), round(y), c, False)
                if 6 < a < 34:
                    put(round(x) - 1, round(y + 0.5), p["wisp"][-1], False)

    return {"back": back, "front": front, "clouds": None, "shade": None, "extra": extra}


DESERT = {
    "Day": dict(
        sky=["#4A88C6", "#5694CC", "#64A0D2", "#72AAD6", "#82B4DA", "#94BEDC", "#A6C8DE", "#B8D2E0", "#CAD8DE",
             "#DCE0DA", "#EAE6D6", "#F6EEDA", "#FFF6E6"],
        skyblue=0.62, skypow=6, stars=0, milky=False, bigstar=0, haze=True, sun=(80, 4), sundisc="#FFFFF6", sunglow="#FFF6D6",
        star=["#FFFFFF"] * 3, flare=["#FFFFFF"], band=[], mtn="#BCB8B8",
        sand=["#7A3C1A", "#94501E", "#AE6424", "#C47A2C", "#D69238", "#E4A848", "#EEBE5E", "#F6D27A", "#FCE49E",
              "#FFF2C8"],
        layers=[(8, 7), (7, 5), (7, 4)], slip=(0.22, 0.32), face=(0.55, 0.8), ridge=9,
        print="#94501E", printlit="#FFF2C8", wisp=["#FFF6D8", "#FCE49E", "#F6D27A"]),
    "Twilight": dict(
        sky=["#060A22", "#0A1130", "#0F1A42", "#162452", "#1F2F62", "#2C3A70", "#433F74", "#6A4A74", "#9C5C68",
             "#C8704E", "#E88A48", "#F8A848"],
        skyblue=0.62, skypow=5, stars=0.035, milky=False, bigstar=3, haze=False,
        star=["#FFFFFF", "#C4D0F4", "#5A6AA8"], flare=["#F0F4FF", "#A8B6EC", "#5A6AA8"], band=[], mtn="#1C1A36",
        sand=["#1C1018", "#2A161C", "#3C1E20", "#522826", "#6A342A", "#824230", "#9A5238", "#B06442", "#C47A50",
              "#D89466"],
        layers=[(5, 4), (6, 3), (6, 2)], slip=(0.2, 0.3), face=(0.6, 0.82), ridge=9,
        print="#2A161C", printlit="#D89466", wisp=["#E8B088", "#C47A50", "#9A5238"]),
    "Night": dict(
        sky=["#02040C", "#040818", "#080E24", "#0C1430", "#121C3C", "#1A2648", "#223056", "#2C3C64", "#3A4C72"],
        skyblue=0.8, skypow=5, stars=0.07, milky=True, bigstar=1, haze=False, moon=(88, 5),
        moonlit="#F4F2E4",
        star=["#FFFFFF", "#B8C4EC", "#56648C"], flare=["#D0DAF8", "#7C8AB8", "#3C4A74"],
        band=["#1A2446", "#243058", "#323E6A", "#46547E", "#62729A"], mtn="#0A0E1E",
        sand=["#080B16", "#0E1322", "#151C30", "#1E283E", "#28344E", "#34425E", "#42526E", "#526380", "#667894",
              "#7E90AA"],
        layers=[(5, 4), (6, 3), (6, 2)], slip=(0.12, 0.22), face=(0.55, 0.8), ridge=9,
        print="#0E1322", printlit="#7E90AA", wisp=["#A6B6CE", "#7E90AA", "#526380"]),
}

# --- scene 5: deer in mist ---------------------------------------------------------------------------------------
# The stag, facing left: "#" its silhouette, "=" an ear that flicks. Pose 0 in profile, pose 1 with the head turned
# towards the viewer.
STAG = [
    [".#..#....#......",
     ".#.#....#.#.....",
     "..##...##.......",
     "...#..#.........",
     "....##..........",
     "...####=........",
     ".#####..........",
     "....###.........",
     "....##########..",
     "....###########.",
     ".....##########.",
     ".....#########..",
     "......#.#...#.#.",
     "......#.#...#.#.",
     "......#.#...#.#."],
    ["#.#.....#.#.....",
     ".##.....##......",
     "..#.....#.......",
     "..##...##.......",
     "...#####........",
     "..=#####=.......",
     "....###.........",
     "....###.........",
     "....##########..",
     "....###########.",
     ".....##########.",
     ".....#########..",
     "......#.#...#.#.",
     "......#.#...#.#.",
     "......#.#...#.#."],
]


def deer(p: dict) -> dict:
    back, front = layer(), layer()
    glow = (70, 17)
    mist = p["mist"]

    def air(x: float, y: float) -> float:
        d = math.hypot((x - glow[0]) * 0.55, (y - glow[1]) * 1.0)
        v = 0.3 + 0.62 * math.exp(-((d / 13) ** 2)) + 0.18 * math.exp(-((d / 30) ** 2))
        v += 0.1 * max(0.0, (y - 14) / 18)  # the ground mist
        v -= 0.25 * max(0.0, 1 - x / 40) * max(0.0, 1 - y / 26)  # the shade under the trees
        return v + 0.06 * (fbm(x * 0.07, y * 0.12, 3) - 0.5)

    base = [[air(x, y) for x in range(W)] for y in range(H)]
    for y in range(H):
        for x in range(W):
            back[y][x] = ramp(mist, base[y][x], x, y)
    # far trees, faint in the mist
    for tx, wd, fade in ((33, 1, 0.16), (40, 2, 0.12), (47, 1, 0.08), (79, 2, 0.1), (87, 1, 0.14), (93, 2, 0.18)):
        for y in range(H):
            for x in range(tx, tx + wd):
                lean = round((y - 20) * 0.04)
                back[y][x + lean] = ramp(mist, base[y][x] - fade - 0.05, x, y)
    for y in range(9):
        for x in range(70, W):
            if fbm(x * 0.18, y * 0.3, 4) - (y / 9) * 0.35 + (x - 70) / 80 > 0.48:
                back[y][x] = ramp(mist, base[y][x] - 0.2, x, y)

    # the canopy, top left, reaching right over the path: dark leaves, golden where the light comes through
    clumps = ((4, 4, 10, 7), (16, 7, 8, 4.5), (27, 4, 9, 4), (36, 7, 6, 3.5), (44, 2, 9, 3.2), (55, 1, 8, 2.4),
              (63, -1, 7, 2.2), (24, 10, 4, 2.2), (10, 11, 5, 3))

    def bottom(x: float) -> float:
        return max([cy + ry for cx, cy, rx, ry in clumps if abs(x - cx) < rx] + [0])

    def leafy(x: int, y: int) -> bool:
        wob = 0.55 * (fbm(x * 0.3, y * 0.3, 6) - 0.5)
        return y < 2.2 - x * 0.03 + 2 * wob or any(
            ((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2 < 1 + 1.6 * wob for cx, cy, rx, ry in clumps)

    for y in range(H):
        for x in range(W):
            if x < 72 and leafy(x, y):
                edge = not leafy(x + 1, y) or not leafy(x, y + 1) or not leafy(x + 1, y + 1)
                gold = fbm(x * 0.22, y * 0.3, 7) + 0.12 * (x / 60) - 0.12 * max(0.0, 1 - x / 20) - 0.04
                if edge and h(x, y, 8) < 0.6:
                    front[y][x] = p["leaf"][2 + (h(x, y, 9) > 0.6)]
                elif gold > 0.6:
                    front[y][x] = p["leaf"][1 + (gold > 0.68) + (gold > 0.76 and h(x, y, 10) < 0.4)]
                elif gold > 0.53:
                    front[y][x] = p["leaf"][0 + (h(x, y, 10) < 0.5)]
                else:
                    front[y][x] = p["canopy"][h(x, y, 11) > 0.6]
    # trunks, left: near ones dark, further ones paler; a branch or two into the canopy
    for tx, wd, col, lean in ((3, 4, p["trunk"][0], -0.05), (13, 2, p["trunk"][0], 0.04), (21, 2, p["trunk"][1], 0.08),
                              (27, 1, p["trunk"][2], -0.03)):
        for y in range(3, 27):
            off = round((y - 26) * lean)
            for x in range(tx + off, tx + off + wd + (1 if y > 23 else 0)):
                if 0 <= x < W:
                    front[y][x] = col
            if wd > 1 and 0 <= tx + off + wd < W and h(tx, y, 12) < 0.4 and y > 12:
                front[y][tx + off + wd] = p["trunk"][2]  # the lit edge of the bark, towards the light
    for x0, y0, x1, y1, c in ((6, 13, 11, 8, 0), (15, 15, 20, 9, 0), (23, 16, 27, 12, 1)):
        for k in range(9):
            u = k / 8
            front[round(y0 + (y1 - y0) * u)][round(x0 + (x1 - x0) * u)] = p["trunk"][c]

    # the ground: a path going away to where the stag stands, grass both sides, blades against the mist
    path_top = 25

    def path_edges(y: int) -> tuple[float, float]:
        t = (y - path_top) / (H - 1 - path_top)
        return 58 - 26 * t ** 1.2, 70 + 4 * t

    def gtop(x: int) -> float:
        if x < 56:
            g = 25 - 5.5 * ((56 - x) / 56) ** 0.8
        elif x > 72:
            g = 25 - 2.4 * ((x - 72) / 24) ** 0.9
        else:
            g = 25.5
        return g - 2.0 * fbm(x * 0.45, 0, 13) ** 1.5 * (0 if 55 <= x <= 73 else 1)

    tops = [gtop(x) for x in range(W)]
    blades = []
    for x in range(W):
        spike = 0
        if not 54 <= x <= 74 and h(x, 0, 16) < 0.3:
            spike = 1 + int(h(x, 1, 16) * 3)
            blades.append((x, int(tops[x]) - spike))
        for y in range(max(0, int(tops[x]) - spike), H):
            if y >= path_top:
                a, b = path_edges(y)
                if a <= x <= b:
                    t = (y - path_top) / (H - 1 - path_top)
                    mid = max(0.0, 1 - abs(x - (a + b) / 2) / ((b - a) / 2 + 0.1))
                    v = 1.0 - 0.85 * t ** 0.75 + 0.15 * mid * (1 - t)
                    front[y][x] = ramp(p["path"], v + 0.16 * (h(x, y, 14) - 0.5), x, y)
                    continue
            if y < tops[x]:
                front[y][x] = p["grass"][1]
                continue
            t = (y - tops[x]) / (H - tops[x])
            lightness = math.exp(-(((x - glow[0]) / 24) ** 2))
            v = 0.25 + 0.6 * lightness * max(0.0, 1 - t * 2.5) - 0.2 * t + 0.28 * (fbm(x * 0.3, y * 0.5, 15) - 0.5)
            front[y][x] = ramp(p["grass"], v, x, y)

    # rays from the sun behind the trees, upper right, fanning down to the left
    src = (88.0, -8.0)
    rays = [(math.radians(a), wd, ph) for a, wd, ph in
            ((112, 2.2, 0.0), (121, 1.6, 0.35), (129, 2.6, 0.6), (138, 1.8, 0.15), (147, 2.4, 0.8), (157, 1.6, 0.5))]
    lit: list[tuple[int, int, float, list[tuple[int, float]]]] = []
    for y in range(H):
        for x in range(W):
            if front[y][x] is not None:
                continue
            ang = math.atan2(y - src[1], x - src[0])
            r = math.hypot(x - src[0], y - src[1])
            hits = []
            for i, (a, wd, _) in enumerate(rays):
                w = max(0.0, 1 - abs(ang - a) * r / wd / 1.1)
                if w > 0:
                    hits.append((i, w ** 0.7 * max(0.0, 1 - r / 100) * min(1.0, (r - 8) / 10)))
            fan = math.radians(104) < ang < math.radians(165) and r > 12
            if hits or fan:
                lit.append((x, y, base[y][x] - (p["raygap"] * min(1.0, (r - 12) / 12) if fan else 0.0), hits))

    def extra(f: int, put) -> None:
        f %= FRAMES
        amp = [0.55 + 0.45 * math.sin(TAU * (f / FRAMES + ph)) for _, _, ph in rays]
        for x, y, v, hits in lit:
            put(x, y, ramp(mist, v + p["rays"] * sum(w * amp[i] for i, w in hits), x, y), True)
        # motes drifting in the light, on closed loops
        for i in range(9):
            cx, cy = 56 + h(i, 0, 21) * 26, 9 + h(i, 1, 21) * 12
            a = TAU * (f / FRAMES + h(i, 2, 21))
            x, y = cx + 3.5 * math.sin(a), cy + 1.5 * math.sin(2 * a)
            if (f // 6 + i * 5) % 8:
                put(round(x), round(y), p["mote"], True)
        # the stag: in profile, turning its head towards the viewer once a loop, an ear flick before it
        pose = 1 if 120 <= f < 156 else 0
        sx, sy = 58, 11
        rows = STAG[pose]
        for j, row in enumerate(rows):
            for i, ch in enumerate(row):
                if ch == "." or (ch == "=" and 60 <= f < 66):
                    continue
                y, x = sy + j, sx + i
                up = j == 0 or rows[j - 1][i] == "." or i >= len(rows[j - 1])
                right = i + 1 >= len(row) or row[i + 1] == "."
                rim = up and j == 8 and 7 < i < 13
                put(x, y, p["stagrim"] if rim else p["stag"], False)
        if 60 <= f < 66:
            put(sx + 7, sy + 4, p["stag"], False)
        if 84 <= f < 90:  # the tail flicks
            put(sx + 15, sy + 8, p["stag"], False)
        # golden leaves falling from the canopy, swaying
        for i in range(6):
            period = 96 if i % 2 else 192
            t = ((f + h(i, 0, 23) * period) % period) / period
            x = 8 + h(i, 1, 23) * 56 + 6 * t + 1.5 * math.sin(TAU * (2 * t + h(i, 2, 23)))
            y = bottom(x) - 1 + t * (28 - bottom(x))
            put(round(x), round(y), p["leaf"][2 + (i % 2)], False)
        # grass tips catching the light
        for k, (x, y) in enumerate(blades):
            if (f // 8 + k) % 6 == 0:
                put(x, y, p["leaf"][1], False)

    return {"back": back, "front": front, "clouds": None, "shade": None, "extra": extra}


DEER = {
    "Golden": dict(
        mist=["#1A140A", "#2A200E", "#3E3014", "#56421C", "#715626", "#8E6C30", "#AC863E", "#C8A050", "#DEB866",
              "#EECD82", "#F8E0A4", "#FFF0CC"],
        canopy=["#141006", "#221A0A"], leaf=["#5A4410", "#A8781C", "#E0AC34", "#FFD668"],
        trunk=["#100C06", "#2A2010", "#4A3A1C"],
        grass=["#100E06", "#1A180A", "#262410", "#3A3618", "#55502A", "#7A6E3C"],
        path=["#120E08", "#20180E", "#302618", "#463824", "#5E4A2E", "#7A623C", "#98804E"],
        stag="#120D08", stagrim="#6A5028", mote="#FFF4D0", rays=0.4, raygap=0.07),
}

SCENES = [("Desert", desert, DESERT), ("Deer in mist", deer, DEER)]
