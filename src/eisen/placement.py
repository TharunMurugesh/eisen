"""Finding where a view sits on the sheet: the drawn rectangle of the part's bounding box.

The model reads the outline's size from the printed dimensions and says roughly where the view is.
Here the drawn horizontal and vertical lines in that region are joined into spans, and every pair of
horizontal and vertical lines that could be the bounding box is scored: its proportions must match the
part's (in either orientation) and its four edges must be drawn. The best gives origin, scale and
rotation; check_part then fits the placement exactly to the drawn outline.
"""

from __future__ import annotations

import bisect
import math
from dataclasses import dataclass

from .sheet import Page


@dataclass
class _Span:
    at: float  # the y of a horizontal line, the x of a vertical one
    lo: float
    hi: float


def _spans(segments: list[tuple[float, float, float]], tol: float) -> list[tuple[float, list[_Span]]]:
    """Group segments (at, lo, hi) lying on the same line, within tol."""
    rows: list[tuple[float, list[_Span]]] = []
    for at, lo, hi in sorted(segments):
        if rows and abs(at - rows[-1][0]) <= tol:
            rows[-1][1].append(_Span(at, lo, hi))
        else:
            rows.append((at, [_Span(at, lo, hi)]))
    return [(sum(s.at for s in g) / len(g), g) for _, g in rows]


def _covered(spans: list[_Span], lo: float, hi: float) -> float:
    """Fraction of [lo, hi] drawn by the spans."""
    if hi <= lo:
        return 0.0
    parts = sorted((max(lo, s.lo), min(hi, s.hi)) for s in spans if s.hi > lo and s.lo < hi)
    total, end = 0.0, lo
    for a, b in parts:
        if b > end:
            total += b - max(a, end)
            end = b
    return total / (hi - lo)


def find_view(page: Page, region: tuple[float, float, float, float], width: float, height: float,
              min_coverage: float = 0.3) -> list[dict]:
    """Candidate placements of a part whose bounding box is width × height (part units) inside region,
    best first. Each: origin, scale, rotation (0 or 90), the box on the sheet, and how much of each edge
    is drawn."""
    rx0, ry0, rx1, ry1 = region
    size = max(rx1 - rx0, ry1 - ry0)
    tol = max(0.02, 2 * (page.coordinate_grid or 0.0))
    strokes = page.text_strokes
    hs, vs = [], []
    for ln in page.lines:
        if not ln.style.stroke or ln.style.dashed or ln.id in strokes:
            continue
        if not (rx0 <= min(ln.x1, ln.x2) and max(ln.x1, ln.x2) <= rx1 and ry0 <= min(ln.y1, ln.y2) and max(ln.y1, ln.y2) <= ry1):
            continue
        if ln.length() < 0.02 * size:
            continue
        if abs(ln.y2 - ln.y1) <= tol:
            hs.append(((ln.y1 + ln.y2) / 2, min(ln.x1, ln.x2), max(ln.x1, ln.x2)))
        elif abs(ln.x2 - ln.x1) <= tol:
            vs.append(((ln.x1 + ln.x2) / 2, min(ln.y1, ln.y2), max(ln.y1, ln.y2)))
    H, V = _spans(hs, tol), _spans(vs, tol)
    ys = [y for y, _ in H]
    out = []
    for rotation, (pw, ph) in ((0, (width, height)), (90, (height, width))):
        want = pw / ph
        for i, (xa, va) in enumerate(V):
            for xb, vb in V[i + 1:]:
                w = xb - xa
                if w < 0.05 * size:
                    continue
                h_want = w / want
                slack = max(3 * tol, 0.01 * h_want)
                for ya, ha in H:
                    k0 = bisect.bisect_left(ys, ya + h_want - slack)
                    k1 = bisect.bisect_right(ys, ya + h_want + slack)
                    for yb, hb in H[k0:k1]:
                        h = yb - ya
                        cov = [_covered(ha, xa, xb), _covered(hb, xa, xb), _covered(va, ya, yb), _covered(vb, ya, yb)]
                        if min(cov) < min_coverage:
                            continue
                        scale = (w / pw + h / ph) / 2
                        # rotation 90: the part's x runs up the sheet and its y to the left, so its (0, 0) is lower right
                        origin = (xa, ya) if rotation == 0 else (xb, ya)
                        out.append({"origin": [round(origin[0], 4), round(origin[1], 4)], "scale": round(scale, 7),
                                    "rotation": rotation, "box_on_sheet": [round(v, 4) for v in (xa, ya, xb, yb)],
                                    "edges_drawn": [round(c, 2) for c in cov], "_score": (round(min(cov), 1), w * h)})
    out.sort(key=lambda c: c["_score"], reverse=True)
    best = []
    for c in out:  # drop near-duplicates (the same box found through doubled lines)
        if all(max(abs(a - b) for a, b in zip(c["box_on_sheet"], k["box_on_sheet"])) > 5 * tol for k in best):
            best.append(c)
    for c in best:
        del c["_score"]
    return best[:5]


def scale_ratio_text(scale_sheet_per_unit: float, mm_per_unit: float) -> str:
    """The drawing scale as drafters write it, e.g. '1:7.42'."""
    r = scale_sheet_per_unit / mm_per_unit
    return f"1:{1 / r:.3g}" if r < 1 else f"{r:.3g}:1" if not math.isclose(r, 1) else "1:1"
