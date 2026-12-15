"""Deterministic checks on a reading. Claude reads; this decides whether the reading holds up.

Severity: "block" stops export; "review" is exported but listed for the person approving;
"info" is context.
"""

from __future__ import annotations

import ast
import math
import operator
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

import shapely

from .crosscheck import ink_crosscheck, vector_crosscheck
from .geometry import Contour, density_for, mass_kg, net_area, part_contours
from .schema import (
    FIELD_KIND,
    Evidence,
    Part,
    PatternCut,
    ProfileOutline,
    RectOutline,
    evidence_features,
    expand_cutouts,
    required_params,
)
from .sheet import Page, Sheet, load_sheet, show_path
from .units import Reading, convert, mm_per_unit, normalize_text, parse_dimension_text

TAP_DRILL_MM = {2: 1.6, 2.5: 2.05, 3: 2.5, 4: 3.3, 5: 4.2, 6: 5.0, 8: 6.8, 10: 8.5, 12: 10.2, 14: 12.0, 16: 14.0, 20: 17.5}


@dataclass
class Issue:
    severity: str
    code: str
    message: str
    refs: list[str] = field(default_factory=list)


@dataclass
class Report:
    issues: list[Issue]
    summary: dict

    @property
    def ok_to_export(self) -> bool:
        return not any(i.severity == "block" for i in self.issues)

    def counts(self) -> dict:
        c = {"block": 0, "review": 0, "info": 0}
        for i in self.issues:
            c[i.severity] += 1
        return c

    def as_dict(self, group_over: int | None = None) -> dict:
        """group_over: report a code that occurs more than this many times (at one severity) once, with
        its count, every feature it names, and its first message as the example."""
        order = {"block": 0, "review": 1, "info": 2}
        issues = [asdict(i) for i in sorted(self.issues, key=lambda i: order[i.severity])]
        if group_over is not None:
            issues = group_issues(issues, group_over)
        return {"ok_to_export": self.ok_to_export, "counts": self.counts(), "issues": issues, "summary": self.summary}


def group_issues(issues: list[dict], over: int) -> list[dict]:
    n: dict = {}
    for i in issues:
        n[(i["severity"], i["code"])] = n.get((i["severity"], i["code"]), 0) + 1
    out, seen = [], {}
    for i in issues:
        key = (i["severity"], i["code"])
        if n[key] <= over:
            out.append(i)
        elif key in seen:
            g = seen[key]
            g["refs"] += [r for r in i["refs"] if r not in g["refs"]]
        else:
            g = dict(i, count=n[key], refs=list(i["refs"]),
                     message=f"{n[key]}× {i['code']}, for example: {i['message']}")
            seen[key] = g
            out.append(g)
    return out


# ---- arithmetic in evidence --------------------------------------------------------------------

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.Pow: operator.pow, ast.USub: operator.neg, ast.UAdd: operator.pos}


def safe_eval(expr: str) -> tuple[float, list[float]]:
    """Evaluate plain arithmetic ('70 - 15', '(120 - 20) / 2', 'sqrt(2) * 5'); return value and literals."""
    s = expr.replace("×", "*").replace("÷", "/").replace("−", "-").replace("^", "**").strip()
    if "=" in s:  # "y = 70 - 15" -> right-hand side
        s = s.split("=")[-1].strip()
    literals: list[float] = []

    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            literals.append(float(node.value))
            return float(node.value)
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](ev(node.left), ev(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](ev(node.operand))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "sqrt" and len(node.args) == 1:
            return math.sqrt(ev(node.args[0]))
        if isinstance(node, ast.Name) and node.id == "pi":
            return math.pi
        raise ValueError(f"not plain arithmetic: {ast.dump(node)[:60]}")

    return ev(ast.parse(s, mode="eval")), literals


# ---- matching printed numbers -------------------------------------------------------------------

def _candidates(readings: list[Reading], key: str, units: str) -> list[float]:
    kind = FIELD_KIND.get(key, "linear")
    out = []
    for r in readings:
        v = r.in_units(units)
        if kind == "diameter":
            if r.kind in ("diameter", "linear"):
                out.append(v)
            elif r.kind == "radius":
                out.append(2 * v)
        elif kind == "radius":
            if r.kind in ("radius", "linear"):
                out.append(v)
            elif r.kind == "diameter":
                out.append(v / 2)
        elif kind == "thickness":
            if r.kind in ("thickness", "linear"):
                out.append(v)
        elif kind == "angle":
            if r.kind in ("angle", "linear"):
                out.append(r.value)
        elif kind == "count":
            out.append(r.value)
            if r.count:
                out.append(float(r.count))
        elif kind == "mass":
            out.append(r.value)
        else:
            if r.kind in ("linear", "thickness"):
                out.append(v)
    return out


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= 1e-6 * max(1.0, abs(a), abs(b))


def _within_text(want: str) -> re.Pattern:
    """`want` inside a longer text, but never as part of a longer number: '20' is in '20 HOLES' and 'Ø20',
    not in '2026', '120' or '20.5'."""
    return re.compile(r"(?<![\d.])" + re.escape(want) + r"(?!\d|\.\d)")


def _norm_units_word(s: str) -> str:
    s = s.strip().lower().rstrip(".")
    return {"inch": "in", "inches": "in", '"': "in", "millimetre": "mm", "millimeter": "mm", "millimetres": "mm",
            "millimeters": "mm"}.get(s, s)


class _EvidenceChecker:
    def __init__(self, part: Part, page: Page | None):
        self.part = part
        self.page = page
        self.has_text = bool(page and page.texts)
        # text drawn as line strokes: the text layer, if any, holds only part of what is printed
        self.stroked = bool(page and page.stroked_text)
        self.unchecked_calcs = 0
        self.issues: list[Issue] = []
        self.unverifiable = 0
        self.page_numbers: set[float] = set()
        if page:
            for t in page.texts:
                for r in parse_dimension_text(t.text):
                    self.page_numbers.add(round(r.value, 9))
                    self.page_numbers.add(round(r.in_units(part.units), 9))
        self.cited_counts: dict[str, list[str]] = {}  # text key -> features citing it for "d"
        self.copies: dict[str, list[str]] = {}  # pattern id -> its copies, each of which a cited callout counts
        self.cited_reading: dict[str, Reading] = {}

    def _find_texts(self, ev: Evidence) -> tuple[list[str], str | None]:
        """Texts on the sheet matching the evidence. Returns (texts, error)."""
        if ev.text_id:
            if not self.page:
                return ([ev.text] if ev.text else []), None
            t = self.page.text_by_id(ev.text_id)
            if t is None:
                return [], f"text_id {ev.text_id} does not exist on page {self.page.number}"
            return [t.text], None
        if not ev.text:
            return [], "printed evidence needs a text_id or the text as printed"
        if not self.has_text:
            self.unverifiable += 1
            return [ev.text], None
        want = normalize_text(ev.text).lower()
        hits = [t.text for t in self.page.texts if normalize_text(t.text).lower() == want]
        if not hits and len(want) >= 2 and not self.stroked:
            rx = _within_text(want)
            hits = [t.text for t in self.page.texts if rx.search(normalize_text(t.text).lower())]
        if not hits and self.stroked:
            self.unverifiable += 1  # most likely drawn as strokes, not missing
            return [ev.text], None
        if not hits:
            return [ev.text], f"the text '{ev.text}' is not on page {self.page.number}"
        return hits, None

    def check(self, owner: str, key: str, value, ev: Evidence | None, assumed: list, unsourced: list):
        if ev is None:
            unsourced.append(key)
            return
        label = f"{owner}.{key}"
        if ev.source == "printed":
            texts, err = self._find_texts(ev)
            if err and "not on page" in err:
                self.issues.append(Issue("review", "PRINTED_NOT_FOUND", f"{label}: {err}. Use the text_id from get_text.", [owner]))
            elif err:
                self.issues.append(Issue("block", "EVIDENCE_INVALID", f"{label}: {err}.", [owner]))
                return
            if isinstance(value, str):
                if key == "units":
                    ok = any(_norm_units_word(w) == value for t in texts for w in normalize_text(t).replace(":", " ").split())
                else:
                    ok = any(normalize_text(value).lower() in normalize_text(t).lower() for t in texts)
                if texts and not ok:
                    self.issues.append(Issue("block", "PRINTED_MISMATCH", f"{label} = '{value}' but the cited text reads '{texts[0]}'.", [owner]))
                return
            readings = [r for t in texts for r in parse_dimension_text(t)]
            if key == "d" and any(r.kind == "thread" for r in readings):
                th = next(r for r in readings if r.kind == "thread")
                drill = TAP_DRILL_MM.get(th.value)
                hint = f" (tap drill for M{th.value:g} coarse is {drill} mm)" if drill else ""
                self.issues.append(Issue("review", "THREAD_HOLE",
                                         f"{label} cites a thread callout '{texts[0]}'. The cut diameter is a shop decision{hint}: "
                                         "record it as assumed with that rule, or ask the user.", [owner]))
                return
            cands = _candidates(readings, key, self.part.units)
            if not any(_close(float(value), c) for c in cands):
                shown = ", ".join(f"{c:g}" for c in cands[:4]) or "no matching number"
                self.issues.append(Issue("block", "PRINTED_MISMATCH",
                                         f"{label} = {float(value):g} but the cited text '{texts[0] if texts else ev.text}' gives {shown}.", [owner]))
            if key == "d" and texts:
                tkey = ev.text_id or normalize_text(texts[0])
                self.cited_counts.setdefault(tkey, []).extend(self.copies.get(owner, [owner]))
                if readings:
                    self.cited_reading[tkey] = readings[0]
        elif ev.source == "derived":
            if not ev.calc:
                self.issues.append(Issue("block", "EVIDENCE_INVALID", f"{label}: derived evidence needs the arithmetic in calc.", [owner]))
                return
            self._check_calc(owner, key, value, ev.calc)
        elif ev.source == "assumed":
            if not ev.rule:
                self.issues.append(Issue("block", "EVIDENCE_INVALID", f"{label}: assumed evidence needs a rule saying why.", [owner]))
                return
            if ev.calc:
                self._check_calc(owner, key, value, ev.calc)
            assumed.append((key, ev.rule))
        elif ev.source == "scaled":
            self.issues.append(Issue("review", "SCALED_VALUE",
                                     f"{label} was measured from the drawing, not printed. It needs a person's approval before cutting.", [owner]))

    def _check_calc(self, owner, key, value, calc):
        label = f"{owner}.{key}"
        try:
            result, literals = safe_eval(calc)
        except (ValueError, SyntaxError, ZeroDivisionError) as e:
            self.issues.append(Issue("block", "EVIDENCE_INVALID", f"{label}: can't evaluate calc '{calc}': {e}", [owner]))
            return
        if not _close(float(value), result):
            self.issues.append(Issue("block", "DERIVED_MISMATCH", f"{label} = {float(value):g} but its calc '{calc}' gives {result:g}.", [owner]))
        if self.has_text and self.stroked:
            self.unchecked_calcs += 1
        elif self.has_text:
            missing = [v for v in literals if not (v <= 4 and float(v).is_integer()) and v != 0.5 and round(v, 9) not in self.page_numbers]
            if missing:
                self.issues.append(Issue("review", "CALC_NUMBER_NOT_PRINTED",
                                         f"{label}: the calc uses {', '.join(f'{m:g}' for m in missing)}, which is not printed on the sheet.", [owner]))

    def finish(self):
        for tkey, owners in self.cited_counts.items():
            r = self.cited_reading.get(tkey)
            if r and r.count and r.count != len(owners):
                self.issues.append(Issue("review", "COUNT_MISMATCH",
                                         f"The callout '{tkey}' says {r.count} holes but {len(owners)} feature(s) cite it: {', '.join(owners)}.", owners))
        if self.stroked and (self.unverifiable or self.unchecked_calcs):
            what = [f"{self.unverifiable} printed value(s)"] if self.unverifiable else []
            what += [f"the numbers in {self.unchecked_calcs} calculation(s)"] if self.unchecked_calcs else []
            self.issues.append(Issue("review", "TEXT_NOT_VERIFIABLE",
                                     f"{' and '.join(what)} could not be checked against the text: this drawing's dimensions are "
                                     "drawn as line strokes, not text. The drawn geometry was still compared with the reading. "
                                     "A person should confirm the printed values.", []))
        elif self.unverifiable and self.page is not None:      # no drawing at all is reported on its own
            self.issues.append(Issue("info", "TEXT_NOT_VERIFIABLE",
                                     f"{self.unverifiable} printed value(s) could not be checked: the drawing has no text layer "
                                     "(an image, a scan, or text drawn as lines). A person should confirm them.", []))


# ---- the check -------------------------------------------------------------------------------------

def _resolve_source(part: Part, sheet: Sheet | None) -> tuple[Sheet | None, Page | None, list[Issue]]:
    issues = []
    if sheet is None and part.source and part.source.file:
        try:
            sheet = load_sheet(part.source.file)
        except (OSError, ValueError) as e:
            issues.append(Issue("review", "SOURCE_NOT_FOUND", f"Can't open the drawing '{part.source.file}': {e}. Nothing was checked against it.", []))
    elif sheet is None:
        issues.append(Issue("review", "NOT_CHECKED_AGAINST_DRAWING",
                            "No drawing was given (source.file), so the reading was checked only for its own consistency: not "
                            "against the drawn lines, nor against the drawing's text. A person should compare the DXF with the "
                            "drawing; or check it again with the drawing.", []))
    page = None
    if sheet is not None:
        try:
            page = sheet.page(part.source.page if part.source else 1)
        except ValueError as e:
            issues.append(Issue("block", "SOURCE_PAGE", str(e), []))
    return sheet, page, issues


def check_part(part: Part, sheet: Sheet | None = None, tol_mm: float = 0.05) -> Report:
    issues: list[Issue] = []
    summary: dict = {"units": part.units}
    u = part.units

    # identity and part data
    ids = [c.id for c in expand_cutouts(part)] + [c.id for c in part.cutouts if isinstance(c, PatternCut)]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        issues.append(Issue("block", "DUPLICATE_ID", f"Feature ids must be unique: {', '.join(dupes)}.", dupes))
    if "outline" in ids:
        issues.append(Issue("block", "DUPLICATE_ID", "'outline' is reserved; rename that cutout.", ["outline"]))
    info = part.part
    if not info.material:
        issues.append(Issue("review", "MATERIAL_MISSING", "Material is not given, so the DXF and the job file carry none: the nest "
                            "needs it before cutting. Nothing was assumed.", []))
    if not info.thickness:
        issues.append(Issue("review", "THICKNESS_MISSING", "Thickness is not given, so the DXF and the job file carry none: the nest "
                            "needs it before cutting. Nothing was assumed, and the mass was not checked.", []))
    if not info.quantity:
        issues.append(Issue("review", "QUANTITY_MISSING", "Quantity is missing; it usually comes from the order.", []))
    if not info.id:
        issues.append(Issue("review", "PART_ID_MISSING", "Part id is missing; the DXF file name will use the drawing's file name.", []))

    # geometry
    outline, cuts, gerrors = part_contours(part)
    for e in gerrors:
        issues.append(Issue("block", "GEOMETRY_INVALID", str(e), [e.owner]))
    if outline is None:
        summary["counts"] = None
        return Report(issues, summary)

    ox0, oy0, ox1, oy1 = outline.bbox()
    summary["outline_bbox"] = [round(v, 6) for v in (ox0, oy0, ox1, oy1)]
    if isinstance(part.outline, ProfileOutline) and (abs(ox0) > 1e-6 or abs(oy0) > 1e-6):
        issues.append(Issue("review", "FRAME_ORIGIN",
                            f"The outline's lower-left corner is at ({ox0:g}, {oy0:g}); the frame puts it at (0, 0).", ["outline"]))
    step = max(min(ox1 - ox0, oy1 - oy0) / 2000, 1e-4)
    opoly = outline.to_polygon(step)
    if not opoly.is_valid:
        issues.append(Issue("block", "OUTLINE_INVALID", f"The outline crosses itself: {shapely.is_valid_reason(opoly)}.", ["outline"]))
    min_web = info.thickness if info.thickness else convert(1.0, "mm", u)
    polys = {}
    for ct in cuts:
        pg = ct.to_polygon(step)
        polys[ct.owner] = pg
        if not pg.is_valid:
            issues.append(Issue("block", "CUTOUT_INVALID", f"{ct.owner} crosses itself.", [ct.owner]))
            continue
        if not opoly.contains(pg):
            issues.append(Issue("block", "CUTOUT_OUTSIDE", f"{ct.owner} is not fully inside the outline.", [ct.owner]))
            continue
        web = pg.exterior.distance(opoly.exterior)
        if web < min_web - 1e-9:
            issues.append(Issue("review", "THIN_WEB",
                                f"{ct.owner} is {web:.3g} {u} from the edge, less than {'the thickness' if info.thickness else '1 mm'} ({min_web:g} {u}).", [ct.owner]))
    names = list(polys)
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            a, b = polys[names[i]], polys[names[j]]
            if not (a.is_valid and b.is_valid):
                continue
            if a.intersects(b):
                issues.append(Issue("block", "CUTOUTS_OVERLAP", f"{names[i]} and {names[j]} overlap.", [names[i], names[j]]))
            elif a.distance(b) < min_web - 1e-9:
                issues.append(Issue("review", "THIN_WEB",
                                    f"{names[i]} and {names[j]} are {a.distance(b):.3g} {u} apart, less than {min_web:g} {u}.", [names[i], names[j]]))

    # nearly equal sizes that are not both printed separately: a drafting slip?
    bases = [(o, f) for o, f in evidence_features(part)[1:] if f.type != "pattern"]  # a pattern's copies are equal by definition
    sized = [(o, c, k) for o, c in bases for k in ("d", "width", "length", "height") if hasattr(c, k)]
    for i in range(len(sized)):
        for j in range(i + 1, len(sized)):
            (o1, c1, k1), (o2, c2, k2) = sized[i], sized[j]
            if c1.type != c2.type or k1 != k2:
                continue
            v1, v2 = getattr(c1, k1), getattr(c2, k2)
            if 0 < abs(v1 - v2) <= 0.05 * max(v1, v2):
                e1, e2 = c1.evidence.get(k1), c2.evidence.get(k2)
                separately_printed = (e1 and e2 and e1.source == e2.source == "printed"
                                      and (e1.text_id or e1.text) != (e2.text_id or e2.text))
                if not separately_printed:
                    issues.append(Issue("review", "NEAR_EQUAL",
                                        f"{o1}.{k1} = {v1:g} and {o2}.{k2} = {v2:g} are nearly equal. Should they be the same?",
                                        [o1, o2]))

    # evidence
    sheet, page, src_issues = _resolve_source(part, sheet)
    issues += src_issues
    checker = _EvidenceChecker(part, page)
    checker.copies = {c.id: [k.id for k in c.copies()] for c in part.cutouts if isinstance(c, PatternCut)}
    features = evidence_features(part)
    for owner, f in features:
        assumed: list = []
        unsourced: list = []
        for key in required_params(f):
            value = getattr(f, key) if key != "geometry" else 0.0
            ev = f.evidence.get(key)
            if key == "geometry" and ev is not None and ev.source == "printed":
                if not (ev.text_id or ev.text):
                    checker.check(owner, key, value, ev, assumed, unsourced)
                continue  # a whole profile is checked against the drawing, not a single number
            checker.check(owner, key, value, ev, assumed, unsourced)
        if unsourced:
            issues.append(Issue("review", "UNSOURCED", f"{owner}: no evidence for {', '.join(unsourced)}. Every value needs a source.", [owner]))
        if assumed:
            issues.append(Issue("review", "ASSUMED",
                                f"{owner}: " + "; ".join(f"{k} assumed ({r})" for k, r in assumed), [owner]))
    pe = info.evidence
    for key, value in (("units", part.units), ("material", info.material), ("thickness", info.thickness),
                       ("quantity", info.quantity), ("declared_mass_kg", info.declared_mass_kg)):
        if value is None:
            continue
        ev = pe.get(key)
        if ev is None:
            if key in ("units", "material", "thickness"):
                issues.append(Issue("review", "UNSOURCED", f"part.{key}: no evidence. Say where it was read.", ["part"]))
            continue
        assumed, unsourced = [], []
        checker.check("part", key, value, ev, assumed, unsourced)
        if assumed:
            issues.append(Issue("review", "ASSUMED", f"part.{key} assumed ({assumed[0][1]})", ["part"]))
    checker.finish()
    issues += checker.issues

    # mass
    m = mass_kg(part, outline, cuts)
    area = net_area(outline, cuts)
    summary["net_area"] = round(area, 6)
    summary["contours"] = 1 + len(cuts)
    if m:
        kg, rho, label = m
        summary["mass"] = {"computed_kg": round(kg, 4), "density_g_cm3": rho, "material_class": label}
        if info.declared_mass_kg:
            txt = str(info.declared_mass_kg)
            ev = pe.get("declared_mass_kg")
            if ev and ev.text:
                txt = normalize_text(ev.text).split()[0]
            decimals = len(txt.split(".")[1]) if "." in txt else 0
            allowed = 0.5 * 10 ** -decimals + 0.02 * info.declared_mass_kg
            summary["mass"]["declared_kg"] = info.declared_mass_kg
            if abs(kg - info.declared_mass_kg) <= allowed:
                issues.append(Issue("info", "MASS_OK", f"Computed mass {kg:.3f} kg matches the printed {info.declared_mass_kg} kg ({label}, {rho} g/cm³).", []))
            else:
                # drafters often leave the holes, or every cutout, out of the printed mass
                hint = ""
                for leave_out, what in ((lambda c: c.kind == "circle", "the round holes"), (lambda c: True, "any cutouts")):
                    kept = [c for c in cuts if not leave_out(c)]
                    if len(kept) == len(cuts):
                        continue
                    alt = mass_kg(part, outline, kept)[0]
                    if abs(alt - info.declared_mass_kg) <= allowed:
                        hint = (f" Without {what} it would be {alt:.3f} kg, which matches: the printed mass probably leaves them out, "
                                "so this is likely not a misreading.")
                        break
                issues.append(Issue("review", "MASS_MISMATCH",
                                    f"Computed mass {kg:.3f} kg ({label}, {rho} g/cm³) does not match the printed {info.declared_mass_kg} kg "
                                    f"(allowed ±{allowed:.3f} kg)."
                                    + (hint or " A dimension, the thickness or a feature may be misread."), []))
    elif info.material:
        known = density_for(info.material)
        if known is None:
            summary["material_class"] = "unknown"
            issues.append(Issue("review", "MATERIAL_UNRECOGNISED",
                                f"Material '{info.material}' is not in Eisen's material table, so its class and density are unknown "
                                "and nothing was assumed for it. Check the material as printed"
                                + ("; the printed mass was not checked." if info.declared_mass_kg else "."), ["part"]))
        else:
            summary["material_class"] = known[1]
            if info.declared_mass_kg:
                issues.append(Issue("info", "MASS_NOT_CHECKED",
                                    f"'{info.material}' is {known[1]}, which has no single density, so the printed mass was not checked.", []))

    # against the drawing. Features with values that are not printed have the drawing as their only
    # evidence, so a disagreement with it blocks export.
    strict = set()
    for owner, f in features:
        for key in required_params(f):
            ev = f.evidence.get(key)
            if ev is None or ev.source in ("assumed", "scaled"):
                strict.add(owner)
        if getattr(f, "type", None) == "slot":
            strict.add(owner)  # length_type is an interpretation only the drawing can confirm
    for c in part.cutouts:  # the drawing checks a pattern copy by copy
        if isinstance(c, PatternCut) and c.id in strict:
            strict.update(k.id for k in c.copies())
    view = part.source.view if part.source else None
    if sheet is not None and page is not None and not gerrors:
        if view is None:
            issues.append(Issue("review", "NO_PLACEMENT",
                                "source.view is missing, so the reading was not compared with the drawn geometry. Add origin and scale.", []))
        elif page.has_vectors:
            found, cstats = vector_crosscheck(part, outline, cuts, page, view, tol_mm, strict)
            summary["crosscheck"] = cstats
            issues += [Issue(f.severity, f.code, f.message, f.refs) for f in found]
        else:
            found, cstats = ink_crosscheck(part, outline, cuts, sheet, page.number, view, strict=strict)
            summary["crosscheck"] = cstats
            issues += [Issue(f.severity, f.code, f.message, f.refs) for f in found]
        summary["drawing"] = {"file": show_path(sheet.path), "sha256": sheet.sha256, "page": page.number}

    report = Report(issues, summary)
    summary["counts"] = report.counts()
    return report


def contours_for_export(part: Part) -> tuple[Contour, list[Contour]]:
    outline, cuts, errors = part_contours(part)
    if errors or outline is None:
        raise ValueError("; ".join(str(e) for e in errors))
    return outline, cuts
