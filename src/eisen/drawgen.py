"""Synthetic dimensioned drawings with known true values, for tests and samples.

Requires reportlab (a development dependency). The PDFs look like simple CAD exports:
thick outline, thin dimension lines with filled arrowheads, dashed centre lines, a title
block, rotated text, and arcs written as Bézier curves like real exporters do.
"""

from __future__ import annotations

import math
from fractions import Fraction
from pathlib import Path

from .geometry import Contour, bulge_arc, part_contours
from .schema import CircleCut, Part, RectCut, SlotCut, expand_cutouts
from .units import MM_PER_PT, mm_per_unit

PT = 1 / MM_PER_PT  # points per mm


def fmt(value: float, units: str, inch_style: str = "decimal") -> str:
    if units == "mm":
        return f"{value:.3f}".rstrip("0").rstrip(".")
    if inch_style == "fraction":
        fr = Fraction(value).limit_denominator(64)
        if abs(float(fr) - value) < 1e-9:
            whole, rem = divmod(fr, 1)
            if rem == 0:
                return f"{whole}\""
            return (f"{whole} " if whole else "") + f"{rem.numerator}/{rem.denominator}\""
    s = f"{value:.3f}"
    return s[1:] if s.startswith("0.") else s


class _Pen:
    def __init__(self, c, origin, k, ctm_scale, grid_mm=None):
        self.c, self.ox, self.oy, self.k, self.s, self.g = c, origin[0], origin[1], k, ctm_scale, grid_mm

    def q(self, v_mm):
        """Round to the export grid, as plotter-style PDF exports do."""
        return round(v_mm / self.g) * self.g if self.g else v_mm

    # sheet mm -> drawing coordinates (points, divided by the CTM scale under test)
    def P(self, x_mm, y_mm):
        return self.q(x_mm) * PT / self.s, self.q(y_mm) * PT / self.s

    def part(self, x, y):
        return self.ox + self.k * x, self.oy + self.k * y

    def width(self, w_mm):
        self.c.setLineWidth(w_mm * PT / self.s)

    def line(self, x1, y1, x2, y2):
        self.c.line(*self.P(x1, y1), *self.P(x2, y2))

    def rect(self, x, y, w, h):
        x0, y0 = self.P(x, y)
        x1, y1 = self.P(x + w, y + h)
        self.c.rect(x0, y0, x1 - x0, y1 - y0)

    def text(self, x, y, s, size=3.5, angle=0.0, anchor="centre"):
        c = self.c
        c.saveState()
        c.translate(*self.P(x, y))
        c.rotate(angle)
        c.setFont("Helvetica", size * PT / self.s)
        if anchor == "centre":
            c.drawCentredString(0, 0, s)
        elif anchor == "left":
            c.drawString(0, 0, s)
        else:
            c.drawRightString(0, 0, s)
        c.restoreState()

    def arrow(self, x, y, angle_deg, length=3.0, half=0.6):
        a = math.radians(angle_deg)
        bx, by = x - length * math.cos(a), y - length * math.sin(a)
        nx, ny = -math.sin(a) * half, math.cos(a) * half
        p = self.c.beginPath()
        p.moveTo(*self.P(x, y))
        p.lineTo(*self.P(bx + nx, by + ny))
        p.lineTo(*self.P(bx - nx, by - ny))
        p.close()
        self.c.drawPath(p, stroke=0, fill=1)

    def contour(self, ct: Contour):
        c = self.c
        if ct.kind == "circle":
            cx, cy = self.part(ct.cx, ct.cy)
            c.circle(*self.P(cx, cy), self.q(ct.r * self.k) * PT / self.s, stroke=1, fill=0)
            return
        p = c.beginPath()
        n = len(ct.verts)
        x0, y0, _ = ct.verts[0]
        p.moveTo(*self.P(*self.part(x0, y0)))
        for i in range(n):
            xa, ya, b = ct.verts[i]
            xb, yb, _ = ct.verts[(i + 1) % n]
            if not b:
                p.lineTo(*self.P(*self.part(xb, yb)))
            else:
                cx, cy, r, a0, sweep = bulge_arc(xa, ya, xb, yb, b)
                scx, scy = self.part(cx, cy)
                rr = r * self.k
                x1, y1 = self.P(scx - rr, scy - rr)
                x2, y2 = self.P(scx + rr, scy + rr)
                p.arcTo(x1, y1, x2, y2, startAng=math.degrees(a0), extent=math.degrees(sweep))
        p.close()
        c.drawPath(p, stroke=1, fill=0)


def _hdim(pen, xa, xb, y_line, y_from_a, y_from_b, label):
    """Horizontal dimension between sheet x positions xa < xb, dimension line at y_line."""
    pen.width(0.18)
    ext = 1.5 if y_line > max(y_from_a, y_from_b) else -1.5
    pen.line(xa, y_from_a + (0.8 if ext > 0 else -0.8), xa, y_line + ext)
    pen.line(xb, y_from_b + (0.8 if ext > 0 else -0.8), xb, y_line + ext)
    pen.line(xa, y_line, xb, y_line)
    pen.arrow(xa, y_line, 180)
    pen.arrow(xb, y_line, 0)
    pen.text((xa + xb) / 2, y_line + 1.2, label)


def _vdim(pen, ya, yb, x_line, x_from_a, x_from_b, label):
    """Vertical dimension between sheet y positions ya < yb, dimension line at x_line."""
    pen.width(0.18)
    ext = -1.5 if x_line < min(x_from_a, x_from_b) else 1.5
    pen.line(x_from_a + (-0.8 if ext < 0 else 0.8), ya, x_line + ext, ya)
    pen.line(x_from_b + (-0.8 if ext < 0 else 0.8), yb, x_line + ext, yb)
    pen.line(x_line, ya, x_line, yb)
    pen.arrow(x_line, ya, 270)
    pen.arrow(x_line, yb, 90)
    pen.text(x_line - 1.2, (ya + yb) / 2, label, angle=90)


def _centre_cross(pen, x, y, half):
    pen.width(0.25)
    pen.c.setDash([6 * PT / pen.s, 1.5 * PT / pen.s, 1 * PT / pen.s, 1.5 * PT / pen.s])
    pen.line(x - half, y, x + half, y)
    pen.line(x, y - half, x, y + half)
    pen.c.setDash([])


def draw_part_pdf(part: Part, path: str | Path, *, sheet=(297.0, 210.0), origin=(45.0, 70.0), drawing_scale=1.0,
                  rotate_page: int = 0, ctm_scale: float = 1.0, dimension_positions: bool = False,
                  inch_style: str = "decimal", title_fields: dict | None = None, canvas=None, grid_dpi: int | None = None) -> dict:
    """Draw a dimensioned sheet for `part`. Returns the true view placement and printed texts.
    grid_dpi: round every sheet coordinate to that device grid, like AutoCAD's plotter-style PDF export."""
    from reportlab.pdfgen import canvas as rl_canvas

    own = canvas is None
    c = canvas or rl_canvas.Canvas(str(path), pagesize=(sheet[0] * PT, sheet[1] * PT))
    c.saveState()
    if rotate_page:
        # Like real exports of rotated pages: the page is stored unrotated (reportlab swaps the media box for
        # 90/270) and the content is drawn through the inverse of the display rotation, so it shows upright.
        c.setPageRotation(rotate_page)
        w_unrot, h_unrot = (sheet[1], sheet[0]) if rotate_page in (90, 270) else sheet
        if rotate_page == 90:
            c.translate(w_unrot * PT, 0)
            c.rotate(90)
        elif rotate_page == 180:
            c.translate(w_unrot * PT, h_unrot * PT)
            c.rotate(180)
        elif rotate_page == 270:
            c.translate(0, h_unrot * PT)
            c.rotate(-90)
    if ctm_scale != 1.0:
        c.scale(ctm_scale, ctm_scale)
    k = drawing_scale * mm_per_unit(part.units)
    pen = _Pen(c, origin, k, ctm_scale, 25.4 / grid_dpi if grid_dpi else None)
    u = part.units
    F = lambda v: fmt(v, u, inch_style)  # noqa: E731
    printed: list[dict] = []

    def say(x, y, s, purpose, **kw):
        pen.text(x, y, s, **kw)
        printed.append({"text": s, "for": purpose})

    # border and title block
    pen.width(0.7)
    W, H = sheet
    pen.rect(10, 10, W - 20, H - 20)
    tb = title_fields or {}
    rows = [
        ("Company", tb.get("company", "Eisen test sheet")), ("Title", tb.get("title", part.part.name or "Part")),
        ("Dwg No.", part.part.id or "-"), ("Material", part.part.material or "-"),
        ("Scale", tb.get("scale", f"1:{round(1 / drawing_scale)}" if drawing_scale <= 1 else f"{round(drawing_scale)}:1")),
        ("Unit", "mm" if u == "mm" else "inch"), ("Rev", part.part.revision or "-"),
        ("Mass", f"{part.part.declared_mass_kg} kg" if part.part.declared_mass_kg else "-"),
    ]
    x0, y0, cw, rh = W - 10 - 160, 10, 80, 9
    pen.width(0.35)
    for i, (label, value) in enumerate(rows):
        col, row = i % 2, i // 2
        cx, cy = x0 + col * cw, y0 + (3 - row) * rh
        pen.rect(cx, cy, cw, rh)
        pen.text(cx + 1.5, cy + rh - 2.6, label, size=1.8, anchor="left")
        say(cx + 1.5, cy + 1.6, value, f"title:{label}", size=3.2, anchor="left")

    outline, cuts, errors = part_contours(part)
    if errors:
        raise ValueError(f"Part geometry is invalid: {errors}")
    ox0, oy0, ox1, oy1 = outline.bbox()
    sx0, sy0 = pen.part(ox0, oy0)
    sx1, sy1 = pen.part(ox1, oy1)

    # outline and cutouts
    pen.width(0.5)
    pen.contour(outline)
    for ct in cuts:
        pen.contour(ct)

    # centre lines
    for cut in expand_cutouts(part):
        if isinstance(cut, CircleCut):
            _centre_cross(pen, *pen.part(cut.x, cut.y), cut.d / 2 * k + 2.5)
        elif isinstance(cut, (SlotCut, RectCut)):
            _centre_cross(pen, *pen.part(cut.x, cut.y), 3.0)

    # overall dimensions
    _hdim(pen, sx0, sx1, sy0 - 12, sy0, sy0, F(ox1 - ox0))
    printed.append({"text": F(ox1 - ox0), "for": "outline.width"})
    _vdim(pen, sy0, sy1, sx0 - 14, sx0, sx0, F(oy1 - oy0))
    printed.append({"text": F(oy1 - oy0), "for": "outline.height"})

    # holes: one callout per diameter, first hole positioned from the left and top edges
    circles = [ct for ct in expand_cutouts(part) if isinstance(ct, CircleCut)]
    groups: dict[float, list[CircleCut]] = {}
    for ct in circles:
        groups.setdefault(round(ct.d, 9), []).append(ct)
    first_done = False
    for d, members in groups.items():
        h = min(members, key=lambda m: (m.x, -m.y))
        hx, hy = pen.part(h.x, h.y)
        label = (f"{len(members)}×" if len(members) > 1 else "") + "Ø" + F(d)
        a = math.radians(-45)
        rr = d / 2 * k
        bx, by = hx + rr * math.cos(a), hy + rr * math.sin(a)
        pen.width(0.18)
        pen.line(bx, by, bx + 14 * math.cos(a), by + 14 * math.sin(a))
        pen.arrow(bx, by, 135)
        say(bx + 9 * math.cos(a) + 1.6, by + 9 * math.sin(a) + 1.6, label, f"{h.id}.d", angle=-45)
        if not first_done:
            _hdim(pen, sx0, hx, sy1 + 9, sy1, hy, F(h.x - ox0))
            printed.append({"text": F(h.x - ox0), "for": f"{h.id}.x"})
            _vdim(pen, hy, sy1, sx0 - 6, hx, sx0, F(oy1 - h.y))
            printed.append({"text": F(oy1 - h.y), "for": f"{h.id}.y(from top)"})
            first_done = True

    # slots and rectangular cutouts
    for cut in expand_cutouts(part):
        if isinstance(cut, SlotCut) and abs(cut.angle) < 1e-9:
            cx, cy = pen.part(cut.x, cut.y)
            cc = cut.length if cut.length_type == "center_to_center" else cut.length - cut.width
            half = (cc / 2 if cut.length_type == "center_to_center" else cut.length / 2) * k
            _hdim(pen, cx - half, cx + half, cy + cut.width / 2 * k + 5, cy, cy, F(cut.length))
            printed.append({"text": F(cut.length), "for": f"{cut.id}.length"})
            xr = cx + (cc / 2 + cut.width / 2) * k
            _vdim(pen, cy - cut.width / 2 * k, cy + cut.width / 2 * k, xr + 5, xr, xr, F(cut.width))
            printed.append({"text": F(cut.width), "for": f"{cut.id}.width"})
        elif isinstance(cut, RectCut) and abs(cut.angle) < 1e-9:
            cx, cy = pen.part(cut.x, cut.y)
            hw, hh = cut.width / 2 * k, cut.height / 2 * k
            _hdim(pen, cx - hw, cx + hw, cy + hh + 4, cy + hh, cy + hh, F(cut.width))
            printed.append({"text": F(cut.width), "for": f"{cut.id}.width"})
            _vdim(pen, cy - hh, cy + hh, cx + hw + 4, cx + hw, cx + hw, F(cut.height))
            printed.append({"text": F(cut.height), "for": f"{cut.id}.height"})

    if dimension_positions:
        # baseline position dimensions for every cutout centre, from the left and bottom edges
        for i, cut in enumerate([c_ for c_ in expand_cutouts(part) if hasattr(c_, "x")]):
            cx, cy = pen.part(cut.x, cut.y)
            _hdim(pen, sx0, cx, sy0 - 22 - 7 * i, sy0, cy, F(cut.x - ox0))
            printed.append({"text": F(cut.x - ox0), "for": f"{cut.id}.x"})
            _vdim(pen, sy0, cy, sx1 + 10 + 7 * i, sx1, cx, F(cut.y - oy0))
            printed.append({"text": F(cut.y - oy0), "for": f"{cut.id}.y"})

    if part.part.thickness:
        say(sx1 - 12, sy0 + 5, f"t = {F(part.part.thickness)}", "part.thickness", size=3.5)

    c.restoreState()
    if own:
        c.showPage()
        c.save()
    return {"view": {"origin": [sx0, sy0], "scale": k, "rotation": 0.0}, "printed": printed, "sheet": list(sheet)}


def draw_multipage_pdf(parts: list[Part], path: str | Path, **kw) -> list[dict]:
    from reportlab.pdfgen import canvas as rl_canvas

    sheet = kw.pop("sheet", (297.0, 210.0))
    c = rl_canvas.Canvas(str(path), pagesize=(sheet[0] * PT, sheet[1] * PT))
    metas = []
    for p in parts:
        metas.append(draw_part_pdf(p, path, sheet=sheet, canvas=c, **kw))
        c.showPage()
    c.save()
    return metas


# ---- sample parts ---------------------------------------------------------------------------------------

def sample_parts() -> dict[str, Part]:
    mounting_plate = Part.model_validate({
        "units": "mm",
        "part": {"id": "BRK-120-70-5", "name": "Mounting Plate", "revision": "A", "material": "S235JR",
                 "thickness": 5, "declared_mass_kg": 0.32},
        "outline": {"type": "rect", "width": 120, "height": 70},
        "cutouts": [{"id": f"H{i}", "type": "circle", "x": x, "y": y, "d": 6.6}
                    for i, (x, y) in enumerate([(15, 55), (105, 55), (15, 15), (105, 15)], start=1)]
        + [{"id": "S1", "type": "slot", "x": 60, "y": 35, "length": 20, "width": 8, "length_type": "center_to_center"}],
    })
    small_plate = Part.model_validate({
        "units": "mm",
        "part": {"id": "PLT-50-20", "name": "Small Plate", "material": "S235JR", "thickness": 3},
        "outline": {"type": "rect", "width": 50, "height": 20},
        "cutouts": [
            {"id": "H1", "type": "circle", "x": 10, "y": 10, "d": 8},
            {"id": "H2", "type": "circle", "x": 40, "y": 10, "d": 8},
            {"id": "R1", "type": "rect", "x": 25, "y": 10, "width": 10, "height": 10},
        ],
    })
    inch_bracket = Part.model_validate({
        "units": "in",
        "part": {"id": "BKT-4025", "name": "Inch Bracket", "material": "5052-H32 ALUMINUM", "thickness": 0.125},
        "outline": {"type": "rect", "width": 4.0, "height": 2.5, "corner_radius": 0.25},
        "cutouts": [{"id": f"H{i}", "type": "circle", "x": x, "y": y, "d": 0.266}
                    for i, (x, y) in enumerate([(0.375, 2.125), (3.625, 2.125), (0.375, 0.375), (3.625, 0.375)], start=1)]
        + [{"id": "S1", "type": "slot", "x": 2.0, "y": 1.25, "length": 1.0, "width": 0.3125, "length_type": "center_to_center"},
           {"id": "R1", "type": "rect", "x": 2.0, "y": 0.55, "width": 0.75, "height": 0.4, "corner_radius": 0.0625}],
    })
    l_bracket = Part.model_validate({
        "units": "mm",
        "part": {"id": "LB-80-60", "name": "L Bracket", "material": "1.4301", "thickness": 2},
        "outline": {"type": "profile", "start": [0, 0], "segments": [
            {"type": "line", "to": [80, 0]}, {"type": "line", "to": [80, 30]}, {"type": "line", "to": [50, 30]},
            {"type": "arc", "to": [40, 40], "center": [50, 40], "direction": "cw"},
            {"type": "line", "to": [40, 60]}, {"type": "line", "to": [0, 60]}, {"type": "line", "to": [0, 0]}]},
        "cutouts": [
            {"id": "H1", "type": "circle", "x": 10, "y": 10, "d": 6.5},
            {"id": "H2", "type": "circle", "x": 70, "y": 15, "d": 6.5},
            {"id": "H3", "type": "circle", "x": 20, "y": 50, "d": 6.5},
        ],
    })
    return {"mounting_plate": mounting_plate, "small_plate": small_plate, "inch_bracket": inch_bracket, "l_bracket": l_bracket}
