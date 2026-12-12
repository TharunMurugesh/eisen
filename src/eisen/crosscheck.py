"""Checking a reading against what is drawn on the sheet.

Two independent sources: the printed numbers (which the reading must reproduce) and the drawn
lines. Here the part, placed on the sheet with its view, is compared with the drawn lines:

* drawn mismatch: how far each feature's contour is from the nearest drawn solid line;
* coverage: drawn solid lines inside the part that no feature explains (a missed feature);
* for images and scans: the share of each contour that lies on ink.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import shapely
from PIL import ImageFilter

from .geometry import Contour, from_sheet_fn, to_sheet_fn
from .schema import Part, View
from .sheet import Arc, Curve, Line, Page, Sheet, render
from .units import mm_per_unit


@dataclass
class Finding:
    severity: str
    code: str
    message: str
    refs: list[str]


def _arc_points(cx, cy, r, start_deg, sweep_deg, chord_err=0.0005):
    if r <= chord_err:
        return np.array([[cx, cy], [cx, cy]])
    dtheta = 2 * math.acos(1 - chord_err / r)
    n = int(min(4000, max(8, math.ceil(abs(math.radians(sweep_deg)) / dtheta))))
    t = math.radians(start_deg) + math.radians(sweep_deg) * np.arange(n + 1) / n
    return np.column_stack([cx + r * np.cos(t), cy + r * np.sin(t)])


def _prim_geom(p) -> shapely.LineString:
    if isinstance(p, Line):
        return shapely.LineString([(p.x1, p.y1), (p.x2, p.y2)])
    if isinstance(p, Arc):
        return shapely.LineString(_arc_points(p.cx, p.cy, p.r, p.start, p.sweep))
    return shapely.LineString(p.points + ([p.points[0]] if p.closed else []))


def _contour_geom(ct: Contour, step: float) -> shapely.LineString:
    pts = ct.sample(step)
    return shapely.LineString(np.vstack([pts, pts[:1]]))


def _sample_geom(g: shapely.LineString, step: float) -> np.ndarray:
    n = max(2, int(math.ceil(g.length / step)) + 1)
    return shapely.get_coordinates(shapely.line_interpolate_point(g, np.linspace(0, g.length, n)))


def _endpoints(p):
    if isinstance(p, Line):
        return [(p.x1, p.y1), (p.x2, p.y2)]
    if isinstance(p, Arc):
        return [] if p.is_circle else list(p.endpoints())
    return [] if p.closed else [p.points[0], p.points[-1]]


def _isolated_short(prims, max_len: float) -> set[int]:
    """Short segments not connected to anything: the dashes of an exploded centre line."""
    key = lambda q: (round(q[0], 3), round(q[1], 3))  # noqa: E731
    counts: dict = {}
    for p in prims:
        for e in _endpoints(p):
            counts[key(e)] = counts.get(key(e), 0) + 1
    out = set()
    for i, p in enumerate(prims):
        if isinstance(p, Line) and p.length() <= max_len:
            if all(counts.get(key(e), 0) <= 1 for e in _endpoints(p)):
                out.add(i)
    return out


def _mismatch_severity(owner: str, strict: set[str]) -> str:
    return "block" if owner in strict else "review"


def vector_crosscheck(part: Part, outline: Contour, cuts: list[Contour], page: Page, view: View,
                      tol_mm: float = 0.05, strict: set[str] | None = None) -> tuple[list[Finding], dict]:
    """strict: features whose values are not all printed, so the drawing is their only evidence."""
    strict = strict or set()
    findings: list[Finding] = []
    k = view.scale
    unit_mm = mm_per_unit(part.units)
    sheet_per_mm = k / unit_mm  # sheet units per millimetre on the part
    to_sheet = to_sheet_fn(view)
    contours = [outline] + cuts
    placed = [ct.transformed(to_sheet) for ct in contours]

    bx0, by0, bx1, by1 = placed[0].bbox()
    margin = 2.0 + 0.05 * max(bx1 - bx0, by1 - by0)
    area = shapely.box(bx0 - margin, by0 - margin, bx1 + margin, by1 + margin)

    prims = [p for p in [*page.lines, *page.arcs, *page.curves] if p.style.stroke and not p.style.dashed]
    geoms = [_prim_geom(p) for p in prims]
    keep = [i for i, g in enumerate(geoms) if g.intersects(area)]
    prims = [prims[i] for i in keep]
    geoms = [geoms[i] for i in keep]
    if not prims:
        findings.append(Finding("review", "NOTHING_DRAWN_HERE",
                                "No solid drawn lines near where source.view places the part. Check origin, scale and rotation.", []))
        return findings, {"tolerance_mm": tol_mm, "features": {}}

    allg = shapely.MultiLineString([g for g in geoms if not g.is_empty])
    stats: dict = {"tolerance_mm": tol_mm, "features": {}}
    step = max(0.05, min(0.25, 0.25 * sheet_per_mm))
    bad = []
    matched_widths: list[float] = []
    tol_sheet = tol_mm * sheet_per_mm
    for ct, pl in zip(contours, placed):
        pts = pl.sample(step)
        d = shapely.distance(shapely.points(pts), allg)
        dev_mm = d / sheet_per_mm
        mx, med = float(dev_mm.max()), float(np.median(dev_mm))
        ok = mx <= tol_mm
        stats["features"][ct.owner] = {"max_dev_mm": round(mx, 4), "median_dev_mm": round(med, 4), "ok": ok}
        if not ok:
            worst = pts[int(np.argmax(d))]
            wp = from_sheet_fn(view)(np.array([worst]))[0]
            bad.append((ct.owner, mx, med, wp))
        if ct.owner == "outline":
            near = [p.style.width for p, g in zip(prims, geoms) if g.distance(shapely.Point(pts[0])) <= max(tol_sheet, 0.01)]
            for q in pts[:: max(1, len(pts) // 50)]:
                pt = shapely.Point(q)
                near += [p.style.width for p, g in zip(prims, geoms) if g.distance(pt) <= max(tol_sheet, 0.01)]
            matched_widths = near

    if bad and len(bad) == len(contours):
        findings.append(Finding(
            "block", "PLACEMENT_MISMATCH",
            "None of the features line up with the drawn lines (worst " + ", ".join(f"{o} {m:.2f} mm" for o, m, _, _ in bad[:4])
            + "). The view placement (origin, scale, rotation) or the units are probably wrong, so nothing was verified. "
            "Fix source.view; if the drawing is not to scale, remove source.view and tell the user.", [b[0] for b in bad]))
        return findings, stats
    for owner, mx, med, wp in bad:
        if owner in strict:
            why = ("Some of its values are not printed (assumed, measured, or a slot's length convention), so the drawing is "
                   "their only evidence, and it disagrees. Fix the reading.")
        else:
            why = "All its values are printed: check them. If the drawing is not to scale, the printed values govern; tell the user."
        findings.append(Finding(
            _mismatch_severity(owner, strict), "DRAWN_MISMATCH",
            f"{owner}: the drawn lines are up to {mx:.3f} mm from the reading (median {med:.3f} mm, tolerance {tol_mm} mm), "
            f"worst near part ({wp[0]:.2f}, {wp[1]:.2f}). {why}", [owner]))

    # ---- coverage: drawn solid lines inside the part that no feature explains ----
    outline_width = float(np.median(matched_widths)) if matched_widths else None
    widths = {round(p.style.width, 3) for p in prims}
    use_width = outline_width is not None and len(widths) > 1
    arrow_boxes = [b for b in page.filled if math.hypot(b[2] - b[0], b[3] - b[1]) < 6.0]
    short = _isolated_short(prims, max_len=3.0)
    poly = shapely.Polygon(placed[0].sample(step)).buffer(tol_sheet + 0.02)
    feat = shapely.MultiLineString([_contour_geom(pl, step / 2) for pl in placed])
    cov_tol = max(4 * tol_sheet, 0.1)
    flagged = []
    for i, (p, g) in enumerate(zip(prims, geoms)):
        if i in short or not g.intersects(poly):
            continue
        if use_width and p.style.width < 0.7 * outline_width:
            continue
        if isinstance(p, Line) and any(
            bx[0] - 0.3 <= e[0] <= bx[2] + 0.3 and bx[1] - 0.3 <= e[1] <= bx[3] + 0.3
            for e in _endpoints(p) for bx in arrow_boxes
        ):
            continue  # a dimension line ending in an arrowhead
        pts = _sample_geom(g, step)
        inside = shapely.contains_xy(poly, pts[:, 0], pts[:, 1])
        if not inside.any():
            continue
        d = shapely.distance(shapely.points(pts[inside]), feat)
        far = d > cov_tol
        if far.sum() >= max(2, 0.5 * inside.sum()) and far.sum() * step > 1.0:
            flagged.append((p, shapely.MultiPoint(pts[inside][far]).envelope))
    clusters: list[list] = []
    for p, env in flagged:
        for cl in clusters:
            if any(env.distance(e) < 2.0 for _, e in cl):
                cl.append((p, env))
                break
        else:
            clusters.append([(p, env)])
    stats["unexplained"] = []
    back = from_sheet_fn(view)
    for cl in clusters:
        u = shapely.union_all([e for _, e in cl]).envelope
        x0, y0, x1, y1 = u.bounds
        corners = back(np.array([[x0, y0], [x1, y1]]))
        cx, cy = corners.mean(axis=0)
        size = np.abs(corners[1] - corners[0])
        ids = [p.id for p, _ in cl][:8]
        stats["unexplained"].append({"near_part_xy": [round(float(cx), 3), round(float(cy), 3)],
                                     "size": [round(float(size[0]), 3), round(float(size[1]), 3)], "primitives": ids})
        findings.append(Finding(
            "review", "UNEXPLAINED_GEOMETRY",
            f"Solid lines are drawn inside the part near ({cx:.2f}, {cy:.2f}) (about {size[0]:.2f} × {size[1]:.2f} {part.units}) "
            f"that no feature explains: {', '.join(ids)}. Is a feature missing? If they are dimension or construction lines, ignore this.",
            []))
    stats["outline_line_width"] = outline_width
    return findings, stats


def ink_crosscheck(part: Part, outline: Contour, cuts: list[Contour], sheet: Sheet, page_number: int,
                   view: View, min_coverage: float = 0.9, strict: set[str] | None = None) -> tuple[list[Finding], dict]:
    """For images and scans: does each contour run along drawn ink?"""
    strict = strict or set()
    findings: list[Finding] = []
    to_sheet = to_sheet_fn(view)
    contours = [outline] + cuts
    placed = [ct.transformed(to_sheet) for ct in contours]
    page = sheet.page(page_number)
    x0, y0, x1, y1 = placed[0].bbox()
    m = 0.05 * max(x1 - x0, y1 - y0) + (5 if page.units == "px" else 1)
    region = (x0 - m, y0 - m, x1 + m, y1 + m)
    if page.units == "px":
        rd = render(sheet, page_number, region, px_per_unit=1.0, grayscale=True)
    else:
        rd = render(sheet, page_number, region, px_per_unit=min(12.0, 4000 / max(x1 - x0 + 2 * m, y1 - y0 + 2 * m)), grayscale=True)
    sheet_per_mm = view.scale / mm_per_unit(part.units)
    px_per_mm = sheet_per_mm * rd.px_per_unit
    r = max(2, int(math.ceil(0.15 * px_per_mm)))
    dil = rd.image.filter(ImageFilter.MinFilter(2 * r + 1))
    arr = np.asarray(dil)
    thresh = min(160, int(np.percentile(np.asarray(rd.image), 5)) + 60)
    ink = arr < thresh
    stats: dict = {"ink_tolerance_px": r, "features": {}}
    step_sheet = 1.0 / rd.px_per_unit
    bad = []
    for ct, pl in zip(contours, placed):
        pts = pl.sample(step_sheet)
        px = rd.to_px(pts)
        cols = np.clip(px[:, 0].astype(int), 0, ink.shape[1] - 1)
        rows = np.clip(px[:, 1].astype(int), 0, ink.shape[0] - 1)
        cov = float(ink[rows, cols].mean())
        stats["features"][ct.owner] = {"ink_coverage": round(cov, 3), "ok": cov >= min_coverage}
        if cov < min_coverage:
            bad.append((ct.owner, cov))
    if bad and len(bad) == len(contours):
        findings.append(Finding("block", "PLACEMENT_MISMATCH",
                                "No feature lies on the drawn ink. The view placement (origin, scale, rotation) is probably wrong, "
                                "so nothing was verified. Fix source.view.", [b[0] for b in bad]))
    else:
        for owner, cov in bad:
            findings.append(Finding(
                _mismatch_severity(owner, strict), "INK_MISS",
                f"{owner}: only {cov:.0%} of its contour lies on drawn ink (tolerance {r} px). Check its size and position.", [owner]))
    findings.append(Finding(
        "info", "RASTER_ONLY",
        f"This drawing has no vector geometry, so the reading was checked against ink only, to about ±{r / px_per_mm:.2f} mm. "
        "The printed values were read visually and could not be checked against a text layer.", []))
    return findings, stats
