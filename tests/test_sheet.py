import pytest

from eisen.sheet import load_sheet, render, sheet_format


def circles(page):
    """Circle centres and radii, flattened and sorted, for approximate comparison."""
    return [v for c in sorted((round(a.cx, 4), round(a.cy, 4), round(a.r, 4)) for a in page.arcs if a.is_circle) for v in c]


def flat(tuples):
    return [v for t in sorted(tuples) for v in t]


def test_circles_and_slot_arcs_recovered_exactly(drawings):
    path, meta = drawings["mounting_plate"]
    pg = load_sheet(path).page(1)
    ox, oy = meta["view"]["origin"]
    want = sorted((ox + x, oy + y, 3.3) for x, y in [(15, 55), (105, 55), (15, 15), (105, 15)])
    assert circles(pg) == pytest.approx(flat(want), abs=1e-4)
    arcs = [a for a in pg.arcs if not a.is_circle]
    assert len(arcs) == 2
    for a in arcs:
        assert a.r == pytest.approx(4.0, abs=1e-4)
        assert abs(a.sweep) == pytest.approx(180, abs=1e-3)
        assert a.cy == pytest.approx(oy + 35, abs=1e-4)
    assert sorted(round(a.cx - ox, 3) for a in arcs) == [50.0, 70.0]


def test_text_with_angles(drawings):
    path, _ = drawings["mounting_plate"]
    pg = load_sheet(path).page(1)
    by_text = {}
    for t in pg.texts:
        by_text.setdefault(t.text, []).append(t)
    assert by_text["4×Ø6.6"][0].angle == pytest.approx(-45)
    assert by_text["70"][0].angle == pytest.approx(90)
    assert by_text["120"][0].angle == pytest.approx(0)
    assert "t = 5" in by_text and "S235JR" in by_text and "0.32 kg" in by_text
    assert all(t.id.startswith("p1:T") for t in pg.texts)
    assert len({t.id for t in pg.texts}) == len(pg.texts)


def test_styles_dashes_and_widths(drawings):
    path, _ = drawings["mounting_plate"]
    pg = load_sheet(path).page(1)
    outline_lines = [l for l in pg.lines if abs(l.style.width - 0.5) < 1e-6]
    assert len(outline_lines) >= 4
    assert any(l.style.dashed for l in pg.lines), "centre lines should be dashed"
    assert len(pg.filled) >= 10, "arrowheads are filled shapes"


def test_rotated_page_reads_like_unrotated(drawings):
    a = load_sheet(drawings["mounting_plate"][0]).page(1)
    b = load_sheet(drawings["rotated"][0]).page(1)
    assert b.rotation == 90
    assert (b.width, b.height) == pytest.approx((a.width, a.height), abs=1e-3)
    assert circles(b) == pytest.approx(circles(a), abs=1e-4)
    assert sorted((t.text, round(t.x, 2), round(t.y, 2), t.angle) for t in b.texts) == \
        sorted((t.text, round(t.x, 2), round(t.y, 2), t.angle) for t in a.texts)


def test_scaled_transform_and_half_scale_drawing(drawings):
    path, meta = drawings["half"]
    pg = load_sheet(path).page(1)
    ox, oy = meta["view"]["origin"]
    assert meta["view"]["scale"] == 0.5
    assert circles(pg)[:3] == pytest.approx([ox + 7.5, oy + 7.5, 1.65], abs=1e-4)
    widths = sorted({round(l.style.width, 3) for l in pg.lines})
    assert 0.5 in widths and 0.7 in widths, f"stroke widths must survive a 0.24 CTM, got {widths}"


def test_multipage(drawings):
    sheet = load_sheet(drawings["batch"][0])
    assert len(sheet.pages) == 2
    assert {t.text for t in sheet.page(2).texts} >= {"LB-80-60", "1.4301"}
    with pytest.raises(ValueError):
        sheet.page(3)


def test_image_input_and_render(drawings):
    sheet = load_sheet(drawings["png"][0])
    assert sheet.kind == "image"
    pg = sheet.page(1)
    assert (pg.units, pg.has_vectors, pg.texts) == ("px", False, [])
    rd = render(sheet, 1, (100, 100, 400, 300), max_px=600)
    assert rd.image.size[0] <= 601


def test_render_region_of_pdf(drawings):
    sheet = load_sheet(drawings["mounting_plate"][0])
    rd = render(sheet, 1, (40, 60, 170, 150), max_px=1300)
    assert abs(rd.image.size[0] - 1300) <= 1 and abs(rd.image.size[1] - 900) <= 1
    assert rd.px_per_unit == pytest.approx(rd.image.size[0] / 130)
    assert sheet_format(297, 210) == "A4 landscape"


def test_unsupported_and_missing(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_sheet(tmp_path / "nope.pdf")
    bad = tmp_path / "x.docx"
    bad.write_text("x")
    with pytest.raises(ValueError):
        load_sheet(bad)


def _seg_page(lines):
    from eisen.sheet import Line, Page, Style
    st = Style(0.18, False, True, False)
    pg = Page(1, 420, 297, "mm")
    pg.lines = [Line(f"p1:L{i + 1}", *c, st) for i, c in enumerate(lines)]
    return pg


def test_hole_written_as_separate_lines_is_a_circle():
    import math
    from eisen.sheet import _loops_to_circles
    g = 25.4 / 600  # vertices rounded to a 600 dpi grid, as in plotter-style exports
    q = lambda v: round(v / g) * g  # noqa: E731
    pts = [(q(60 + 0.8 * math.cos(2 * math.pi * k / 16)), q(260 + 0.8 * math.sin(2 * math.pi * k / 16))) for k in range(16)]
    segs = [(*pts[k], *pts[(k + 1) % 16]) for k in range(16)]
    # an outline far away, on the same grid, so the grid is found
    segs += [(q(10 + 7 * k), q(10), q(10 + 7 * k + 5), q(10)) for k in range(20)]
    pg = _seg_page(segs)
    _loops_to_circles(pg)
    circles = [a for a in pg.arcs if a.is_circle]
    assert len(circles) == 1 and circles[0].approx
    assert circles[0].cx == pytest.approx(60, abs=0.03) and 2 * circles[0].r == pytest.approx(1.6, abs=0.05)
    assert len(pg.lines) == 20


def test_text_drawn_as_strokes_is_recognised():
    # 80 glyphs of three strokes each, apart from a long outline
    segs = []
    for k in range(80):
        x, y = 20 + 4 * (k % 20), 100 + 6 * (k // 20)
        segs += [(x, y, x + 1, y + 2.5), (x + 1, y + 2.5, x + 2, y), (x + 0.5, y + 1.2, x + 1.5, y + 1.2)]
    segs += [(10, 10, 200, 10), (200, 10, 200, 90), (200, 90, 10, 90), (10, 90, 10, 10), (10, 10, 10, 8)]
    pg = _seg_page(segs)
    assert pg.stroked_text
    assert len(pg.text_strokes) == 240
    assert "p1:L245" not in pg.text_strokes  # a short edge joined to the outline is geometry


def test_view_turned_a_quarter_is_placed():
    import numpy as np
    from eisen.geometry import to_sheet_fn
    from eisen.placement import find_view
    from eisen.schema import View
    # a 120 × 70 part drawn at 1:10 with its x axis running up the sheet: a 7 × 12 box
    x0, y0, x1, y1 = 50.0, 40.0, 57.0, 52.0
    pg = _seg_page([(x0, y0, x1, y0), (x1, y0, x1, y1), (x1, y1, x0, y1), (x0, y1, x0, y0)])
    best = find_view(pg, (30, 30, 80, 70), 120, 70)[0]
    assert best["rotation"] == 90 and best["scale"] == pytest.approx(0.1)
    corners = to_sheet_fn(View(**{k: best[k] for k in ("origin", "scale", "rotation")}))(np.array([[0, 0], [120, 70]]))
    assert sorted(corners[:, 0]) == pytest.approx([x0, x1]) and sorted(corners[:, 1]) == pytest.approx([y0, y1])
