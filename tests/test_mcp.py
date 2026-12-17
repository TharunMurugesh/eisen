"""The server through the MCP protocol: in-process, and once over stdio as Claude Code runs it."""

import asyncio
import csv
import json
from pathlib import Path

import pytest
from mcp import Client, StdioServerParameters

from eisen.server import server

ROOT = Path(__file__).resolve().parents[1]
TOOLS = {"list_drawings", "open_drawing", "view_region", "get_text", "get_geometry", "place_view", "check_part", "overlay_part",
         "export_dxf", "write_job_file"}


def call(tool, args):
    async def go():
        async with Client(server) as c:
            return await c.call_tool(tool, args)
    return asyncio.run(go())


def texts(res):
    return [b.text for b in res.content if b.type == "text"]


def images(res):
    return [b for b in res.content if b.type == "image"]


def test_tools_and_schema():
    async def go():
        async with Client(server) as c:
            tools = {t.name: t for t in (await c.list_tools()).tools}
            prompts = [p.name for p in (await c.list_prompts()).prompts]
            return tools, prompts
    tools, prompts = asyncio.run(go())
    assert set(tools) == TOOLS
    assert "read_drawing" in prompts
    schema = json.dumps(tools["check_part"].input_schema)
    for name in ("CircleCut", "SlotCut", "Evidence", "View", "length_type"):
        assert name in schema


def test_open_and_read(drawings):
    path = str(drawings["mounting_plate"][0])
    res = call("open_drawing", {"path": path})
    assert not res.is_error
    summary = json.loads(texts(res)[0])
    assert summary["page_info"][0]["circles"] == 4
    assert summary["unit_hints"] == {"mm": ["mm"]}
    assert len(images(res)) == 1
    lines = texts(call("get_text", {"path": path, "contains": "Ø"}))[0].splitlines()
    item = json.loads(lines[1])
    assert item["text"] == "4×Ø6.6" and item["angle"] == -45
    geo = texts(call("get_geometry", {"path": path, "min_width": 0.45, "x0": 40, "y0": 65, "x1": 170, "y1": 145}))[0].splitlines()
    rows = [json.loads(r) for r in geo[1:]]
    assert sum(1 for r in rows if r["type"] == "circle") == 4
    res = call("view_region", {"path": path, "x0": 40, "y0": 60, "x1": 170, "y1": 150})
    assert len(images(res)) == 1


def checked(part) -> str:
    return json.loads(texts(call("check_part", {"part": part}))[0])["part_ref"]


def test_check_overlay_export_and_job(drawings, mp_reading, tmp_path):
    res = call("check_part", {"part": mp_reading})
    report = json.loads(texts(res)[0])
    assert report["ok_to_export"]
    res = call("overlay_part", {"part_ref": report["part_ref"]})
    assert len(images(res)) == 1
    res = call("export_dxf", {"part_ref": report["part_ref"], "out_dir": str(tmp_path)})
    out = json.loads(texts(res)[0])
    assert out["exported"] and out["dxf_verified"]
    for key in ("dxf", "mdf_json", "report"):
        assert Path(out[key]).exists()
    assert "Values and where they came from" in Path(out["report"]).read_text()
    res = call("write_job_file", {"part_files": [out["mdf_json"]], "out_path": str(tmp_path / "job.csv")})
    job = json.loads(texts(res)[0])
    assert job["rows"] == 1 and not job["problems"]
    row = next(csv.DictReader(open(tmp_path / "job.csv")))
    assert (row["part_id"], row["material"], row["thickness"], row["dxf_file"]) == (
        "BRK-120-70-5", "S235JR", "5", "BRK-120-70-5_S235JR_5mm.dxf")


def test_checked_part_is_referenced_not_resent(mp_reading, tmp_path):
    ref = json.loads(texts(call("check_part", {"part": mp_reading}))[0])["part_ref"]
    assert len(images(call("overlay_part", {"part_ref": ref}))) == 1
    out = json.loads(texts(call("export_dxf", {"part_ref": ref, "out_dir": str(tmp_path)}))[0])
    assert out["exported"] and out["dxf_verified"]
    changed = dict(mp_reading, notes=["changed"])
    assert json.loads(texts(call("check_part", {"part": changed}))[0])["part_ref"] != ref
    res = call("export_dxf", {"part_ref": "part:000000000000", "out_dir": str(tmp_path)})
    assert res.is_error and "check_part" in texts(res)[0]
    for tool in ("overlay_part", "export_dxf"):              # the part's schema goes to the model once, with check_part
        assert call(tool, {"part": mp_reading}).is_error


def test_one_shape_exported_as_several_items(mp_reading, tmp_path):
    ref = json.loads(texts(call("check_part", {"part": mp_reading}))[0])["part_ref"]
    items = [{"id": "ITEM-4", "quantity": 1},
             {"id": "ITEM-5", "material": "RUBBER", "thickness": 3, "quantity": 1, "declared_mass_kg": None,
              "evidence": {"material": {"source": "assumed", "rule": "from the parts list, item 5"},
                           "thickness": {"source": "assumed", "rule": "from the parts list, item 5"}}}]
    out = json.loads(texts(call("export_dxf", {"part_ref": ref, "items": items, "out_dir": str(tmp_path)}))[0])
    steel, rubber = out["items"]
    assert steel["exported"] and rubber["exported"]
    assert Path(steel["dxf"]).name == "ITEM-4_S235JR_5mm.dxf" and Path(rubber["dxf"]).name == "ITEM-5_RUBBER_3mm.dxf"
    assert any(r.startswith("ASSUMED") for r in rubber["to_review"])
    job = json.loads(texts(call("write_job_file", {"part_files": [steel["mdf_json"], rubber["mdf_json"]],
                                                    "out_path": str(tmp_path / "job.csv")}))[0])
    assert job["rows"] == 2 and len(job["groups_by_material_and_thickness"]) == 2
    res = call("export_dxf", {"part_ref": ref, "items": [{"id": "X"}, {"id": "X"}], "out_dir": str(tmp_path)})
    assert res.is_error and "same file" in texts(res)[0]


@pytest.mark.parametrize("name", ["mounting_plate", "half"])
def test_view_is_placed_from_the_outline_size(drawings, name):
    path, meta = drawings[name]
    out = json.loads(texts(call("place_view", {"path": str(path), "width": 120, "height": 70,
                                               "x0": 20, "y0": 40, "x1": 200, "y1": 170}))[0])
    best = out["best"]
    assert best["origin"] == pytest.approx(meta["view"]["origin"], abs=0.01)
    assert best["scale"] == pytest.approx(meta["view"]["scale"], rel=1e-4) and best["rotation"] == 0


def test_job_leaves_out_what_was_not_exported(mp_reading, tmp_path):
    """A job must only name DXFs that exist and passed the checks; duplicates would be cut twice."""
    out = json.loads(texts(call("export_dxf", {"part_ref": checked(mp_reading), "out_dir": str(tmp_path)}))[0])
    reading = tmp_path / "reading.mdf.json"  # a reading that was never exported
    reading.write_text(json.dumps(mp_reading))
    copy = tmp_path / "copy" / Path(out["mdf_json"]).name  # the same part exported a second time
    copy.parent.mkdir()
    for f in Path(out["mdf_json"]).parent.glob(Path(out["mdf_json"]).name.removesuffix(".mdf.json") + ".*"):
        (copy.parent / f.name).write_bytes(f.read_bytes())
    files = [out["mdf_json"], out["mdf_json"], str(reading), str(copy)]
    job = json.loads(texts(call("write_job_file", {"part_files": files, "out_path": str(tmp_path / "job.csv")}))[0])
    assert job["rows"] == 2  # the export and its copy; the reading is left out, the repeat counted once
    problems = " | ".join(job["problems"])
    assert "listed more than once" in problems
    assert "reading.mdf.json: not an Eisen export" in problems
    assert "is in the job 2 times" in problems
    assert all(r["dxf_file"] != "reading.dxf" for r in csv.DictReader(open(tmp_path / "job.csv")))


def test_export_refuses_blocking_issues(mp_reading, tmp_path):
    mp_reading["cutouts"][0]["d"] = 6.8
    out = json.loads(texts(call("export_dxf", {"part_ref": checked(mp_reading), "out_dir": str(tmp_path)}))[0])
    assert out["exported"] is False
    assert any(i["code"] == "PRINTED_MISMATCH" for i in out["blocking"])
    assert not list(tmp_path.glob("*.dxf"))


def test_bad_input_is_a_clear_error():
    res = call("check_part", {"part": {"units": "mm", "outline": {"type": "rect", "width": 10, "height": 5},
                                       "cutouts": [{"id": "H", "type": "circle", "x": 1, "y": 1, "diameter": 2}]}})
    assert res.is_error
    assert "diameter" in " ".join(texts(res))
    res = call("open_drawing", {"path": "/no/such/file.pdf"})
    assert res.is_error and "/no/such/file.pdf" in texts(res)[0]  # the reason reaches the model


def test_stdio_server_as_claude_code_runs_it(drawings):
    """Spawn `eisen-mcp` over stdio, list the tools and read text: the real protocol path."""
    params = StdioServerParameters(command="uv", args=["run", "--quiet", "eisen-mcp"], cwd=str(ROOT))

    async def go():
        async with Client(params, read_timeout_seconds=120) as c:
            tools = {t.name for t in (await c.list_tools()).tools}
            res = await c.call_tool("get_text", {"path": str(drawings["mounting_plate"][0]), "contains": "S235"})
            return tools, res
    tools, res = asyncio.run(go())
    assert tools == TOOLS
    assert json.loads(texts(res)[0].splitlines()[1])["text"] == "S235JR"
