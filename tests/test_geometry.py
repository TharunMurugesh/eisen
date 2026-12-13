import math

import pytest

from eisen.geometry import Contour, bulge_arc, density_for, mass_kg, part_contours, rect_verts, reverse
from eisen.schema import Part


def build(data):
    part = Part.model_validate(data)
    return part, *part_contours(part)


def test_areas_are_exact(parts):
    part, outline, cuts, errors = build(parts["mounting_plate"].model_dump())
    assert not errors
    assert outline.area() == pytest.approx(8400)
    slot = cuts[-1]
    assert slot.area() == pytest.approx(20 * 8 + math.pi * 16)
    assert slot.perimeter() == pytest.approx(40 + math.pi * 8)
    assert slot.bbox() == pytest.approx((46, 31, 74, 39))


def test_slot_length_conventions():
    base = {"units": "mm", "outline": {"type": "rect", "width": 100, "height": 50}}
    cc = build({**base, "cutouts": [{"id": "S", "type": "slot", "x": 50, "y": 25, "length": 20, "width": 8,
                                     "length_type": "center_to_center"}]})[2][0]
    ov = build({**base, "cutouts": [{"id": "S", "type": "slot", "x": 50, "y": 25, "length": 20, "width": 8,
                                     "length_type": "overall"}]})[2][0]
    assert cc.bbox()[2] - cc.bbox()[0] == pytest.approx(28)
    assert ov.bbox()[2] - ov.bbox()[0] == pytest.approx(20)


def test_rotated_slot_and_rounded_rect():
    part, outline, cuts, errors = build({
        "units": "mm", "outline": {"type": "rect", "width": 100, "height": 50, "corner_radius": 10},
        "cutouts": [{"id": "S", "type": "slot", "x": 50, "y": 25, "length": 20, "width": 8, "length_type": "center_to_center", "angle": 90}],
    })
    assert outline.area() == pytest.approx(5000 - (4 - math.pi) * 100)
    x0, y0, x1, y1 = cuts[0].bbox()
    assert (x1 - x0, y1 - y0) == pytest.approx((8, 28))


def test_profile_with_arc_and_reverse():
    part, outline, cuts, errors = build({
        "units": "mm", "outline": {"type": "rect", "width": 100, "height": 50},
        "cutouts": [{"id": "P", "type": "profile", "start": [20, 10], "segments": [
            {"type": "line", "to": [40, 10]}, {"type": "arc", "to": [40, 30], "center": [40, 20], "direction": "ccw"},
            {"type": "line", "to": [20, 30]}, {"type": "line", "to": [20, 10]}]}],
    })
    p = cuts[0]
    assert p.area() == pytest.approx(400 + math.pi * 50)
    assert p.bbox() == pytest.approx((20, 10, 50, 30))
    assert Contour("r", "poly", reverse(p.verts)).signed_area() == pytest.approx(-p.signed_area())


def test_bulge_arc_centre():
    cx, cy, r, a0, sweep = bulge_arc(1, 0, 0, 1, math.tan(math.pi / 8))
    assert (cx, cy, r) == pytest.approx((0, 0, 1))
    assert sweep == pytest.approx(math.pi / 2)
    cx, cy, r, a0, sweep = bulge_arc(1, 0, -1, 0, 1.0)  # semicircle, counter-clockwise through (0, 1)
    assert (cx, cy, r) == pytest.approx((0, 0, 1))


def test_geometry_errors():
    _, _, _, errors = build({"units": "mm", "outline": {"type": "profile", "start": [0, 0], "segments": [
        {"type": "line", "to": [10, 0]}, {"type": "line", "to": [10, 10]}]}})
    assert errors and "not closed" in str(errors[0])
    _, _, _, errors = build({"units": "mm", "outline": {"type": "rect", "width": 50, "height": 20},
                             "cutouts": [{"id": "S", "type": "slot", "x": 25, "y": 10, "length": 6, "width": 8, "length_type": "overall"}]})
    assert errors and "less than the width" in str(errors[0])
    _, _, _, errors = build({"units": "mm", "outline": {"type": "profile", "start": [0, 0], "segments": [
        {"type": "line", "to": [10, 0]}, {"type": "arc", "to": [0, 0], "center": [3, 3]}]}})
    assert errors and "same distance" in str(errors[0])


def test_mass_and_density(parts):
    p = parts["mounting_plate"]
    _, outline, cuts, _ = build(p.model_dump())
    kg, rho, label = mass_kg(p, outline, cuts)
    assert (round(kg, 3), rho, label) == (0.316, 7.85, "steel")
    assert density_for("1.4301")[1] == "stainless steel"
    assert density_for("5052-H32 ALUMINUM")[1] == "aluminium"
    assert density_for("AlMg3")[1] == "aluminium"
    assert density_for("DC01")[1] == "steel"
    assert density_for("unobtainium") is None
    assert density_for("IS:2062") == (7.85, "steel")  # not an aluminium alloy number
    assert density_for("SS400")[1] == "steel" and density_for("SS304")[1] == "stainless steel"
    assert density_for("RUBBER") == (None, "rubber")
    assert density_for("alloy") is None and density_for("all") is None


def test_inch_part_mass_uses_inches(parts):
    p = parts["inch_bracket"]
    _, outline, cuts, _ = build(p.model_dump())
    kg, rho, _ = mass_kg(p, outline, cuts)
    area_in2 = outline.area() - sum(c.area() for c in cuts)
    assert kg == pytest.approx(area_in2 * 0.125 * 25.4 ** 3 * 2.70 / 1e6)


def test_sampling_a_large_contour_keeps_every_vertex():
    """Past the point cap the step widens; thinning afterwards would cut corners off the reference."""
    big = Contour(owner="sheet", kind="poly", verts=rect_verts(1500, 750, 3000, 1500, 0))
    pts = big.sample(0.05, max_points=20000)
    assert len(pts) <= 20000
    kept = {(round(x, 9), round(y, 9)) for x, y in pts}
    assert {(round(x, 9), round(y, 9)) for x, y, _ in big.verts} <= kept
