"""Command line for the same operations the MCP server offers (checks, export, rendering, samples)."""

from __future__ import annotations

import argparse
import base64
import json
import logging
import sys
from pathlib import Path

from .schema import Part


def _part(path: str) -> Part:
    return Part.model_validate_json(Path(path).read_text())


def _save_images(result, out: str | None, stem: str = "image") -> list[str]:
    """Write the PNG parts of a tool result to out (a file, or a folder for <stem>.png); return the text parts."""
    from mcp.server.mcpserver import Image

    texts, n = [], 0
    for item in result if isinstance(result, list) else [result]:
        if isinstance(item, Image):
            n += 1
            target = Path(out or f"{stem}.png")
            if target.is_dir() or (out or "").endswith(("/", "\\")):
                target.mkdir(parents=True, exist_ok=True)
                target = target / f"{stem}.png"
            if n > 1:
                target = target.with_name(f"{target.stem}_{n}{target.suffix}")
            target.write_bytes(item.data)
            texts.append(f"image written to {target}")
        else:
            texts.append(str(item))
    return texts


def main(argv=None):
    from . import server as srv

    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    for noisy in ("pdfminer", "ezdxf", "PIL"):  # their progress messages are not for the user
        logging.getLogger(noisy).setLevel(logging.ERROR)

    ap = argparse.ArgumentParser(prog="eisen", description="Eisen: drawing reading checks and nesting DXF export")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("check", help="check a part JSON (against its drawing, if source.file is set)")
    s.add_argument("part")
    s = sub.add_parser("export", help="check and export a part JSON to DXF, MDF JSON and report")
    s.add_argument("part")
    s.add_argument("--out")
    s.add_argument("--profile", default="default")
    s = sub.add_parser("overlay", help="draw a part over its drawing")
    s.add_argument("part")
    s.add_argument("--out", default="overlay.png")
    s = sub.add_parser("open", help="summary and overview image of a drawing")
    s.add_argument("drawing")
    s.add_argument("--out", default="overview.png")
    s = sub.add_parser("view", help="render a region of a drawing")
    s.add_argument("drawing")
    s.add_argument("--page", type=int, default=1)
    s.add_argument("--region", type=float, nargs=4, metavar=("X0", "Y0", "X1", "Y1"))
    s.add_argument("--out", default="view.png")
    s.add_argument("--no-grid", action="store_true")
    s = sub.add_parser("text", help="text items with ids")
    s.add_argument("drawing")
    s.add_argument("--page", type=int, default=1)
    s.add_argument("--contains")
    s = sub.add_parser("geometry", help="drawn lines, arcs and circles")
    s.add_argument("drawing")
    s.add_argument("--page", type=int, default=1)
    s.add_argument("--region", type=float, nargs=4, metavar=("X0", "Y0", "X1", "Y1"))
    s.add_argument("--solid-only", action="store_true")
    s.add_argument("--min-width", type=float, default=0.0)
    s.add_argument("--limit", type=int, default=300)
    s = sub.add_parser("job", help="write the nesting job CSV from exported .mdf.json files")
    s.add_argument("files", nargs="+")
    s.add_argument("--out", required=True)
    s = sub.add_parser("schema", help="print the MDF JSON schema")
    s = sub.add_parser("samples", help="write sample drawings (needs reportlab)")
    s.add_argument("out_dir")

    a = ap.parse_args(argv)
    if a.cmd == "check":
        print(srv.check_part(_part(a.part)))
    elif a.cmd == "export":
        print(srv.export_dxf(_part(a.part), a.out, a.profile))
    elif a.cmd == "overlay":
        print("\n".join(_save_images(srv.overlay_part(_part(a.part)), a.out, Path(a.part).name.split(".")[0] + "_overlay")))
    elif a.cmd == "open":
        print("\n".join(_save_images(srv.open_drawing(a.drawing), a.out, Path(a.drawing).stem + "_overview")))
    elif a.cmd == "view":
        r = a.region or [None] * 4
        print("\n".join(_save_images(srv.view_region(a.drawing, a.page, *r, grid=not a.no_grid), a.out, Path(a.drawing).stem + "_view")))
    elif a.cmd == "text":
        print(srv.get_text(a.drawing, a.page, contains=a.contains))
    elif a.cmd == "geometry":
        r = a.region or [None] * 4
        print(srv.get_geometry(a.drawing, a.page, *r, solid_only=a.solid_only, min_width=a.min_width, limit=a.limit))
    elif a.cmd == "job":
        print(srv.write_job_file(a.files, a.out))
    elif a.cmd == "schema":
        print(json.dumps(Part.model_json_schema(), indent=1))
    elif a.cmd == "samples":
        from .samples import write_samples

        for line in write_samples(a.out_dir):
            print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
