"""Eisen as a public server: `eisen-mcp --http --data DIR`.

A hosted server can't see the files on the user's computer or phone, and the files it writes stay with it. So:

- Drawings are uploaded to a workspace, a folder named by a random id (`/w/<id>` is its page). Whoever has the id can
  use it, and nobody can list the workspaces.
- Every path a tool takes names a file in a workspace, `<id>/<file>`; nothing outside the data folder can be read
  or written.
- Exports go to `<id>/eisen_out/` and come back as download links.
- A workspace is deleted `keep_days` after it was last used.
"""

from __future__ import annotations

import html
import os
import re
import secrets
import shutil
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import quote, unquote

import anyio
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response

from . import sheet
from .sheet import DRAWING_EXTENSIONS

WORKSPACE_ID = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
OUT_FOLDER = "eisen_out"


@dataclass
class Hosting(sheet.Paths):
    data: Path
    public_url: str = ""          # https://host, no trailing slash; links are relative without it
    keep_days: float = 7
    max_file_mb: float = 30
    max_files: int = 200

    # ---- paths ----------------------------------------------------------------------------------------

    def resolve(self, path: str | Path) -> Path:
        """The file a tool's path names: `<workspace>/<file>`, a download link, or a path the server itself
        returned. Anything that leads outside a workspace is refused."""
        s = str(path).strip()
        for prefix in (f"{self.public_url}/files/" if self.public_url else None, "/files/"):
            if prefix and s.startswith(prefix):
                s = unquote(s[len(prefix):])
                break
        p = Path(s)
        if p.is_absolute():
            p = p.resolve()
            if not p.is_relative_to(self.data):
                raise ValueError(self._where(path))
            s = p.relative_to(self.data).as_posix()
        parts = PurePosixPath(s.replace("\\", "/")).parts
        if not parts or not WORKSPACE_ID.match(parts[0]) or any(x in ("..", ".", "~") for x in parts):
            raise ValueError(self._where(path))
        ws = self.data / parts[0]
        if not ws.is_dir():
            raise ValueError(f"No workspace '{parts[0]}': it may have expired ({self.keep_days:g} days after its last use). "
                             "Call new_workspace and ask the user to upload the drawings again.")
        out = (self.data / PurePosixPath(*parts)).resolve()
        if not out.is_relative_to(ws.resolve()):
            raise ValueError(self._where(path))
        os.utime(ws)
        return out

    def show(self, path: str | Path) -> str:
        p = Path(path)
        try:
            return p.resolve().relative_to(self.data).as_posix()
        except ValueError:
            return p.name

    def url(self, path: str | Path) -> str:
        return f"{self.public_url}/files/{quote(self.show(path))}"

    def _where(self, path) -> str:
        return (f"'{path}' is not a file in a workspace. This server is hosted: it can't see the user's computer or phone. "
                "Paths look like '<workspace>/<file>'. Call new_workspace for an upload link, or list_drawings('<workspace>').")

    # ---- workspaces -----------------------------------------------------------------------------------

    def new_workspace(self) -> str:
        self.expire()
        ws = secrets.token_urlsafe(16)
        (self.data / ws).mkdir(parents=True)
        return ws

    def workspace(self, ws: str) -> Path | None:
        if not WORKSPACE_ID.match(ws or ""):
            return None
        d = self.data / ws
        return d if d.is_dir() else None

    def expire(self, now: float | None = None) -> list[str]:
        """Delete the workspaces not used for keep_days."""
        cutoff = (now or time.time()) - self.keep_days * 86400
        gone = []
        if not self.data.is_dir():
            return gone
        for d in self.data.iterdir():
            if d.is_dir() and WORKSPACE_ID.match(d.name) and d.stat().st_mtime < cutoff:
                shutil.rmtree(d, ignore_errors=True)
                gone.append(d.name)
        return gone

    def page_url(self, ws: str) -> str:
        return f"{self.public_url}/w/{ws}"


HOSTING: Hosting | None = None


def safe_filename(name: str) -> str:
    """A drawing's file name as stored: no folders, only plain characters, a drawing extension."""
    base = PurePosixPath(name.replace("\\", "/")).name
    base = re.sub(r"[^\w.\-()+ ]", "_", base).strip(" .")[:120]
    if not base or base == OUT_FOLDER or Path(base).suffix.lower() not in DRAWING_EXTENSIONS:
        raise ValueError(f"'{name}' is not a drawing: upload PDF or images ({', '.join(sorted(DRAWING_EXTENSIONS))})")
    return base


def configure(data_dir: str | Path, public_url: str = "", keep_days: float = 7, max_file_mb: float = 30) -> Hosting:
    """Serve from data_dir: paths resolve inside it from now on."""
    global HOSTING
    data = Path(data_dir).expanduser().resolve()
    data.mkdir(parents=True, exist_ok=True)
    HOSTING = Hosting(data, public_url.rstrip("/"), keep_days, max_file_mb)
    sheet.PATHS = HOSTING
    return HOSTING


def reset() -> None:
    """Back to local paths."""
    global HOSTING
    HOSTING = None
    sheet.PATHS = sheet.Paths()


def public_url_from_env() -> str:
    """EISEN_PUBLIC_URL, or the address Render or Hugging Face gives the server."""
    for name in ("EISEN_PUBLIC_URL", "RENDER_EXTERNAL_URL"):
        if os.environ.get(name):
            return os.environ[name]
    if os.environ.get("SPACE_HOST"):
        return f"https://{os.environ['SPACE_HOST'].split(',')[0]}"
    return ""


INSTRUCTIONS = """
This server is hosted: it can't see files on the user's computer or phone. Drawings are uploaded to a workspace.
If the user hasn't given you a workspace (an id, or a link like {url}/w/<id>), call new_workspace and give them its link
to upload the drawings; then list_drawings('<id>') gives their paths, '<id>/<file>'. Exports and job files come back with
download links: give those to the user. A workspace is deleted {days:g} days after it was last used."""


# ---- web pages --------------------------------------------------------------------------------------------

_STYLE = """
body{font:16px/1.5 system-ui,sans-serif;max-width:46rem;margin:2rem auto;padding:0 1rem;color:#1d2125}
h1{font-size:1.5rem;margin-bottom:.2rem}h2{font-size:1.1rem;margin-top:2rem}
code,.mono{font-family:ui-monospace,monospace;font-size:.9em;background:#f1f3f5;padding:.1rem .3rem;border-radius:4px;word-break:break-all}
.drop{border:2px dashed #adb5bd;border-radius:8px;padding:1.5rem;text-align:center;margin:1rem 0}
.drop.on{border-color:#1c7ed6;background:#e7f5ff}
button,.btn{font:inherit;padding:.45rem .9rem;border-radius:6px;border:1px solid #1c7ed6;background:#1c7ed6;color:#fff;cursor:pointer;text-decoration:none}
button.plain{background:#fff;color:#1c7ed6}button.danger{background:#fff;color:#c92a2a;border-color:#c92a2a}
ul{padding-left:1.2rem}li{margin:.25rem 0}.muted{color:#6c757d;font-size:.9rem}
textarea{width:100%;font:inherit;font-size:.9rem;padding:.5rem;box-sizing:border-box}
"""


def _page(title: str, body: str) -> HTMLResponse:
    doc = (f"<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
           f"<meta name='robots' content='noindex'><title>{html.escape(title)}</title><style>{_STYLE}</style></head><body>{body}</body></html>")
    return HTMLResponse(doc, headers={"Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})


def _home(h: Hosting, base: str) -> HTMLResponse:
    return _page("Eisen", f"""
<h1>Eisen</h1>
<p>Turns sheet metal drawings (PDF or image) into a verified part description and a nesting-ready DXF. Your AI assistant
reads the drawing; Eisen measures, checks and writes the files.</p>
<h2>1. Connect</h2>
<p>Add this address as a custom connector (Claude: Settings → Connectors → Add custom connector). It then works in
Claude on the web, the desktop app and the phone.</p>
<p><code>{html.escape(base)}/mcp</code></p>
<h2>2. Upload drawings</h2>
<p>Start a workspace, upload the drawings and paste the line it gives you into the chat. Or just ask the assistant:
it can make a workspace and send you the upload link.</p>
<form method="post" action="/w"><button>Start a workspace</button></form>
<p class="muted">Anyone with a workspace's link can open it, so share it only with people who may see the drawings.
Workspaces are deleted {h.keep_days:g} days after their last use. Eisen is open source (Apache-2.0).</p>""")


def _workspace_page(h: Hosting, ws: str, d: Path, base: str) -> HTMLResponse:
    drawings = sorted(p for p in d.iterdir() if p.is_file() and p.suffix.lower() in DRAWING_EXTENSIONS)
    out = d / OUT_FOLDER
    outputs = sorted(p for p in out.iterdir() if p.is_file()) if out.is_dir() else []
    tell = f"My drawings are in eisen workspace {ws}" + (": " + ", ".join(f"{ws}/{p.name}" for p in drawings) if drawings else "")
    files = "".join(f"<li><a href='/files/{quote(ws)}/{quote(p.name)}'>{html.escape(p.name)}</a> "
                    f"<span class='muted'>{p.stat().st_size / 1e6:.1f} MB</span></li>" for p in drawings) or "<li class='muted'>None yet</li>"
    made = "".join(f"<li><a href='/files/{quote(ws)}/{OUT_FOLDER}/{quote(p.name)}' download>{html.escape(p.name)}</a></li>"
                   for p in outputs) or "<li class='muted'>Nothing exported yet</li>"
    return _page(f"Eisen workspace {ws[:6]}…", f"""
<h1>Eisen workspace</h1>
<p class="muted">Bookmark this page: it is the only way back to these files. Deleted {h.keep_days:g} days after the last use.</p>
<div class="drop" id="drop"><p>Drop PDFs or images here</p>
<input type="file" id="pick" multiple accept="{','.join(sorted(DRAWING_EXTENSIONS))}"><p id="status" class="muted"></p></div>
<h2>Drawings</h2><ul>{files}</ul>
<h2>Tell your assistant</h2>
<textarea id="tell" rows="3" readonly>{html.escape(tell)}</textarea>
<p><button class="plain" onclick="navigator.clipboard.writeText(document.getElementById('tell').value);this.textContent='Copied'">Copy</button></p>
<h2>Exported files</h2><ul>{made}</ul>
<p><button class="plain" onclick="location.reload()">Refresh</button></p>
<h2>Connector</h2><p><code>{html.escape(base)}/mcp</code></p>
<form method="post" action="/w/{ws}/delete" onsubmit="return confirm('Delete this workspace and every file in it?')">
<button class="danger">Delete workspace</button></form>
<script>
const max={h.max_file_mb:g}*1e6, st=document.getElementById('status'), drop=document.getElementById('drop');
async function send(files){{
  for (const f of files){{
    if (f.size>max){{st.textContent=f.name+' is over {h.max_file_mb:g} MB';continue;}}
    st.textContent='Uploading '+f.name+'…';
    const r=await fetch('/w/{ws}/files/'+encodeURIComponent(f.name),{{method:'PUT',body:f}});
    if(!r.ok){{st.textContent=f.name+': '+await r.text();return;}}
  }}
  location.reload();
}}
document.getElementById('pick').onchange=e=>send(e.target.files);
drop.ondragover=e=>{{e.preventDefault();drop.classList.add('on')}};
drop.ondragleave=()=>drop.classList.remove('on');
drop.ondrop=e=>{{e.preventDefault();drop.classList.remove('on');send(e.dataTransfer.files)}};
</script>""")


def _base(h: Hosting, request: Request) -> str:
    return h.public_url or str(request.base_url).rstrip("/")


def register(server) -> None:
    """Add the web pages, the upload and download routes and the new_workspace tool to the MCP server."""
    if getattr(server, "_eisen_hosted", False):
        return
    server._eisen_hosted = True

    def cfg() -> Hosting:
        assert HOSTING is not None, "call hosted.configure first"
        return HOSTING

    @server.custom_route("/", methods=["GET"])
    async def home(request: Request) -> Response:
        return _home(cfg(), _base(cfg(), request))

    @server.custom_route("/health", methods=["GET"])
    async def health(request: Request) -> Response:
        return JSONResponse({"ok": True})

    @server.custom_route("/w", methods=["POST"])
    async def create(request: Request) -> Response:
        return RedirectResponse(f"/w/{cfg().new_workspace()}", status_code=303)

    @server.custom_route("/w/{ws}", methods=["GET"])
    async def workspace(request: Request) -> Response:
        ws = request.path_params["ws"]
        d = cfg().workspace(ws)
        if d is None:
            return _page("Eisen", "<h1>No such workspace</h1><p>It may have expired. <a href='/'>Start a new one</a>.</p>")
        os.utime(d)
        return _workspace_page(cfg(), ws, d, _base(cfg(), request))

    @server.custom_route("/w/{ws}/files/{name}", methods=["PUT"])
    async def upload(request: Request) -> Response:
        h = cfg()
        d = h.workspace(request.path_params["ws"])
        if d is None:
            return PlainTextResponse("No such workspace", status_code=404)
        try:
            name = safe_filename(request.path_params["name"])
        except ValueError as e:
            return PlainTextResponse(str(e), status_code=415)
        if len([p for p in d.iterdir() if p.is_file()]) >= h.max_files:
            return PlainTextResponse(f"A workspace holds at most {h.max_files} drawings", status_code=413)
        limit = int(h.max_file_mb * 1e6)
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > limit:
                return PlainTextResponse(f"Over {h.max_file_mb:g} MB", status_code=413)
        tmp = d / f".{name}.part"
        await anyio.Path(tmp).write_bytes(bytes(body))
        tmp.replace(d / name)
        os.utime(d)
        return JSONResponse({"path": f"{d.name}/{name}", "bytes": len(body)})

    @server.custom_route("/w/{ws}/delete", methods=["POST"])
    async def delete(request: Request) -> Response:
        d = cfg().workspace(request.path_params["ws"])
        if d is not None:
            shutil.rmtree(d, ignore_errors=True)
        return RedirectResponse("/", status_code=303)

    @server.custom_route("/files/{path:path}", methods=["GET"])
    async def download(request: Request) -> Response:
        try:
            p = cfg().resolve(request.path_params["path"])
        except ValueError:
            return PlainTextResponse("Not found", status_code=404)
        if not p.is_file() or p.name.startswith("."):
            return PlainTextResponse("Not found", status_code=404)
        return FileResponse(p, filename=p.name, headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"})
