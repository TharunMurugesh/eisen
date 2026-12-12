import math

import ezdxf
import pytest

from eisen.dxf import PROFILES, dxf_filename, write_dxf
from eisen.validate import contours_for_export


@pytest.mark.parametrize("name", ["mounting_plate", "small_plate", "inch_bracket", "l_bracket"])
@pytest.mark.parametrize("profile", list(PROFILES))
def test_dxf_verifies(tmp_path, parts, name, profile):
    part = parts[name]
    outline, cuts = contours_for_export(part)
    res = write_dxf(part, outline, cuts, tmp_path / dxf_filename(part), PROFILES[profile])
    assert res["ok"], [c for c in res["checks"] if not c["ok"]]


def test_dxf_content(tmp_path, parts):
    part = parts["mounting_plate"]
    outline, cuts = contours_for_export(part)
    path = tmp_path / "mp.dxf"
    write_dxf(part, outline, cuts, path)
    doc = ezdxf.readfile(path)
    assert doc.dxfversion == "AC1015"
    assert doc.header["$INSUNITS"] == 4
    msp = doc.modelspace()
    assert [e.dxftype() for e in msp.query("*[layer=='CUT_OUTER']")] == ["LWPOLYLINE"]
    inner = list(msp.query("*[layer=='CUT_INNER']"))
    assert sorted(e.dxftype() for e in inner) == ["CIRCLE"] * 4 + ["LWPOLYLINE"]
    circles = sorted((e.dxf.center.x, e.dxf.center.y, e.dxf.radius) for e in inner if e.dxftype() == "CIRCLE")
    want = sorted([(15, 15, 3.3), (15, 55, 3.3), (105, 15, 3.3), (105, 55, 3.3)])
    assert [v for c in circles for v in c] == pytest.approx([v for c in want for v in c])
    slot = next(e for e in inner if e.dxftype() == "LWPOLYLINE")
    assert slot.closed
    bulges = [p[4] for p in slot.get_points("xyseb")]
    assert sorted(abs(b) for b in bulges) == pytest.approx([0, 0, 1, 1])
    assert all(b <= 0 for b in bulges), "inner contours run clockwise"
    assert doc.header["$EXTMAX"][:2] == pytest.approx((120, 70))


def test_inch_units_and_filename(tmp_path, parts):
    part = parts["inch_bracket"]
    outline, cuts = contours_for_export(part)
    path = tmp_path / dxf_filename(part)
    assert path.name == "BKT-4025_5052-H32-ALUMINUM_0.125in.dxf"
    write_dxf(part, outline, cuts, path)
    doc = ezdxf.readfile(path)
    assert doc.header["$INSUNITS"] == 1
    assert doc.header["$EXTMAX"][:2] == pytest.approx((4.0, 2.5))


def test_profile_outline_arc_is_a_true_arc(tmp_path, parts):
    part = parts["l_bracket"]
    outline, cuts = contours_for_export(part)
    path = tmp_path / "lb.dxf"
    write_dxf(part, outline, cuts, path)
    pl = next(iter(ezdxf.readfile(path).modelspace().query("LWPOLYLINE[layer=='CUT_OUTER']")))
    bulges = [round(p[4], 9) for p in pl.get_points("xyseb") if p[4]]
    assert bulges == [pytest.approx(-math.tan(math.pi / 8))], "one 90° fillet, concave on a CCW outline"
