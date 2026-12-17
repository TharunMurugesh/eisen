"""Eisen as a public server: workspaces, the upload and download routes, and tools that reach nothing else."""

import asyncio
import json
import os
import re
import shutil
import time

import anyio
import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError
from PIL import Image
from starlette.testclient import TestClient

from eisen import download_view, hosted, pages, sheet
from eisen.server import EMBED_MAX, INSTRUCTIONS, _bind, _with_files, create_server, server

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

URL = "https://eisen.example"


@pytest.fixture()
def hosting(tmp_path):
    return hosted.open_hosting(tmp_path / "data", URL, keep_days=7)


@pytest.fixture()
def srv(hosting):
    return create_server(hosting)


def call(srv, tool, args):
    async def go():
        async with Client(srv) as c:
            return await c.call_tool(tool, args)
    return asyncio.run(go())


def listing(srv):
    async def go():
        async with Client(srv) as c:
            return {t.name: t for t in (await c.list_tools()).tools}, c.instructions
    return asyncio.run(go())


def text(res):
    return next(b.text for b in res.content if b.type == "text")


def checked(srv, part) -> str:
    """check_part's reference for the part, which overlay_part and export_dxf take."""
    return json.loads(text(call(srv, "check_part", {"part": part})))["part_ref"]


def locked_down(resp):
    """Every response: no type sniffing, no framing. A page: a CSP that allows its own script and stylesheet by
    hash and nothing else, so no inline attribute the CSP would block may be left in it."""
    assert resp.headers["x-content-type-options"] == "nosniff" and resp.headers["x-frame-options"] == "DENY"
    assert resp.headers["strict-transport-security"]                  # the public URL is https
    if resp.headers["content-type"].startswith("text/html"):
        csp = resp.headers["content-security-policy"]
        assert "default-src 'none'" in csp and "frame-ancestors 'none'" in csp and "unsafe" not in csp
        blocks = re.findall(r"<(script|style)>(.*?)</\1>", resp.text, re.S)
        assert {tag for tag, _ in blocks} == {"script", "style"}
        for _, body in blocks:
            assert pages._sha256(body) in csp
        assert not re.search(r"""\s(?:style|on[a-z]+)=["']""", resp.text)


def test_paths_stay_in_workspaces(hosting, tmp_path):
    ws = hosting.new_workspace()
    (hosting.data / ws / "a.pdf").write_bytes(b"%PDF")
    want = (hosting.data / ws / "a.pdf").resolve()
    assert hosting.resolve(f"{ws}/a.pdf") == want
    assert hosting.resolve(f"{URL}/files/{ws}/a.pdf") == want
    assert hosting.resolve(f"/files/{ws}/a.pdf") == want
    assert hosting.resolve(str(want)) == want          # a path the server returned itself
    assert hosting.show(want) == f"{ws}/a.pdf"
    secret = tmp_path / "secret.pdf"
    secret.write_bytes(b"%PDF")
    os.symlink(secret, hosting.data / ws / "link.pdf")
    for bad in ("/etc/passwd", str(secret), "a.pdf", f"{ws}/../{ws}/a.pdf", "../data", "~/x.pdf",
                f"{ws}/link.pdf", "short/a.pdf", f"{URL}/files/../secret.pdf"):
        with pytest.raises(ValueError):
            hosting.resolve(bad)
    with pytest.raises(ValueError, match="expired"):
        hosting.resolve("A" * 22 + "/a.pdf")
    with sheet.using_paths(hosting):                    # what the tools of a hosted server see
        assert sheet.resolve_path(f"{ws}/a.pdf") == want and hosted.current() is hosting
    assert hosted.current() is None


def test_workspaces_expire(hosting):
    old, new = hosting.new_workspace(), hosting.new_workspace()
    past = time.time() - 8 * 86400
    os.utime(hosting.data / old, (past, past))
    assert hosting.expire() == [old]
    assert (hosting.data / new).is_dir()


def test_upload_and_download(hosting, srv, drawings, monkeypatch):
    pdf = drawings["mounting_plate"][0].read_bytes()
    monkeypatch.setenv("EISEN_COMMIT", "abc123")
    with TestClient(srv.streamable_http_app(host="0.0.0.0")) as web:
        assert web.get("/version").json()["commit"] == "abc123"
        home = web.get("/")
        assert home.status_code == 200 and f"{URL}/mcp" in home.text
        locked_down(home)
        assert web.get("/health").json() == {"ok": True}
        r = web.post("/w", follow_redirects=False)
        assert r.status_code == 303
        ws = r.headers["location"].removeprefix("/w/")
        assert hosting.workspace(ws) is not None

        r = web.put(f"/w/{ws}/files/mounting%20plate.pdf", content=pdf)
        assert r.status_code == 200 and r.json()["path"] == f"{ws}/mounting plate.pdf"
        refused = web.put(f"/w/{ws}/files/run.sh", content=b"x")
        assert refused.status_code == 415
        locked_down(refused)
        assert web.put(f"/w/{ws}/files/%2E%2E%2Fx.pdf", content=pdf).status_code == 404   # a name has no folders
        assert not (hosting.data / "x.pdf").exists()
        assert web.put("/w/" + "A" * 22 + "/files/a.pdf", content=b"x").status_code == 404
        hosting.max_file_mb = 0.001
        assert web.put(f"/w/{ws}/files/big.pdf", content=b"x" * 2000).status_code == 413
        hosting.max_file_mb = 30

        page = web.get(f"/w/{ws}")
        assert "mounting plate.pdf" in page.text and f"{ws}/mounting plate.pdf" in page.text
        assert page.headers["referrer-policy"] == "no-referrer"
        locked_down(page)
        got = web.get(f"/files/{ws}/mounting%20plate.pdf")
        assert got.status_code == 200 and got.content == pdf
        locked_down(got)
        assert got.headers["content-security-policy"] == hosted.FILE_CSP
        assert got.headers["content-disposition"].startswith("attachment")
        for bad in ("/files/../secret", f"/files/{ws}/missing.pdf", "/files/" + "A" * 22 + "/a.pdf"):
            assert web.get(bad).status_code == 404

        assert web.post(f"/w/{ws}/delete", follow_redirects=False).status_code == 303
        assert hosting.workspace(ws) is None
        assert "No such workspace" in web.get(f"/w/{ws}").text


def test_tools_on_a_hosted_server(hosting, srv, drawings, mp_reading):
    tools, instructions = listing(srv)
    assert "new_workspace" in tools and "new_workspace" in instructions

    made = json.loads(text(call(srv, "new_workspace", {})))
    ws = made["workspace"]
    assert made["upload_link"] == f"{URL}/w/{ws}"
    shutil.copy(drawings["mounting_plate"][0], hosting.data / ws / "plate.pdf")

    listed = json.loads(text(call(srv, "list_drawings", {"folder": ws})))
    assert [d["path"] for d in listed["drawings"]] == [f"{ws}/plate.pdf"]
    opened = json.loads(text(call(srv, "open_drawing", {"path": f"{ws}/plate.pdf"})))
    assert opened["file"] == f"{ws}/plate.pdf"

    res = call(srv, "open_drawing", {"path": str(drawings["mounting_plate"][0])})
    assert res.is_error and "new_workspace" in text(res)
    res = call(srv, "list_drawings", {"folder": "/"})
    assert res.is_error

    mp_reading["source"]["file"] = f"{ws}/plate.pdf"
    out = json.loads(text(call(srv, "export_dxf", {"part_ref": checked(srv, mp_reading)})))
    assert out["exported"] and out["dxf_verified"] and out["checked_against_drawing"] is True
    assert out["dxf"].startswith(f"{ws}/eisen_out/")
    assert out["downloads"]["dxf"] == f"{URL}/files/{out['dxf']}"
    assert (hosting.data / out["dxf"]).is_file()
    res = call(srv, "export_dxf", {"part_ref": checked(srv, mp_reading), "out_dir": "/tmp/elsewhere"})
    assert res.is_error

    job = json.loads(text(call(srv, "write_job_file", {"part_files": [out["downloads"]["mdf_json"]], "out_path": f"{ws}/eisen_out/job.csv"})))
    assert job["rows"] == 1 and job["path"] == f"{ws}/eisen_out/job.csv"
    assert job["downloads"]["job"] == f"{URL}/files/{ws}/eisen_out/job.csv"


def test_hosting_leaves_the_local_server_alone(srv, tmp_path, mp_reading):
    """A hosted server is built as one; building it changes nothing about the local server in the same process."""
    res = call(server, "export_dxf", {"part_ref": checked(server, mp_reading), "out_dir": str(tmp_path / "out")})
    assert not res.is_error and download_view.FILES_META not in (res.meta or {}) and "downloads" not in json.loads(text(res))
    tools, instructions = listing(server)
    assert "new_workspace" not in tools and "read_export" not in tools
    assert not (tools["export_dxf"].meta or {}).get("ui")
    assert instructions == INSTRUCTIONS
    assert sheet.resolve_path(str(tmp_path)) == tmp_path.resolve() and hosted.current() is None


def test_home_page_guides(srv):
    with TestClient(srv.streamable_http_app(host="0.0.0.0")) as web:
        text = web.get("/").text
    assert pages.REPO in text and '<select id="pick">' in text
    ids = [g[0] for g in pages.guides(URL)]
    assert len(ids) == len(set(ids))
    for i in ids:
        assert f"<option value='{i}'>" in text and f"id='guide-{i}'" in text
    for section in ("id=\"what\"", "id=\"why\"", "id=\"setup\"", "id=\"plans\""):
        assert section in text
    assert "action=\"/w\"" not in text            # documentation only: no upload form


def test_pages_load_their_fonts_and_icon_from_eisen_only(srv):
    with TestClient(srv.streamable_http_app(host="0.0.0.0")) as web:
        home = web.get("/")
        csp = home.headers["content-security-policy"]
        assert "font-src 'self'" in csp
        for name, media_type in pages.ASSETS.items():
            assert pages.asset_url(name) in home.text       # every listed file is used by the page
            got = web.get(pages.asset_url(name))
            assert got.status_code == 200 and got.headers["content-type"].startswith(media_type)
            assert "immutable" in got.headers["cache-control"]
            assert got.content == (pages.ASSETS_DIR / name).read_bytes()
            locked_down(got)


@pytest.mark.parametrize("name", ["OFL.txt", "nope.woff2", "..%2Fpages.py", "%2E%2E%2F__init__.py"])
def test_asset_route_serves_only_the_listed_files(srv, name):
    with TestClient(srv.streamable_http_app(host="0.0.0.0")) as web:
        assert web.get(f"/assets/{name}").status_code == 404


def test_export_without_drawing_or_material(hosting, srv):
    """Read from a picture in the chat: no drawing on the server, no material or thickness. It still exports."""
    pr = lambda t: {"source": "printed", "text": t}
    part = {"format": "MDF", "version": "0.1", "units": "mm",
            "part": {"id": "FL-1", "evidence": {"id": pr("FL-1")}},
            "outline": {"type": "rect", "width": 200, "height": 100, "evidence": {"width": pr("200"), "height": pr("100")}},
            "cutouts": [{"id": "H1", "type": "circle", "x": 20, "y": 20, "d": 10,
                         "evidence": {"x": pr("20"), "y": pr("20"), "d": pr("Ø10")}}]}
    out = json.loads(text(call(srv, "export_dxf", {"part_ref": checked(srv, part)})))
    assert out["exported"] and out["dxf_verified"], out
    assert any(m.startswith("MATERIAL_MISSING") for m in out["to_review"])
    assert out["checked_against_drawing"] is False and any(m.startswith("NOT_CHECKED_AGAINST_DRAWING") for m in out["to_review"])
    ws, folder, name = out["dxf"].split("/")
    assert folder == "eisen_out" and name == "FL-1.dxf"
    assert hosting.workspace(ws) is not None and out["downloads"]["dxf"] == f"{URL}/files/{out['dxf']}"


def test_download_view(hosting, srv, mp_reading, drawings):
    async def go():
        async with Client(srv) as c:
            return await c.read_resource(download_view.URI)
    tools, _ = listing(srv)
    res = asyncio.run(go())
    for name in ("export_dxf", "write_job_file"):
        assert tools[name].meta["ui"]["resourceUri"] == download_view.URI
    assert tools["read_export"].meta["ui"]["visibility"] == ["app"]
    page = res.contents[0]
    assert page.mime_type == "text/html;profile=mcp-app" and "downloadFile" in page.text
    assert "csp" not in page.meta["ui"] and "unpkg" not in page.text and "import " not in page.text.split("const App")[0]

    ws = hosting.new_workspace()
    shutil.copy(drawings["mounting_plate"][0], hosting.data / ws / "plate.pdf")
    mp_reading["source"]["file"] = f"{ws}/plate.pdf"
    res = call(srv, "export_dxf", {"part_ref": checked(srv, mp_reading)})
    out = json.loads(text(res))
    files = res.meta[download_view.FILES_META]          # the files come with the result: no second trip to the server
    assert set(files) == set(out["downloads"].values())
    assert files[out["downloads"]["dxf"]] == (hosting.data / out["dxf"]).read_text()
    assert files[out["downloads"]["dxf"]].startswith("  0\nSECTION")

    dxf = call(srv, "read_export", {"path": out["downloads"]["dxf"]})   # what the view falls back on for large files
    assert not dxf.is_error and text(dxf) == files[out["downloads"]["dxf"]]
    assert call(srv, "read_export", {"path": f"{ws}/plate.pdf"}).is_error

    job = call(srv, "write_job_file", {"part_files": [out["downloads"]["mdf_json"]], "out_path": f"{ws}/eisen_out/job.csv"})
    assert list(job.meta[download_view.FILES_META]) == [f"{URL}/files/{ws}/eisen_out/job.csv"]


def test_uploads_are_checked_by_content(hosting, srv, tmp_path):
    png = tmp_path / "a.png"
    Image.new("L", (20, 10), 255).save(png)
    with TestClient(srv.streamable_http_app(host="0.0.0.0")) as web:
        ws = hosting.new_workspace()
        assert web.put(f"/w/{ws}/files/scan.png", content=png.read_bytes()).status_code == 200
        for name, body in (("renamed.pdf", png.read_bytes()), ("scan2.png", b"%PDF-1.7 ..."), ("x.webp", b"RIFF0000WAVE")):
            r = web.put(f"/w/{ws}/files/{name}", content=body)
            assert r.status_code == 415 and "is not a" in r.text
        hosting.max_file_mb = 0.001                    # streamed with no length given: stopped as it passes the limit
        r = web.put(f"/w/{ws}/files/big.pdf", content=iter([b"%PDF-1.7 " + b"x" * 600, b"x" * 600]))
        assert r.status_code == 413
    assert sorted(p.name for p in (hosting.data / ws).iterdir()) == ["scan.png"]     # nothing half-written left
    assert set(hosted._MAGIC) == sheet.DRAWING_EXTENSIONS


def test_space_is_capped_and_old_workspaces_make_room(tmp_path, drawings):
    h = hosted.open_hosting(tmp_path / "d", URL)
    h.max_workspaces = 2
    first, second = h.new_workspace(), h.new_workspace()
    os.utime(h.data / first, (1, 1))                   # least recently used
    third = h.new_workspace()
    assert h.workspace(first) is None and h.workspace(second) and h.workspace(third)

    pdf = drawings["mounting_plate"][0].read_bytes()
    h.max_total_mb = 1.5 * len(pdf) / 1e6               # room for one copy, not two
    with TestClient(create_server(h).streamable_http_app(host="0.0.0.0")) as web:
        assert web.put(f"/w/{second}/files/a.pdf", content=pdf).status_code == 200
        os.utime(h.data / second, (1, 1))
        assert web.put(f"/w/{third}/files/b.pdf", content=pdf).status_code == 200
        assert h.workspace(second) is None              # made room
        h.max_total_mb = 0.5 * len(pdf) / 1e6
        r = web.put(f"/w/{third}/files/c.pdf", content=pdf)
        assert r.status_code == 507                     # only the workspace being written to is left: no room
        h.max_workspace_mb, h.max_total_mb = 0.5 * len(pdf) / 1e6, 1000
        assert web.put(f"/w/{third}/files/d.pdf", content=pdf).status_code == 413


def test_expiry_runs_as_the_server_is_used(tmp_path):
    h = hosted.open_hosting(tmp_path / "d", URL)
    old = h.new_workspace()
    os.utime(h.data / old, (1, 1))
    h.maybe_expire()
    assert h.workspace(old) is not None                 # expired at start up: not again within the hour
    h._last_expire -= 3600
    h.new_workspace()
    assert h.workspace(old) is None


def test_tools_take_turns_on_a_hosted_server(tmp_path):
    h = hosted.Hosting(tmp_path, URL, max_busy=1, busy_wait_s=0.3)

    def slow(seconds: float) -> str:
        """Hold a turn."""
        time.sleep(seconds)
        return "done"

    tool = _bind(slow, h, h.turn)
    results = []

    async def run(seconds):
        try:
            results.append(await tool(seconds))
        except ToolError as e:
            results.append(str(e))

    async def both():
        async with anyio.create_task_group() as tg:
            tg.start_soon(run, 1.0)
            await anyio.sleep(0.05)
            tg.start_soon(run, 0.0)
    anyio.run(both)
    assert results[0].startswith("The server is busy") and results[1] == "done"
    assert anyio.run(tool, 0.0) == "done"               # the turn was given back


def test_a_hosted_server_refuses_drawings_too_large_to_read(tmp_path):
    h = hosted.Hosting(tmp_path, URL, max_pdf_pages=1, max_image_px=10_000)
    ws = h.new_workspace()
    shutil.copy(os.path.join(ROOT, "samples", "batch_two_parts.pdf"), h.data / ws / "two.pdf")
    Image.new("L", (200, 100), 255).save(h.data / ws / "big.png")
    with sheet.using_paths(h):
        with pytest.raises(ValueError, match="more than 1 pages"):
            sheet.load_sheet(f"{ws}/two.pdf")
        with pytest.raises(ValueError, match="200 × 100 pixels"):
            sheet.load_sheet(f"{ws}/big.png")
    assert len(sheet.load_sheet(h.data / ws / "two.pdf").pages) == 2     # locally there is no such limit


def test_files_that_cant_come_along_are_left_to_the_view(hosting):
    """Too large, or gone already: the result goes out without them, never as an error."""
    ws = hosting.new_workspace()
    out = hosting.data / ws / "eisen_out"
    out.mkdir()
    (out / "big.dxf").write_text("x" * (EMBED_MAX + 1))
    (out / "small.csv").write_text("a,b\n")
    links = {k: f"{URL}/files/{ws}/eisen_out/{n}" for k, n in (("big", "big.dxf"), ("small", "small.csv"), ("gone", "gone.md"))}
    with sheet.using_paths(hosting):
        res = _with_files(json.dumps({"downloads": links}))
    assert json.loads(text(res))["downloads"] == links
    assert res.meta[download_view.FILES_META] == {links["small"]: "a,b\n"}
