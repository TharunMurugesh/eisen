import pytest

from eisen.units import convert, normalize_text, parse_dimension_text, parse_number


def first(text):
    r = parse_dimension_text(text)
    assert r, f"nothing read from {text!r}"
    return r[0]


@pytest.mark.parametrize("text,value,kind,count", [
    ("4×Ø6.6", 6.6, "diameter", 4),
    ("4X Ø6.6", 6.6, "diameter", 4),
    ("2x R5", 5.0, "radius", 2),
    ("R5", 5.0, "radius", None),
    ("120", 120.0, "linear", None),
    ("Ø8 THRU", 8.0, "diameter", None),
    ("%%c6.6", 6.6, "diameter", None),
    ("⌀ 8", 8.0, "diameter", None),
    ("ø10", 10.0, "diameter", None),
    ("M6", 6.0, "thread", None),
    ("4x M6", 6.0, "thread", 4),
    ("t = 5", 5.0, "thickness", None),
    ("5 mm THK", 5.0, "thickness", None),
    ("90°", 90.0, "angle", None),
    ("4 HOLES Ø6.6", 6.6, "diameter", 4),
    ("25,4", 25.4, "linear", None),
    ("20Nos-ø12 HOLES", 12.0, "diameter", 20),
    ("24 NOS. %%c14", 14.0, "diameter", 24),
])
def test_dimension_kinds(text, value, kind, count):
    r = first(text)
    assert r.value == pytest.approx(value)
    assert r.kind == kind
    assert r.count == count


def test_a_size_is_not_a_hole_count():
    # "20 x 8" is a slot or cutout size, not 20 holes of 8
    rs = parse_dimension_text("20 x 8")
    assert [(r.value, r.count) for r in rs] == [(20.0, None), (8.0, None)]


@pytest.mark.parametrize("text,value", [("1/4", 0.25), ("3 1/2", 3.5), ("1-1/2", 1.5), (".250", 0.25), ("12.", 12.0)])
def test_numbers(text, value):
    assert parse_number(text) == pytest.approx(value)


def test_inch_marks_and_conversion():
    r = first('1/4"')
    assert (r.value, r.unit) == (0.25, "in")
    assert r.in_units("mm") == pytest.approx(6.35)
    assert convert(1, "in", "mm") == 25.4
    assert convert(25.4, "mm", "in") == pytest.approx(1.0)


def test_tolerances_and_alternates():
    r = first("20 ±0.1")
    assert (r.value, r.tol_plus, r.tol_minus) == (20.0, 0.1, 0.1)
    r = first("20 +0.1/-0.2")
    assert (r.tol_plus, r.tol_minus) == (0.1, 0.2)
    assert first("[6.35]").alternate
    assert first("(120)").reference


def test_normalize_symbols():
    assert normalize_text("4×%%c6,6") == "4xØ6.6"
    assert normalize_text("−5") == "-5"
