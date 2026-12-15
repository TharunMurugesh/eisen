"""Check a deployed public server end to end, the way a connected app uses it.

    uv run python scripts/smoke_test.py https://eisen-mcp.onrender.com
    uv run python scripts/smoke_test.py https://eisen-mcp.onrender.com --commit "$GITHUB_SHA" --wait 1200

With --commit it first waits (up to --wait seconds) until /version reports that commit: a deploy takes minutes, and
until it is live the old version answers. Then it lists the tools over MCP, exports a small part read "from a
picture" (no drawing, so nothing to upload), downloads the DXF and checks the files came with the result for the
download view. It deletes the workspace it made. Exit status 0 means the server works.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import urllib.request

from mcp import Client

HOSTED_TOOLS = {"list_drawings", "open_drawing", "check_part", "export_dxf", "write_job_file", "new_workspace", "read_export"}
FILES_META = "eisen/files"

_P = lambda t: {"source": "printed", "text": t}  # noqa: E731
PART = {"format": "MDF", "version": "0.1", "units": "mm",
        "part": {"id": "SMOKE-1", "evidence": {"id": _P("SMOKE-1")}},
        "outline": {"type": "rect", "width": 120, "height": 80, "evidence": {"width": _P("120"), "height": _P("80")}},
        "cutouts": [{"id": "H1", "type": "circle", "x": 20, "y": 20, "d": 10,
                     "evidence": {"x": _P("20"), "y": _P("20"), "d": _P("Ø10")}}]}


def get(url: str, timeout: float = 90) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def wait_for(base: str, commit: str, wait_s: float) -> None:
    deadline, seen = time.monotonic() + wait_s, None
    while True:
        try:
            status, body = get(f"{base}/version", timeout=60)
            seen = json.loads(body).get("commit") if status == 200 else f"HTTP {status}"
        except (OSError, ValueError) as e:      # asleep, restarting, or mid-deploy
            seen = str(e)
        if seen == commit:
            print(f"live: {commit[:12]}")
            return
        if time.monotonic() > deadline:
            sys.exit(f"{commit[:12]} is not live after {wait_s:g} s (the server reports {seen})")
        time.sleep(20)


async def check(base: str) -> None:
    status, body = get(f"{base}/health")
    assert status == 200 and json.loads(body) == {"ok": True}, f"/health: HTTP {status} {body[:200]!r}"
    async with Client(f"{base}/mcp") as c:
        tools = {t.name for t in (await c.list_tools()).tools}
        assert HOSTED_TOOLS <= tools, f"tools missing: {sorted(HOSTED_TOOLS - tools)}"
        res = await c.call_tool("export_dxf", {"part": PART})
        text = next(b.text for b in res.content if b.type == "text")
        assert not res.is_error, text
        out = json.loads(text)
        assert out["exported"] and out["dxf_verified"] and out["checked_against_drawing"] is False, text
        files = (res.meta or {}).get(FILES_META, {})
        assert set(files) == set(out["downloads"].values()), "the written files didn't come with the result"
    ws = out["dxf"].split("/")[0]
    try:
        status, dxf = get(out["downloads"]["dxf"])
        assert status == 200 and dxf.decode() == files[out["downloads"]["dxf"]], f"DXF download: HTTP {status}"
    finally:
        urllib.request.urlopen(urllib.request.Request(f"{base}/w/{ws}/delete", method="POST", data=b""), timeout=60).close()
    print(f"ok: {len(tools)} tools; exported, verified and downloaded {out['dxf'].split('/')[-1]}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("url", help="the server's public address, such as https://eisen-mcp.onrender.com")
    ap.add_argument("--commit", help="wait until the server runs this commit (its /version)")
    ap.add_argument("--wait", type=float, default=1200, help="seconds to wait for --commit (default 1200)")
    a = ap.parse_args()
    base = a.url.rstrip("/")
    if a.commit:
        wait_for(base, a.commit, a.wait)
    asyncio.run(check(base))
    return 0


if __name__ == "__main__":
    sys.exit(main())
