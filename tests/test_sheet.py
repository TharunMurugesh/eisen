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
