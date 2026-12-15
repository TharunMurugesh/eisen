"""MCP server: an LLM reads drawings with these tools; deterministic code checks the reading and writes files.

Run with `eisen-mcp` (stdio) or `eisen-mcp --http` (streamable HTTP, for clients that connect by URL). Drawings and crops returned by these tools go into the model's context.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import io
import json
import logging
import math
import os
import sys
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import anyio
import numpy as np
from PIL import Image as PILImage
from PIL import ImageDraw, ImageFont

from mcp.server.apps import Apps
from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent

from . import __version__
from .dxf import PROFILES, dxf_filename, write_dxf
from .geometry import part_contours, to_sheet_fn
from .report import part_report_md, write_job_csv
from .schema import Part, PartInfo
from . import download_view, hosted, sheet
from .sheet import DRAWING_EXTENSIONS, Arc, Line, Render, load_sheet, render, resolve_path, sheet_format, show_path, width_histogram
from .placement import find_view, scale_ratio_text
from .units import mm_per_unit, scale_hints, unit_hints
from .validate import check_part as run_checks
from .validate import contours_for_export

INSTRUCTIONS = """\
Eisen turns sheet metal drawings (PDF or image) into a verified part description (MDF JSON) and a nesting-ready DXF.
You read the drawing; the tools measure, check and write the files. Never guess a number: every value must come from the drawing.

For each drawing:
1. open_drawing(path): sheet size, primitive counts, unit and scale hints, and an overview image.
2. Read the title block and notes (part id, revision, material, thickness, units, scale, mass). get_text gives exact strings with ids;
   view_region zooms in (its blue grid is in sheet coordinates).
3. Find the flat view. get_geometry(region) lists drawn lines and circles in sheet coordinates; the thickest solid lines are the outline.
   Set source.view.origin to the sheet position of the outline's lower-left corner, and source.view.scale to sheet units per part unit
   (PDF in mm: 1 at 1:1, 0.5 at 1:2; an inch part at 1:1 is 25.4; images: pixels per part unit, measured from a known dimension).
   On a PDF, place_view(path, width, height, region) finds both from the outline's printed size; check_part refines them.
4. Write the part. Origin at the outline's lower-left corner, x right, y up. Features: circle (x, y, d), slot (x, y, length, width,
   length_type, angle), rect (centre x, y, width, height, corner_radius, angle), profile (lines and arcs), and pattern: equal copies
   of a circle, slot or rect at a constant pitch (feature = the first copy, count, dx, dy; count2, dx2, dy2 for a grid), so a row of
   holes is one entry, not one per hole. Give every value evidence:
   printed (text_id from get_text, or text when there is no text layer), derived (calc from printed numbers, e.g. "70 - 15"),
   assumed (rule, e.g. symmetric about a drawn centre line, plus calc; always reviewed), scaled (measured; needs a person's approval).
   Slots: if the length's extension lines touch the end-arc centres it is center_to_center; at the tips it is overall.
   Material, thickness or quantity not on the drawing: leave them null and go on to export. Never guess or default them, and
   don't stop to ask: say at the end that the user can add them for the nest.
5. check_part(part): fix every "block" issue (a missing material, thickness or quantity is only "review"). Take DRAWN_MISMATCH and UNEXPLAINED_GEOMETRY seriously: a mismatch means a misread
   value or a wrong placement; unexplained lines inside the part may be a missed feature. It returns a part_ref.
6. overlay_part(part_ref=...): look at the red reading over the drawing.
7. export_dxf(part_ref=...): writes the DXF, the MDF JSON and a review report, then verifies the DXF. Tell the user what is left
   to review: a person approves every part before it is cut. Send the whole part again only after changing it.
One drawn shape for several items of the parts list (one view, "ITEM 4 & 5"): read it once, then export_dxf with items, one
part block per item with only what differs (id, material, thickness, quantity, mass). Several drawings or pages: repeat per part,
then write_job_file with the exported .mdf.json files.
Sheet coordinates: origin at the sheet's lower-left corner, y up; millimetres for PDFs, pixels for images.
"""

@dataclass(frozen=True)
class _Spec:
    fn: Callable[..., Any]
    hosted_only: bool = False       # only a hosted server has it
    shows_downloads: bool = False   # hosted: the download view shows the files it wrote
    app_only: bool = False          # hosted: the download view calls it; the model doesn't see it


# The tools, in the order clients list them. Each is a plain function, callable from Python with its own exceptions;
# create_server registers it on every server it builds.
_TOOLS: list[_Spec] = []


def _tool(**flags: bool):
    def deco(fn):
        _TOOLS.append(_Spec(fn, **flags))
        return fn
    return deco


log = logging.getLogger("eisen")


# ---- helpers ------------------------------------------------------------------------------------------

def _png(img: PILImage.Image) -> Image:
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return Image(data=buf.getvalue(), format="png")


def _font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # very old Pillow
        return ImageFont.load_default()


def _nice_step(span: float) -> float:
    raw = span / 8
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 5, 10):
        if raw <= m * mag:
            return m * mag
    return 10 * mag


def _draw_grid(img: PILImage.Image, rd: Render, units: str) -> PILImage.Image:
    img = img.convert("RGB")
    draw = ImageDraw.Draw(img, "RGBA")
    x0, y0, x1, y1 = rd.region
    step = _nice_step(max(x1 - x0, y1 - y0))
    f = _font(12)
    x = math.ceil(x0 / step) * step
    while x <= x1:
        px = (x - x0) * rd.px_per_unit
        draw.line([(px, 0), (px, img.height)], fill=(60, 120, 255, 70), width=1)
        draw.text((px + 2, 2), f"{x:g}", fill=(30, 80, 220, 255), font=f)
        x += step
    y = math.ceil(y0 / step) * step
    while y <= y1:
        py = (y1 - y) * rd.px_per_unit
        draw.line([(0, py), (img.width, py)], fill=(60, 120, 255, 70), width=1)
        draw.text((2, py + 2), f"{y:g}", fill=(30, 80, 220, 255), font=f)
        y += step
    draw.text((img.width - 70, img.height - 16), f"grid {step:g} {units}", fill=(30, 80, 220, 255), font=f)
    return img


def _region(x0, y0, x1, y1):
    vals = [x0, y0, x1, y1]
    if all(v is None for v in vals):
        return None
    if any(v is None for v in vals):
        raise ValueError("Give all four of x0, y0, x1, y1, or none for the whole sheet")
    return (float(x0), float(y0), float(x1), float(y1))


def _in_region(bbox, region) -> bool:
    if region is None:
        return True
    return not (bbox[2] < region[0] or bbox[0] > region[2] or bbox[3] < region[1] or bbox[1] > region[3])


def _r(v: float, nd: int = 4) -> float:
    return round(float(v), nd)


# Parts that check_part has seen, by content, so overlay_part and export_dxf can take a short reference
# instead of the whole part again. Content-addressed: a changed part gets a new reference.
_CHECKED: "OrderedDict[str, tuple[Part, object]]" = OrderedDict()
_CHECKED_MAX = 64


def _remember(part: Part, report) -> str:
    ref = "part:" + hashlib.sha256(part.model_dump_json().encode()).hexdigest()[:12]
    _CHECKED[ref] = (part, report)
    _CHECKED.move_to_end(ref)
    while len(_CHECKED) > _CHECKED_MAX:
        _CHECKED.popitem(last=False)
    return ref


def _resolve(part: Part | None, part_ref: str | None):
    """The part to work on, and its check report if it is the one check_part saw (None otherwise)."""
    if (part is None) == (part_ref is None):
        raise ValueError("Give either part or part_ref (the reference check_part returned), not both")
    if part_ref is not None:
        if part_ref not in _CHECKED:
            raise ValueError(f"Unknown part_ref '{part_ref}': run check_part on the part again (references last for this "
                             f"server session, {_CHECKED_MAX} parts at most)")
        return _CHECKED[part_ref]
    return part, None


def _drawing_changed(drawn: dict) -> bool:
    try:
        return load_sheet(drawn["file"]).sha256 != drawn["sha256"]
    except (OSError, ValueError):
        return True


def _source_sheet(part: Part):
    if not (part.source and part.source.file):
        raise ValueError("part.source.file is missing: say which drawing this part was read from")
    return load_sheet(part.source.file)


# ---- tools --------------------------------------------------------------------------------------------

@_tool()
def list_drawings(folder: str, recursive: bool = False) -> str:
    """List the drawings (PDF and images) in a folder, for batch work."""
    root = resolve_path(folder)
    if not root.is_dir():
        raise ValueError(f"Not a folder: {show_path(root)}")
    it = root.rglob("*") if recursive else root.iterdir()
    files = sorted(p for p in it if p.is_file() and p.suffix.lower() in DRAWING_EXTENSIONS)
    out = [{"path": show_path(p), "kind": "pdf" if p.suffix.lower() == ".pdf" else "image", "bytes": p.stat().st_size} for p in files]
    return json.dumps({"folder": show_path(root), "count": len(out), "drawings": out}, indent=1)


@_tool()
def open_drawing(path: str) -> list:
    """Open a drawing: sheet size and format, primitive counts per page, line widths, unit and scale hints, and an overview image of page 1."""
    sheet = load_sheet(path)
    pages = []
    all_texts = []
    for pg in sheet.pages[:20]:
        circles = sum(1 for a in pg.arcs if a.is_circle)
        info = {"page": pg.number, "size": [_r(pg.width, 2), _r(pg.height, 2)], "units": pg.units}
        if pg.units == "mm":
            info.update({
                "format": sheet_format(pg.width, pg.height), "rotation": pg.rotation, "lines": len(pg.lines),
                "arcs": len(pg.arcs) - circles, "circles": circles, "other_curves": len(pg.curves),
                "filled_shapes": len(pg.filled), "texts": len(pg.texts), "embedded_images": pg.images,
                "line_widths_mm": width_histogram(pg),
            })
            if pg.undecoded_chars:
                info["undecoded_chars"] = pg.undecoded_chars
            if pg.stroked_text:
                info["text_drawn_as_strokes"] = True
            if pg.coordinate_grid:
                info["coordinate_grid_mm"] = round(pg.coordinate_grid, 5)
        pages.append(info)
        all_texts += [t.text for t in pg.texts]
    notes = []
    if sheet.kind == "image":
        notes.append("Image: no text layer and no vector geometry. Read values visually with view_region; give printed evidence as text. "
                     "Measure the view placement in pixels (the grid in view_region helps); the check compares the reading with the ink.")
    else:
        p1 = sheet.pages[0]
        if not p1.texts and p1.has_vectors:
            notes.append("No text layer: the text is drawn as lines (for example SHX fonts). Read it visually and give printed evidence as text.")
        elif p1.stroked_text:
            notes.append(f"Dimensions are drawn as line strokes ({len(p1.text_strokes)} strokes), not text: the text layer holds only "
                         f"{len(p1.texts)} item(s), such as the title block. Cite those by text_id; read the dimensions visually with "
                         "view_region and give them as printed evidence with text. They can't be checked against a text layer, which "
                         "the check reports once; the drawn geometry still checks them.")
        if not p1.has_vectors and p1.images:
            notes.append("Scanned page: an embedded image, no vectors. Read visually; the check compares the reading with the ink.")
    if len(sheet.pages) > 1:
        notes.append(f"{len(sheet.pages)} pages: usually one part per page. Use page= on the other tools.")
    summary = {
        "file": show_path(sheet.path), "kind": sheet.kind, "sha256": sheet.sha256[:16], "pages": len(sheet.pages),
        "page_info": pages, "unit_hints": unit_hints(all_texts), "scale_hints": scale_hints(all_texts), "notes": notes,
    }
    rd = render(sheet, 1, max_px=1400)
    return [json.dumps(summary, indent=1, ensure_ascii=False), _png(_draw_grid(rd.image, rd, sheet.pages[0].units))]


@_tool()
def view_region(path: str, page: int = 1, x0: float | None = None, y0: float | None = None, x1: float | None = None,
                y1: float | None = None, max_px: int = 1600, grid: bool = True) -> list:
    """Render part of a sheet as an image to read it closely. Region in sheet coordinates (origin lower-left, y up;
    mm for PDFs, pixels for images); omit it for the whole sheet. The blue grid is labelled in sheet coordinates."""
    sheet = load_sheet(path)
    rd = render(sheet, page, _region(x0, y0, x1, y1), max_px=max(200, min(max_px, 2400)))
    img = _draw_grid(rd.image, rd, sheet.page(page).units) if grid else rd.image
    x0r, y0r, x1r, y1r = rd.region
    info = f"page {page}, region x {x0r:g}..{x1r:g}, y {y0r:g}..{y1r:g} ({sheet.page(page).units}); 1 px = {1 / rd.px_per_unit:.4g} {sheet.page(page).units}"
    return [info, _png(img)]


@_tool()
def get_text(path: str, page: int = 1, x0: float | None = None, y0: float | None = None, x1: float | None = None,
             y1: float | None = None, contains: str | None = None, limit: int = 300) -> str:
    """Text items from the PDF's text layer with ids (cite them as evidence text_id), centre position, angle and height.
    Optionally only those in a region or containing a string."""
    sheet = load_sheet(path)
    pg = sheet.page(page)
    region = _region(x0, y0, x1, y1)
    items = [t for t in pg.texts if _in_region(t.bbox, region) and (not contains or contains.lower() in t.text.lower())]
    head = {"page": page, "units": pg.units, "total_on_page": len(pg.texts), "returned": min(len(items), limit)}
    if sheet.kind == "image" or not pg.texts:
        head["note"] = "No text layer here. Read the text visually with view_region and give printed evidence as text."
    elif pg.stroked_text:
        head["note"] = ("Most text here, the dimensions included, is drawn as line strokes and is not in this list. Read it visually "
                        "with view_region and give printed evidence as text.")
    lines = [json.dumps(head)]
    for t in items[:limit]:
        lines.append(json.dumps({"id": t.id, "text": t.text, "x": _r(t.x, 2), "y": _r(t.y, 2), "angle": t.angle, "size": _r(t.size, 2)},
                                ensure_ascii=False))
    if len(items) > limit:
        lines.append(json.dumps({"truncated": len(items) - limit, "hint": "narrow the region or use contains"}))
    return "\n".join(lines)


@_tool()
def get_geometry(path: str, page: int = 1, x0: float | None = None, y0: float | None = None, x1: float | None = None,
                 y1: float | None = None, solid_only: bool = False, min_length: float = 0.0, min_width: float = 0.0,
                 limit: int = 300) -> str:
    """Drawn lines, arcs and circles (Bézier curves already fitted to exact arcs) in sheet coordinates, with stroke width
    and dash flag. Thickest first, then longest. Narrow with a region, solid_only, min_length or min_width."""
    sheet = load_sheet(path)
    pg = sheet.page(page)
    if sheet.kind == "image" or not pg.has_vectors:
        return json.dumps({"page": page, "note": "No vector geometry here (image or scan). Use view_region and measure visually."})
    region = _region(x0, y0, x1, y1)
    rows = []
    for ln in pg.lines:
        bb = (min(ln.x1, ln.x2), min(ln.y1, ln.y2), max(ln.x1, ln.x2), max(ln.y1, ln.y2))
        if not _in_region(bb, region) or ln.length() < min_length:
            continue
        rows.append((ln.style.width, ln.length(), {"id": ln.id, "type": "line", "x1": _r(ln.x1), "y1": _r(ln.y1), "x2": _r(ln.x2),
                                                   "y2": _r(ln.y2), "len": _r(ln.length(), 3), "w": _r(ln.style.width, 3), "dashed": ln.style.dashed}))
    for a in pg.arcs:
        bb = (a.cx - a.r, a.cy - a.r, a.cx + a.r, a.cy + a.r)
        length = abs(math.radians(a.sweep)) * a.r
        if not _in_region(bb, region) or length < min_length:
            continue
        row = {"id": a.id, "type": "circle" if a.is_circle else "arc", "cx": _r(a.cx), "cy": _r(a.cy), "r": _r(a.r),
               "d": _r(2 * a.r)} if a.is_circle else {"id": a.id, "type": "arc", "cx": _r(a.cx), "cy": _r(a.cy), "r": _r(a.r),
                                                      "start": _r(a.start, 3), "sweep": _r(a.sweep, 3)}
        row.update({"w": _r(a.style.width, 3), "dashed": a.style.dashed})
        if a.approx:
            row["from_polygon"] = True
        rows.append((a.style.width, length, row))
    for cv in pg.curves:
        xs, ys = [p[0] for p in cv.points], [p[1] for p in cv.points]
        bb = (min(xs), min(ys), max(xs), max(ys))
        if not _in_region(bb, region):
            continue
        rows.append((cv.style.width, 0.0, {"id": cv.id, "type": "curve", "bbox": [_r(v) for v in bb], "points": len(cv.points),
                                           "w": _r(cv.style.width, 3), "dashed": cv.style.dashed}))
    rows = [r for r in rows if r[0] >= min_width and (not solid_only or not r[2]["dashed"])]
    rows.sort(key=lambda r: (-round(r[0], 3), -r[1]))
    head = {"page": page, "units": pg.units, "matching": len(rows), "returned": min(len(rows), limit)}
    out = [json.dumps(head)] + [json.dumps(r[2]) for r in rows[:limit]]
    if len(rows) > limit:
        out.append(json.dumps({"truncated": len(rows) - limit, "hint": "narrow the region, or use solid_only / min_width"}))
    return "\n".join(out)


@_tool()
def place_view(path: str, width: float, height: float, x0: float, y0: float, x1: float, y1: float, page: int = 1,
               units: str = "mm") -> str:
    """Find where a flat view sits on a vector drawing, for source.view. Give the outline's bounding box as printed
    (width × height, in the part's units) and a region of the sheet around the view (sheet coordinates). Returns the
    best placements: origin, scale, rotation (0 or 90; check 180 and 270 on the overlay), with how much of each box edge
    is drawn. check_part then fits the placement exactly to the drawn outline."""
    sheet = load_sheet(path)
    pg = sheet.page(page)
    if sheet.kind == "image" or not pg.has_vectors:
        raise ValueError("No vector geometry here (an image or a scan): measure the placement with view_region")
    if units not in ("mm", "in"):
        raise ValueError("units is mm or in")
    found = find_view(pg, _region(x0, y0, x1, y1), width, height)
    if not found:
        return json.dumps({"found": 0, "hint": "No drawn box with these proportions in the region. Check width and height "
                           "(the outline's bounding box, not a hole pattern), widen the region, or measure with get_geometry."})
    k = mm_per_unit(units)
    for c in found:
        c["drawing_scale"] = scale_ratio_text(c["scale"], k)
    return json.dumps({"found": len(found), "best": found[0], "others": found[1:]}, indent=1)


@_tool()
def check_part(part: Part) -> str:
    """Check a reading: geometry (closed, inside, no overlaps, thin webs), every value's evidence against the printed text,
    mass against the printed mass, and the part against the drawn geometry (or ink, for images). Severity: block stops export,
    review goes to the person approving, info is context. Returns part_ref: pass it to overlay_part and export_dxf instead
    of sending the part again."""
    report = run_checks(part)
    d = {"part_ref": _remember(part, report), **report.as_dict(group_over=3)}
    return json.dumps(d, indent=1, ensure_ascii=False)


@_tool()
def overlay_part(part: Part | None = None, part_ref: str | None = None, max_px: int = 1600) -> list:
    """Draw the reading (red) over the drawing at source.view, with feature ids, to confirm it visually. Green cross: part origin.
    Give the part, or the part_ref check_part returned for it."""
    part, _ = _resolve(part, part_ref)
    sheet = _source_sheet(part)
    if not part.source.view:
        raise ValueError("part.source.view is missing: give origin and scale so the part can be placed on the drawing")
    outline, cuts, errors = part_contours(part)
    if outline is None:
        raise ValueError(f"The outline can't be built: {errors[0]}")
    fn = to_sheet_fn(part.source.view)
    placed = [c.transformed(fn) for c in [outline] + cuts]
    x0, y0, x1, y1 = placed[0].bbox()
    pg = sheet.page(part.source.page)
    m = 0.12 * max(x1 - x0, y1 - y0) + (2.0 if pg.units == "mm" else 10.0)
    rd = render(sheet, part.source.page, (x0 - m, y0 - m, x1 + m, y1 + m), max_px=max(200, min(max_px, 2400)))
    img = rd.image.convert("RGB")
    draw = ImageDraw.Draw(img, "RGBA")
    f = _font(14)
    for i, ct in enumerate(placed):
        pts = rd.to_px(ct.sample(step=1.5 / rd.px_per_unit))
        draw.line([tuple(p) for p in pts] + [tuple(pts[0])], fill=(230, 20, 20, 200), width=2)
        if i == 0:  # the outline's label goes inside its upper-left corner, clear of features at its centre
            cx, cy = pts[:, 0].min() + 6, pts[:, 1].min() + 22
        else:
            cx, cy = pts.mean(axis=0)
        draw.text((cx + 4, cy - 18), ct.owner, fill=(200, 0, 0, 255), font=f)
    o = rd.to_px(np.array([part.source.view.origin]))[0]
    draw.line([(o[0] - 8, o[1]), (o[0] + 8, o[1])], fill=(0, 160, 0, 255), width=2)
    draw.line([(o[0], o[1] - 8), (o[0], o[1] + 8)], fill=(0, 160, 0, 255), width=2)
    notes = [f"{len(errors)} feature(s) could not be built: " + "; ".join(str(e) for e in errors)] if errors else []
    return ["Red: the reading. Black: the drawing. Where they differ, the reading or the placement is wrong." + (" " + notes[0] if notes else ""),
            _png(img)]


def _default_out_dir(part: Part) -> Path:
    h = hosted.current()
    env = os.environ.get("EISEN_OUT_DIR")
    if env and h is None:
        return Path(env).expanduser().resolve()
    if part.source and part.source.file:
        return resolve_path(part.source.file).parent / "eisen_out"
    if h is not None:        # read from a drawing the server never saw: the files go to a new workspace
        return h.data / h.new_workspace() / "eisen_out"
    return Path.cwd() / "eisen_out"


def _downloads(**files: Path) -> dict:
    """On a hosted server, the links the user downloads the written files from."""
    h = hosted.current()
    if h is None:
        return {}
    return {"downloads": {k: h.url(p) for k, p in files.items()}}


def _with_item(part: Part, item: PartInfo) -> Part:
    """The part as one item of several that share its shape: the item's fields override the part block's,
    and its evidence is added to the part block's, key by key."""
    given = item.model_dump(exclude_unset=True)
    info = part.part.model_dump()
    info.update({k: v for k, v in given.items() if k != "evidence"})
    info["evidence"] = {**part.part.model_dump()["evidence"], **given.get("evidence", {})}
    return part.model_copy(update={"part": PartInfo.model_validate(info)})


def _export_one(part: Part, report, out_dir: str | None, profile: str) -> dict:
    d = report.as_dict(group_over=3)
    if not report.ok_to_export:
        return {"exported": False, "reason": "blocking issues", "blocking": [i for i in d["issues"] if i["severity"] == "block"]}
    outline, cuts = contours_for_export(part)
    out = resolve_path(out_dir) if out_dir else _default_out_dir(part)
    fallback = Path(part.source.file).stem if part.source and part.source.file else "part"
    name = dxf_filename(part, fallback)
    if part.source and part.source.page > 1 and not part.part.id:
        name = name.replace(".dxf", f"_p{part.source.page}.dxf")
    dxf_path = out / name
    stem = dxf_path.name.removesuffix(".dxf")
    verification = write_dxf(part, outline, cuts, dxf_path, PROFILES[profile])
    mdf_path = out / f"{stem}.mdf.json"
    mdf_path.write_text(part.model_dump_json(indent=2, exclude_none=True), encoding="utf-8")
    report_path = out / f"{stem}.report.md"
    report_path.write_text(part_report_md(part, report, verification, dxf_path.name), encoding="utf-8")
    (out / f"{stem}.export.json").write_text(json.dumps({"counts": d["counts"], "dxf_ok": verification["ok"],
                                                          "profile": profile, "summary": d["summary"]}, indent=1), encoding="utf-8")
    return {
        "exported": True,
        "dxf": show_path(dxf_path), "mdf_json": show_path(mdf_path), "report": show_path(report_path),
        **_downloads(dxf=dxf_path, mdf_json=mdf_path, report=report_path),
        "dxf_verified": verification["ok"],
        "checked_against_drawing": "crosscheck" in report.summary,
        "failed_dxf_checks": [c for c in verification["checks"] if not c["ok"]],
        "to_review": [f"{i['code']}: {i['message']}" for i in d["issues"] if i["severity"] == "review"],
    }


@_tool(shows_downloads=True)
def export_dxf(part: Part | None = None, part_ref: str | None = None, out_dir: str | None = None, profile: str = "default",
               items: list[PartInfo] | None = None) -> str:
    """Write the nesting DXF (AutoCAD 2000 ASCII unless the profile says otherwise), the part as .mdf.json and a review report
    (.report.md), and verify the DXF by reading it back. Refuses while any issue blocks. Give the part_ref check_part returned
    (its check is reused) or the part (checked here). Profiles: default, r12, circles-as-polylines.
    items: when one drawn shape is several items of the parts list (say the same plate in steel and in rubber), one part block
    per item, with only what differs (id, material, thickness, quantity, mass, and their evidence). Each is checked and
    exported as a part of its own."""
    if profile not in PROFILES:
        raise ValueError(f"Unknown profile '{profile}'. Choose one of: {', '.join(PROFILES)}")
    part, report = _resolve(part, part_ref)
    note = "A person must approve this part before it is cut."
    if not items:
        drawn = report.summary.get("drawing") if report is not None else None
        if report is None or (drawn and _drawing_changed(drawn)):
            report = run_checks(part)
        return json.dumps({**_export_one(part, report, out_dir, profile), "note": note}, indent=1, ensure_ascii=False)
    variants = [_with_item(part, it) for it in items]
    names = [dxf_filename(v) for v in variants]
    clash = sorted({n for n in names if names.count(n) > 1})
    if clash:
        raise ValueError(f"Two items would write the same file ({', '.join(clash)}): give each item its own id, material or thickness")
    results = [{"item": v.part.id, **_export_one(v, run_checks(v), out_dir, profile)} for v in variants]
    return json.dumps({"items": results, "note": "A person must approve each part before it is cut."}, indent=1, ensure_ascii=False)


@_tool(shows_downloads=True)
def write_job_file(part_files: list[str], out_path: str) -> str:
    """Write the nesting job file (CSV: part, material, thickness, quantity, DXF) from exported .mdf.json files,
    and group the parts by material and thickness."""
    result = write_job_csv(part_files, out_path)
    result.update(_downloads(job=resolve_path(out_path)))
    return json.dumps(result, indent=1, ensure_ascii=False)


def read_drawing(path: str) -> str:
    """Read one drawing into a verified part and DXF."""
    return (f"Read the drawing at {path} with the eisen tools and produce a verified part and DXF. "
            "Follow the eisen workflow: open_drawing, read the title block and dimensions (get_text, view_region), place the view "
            "(get_geometry), write the part with evidence for every value, check_part until nothing blocks, overlay_part to confirm, "
            "then export_dxf. If the drawing does not give material, thickness or quantity, leave them empty and tell me at the end. "
            "Finish with what a person still needs to review.")


def quiet_logging():
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    for noisy in ("pdfminer", "ezdxf", "PIL"):
        logging.getLogger(noisy).setLevel(logging.ERROR)


@_tool(hosted_only=True)
def new_workspace() -> str:
    """Start a workspace for the user's drawings and get its upload link. Give the user the link: they upload the
    drawings there (from a computer or a phone), then list_drawings(workspace) gives their paths."""
    h = hosted.current()
    if h is None:
        raise ValueError("Workspaces exist only on a hosted server")
    ws = h.new_workspace()
    return json.dumps({"workspace": ws, "upload_link": h.page_url(ws),
                       "next": "Send the user the upload link. When they say the drawings are there, call list_drawings with the workspace."})


@_tool(hosted_only=True, app_only=True)
def read_export(path: str) -> str:
    """The text of a file an export wrote, for the download view's buttons."""
    p = resolve_path(path)
    if not p.is_file() or p.suffix.lower() not in (".dxf", ".json", ".md", ".csv"):
        raise ValueError(f"Not an exported file: {show_path(p)}")
    if p.stat().st_size > 20_000_000:
        raise ValueError(f"{p.name} is too large to send through the chat; use its download link")
    return p.read_text(encoding="utf-8", errors="replace")


# ---- servers ------------------------------------------------------------------------------------------

EMBED_MAX = 512_000   # bytes of written files that come along in one result, for the download view


def _download_links(obj) -> list[str]:
    """Every download link in a result, wherever it is (one part or several items), as the download view finds them."""
    if isinstance(obj, list):
        return [u for v in obj for u in _download_links(v)]
    if not isinstance(obj, dict):
        return []
    links = list(obj["downloads"].values()) if isinstance(obj.get("downloads"), dict) else []
    return links + [u for k, v in obj.items() if k != "downloads" for u in _download_links(v)]


def _with_files(result: str) -> CallToolResult:
    """A result of a tool that wrote files, with their text under _meta for the download view. MCP Apps keeps _meta
    out of the model's context and hands the whole result to the view, so the buttons need nothing more from the
    server, whose disk may be wiped by the time the user clicks. Up to EMBED_MAX in all; the view asks read_export
    for the rest, and for a file that can't be read here: the copy is a convenience, so it never fails the export."""
    files, room = {}, EMBED_MAX
    for url in _download_links(json.loads(result)):
        try:
            p = resolve_path(url)
            size = p.stat().st_size
            if size <= room:
                files[url] = p.read_text(encoding="utf-8", errors="replace")
                room -= size
        except (OSError, ValueError):
            continue
    return CallToolResult(content=[TextContent(type="text", text=result)],
                          _meta={download_view.FILES_META: files} if files else None)


def _bind(fn: Callable[..., Any], paths: sheet.Paths, turn=None, then=None) -> Callable[..., Any]:
    """fn as one server's tool. Its paths resolve that server's way; on a hosted server it waits for its turn (see
    Hosting.turn) and then runs in a worker thread, as the SDK runs a plain function; `then` gets its result there.
    Its expected failures reach the model: the SDK shows the model only "Error executing tool" for any exception but
    ToolError, so a missing file, a bad region or an unknown part_ref would leave it guessing. Those raise ValueError
    or OSError, passed on as ToolError."""
    def run(*a, **kw):
        with sheet.using_paths(paths):
            result = fn(*a, **kw)
            return then(result) if then else result

    @functools.wraps(fn)
    async def tool(*a, **kw):
        try:
            async with turn() if turn else contextlib.nullcontext():
                return await anyio.to_thread.run_sync(functools.partial(run, *a, **kw))
        except (ValueError, OSError) as e:
            raise ToolError(str(e)) from e
    return tool


def _ui(spec: _Spec) -> dict | None:
    """The _meta that binds a tool to the download view (an MCP App)."""
    if spec.app_only:
        return {"ui": {"resourceUri": download_view.URI, "visibility": ["app"]}}
    if spec.shows_downloads:
        return {"ui": {"resourceUri": download_view.URI}}
    return None


def create_server(hosting: hosted.Hosting | None = None) -> MCPServer:
    """An eisen MCP server. Local (no hosting): tools take any path on this machine. Hosted: paths name files in
    upload workspaces and nothing else, and the server also gets the web pages, the hosted-only tools and their
    instructions, and the download view, which shows the written files in the chat with download buttons. A server's
    mode is fixed here, when it is built."""
    instructions, extensions = INSTRUCTIONS, []
    if hosting is not None:
        instructions += hosted.INSTRUCTIONS.format(url=hosting.public_url, days=hosting.keep_days)
        apps = Apps()
        apps.add_html_resource(download_view.URI, download_view.HTML, name="Eisen downloads",
                               description="Download buttons for the files an export wrote", prefers_border=True)
        extensions.append(apps)
    srv = MCPServer(name="eisen", title="Eisen drawing reader", instructions=instructions, version=__version__,
                    extensions=extensions)
    for spec in _TOOLS:
        if spec.hosted_only and hosting is None:
            continue
        if hosting is None:
            srv.add_tool(_bind(spec.fn, sheet.LOCAL), structured_output=False)
        else:
            srv.add_tool(_bind(spec.fn, hosting, hosting.turn, _with_files if spec.shows_downloads else None),
                         structured_output=False, meta=_ui(spec))
    srv.prompt()(read_drawing)
    if hosting is not None:
        hosted.register(srv, hosting)
    return srv


server = create_server()   # the local server: stdio, and --http without --data


def main(argv: list[str] | None = None):
    import argparse
    ap = argparse.ArgumentParser(prog="eisen-mcp", description="The eisen MCP server: stdio by default, or streamable HTTP.")
    ap.add_argument("--http", action="store_true", help="serve streamable HTTP at http://HOST:PORT/mcp instead of stdio")
    ap.add_argument("--host", default="127.0.0.1", help="HTTP address (default 127.0.0.1: this machine only)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--data", default=os.environ.get("EISEN_DATA_DIR"),
                    help="serve publicly: drawings are uploaded to workspaces in this folder, and tools can reach nothing else "
                         "(also EISEN_DATA_DIR)")
    ap.add_argument("--public-url", default=hosted.public_url_from_env(),
                    help="the server's public address, for links (also EISEN_PUBLIC_URL; set by itself on Render and Hugging Face)")
    ap.add_argument("--keep-days", type=float, default=float(os.environ.get("EISEN_KEEP_DAYS", 7)),
                    help="delete a workspace this many days after its last use (default 7)")
    a = ap.parse_args(argv)
    quiet_logging()
    srv = server
    if a.data:
        if not a.http:
            ap.error("--data needs --http: a hosted server is reached over HTTP")
        h = hosted.open_hosting(a.data, a.public_url, a.keep_days)
        srv = create_server(h)
        print(f"eisen: hosted, workspaces in {h.data}, keeping them {h.keep_days:g} days after their last use", file=sys.stderr)
    if a.http:
        print(f"eisen MCP server at http://{a.host}:{a.port}/mcp", file=sys.stderr)
        srv.run("streamable-http", host=a.host, port=a.port)
    else:
        srv.run("stdio")


if __name__ == "__main__":
    main()
