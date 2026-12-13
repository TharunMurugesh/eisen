"""Exact 2D geometry of a part: closed contours made of lines and arcs.

A contour is either a circle or a polygon whose vertices carry a bulge, exactly like a DXF
LWPOLYLINE: the bulge of vertex i describes the segment from vertex i to vertex i+1
(0 = straight, tan(sweep/4) for an arc, positive = counter-clockwise).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

import numpy as np
import shapely

from .schema import (
    ArcSeg,
    CircleCut,
    Part,
    ProfileCut,
    ProfileOutline,
    RectCut,
    RectOutline,
    SlotCut,
    View,
    expand_cutouts,
)
from .units import mm_per_unit

QUARTER_BULGE = math.tan(math.pi / 8)  # 90 degree arc


class GeometryError(ValueError):
    def __init__(self, owner: str, message: str):
        super().__init__(f"{owner}: {message}")
        self.owner = owner
        self.message = message


@dataclass
class Contour:
    owner: str  # "outline" or the cutout id
    kind: str  # "poly" or "circle"
    verts: list[tuple[float, float, float]] = field(default_factory=list)
    cx: float = 0.0
    cy: float = 0.0
    r: float = 0.0

    # ---- measures -------------------------------------------------------------------
    def signed_area(self) -> float:
        if self.kind == "circle":
            return math.pi * self.r * self.r
        area = 0.0
        n = len(self.verts)
        for i in range(n):
            x0, y0, b = self.verts[i]
            x1, y1, _ = self.verts[(i + 1) % n]
            area += (x0 * y1 - x1 * y0) / 2.0
            if b:
                theta = 4.0 * math.atan(b)
                r = _bulge_radius(x0, y0, x1, y1, b)
                area += r * r / 2.0 * (theta - math.sin(theta))
        return area

    def area(self) -> float:
        return abs(self.signed_area())

    def bbox(self) -> tuple[float, float, float, float]:
        pts = self.sample(step=None)
        return float(pts[:, 0].min()), float(pts[:, 1].min()), float(pts[:, 0].max()), float(pts[:, 1].max())

    def perimeter(self) -> float:
        if self.kind == "circle":
            return 2 * math.pi * self.r
        total = 0.0
        n = len(self.verts)
        for i in range(n):
            x0, y0, b = self.verts[i]
            x1, y1, _ = self.verts[(i + 1) % n]
            chord = math.hypot(x1 - x0, y1 - y0)
            if b:
                theta = 4.0 * math.atan(b)
                total += abs(theta) * _bulge_radius(x0, y0, x1, y1, b)
            else:
                total += chord
        return total

    # ---- sampling -------------------------------------------------------------------
    def sample(self, step: float | None = 0.5, max_points: int = 20000) -> np.ndarray:
        """Points along the contour, every `step` units (vertices and arc extremes included).

        With step=None, arcs are sampled at 1 degree, which is exact enough for bounding boxes.
        """
        if self.kind == "circle":
            n = 360 if step is None else max(16, min(max_points, int(math.ceil(2 * math.pi * self.r / step))))
            t = np.linspace(0.0, 2 * math.pi, n, endpoint=False)
            return np.column_stack([self.cx + self.r * np.cos(t), self.cy + self.r * np.sin(t)])
        out = []
        n = len(self.verts)
        if step is not None:
            # widen the step rather than thin the points afterwards, so every vertex and arc end is kept
            step = max(step, self.perimeter() / max(1, max_points - 2 * n))
        for i in range(n):
            x0, y0, b = self.verts[i]
            x1, y1, _ = self.verts[(i + 1) % n]
            if not b:
                length = math.hypot(x1 - x0, y1 - y0)
                k = 1 if step is None else max(1, int(math.ceil(length / step)))
                t = np.arange(k) / k
                out.append(np.column_stack([x0 + (x1 - x0) * t, y0 + (y1 - y0) * t]))
            else:
                cx, cy, r, a0, sweep = bulge_arc(x0, y0, x1, y1, b)
                k = max(2, int(math.ceil(abs(math.degrees(sweep))))) if step is None else max(2, int(math.ceil(abs(sweep) * r / step)))
                t = a0 + sweep * np.arange(k) / k
                out.append(np.column_stack([cx + r * np.cos(t), cy + r * np.sin(t)]))
        return np.vstack(out)

    def to_polygon(self, step: float) -> shapely.Polygon:
        return shapely.Polygon(self.sample(step))

    def transformed(self, fn) -> "Contour":
        """Apply a similarity transform fn(points)->points (rotation, uniform scale, shift)."""
        if self.kind == "circle":
            c = fn(np.array([[self.cx, self.cy]]))[0]
            e = fn(np.array([[self.cx + self.r, self.cy]]))[0]
            return Contour(self.owner, "circle", cx=float(c[0]), cy=float(c[1]), r=float(math.hypot(*(e - c))))
        pts = fn(np.array([[v[0], v[1]] for v in self.verts]))
        return Contour(self.owner, "poly", [(float(p[0]), float(p[1]), v[2]) for p, v in zip(pts, self.verts)])


def _bulge_radius(x0, y0, x1, y1, b) -> float:
    chord = math.hypot(x1 - x0, y1 - y0)
    return chord * (1 + b * b) / (4 * abs(b))


def bulge_arc(x0, y0, x1, y1, b):
    """Centre, radius, start angle and signed sweep (radians) of a bulge segment."""
    theta = 4.0 * math.atan(b)
    r = _bulge_radius(x0, y0, x1, y1, b)
    chord = math.hypot(x1 - x0, y1 - y0)
    ux, uy = (x1 - x0) / chord, (y1 - y0) / chord
    nx, ny = -uy, ux  # left normal of the chord
    # Distance from the chord midpoint to the centre; negative for arcs longer than a semicircle.
    h = r * math.cos(abs(theta) / 2)
    s = 1.0 if b > 0 else -1.0  # counter-clockwise arcs have their centre on the left
    cx = (x0 + x1) / 2 + s * h * nx
    cy = (y0 + y1) / 2 + s * h * ny
    a0 = math.atan2(y0 - cy, x0 - cx)
    return cx, cy, r, a0, theta


def reverse(verts: list[tuple[float, float, float]]) -> list[tuple[float, float, float]]:
    """Same contour traversed the other way (bulges move to the other end and change sign)."""
    n = len(verts)
    return [(verts[i][0], verts[i][1], -verts[(i - 1) % n][2]) for i in range(n - 1, -1, -1)]


# ---- feature → contour ------------------------------------------------------------------

def _rotate_shift(verts, cx, cy, angle_deg):
    a = math.radians(angle_deg)
    ca, sa = math.cos(a), math.sin(a)
    return [(cx + x * ca - y * sa, cy + x * sa + y * ca, b) for x, y, b in verts]


def rect_verts(cx, cy, w, h, r=0.0, angle=0.0):
    hw, hh = w / 2, h / 2
    if r <= 0:
        v = [(-hw, -hh, 0.0), (hw, -hh, 0.0), (hw, hh, 0.0), (-hw, hh, 0.0)]
    else:
        B = QUARTER_BULGE
        v = [
            (-hw + r, -hh, 0.0), (hw - r, -hh, B),
            (hw, -hh + r, 0.0), (hw, hh - r, B),
            (hw - r, hh, 0.0), (-hw + r, hh, B),
            (-hw, hh - r, 0.0), (-hw, -hh + r, B),
        ]
        # drop zero-length straights (r == w/2 or h/2)
        v = _drop_duplicates(v)
    return _rotate_shift(v, cx, cy, angle)


def _drop_duplicates(v):
    out = []
    n = len(v)
    for i in range(n):
        x0, y0, b0 = v[i]
        x1, y1, _ = v[(i + 1) % n]
        if math.hypot(x1 - x0, y1 - y0) < 1e-12 and b0 == 0:
            continue
        out.append(v[i])
    return out


def slot_center_distance(cut: SlotCut) -> float:
    return cut.length if cut.length_type == "center_to_center" else cut.length - cut.width


def slot_verts(cut: SlotCut):
    c = slot_center_distance(cut)
    hw = cut.width / 2
    v = [(-c / 2, -hw, 0.0), (c / 2, -hw, 1.0), (c / 2, hw, 0.0), (-c / 2, hw, 1.0)]
    return _rotate_shift(v, cut.x, cut.y, cut.angle)


def profile_verts(owner: str, start, segments, tol: float = 1e-6):
    verts = []
    cur = (float(start[0]), float(start[1]))
    for i, seg in enumerate(segments):
        to = (float(seg.to[0]), float(seg.to[1]))
        if math.hypot(to[0] - cur[0], to[1] - cur[1]) < 1e-12:
            raise GeometryError(owner, f"segment {i + 1} has zero length")
        if isinstance(seg, ArcSeg):
            cx, cy = seg.center
            r0 = math.hypot(cur[0] - cx, cur[1] - cy)
            r1 = math.hypot(to[0] - cx, to[1] - cy)
            if abs(r0 - r1) > max(tol, 1e-6 * r0):
                raise GeometryError(owner, f"arc segment {i + 1}: start and end are not the same distance from the centre ({r0:.6g} vs {r1:.6g})")
            a0 = math.atan2(cur[1] - cy, cur[0] - cx)
            a1 = math.atan2(to[1] - cy, to[0] - cx)
            if seg.direction == "ccw":
                sweep = (a1 - a0) % (2 * math.pi)
            else:
                sweep = -((a0 - a1) % (2 * math.pi))
            b = math.tan(sweep / 4)
        else:
            b = 0.0
        verts.append((cur[0], cur[1], b))
        cur = to
    if math.hypot(cur[0] - start[0], cur[1] - start[1]) > tol:
        raise GeometryError(owner, f"the last segment ends at {cur}, not at the start {tuple(start)}: the profile is not closed")
    return verts


def outline_contour(part: Part) -> Contour:
    o = part.outline
    if isinstance(o, RectOutline):
        if o.corner_radius > min(o.width, o.height) / 2 + 1e-12:
            raise GeometryError("outline", "corner radius is larger than half the width or height")
        return Contour("outline", "poly", rect_verts(o.width / 2, o.height / 2, o.width, o.height, o.corner_radius))
    assert isinstance(o, ProfileOutline)
    return Contour("outline", "poly", profile_verts("outline", o.start, o.segments))


def cutout_contour(cut) -> Contour:
    if isinstance(cut, CircleCut):
        return Contour(cut.id, "circle", cx=cut.x, cy=cut.y, r=cut.d / 2)
    if isinstance(cut, SlotCut):
        c = slot_center_distance(cut)
        if c < -1e-12:
            raise GeometryError(cut.id, f"overall length {cut.length} is less than the width {cut.width}")
        if c < 1e-12:
            return Contour(cut.id, "circle", cx=cut.x, cy=cut.y, r=cut.width / 2)
        return Contour(cut.id, "poly", slot_verts(cut))
    if isinstance(cut, RectCut):
        if cut.corner_radius > min(cut.width, cut.height) / 2 + 1e-12:
            raise GeometryError(cut.id, "corner radius is larger than half the width or height")
        return Contour(cut.id, "poly", rect_verts(cut.x, cut.y, cut.width, cut.height, cut.corner_radius, cut.angle))
    assert isinstance(cut, ProfileCut)
    return Contour(cut.id, "poly", profile_verts(cut.id, cut.start, cut.segments))


def part_contours(part: Part) -> tuple[Contour, list[Contour], list[GeometryError]]:
    """Outline and cutout contours. Features that can't be built are returned as errors."""
    errors: list[GeometryError] = []
    try:
        outline = outline_contour(part)
    except GeometryError as e:
        errors.append(e)
        outline = None
    cuts = []
    for c in expand_cutouts(part):
        try:
            cuts.append(cutout_contour(c))
        except GeometryError as e:
            errors.append(e)
    return outline, cuts, errors


# ---- placement on the sheet -------------------------------------------------------------

def to_sheet_fn(view: View):
    a = math.radians(view.rotation)
    ca, sa, k = math.cos(a), math.sin(a), view.scale
    ox, oy = view.origin

    def fn(pts: np.ndarray) -> np.ndarray:
        x, y = pts[:, 0], pts[:, 1]
        return np.column_stack([ox + k * (x * ca - y * sa), oy + k * (x * sa + y * ca)])

    return fn


def from_sheet_fn(view: View):
    a = math.radians(view.rotation)
    ca, sa, k = math.cos(a), math.sin(a), view.scale
    ox, oy = view.origin

    def fn(pts: np.ndarray) -> np.ndarray:
        x, y = (pts[:, 0] - ox) / k, (pts[:, 1] - oy) / k
        return np.column_stack([x * ca + y * sa, -x * sa + y * ca])

    return fn


# ---- mass ---------------------------------------------------------------------------------

# Material classes, matched against the material as printed. Order matters: the national steel
# standards come first, so "IS 2062" or "SS400" is never read as an aluminium alloy number or as
# stainless. A material that matches nothing is unknown: it is reported as such, never replaced by a
# class that looks close. Non-metals have no single density (rubber compounds range from about 0.9 to
# 1.6 g/cm³), so they are recognised but their mass is not checked.
_MATERIALS = [  # (pattern, density g/cm³ or None, class)
    # structural and sheet steels by standard: IS 2062 (E250...), EN 10025, ASTM, JIS, DIN, GOST
    (r"\bIS\s*[:\-]?\s*(2062|1079|513|10748|11513)\b|\bE\s?(250|275|300|350|410|450)\b|\bFe\s?(360|410|430|490|510)\b"
     r"|\bS\s?(185|235|275|355|420|460|690)\w*|\bSS\s?(330|400|490|540)\b|\bSPH?C\w*|\bSAPH\d+"
     r"|\bA\s?(36|283|285|516|572|1008|1011)\b|\bST\s?-?\s?(12|13|14|33|37|44|52)\b|\bDC0\d|\bDD1\d|\bDX5\d|\b1\.0\d\d\d"
     r"|\bC(R|H)CA\b|\bHRP?O?\b|\bCRS\b|\bHRS\b|\bM\.?\s?S\.?(?=\s|$|\b(plate|sheet))|\bmild steel|\bG\.?I\.?\b|galv"
     r"|\b10[1-4]\d\b", 7.85, "steel"),
    (r"\b1\.4[0-9]{3}\b|stainless|inox|\bv[24]a\b|\bSS\s?-?\s?(30[1-9]|31[0-9]|321|347|409|410|430)L?\b|\bAISI\b"
     r"|\b30[1-9]L?\b|\b31[0-9]L?\b|\bSUS\s?\d+|\bSS\b", 7.95, "stainless steel"),
    (r"alumin|\bAl\s?(Mg|Si|Zn|Cu|Mn)\w*|\bAl\s?99|\bEN\s?AW\b|\bAW-|\bAA\s?\d{4}\b"
     r"|\b(1050|1060|1100|1200|2014|2017|2024|3003|3103|3105|5005|5052|5083|5086|5182|5754|6005|6060|6061|6063|6082|7020|7075)(A|-[THO]\d*)?\b",
     2.70, "aluminium"),
    (r"cuzn|brass|messing|\bMS\s?\d\d\b|\bC2[67]\d{3}\b", 8.50, "brass"),
    (r"\bcu\b|copper|kupfer|Cu-ETP|\bCW00\d|\bC1[01]\d{3}\b", 8.96, "copper"),
    (r"titan|\bTi\s?6\s?Al|\bGr(ade)?\.?\s?[25]\b", 4.51, "titanium"),
    (r"steel|stahl|\bacier\b", 7.85, "steel"),
    (r"rubber|neoprene|\bEPDM\b|\bNBR\b|nitrile|viton|\bFKM\b|silicone|\bCR\b", None, "rubber"),
    (r"\bPTFE\b|teflon|\bnylon\b|\bPA\s?6|\bPOM\b|delrin|\bUHMW|\bHDPE\b|\bPVC\b|polycarbonate|\bPC\b|acrylic|\bPMMA\b"
     r"|\bfib(re|er)\b|\bcork\b|\bfelt\b|gasket", None, "non-metal"),
]


def density_for(material: str | None) -> tuple[float | None, str] | None:
    """(density in g/cm³, material class) for a printed material; density is None for non-metals.
    None if the material is not recognised: unknown, never a guess."""
    if not material:
        return None
    for rx, rho, label in _MATERIALS:
        if re.search(rx, material, re.I):
            return rho, label
    return None


def net_area(outline: Contour, cuts: list[Contour]) -> float:
    return outline.area() - sum(c.area() for c in cuts)


def mass_kg(part: Part, outline: Contour, cuts: list[Contour]) -> tuple[float, float, str] | None:
    """Mass from geometry, thickness and the material's density: (kg, density, material class)."""
    d = density_for(part.part.material)
    if d is None or d[0] is None or part.part.thickness is None:
        return None
    rho, label = d
    u = mm_per_unit(part.units)
    volume_mm3 = net_area(outline, cuts) * u * u * part.part.thickness * u
    return volume_mm3 * rho / 1e6, rho, label
