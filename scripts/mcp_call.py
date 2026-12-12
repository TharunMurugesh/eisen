"""Call one tool on the eisen MCP server over stdio, the way an MCP client such as Claude Code does.

    uv run python scripts/mcp_call.py open_drawing '{"path": "samples/mounting_plate.pdf"}' --images out/
    uv run python scripts/mcp_call.py check_part --part part.json
    uv run python scripts/mcp_call.py --list

Images in the result are written to --images (default: the scratch folder in $EISEN_IMAGES or ./mcp_images).
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import sys
from pathlib import Path

from mcp import Client, StdioServerParameters

ROOT = Path(__file__).resolve().parents[1]


async def run(tool: str | None, args: dict, images: Path, list_only: bool) -> int:
    params = StdioServerParameters(command="uv", args=["run", "--quiet", "eisen-mcp"], cwd=str(ROOT))
    async with Client(params, read_timeout_seconds=300) as client:
        if list_only:
            tools = await client.list_tools()
            for t in tools.tools:
                print(f"{t.name}: {(t.description or '').splitlines()[0]}")
            return 0
        res = await client.call_tool(tool, args)
        n = 0
        for block in res.content:
            if block.type == "text":
                print(block.text)
            elif block.type == "image":
                n += 1
                images.mkdir(parents=True, exist_ok=True)
                target = images / f"{tool}_{n}.png"
                target.write_bytes(base64.b64decode(block.data))
                print(f"[image {n}: {target}]")
        if res.is_error:
            print("[tool returned an error]", file=sys.stderr)
            return 1
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("tool", nargs="?")
    ap.add_argument("args", nargs="?", default="{}")
    ap.add_argument("--part", help="JSON file to pass as the 'part' argument")
    ap.add_argument("--images", default=os.environ.get("EISEN_IMAGES", "mcp_images"))
    ap.add_argument("--list", action="store_true")
    a = ap.parse_args()
    args = json.loads(a.args)
    if a.part:
        args["part"] = json.loads(Path(a.part).read_text())
    sys.exit(asyncio.run(run(a.tool, args, Path(a.images), a.list)))


if __name__ == "__main__":
    main()
