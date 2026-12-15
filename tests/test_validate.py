import copy

import pytest

from conftest import as_part
from eisen.sheet import load_sheet
from eisen.validate import check_part, safe_eval


def codes(report, severity=None):
    return [i.code for i in report.issues if severity is None or i.severity == severity]


def test_correct_reading_passes(mp_reading):
    r = check_part(as_part(mp_reading))
    assert r.ok_to_export, [i.message for i in r.issues if i.severity == "block"]
    assert "MASS_OK" in codes(r)
    assert "DRAWN_MISMATCH" not in codes(r) and "UNEXPLAINED_GEOMETRY" not in codes(r)
    assert all(f["max_dev_mm"] < 0.005 for f in r.summary["crosscheck"]["features"].values())
    assert set(codes(r, "review")) <= {"ASSUMED", "QUANTITY_MISSING"}


def mutate(reading, fn):
    d = copy.deepcopy(reading)
    fn(d)
    return check_part(as_part(d))


def test_misread_diameter_blocks(mp_reading):
    def f(d):
        for c in d["cutouts"][:4]:
            c["d"] = 6.8
    r = mutate(mp_reading, f)
    assert not r.ok_to_export
    assert codes(r, "block").count("PRINTED_MISMATCH") == 4


def test_wrong_text_citation_blocks(mp_reading):
    r = mutate(mp_reading, lambda d: d["outline"]["evidence"]["width"].update(text_id="p1:T5"))
    assert "PRINTED_MISMATCH" in codes(r, "block")


def test_nonexistent_text_id_blocks(mp_reading):
    r = mutate(mp_reading, lambda d: d["outline"]["evidence"]["width"].update(text_id="p1:T999"))
    assert "EVIDENCE_INVALID" in codes(r, "block")


def test_dropped_hole_is_found_twice(mp_reading):
    r = mutate(mp_reading, lambda d: d["cutouts"].pop(3))
    assert "COUNT_MISMATCH" in codes(r)
    assert "UNEXPLAINED_GEOMETRY" in codes(r)


def test_assumed_position_contradicted_by_drawing_blocks(mp_reading):
    # H2's position is assumed by symmetry; put it where the drawing has no hole
    def f(d):
        d["cutouts"][1]["x"] = 100
        d["cutouts"][1]["evidence"]["x"]["calc"] = "120 - 20"
    r = mutate(mp_reading, f)
    assert "DRAWN_MISMATCH" in codes(r, "block")


def test_measured_value_mismatch_blocks(mp_reading):
    def f(d):
        d["cutouts"][0]["x"] = 16
        d["cutouts"][0]["evidence"]["x"] = {"source": "scaled"}
    r = mutate(mp_reading, f)
    assert "SCALED_VALUE" in codes(r, "review")
    assert "DRAWN_MISMATCH" in codes(r, "block")


def test_slot_convention_misread_blocks(mp_reading):
    r = mutate(mp_reading, lambda d: d["cutouts"][4].update(length_type="overall"))
    assert "DRAWN_MISMATCH" in codes(r, "block")


def test_wrong_placement_blocks_and_stays_quiet(mp_reading):
    r = mutate(mp_reading, lambda d: d["source"]["view"].update(origin=[50.0, 70.0]))
    assert codes(r, "block") == ["PLACEMENT_MISMATCH"]
    assert "UNEXPLAINED_GEOMETRY" not in codes(r)


def test_derived_arithmetic_is_checked(mp_reading):
    r = mutate(mp_reading, lambda d: d["cutouts"][0]["evidence"]["y"].update(calc="70 - 14"))
    assert "DERIVED_MISMATCH" in codes(r, "block")


def test_calc_numbers_must_be_printed(mp_reading):
    def f(d):
        d["cutouts"][0]["evidence"]["y"]["calc"] = "71 - 16"
    r = mutate(mp_reading, f)
    assert "CALC_NUMBER_NOT_PRINTED" in codes(r, "review")


def test_material_and_thickness_never_default(mp_reading):
    def f(d):
        d["part"]["material"] = None
        d["part"]["thickness"] = None
        d["part"]["evidence"].pop("material")
        d["part"]["evidence"].pop("thickness")
    r = mutate(mp_reading, f)
    assert {"MATERIAL_MISSING", "THICKNESS_MISSING"} <= set(codes(r, "review"))
    assert r.ok_to_export


def test_mass_mismatch(mp_reading):
    def f(d):
        d["part"]["thickness"] = 6
        d["part"]["evidence"]["thickness"] = {"source": "assumed", "rule": "test"}
    r = mutate(mp_reading, f)
    assert "MASS_MISMATCH" in codes(r, "review")


def test_canvas_example_from_the_user():
    """The 50 x 20 plate JSON from the conversation: radius from a mouse drag, a stray slot, no evidence."""
    part = as_part({
        "units": "mm", "part": {"material": "S235JR", "thickness": 3},
        "outline": {"type": "rect", "width": 50, "height": 20},
        "cutouts": [
            {"id": "E2", "type": "circle", "x": 10, "y": 10, "d": 2 * 4.123},
            {"id": "E3", "type": "circle", "x": 40, "y": 10, "d": 8},
            {"id": "E4", "type": "slot", "x": 24.5, "y": 9.5, "length": 1, "width": 18, "length_type": "center_to_center"},
            {"id": "E5", "type": "rect", "x": 25, "y": 10, "width": 10, "height": 10},
        ],
    })
    r = check_part(part)
    assert not r.ok_to_export
    assert "NEAR_EQUAL" in codes(r, "review")
    assert "CUTOUTS_OVERLAP" in codes(r, "block")
    assert "UNSOURCED" in codes(r, "review")


def test_slot_wider_than_long_is_invalid():
    part = as_part({"units": "mm", "part": {"material": "S235JR", "thickness": 3},
                    "outline": {"type": "rect", "width": 50, "height": 20},
                    "cutouts": [{"id": "S", "type": "slot", "x": 25, "y": 10, "length": 1, "width": 18, "length_type": "overall"}]})
    assert "GEOMETRY_INVALID" in codes(check_part(part), "block")


def test_cutout_outside_and_thin_web():
    part = as_part({"units": "mm", "part": {"material": "S235JR", "thickness": 3},
                    "outline": {"type": "rect", "width": 50, "height": 20},
                    "cutouts": [{"id": "A", "type": "circle", "x": 2, "y": 10, "d": 6},
                                {"id": "B", "type": "circle", "x": 25, "y": 10, "d": 8},
                                {"id": "C", "type": "circle", "x": 33, "y": 10, "d": 6}]})
    r = check_part(part)
    assert "CUTOUT_OUTSIDE" in codes(r, "block")
    assert "THIN_WEB" in codes(r, "review")


def test_thread_callout_is_a_shop_decision(tmp_path):
    part = as_part({"units": "mm", "part": {"material": "S235JR", "thickness": 3},
                    "outline": {"type": "rect", "width": 50, "height": 20},
                    "cutouts": [{"id": "T", "type": "circle", "x": 25, "y": 10, "d": 5.0,
                                 "evidence": {"d": {"source": "printed", "text": "M6"}}}]})
    r = check_part(part)
    msgs = [i.message for i in r.issues if i.code == "THREAD_HOLE"]
    assert msgs and "5.0 mm" in msgs[0]


def test_inch_evidence_with_fractions():
    part = as_part({"units": "in", "part": {"material": "5052 aluminium", "thickness": 0.125,
                                            "evidence": {"thickness": {"source": "printed", "text": '1/8"'}}},
                    "outline": {"type": "rect", "width": 4, "height": 2.5,
                                "evidence": {"width": {"source": "printed", "text": "4.000"},
                                             "height": {"source": "printed", "text": "2 1/2"}}}})
    r = check_part(part)
    assert "PRINTED_MISMATCH" not in codes(r)


def test_mm_text_on_inch_part_is_converted():
    part = as_part({"units": "in", "part": {"material": "steel", "thickness": 0.25},
                    "outline": {"type": "rect", "width": 4, "height": 2.5,
                                "evidence": {"width": {"source": "printed", "text": "101.6 mm"},
                                             "height": {"source": "printed", "text": "2.5"}}}})
    assert "PRINTED_MISMATCH" not in codes(check_part(part))


def test_safe_eval():
    assert safe_eval("70 - 15")[0] == 55
    assert safe_eval("(120 - 20) / 2")[0] == 50
    assert safe_eval("y = 70 − 15")[0] == 55
    with pytest.raises(ValueError):
        safe_eval("__import__('os')")


def raster_reading(drawings, mp_reading, shift_px=(0.0, 0.0)):
    """The mounting plate reading, placed on the 10 px/mm image of its drawing."""
    png, meta = drawings["png"]
    k = meta["px_per_mm"]
    d = copy.deepcopy(mp_reading)
    page = load_sheet(d["source"]["file"]).page(1)
    d["source"] = {"file": str(png), "page": 1,
                   "view": {"origin": [45.0 * k + shift_px[0], 70.0 * k + shift_px[1]], "scale": k}}
    # an image has no text ids: cite the printed text as it would be read off the image
    for f in [d["outline"], d["part"]] + d["cutouts"]:
        for ev in f["evidence"].values():
            if ev.get("text_id"):
                ev["text"] = page.text_by_id(ev.pop("text_id")).text
    return d


def scaled(d, i, key, value):
    d["cutouts"][i][key] = value
    d["cutouts"][i]["evidence"][key] = {"source": "scaled"}


def test_raster_reading_checked_against_ink(drawings, mp_reading):
    """On an image the contours are measured against the centres of the drawn strokes."""
    d = raster_reading(drawings, mp_reading)
    r = check_part(as_part(d))
    assert r.ok_to_export, [i.message for i in r.issues if i.severity == "block"]
    assert not {"PLACEMENT_MISMATCH", "PLACEMENT_IMPRECISE", "INK_MISS"} & set(codes(r))
    assert "RASTER_ONLY" in codes(r, "info")
    cc = r.summary["crosscheck"]
    assert cc["tolerance_mm"] == pytest.approx(0.15)
    for name, f in cc["features"].items():
        assert f["ok"], name
        # pdfium draws the vertical edges of this image up to 0.55 px off (the right edge's ink runs
        # from 1648.05 to 1652.95 px around a true 1650), so allow 0.6 px; the measurement itself is
        # good to about a tenth of a pixel
        assert abs(f["median_offset_mm"]) < 0.06, (name, f)
        assert f["p95_dev_mm"] < 0.06, (name, f)
    # a hole read 3 mm off is caught
    scaled(d, 0, "x", 18)
    assert "INK_MISS" in codes(check_part(as_part(d)), "block")


@pytest.mark.parametrize("change", [
    pytest.param(lambda d: scaled(d, 0, "x", 15.3), id="hole 0.3 mm off"),
    pytest.param(lambda d: scaled(d, 1, "y", 55.3), id="hole 0.3 mm off in y"),
    pytest.param(lambda d: [scaled(d, i, "d", 6.8) for i in range(4)], id="diameter 0.2 mm large"),
    pytest.param(lambda d: [scaled(d, i, "d", 6.4) for i in range(4)], id="diameter 0.2 mm small"),
    pytest.param(lambda d: d["cutouts"][4].update(length_type="overall"), id="slot convention"),
])
def test_raster_catches_small_errors(drawings, mp_reading, change):
    d = raster_reading(drawings, mp_reading)
    change(d)
    r = check_part(as_part(d))
    assert "INK_MISS" in codes(r, "block"), [i.message for i in r.issues]
    assert "PLACEMENT_IMPRECISE" not in codes(r)


def test_raster_placement_is_refined(drawings, mp_reading):
    """A placement measured a pixel off is caught, and the check says what it should be."""
    d = raster_reading(drawings, mp_reading, shift_px=(1.2, -0.9))
    r = check_part(as_part(d))
    assert "PLACEMENT_IMPRECISE" in codes(r, "block")
    sv = r.summary["crosscheck"]["placement_fit"]["suggested_view"]
    # the shift was (1.2, -0.9) px; what remains is the image's own error (see above)
    assert sv["origin"] == pytest.approx([450.0, 700.0], abs=0.3)
    assert sv["scale"] == pytest.approx(10.0, rel=5e-4)
    assert sv["rotation"] == pytest.approx(0.0, abs=0.01)
    d["source"]["view"] = sv
    r = check_part(as_part(d))
    assert r.ok_to_export and "PLACEMENT_IMPRECISE" not in codes(r)


def test_raster_misread_outline_is_not_taken_for_a_placement_error(drawings, mp_reading):
    d = raster_reading(drawings, mp_reading)
    d["outline"]["width"] = 125
    d["outline"]["evidence"]["width"] = {"source": "scaled"}
    r = check_part(as_part(d))
    assert "PLACEMENT_IMPRECISE" not in codes(r)
    assert any(i.code == "INK_MISS" and "outline" in i.refs for i in r.issues if i.severity == "block")


@pytest.mark.parametrize("want,text,found", [
    ("20", "20 HOLES", True),
    ("20", "Ø20", True),
    ("20", "06-04-2026", False),
    ("20", "120", False),
    ("20", "20.5", False),
    ("6.6", "4xØ6.6", True),
    ("s235", "s235jr", True),
])
def test_printed_text_matches_whole_numbers_only(want, text, found):
    from eisen.validate import _within_text
    assert bool(_within_text(want).search(text)) is found


def test_unknown_material_is_reported_not_replaced(mp_reading):
    r = mutate(mp_reading, lambda d: d["part"].update(material="UNOBTAINIUM 9"))
    assert "MATERIAL_UNRECOGNISED" in codes(r, "review")
    assert "mass" not in r.summary and r.summary["material_class"] == "unknown"
    r = mutate(mp_reading, lambda d: d["part"].update(material="RUBBER"))
    assert "MASS_NOT_CHECKED" in codes(r, "info") and "MATERIAL_UNRECOGNISED" not in codes(r)


def plotter_reading(drawings, mp_reading, view):
    d = copy.deepcopy(mp_reading)
    d["source"]["file"] = str(drawings["plotter"][0])
    d["source"]["view"] = view
    return d


def test_coordinate_grid_is_detected(drawings):
    assert load_sheet(drawings["plotter"][0]).page(1).coordinate_grid == pytest.approx(25.4 / 600)
    assert load_sheet(drawings["mounting_plate"][0]).page(1).coordinate_grid is None


def test_tolerance_follows_the_sheet_precision(drawings, mp_reading):
    # at 1:8 one 600 dpi grid step is 0.34 mm on the part: a fixed 0.05 mm would fail every correct reading
    exact = {"origin": [45.0, 70.0], "scale": 0.125}
    r = check_part(as_part(plotter_reading(drawings, mp_reading, exact)))
    cc = r.summary["crosscheck"]
    assert not {"DRAWN_MISMATCH", "PLACEMENT_MISMATCH"} & set(codes(r))
    assert cc["tolerance_mm"] == pytest.approx(2 * 25.4 / 600 / 0.125, rel=1e-3)
    assert "rounded" in cc["tolerance_reason"]

    def moved(d):
        d["cutouts"][1]["x"] += 2
    d = plotter_reading(drawings, mp_reading, exact)
    moved(d)
    assert "DRAWN_MISMATCH" in codes(check_part(as_part(d)))


def test_hand_measured_placement_is_fitted(drawings, mp_reading):
    rough = {"origin": [45.03, 69.98], "scale": 0.12505}
    r = check_part(as_part(plotter_reading(drawings, mp_reading, rough)))
    assert not {"DRAWN_MISMATCH", "PLACEMENT_MISMATCH"} & set(codes(r))
    assert "PLACEMENT_REFINED" in codes(r, "info")
    fitted = r.summary["crosscheck"]["placement_fit"]["fitted_view"]
    assert fitted["origin"] == pytest.approx([45.0, 70.0], abs=0.03)


def test_repeated_issues_are_grouped():
    from eisen.validate import Issue, Report
    r = Report([Issue("review", "X", f"f{k}: m", [f"f{k}"]) for k in range(5)] + [Issue("review", "Y", "y", [])], {})
    issues = r.as_dict(group_over=3)["issues"]
    assert [i["code"] for i in issues] == ["X", "Y"]
    assert issues[0]["count"] == 5 and issues[0]["refs"] == [f"f{k}" for k in range(5)]
    assert len(r.as_dict()["issues"]) == 6


def test_mass_printed_without_holes_is_explained(mp_reading):
    from eisen.geometry import mass_kg, part_contours
    d = copy.deepcopy(mp_reading)
    for c in d["cutouts"][:4]:
        c["d"] = 14.0  # holes big enough to matter to the mass
    outline, cuts, _ = part_contours(as_part(d))
    plain = mass_kg(as_part(d), outline, [c for c in cuts if c.kind != "circle"])[0]
    d["part"]["declared_mass_kg"] = round(plain, 3)
    d["part"]["evidence"].pop("declared_mass_kg")
    msg = next(i.message for i in check_part(as_part(d)).issues if i.code == "MASS_MISMATCH")
    assert "Without the round holes" in msg


def as_grid(mp_reading):
    """The four holes as one 2 × 2 pattern: the first copy at H3, pitch 90 across and 40 up."""
    d = copy.deepcopy(mp_reading)
    h1 = d["cutouts"][0]
    d["cutouts"] = [{
        "id": "H", "type": "pattern",
        "feature": {"type": "circle", "x": 15, "y": 15, "d": 6.6,
                    "evidence": {"x": h1["evidence"]["x"], "y": {"source": "assumed", "rule": "mirror of H1 about the horizontal centre line", "calc": "15"},
                                 "d": h1["evidence"]["d"]}},
        "count": 2, "dx": 90, "count2": 2, "dy2": 40,
        "evidence": {"count": {"source": "assumed", "rule": "two holes a row, symmetric about the vertical centre line"},
                     "dx": {"source": "derived", "calc": "120 - 2 * 15"},
                     "count2": {"source": "assumed", "rule": "two rows, symmetric about the horizontal centre line"},
                     "dy2": {"source": "derived", "calc": "70 - 2 * 15"}},
    }] + d["cutouts"][4:]
    return d


def test_hole_pattern_reads_like_its_holes(mp_reading):
    r = check_part(as_part(as_grid(mp_reading)))
    assert r.ok_to_export, [i.message for i in r.issues if i.severity == "block"]
    assert not {"DRAWN_MISMATCH", "UNEXPLAINED_GEOMETRY", "COUNT_MISMATCH", "UNSOURCED"} & set(codes(r))
    assert set(r.summary["crosscheck"]["features"]) == {"outline", "H.1.1", "H.1.2", "H.2.1", "H.2.2", "S1"}


def test_hole_pattern_mistakes_are_caught(mp_reading):
    d = as_grid(mp_reading)
    d["cutouts"][0]["dx"] = 80  # pitch misread: the copies miss the drawn holes
    d["cutouts"][0]["evidence"]["dx"]["calc"] = "120 - 40"
    r = check_part(as_part(d))
    assert "DRAWN_MISMATCH" in codes(r) and "UNEXPLAINED_GEOMETRY" in codes(r)
    d = as_grid(mp_reading)
    d["cutouts"][0]["count2"] = 1  # a row of two, so the callout's 4 holes don't add up
    del d["cutouts"][0]["dy2"], d["cutouts"][0]["evidence"]["count2"], d["cutouts"][0]["evidence"]["dy2"]
    r = check_part(as_part(d))
    assert "COUNT_MISMATCH" in codes(r)
    with pytest.raises(ValueError, match="same place"):
        as_part({**as_grid(mp_reading), "cutouts": [{**as_grid(mp_reading)["cutouts"][0], "dx": 0}]})


def test_a_reading_without_its_drawing_says_so(mp_reading):
    """Read from a picture in the chat: no drawing to compare with. The check says so once, as a review item, and
    doesn't blame a missing text layer for the printed values it couldn't find."""
    d = copy.deepcopy(mp_reading)
    del d["source"]
    r = check_part(as_part(d))
    assert "NOT_CHECKED_AGAINST_DRAWING" in codes(r, "review")
    assert "TEXT_NOT_VERIFIABLE" not in codes(r) and "crosscheck" not in r.summary
    assert "NOT_CHECKED_AGAINST_DRAWING" not in codes(check_part(as_part(mp_reading)))
