"""Eisen as a public server: `eisen-mcp --http --data DIR`.

A hosted server can't see the files on the user's computer or phone, and the files it writes stay with it. So:

- Drawings are uploaded to a workspace, a folder named by a random id (`/w/<id>` is its page). Whoever has the id can
  use it, and nobody can list the workspaces.
- Every path a tool takes names a file in a workspace, `<id>/<file>`; nothing outside the data folder can be read
  or written.
- Exports go to `<id>/eisen_out/` and come back as download links.
- A workspace is deleted `keep_days` after it was last used.

Anyone can use a public server, so what one caller can cost the others is bounded: uploads are streamed to disk and
checked by their content, the space they take is capped (the least recently used workspaces make room), tool calls
run a few at a time, and a PDF or image too large to read safely in this memory is refused.
"""

from __future__ import annotations

import functools
import os
import re
import secrets
import shutil
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from urllib.parse import quote, unquote

import anyio
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response

from . import __version__, pages, sheet
from .pages import OUT_FOLDER
from .sheet import DRAWING_EXTENSIONS

WORKSPACE_ID = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


@dataclass
class Hosting(sheet.Paths):
    data: Path
    public_url: str = ""          # https://host, no trailing slash; links are relative without it
    keep_days: float = 7
    max_file_mb: float = 30
    max_files: int = 200          # per workspace
    max_workspace_mb: float = 200
    max_workspaces: int = 300
    max_total_mb: float = 1000    # all workspaces together
    min_free_mb: float = 200      # disk space always left free
    max_busy: int = 2             # tool calls at once: the rest wait their turn
    busy_wait_s: float = 60       # ... this long at most
    max_pdf_pages: int | None = 100
    max_image_px: int | None = 60_000_000   # an A1 sheet scanned at 300 dpi is about 70 million
    _last_expire: float = field(default=0.0, init=False, repr=False)

    def __post_init__(self):
        self._turns = anyio.CapacityLimiter(self.max_busy)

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
        self.maybe_expire()
        if not self.make_room(new_workspace=True):
            raise ValueError("The server is out of disk space: try again later")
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
        now = now or time.time()
        self._last_expire = now
        cutoff = now - self.keep_days * 86400
        gone = []
        for d in self._workspaces():
            if _mtime(d) < cutoff:
                shutil.rmtree(d, ignore_errors=True)
                gone.append(d.name)
        return gone

    def maybe_expire(self, every_s: float = 3600) -> None:
        """expire(), at most once in every_s: called as the server is used, so it needs no timer of its own."""
        if time.time() - self._last_expire >= every_s:
            self.expire()

    def make_room(self, need_bytes: int = 0, new_workspace: bool = False, keep: str | None = None) -> bool:
        """Delete the least recently used workspaces, never `keep`, until there is room: for need_bytes more within
        max_total_mb and with min_free_mb of disk left, and for one more workspace if new_workspace. False if even
        that leaves no room. The files are the user's to download right away, so making room for new work wins
        over keeping old work, and one caller can't shut the others out by filling the server."""
        spaces = sorted(self._workspaces(), key=_mtime)
        sizes = {d.name: _bytes(d) for d in spaces}

        def room() -> bool:
            return ((not new_workspace or len(sizes) < self.max_workspaces)
                    and sum(sizes.values()) + need_bytes <= self.max_total_mb * 1e6
                    and shutil.disk_usage(self.data).free - need_bytes >= self.min_free_mb * 1e6)

        for d in spaces:
            if room():
                return True
            if d.name != keep:
                shutil.rmtree(d, ignore_errors=True)
                sizes.pop(d.name)
        return room()

    def _workspaces(self) -> list[Path]:
        if not self.data.is_dir():
            return []
        return [d for d in self.data.iterdir() if WORKSPACE_ID.match(d.name) and d.is_dir()]

    @asynccontextmanager
    async def turn(self) -> AsyncIterator[None]:
        """A turn to run a tool: at most max_busy at once, so that a few large drawings can't run the server out of
        memory. Waited for in the event loop, not in a worker thread: a queue of waiting calls must not take the
        threads every other request needs."""
        me = object()
        with anyio.move_on_after(self.busy_wait_s) as waited:
            await self._turns.acquire_on_behalf_of(me)
        if waited.cancelled_caught:
            raise ValueError(f"The server is busy with other drawings ({self.max_busy} at a time). Try again in a minute.")
        try:
            yield
        finally:
            self._turns.release_on_behalf_of(me)

    def page_url(self, ws: str) -> str:
        return f"{self.public_url}/w/{ws}"


def _mtime(d: Path) -> float:
    try:
        return d.stat().st_mtime
    except OSError:          # deleted meanwhile
        return 0.0


def _bytes(d: Path) -> int:
    total = 0
    for f in d.rglob("*"):
        try:
            total += f.stat().st_size if f.is_file() else 0
        except OSError:
            pass
    return total


# The first bytes of each drawing type: an upload must be what its name says. A file renamed to .pdf is refused
# here, at the door, rather than handed to a parser.
_MAGIC = {".pdf": (), ".png": (b"\x89PNG\r\n\x1a\n",), ".jpg": (b"\xff\xd8\xff",), ".jpeg": (b"\xff\xd8\xff",),
          ".tif": (b"II*\x00", b"MM\x00*"), ".tiff": (b"II*\x00", b"MM\x00*"), ".bmp": (b"BM",), ".webp": ()}


def looks_like(path: Path, name: str) -> bool:
    """Whether the file starts like the drawing type its name says."""
    with open(path, "rb") as f:
        head = f.read(1024)
    ext = Path(name).suffix.lower()
    if ext == ".pdf":
        return b"%PDF-" in head          # PDF allows bytes before the header, within the first 1024
    if ext == ".webp":
        return head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    return head.startswith(_MAGIC[ext])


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
  Such an export is not checked against the drawing (checked_against_drawing: false). Say so plainly, and offer the
  upload link (new_workspace): with the drawing on the server, the check also compares the reading with the drawn lines
  and the PDF's text.
- Drawings to upload, or a workspace the user gives you (an id, or a link like {url}/w/<id>): list_drawings('<id>') gives
  their paths, '<id>/<file>'.
- The written files appear in the chat under export_dxf and write_job_file with download buttons, where the app supports
  it; also give the user the download links from the result. Files are deleted {days:g} days after their last use, or
  sooner if the server restarts or runs short of space, so the user should download them right away."""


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

    @route("/assets/{name}", methods=["GET"])
    async def asset(request: Request) -> Response:
        """The fonts and icon the pages load. Only the files pages.ASSETS names: the URL never becomes a path."""
        name = request.path_params["name"]
        if name not in pages.ASSETS:
            return PlainTextResponse("Not found", status_code=404)
        # Pages ask for ?v=ASSETS_VERSION, so a copy can be kept for a year: a changed file gets a new URL.
        return FileResponse(pages.ASSETS_DIR / name, media_type=pages.ASSETS[name],
                            headers={"Cache-Control": "public, max-age=31536000, immutable", "Content-Security-Policy": FILE_CSP})

    @route("/health", methods=["GET"])
    async def health(request: Request) -> Response:
        return JSONResponse({"ok": True})

    @route("/version", methods=["GET"])
    async def version(request: Request) -> Response:
        """What is running: after a deploy, CI waits until the commit here is the one it pushed (scripts/smoke_test.py)."""
        commit = os.environ.get("EISEN_COMMIT") or os.environ.get("RENDER_GIT_COMMIT") or None
        return JSONResponse({"version": __version__, "commit": commit}, headers={"Cache-Control": "no-store"})

    @route("/w", methods=["POST"])
    async def create(request: Request) -> Response:
        try:
            ws = await anyio.to_thread.run_sync(h.new_workspace)
        except ValueError as e:
            return PlainTextResponse(str(e), status_code=503)
        return RedirectResponse(f"/w/{ws}", status_code=303)

    @route("/w/{ws}", methods=["GET"])
    async def workspace(request: Request) -> Response:
        ws = request.path_params["ws"]
        await anyio.to_thread.run_sync(h.maybe_expire)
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
        try:
            declared = int(request.headers["content-length"])
        except (KeyError, ValueError):
            declared = None
        if declared is not None and declared > limit:
            return PlainTextResponse(f"Over {h.max_file_mb:g} MB", status_code=413)
        need = limit if declared is None else declared
        if await anyio.to_thread.run_sync(_bytes, d) + need > h.max_workspace_mb * 1e6:
            return PlainTextResponse(f"A workspace holds at most {h.max_workspace_mb:g} MB: start a new one", status_code=413)
        if not await anyio.to_thread.run_sync(functools.partial(h.make_room, need, keep=d.name)):
            return PlainTextResponse("The server is out of disk space: try again later", status_code=507)
        # Streamed to a hidden file, so a refused or broken upload never shows as a drawing, and memory stays flat.
        tmp = d / f".{secrets.token_hex(6)}.part"
        size = 0
        try:
            async with await anyio.open_file(tmp, "wb") as f:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > limit:
                        return PlainTextResponse(f"Over {h.max_file_mb:g} MB", status_code=413)
                    await f.write(chunk)
            if not looks_like(tmp, name):
                return PlainTextResponse(f"{name} is not a {Path(name).suffix[1:].upper()} file", status_code=415)
            tmp.replace(d / name)
        finally:
            tmp.unlink(missing_ok=True)
        os.utime(d)
        return JSONResponse({"path": f"{d.name}/{name}", "bytes": size})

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
