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

import functools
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

from . import pages, sheet
from .pages import OUT_FOLDER
from .sheet import DRAWING_EXTENSIONS

WORKSPACE_ID = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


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


def safe_filename(name: str) -> str:
    """A drawing's file name as stored: no folders, only plain characters, a drawing extension."""
    base = PurePosixPath(name.replace("\\", "/")).name
    base = re.sub(r"[^\w.\-()+ ]", "_", base).strip(" .")[:120]
    if not base or base == OUT_FOLDER or Path(base).suffix.lower() not in DRAWING_EXTENSIONS:
        raise ValueError(f"'{name}' is not a drawing: upload PDF or images ({', '.join(sorted(DRAWING_EXTENSIONS))})")
    return base


def open_hosting(data_dir: str | Path, public_url: str = "", keep_days: float = 7, max_file_mb: float = 30) -> Hosting:
    """Hosting from data_dir, made if missing, with the workspaces past keep_days deleted."""
    data = Path(data_dir).expanduser().resolve()
    data.mkdir(parents=True, exist_ok=True)
    h = Hosting(data, public_url.rstrip("/"), keep_days, max_file_mb)
    h.expire()
    return h


def current() -> Hosting | None:
    """The hosting of the server whose tool is running; None on a local server."""
    p = sheet.current_paths()
    return p if isinstance(p, Hosting) else None


def public_url_from_env() -> str:
    """EISEN_PUBLIC_URL, or the address Render or Hugging Face gives the server."""
    for name in ("EISEN_PUBLIC_URL", "RENDER_EXTERNAL_URL"):
        if os.environ.get(name):
            return os.environ[name]
    if os.environ.get("SPACE_HOST"):
        return f"https://{os.environ['SPACE_HOST'].split(',')[0]}"
    return ""


INSTRUCTIONS = """
This server is hosted: it can't see files on the user's computer or phone, nor files attached to the chat.
- Drawing attached to the chat: read it yourself and write the part with printed evidence as text (no text_id), leave
  source.file out, and go on to check_part and export_dxf. No upload is needed; the export goes to a new workspace.
  Offer the upload link (new_workspace) only as an option: with the drawing on the server, the check can also compare the
  reading with the drawn lines and the PDF's text.
- Drawings to upload, or a workspace the user gives you (an id, or a link like {url}/w/<id>): list_drawings('<id>') gives
  their paths, '<id>/<file>'.
- The written files appear in the chat under export_dxf and write_job_file with download buttons, where the app supports
  it; also give the user the download links from the result. Files are deleted {days:g} days after their last use, or
  sooner if the server restarts, so the user should download them right away."""


# ---- routes -----------------------------------------------------------------------------------------------

def _base(h: Hosting, request: Request) -> str:
    return h.public_url or str(request.base_url).rstrip("/")


# Sent with every response of these routes. Pages add their own Content-Security-Policy (see pages.py).
SECURITY_HEADERS = {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer"}
# A downloaded file never runs as a page, even if a browser were to show it rather than save it.
FILE_CSP = "default-src 'none'; sandbox"


def register(server, h: Hosting) -> None:
    """Add the web pages and the upload and download routes to a hosted MCP server."""
    headers = dict(SECURITY_HEADERS)
    if h.public_url.startswith("https://"):
        headers["Strict-Transport-Security"] = "max-age=31536000"

    def route(path: str, methods: list[str]):
        def deco(fn):
            @functools.wraps(fn)
            async def with_headers(request: Request) -> Response:
                resp = await fn(request)
                for k, v in headers.items():
                    resp.headers.setdefault(k, v)
                return resp
            server.custom_route(path, methods=methods)(with_headers)
            return fn
        return deco

    @route("/", methods=["GET"])
    async def home(request: Request) -> Response:
        return pages.home(_base(h, request), h.keep_days)

    @route("/health", methods=["GET"])
    async def health(request: Request) -> Response:
        return JSONResponse({"ok": True})

    @route("/w", methods=["POST"])
    async def create(request: Request) -> Response:
        return RedirectResponse(f"/w/{h.new_workspace()}", status_code=303)

    @route("/w/{ws}", methods=["GET"])
    async def workspace(request: Request) -> Response:
        ws = request.path_params["ws"]
        d = h.workspace(ws)
        if d is None:
            return pages.page("Eisen", "<h1>No such workspace</h1><p>It may have expired. <a href='/'>Start a new one</a>.</p>")
        os.utime(d)
        return pages.workspace(ws, d, _base(h, request), h.keep_days, h.max_file_mb)

    @route("/w/{ws}/files/{name}", methods=["PUT"])
    async def upload(request: Request) -> Response:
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

    @route("/w/{ws}/delete", methods=["POST"])
    async def delete(request: Request) -> Response:
        d = h.workspace(request.path_params["ws"])
        if d is not None:
            shutil.rmtree(d, ignore_errors=True)
        return RedirectResponse("/", status_code=303)

    @route("/files/{path:path}", methods=["GET"])
    async def download(request: Request) -> Response:
        try:
            p = h.resolve(request.path_params["path"])
        except ValueError:
            return PlainTextResponse("Not found", status_code=404)
        if not p.is_file() or p.name.startswith("."):
            return PlainTextResponse("Not found", status_code=404)
        return FileResponse(p, filename=p.name, headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex",
                                                         "Content-Security-Policy": FILE_CSP})
