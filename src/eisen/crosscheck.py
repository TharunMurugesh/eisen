"""Checking a reading against what is drawn on the sheet.

Two independent sources: the printed numbers (which the reading must reproduce) and the drawn
lines. Here the part, placed on the sheet with its view, is compared with the drawn lines:

* drawn mismatch: how far each feature's contour is from the nearest drawn solid line;
* coverage: drawn solid lines inside the part that no feature explains (a missed feature);
* for images and scans: how far each contour is from the centres of the drawn strokes.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass

import numpy as np
import shapely

from .geometry import Contour, from_sheet_fn, to_sheet_fn
from .schema import Part, View, expand_cutouts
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


SHEET_FLOOR_MM = 0.01  # no drawn line is trusted to sit closer than this on a PDF sheet, whatever the export


def _nearest_offsets(pts: np.ndarray, nrm: np.ndarray, allg) -> np.ndarray:
    """Signed distance along each point's normal to the nearest drawn line."""
    ends = shapely.get_coordinates(shapely.shortest_line(shapely.points(pts), allg)).reshape(-1, 2, 2)[:, 1]
    return np.sum((ends - pts) * nrm, axis=1)


def _fit_vector_view(view: View, outline: Contour, allg, step: float, floor: float, max_start: float):
    """Fit the placement (shift, uniform scale, rotation) to the drawn outline, iterating to the nearest
    drawn lines. Returns the fitted view, or None when the outline is too far from any line to start
    (a wrong placement, not an imprecise one)."""
    cur = view
    for i in range(5):
        pts = outline.transformed(to_sheet_fn(cur)).sample(step)
        nrm, near_corner = _normals(pts, guard=2 * step)
        sel = ~near_corner
        if sel.sum() < 12:
            return None
        r = _nearest_offsets(pts[sel], nrm[sel], allg)
        if i == 0 and float(np.median(np.abs(r))) > max_start:
            return None
        cur, shift, _ = _fit_view(cur, pts[sel], nrm[sel], r, floor)
        if shift < floor / 20:
            break
    return cur


def vector_crosscheck(part: Part, outline: Contour, cuts: list[Contour], page: Page, view: View,
                      tol_mm: float = 0.05, strict: set[str] | None = None) -> tuple[list[Finding], dict]:
    """strict: features whose values are not all printed, so the drawing is their only evidence.

    The tolerance is the larger of tol_mm on the part and the precision of the sheet itself: a drawn
    line is no closer to its true place than the grid the PDF's coordinates are rounded to (or
    SHEET_FLOOR_MM). At 1:7.4 on a 600 dpi export that is 0.31 mm on the part, and asking for 0.05 mm
    would fail every correct reading. Before measuring, the placement is fitted to the drawn outline,
    so a hand-measured origin and scale do not count against the features."""
    strict = strict or set()
    findings: list[Finding] = []
    unit_mm = mm_per_unit(part.units)
    sheet_per_mm = view.scale / unit_mm  # sheet units per millimetre on the part
    grid = page.coordinate_grid
    # a drawn point is up to a grid step from its true place, and so is the outline the placement is fitted to
    tol_sheet = max(tol_mm * sheet_per_mm, 2 * (grid or 0.0), SHEET_FLOOR_MM)
    tol_part = tol_sheet / sheet_per_mm  # mm on the part
    contours = [outline] + cuts
    placed = [ct.transformed(to_sheet_fn(view)) for ct in contours]

    bx0, by0, bx1, by1 = placed[0].bbox()
    size = max(bx1 - bx0, by1 - by0)
    margin = 2.0 + 0.05 * size
    area = shapely.box(bx0 - margin, by0 - margin, bx1 + margin, by1 + margin)

    stats: dict = {"tolerance_mm": round(tol_part, 4), "tolerance_sheet_mm": round(tol_sheet, 4), "features": {}}
    if grid:
        stats["coordinate_grid_sheet_mm"] = round(grid, 5)
    if tol_part > tol_mm * 1.0001:
        why = (f"the drawing's coordinates are rounded to {grid:.4f} mm on the sheet, so two grid steps" if grid and tol_sheet <= 2 * grid * 1.0001
               else f"no drawn line is placed closer than {SHEET_FLOOR_MM} mm on the sheet")
        stats["tolerance_reason"] = f"{why} are {tol_part:.3f} mm on the part at this scale"

    prims = [p for p in [*page.lines, *page.arcs, *page.curves] if p.style.stroke and not p.style.dashed]
    geoms = [_prim_geom(p) for p in prims]
    keep = [i for i, g in enumerate(geoms) if g.intersects(area)]
    prims = [prims[i] for i in keep]
    geoms = [geoms[i] for i in keep]
    if not prims:
        findings.append(Finding("review", "NOTHING_DRAWN_HERE",
                                "No solid drawn lines near where source.view places the part. Check origin, scale and rotation.", []))
        return findings, stats

    allg = shapely.MultiLineString([g for g in geoms if not g.is_empty])
    step = max(0.05, min(0.25, 0.25 * sheet_per_mm))

    # ---- placement: fit source.view to the drawn outline ----
    fitted = _fit_vector_view(view, outline, allg, step, floor=tol_sheet / 2, max_start=max(10 * tol_sheet, 0.02 * size))
    if fitted is not None:
        fpl = outline.transformed(to_sheet_fn(fitted))
        fpts = fpl.sample(step)
        fdev = shapely.distance(shapely.points(fpts), allg)
        scale_change = fitted.scale / view.scale - 1
        ref = outline.sample(None)  # the same part points, placed both ways
        moved = float(np.max(np.linalg.norm(to_sheet_fn(fitted)(ref) - to_sheet_fn(view)(ref), axis=1)))
        # a correction, not a search: a placement further off than this is wrong, and is reported as such
        small = moved <= max(10 * tol_sheet, 0.005 * size)
        if small and np.mean(fdev <= tol_sheet) >= 0.95 and abs(scale_change) <= 0.02:
            sv = {"origin": [round(fitted.origin[0], 4), round(fitted.origin[1], 4)], "scale": round(fitted.scale, 7),
                  "rotation": round(fitted.rotation, 4)}
            stats["placement_fit"] = {"largest_shift_mm": round(moved / sheet_per_mm, 4), "scale_change": round(scale_change, 6),
                                      "fitted_view": sv}
            if moved > tol_sheet / 2:
                findings.append(Finding(
                    "info", "PLACEMENT_REFINED",
                    f"source.view was {moved / sheet_per_mm:.3f} mm (on the part) off the drawn outline; the comparison used the "
                    f"view fitted to it: {json.dumps(sv)}" + (f" (scale {scale_change:+.3%})" if abs(scale_change) > 1e-4 else "")
                    + ". Put it in source.view to keep it.", ["outline"]))
            view = fitted
            sheet_per_mm = view.scale / unit_mm
            placed = [ct.transformed(to_sheet_fn(view)) for ct in contours]

    bad = []
    matched_widths: list[float] = []
    for ct, pl in zip(contours, placed):
        pts = pl.sample(step)
        d = shapely.distance(shapely.points(pts), allg)
        dev_mm = d / sheet_per_mm
        mx, med = float(dev_mm.max()), float(np.median(dev_mm))
        ok = mx <= tol_part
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

    tol_note = f"tolerance {tol_part:.3g} mm" + (f": {stats['tolerance_reason']}" if "tolerance_reason" in stats else "")
    if bad and len(bad) == len(contours):
        findings.append(Finding(
            "block", "PLACEMENT_MISMATCH",
            "None of the features line up with the drawn lines (worst " + ", ".join(f"{o} {m:.2f} mm" for o, m, _, _ in bad[:4])
            + f"; {tol_note}). The view placement (origin, scale, rotation) or the units are probably wrong, so nothing was "
            "verified. Fix source.view; if the drawing is not to scale, remove source.view and tell the user.", [b[0] for b in bad]))
        return findings, stats
    for owner, mx, med, wp in bad:
        if owner in strict:
            why = ("Some of its values are not printed (assumed, measured, or a slot's length convention), so the drawing is "
                   "their only evidence, and it disagrees. Fix the reading.")
        else:
            why = "All its values are printed: check them. If the drawing is not to scale, the printed values govern; tell the user."
        findings.append(Finding(
            _mismatch_severity(owner, strict), "DRAWN_MISMATCH",
            f"{owner}: the drawn lines are up to {mx:.3f} mm from the reading (median {med:.3f} mm, {tol_note}), "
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
    # centre marks, centre lines and extension lines run through a feature's centre (often solid, and drawn
    # thicker than the outline): they explain themselves
    to_sheet = to_sheet_fn(view)
    centres = [(c.x, c.y) for c in expand_cutouts(part) if c.type in ("circle", "slot", "rect")]
    ox0, oy0, ox1, oy1 = outline.bbox()
    centres.append(((ox0 + ox1) / 2, (oy0 + oy1) / 2))
    centres = to_sheet(np.array(centres, dtype=float))
    strokes = page.text_strokes
    flagged = []
    for i, (p, g) in enumerate(zip(prims, geoms)):
        if i in short or p.id in strokes or not g.intersects(poly):
            continue
        if use_width and p.style.width < 0.7 * outline_width:
            continue
        if isinstance(p, Line) and any(
            bx[0] - 0.3 <= e[0] <= bx[2] + 0.3 and bx[1] - 0.3 <= e[1] <= bx[3] + 0.3
            for e in _endpoints(p) for bx in arrow_boxes
        ):
            continue  # a dimension line ending in an arrowhead
        if isinstance(p, Line) and p.length() > 0:
            ux, uy = (p.x2 - p.x1) / p.length(), (p.y2 - p.y1) / p.length()
            off = np.abs((centres[:, 0] - p.x1) * uy - (centres[:, 1] - p.y1) * ux)
            if off.min() <= max(2 * tol_sheet, 0.02):
                continue  # through a feature's centre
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
        b = np.array([e.bounds for _, e in cl])  # (a union of zero-width envelopes is empty)
        x0, y0, x1, y1 = b[:, 0].min(), b[:, 1].min(), b[:, 2].max(), b[:, 3].max()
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


# ---------------------------------------------------------------------------------------------
# Images and scans: where exactly are the drawn strokes?
#
# At each point of a contour the darkness is sampled along the contour's normal. The stroke nearest
# the point is taken, and its centre is the darkness-weighted mean position across it; anti-aliased
# edges make that centre accurate to a fraction of a pixel. The deviation of the reading is the
# distance from the contour to the stroke centre, as in the vector check. Checking only whether a
# contour lies "on ink" would accept any error up to half the stroke width plus the tolerance.

_STEP_PX = 0.2  # sampling step across a stroke, in pixels


def _darkness(img) -> np.ndarray:
    """0 for paper, 1 for full ink, whatever the image's contrast."""
    a = np.asarray(img.convert("L"), dtype=np.float32)
    paper = float(np.percentile(a, 90))
    ink = float(np.percentile(a, 0.5))
    return np.clip((paper - a) / max(paper - ink, 40.0), 0.0, 1.0)


def _bilinear(arr: np.ndarray, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Sample arr at pixel coordinates; pixel (c, r) covers [c, c+1) x [r, r+1). Outside is paper."""
    h, w = arr.shape
    u, v = x - 0.5, y - 0.5
    i0, j0 = np.floor(u).astype(int), np.floor(v).astype(int)
    fu, fv = u - i0, v - j0
    i0c, i1c = np.clip(i0, 0, w - 1), np.clip(i0 + 1, 0, w - 1)
    j0c, j1c = np.clip(j0, 0, h - 1), np.clip(j0 + 1, 0, h - 1)
    out = (arr[j0c, i0c] * (1 - fu) * (1 - fv) + arr[j0c, i1c] * fu * (1 - fv)
           + arr[j1c, i0c] * (1 - fu) * fv + arr[j1c, i1c] * fu * fv)
    return np.where((u < -0.5) | (v < -0.5) | (u > w - 0.5) | (v > h - 0.5), 0.0, out)


def _normals(pts: np.ndarray, guard: float) -> tuple[np.ndarray, np.ndarray]:
    """Outward unit normals of a closed, sampled contour, and which points lie near a sharp corner
    (where the normal is ill-defined and the profile runs into the neighbouring edge)."""
    nxt, prv = np.roll(pts, -1, axis=0), np.roll(pts, 1, axis=0)
    tan = nxt - prv
    tan /= np.maximum(np.linalg.norm(tan, axis=1), 1e-12)[:, None]
    area = 0.5 * float(np.sum(pts[:, 0] * nxt[:, 1] - nxt[:, 0] * pts[:, 1]))
    normals = np.column_stack([tan[:, 1], -tan[:, 0]]) * (1.0 if area > 0 else -1.0)
    d_in, d_out = pts - prv, nxt - pts
    len_in, len_out = np.linalg.norm(d_in, axis=1), np.linalg.norm(d_out, axis=1)
    cosang = np.sum(d_in * d_out, axis=1) / np.maximum(len_in * len_out, 1e-12)
    near = np.zeros(len(pts), bool)
    sharp = np.flatnonzero(cosang < math.cos(math.radians(20)))
    if len(sharp):
        s = np.concatenate([[0.0], np.cumsum(len_out)[:-1]])
        total = float(len_out.sum())
        for k in sharp:
            ds = np.abs(s - s[k])
            near |= np.minimum(ds, total - ds) < guard
    return normals, near


def _stroke_centres(D: np.ndarray, offs: np.ndarray):
    """For each profile (row): is there ink, the offset of the nearest stroke's centre, its width
    (darkness above one half), and whether it is cut off by the end of the profile."""
    n, k = D.shape
    kc = k // 2
    above = D > 0.5
    has = above.any(axis=1)
    dist = np.where(above, np.abs(np.arange(k) - kc)[None, :], k + 1)
    kn = dist.argmin(axis=1)
    starts = above & np.concatenate([np.ones((n, 1), bool), ~above[:, :-1]], axis=1)
    lab = np.cumsum(starts, axis=1) * above
    run = (lab == lab[np.arange(n), kn][:, None]) & has[:, None]
    width = run.sum(axis=1) * _STEP_PX
    edge = run[:, 0] | run[:, -1]
    fringe = run.copy()  # the anti-aliased edge on either side, but not a neighbouring stroke
    for sh in range(1, int(math.ceil(0.75 / _STEP_PX)) + 1):
        fringe[:, sh:] |= run[:, :-sh]
        fringe[:, :-sh] |= run[:, sh:]
    fringe &= ~(above & ~run)
    w = D * fringe
    tot = w.sum(axis=1)
    centre = (w * offs[None, :]).sum(axis=1) / np.maximum(tot, 1e-12)
    return has, centre, width, edge


def _fit_view(view: View, q: np.ndarray, nrm: np.ndarray, r: np.ndarray, floor: float):
    """Least-squares correction of the placement (shift, scale, rotation) that moves the outline onto
    the stroke centres. q: contour points, nrm: outward normals, r: signed offsets, all in sheet
    units with y up; floor: residual always accepted as noise. Returns the corrected view, the largest
    shift of an outline point it implies, and every point's residual after the correction."""
    c = q.mean(axis=0)
    rel = q - c
    A = np.column_stack([nrm[:, 0], nrm[:, 1], np.sum(nrm * rel, axis=1),
                         nrm[:, 0] * -rel[:, 1] + nrm[:, 1] * rel[:, 0]])
    keep = np.ones(len(r), bool)
    for _ in range(2):  # refit without outliers (crossing lines, text touching the outline)
        sol = np.linalg.lstsq(A[keep], r[keep], rcond=1e-9)[0]
        e = r - A @ sol
        mad = float(np.median(np.abs(e[keep] - np.median(e[keep]))))
        nxt = np.abs(e) <= max(3 * 1.4826 * mad, floor)
        if nxt.sum() < 4:
            break
        keep = nxt
    dx, dy, ds, dth = (float(v) for v in sol)
    shift = np.column_stack([dx + ds * rel[:, 0] - dth * rel[:, 1], dy + ds * rel[:, 1] + dth * rel[:, 0]])
    ox, oy = view.origin
    rx, ry = ox - c[0], oy - c[1]
    ca, sa = math.cos(dth), math.sin(dth)
    new_origin = [c[0] + dx + (1 + ds) * (ca * rx - sa * ry), c[1] + dy + (1 + ds) * (sa * rx + ca * ry)]
    new_view = View(origin=new_origin, scale=view.scale * (1 + ds), rotation=view.rotation + math.degrees(dth))
    return new_view, float(np.max(np.linalg.norm(shift, axis=1))), e


def ink_crosscheck(part: Part, outline: Contour, cuts: list[Contour], sheet: Sheet, page_number: int,
                   view: View, min_coverage: float = 0.9, strict: set[str] | None = None) -> tuple[list[Finding], dict]:
    """For images and scans: how far is each contour from the centres of the drawn strokes?"""
    strict = strict or set()
    findings: list[Finding] = []
    to_sheet = to_sheet_fn(view)
    contours = [outline] + cuts
    placed = [ct.transformed(to_sheet) for ct in contours]
    page = sheet.page(page_number)
    x0, y0, x1, y1 = placed[0].bbox()
    m = 0.05 * max(x1 - x0, y1 - y0) + (12 if page.units == "px" else 2)
    region = (x0 - m, y0 - m, x1 + m, y1 + m)
    if page.units == "px":
        rd = render(sheet, page_number, region, px_per_unit=1.0, grayscale=True)
    else:
        rd = render(sheet, page_number, region, px_per_unit=min(12.0, 4000 / max(x1 - x0 + 2 * m, y1 - y0 + 2 * m)), grayscale=True)
    ppu = rd.px_per_unit
    px_per_mm = view.scale / mm_per_unit(part.units) * ppu
    dark = _darkness(rd.image)
    half = max(8.0, 1.0 * px_per_mm)  # how far across the contour to look for its stroke, px
    tol = max(1.5, 0.1 * px_per_mm)   # a contour point counts as on its stroke within this, px
    size_tol = max(0.5, 0.05 * px_per_mm)  # largest consistent offset of a whole contour (a size error), px
    offs = np.arange(-half, half + 1e-9, _STEP_PX)

    rows = []
    for ct, pl in zip(contours, placed):
        pts = rd.to_px(pl.sample(0.75 / ppu))
        nrm, near_corner = _normals(pts, guard=half)
        D = _bilinear(dark, pts[:, 0, None] + offs[None, :] * nrm[:, 0, None],
                      pts[:, 1, None] + offs[None, :] * nrm[:, 1, None])
        rows.append((ct.owner, pts, nrm, near_corner, *_stroke_centres(D, offs)))

    # typical stroke width, from the outline where it is clean; a much wider run is another line
    # crossing the contour (a centre line, an extension line) and says nothing about the contour
    widths = np.concatenate([w[h & ~e & ~nc] for _, _, _, nc, h, _, w, e in rows])
    w_med = float(np.median(widths)) if len(widths) else 2.0
    w_max = max(2.5 * w_med, w_med + 3.0)

    to_mm = 1.0 / px_per_mm
    stats: dict = {"method": "stroke centres", "mm_per_px": round(to_mm, 4), "tolerance_mm": round(tol * to_mm, 3),
                   "size_tolerance_mm": round(size_tol * to_mm, 3),
                   "stroke_width_mm": round(w_med * to_mm, 3), "features": {}}
    per = {}
    for owner, pts, nrm, near_corner, has, centre, width, edge in rows:
        unclear = near_corner | (has & (width > w_max))
        miss = ~unclear & (~has | edge)
        meas = ~unclear & ~miss
        good = meas & (np.abs(centre) <= tol)
        n_clear = int((~unclear).sum())
        cov = float(good.sum()) / n_clear if n_clear else 0.0
        dev = centre[meas]
        med = float(np.median(dev)) if len(dev) else float("nan")
        p95 = float(np.percentile(np.abs(dev), 95)) if len(dev) else float("nan")
        unclear_frac = 1 - n_clear / max(1, len(pts))
        ok = n_clear > 0 and cov >= min_coverage and abs(med) <= size_tol
        per[owner] = (pts, nrm, meas, centre)
        stats["features"][owner] = {
            "ink_coverage": round(cov, 3), "ok": bool(ok) and unclear_frac <= 0.5,
            "median_offset_mm": round(med * to_mm, 3) if len(dev) else None,
            "p95_dev_mm": round(p95 * to_mm, 3) if len(dev) else None,
            "no_stroke": round(float(miss.sum()) / n_clear, 3) if n_clear else None,
            "unclear": round(unclear_frac, 3),
        }

    feats = stats["features"]
    if all(not f["ok"] for f in feats.values()):
        findings.append(Finding(
            "block", "PLACEMENT_MISMATCH",
            "No feature lies on the drawn lines. The view placement (origin, scale, rotation) is probably wrong, "
            "so nothing was verified. Fix source.view.", list(feats)))
    else:
        # Is the placement itself a little off? Fit it to the drawn outline.
        pts, nrm, meas, centre = per[outline.owner]
        f_out = feats[outline.owner]
        # fit only to an outline that was found along (nearly) its whole length
        if meas.sum() >= 12 and f_out["no_stroke"] is not None and f_out["no_stroke"] <= 0.1:
            x0r, _, _, y1r = rd.region
            q = np.column_stack([x0r + pts[meas, 0] / ppu, y1r - pts[meas, 1] / ppu])
            n_sheet = np.column_stack([nrm[meas, 0], -nrm[meas, 1]])
            new_view, shift_sheet, resid = _fit_view(view, q, n_sheet, centre[meas] / ppu, floor=0.5 / ppu)
            shift_px = shift_sheet * ppu
            # only a placement error if the outline then matches the drawing; else the outline is misread
            fit_good = float(np.mean(np.abs(resid) * ppu <= tol)) >= 0.9
            stats["placement_fit"] = {"largest_shift_mm": round(shift_px * to_mm, 3),
                                      "fits_outline": bool(fit_good)}
            if fit_good and shift_px > tol / 2:
                sv = {"origin": [round(new_view.origin[0], 3), round(new_view.origin[1], 3)],
                      "scale": round(new_view.scale, 6), "rotation": round(new_view.rotation, 4)}
                stats["placement_fit"]["suggested_view"] = sv
                findings.append(Finding(
                    "block", "PLACEMENT_IMPRECISE",
                    f"The view placement is up to {shift_px * to_mm:.2f} mm ({shift_px:.1f} px) off the drawn outline, which "
                    f"spoils every comparison below. Set source.view to {json.dumps(sv)} and run check_part again.",
                    [outline.owner]))
        for owner, f in feats.items():
            if f["unclear"] > 0.5:
                findings.append(Finding(
                    "review", "INK_UNCLEAR",
                    f"{owner}: most of its contour runs through other lines or a filled area, so it could not be measured "
                    "against the drawing. A person should compare it by eye.", [owner]))
            elif not f["ok"]:
                parts = [f"{f['ink_coverage']:.0%} of its contour is within {stats['tolerance_mm']} mm of the drawn line"]
                if f["median_offset_mm"] is not None:
                    side = "outside" if f["median_offset_mm"] > 0 else "inside"
                    parts.append(f"the drawn line runs {abs(f['median_offset_mm']):.2f} mm {side} it on average")
                if f["no_stroke"]:
                    parts.append(f"{f['no_stroke']:.0%} has no drawn line within {half * to_mm:.2f} mm")
                findings.append(Finding(_mismatch_severity(owner, strict), "INK_MISS",
                                        f"{owner}: " + "; ".join(parts) + ". Check its size and position.", [owner]))
    findings.append(Finding(
        "info", "RASTER_ONLY",
        f"This drawing has no vector geometry, so each contour was measured against the centres of the drawn strokes "
        f"(1 px = {to_mm:.3f} mm; tolerance {stats['tolerance_mm']} mm). The printed values were read visually and "
        "could not be checked against a text layer.", []))
    return findings, stats
