# Eisen

Eisen turns sheet metal drawings (PDF, or images such as scans and screenshots) into DXF files that
AutoCAD and nesting software can import directly. Between the drawing and the DXF sits a JSON part
description (the MDF format), in which every value records where it came from.

For now Claude does the reading, through an MCP server. Eisen supplies the tools Claude reads with,
and then checks the reading against the drawing before it writes anything:

```
drawing ──► Claude reads it with Eisen's tools ──► part JSON ──► checks ──► DXF + report
              (text with ids, exact geometry,                     │
               zoomed images)                                     └─ blocking problem: no DXF
```

A person approves each part before it is cut. The report lists what they need to look at.

## Install

Eisen needs Python 3.12 and [uv](https://docs.astral.sh/uv/).

```sh
uv sync                 # create .venv and install Eisen with its dependencies
uv run pytest           # run the tests
```

## Use it with Claude Code

The repository's `.mcp.json` registers the server as `eisen`. Open this folder in Claude Code and
approve the server when asked; `/mcp` shows whether it is connected. To use it from other folders as well:

```sh
claude mcp add --scope user eisen -- uv run --quiet --directory /path/to/eisen eisen-mcp
```

Then ask, for example, "Read samples/mounting_plate.pdf and export it to DXF." The server sends
Claude a workflow with its instructions, and the `read_drawing` prompt starts the same workflow.

**Drawings leave the machine.** When Claude reads a drawing, its text and images go to Anthropic.
This conflicts with NFR-9 in [docs/01-requirements-specification.md](docs/01-requirements-specification.md)
("no external AI at runtime"). Use it only with drawings you are allowed to share.

## The workflow

| Step | Tool | What it does |
|---|---|---|
| 1 | `list_drawings` | Lists the drawings in a folder, for a batch. |
| 2 | `open_drawing` | Page sizes, line widths, unit and scale hints, and an overview image with a grid. |
| 3 | `get_text`, `get_geometry`, `view_region` | Text items with ids, exact drawn lines, arcs and circles (in sheet mm), and zoomed images. |
| 4 | | Claude writes the part JSON. Each value cites a text id (`printed`), a calculation from printed values (`derived`), a stated rule (`assumed`) or a measurement (`scaled`). |
| 5 | `check_part` | Runs every check and returns blocking problems, items to review and information. |
| 6 | `overlay_part` | Draws the reading in red over the drawing. |
| 7 | `export_dxf` | Writes the DXF, a copy of the part JSON and the approval report. It refuses while anything blocks. |
| 8 | `write_job_file` | Writes one CSV for a batch, grouped by material and thickness for nesting. |

`uv run eisen schema` prints the JSON schema of the part format.

## What the checks catch

**Against the printed text.** Every cited text must exist and contain the value. A `derived` value
must equal its calculation. Callout counts such as `4×Ø6.6` must match the number of features that
cite them.

**Against the drawn geometry (vector PDFs).** Each feature, placed on the sheet, must lie within
0.05 mm of the drawn lines. Every thick line inside the part must belong to some feature, so a hole
the reading missed is reported. Features with any value that was not printed are held to this
strictly: a mismatch blocks.

**Against the drawn ink (images and scans).** Eisen locates each stroke's centre to a fraction of a
pixel and reports how far each contour lies from it. On a 6.4 px/mm screenshot of the mounting plate
the contours were within 0.024 mm. At that resolution it catches a hole moved 0.3 mm or a diameter
0.2 mm wrong. It also fits the placement to the drawn outline and gives the corrected
`source.view` if the measured one is off.

**Plausibility.** It checks for cutouts outside the part, overlapping cutouts, webs thinner than the
material, and near-equal sizes (4 against 4.123). When the drawing prints a mass, the computed mass
must agree with it.

**The DXF itself.** After writing, Eisen reads the file back and checks it: version, units, extents,
one closed outer contour, closed inner contours, direction, areas and layers.

## Output

For each part, in `eisen_out/` beside the drawing (or `$EISEN_OUT_DIR`):

| File | Contents |
|---|---|
| `<id>_<material>_<thickness><unit>.dxf` | AutoCAD 2000 ASCII DXF, in mm or inches. Outer contour on `CUT_OUTER` (counter-clockwise), cutouts on `CUT_INNER` (clockwise), as closed polylines with true arcs and circles. |
| `….mdf.json` | The part description that was exported. |
| `….report.md` | The approval report: values and their sources, items to review, check results. |
| `….export.json` | The check results, for the job file. |

`export_dxf` also takes `profile="r12"` for old software (R12 has no unit field, so set the unit in
the nester) and `profile="circles-as-polylines"` for nesters that do not accept circles.

## Command line

The same functions work without Claude, for scripting and testing:

```sh
uv run eisen open samples/mounting_plate.pdf --out out/
uv run eisen text samples/mounting_plate.pdf
uv run eisen check part.mdf.json
uv run eisen export part.mdf.json --out out/
uv run eisen job out/*.mdf.json --out out/job.csv
uv run eisen samples samples/          # regenerate the sample drawings
```

`scripts/mcp_call.py` calls any tool through a real MCP connection, the way Claude does.

## Limitations

- **Flat parts only.** Bends, flanges and unfolding are not handled.
- **Supported cutouts:** circles, slots, rectangles with corner radii, and closed profiles of lines
  and arcs. A profile outline carries a single source for all of its geometry.
- **No OCR.** On images and scans, Claude reads the printed values by eye and the check can't
  confirm them against a text layer. The report says so, and a person must confirm them.
- **Images have no coverage check.** A hole drawn on an image but missing from the reading shows
  up only through the callout count (`4×` with three holes) and the overlay.
- **Tested on generated drawings and one screenshot.** Real scans, with skew, noise and printer
  distortion, have not been tested yet.
