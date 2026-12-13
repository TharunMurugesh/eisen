"""Units, and parsing of the numbers printed on a drawing.

Printed text is the authority for every value (see docs/03-system-design.md), so this
module turns a dimension text such as "4×Ø6.6", "R5", "1 1/2\"" or "20 ±0.1" into
numbers with a kind (linear, diameter, radius, angle, thread, thickness) and a count.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

MM_PER_INCH = 25.4  # exact, by definition
PT_PER_INCH = 72.0  # PDF user space unit
MM_PER_PT = MM_PER_INCH / PT_PER_INCH

_MM_PER_UNIT = {"mm": 1.0, "in": MM_PER_INCH}


def convert(value: float, from_units: str, to_units: str) -> float:
    """Convert a length between "mm" and "in" (exactly 25.4 mm per inch)."""
    if from_units == to_units:
        return value
    return value * _MM_PER_UNIT[from_units] / _MM_PER_UNIT[to_units]


def mm_per_unit(units: str) -> float:
    return _MM_PER_UNIT[units]


_REPLACEMENTS = [
    ("%%c", "Ø"), ("%%C", "Ø"), ("⌀", "Ø"), ("ø", "Ø"), ("∅", "Ø"),
    ("%%p", "±"), ("%%P", "±"), ("%%d", "°"), ("%%D", "°"),
    ("−", "-"), ("–", "-"), ("‐", "-"),
    ("×", "x"), ("✕", "x"),
    ("″", '"'), ("”", '"'), ("“", '"'), ("''", '"'),
    (" ", " "), (" ", " "), (" ", " "), (" ", " "),
]


def normalize_text(text: str) -> str:
    """Unify the symbols CAD programs use for Ø, ±, °, ×, minus and inch marks."""
    s = text
    for old, new in _REPLACEMENTS:
        s = s.replace(old, new)
    s = re.sub(r"(\d),(\d)", r"\1.\2", s)  # decimal comma, common on European drawings
    s = re.sub(r"\s+", " ", s).strip()
    return s


# A number as drafters write it: 12, 12.5, .250, 1/4, 1 1/2, 1-1/2
NUM = r"(?:\d+\s*-\s*\d+/\d+|\d+\s+\d+/\d+|\d+/\d+|\d+\.\d*|\.\d+|\d+)"


def parse_number(text: str) -> float:
    s = text.strip()
    m = re.fullmatch(r"(\d+)\s*[- ]\s*(\d+)/(\d+)", s)
    if m:
        return int(m[1]) + int(m[2]) / int(m[3])
    m = re.fullmatch(r"(\d+)/(\d+)", s)
    if m:
        return int(m[1]) / int(m[2])
    return float(s)


@dataclass
class Reading:
    """One number read from a dimension text."""

    value: float
    kind: str  # linear | diameter | radius | angle | thread | thickness
    count: int | None = None  # 4 for "4×Ø6.6"
    unit: str | None = None  # explicit unit written in the text: "mm" or "in"
    tol_plus: float | None = None
    tol_minus: float | None = None
    alternate: bool = False  # [6.35]: the same dimension in the other unit system
    reference: bool = False  # (120): reference dimension, not for manufacture

    def in_units(self, units: str) -> float:
        """The value in the part's units, honouring a unit written in the text."""
        if self.unit and self.kind not in ("angle", "thread"):
            return convert(self.value, self.unit, units)
        return self.value


# "4×Ø6.6", "2x R5", "4X M6", "20Nos-Ø12" (Indian drawings). Only before a symbol: "20 x 8" is a size,
# not 20 holes of 8.
_COUNT_PREFIX = re.compile(r"^\s*\(?(\d+)\s*(?:x|NOS?\b\.?|NOS?(?=\s*-))\s*\)?\s*-?\s*(?=Ø|R\s*\d|M\s*\d|DIA)", re.I)
_COUNT_SUFFIX = re.compile(r"\b(\d+)\s*(?:HOLES?|PLCS?\.?|PLACES|PL\b|PCS)", re.I)
_THICKNESS = re.compile(rf"(?:\b[tT]\s*=\s*|\bTHK\.?\s*|\bTHICKNESS\s*:?\s*)(?P<num>{NUM})\s*(?P<unit>mm|in\b|\")?")
_THICKNESS_POST = re.compile(rf"(?P<num>{NUM})\s*(?P<unit>mm|in\b|\")?\s*(?:THK|THICK)\b", re.I)
_TOKEN = re.compile(
    r"(?:(?<![A-Za-z])(?P<pre>Ø|DIA\.?|SR|CR|R|M)\s*)?"
    rf"(?P<num>{NUM})"
    r"(?:\s*(?P<unit>mm|MM|inch(?:es)?|INCH(?:ES)?|in\b|IN\b|\"))?"
    r"(?:\s*(?P<post>°|DIA\b|DEG\b))?"
    rf"(?:\s*±\s*(?P<pm>{NUM}))?"
    rf"(?:\s*\+\s*(?P<tp>{NUM})\s*/?\s*-\s*(?P<tm>{NUM}))?"
)


def _unit(u: str | None) -> str | None:
    if not u:
        return None
    u = u.lower()
    return "mm" if u == "mm" else "in"


def parse_dimension_text(text: str) -> list[Reading]:
    """Read every number in a dimension text, with its kind and count.

    >>> [(r.value, r.kind, r.count) for r in parse_dimension_text("4×Ø6.6")]
    [(6.6, 'diameter', 4)]
    """
    s = normalize_text(text)
    count = None
    m = _COUNT_PREFIX.match(s)
    if m:
        count = int(m[1])
        s = s[m.end():]
    else:
        m = _COUNT_SUFFIX.search(s)
        if m:
            count = int(m[1])
            s = s[: m.start()] + s[m.end():]

    readings: list[Reading] = []
    for rx in (_THICKNESS, _THICKNESS_POST):
        tm = rx.search(s)
        if tm:
            readings.append(Reading(parse_number(tm["num"]), "thickness", unit=_unit(tm["unit"])))
            s = s[: tm.start()] + " " + s[tm.end():]
            break

    for tok in _TOKEN.finditer(s):
        pre = (tok["pre"] or "").upper().rstrip(".")
        post = (tok["post"] or "").upper()
        value = parse_number(tok["num"])
        if pre in ("Ø", "DIA") or post == "DIA":
            kind = "diameter"
        elif pre in ("R", "CR", "SR"):
            kind = "radius"
        elif pre == "M":
            kind = "thread"
        elif post in ("°", "DEG"):
            kind = "angle"
        else:
            kind = "linear"
        before = s[: tok.start()].rstrip()
        r = Reading(
            value=value,
            kind=kind,
            count=count if kind in ("diameter", "radius", "thread") or count else None,
            unit=_unit(tok["unit"]),
            alternate=before.endswith("["),
            reference=before.endswith("("),
        )
        if tok["pm"]:
            r.tol_plus = r.tol_minus = parse_number(tok["pm"])
        if tok["tp"]:
            r.tol_plus, r.tol_minus = parse_number(tok["tp"]), parse_number(tok["tm"])
        readings.append(r)
    return readings


def numbers_in(text: str) -> list[float]:
    """All numeric values in a text, ignoring kind (used to check arithmetic inputs)."""
    return [r.value for r in parse_dimension_text(text)]


_UNIT_HINTS = [
    (re.compile(r"\b(mm|millimet(er|re)s?)\b", re.I), "mm"),
    (re.compile(r"\b(inch|inches)\b|\bin\.?$|\bunits?\s*:?\s*in\b", re.I), "in"),
]


def unit_hints(texts: list[str]) -> dict[str, list[str]]:
    """Texts on the sheet that state the drawing's unit."""
    hits: dict[str, list[str]] = {"mm": [], "in": []}
    for t in texts:
        for rx, unit in _UNIT_HINTS:
            if rx.search(t):
                hits[unit].append(t)
    return {k: v[:5] for k, v in hits.items() if v}


_SCALE = re.compile(r"\b(\d+(?:\.\d+)?)\s*:\s*(\d+(?:\.\d+)?)\b")


def scale_hints(texts: list[str]) -> list[str]:
    return [t for t in texts if _SCALE.search(t)][:5]
