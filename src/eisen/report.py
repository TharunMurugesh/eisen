"""Per-part review report (docs/01 FR-16) and the job file for the nester (FR-15)."""

from __future__ import annotations

import csv
import json
from pathlib import Path

from .schema import Part, evidence_features, required_params
from .sheet import resolve_path, show_path
from .validate import Report


def _fmt(v) -> str:
    if isinstance(v, float):
        return f"{v:g}"
    return "—" if v is None else str(v)


def _evidence_cell(ev) -> tuple[str, str]:
    if ev is None:
        return "none", ""
    if ev.source == "printed":
        detail = f"'{ev.text}'" if ev.text else ""
        if ev.text_id:
            detail = (detail + f" ({ev.text_id})").strip()
    elif ev.source == "derived":
        detail = ev.calc or ""
    elif ev.source == "assumed":
        detail = (ev.rule or "") + (f"; {ev.calc}" if ev.calc else "")
    else:
        detail = ev.note or "measured from the drawing"
    if ev.note and ev.source != "scaled":
        detail += f" — {ev.note}"
    return ev.source, detail.replace("|", "/")


def part_report_md(part: Part, report: Report, dxf: dict | None = None, dxf_name: str | None = None) -> str:
    p = part.part
    d = report.as_dict(group_over=3)
    c = d["counts"]
    title = f"{p.id or 'Unnamed part'}" + (f" rev {p.revision}" if p.revision else "") + (f": {p.name}" if p.name else "")
    lines = [f"# {title}", "", "| | |", "|---|---|"]
    lines.append(f"| Material | {_fmt(p.material)} |")
    lines.append(f"| Thickness | {_fmt(p.thickness)} {part.units} |" if p.thickness else "| Thickness | — |")
    lines.append(f"| Quantity | {_fmt(p.quantity)} |")
    lines.append(f"| Units | {part.units} |")
    if part.source and part.source.file:
        drw = d["summary"].get("drawing", {})
        sha = drw.get("sha256", "")[:12]
        lines.append(f"| Drawing | {Path(part.source.file).name}, page {part.source.page}" + (f" (sha256 {sha}…)" if sha else "") + " |")
    if dxf is not None:
        passed = sum(1 for ch in dxf["checks"] if ch["ok"])
        lines.append(f"| DXF | {dxf_name or Path(dxf['path']).name}: {passed}/{len(dxf['checks'])} checks passed |")
    lines.append(f"| Status | {c['block']} blocking · {c['review']} to review · {c['info']} info |")
    lines += ["", "A person must approve this part before it is cut.", ""]

    review = [i for i in d["issues"] if i["severity"] in ("block", "review")]
    lines.append("## To review")
    lines.append("")
    lines += [f"- **{i['code']}** ({i['severity']}): {i['message']}" for i in review] or ["- Nothing."]
    lines.append("")

    lines += ["## Values and where they came from", "", "| Value | | Source | Evidence |", "|---|---|---|---|"]
    feats = evidence_features(part)
    for owner, f in feats:
        for key in required_params(f):
            value = "profile" if key == "geometry" else _fmt(getattr(f, key))
            src, detail = _evidence_cell(f.evidence.get(key))
            lines.append(f"| {owner}.{key} | {value} | {src} | {detail} |")
        if getattr(f, "type", "") == "slot":
            lines.append(f"| {owner}.length_type | {f.length_type} | interpretation | checked against the drawing |")
    for key in ("units", "material", "thickness", "quantity", "declared_mass_kg"):
        value = part.units if key == "units" else getattr(p, key)
        if value is None:
            continue
        src, detail = _evidence_cell(p.evidence.get(key))
        lines.append(f"| part.{key} | {_fmt(value)} | {src} | {detail} |")
    lines.append("")

    lines += ["## Checks", ""]
    mass = d["summary"].get("mass")
    if mass:
        decl = f", printed {mass['declared_kg']} kg" if "declared_kg" in mass else ""
        lines.append(f"- Mass: computed {mass['computed_kg']} kg ({mass['material_class']}, {mass['density_g_cm3']} g/cm³){decl}.")
    cc = d["summary"].get("crosscheck")
    if cc:
        feats_cc = cc.get("features", {})
        if feats_cc and "max_dev_mm" in next(iter(feats_cc.values())):
            worst = max(feats_cc.items(), key=lambda kv: kv[1]["max_dev_mm"])
            lines.append(f"- Drawn geometry: every feature within {cc['tolerance_mm']} mm of the drawing"
                         if all(v["ok"] for v in feats_cc.values())
                         else f"- Drawn geometry: worst {worst[0]} at {worst[1]['max_dev_mm']} mm (tolerance {cc['tolerance_mm']} mm)")
        elif feats_cc:
            measured = {k: v for k, v in feats_cc.items() if v.get("p95_dev_mm") is not None}
            if measured and all(v["ok"] for v in feats_cc.values()):
                worst = max(measured.items(), key=lambda kv: kv[1]["p95_dev_mm"])
                lines.append(f"- Drawn lines (image, 1 px = {cc['mm_per_px']} mm): every feature within {cc['tolerance_mm']} mm "
                             f"of the stroke centres; worst {worst[0]}, 95% of it within {worst[1]['p95_dev_mm']} mm")
            else:
                bad = ", ".join(k for k, v in feats_cc.items() if not v["ok"])
                lines.append(f"- Drawn lines (image): {bad} do not match the drawing (tolerance {cc['tolerance_mm']} mm)")
    if dxf is not None:
        for ch in dxf["checks"]:
            lines.append(f"- DXF {ch['check']}: {'pass' if ch['ok'] else 'FAIL'}" + (f" ({ch['detail']})" if ch["detail"] else ""))
    lines.append("")
    return "\n".join(lines)


JOB_COLUMNS = ["part_id", "revision", "material", "thickness", "units", "quantity", "dxf_file", "source_file", "source_page",
               "blocking", "to_review"]


def write_job_csv(part_files: list[str | Path], out_path: str | Path) -> dict:
    rows = []
    problems = []
    listed: set = set()
    for given in part_files:
        try:
            f = resolve_path(given)
        except ValueError as e:
            problems.append(f"{given}: {e}")
            continue
        if f in listed:
            problems.append(f"{f.name}: listed more than once; included once")
            continue
        listed.add(f)
        try:
            part = Part.model_validate_json(f.read_text())
        except (OSError, ValueError) as e:
            problems.append(f"{f.name}: {e}")
            continue
        stem = f.name.removesuffix(".mdf.json")
        dxf = f.with_name(stem + ".dxf")
        meta_file = f.with_name(stem + ".export.json")
        if not dxf.exists() or not meta_file.exists():
            missing = dxf.name if not dxf.exists() else meta_file.name
            problems.append(f"{f.name}: not an Eisen export ({missing} is missing next to it), so it was left out of the job")
            continue
        meta = json.loads(meta_file.read_text())
        rows.append({
            "part_id": part.part.id or stem, "revision": part.part.revision or "", "material": part.part.material or "",
            "thickness": f"{part.part.thickness:g}" if part.part.thickness else "", "units": part.units,
            "quantity": part.part.quantity or "", "dxf_file": dxf.name,
            "source_file": Path(part.source.file).name if part.source and part.source.file else "",
            "source_page": part.source.page if part.source else "",
            "blocking": meta.get("counts", {}).get("block", ""), "to_review": meta.get("counts", {}).get("review", ""),
        })
    seen: dict = {}
    for r in rows:
        seen.setdefault((r["part_id"], r["revision"]), []).append(r["dxf_file"])
    for (pid, rev), files in seen.items():
        if len(files) > 1:
            problems.append(f"{pid}{' rev ' + rev if rev else ''} is in the job {len(files)} times ({', '.join(files)}); "
                            "a nester would cut it that many times over, so check the quantities")
    out = resolve_path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=JOB_COLUMNS)
        w.writeheader()
        w.writerows(rows)
    groups: dict = {}
    for r in rows:
        key = f"{r['material']} {r['thickness']}{r['units']}"
        groups.setdefault(key, []).append(r["part_id"])
    return {"path": show_path(out), "rows": len(rows), "groups_by_material_and_thickness": groups, "problems": problems}
