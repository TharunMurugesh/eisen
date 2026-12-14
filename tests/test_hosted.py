"""Eisen as a public server: workspaces, the upload and download routes, and tools that reach nothing else."""

import asyncio
import json
import os
import shutil
import time

import pytest
from mcp import Client
from starlette.testclient import TestClient

from eisen import download_view, hosted, pages, sheet
from eisen.server import INSTRUCTIONS, serve_hosted, serve_local, server

URL = "https://eisen.example"


@pytest.fixture()
def hosting(tmp_path):
    h = serve_hosted(tmp_path / "data", URL, keep_days=7)
    yield h
    serve_local()


def call(tool, args):
    async def go():
        async with Client(server) as c:
            return await c.call_tool(tool, args)
    return asyncio.run(go())


def text(res):
    return next(b.text for b in res.content if b.type == "text")


def test_paths_stay_in_workspaces(hosting, tmp_path):
    ws = hosting.new_workspace()
    (hosting.data / ws / "a.pdf").write_bytes(b"%PDF")
    want = (hosting.data / ws / "a.pdf").resolve()
    assert sheet.resolve_path(f"{ws}/a.pdf") == want
    assert sheet.resolve_path(f"{URL}/files/{ws}/a.pdf") == want
    assert sheet.resolve_path(f"/files/{ws}/a.pdf") == want
    assert sheet.resolve_path(str(want)) == want          # a path the server returned itself
    assert sheet.show_path(want) == f"{ws}/a.pdf"
    secret = tmp_path / "secret.pdf"
    secret.write_bytes(b"%PDF")
    os.symlink(secret, hosting.data / ws / "link.pdf")
    for bad in ("/etc/passwd", str(secret), "a.pdf", f"{ws}/../{ws}/a.pdf", "../data", "~/x.pdf",
                f"{ws}/link.pdf", "short/a.pdf", f"{URL}/files/../secret.pdf"):
        with pytest.raises(ValueError):
            sheet.resolve_path(bad)
    with pytest.raises(ValueError, match="expired"):
        sheet.resolve_path("A" * 22 + "/a.pdf")


def test_workspaces_expire(hosting):
    old, new = hosting.new_workspace(), hosting.new_workspace()
    past = time.time() - 8 * 86400
    os.utime(hosting.data / old, (past, past))
    assert hosting.expire() == [old]
    assert (hosting.data / new).is_dir()


def test_upload_and_download(hosting, drawings):
    pdf = drawings["mounting_plate"][0].read_bytes()
    with TestClient(server.streamable_http_app(host="0.0.0.0")) as web:
        home = web.get("/")
        assert home.status_code == 200 and f"{URL}/mcp" in home.text
        assert web.get("/health").json() == {"ok": True}
        r = web.post("/w", follow_redirects=False)
        assert r.status_code == 303
        ws = r.headers["location"].removeprefix("/w/")
        assert hosting.workspace(ws) is not None

        r = web.put(f"/w/{ws}/files/mounting%20plate.pdf", content=pdf)
        assert r.status_code == 200 and r.json()["path"] == f"{ws}/mounting plate.pdf"
        assert web.put(f"/w/{ws}/files/run.sh", content=b"x").status_code == 415
        assert web.put(f"/w/{ws}/files/%2E%2E%2Fx.pdf", content=b"x").status_code in (200, 404)  # stored flat if at all
        assert not (hosting.data / "x.pdf").exists()
        assert web.put("/w/" + "A" * 22 + "/files/a.pdf", content=b"x").status_code == 404
        hosting.max_file_mb = 0.001
        assert web.put(f"/w/{ws}/files/big.pdf", content=b"x" * 2000).status_code == 413
        hosting.max_file_mb = 30

        page = web.get(f"/w/{ws}")
        assert "mounting plate.pdf" in page.text and f"{ws}/mounting plate.pdf" in page.text
        assert page.headers["referrer-policy"] == "no-referrer"
        got = web.get(f"/files/{ws}/mounting%20plate.pdf")
        assert got.status_code == 200 and got.content == pdf
        for bad in ("/files/../secret", f"/files/{ws}/missing.pdf", "/files/" + "A" * 22 + "/a.pdf"):
            assert web.get(bad).status_code == 404

        assert web.post(f"/w/{ws}/delete", follow_redirects=False).status_code == 303
        assert hosting.workspace(ws) is None
        assert "No such workspace" in web.get(f"/w/{ws}").text


def test_tools_on_a_hosted_server(hosting, drawings, mp_reading):
    async def listing():
        async with Client(server) as c:
            return {t.name for t in (await c.list_tools()).tools}, c.instructions
    tools, instructions = asyncio.run(listing())
    assert "new_workspace" in tools and "new_workspace" in instructions

    made = json.loads(text(call("new_workspace", {})))
    ws = made["workspace"]
    assert made["upload_link"] == f"{URL}/w/{ws}"
    shutil.copy(drawings["mounting_plate"][0], hosting.data / ws / "plate.pdf")

    listed = json.loads(text(call("list_drawings", {"folder": ws})))
    assert [d["path"] for d in listed["drawings"]] == [f"{ws}/plate.pdf"]
    opened = json.loads(text(call("open_drawing", {"path": f"{ws}/plate.pdf"})))
    assert opened["file"] == f"{ws}/plate.pdf"

    res = call("open_drawing", {"path": str(drawings["mounting_plate"][0])})
    assert res.is_error and "new_workspace" in text(res)
    res = call("list_drawings", {"folder": "/"})
    assert res.is_error

    mp_reading["source"]["file"] = f"{ws}/plate.pdf"
    out = json.loads(text(call("export_dxf", {"part": mp_reading})))
    assert out["exported"] and out["dxf_verified"]
    assert out["dxf"].startswith(f"{ws}/eisen_out/")
    assert out["downloads"]["dxf"] == f"{URL}/files/{out['dxf']}"
    assert (hosting.data / out["dxf"]).is_file()
    res = call("export_dxf", {"part": mp_reading, "out_dir": "/tmp/elsewhere"})
    assert res.is_error

    job = json.loads(text(call("write_job_file", {"part_files": [out["downloads"]["mdf_json"]], "out_path": f"{ws}/eisen_out/job.csv"})))
    assert job["rows"] == 1 and job["path"] == f"{ws}/eisen_out/job.csv"
    assert job["downloads"]["job"] == f"{URL}/files/{ws}/eisen_out/job.csv"


def test_local_again_after_hosting(tmp_path):
    serve_hosted(tmp_path / "d", URL)
    serve_local()
    assert hosted.HOSTING is None
    assert sheet.resolve_path(str(tmp_path)) == tmp_path.resolve()
    assert server.instructions == INSTRUCTIONS


def test_home_page_guides(hosting):
    with TestClient(server.streamable_http_app(host="0.0.0.0")) as web:
        text = web.get("/").text
    assert pages.REPO in text and '<select id="pick">' in text
    ids = [g[0] for g in pages.guides(URL)]
    assert len(ids) == len(set(ids))
    for i in ids:
        assert f"<option value='{i}'>" in text and f"id='guide-{i}'" in text
    for section in ("id=\"what\"", "id=\"why\"", "id=\"setup\"", "id=\"plans\""):
        assert section in text
    assert "action=\"/w\"" not in text            # documentation only: no upload form


def test_export_without_drawing_or_material(hosting):
    """Read from a picture in the chat: no drawing on the server, no material or thickness. It still exports."""
    pr = lambda t: {"source": "printed", "text": t}
    part = {"format": "MDF", "version": "0.1", "units": "mm",
            "part": {"id": "FL-1", "evidence": {"id": pr("FL-1")}},
            "outline": {"type": "rect", "width": 200, "height": 100, "evidence": {"width": pr("200"), "height": pr("100")}},
            "cutouts": [{"id": "H1", "type": "circle", "x": 20, "y": 20, "d": 10,
                         "evidence": {"x": pr("20"), "y": pr("20"), "d": pr("Ø10")}}]}
    out = json.loads(text(call("export_dxf", {"part": part})))
    assert out["exported"] and out["dxf_verified"], out
    assert any(m.startswith("MATERIAL_MISSING") for m in out["to_review"])
    ws, folder, name = out["dxf"].split("/")
    assert folder == "eisen_out" and name == "FL-1.dxf"
    assert hosting.workspace(ws) is not None and out["downloads"]["dxf"] == f"{URL}/files/{out['dxf']}"


def test_download_view(hosting, mp_reading, drawings):
    async def go():
        async with Client(server) as c:
            tools = {t.name: t for t in (await c.list_tools()).tools}
            res = await c.read_resource(download_view.URI)
            return tools, res
    tools, res = asyncio.run(go())
    for name in ("export_dxf", "write_job_file"):
        assert tools[name].meta["ui"]["resourceUri"] == download_view.URI
    assert tools["read_export"].meta["ui"]["visibility"] == ["app"]
    page = res.contents[0]
    assert page.mime_type == "text/html;profile=mcp-app" and "downloadFile" in page.text
    assert page.meta["ui"]["csp"]["resourceDomains"] == ["https://unpkg.com"]

    ws = hosting.new_workspace()
    shutil.copy(drawings["mounting_plate"][0], hosting.data / ws / "plate.pdf")
    mp_reading["source"]["file"] = f"{ws}/plate.pdf"
    out = json.loads(text(call("export_dxf", {"part": mp_reading})))
    dxf = call("read_export", {"path": out["downloads"]["dxf"]})
    assert not dxf.is_error and text(dxf).startswith("  0\nSECTION")
    assert call("read_export", {"path": f"{ws}/plate.pdf"}).is_error


def test_download_view_only_when_hosted(tmp_path):
    serve_hosted(tmp_path / "d", URL)
    serve_local()
    names = {t.name: t for t in server._tool_manager.list_tools()}
    assert "read_export" not in names and not (names["export_dxf"].meta or {}).get("ui")
