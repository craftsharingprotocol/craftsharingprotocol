#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy>=2.5.4", "scipy>=1.18.1"]
# ///
"""Build CSP logo SVGs and export PNGs with rsvg-convert.

The letter is one continuous centerline made of straight lines and circular
arcs, drawn as a round-capped stroke.

Writes to docs/logos/ and exports the website favicon. The protocol banner
exports as separate PNGs for light and dark backgrounds. Standalone protocol
mark PNGs and the favicon have 10% padding on each side.
Craft, Store, and Report marks also export as black-on-white PNGs.

--outlined DIR exports filled-outline SVGs for print and cutting tools.
"""

import argparse
import math
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree  # noqa: S405

import numpy as np  # pyrefly: ignore [missing-import]
from scipy.optimize import linprog, minimize  # pyrefly: ignore [missing-import]

# Letter geometry, in the 2000 px frame of the original trace.
# Turns are in degrees, positive is clockwise on screen.
CENTER = np.array([1150.0, 959.0])  # symmetry point of the S, placed near (50, 50)
STROKE = 118.0
R = 170.8  # shared turn radius of the S and the P
MID_HEADING = -8.93  # heading of the S middle stroke at CENTER
BASELINE = -29.3  # heading of the connectors, the letters' baseline

S_MIDDLE = [("L", 41.70)]  # half of the S middle stroke, mirrored on both sides
S_BOWL = [("A", R, 159.90)]
P_HALF = [("L", 392.30), ("A", R, 160.72), ("A", R, -73.99), ("L", 186.41)]

# The c, drawn after the lower S bowl. Its straight top is appended with the
# length that makes the c to S gap equal the S to P gap along the baseline.
C_SIDE = [("L", 408.8), ("A", 250.0, 90.0), ("L", 167.6), ("A", 250.0, 90.0)]

ROOT = Path(__file__).resolve().parent.parent
LOGOS = ROOT / "docs" / "logos"
GRADIENT_ICON = Path("implementation/csp-implementation-icon")
BLACK_WHITE_ICON = Path("implementation/csp-implementation-icon-black")
SVG_ONLY_BANNERS = {
    Path("implementation/csp-agent-kit-banner"),
    Path("implementation/csp-store-backends-banner"),
}
PROTOCOL_MARK = Path("protocol/craft-sharing-protocol")
PROTOCOL_BANNER = Path("protocol/craft-sharing-protocol-banner")
CONCEPT_LOGOS = Path("concepts")
SVG_NAMESPACE = "http://www.w3.org/2000/svg"
PROTOCOL_BLACK = "#000"
PROTOCOL_WHITE = "#fff"
PNG_WIDTH = 1280
PROTOCOL_MARK_SCALE = 0.8
THEME_EXPORTS = {
    PROTOCOL_BANNER: (
        ("light", PROTOCOL_BLACK, PROTOCOL_WHITE),
        ("dark", PROTOCOL_WHITE, PROTOCOL_BLACK),
    ),
}

HEX_RADIUS = 40 / math.cos(math.pi / 6)
HEX_VERTICES = np.array(
    [(50 + HEX_RADIUS * math.cos(i * math.pi / 3), 50 - HEX_RADIUS * math.sin(i * math.pi / 3)) for i in range(6)]
)
CRAFT_CORNER_RADIUS = 18.0
EDGE_GAP = 4.2  # minimum gap between the letter and each hexagon edge
GRADIENT = ("#7c3aed", "#0ea5e9")
LETTER_PAD = 1.0


def heading_vec(h):
    return np.array([math.cos(h), math.sin(h)])


def right_of(h):
    return np.array([-math.sin(h), math.cos(h)])


def rotate(v, a):
    c, s = math.cos(a), math.sin(a)
    return np.array([c * v[0] - s * v[1], s * v[0] + c * v[1]])


@dataclass
class Seg:
    """A line (r == 0) or a circular arc, starting at p0 with heading h0."""

    p0: np.ndarray
    h0: float
    length: float = 0.0
    r: float = 0.0
    turn: float = 0.0  # radians, positive is clockwise on screen

    @property
    def is_arc(self):
        return self.r > 0

    def center(self):
        return self.p0 + self.r * math.copysign(1, self.turn) * right_of(self.h0)

    def end(self):
        if not self.is_arc:
            return self.p0 + self.length * heading_vec(self.h0), self.h0
        c = self.center()
        return c + rotate(self.p0 - c, self.turn), self.h0 + self.turn

    def reversed(self):
        p1, h1 = self.end()
        return Seg(p1, h1 + math.pi, self.length, self.r, -self.turn)

    def offset(self, d):
        """The parallel curve at distance d, positive to the right."""
        p0 = self.p0 + d * right_of(self.h0)
        if not self.is_arc:
            return Seg(p0, self.h0, self.length)
        return Seg(p0, self.h0, r=self.r - d * math.copysign(1, self.turn), turn=self.turn)

    def split(self):
        """SVG arcs of 180 degrees are ambiguous, so long arcs are halved."""
        if not self.is_arc or abs(self.turn) < math.radians(179):
            return [self]
        a = Seg(self.p0, self.h0, r=self.r, turn=self.turn / 2)
        p, h = a.end()
        return [a, Seg(p, h, r=self.r, turn=self.turn / 2)]


def walk(start, heading, ops):
    segs, p, h = [], np.array(start, float), heading
    for op in ops:
        s = Seg(p, h, length=op[1]) if op[0] == "L" else Seg(p, h, r=op[1], turn=math.radians(op[2]))
        segs.append(s)
        p, h = s.end()
    return segs


def reverse(segs):
    return [s.reversed() for s in reversed(segs)]


def merge_lines(segs):
    out = []
    for s in segs:
        prev = out[-1] if out else None
        if prev and not prev.is_arc and not s.is_arc and abs(math.remainder(prev.h0 - s.h0, 2 * math.pi)) < 1e-9:
            out[-1] = Seg(prev.p0, prev.h0, prev.length + s.length)
        else:
            out.append(s)
    return out


def min_along(segs, n):
    """Exact minimum of n . p over the centerline."""
    best = math.inf
    for s in segs:
        p1, _ = s.end()
        best = min(best, n @ s.p0, n @ p1)
        if s.is_arc:
            c = s.center()
            phi0 = math.atan2(*(s.p0 - c)[::-1])
            psi = math.atan2(-n[1], -n[0])
            span = (psi - phi0) % (2 * math.pi) if s.turn > 0 else (phi0 - psi) % (2 * math.pi)
            if span <= abs(s.turn):
                best = min(best, n @ c - s.r)
    return best


def build_centerline(c_ops):
    """The whole letter as one path: P tail, P, S, c."""
    hw = STROKE / 2
    u = heading_vec(math.radians(BASELINE))
    mid = math.radians(MID_HEADING)
    p_half = walk(CENTER, mid + math.pi, S_MIDDLE + S_BOWL + P_HALF)
    c_start = walk(CENTER, mid, S_MIDDLE + S_BOWL + c_ops)

    # Gaps measured along the baseline, between lines perpendicular to it.
    s_upper, s_lower, p_tail = p_half[:2], c_start[:2], p_half[-1:]
    sp_gap = (min_along(p_tail, u) - hw) - (-min_along(s_lower, -u) + hw)
    s_left = min_along(s_upper, u) - hw
    tip, h = c_start[-1].end()
    top = (s_left - hw - sp_gap - u @ tip) / (u @ heading_vec(h))
    c_half = c_start + [Seg(tip, h, top)]
    return merge_lines(reverse(p_half) + c_half), top, sp_gap


def place(segs):
    """Largest scale whose letter keeps EDGE_GAP to every hexagon edge."""
    hw = STROKE / 2
    v, w = HEX_VERTICES, np.roll(HEX_VERTICES, -1, axis=0)
    d = w - v
    normals = np.stack([d[:, 1], -d[:, 0]], axis=1)
    normals /= np.linalg.norm(normals, axis=1, keepdims=True)
    reach = np.array([min_along(segs, n) - hw - n @ CENTER for n in normals])
    base = np.einsum("ij,ij->i", normals, 50 - v)

    def gaps(k, t):
        return k * reach + base + normals @ t

    lp = linprog(
        [-1, 0, 0],
        A_ub=-np.column_stack([reach, normals]),
        b_ub=base - EDGE_GAP,
        bounds=[(0, None), (None, None), (None, None)],
    )
    k, t0 = lp.x[0], lp.x[1:]
    balance = minimize(
        lambda t: np.sum((gaps(k, t)[:3] - gaps(k, t)[3:]) ** 2),
        t0,
        constraints=[{"type": "ineq", "fun": lambda t: gaps(k, t) - EDGE_GAP + 1e-9}],
        method="SLSQP",
    )
    t = balance.x if balance.success else t0
    return k, t, gaps(k, t)


def num(x):
    s = f"{x:.2f}".rstrip("0").rstrip(".")
    return "0" if s == "-0" else s


def rounded_polygon_path(vertices, corner_radius):
    """Round each corner of a convex polygon ordered counterclockwise on screen."""
    parts = []
    for i, vertex in enumerate(vertices):
        neighbors = vertices[[(i - 1) % len(vertices), (i + 1) % len(vertices)]]
        directions = neighbors - vertex
        directions /= np.linalg.norm(directions, axis=1, keepdims=True)
        angle = math.acos(np.dot(*directions))
        trim = corner_radius / math.tan(angle / 2)
        start, end = vertex + trim * directions
        parts.append(f"{'M' if i == 0 else 'L'}{start[0]:.8f} {start[1]:.8f}")
        parts.append(f"A{corner_radius:g} {corner_radius:g} 0 0 0 {end[0]:.8f} {end[1]:.8f}")
    return "".join(parts) + "Z"


class Drawing:
    def __init__(self, k, t):
        self.k, self.t = k, t

    def pt(self, p):
        q = self.k * (p - CENTER) + 50 + self.t
        return f"{num(q[0])} {num(q[1])}"

    def path(self, segs, close=False):
        parts = [f"M{self.pt(segs[0].p0)}"]
        for s in (piece for seg in segs for piece in seg.split()):
            p1, _ = s.end()
            if s.is_arc:
                r = num(self.k * s.r)
                parts.append(f"A{r} {r} 0 0 {1 if s.turn > 0 else 0} {self.pt(p1)}")
            else:
                parts.append(f"L{self.pt(p1)}")
        return "".join(parts) + ("Z" if close else "")


def outline(segs):
    hw = STROKE / 2
    end, h_end = segs[-1].end()
    right = [s.offset(hw) for s in segs]
    left = reverse([s.offset(-hw) for s in segs])
    end_cap = Seg(end + hw * right_of(h_end), h_end, r=hw, turn=-math.pi)
    start_cap = Seg(segs[0].p0 - hw * right_of(segs[0].h0), segs[0].h0 + math.pi, r=hw, turn=-math.pi)
    return right + [end_cap] + left + [start_cap]


def svg(view_box, body, defs="", title="CSP"):
    defs = f"<defs>{defs}</defs>" if defs else ""
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{view_box}" role="img">'
        f"<title>{title}</title>{defs}{body}</svg>\n"
    )


def protocol_banner(mark, lo, hi):
    ElementTree.register_namespace("", SVG_NAMESPACE)
    ns = f"{{{SVG_NAMESPACE}}}"
    logo = ElementTree.parse(LOGOS / PROTOCOL_BANNER.with_suffix(".svg")).getroot()  # noqa: S314
    icon, wordmark = logo.findall(f"{ns}g")
    if any(group.get("class") != "wordmark" for group in (icon, wordmark)):
        raise ValueError("Expected the logo icon followed by the wordmark")

    style = logo.find(f"{ns}style")
    if style is None:
        raise ValueError("Expected theme styles in the wordmark")

    # Center the mark and wordmark in the banner.
    scale = 106.29 / (hi[1] - lo[1] - 2 * LETTER_PAD)
    mark_width = (hi[0] - lo[0] - 2 * LETTER_PAD) * scale
    text_scale = 0.754026
    text_width = 1076.72 * text_scale
    gap = 33
    left = (1280 - mark_width - gap - text_width) / 2
    mark_x = left - (lo[0] + LETTER_PAD) * scale
    mark_y = 126 - (lo[1] + hi[1]) * scale / 2
    icon.clear()
    icon.set("class", "wordmark")
    icon.set("transform", f"translate({num(mark_x)} {num(mark_y)}) scale({scale:.5f})")
    icon.append(ElementTree.fromstring(mark))  # noqa: S314
    wordmark.set("transform", f"translate({num(left + mark_width + gap)} 153.59) scale({text_scale})")
    style.text = f"""
    .wordmark {{ color: {PROTOCOL_BLACK}; fill: currentColor; }}
    @media (prefers-color-scheme: dark) {{ .wordmark {{ color: {PROTOCOL_WHITE}; }} }}
  """
    logo.attrib.update({"width": "1280", "height": "252", "viewBox": "0 0 1280 252", "role": "img"})
    ElementTree.indent(logo, space="  ")
    return ElementTree.tostring(logo, encoding="unicode") + "\n"


def concept_logos():
    theme = "<style>@media (prefers-color-scheme: dark) { svg:root { color: #fff; } }</style>"
    hexagon = rounded_polygon_path(HEX_VERTICES, CRAFT_CORNER_RADIUS)
    hex_extent = np.array([HEX_RADIUS - CRAFT_CORNER_RADIUS * (2 / math.sqrt(3) - 1), 40])
    store_offsets = ((-22, 0), (22, -25), (22, 25))
    tile_scale = 0.55
    store_extent = np.max(np.abs(store_offsets) + tile_scale * hex_extent)

    craft = f'<path d="{hexagon}"/>'
    store = "".join(
        f'<path d="{hexagon}" transform="translate({50 + x} {50 + y}) scale({tile_scale}) translate(-50 -50)"/>'
        for x, y in store_offsets
    )
    # The page's upper-left and lower-right arcs share centers with the Craft.
    left = HEX_VERTICES[2, 0] + CRAFT_CORNER_RADIUS / math.sqrt(3) - CRAFT_CORNER_RADIUS
    right = 100 - left
    diagonal_run = HEX_RADIUS / 2
    page = np.array(
        [
            (right, 50),
            (right - diagonal_run, 10),
            (left, 10),
            (left, 50),
            (left + diagonal_run, 90),
            (right, 90),
        ]
    )
    report = (
        f'<path fill-rule="evenodd" d="{rounded_polygon_path(page, CRAFT_CORNER_RADIUS)} '
        "M39 34 H58 A5 5 0 0 1 58 44 H39 A5 5 0 0 1 39 34 Z "
        'M39 51 H51 A5 5 0 0 1 51 61 H39 A5 5 0 0 1 39 51 Z"/>'
    )
    files = {}
    for name, title, mark, extent in (
        ("craft", "CSP Craft", craft, max(hex_extent)),
        ("store", "CSP Store", store, store_extent),
        ("report", "Craft Report", report, 40),
    ):
        half_canvas = math.ceil(1.25 * extent * 100) / 100
        edge, side = num(50 - half_canvas), num(2 * half_canvas)
        files[CONCEPT_LOGOS / f"csp-{name}-mark"] = svg(
            f"{edge} {edge} {side} {side}", theme + f'<g fill="currentColor">{mark}</g>', title=title
        )
    return files


def build():
    hexagon = rounded_polygon_path(HEX_VERTICES, CRAFT_CORNER_RADIUS)
    segs, top, sp_gap = build_centerline(C_SIDE)
    k, t, gaps = place(segs)
    draw = Drawing(k, t)
    hw = STROKE / 2

    a = math.radians(BASELINE)
    x1, y1 = 50 - 46 * math.cos(a), 50 - 46 * math.sin(a)
    gradient = (
        f'<linearGradient id="csp-logo-gradient" gradientUnits="userSpaceOnUse" '
        f'x1="{num(x1)}" y1="{num(y1)}" x2="{num(100 - x1)}" y2="{num(100 - y1)}">'
        f'<stop offset="0" stop-color="{GRADIENT[0]}"/>'
        f'<stop offset="1" stop-color="{GRADIENT[1]}"/></linearGradient>'
    )

    lo = [min_along(segs, n) - hw for n in (np.array([1.0, 0]), np.array([0, 1.0]))]
    hi = [-min_along(segs, -n) + hw for n in (np.array([1.0, 0]), np.array([0, 1.0]))]
    lo = k * (np.array(lo) - CENTER) + 50 + t - LETTER_PAD
    hi = k * (np.array(hi) - CENTER) + 50 + t + LETTER_PAD
    square = "0 0 100 100"

    line = draw.path(segs)
    shape = draw.path(outline(segs), close=True)
    stroke = f'fill="none" stroke-width="{num(k * STROKE)}" stroke-linecap="round" stroke-linejoin="round"'

    def stroked(color):
        return f'<path d="{line}" {stroke} stroke="{color}"/>'

    def filled(color):
        return f'<path d="{shape}" fill="{color}"/>'

    mark_width, mark_height = hi - lo
    side = max(mark_width, mark_height)
    mark_style = "<style>@media (prefers-color-scheme: dark) { svg { color: #fff; } }</style>"

    def protocol_mark(body, size=side):
        left, top = (lo + hi - size) / 2
        mark_box = f"{num(left)} {num(top)} {num(size)} {num(size)}"
        return svg(mark_box, mark_style + body, title="Craft Sharing Protocol")

    gradient_hexagon = f'<path d="{hexagon}" fill="url(#csp-logo-gradient)"/>'
    concepts = concept_logos()
    files = {
        "stroke": {
            **concepts,
            GRADIENT_ICON: svg(square, gradient_hexagon + stroked("#fff"), gradient),
            PROTOCOL_MARK: protocol_mark(stroked("currentColor")),
            BLACK_WHITE_ICON: svg(square, f'<path d="{hexagon}" fill="#000"/>' + stroked("#fff")),
            PROTOCOL_BANNER: protocol_banner(stroked("currentColor"), lo, hi),
        },
        "website": {
            Path("favicon"): protocol_mark(stroked("currentColor"), side / PROTOCOL_MARK_SCALE),
        },
        "outlined": {
            **concepts,
            GRADIENT_ICON: svg(square, gradient_hexagon + filled("#fff"), gradient),
            PROTOCOL_MARK: protocol_mark(filled("currentColor")),
            BLACK_WHITE_ICON: svg(square, f'<path d="{hexagon}" fill="#000"/>' + filled("#fff")),
            PROTOCOL_BANNER: protocol_banner(filled("currentColor"), lo, hi),
        },
    }
    print(
        f"scale {k:.6f}, shift {num(t[0])} {num(t[1])}, c top {top:.1f} px, "
        f"baseline gaps {sp_gap * k:.2f}, edge gaps {' '.join(num(g) for g in gaps)}"
    )
    return files


def write(group, folder, suffix=""):
    for name, text in group.items():
        path = folder / name.with_suffix(".svg") if not suffix else folder / f"{name.name}{suffix}.svg"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        print(f"  {path}: {len(text.encode())} B")


def write_png(renderer, source, path, *, stylesheet=None, background=None, padding=0):
    command = [renderer, "--width", str(PNG_WIDTH - 2 * padding), "--output", str(path)]
    if padding:
        size, offset = str(PNG_WIDTH), str(padding)
        command.extend(["--page-width", size, "--page-height", size, "--top", offset, "--left", offset])
    if stylesheet:
        command.extend(["--stylesheet", "/dev/stdin"])
    if background:
        command.extend(["--background-color", background])
    subprocess.run([*command, str(source)], input=stylesheet, text=True, check=True)  # noqa: S603
    print(f"  {path}: {path.stat().st_size} B")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--outlined", type=Path, metavar="DIR", help="also write filled-outline copies into DIR")
    args = parser.parse_args()
    renderer = shutil.which("rsvg-convert")
    if renderer is None:
        parser.error("rsvg-convert is required to export PNGs. Install librsvg.")
    files = build()
    write(files["stroke"], LOGOS)
    write(files["website"], ROOT / "website" / "static")

    for source in sorted(LOGOS.glob("*/*.svg")):
        logo = source.relative_to(LOGOS).with_suffix("")
        if logo in SVG_ONLY_BANNERS:
            continue
        if logo == PROTOCOL_MARK:
            padding = (PNG_WIDTH - round(PNG_WIDTH * PROTOCOL_MARK_SCALE)) // 2
            for ink, background in (
                ("black", "transparent"),
                ("white", "transparent"),
                ("black", "white"),
                ("white", "black"),
            ):
                stylesheet = f"svg {{ color: {ink} !important; }}"
                output = source.with_name(f"{source.stem}-{ink}-on-{background}.png")
                write_png(renderer, source, output, stylesheet=stylesheet, background=background, padding=padding)
        elif logo in (GRADIENT_ICON, BLACK_WHITE_ICON):
            # The implementation SVG already includes space around the badge.
            padding = PNG_WIDTH // 16
            if logo == GRADIENT_ICON:
                stem = f"{source.stem}-gradient"
                backgrounds = ("transparent", "white")
            else:
                stem = source.stem
                backgrounds = ("transparent",)
            for background in backgrounds:
                output = source.with_name(f"{stem}-on-{background}.png")
                write_png(renderer, source, output, background=background, padding=padding)
        elif exports := THEME_EXPORTS.get(logo):
            for theme, ink, background in exports:
                stylesheet = f".wordmark {{ color: {ink} !important; fill: {ink} !important; }}"
                output = source.with_name(f"{source.stem}-on-{theme}.png")
                write_png(renderer, source, output, stylesheet=stylesheet, background=background)
        elif logo.parent == CONCEPT_LOGOS:
            output = source.with_name(f"{source.stem}-black-on-white.png")
            write_png(renderer, source, output, stylesheet="svg { color: black !important; }", background="white")
        else:
            write_png(renderer, source, source.with_suffix(".png"))
    if args.outlined:
        write(files["outlined"], args.outlined, "-outlined")


if __name__ == "__main__":
    main()
