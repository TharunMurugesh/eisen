"""Nesting-ready DXF (AutoCAD 2000, ASCII), as specified in docs/01 FR-14.

Only closed LWPOLYLINEs (arcs as bulges) and CIRCLEs on the cut layers, $INSUNITS set,
outer contour counter-clockwise and inner contours clockwise by default. After writing,
the file is read back and checked independently of the writer.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path

import ezdxf

from .geometry import Contour, reverse
from .schema import Part

INSUNITS = {"mm": 4, "in": 1}
MEASUREMENT = {"mm": 1, "in": 0}


@dataclass
class Profile:
    """How one nesting package wants its DXF. Map layer names and colours per nester."""

    name: str = "default"
    dxfversion: str = "R2000"
    outer_layer: str = "CUT_OUTER"
    inner_layer: str = "CUT_INNER"
    etch_layer: str = "ETCH"
    outer_color: int = 7
    inner_color: int = 1
    etch_color: int = 3
    outer_ccw: bool = True
    inner_cw: bool = True
    circles_as_polylines: bool = False
    etch_part_id: bool = False
    extra: dict = field(default_factory=dict)


PROFILES = {
    "default": Profile(),
    "r12": Profile(name="r12", dxfversion="R12", circles_as_polylines=False),
    "circles-as-polylines": Profile(name="circles-as-polylines", circles_as_polylines=True),
}


def safe_filename(text: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", text.strip()).strip("-.")
    return s or "part"


def dxf_filename(part: Part, fallback: str = "part") -> str:
    p = part.part
    pid = p.id or fallback
    mat = p.material or "material"
    t = f"{p.thickness:g}{part.units}" if p.thickness else "t"
    return f"{safe_filename(pid)}_{safe_filename(mat)}_{safe_filename(t)}.dxf"


def _circle_as_verts(c: Contour):
    return [(c.cx - c.r, c.cy, 1.0), (c.cx + c.r, c.cy, 1.0)]


def _oriented(c: Contour, ccw: bool):
    verts = c.verts
    area = Contour(c.owner, "poly", verts).signed_area()
    if (area > 0) != ccw:
        verts = reverse(verts)
    return verts


def write_dxf(part: Part, outline: Contour, cuts: list[Contour], path: str | Path, profile: Profile | None = None) -> dict:
    profile = profile or PROFILES["default"]
    path = Path(path)
    doc = ezdxf.new(profile.dxfversion, setup=False)
    if profile.dxfversion != "R12":  # R12 has no unit field; the nester must be told the unit
        doc.header["$INSUNITS"] = INSUNITS[part.units]
        doc.header["$MEASUREMENT"] = MEASUREMENT[part.units]
    # Some nesters read the part size from the extents, so set them instead of leaving them unset.
    # The bbox comes from sampled arcs, so round away floating-point noise such as -8.9e-16.
    bx0, by0, bx1, by1 = (round(v, 9) + 0.0 for v in outline.bbox())
    for name, color in ((profile.outer_layer, profile.outer_color), (profile.inner_layer, profile.inner_color)):
        doc.layers.add(name, color=color)
    msp = doc.modelspace()
    # ezdxf copies the modelspace extents into the header on save, but only when the minimum is not
    # (0, 0, 0), which is exactly where our frame puts it; so set both.
    msp.reset_extents((bx0, by0, 0.0), (bx1, by1, 0.0))
    msp.reset_limits((bx0, by0), (bx1, by1))
    doc.header["$EXTMIN"] = (bx0, by0, 0.0)
    doc.header["$EXTMAX"] = (bx1, by1, 0.0)

    def add_poly(verts, layer):
        if profile.dxfversion == "R12":
            msp.add_polyline2d([(x, y) for x, y, _ in verts], format="xy", close=True, dxfattribs={"layer": layer})
            pl = list(msp.query("POLYLINE"))[-1]
            for v, (_, _, b) in zip(pl.vertices, verts):
                v.dxf.bulge = b
        else:
            msp.add_lwpolyline([(x, y, 0.0, 0.0, b) for x, y, b in verts], format="xyseb", close=True, dxfattribs={"layer": layer})

    add_poly(_oriented(outline, profile.outer_ccw), profile.outer_layer)
    for c in cuts:
        if c.kind == "circle" and not profile.circles_as_polylines:
            msp.add_circle((c.cx, c.cy), c.r, dxfattribs={"layer": profile.inner_layer})
        else:
            poly = Contour(c.owner, "poly", _circle_as_verts(c)) if c.kind == "circle" else c
            add_poly(_oriented(poly, not profile.inner_cw), profile.inner_layer)
    if profile.etch_part_id and part.part.id:
        doc.layers.add(profile.etch_layer, color=profile.etch_color)
        x0, y0, x1, y1 = outline.bbox()
        msp.add_text(part.part.id.encode("ascii", "replace").decode(), height=max(1.0, min(5.0, (y1 - y0) / 20)),
                     dxfattribs={"layer": profile.etch_layer, "insert": (x0 + 2, y0 + 2)})
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.saveas(path, encoding="ascii")
    return verify_dxf(path, part, outline, cuts, profile)


def _poly_signed_area(points) -> float:
    """Signed area of (x, y, bulge) vertices read from the DXF."""
    area = 0.0
    n = len(points)
    for i in range(n):
        x0, y0, b = points[i]
        x1, y1, _ = points[(i + 1) % n]
        area += (x0 * y1 - x1 * y0) / 2
        if b:
            chord = math.hypot(x1 - x0, y1 - y0)
            r = chord * (1 + b * b) / (4 * abs(b))
            th = 4 * math.atan(b)
            area += r * r / 2 * (th - math.sin(th))
    return area


def verify_dxf(path: Path, part: Part, outline: Contour, cuts: list[Contour], profile: Profile) -> dict:
    """Read the DXF back and check it against the part, independently of the writer."""
    checks = []

    def check(name, ok, detail=""):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    doc = ezdxf.readfile(path)
    auditor = doc.audit()
    check("audit clean", not auditor.has_errors, f"{len(auditor.errors)} error(s), {len(auditor.fixes)} fix(es)")
    want_version = {"R2000": "AC1015", "R12": "AC1009", "R2010": "AC1024"}[profile.dxfversion]
    check("DXF version", doc.dxfversion == want_version, doc.dxfversion)
    if profile.dxfversion == "R12":
        check("units", True, f"R12 has no unit field: set the nester to {part.units}")
    else:
        check("units", doc.header.get("$INSUNITS") == INSUNITS[part.units], f"$INSUNITS={doc.header.get('$INSUNITS')}")
    ext = doc.header.get("$EXTMAX"), doc.header.get("$EXTMIN")
    bx = outline.bbox()
    check("extents match the outline", ext[0] is not None and abs(ext[0][0] - bx[2]) < 1e-6 and abs(ext[0][1] - bx[3]) < 1e-6
          and abs(ext[1][0] - bx[0]) < 1e-6 and abs(ext[1][1] - bx[1]) < 1e-6, f"{ext[1]} to {ext[0]}")
    raw = Path(path).read_bytes()
    check("ASCII only", all(b < 128 for b in raw), "")

    cut_layers = {profile.outer_layer, profile.inner_layer}
    allowed = {"LWPOLYLINE", "CIRCLE", "POLYLINE"}
    ents = [e for e in doc.modelspace() if e.dxf.layer in cut_layers]
    others = [e for e in doc.modelspace() if e.dxf.layer not in cut_layers | {profile.etch_layer}]
    check("only allowed entities on cut layers", all(e.dxftype() in allowed for e in ents),
          ", ".join(sorted({e.dxftype() for e in ents})))
    check("nothing outside the cut and etch layers", not others, f"{len(others)} stray entities")

    def contour_of(e):
        if e.dxftype() == "CIRCLE":
            return "circle", math.pi * e.dxf.radius ** 2, None
        if e.dxftype() == "LWPOLYLINE":
            pts = [(p[0], p[1], p[4]) for p in e.get_points("xyseb")]
            return ("closed" if e.closed else "open"), _poly_signed_area(pts), pts
        pts = [(v.dxf.location.x, v.dxf.location.y, v.dxf.bulge) for v in e.vertices]
        return ("closed" if e.is_closed else "open"), _poly_signed_area(pts), pts

    outer = [e for e in ents if e.dxf.layer == profile.outer_layer]
    inner = [e for e in ents if e.dxf.layer == profile.inner_layer]
    check("one outer contour", len(outer) == 1, f"{len(outer)} found")
    check("inner contour count", len(inner) == len(cuts), f"{len(inner)} written, {len(cuts)} in the part")
    all_closed = all(contour_of(e)[0] in ("closed", "circle") for e in ents)
    check("every contour closed", all_closed, "")
    if len(outer) == 1:
        kind, area, pts = contour_of(outer[0])
        check("outer direction", (area > 0) == profile.outer_ccw, "counter-clockwise" if area > 0 else "clockwise")
        check("outer area matches the part", abs(abs(area) - outline.area()) <= 1e-6 * max(1.0, outline.area()),
              f"{abs(area):.6f} vs {outline.area():.6f}")
        if pts:
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            bx = outline.bbox()
            check("outer vertices within the outline box", min(xs) >= bx[0] - 1e-9 and max(xs) <= bx[2] + 1e-9
                  and min(ys) >= bx[1] - 1e-9 and max(ys) <= bx[3] + 1e-9, "")
    if inner:
        areas = sorted(abs(contour_of(e)[1]) for e in inner)
        want = sorted(c.area() for c in cuts)
        same = len(areas) == len(want) and all(abs(a - b) <= 1e-6 * max(1.0, b) for a, b in zip(areas, want))
        check("inner areas match the part", same, "")
        polys = [contour_of(e) for e in inner if e.dxftype() != "CIRCLE"]
        check("inner direction", all((a < 0) == profile.inner_cw for _, a, _ in polys), "")
    ok = all(c["ok"] for c in checks)
    return {"ok": ok, "path": str(path), "checks": checks}
