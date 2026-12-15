"""Reading a drawing file into sheet primitives: lines, arcs, circles and text, with styles.

Sheet coordinates: origin at the lower-left corner of the sheet as displayed (page rotation
applied), x to the right, y up. Units are millimetres for PDFs and pixels for images.

PDF has no circle or arc operator: CAD exporters write them as cubic Bézier curves. They are
fitted back to exact arcs here, using the tangents at each segment's ends, which every Bézier
arc approximation matches exactly.
"""

from __future__ import annotations

import hashlib
import itertools
import math
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import cached_property, lru_cache
from pathlib import Path

import numpy as np
from PIL import Image

from pdfminer.converter import PDFLayoutAnalyzer
from pdfminer.pdffont import PDFUnicodeNotDefined
from pdfminer.pdfinterp import PDFPageInterpreter, PDFResourceManager
from pdfminer.pdfpage import PDFPage
from pdfminer.pdftypes import resolve1
from pdfminer.utils import apply_matrix_pt

from .units import MM_PER_PT

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}
DRAWING_EXTENSIONS = IMAGE_EXTENSIONS | {".pdf"}


class Paths:
    """How a path a caller gives maps to a file, and how a file is shown back. Locally, any path on this machine.
    A hosted server (see hosted.py) has its own: paths name files in upload workspaces, and nothing outside them.
    It also limits the drawings it reads, to what its memory can take."""

    max_pdf_pages: int | None = None
    max_image_px: int | None = None

    @staticmethod
    def resolve(path: str | Path) -> Path:
        return Path(path).expanduser().resolve()

    @staticmethod
    def show(path: str | Path) -> str:
        return str(path)


LOCAL = Paths()

# The path rules of the server whose tool is running. A context variable, not a module global, so that a local and
# a hosted server can live in one process (the tests have both) without one changing what the other's paths mean.
_PATHS: ContextVar[Paths] = ContextVar("eisen_paths", default=LOCAL)


def current_paths() -> Paths:
    return _PATHS.get()


@contextmanager
def using_paths(paths: Paths) -> Iterator[Paths]:
    """Resolve and show paths with these rules until the block ends."""
    token = _PATHS.set(paths)
    try:
        yield paths
    finally:
        _PATHS.reset(token)


def resolve_path(path: str | Path) -> Path:
    return _PATHS.get().resolve(path)


def show_path(path: str | Path) -> str:
    return _PATHS.get().show(path)

_PDFIUM_LOCK = threading.Lock()  # PDFium is not thread-safe


# ---- primitives -----------------------------------------------------------------------------

@dataclass
class Style:
    width: float  # stroke width, sheet units
    dashed: bool
    stroke: bool
    fill: bool


@dataclass
class Line:
    id: str
    x1: float
    y1: float
    x2: float
    y2: float
    style: Style

    def length(self) -> float:
        return math.hypot(self.x2 - self.x1, self.y2 - self.y1)


@dataclass
class Arc:
    """An arc or, with sweep = 360, a full circle. Angles in degrees, sweep signed (+ = CCW)."""

    id: str
    cx: float
    cy: float
    r: float
    start: float
    sweep: float
    style: Style
    approx: bool = False  # fitted to a polygon (tessellated circle), not to Bézier curves

    @property
    def is_circle(self) -> bool:
        return abs(abs(self.sweep) - 360.0) < 1e-6

    def endpoints(self):
        a0 = math.radians(self.start)
        a1 = math.radians(self.start + self.sweep)
        return (self.cx + self.r * math.cos(a0), self.cy + self.r * math.sin(a0)), (
            self.cx + self.r * math.cos(a1), self.cy + self.r * math.sin(a1))


@dataclass
class Curve:
    """A path that is neither lines nor arcs (spline, ellipse), as a polyline."""

    id: str
    points: list[tuple[float, float]]
    closed: bool
    style: Style


@dataclass
class Text:
    id: str
    text: str
    x: float  # centre of the text
    y: float
    angle: float  # degrees, reading direction, counter-clockwise from +x
    size: float  # character height, sheet units
    bbox: tuple[float, float, float, float]


@dataclass
class Page:
    number: int
    width: float
    height: float
    units: str  # "mm" or "px"
    rotation: int = 0
    lines: list[Line] = field(default_factory=list)
    arcs: list[Arc] = field(default_factory=list)
    curves: list[Curve] = field(default_factory=list)
    texts: list[Text] = field(default_factory=list)
    filled: list[tuple[float, float, float, float]] = field(default_factory=list)  # bboxes of filled-only shapes
    images: int = 0
    undecoded_chars: int = 0

    @property
    def has_vectors(self) -> bool:
        return bool(self.lines or self.arcs or self.curves)

    @cached_property
    def coordinate_grid(self) -> float | None:
        """The step the page's coordinates are rounded to, in sheet units, or None if they are exact.

        Plotter-style PDF exports (AutoCAD's "DWG To PDF" among them) round every coordinate to a
        device grid, often 600 dpi: 0.0423 mm on the sheet, so the drawn geometry is no more precise
        than that. Found from line end points: differences between coordinates are whole multiples
        of the grid. The coarsest grid that fits is the true one."""
        if self.units != "mm" or len(self.lines) < 20:
            return None
        rng = np.random.default_rng(0)
        axes = []
        for coords in ([v for ln in self.lines for v in (ln.x1, ln.x2)], [v for ln in self.lines for v in (ln.y1, ln.y2)]):
            c = np.unique(np.round(np.asarray(coords), 6))
            if len(c) < 10:
                return None
            if len(c) > 4000:
                c = rng.choice(c, 4000, replace=False)
            axes.append(c - c[0])
        # device resolutions; 254 and 1016 dpi are left out because they are round millimetres (0.1, 0.025 mm),
        # the grid an exact drawing dimensioned in round numbers is on anyway
        for dpi in (72, 100, 150, 200, 300, 360, 400, 600, 720, 1200, 2400, 4800):
            step = 25.4 / dpi
            fits = True
            for d in axes:
                f = np.mod(d / step, 1.0)
                if np.mean(np.minimum(f, 1.0 - f) < 0.06) < 0.9:  # an exact drawing scores about 0.12
                    fits = False
                    break
            if fits:
                return step
        return None

    @cached_property
    def text_strokes(self) -> set[str]:
        """Ids of lines that are strokes of text drawn as lines (exploded or SHX text): small clusters of
        short lines joined end to end, apart from the drawing's geometry."""
        short = [ln for ln in self.lines if ln.length() < 4.0]
        if len(short) < 50:
            return set()
        parent = list(range(len(short)))

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        first: dict = {}
        for i, ln in enumerate(short):
            for p in ((ln.x1, ln.y1), (ln.x2, ln.y2)):
                k = (round(p[0], 3), round(p[1], 3))
                if k in first:
                    parent[find(i)] = find(first[k])
                else:
                    first[k] = i
        groups: dict = {}
        for i in range(len(short)):
            groups.setdefault(find(i), []).append(short[i])
        # a short edge of the part meets the long lines of its outline; glyph strokes meet nothing
        long_ends = {(round(p[0], 3), round(p[1], 3)) for ln in self.lines if ln.length() >= 4.0
                     for p in ((ln.x1, ln.y1), (ln.x2, ln.y2))}
        out = set()
        for g in groups.values():
            if any((round(p[0], 3), round(p[1], 3)) in long_ends for ln in g for p in ((ln.x1, ln.y1), (ln.x2, ln.y2))):
                continue
            xs = [v for ln in g for v in (ln.x1, ln.x2)]
            ys = [v for ln in g for v in (ln.y1, ln.y2)]
            if math.hypot(max(xs) - min(xs), max(ys) - min(ys)) <= 8.0:
                out.update(ln.id for ln in g)
        return out

    @property
    def stroked_text(self) -> bool:
        """The text (dimensions included) is drawn as line strokes: there is no text layer to check printed values against."""
        return len(self.text_strokes) >= 200

    def text_by_id(self, tid: str) -> Text | None:
        for t in self.texts:
            if t.id == tid:
                return t
        return None


@dataclass
class Sheet:
    path: Path
    kind: str  # "pdf" or "image"
    sha256: str
    pages: list[Page]

    def page(self, number: int) -> Page:
        if not 1 <= number <= len(self.pages):
            raise ValueError(f"{self.path.name} has {len(self.pages)} page(s); page {number} does not exist")
        return self.pages[number - 1]


# ---- loading ----------------------------------------------------------------------------------

def load_sheet(path: str | Path) -> Sheet:
    p = resolve_path(path)
    if not p.exists():
        raise FileNotFoundError(f"No such drawing: {show_path(p)}")
    st = p.stat()
    limits = current_paths()
    return _load_cached(str(p), st.st_mtime_ns, st.st_size, limits.max_pdf_pages, limits.max_image_px)


@lru_cache(maxsize=16)
def _load_cached(path: str, _mtime: int, _size: int, max_pages: int | None = None, max_px: int | None = None) -> Sheet:
    p = Path(path)
    data = p.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    ext = p.suffix.lower()
    if ext in IMAGE_EXTENSIONS:
        with Image.open(p) as im:
            w, h = im.size
        if max_px and w * h > max_px:
            raise ValueError(f"{p.name} is {w} × {h} pixels, over the {max_px / 1e6:g} million this server reads: "
                             "scan or export it at a lower resolution (200 dpi is plenty for reading)")
        return Sheet(p, "image", digest, [Page(1, float(w), float(h), "px")])
    if ext != ".pdf":
        raise ValueError(f"Unsupported drawing type '{ext}'. Supported: PDF and images ({', '.join(sorted(IMAGE_EXTENSIONS))})")
    return Sheet(p, "pdf", digest, _load_pdf(p, max_pages))


def _load_pdf(path: Path, max_pages: int | None = None) -> list[Page]:
    pages = []
    with open(path, "rb") as fh:
        rsrc = PDFResourceManager()
        found = list(itertools.islice(PDFPage.get_pages(fh), max_pages + 1 if max_pages else None))  # pages, not parsed yet
        if max_pages and len(found) > max_pages:
            raise ValueError(f"{path.name} has more than {max_pages} pages, the most this server reads: split it")
        for i, pdfpage in enumerate(found, start=1):
            rec = _Recorder(rsrc)
            PDFPageInterpreter(rsrc, rec).process_page(pdfpage)
            pages.append(rec.build_page(i, int(pdfpage.rotate or 0) % 360))
    if not pages:
        raise ValueError(f"{path.name} has no pages")
    return pages


def _is_dashed(dash) -> bool:
    if not dash:
        return False
    try:
        arr = resolve1(dash[0])
        vals = [float(resolve1(v)) for v in (arr or [])]
    except (TypeError, ValueError):
        return False
    return any(v > 0 for v in vals)


class _Recorder(PDFLayoutAnalyzer):
    """Collects raw paths and characters with their full transforms."""

    def __init__(self, rsrcmgr):
        super().__init__(rsrcmgr, pageno=1, laparams=None)
        self.paths: list = []
        self.chars: list = []
        self.images = 0
        self.undecoded = 0
        self.crop = (0.0, 0.0, 612.0, 792.0)

    def begin_page(self, page, ctm):
        super().begin_page(page, ctm)
        x0, y0, x1, y1 = page.cropbox
        pts = [apply_matrix_pt(ctm, (x, y)) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        self.crop = (min(xs), min(ys), max(xs), max(ys))

    def render_image(self, name, stream):
        self.images += 1

    def paint_path(self, gstate, stroke, fill, evenodd, path):
        ctm = self.ctm
        # pdfminer already scales the line width by the CTM in force when `w` was set (pdfinterp.do_w),
        # so it is in device units here. tests/test_sheet.py checks this on a page drawn through a 0.24 CTM.
        style = (float(gstate.linewidth or 0), _is_dashed(gstate.dash), bool(stroke), bool(fill))
        subpaths = []
        segs: list = []
        cur = start = None
        closed = False

        def T(x, y):
            return apply_matrix_pt(ctm, (float(x), float(y)))

        for op in path:
            name, args = op[0], op[1:]
            if name == "m":
                if segs:
                    subpaths.append((segs, closed))
                segs, closed = [], False
                cur = start = T(args[0], args[1])
            elif cur is None:
                continue
            elif name == "l":
                p = T(args[0], args[1])
                segs.append(("L", cur, p))
                cur = p
            elif name == "c":
                c1, c2, p = T(args[0], args[1]), T(args[2], args[3]), T(args[4], args[5])
                segs.append(("C", cur, c1, c2, p))
                cur = p
            elif name == "v":
                c2, p = T(args[0], args[1]), T(args[2], args[3])
                segs.append(("C", cur, cur, c2, p))
                cur = p
            elif name == "y":
                c1, p = T(args[0], args[1]), T(args[2], args[3])
                segs.append(("C", cur, c1, p, p))
                cur = p
            elif name == "h":
                if cur != start and start is not None:
                    segs.append(("L", cur, start))
                cur = start
                closed = True
        if segs:
            subpaths.append((segs, closed))
        if subpaths:
            self.paths.append((subpaths, style))

    def render_char(self, matrix, font, fontsize, scaling, rise, cid, ncs, graphicstate):
        try:
            text = font.to_unichr(cid)
        except PDFUnicodeNotDefined:
            text = "�"
            self.undecoded += 1
        adv = font.char_width(cid) * fontsize * scaling
        a, b, c, d, _, _ = matrix
        origin = apply_matrix_pt(matrix, (0.0, rise))
        self.chars.append((text, origin, (adv * a, adv * b), (fontsize * c, fontsize * d)))
        return adv

    # ---- conversion to sheet primitives ----
    def build_page(self, number: int, rotation: int) -> Page:
        cx0, cy0, cx1, cy1 = self.crop

        def S(p):  # device points -> sheet mm
            return ((p[0] - cx0) * MM_PER_PT, (p[1] - cy0) * MM_PER_PT)

        page = Page(number, (cx1 - cx0) * MM_PER_PT, (cy1 - cy0) * MM_PER_PT, "mm", rotation,
                    images=self.images, undecoded_chars=self.undecoded)
        n_line = n_arc = n_curve = 0
        for subpaths, (lw, dashed, stroke, fill) in self.paths:
            style = Style(lw * MM_PER_PT, dashed, stroke, fill)
            if fill and not stroke:
                pts = [S(q) for segs, _ in subpaths for s in segs for q in s[1:]]
                xs, ys = [q[0] for q in pts], [q[1] for q in pts]
                page.filled.append((min(xs), min(ys), max(xs), max(ys)))
                continue
            for segs, closed in subpaths:
                sheet_segs = [(s[0],) + tuple(S(q) for q in s[1:]) for s in segs]
                for prim in _segments_to_primitives(sheet_segs, closed, style):
                    if isinstance(prim, Line):
                        n_line += 1
                        prim.id = f"p{number}:L{n_line}"
                        page.lines.append(prim)
                    elif isinstance(prim, Arc):
                        n_arc += 1
                        prim.id = f"p{number}:A{n_arc}"
                        page.arcs.append(prim)
                    else:
                        n_curve += 1
                        prim.id = f"p{number}:K{n_curve}"
                        page.curves.append(prim)
        page.texts = _group_text(self.chars, number, S)
        _loops_to_circles(page)
        return page


# ---- path fitting -------------------------------------------------------------------------------

def _bez(p0, c1, c2, p3, t):
    u = 1 - t
    return (u ** 3 * p0[0] + 3 * u * u * t * c1[0] + 3 * u * t * t * c2[0] + t ** 3 * p3[0],
            u ** 3 * p0[1] + 3 * u * u * t * c1[1] + 3 * u * t * t * c2[1] + t ** 3 * p3[1])


def _dist(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _point_line_dist(p, a, b):
    L = _dist(a, b)
    if L < 1e-12:
        return _dist(p, a)
    return abs((b[0] - a[0]) * (a[1] - p[1]) - (a[0] - p[0]) * (b[1] - a[1])) / L


def _fit_bezier(p0, c1, c2, p3, abs_tol=0.002, rel_tol=6e-4):
    """Classify one cubic Bézier as ('line',) or ('arc', cx, cy, r, a0, sweep) or None."""
    chord = _dist(p0, p3)
    if chord < 1e-9:
        return None
    if _point_line_dist(c1, p0, p3) < abs_tol and _point_line_dist(c2, p0, p3) < abs_tol:
        return ("line",)
    t0 = (c1[0] - p0[0], c1[1] - p0[1]) if _dist(c1, p0) > 1e-9 else (c2[0] - p0[0], c2[1] - p0[1])
    t1 = (p3[0] - c2[0], p3[1] - c2[1]) if _dist(c2, p3) > 1e-9 else (p3[0] - c1[0], p3[1] - c1[1])
    n0 = (-t0[1], t0[0])
    n1 = (-t1[1], t1[0])
    det = n0[0] * (-n1[1]) - (-n1[0]) * n0[1]
    if abs(det) > 1e-9 * math.hypot(*n0) * math.hypot(*n1):
        dx, dy = p3[0] - p0[0], p3[1] - p0[1]
        a = (dx * (-n1[1]) - (-n1[0]) * dy) / det
        cx, cy = p0[0] + a * n0[0], p0[1] + a * n0[1]
    else:  # tangents parallel: circumcircle through start, middle, end
        m = _bez(p0, c1, c2, p3, 0.5)
        circ = _circumcenter(p0, m, p3)
        if circ is None:
            return None
        cx, cy = circ
    r0, r1 = _dist(p0, (cx, cy)), _dist(p3, (cx, cy))
    r = (r0 + r1) / 2
    tol = max(abs_tol, rel_tol * r)
    if abs(r0 - r1) > tol:
        return None
    for t in (0.25, 0.5, 0.75):
        if abs(_dist(_bez(p0, c1, c2, p3, t), (cx, cy)) - r) > tol:
            return None
    ccw = (p0[0] - cx) * t0[1] - (p0[1] - cy) * t0[0] > 0
    a0 = math.atan2(p0[1] - cy, p0[0] - cx)
    a1 = math.atan2(p3[1] - cy, p3[0] - cx)
    sweep = (a1 - a0) % (2 * math.pi) if ccw else -((a0 - a1) % (2 * math.pi))
    if abs(sweep) < 1e-9:
        return None
    return ("arc", cx, cy, r, a0, sweep)


def _circumcenter(a, b, c):
    d = 2 * (a[0] * (b[1] - c[1]) + b[0] * (c[1] - a[1]) + c[0] * (a[1] - b[1]))
    if abs(d) < 1e-12:
        return None
    ux = ((a[0] ** 2 + a[1] ** 2) * (b[1] - c[1]) + (b[0] ** 2 + b[1] ** 2) * (c[1] - a[1]) + (c[0] ** 2 + c[1] ** 2) * (a[1] - b[1])) / d
    uy = ((a[0] ** 2 + a[1] ** 2) * (c[0] - b[0]) + (b[0] ** 2 + b[1] ** 2) * (a[0] - c[0]) + (c[0] ** 2 + c[1] ** 2) * (b[0] - a[0])) / d
    return ux, uy


def _segments_to_primitives(segs, closed, style):
    """Turn one subpath into lines, arcs (merged, circles detected) and leftover curves."""
    items = []  # ("L", p0, p1) | ("A", cx, cy, r, a0, sweep) | ("K", [points])
    for s in segs:
        if s[0] == "L":
            if _dist(s[1], s[2]) > 1e-9:
                items.append(("L", s[1], s[2]))
            continue
        _, p0, c1, c2, p3 = s
        fit = _fit_bezier(p0, c1, c2, p3)
        if fit is None:
            items.append(("K", [_bez(p0, c1, c2, p3, t / 16) for t in range(17)]))
        elif fit[0] == "line":
            items.append(("L", p0, p3))
        else:
            items.append(("A",) + fit[1:])

    # merge consecutive arcs on the same circle
    merged = []
    for it in items:
        if it[0] == "A" and merged and merged[-1][0] == "A":
            _, cx, cy, r, a0, sw = merged[-1]
            _, cx2, cy2, r2, _, sw2 = it
            tol = max(0.002, 1e-3 * r)
            if math.hypot(cx - cx2, cy - cy2) < tol and abs(r - r2) < tol and (sw > 0) == (sw2 > 0):
                merged[-1] = ("A", (cx + cx2) / 2, (cy + cy2) / 2, (r + r2) / 2, a0, sw + sw2)
                continue
        merged.append(it)
    # a closed path that starts and ends with arcs of the same circle
    if len(merged) > 1 and merged[0][0] == "A" and merged[-1][0] == "A":
        _, cx, cy, r, a0, sw = merged[-1]
        _, cx2, cy2, r2, a02, sw2 = merged[0]
        tol = max(0.002, 1e-3 * r)
        if math.hypot(cx - cx2, cy - cy2) < tol and abs(r - r2) < tol and (sw > 0) == (sw2 > 0):
            merged = [("A", (cx + cx2) / 2, (cy + cy2) / 2, (r + r2) / 2, a0, sw + sw2)] + merged[1:-1]

    lines_only = [m for m in merged if m[0] == "L"]
    if closed and len(lines_only) == len(merged) and len(merged) >= 12:
        circ = _polygon_circle([m[1] for m in merged])
        if circ:
            return [Arc("", circ[0], circ[1], circ[2], 0.0, 360.0, style, approx=True)]

    out = []
    for m in merged:
        if m[0] == "L":
            out.append(Line("", m[1][0], m[1][1], m[2][0], m[2][1], style))
        elif m[0] == "A":
            _, cx, cy, r, a0, sw = m
            if abs(sw) >= 2 * math.pi - 1e-6:
                out.append(Arc("", cx, cy, r, 0.0, 360.0, style))
            else:
                out.append(Arc("", cx, cy, r, math.degrees(a0), math.degrees(sw), style))
        else:
            out.append(Curve("", m[1], False, style))
    return _merge_collinear(out)


def _polygon_circle(pts):
    """A closed polygon with many vertices on one circle is a tessellated circle."""
    arr = np.array(pts)
    c = arr.mean(axis=0)
    r = np.hypot(arr[:, 0] - c[0], arr[:, 1] - c[1])
    if r.mean() <= 0 or (r.max() - r.min()) > 0.005 * r.mean():
        return None
    seg = np.hypot(*(np.roll(arr, -1, axis=0) - arr).T)
    if seg.max() > 1.5 * seg.min():
        return None
    return float(c[0]), float(c[1]), float(r.mean())


def _merge_collinear(prims):
    out = []
    for p in prims:
        if isinstance(p, Line) and out and isinstance(out[-1], Line):
            q = out[-1]
            if _dist((q.x2, q.y2), (p.x1, p.y1)) < 1e-9:
                d1 = (q.x2 - q.x1, q.y2 - q.y1)
                d2 = (p.x2 - p.x1, p.y2 - p.y1)
                cross = d1[0] * d2[1] - d1[1] * d2[0]
                if abs(cross) < 1e-9 * math.hypot(*d1) * math.hypot(*d2) and d1[0] * d2[0] + d1[1] * d2[1] > 0:
                    out[-1] = Line("", q.x1, q.y1, p.x2, p.y2, q.style)
                    continue
        out.append(p)
    return out


def _key(p) -> tuple[float, float]:
    return (round(p[0], 3), round(p[1], 3))


def _loops_to_circles(page: Page):
    """Holes some exporters write as many separate short lines, not one closed path: chain lines that
    meet end to end into closed loops and turn the round ones into circles. The radius may vary by two
    steps of the page's coordinate grid, since each vertex is rounded to it."""
    lines = page.lines
    if len(lines) < 8:
        return
    at: dict = {}
    for i, ln in enumerate(lines):
        if ln.length() < 5.0:
            at.setdefault(_key((ln.x1, ln.y1)), []).append(i)
            at.setdefault(_key((ln.x2, ln.y2)), []).append(i)
    grid = page.coordinate_grid or 0.0
    used: set[int] = set()
    circles = []
    for i0 in {i for ids in at.values() for i in ids}:
        if i0 in used:
            continue
        chain, verts = [i0], [_key((lines[i0].x1, lines[i0].y1))]
        cur, node = i0, _key((lines[i0].x2, lines[i0].y2))
        while node != verts[0] and len(chain) <= 400:
            nxt = [j for j in at.get(node, []) if j != cur]
            if len(at.get(node, [])) != 2 or not nxt or nxt[0] in used:
                break
            cur = nxt[0]
            verts.append(node)
            chain.append(cur)
            ln = lines[cur]
            a, b = _key((ln.x1, ln.y1)), _key((ln.x2, ln.y2))
            node = b if a == node else a
        if node != verts[0] or len(chain) < 8 or len({round(lines[j].style.width, 4) for j in chain}) != 1:
            continue
        arr = np.array(verts)
        c = arr.mean(axis=0)
        r = np.hypot(arr[:, 0] - c[0], arr[:, 1] - c[1])
        seg = np.array([lines[j].length() for j in chain])
        if r.mean() <= 0 or r.max() - r.min() > max(0.005 * r.mean(), 2 * grid) or seg.max() > 1.6 * seg.min():
            continue
        used.update(chain)
        circles.append(Arc("", float(c[0]), float(c[1]), float(r.mean()), 0.0, 360.0, lines[i0].style, approx=True))
    if not circles:
        return
    page.lines = [ln for i, ln in enumerate(lines) if i not in used]
    n = len(page.arcs)
    for k, arc in enumerate(sorted(circles, key=lambda a: (round(a.cx, 3), round(a.cy, 3)))):
        arc.id = f"p{page.number}:A{n + k + 1}"
        page.arcs.append(arc)


# ---- text grouping --------------------------------------------------------------------------------

def _group_text(chars, page_number, S) -> list[Text]:
    """Group characters into text items along their own baseline, at any angle."""
    recs = []
    for text, origin, adv, up in chars:
        size = math.hypot(*up)
        if size <= 0:
            continue
        angle = math.degrees(math.atan2(adv[1], adv[0])) if math.hypot(*adv) > 1e-9 else math.degrees(math.atan2(-up[0], up[1]))
        recs.append((text, origin, adv, up, size, angle))
    # bucket by angle
    buckets: dict[int, list] = {}
    for r in recs:
        buckets.setdefault(int(round(r[5])) % 360, []).append(r)
    items = []
    for ang, group in buckets.items():
        a = math.radians(ang)
        u = (math.cos(a), math.sin(a))
        v = (-math.sin(a), math.cos(a))
        proj = []
        for r in group:
            s = r[1][0] * u[0] + r[1][1] * u[1]
            t = r[1][0] * v[0] + r[1][1] * v[1]
            proj.append((t, s, r))
        proj.sort(key=lambda q: (q[0], q[1]))
        # lines: same baseline offset
        lines: list[list] = []
        for q in proj:
            if lines and abs(q[0] - lines[-1][-1][0]) <= 0.25 * q[2][4]:
                lines[-1].append(q)
            else:
                lines.append([q])
        for ln in lines:
            ln.sort(key=lambda q: q[1])
            run = [ln[0]]
            for q in ln[1:]:
                prev = run[-1]
                prev_end = prev[1] + math.hypot(*prev[2][2])
                gap = q[1] - prev_end
                if gap > 1.2 * q[2][4]:
                    items.append(_make_text(run, u, v, S))
                    run = [q]
                else:
                    run.append(q)
            items.append(_make_text(run, u, v, S))
    # reading order: top to bottom, then left to right
    items.sort(key=lambda t: (-round(t.y, 0), t.x))
    for i, t in enumerate(items, start=1):
        t.id = f"p{page_number}:T{i}"
    return items


def _make_text(run, u, v, S) -> Text:
    parts = []
    prev_end = None
    for t, s, r in run:
        ch = r[0]
        if prev_end is not None and s - prev_end > 0.25 * r[4] and not (parts and parts[-1].endswith(" ")) and ch != " ":
            parts.append(" ")
        parts.append(ch)
        prev_end = s + math.hypot(*r[2])
    text = "".join(parts).strip()
    size = float(np.median([r[4] for _, _, r in run]))
    corners = []
    for _, _, r in run:
        o, adv, up = r[1], r[2], r[3]
        cap = (up[0] * 0.72, up[1] * 0.72)
        for p in (o, (o[0] + adv[0], o[1] + adv[1]), (o[0] + cap[0], o[1] + cap[1]), (o[0] + adv[0] + cap[0], o[1] + adv[1] + cap[1])):
            corners.append(S(p))
    xs, ys = [c[0] for c in corners], [c[1] for c in corners]
    angle = math.degrees(math.atan2(u[1], u[0]))
    angle = (angle + 180) % 360 - 180
    return Text("", text, (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, round(angle, 1), size * MM_PER_PT,
                (min(xs), min(ys), max(xs), max(ys)))


# ---- rendering ----------------------------------------------------------------------------------------

@dataclass
class Render:
    image: Image.Image
    region: tuple[float, float, float, float]  # sheet units
    px_per_unit: float

    def to_px(self, pts: np.ndarray) -> np.ndarray:
        x0, _, _, y1 = self.region
        return np.column_stack([(pts[:, 0] - x0) * self.px_per_unit, (y1 - pts[:, 1]) * self.px_per_unit])


def render(sheet: Sheet, page_number: int = 1, region=None, max_px: int = 1600, px_per_unit: float | None = None,
           grayscale: bool = False) -> Render:
    """Render part of a sheet. region = (x0, y0, x1, y1) in sheet units; None = the whole sheet."""
    page = sheet.page(page_number)
    if region is None:
        region = (0.0, 0.0, page.width, page.height)
    x0, y0, x1, y1 = region
    x0, x1 = max(0.0, min(x0, x1)), min(page.width, max(x0, x1))
    y0, y1 = max(0.0, min(y0, y1)), min(page.height, max(y0, y1))
    if x1 - x0 <= 0 or y1 - y0 <= 0:
        raise ValueError("The region is empty or outside the sheet")
    if px_per_unit is None:
        px_per_unit = max_px / max(x1 - x0, y1 - y0)
    if sheet.kind == "image":
        with Image.open(sheet.path) as im:
            im = im.convert("L" if grayscale else "RGB")
            crop = im.crop((int(math.floor(x0)), int(math.floor(page.height - y1)), int(math.ceil(x1)), int(math.ceil(page.height - y0))))
        x0, x1 = math.floor(x0), math.ceil(x1)
        y0, y1 = page.height - math.ceil(page.height - y0), page.height - math.floor(page.height - y1)
        if abs(px_per_unit - 1.0) > 1e-9:
            crop = crop.resize((max(1, round(crop.width * px_per_unit)), max(1, round(crop.height * px_per_unit))), Image.LANCZOS)
        return Render(crop, (x0, y0, x1, y1), px_per_unit)

    import pypdfium2 as pdfium

    scale = px_per_unit * MM_PER_PT  # pixels per PDF point
    with _PDFIUM_LOCK:
        doc = pdfium.PdfDocument(str(sheet.path))
        try:
            pg = doc[page_number - 1]
            wpt, hpt = pg.get_size()
            crop = (x0 / MM_PER_PT, y0 / MM_PER_PT, max(0.0, wpt - x1 / MM_PER_PT), max(0.0, hpt - y1 / MM_PER_PT))
            bitmap = pg.render(scale=scale, crop=crop, grayscale=grayscale)
            img = bitmap.to_pil().convert("L" if grayscale else "RGB")
        finally:
            doc.close()
    # PDFium rounds the bitmap size; use the scale it actually rendered at so overlays stay aligned.
    return Render(img, (x0, y0, x1, y1), img.width / (x1 - x0))


# ---- summaries ----------------------------------------------------------------------------------------

_FORMATS = {
    "A0": (841, 1189), "A1": (594, 841), "A2": (420, 594), "A3": (297, 420), "A4": (210, 297),
    "ANSI A (Letter)": (215.9, 279.4), "ANSI B (Tabloid)": (279.4, 431.8), "ANSI C": (431.8, 558.8),
    "ANSI D": (558.8, 863.6), "ANSI E": (863.6, 1117.6), "Legal": (215.9, 355.6),
}


def sheet_format(w_mm: float, h_mm: float) -> str:
    a, b = sorted((w_mm, h_mm))
    for name, (fa, fb) in _FORMATS.items():
        if abs(a - fa) < 3 and abs(b - fb) < 3:
            return f"{name} {'landscape' if w_mm > h_mm else 'portrait'}"
    return f"custom {w_mm:.1f} × {h_mm:.1f} mm"


def width_histogram(page: Page, top: int = 5) -> list[dict]:
    counts: dict[float, int] = {}
    for prim in [*page.lines, *page.arcs, *page.curves]:
        w = round(prim.style.width, 2)
        counts[w] = counts.get(w, 0) + 1
    return [{"width": w, "count": c} for w, c in sorted(counts.items(), key=lambda kv: -kv[1])[:top]]
