import copy

import pytest

from conftest import as_part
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
    assert {"MATERIAL_MISSING", "THICKNESS_MISSING"} <= set(codes(r, "block"))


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


def test_raster_reading_checked_against_ink(drawings, mp_reading):
    """The same reading on an image of the drawing: placement in pixels, checked against ink."""
    png, meta = drawings["png"]
    k = meta["px_per_mm"]
    page_h_px = round(210 * k)
    d = copy.deepcopy(mp_reading)
    d["source"] = {"file": str(png), "page": 1, "view": {"origin": [45.0 * k, 70.0 * k], "scale": k}}
    for f in [d["outline"]] + d["cutouts"]:
        for ev in f["evidence"].values():
            if ev.get("text_id"):
                ev.pop("text_id")
                ev["text"] = "see drawing"
    r = check_part(as_part(d))
    assert "PLACEMENT_MISMATCH" not in codes(r)
    assert "INK_MISS" not in codes(r)
    assert "RASTER_ONLY" in codes(r, "info")
    assert all(f["ink_coverage"] > 0.95 for f in r.summary["crosscheck"]["features"].values())
    # a hole read 3 mm off is caught
    d["cutouts"][0]["x"] = 18
    d["cutouts"][0]["evidence"]["x"] = {"source": "scaled"}
    r = check_part(as_part(d))
    assert "INK_MISS" in codes(r, "block")
