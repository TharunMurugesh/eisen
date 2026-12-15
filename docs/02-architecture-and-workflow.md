# Eisen: software architecture and workflow

| Field | Value |
| --- | --- |
| Document ID | EISEN-SAD-001 |
| Version | 0.2 (draft) |
| Date | 2026-12-13 |
| Owner | @Tharun |
| Status | Draft for review |
| Related | [Requirements specification](01-requirements-specification.md) (EISEN-SRS-001; FR, NFR and C numbers below refer to it) · [System design](03-system-design.md) (EISEN-SDD-001) · [README](../README.md) (setup per model) |
| Template | [arc42](https://arc42.org) sections, [C4 model](https://c4model.com) diagrams, concepts from ISO/IEC/IEEE 42010:2022 (stakeholders, concerns, views, decisions) |

The key words MUST, MUST NOT, SHOULD and MAY are used as defined in RFC 2119 and RFC 8174.

**Changes in 0.2.** This document now describes the architecture as built: an LLM reads the drawing through Eisen's MCP tools, deterministic checks gate the reading, and Eisen runs as a local program rather than a server stack. Any MCP client, or any OpenAI-compatible model through `eisen-agent`, can be the reader. The 0.1 plan (FastAPI, PostgreSQL, React review UI, trained graph models) is kept as planned work in §7.4, §9.3 and §13.

## Contents

1. [Introduction and goals](#1-introduction-and-goals)
2. [Stakeholders and concerns](#2-stakeholders-and-concerns)
3. [Constraints](#3-constraints)
4. [System context](#4-system-context)
5. [Solution strategy](#5-solution-strategy)
6. [Building blocks](#6-building-blocks)
7. [Runtime view: end-to-end workflows](#7-runtime-view-end-to-end-workflows)
8. [Data architecture](#8-data-architecture)
9. [Deployment view](#9-deployment-view)
10. [Cross-cutting concepts](#10-cross-cutting-concepts)
11. [Architecture decisions](#11-architecture-decisions)
12. [Quality scenarios](#12-quality-scenarios)
13. [Risks and technical debt](#13-risks-and-technical-debt)
14. [Repository layout](#14-repository-layout)
15. [Glossary](#15-glossary)
16. [Referenced standards](#16-referenced-standards)

---

## 1. Introduction and goals

Eisen turns a customer's sheet metal drawing into a verified flat-pattern DXF (AutoCAD 2000, mm or inch) and a job line for the nesting software. A language model reads the drawing with Eisen's tools and writes a part description in which every value cites its evidence. Deterministic code checks that description against the printed text and the drawn geometry, and writes the DXF only when nothing blocks. A person approves every part before it is cut.

**Quality goals, in priority order.** When two goals conflict, the higher one wins.

| Priority | Goal | Measure |
| --- | --- | --- |
| 1 | Correctness: no wrong blank exported silently | 0 silent errors on the gate set (NFR-1) |
| 2 | Traceability: every number explains its origin | 100% of MDF values carry evidence (FR-9) |
| 3 | Interoperability: output opens in AutoCAD and the nester with no cleanup | FR-14 checks pass |
| 4 | Model independence: any capable model can read, local or hosted | Changing the model is configuration only (NFR-11) |
| 5 | Confidentiality: drawings can stay on the machine | A local model works end to end (NFR-9) |
| 6 | Operator efficiency | Review under 2 min per part (NFR-7) |

## 2. Stakeholders and concerns

| Stakeholder | Main concerns | Addressed in |
| --- | --- | --- |
| Researcher and developer (owner) | Measurable results, clean licences, models replaceable | §5, §6, §11 |
| Review operator | Fast, trustworthy review; a report that says what to look at | §7.3, §10.2 |
| Production planner | DXF and job file import cleanly into the nester; batches | §6.2, §7.2, §10.5 |
| Shop floor | Correct blank size and hole positions | §10.1, §12 |
| Customer (drawing owner) | Confidentiality: where the drawing goes | §9, §10.3 |
| Installer or IT | Runs on one machine with the shop's chosen model | §9 |
| Future maintainer | Clear tool contracts, one schema | §6, §8 |

## 3. Constraints

The binding list is in the requirements specification (C-1 to C-15). Those that shape the architecture:

- **Output (C-5, C-6):** AutoCAD 2000 DXF only, with a limited entity set. No DWG output.
- **Licences (C-10):** only MIT, BSD, Apache-2.0 or similarly permissive components in the product. No GPL, AGPL, SSPL or source-available licences. Model weights are chosen per installation and carry their own licences.
- **Data (C-9, NFR-9):** a hosted model receives the drawing; a local model keeps it on the machine. The installation chooses.
- **Model behaviour (C-13):** the reader is not deterministic and can be wrong without knowing it, so nothing it writes is trusted unchecked.
- **Hardware (C-1 to C-4):** a laptop with a 6 GB GPU limits local models to small ones.

## 4. System context

C4 level 1: Eisen and the people and systems around it.

```mermaid
flowchart LR
    cust["Customer<br/>(sends drawings)"]
    op["Planner / operator"]

    subgraph host["User's machine"]
        client["Model client<br/>Claude Code, Claude Desktop, Cursor,<br/>VS Code, LM Studio, Open WebUI,<br/>or eisen-agent"]
        sys["Eisen<br/>tools + checks + DXF writer"]
        local["Local model server<br/>(optional: Ollama, LM Studio,<br/>llama.cpp, vLLM)"]
    end

    hosted["Hosted model<br/>(optional: Anthropic, OpenAI,<br/>Google, OpenRouter, ...)"]
    nester["Nesting software<br/>(existing)"]
    acad["AutoCAD / DWG TrueView<br/>(format check, optional DWG save)"]

    cust -- "PDF / image" --> op
    op -- "asks: read these drawings" --> client
    client <-- "MCP tool calls" --> sys
    client <-- "prompts, tool results, images" --> local
    client <-. "only if chosen" .-> hosted
    sys -- "DXF + report + job CSV" --> op
    op -- "approved DXF + job CSV" --> nester
    sys -. "sample DXFs" .-> acad
```

**Interfaces at the boundary**

| Interface | Direction | Format | Standard / spec |
| --- | --- | --- | --- |
| Drawing input | In | Vector PDF, PNG, JPEG, TIFF, BMP, WebP | ISO 32000 (PDF) |
| Reader tools | In/out | MCP over stdio or streamable HTTP (`/mcp`) | Model Context Protocol |
| Model connector | Out | OpenAI-compatible chat completions with tool calls (`eisen-agent`) | De facto API, served by Ollama, LM Studio, llama.cpp, vLLM and hosted providers |
| Part description | In/out | MDF JSON, validated against its JSON Schema | §8.1 |
| Flat pattern | Out | DXF AC1015 (or AC1009), ASCII, mm or inch | AutoCAD DXF reference; FR-14 |
| Job file | Out | CSV, UTF-8, comma-separated, header row | RFC 4180 |
| Report | Out | Markdown per part, plus check results as JSON | FR-16 |
| Command line | In/out | `eisen open | text | geometry | view | check | overlay | export | job | schema` | §6.1 |

## 5. Solution strategy

| Problem | Approach | Why |
| --- | --- | --- |
| A model can be wrong without knowing it | The model reads; code decides. Every value cites evidence, and the checks compare it with the printed text and the drawn geometry. Export is refused while anything blocks. | Each line in the DXF traces back to a printed or proven value (ADR-001, ADR-010). |
| Most drawings already show the flat pattern | Give the model the exact vector geometry and text with ids, and check its reading against them within 0.05 mm, or the sheet's own precision when that is coarser. | CAD-exported PDFs are drawn to scale, so a misread value disagrees with the drawing (ADR-002). |
| Training data does not exist yet | Use a general LLM as the reader now; collect approved readings as the corpus for in-house models later. | Works on day one; the corpus builds itself (ADR-011). |
| Shops differ in which model they may use | Speak MCP, the open protocol for model tools, and connect OpenAI-compatible endpoints for models with no MCP client. | One code path for Claude, other hosted models and local models (ADR-012). |
| Confidential drawings | Local models through Ollama, LM Studio or similar keep drawings on the machine. | NFR-9 without giving up the LLM reader (ADR-013). |
| Nesters differ | Output profiles (layers, colours, direction, DXF version) | No change to the reading per nester (ADR-004). |
| Trust | Mandatory human approval, a report of what to review | Operators keep trusting flags (ADR-007). |

## 6. Building blocks

### 6.1 Containers (C4 level 2)

Everything runs as one Python package on the user's machine. There is no database and no web service; files are the interface.

```mermaid
flowchart TB
    subgraph clients["Model side (choose one)"]
        mcpc["MCP client<br/>Claude Code, Claude Desktop, Cursor,<br/>VS Code, Gemini CLI, Codex CLI, LM Studio"]
        httpc["URL-based MCP client<br/>Open WebUI and others"]
        agent["eisen-agent<br/>OpenAI-compatible connector"]
        llm["Chat-completions endpoint<br/>Ollama, LM Studio, llama.cpp, vLLM,<br/>OpenAI, OpenRouter, Gemini"]
    end

    subgraph eisen["Eisen package (Python 3.12)"]
        srv["eisen-mcp<br/>MCP server: 9 tools, 1 prompt,<br/>workflow instructions"]
        core["Core library<br/>sheet, units, schema, geometry,<br/>validate, crosscheck, dxf, report"]
        cli["eisen<br/>command line"]
    end

    fs[("Files<br/>drawings in; eisen_out/:<br/>DXF, MDF JSON, report, job CSV")]

    mcpc -- "stdio" --> srv
    httpc -- "streamable HTTP /mcp" --> srv
    agent -- "MCP (in-process or HTTP)" --> srv
    agent -- "HTTPS / HTTP JSON" --> llm
    srv --> core
    cli --> core
    core <--> fs
```

| Container | Responsibility | Technology | Licence |
| --- | --- | --- | --- |
| `eisen-mcp` | Serves the reading tools and the workflow instructions over MCP; stdio by default, streamable HTTP with `--http` | MCP Python SDK | MIT |
| `eisen-agent` | Connects a chat-completions model to the tools: offers tool schemas, runs tool calls, returns text and images, keeps the conversation | httpx2, MCP Python SDK | BSD-3, MIT |
| `eisen` | The same functions from the command line, for scripting, tests and readers without a model | argparse | n/a |
| Core library | Loading drawings, parsing printed numbers, the MDF schema, geometry, checks, DXF writing and verification, reports | pdfminer.six, pypdfium2, Pillow, NumPy, Shapely, ezdxf, pydantic | MIT / BSD / Apache-2.0 |
| Model client | Runs the model and decides which tool to call next | Chosen by the user | Not part of Eisen |

### 6.2 Components (C4 level 3)

```mermaid
flowchart LR
    sheet["sheet.py<br/>PDF + image loading,<br/>primitives, render"]
    units["units.py<br/>printed-number parser,<br/>unit + scale hints"]
    schema["schema.py<br/>MDF model + JSON Schema"]
    geom["geometry.py<br/>contours, placement"]
    val["validate.py<br/>evidence, geometry,<br/>plausibility, mass"]
    cross["crosscheck.py<br/>reading vs drawn lines / ink"]
    dxf["dxf.py<br/>writer, profiles, verifier"]
    rep["report.py<br/>report.md, job CSV"]
    srv["server.py<br/>MCP tools"]
    agent["agent.py<br/>chat-completions loop"]

    srv --> sheet & units & val & dxf & rep & geom
    val --> schema & geom & cross & units & sheet
    cross --> sheet & geom
    dxf --> geom
    agent --> srv
```

**Tools** (the reader's whole interface; MCP and the command line expose the same functions):

| Tool | Input | Output | Side effects |
| --- | --- | --- | --- |
| `list_drawings` | Folder | Drawings with kind and size | None |
| `open_drawing` | Path | Page sizes, sheet format, primitive counts, line widths, unit and scale hints, notes; overview image with grid | None |
| `view_region` | Path, page, region | Zoomed image with a grid in sheet coordinates | None |
| `get_text` | Path, page, region, filter | Text items with ids (`p1:T12`), position, angle, height | None |
| `get_geometry` | Path, page, region, filters | Lines, arcs, circles with ids, width and dash flag, thickest first | None |
| `place_view` | Path, page, outline width and height, region | Candidate placements (origin, scale, rotation 0 or 90) of the drawn bounding box, with how much of each edge is drawn | None |
| `check_part` | MDF part | Issues by severity, check statistics, a `part_ref` | Remembers the part and its check for the session |
| `overlay_part` | MDF part or `part_ref` | The reading drawn in red over the drawing | None |
| `export_dxf` | MDF part or `part_ref`, folder, profile, optional `items` (one part block per item that shares the shape) | Paths, DXF verification, items to review (per item) | Writes DXF, MDF JSON, report, export record; refuses while anything blocks |
| `write_job_file` | Exported `.mdf.json` files, CSV path | Rows, groups by material and thickness, problems | Writes the job CSV |

The server also sends **workflow instructions** (how to read, place, cite evidence and check) at connection, and offers the `read_drawing` prompt. Clients that show server instructions to the model, and `eisen-agent`, use them as the system prompt.

## 7. Runtime view: end-to-end workflows

### 7.1 Overview of the workflows

| # | Workflow | Trigger | Ends with | Status |
| --- | --- | --- | --- | --- |
| W1 | Drawing reading and export | User asks the model to read a drawing or a folder | DXF, MDF JSON and report per part; job CSV | Built |
| W2 | Review and approval | Operator opens the report | Part approved and sent to the nester, or corrected and re-exported | Manual; records planned |
| W3 | In-house model training | Enough approved readings | A trained reader behind the same tools, or none | Planned (v3) |
| W4 | Software release | Commit or tag | Tested, scanned package | Partly (tests) |

### 7.2 W1: drawing reading and export

The same sequence runs whichever model reads. With an MCP client, the client plays the "Client" role; with a model that has no MCP client, `eisen-agent` does.

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant C as Client (MCP client or eisen-agent)
    participant M as Model (local or hosted)
    participant E as eisen-mcp
    participant FS as Files

    U->>C: "Read drawing.pdf and export it"
    C->>E: initialize, list_tools
    E-->>C: tools, schemas, workflow instructions
    C->>M: instructions + request + tool schemas
    M->>C: call open_drawing(path)
    C->>E: open_drawing
    E->>FS: read drawing
    E-->>C: summary + overview image
    C->>M: result (images as a user message for chat-completions models)
    loop read the title block, dimensions and flat view
        M->>C: get_text / view_region / get_geometry
        C->>E: tool call
        E-->>C: text with ids, zoomed images, exact geometry
        C->>M: results
    end
    M->>C: check_part(part)
    C->>E: check_part
    E-->>C: issues (block / review / info)
    opt material or thickness not printed
        M-->>U: question
        U->>M: answer
    end
    M->>C: overlay_part, then export_dxf(part_ref)
    C->>E: export_dxf
    E->>E: check again; refuse if anything blocks
    E->>FS: DXF, MDF JSON, report, export record
    E->>E: read the DXF back and verify it
    E-->>C: paths, verification, items to review
    C->>M: result
    M-->>U: what was written, what a person must review
```

For a batch, the model repeats the reading per file and per page, then calls `write_job_file` with the exported `.mdf.json` files. Rules:

- A drawing problem (contradiction, missing thickness, mismatch with the drawing) is an **issue** returned to the model, not an error. The model fixes its reading or asks the user.
- `export_dxf` exports only a checked part: the part_ref of one `check_part` checked (its report is reused, unless the drawing has changed since), or a part it checks itself. A model cannot export a part with a blocking issue, whatever it claims. The reference is a hash of the part's content, so a changed part needs a new check.
- Tool errors (a missing file, a schema violation such as `diameter` for `d`) come back as error results with a clear message, so the model can correct the call.
- `eisen-agent` stops after 80 model turns per user message (`--max-steps`) and reports that it stopped.

### 7.3 W2: review and approval

```mermaid
flowchart TD
    a["Operator opens report.md"] --> b["Values and their sources;<br/>items to review; DXF checks"]
    b --> c{"Anything to review?"}
    c -- "assumed, scaled, unverifiable text" --> d["Check against the drawing<br/>(overlay image, the drawing itself)"]
    d --> e{"Correct?"}
    e -- "no" --> f["Tell the model what is wrong,<br/>or edit the MDF JSON"]
    f --> g["check + export again"]
    g --> b
    e -- "yes" --> h
    c -- "nothing" --> h["Approve: send DXF + job line to the nester"]
```

- A part with a blocking issue never reaches this point: no DXF exists for it.
- Today approval is a person's decision outside Eisen. FR-17 (approval records: who, when, which MDF version and DXF hash) and FR-18 (corrections as training data) are planned for v0.2.
- Exporting a part again overwrites its files in `eisen_out/`. Keep approved DXFs in the nester's folder, not in `eisen_out/`.

### 7.4 W3: in-house model training (planned, v3)

Kept from version 0.1, with one change: the corpus now comes mainly from approved LLM readings, which carry evidence links between printed text and geometry and are therefore labelled data.

```mermaid
flowchart LR
    subgraph data["Data (CPU, ext4 volume)"]
        appr["Approved MDF readings<br/>(text ids → features)"]
        syn["Synthetic generator<br/>(drawgen.py)"]
        corr["Operator corrections"]
        man["Dataset manifest<br/>files + SHA-256 + split"]
    end
    subgraph train["Training (GPU, 6 GB)"]
        t["Train classifier + linker<br/>bf16, checkpoint every 15 min"]
    end
    subgraph gate["Evaluation"]
        gs["Gate set (50 real)"]
        ok{"Beats the LLM reader<br/>on silent errors and<br/>automation rate?"}
    end
    appr --> man
    syn --> man
    corr --> man
    man --> t --> gs --> ok
    ok -- "yes" --> reg["Offer as a reader option"]
    ok -- "no" --> keep["Keep the LLM reader"]
```

- Splits are by **customer**, not by drawing.
- Only drawings from customers who granted training permission enter a manifest (C-9).

### 7.5 W4: software release

```mermaid
flowchart LR
    c["Commit<br/>(one change per commit)"] --> u["Unit + protocol tests<br/>pytest (incl. MCP stdio + HTTP,<br/>eisen-agent with a scripted model)"]
    u --> lic["Licence scan<br/>fail on GPL / AGPL / SSPL"]
    lic --> ev["Evaluation suite<br/>gate set, per model"]
    ev --> dx["DXF conformance<br/>FR-14 checks"]
    dx --> b["Build package<br/>+ SBOM (CycloneDX)"]
    b --> t["Tag SemVer release"]
```

Built today: the test suite. Planned: licence scan, gate-set evaluation, SBOM and packaging.

## 8. Data architecture

### 8.1 MDF part description

One JSON document per part (`format: "MDF"`, `version: "0.1"`), defined by pydantic models in `schema.py`; `eisen schema` prints its JSON Schema. Unknown keys are errors, so a misspelt field cannot be dropped silently. In version 0.1 of this document it was called the Part IR.

Abridged from `tests/fixtures/mounting_plate.mdf.json`:

```json
{
  "format": "MDF", "version": "0.1", "units": "mm",
  "part": {"id": "BRK-120-70-5", "revision": "A", "material": "S235JR", "thickness": 5, "declared_mass_kg": 0.32,
           "evidence": {"material": {"source": "printed", "text_id": "p1:T16"},
                        "thickness": {"source": "printed", "text_id": "p1:T7"}}},
  "outline": {"type": "rect", "width": 120, "height": 70,
              "evidence": {"width": {"source": "printed", "text_id": "p1:T8"},
                           "height": {"source": "printed", "text_id": "p1:T5"}}},
  "cutouts": [
    {"id": "H1", "type": "circle", "x": 15, "y": 55, "d": 6.6,
     "evidence": {"x": {"source": "printed", "text_id": "p1:T1"},
                  "y": {"source": "derived", "calc": "70 - 15"},
                  "d": {"source": "printed", "text_id": "p1:T3"}}},
    {"id": "H2", "type": "circle", "x": 105, "y": 55, "d": 6.6,
     "evidence": {"x": {"source": "assumed", "rule": "mirror of H1 about the vertical centre line", "calc": "120 - 15"},
                  "y": {"source": "derived", "calc": "70 - 15"},
                  "d": {"source": "printed", "text_id": "p1:T3"}}}
  ],
  "source": {"file": "samples/mounting_plate.pdf", "page": 1, "view": {"origin": [45.0, 70.0], "scale": 1.0}}
}
```

| Entity | Key fields |
| --- | --- |
| Part | `units` (`mm` or `in`), `part` (id, name, revision, material, thickness, quantity, general tolerance, declared mass), `outline`, `cutouts`, `source`, `notes` |
| Outline | `rect` (width, height, corner radius) or `profile` (start point and line/arc segments) |
| Cutout | `circle` (x, y, d), `slot` (x, y, length, width, length type, angle), `rect` (centre, width, height, corner radius, angle), `profile`, `pattern` (equal copies of a circle, slot or rect at a constant pitch: the first copy, count, dx, dy, and count2, dx2, dy2 for a grid; its copies are named `id.1`, `id.2`, … and checked one by one) |
| Evidence | per value: `source` (printed, derived, assumed, scaled), `text_id` or `text`, `calc`, `rule`, `note` |
| Source | drawing file, page, and `view` (origin and scale on the sheet, rotation) that places the part on the drawing |

Rules:

- The part's origin is the outline's lower-left corner, x right, y up; lengths in `units`, angles in degrees counter-clockwise.
- Every value that is not a default (angle 0, sharp corners) MUST carry evidence; a value without it is flagged `UNSOURCED`.
- A `scaled` value is always flagged for a person's approval; an `assumed` one is always reviewed.
- `version` follows SemVer: a breaking change bumps the major version and ships a migration.

### 8.2 Files and retention

Eisen keeps no database. All state is in files the user controls.

| Data | Where | Name |
| --- | --- | --- |
| Original drawings | Wherever the user keeps them | Unchanged |
| DXF | `eisen_out/` beside the drawing, or `$EISEN_OUT_DIR`, or `out_dir` | `<id>_<material>_<thickness><unit>.dxf` |
| Exported part description | Same folder | `….mdf.json` |
| Review report | Same folder | `….report.md` |
| Check results for the job file | Same folder | `….export.json` |
| Job file | Path given by the user | CSV |

The model client's conversation history (which the client keeps, not Eisen) holds the drawing images and text the model saw. With a hosted model, the provider's retention terms apply to it.

### 8.3 Data lineage

```mermaid
flowchart LR
    d["Drawing<br/>sha256 (open_drawing)"] --> mdf["MDF reading<br/>with evidence"]
    m["Model + client<br/>(chosen by user)"] --> mdf
    mdf --> chk["Check results"]
    chk --> dxf["DXF<br/>(verified)"]
    mdf --> rep["Report"]
    chk --> rep
    dxf --> job["Job CSV row"]
```

Planned with FR-17: record the model name and Eisen version in the export record, so each DXF names the model that read it (NFR-9).

## 9. Deployment view

### 9.1 One machine, chosen model

Eisen installs with `uv sync` into a Python 3.12 environment on Linux, macOS or Windows. How the model is attached is the only difference between installations:

| Setup | Model runs | Drawings leave the machine? | Transport |
| --- | --- | --- | --- |
| A: MCP client with a hosted model (Claude Code, Claude Desktop, Cursor, VS Code, Gemini CLI, Codex CLI) | Provider's cloud | Yes | stdio |
| B: LM Studio with a local model | This machine | No | stdio (LM Studio is the MCP client) |
| C: Open WebUI or another URL-based client | Local or hosted, as configured there | Depends on the model | streamable HTTP (`eisen-mcp --http`) |
| D: `eisen-agent` with Ollama, LM Studio, llama.cpp or vLLM | This machine, or a GPU server on the local network | No (local network at most) | In-process MCP; HTTP to the model |
| E: `eisen-agent` with a hosted OpenAI-compatible API | Provider's cloud | Yes | Same as D |

```mermaid
flowchart TB
    subgraph m["User's machine"]
        subgraph py["uv environment (Python 3.12)"]
            agent["eisen-agent"]
            srv["eisen-mcp"]
        end
        client["MCP client app"]
        ol["Ollama / LM Studio / llama.cpp"]
        gpu["GPU (optional)"]
        files[("drawings, eisen_out/")]
    end
    gpusrv["GPU server on the LAN<br/>(optional, vLLM)"]
    cloud["Hosted model API<br/>(optional)"]

    client -- "stdio" --> srv
    agent --> srv
    agent -- "HTTP" --> ol
    agent -. "HTTP" .-> gpusrv
    agent -. "HTTPS" .-> cloud
    client -. "HTTPS" .-> cloud
    ol --> gpu
    srv --> files
```

### 9.2 Development: the laptop

| Node | Spec | Runs |
| --- | --- | --- |
| Windows host | Acer Predator PHN16-71, 15.7 GiB RAM | WSL2; AutoCAD or DWG TrueView for format checks; optionally Claude Desktop or LM Studio |
| WSL2 Ubuntu 26.04 | i7-13700HX (24 threads), 12 GB RAM after `.wslconfig` change, 922 GB ext4 | Eisen in a uv environment; Claude Code; Ollama |
| GPU | RTX 4050 Laptop, 6 GB | Local models (small, §5 of the requirements) |

A Windows MCP client can start the server inside WSL with `wsl` as its command (see the README). Drawing paths are then WSL paths.

### 9.3 Shared server (planned)

When several operators share one installation, `eisen-mcp --http` runs on a server in the shop's network, next to a local model server (vLLM or Ollama on a GPU machine). The HTTP transport has no authentication today, so it MUST stay on a trusted network or behind a reverse proxy with TLS and authentication until FR-17 brings user accounts. The 0.1 plan (API service, job queue, PostgreSQL for approvals and corrections, React review UI) remains the target for this setup.

### 9.4 Public server

`eisen-mcp --http --data DIR` serves Eisen on the internet, for MCP apps that reach a URL (Claude on the web, the desktop app and the phone). The server can't see the user's files, so drawings are uploaded to workspaces: folders under `DIR` named by a random id, each with a web page (`/w/<id>`) for uploading drawings and downloading exports. Tools resolve every path inside a workspace (`<id>/<file>`) and refuse anything else; exports go to `<id>/eisen_out/` and return download links. A `new_workspace` tool lets the model start one and send the user the link. For hosts that render MCP Apps, `export_dxf` and `write_job_file` carry a download view (`download_view.py`, `ui://eisen/downloads.html`) that saves each written file with the host's `downloadFile`, so the files arrive in the chat. Their text comes in the tool result's `_meta` (`eisen/files`, up to 512 KB), which MCP Apps keeps out of the model's context: the buttons work even after the server has slept and lost the files. Larger files are fetched through the app-only `read_export` tool. The view's library (`@modelcontextprotocol/ext-apps`) is vendored in `src/eisen/vendor/ext-apps` and inlined, so the view loads nothing from a CDN. Workspaces are deleted a set number of days after their last use (7 by default). There are no accounts: a workspace's id is its only key. What one caller can cost the others is bounded instead: uploads are streamed to disk and checked by their first bytes; the space is capped per workspace and in all, and the least recently used workspaces are deleted to make room (new work wins over old exports, which the user was told to download); tool calls run a few at a time, waiting their turn in the event loop rather than in worker threads; PDFs past a page count and images past a pixel count are refused. A crafted PDF can still occupy a turn or exhaust memory, which restarts the server: the residual risk of an open server on a small instance. It ships as a Docker image (`Dockerfile`); `.github/workflows/test.yml` tests every push and, on `master`, calls Render's deploy hook once the tests pass, waits until `/version` reports the pushed commit, and runs `scripts/smoke_test.py` against the live server. On Render's free instance the disk, workspaces included, is wiped on each sleep, restart and deploy.

## 10. Cross-cutting concepts

### 10.1 Units, tolerances and numerics

- The part keeps its own unit, mm or inch, from the drawing to the DXF. Conversion, where needed, uses exactly 25.4 mm per inch.
- Sheet coordinates are millimetres for PDFs and pixels for images, origin at the sheet's lower-left corner, y up. `source.view.scale` converts sheet units to part units.
- Tolerances used in the system:

| Purpose | Value |
| --- | --- |
| Printed or derived value against its evidence | relative 1 × 10⁻⁶ |
| Reading against drawn vector geometry | max(0.05 mm on the part, 2 × the PDF's coordinate grid, 0.01 mm on the sheet), after fitting the placement to the drawn outline (a correction of at most max(10 × tolerance, 0.5% of the view)) |
| Unexplained drawn geometry inside the part | lines farther than max(4 × tolerance, 0.1 mm) from every feature |
| Reading against ink on images | max(1.5 px, 0.1 mm), reported in mm per drawing |
| Near-equal sizes flagged | within 5% but not equal |
| DXF read back against the part | relative 1 × 10⁻⁶ (extents, areas) |

### 10.2 Issues and error handling

| Severity | Meaning | Effect |
| --- | --- | --- |
| block | Output would be wrong or unknown | `export_dxf` refuses |
| review | Assumption, measurement or doubtful reading | Listed in the report for the person approving |
| info | Context | Listed in the check results |

Issue codes are stable strings. Blocking: `PRINTED_MISMATCH`, `DERIVED_MISMATCH`, `EVIDENCE_INVALID`, `OUTLINE_INVALID`, `CUTOUT_INVALID`, `GEOMETRY_INVALID`, `CUTOUT_OUTSIDE`, `CUTOUTS_OVERLAP`, `DUPLICATE_ID`, `SOURCE_PAGE`, `PLACEMENT_MISMATCH`, `PLACEMENT_IMPRECISE`, and `DRAWN_MISMATCH` / `INK_MISS` for features with any value not printed. Review: `ASSUMED`, `SCALED_VALUE`, `UNSOURCED`, `PRINTED_NOT_FOUND`, `CALC_NUMBER_NOT_PRINTED`, `COUNT_MISMATCH`, `UNEXPLAINED_GEOMETRY`, `NOTHING_DRAWN_HERE`, `THIN_WEB`, `NEAR_EQUAL`, `THREAD_HOLE`, `MASS_MISMATCH`, `MATERIAL_MISSING`, `THICKNESS_MISSING`, `MATERIAL_UNRECOGNISED`, `NO_PLACEMENT`, `FRAME_ORIGIN`, `INK_UNCLEAR`, `PART_ID_MISSING`, `QUANTITY_MISSING`, `SOURCE_NOT_FOUND`, `NOT_CHECKED_AGAINST_DRAWING` (no `source.file`: read from a picture in the chat), and `DRAWN_MISMATCH` / `INK_MISS` for fully printed features. Info: `MASS_OK`, `MASS_NOT_CHECKED`, `PLACEMENT_REFINED`, `RASTER_ONLY`, `TEXT_NOT_VERIFIABLE` (review, and once for the whole part, when the dimensions are drawn as line strokes). A code that occurs more than three times is reported once, with its count and every feature it names.

### 10.3 Security and confidentiality

- **Where drawings go is the installation's choice** (§9.1). With a hosted model, the drawing's text and rendered images go to that provider; with a local model they stay on the machine or the local network. The README states this for each setup.
- Eisen itself makes no network calls except `eisen-agent`'s requests to the configured model endpoint.
- API keys are read from the environment (`EISEN_LLM_API_KEY`, `OPENAI_API_KEY`) or the command line, never written to files.
- `eisen-mcp --http` listens on 127.0.0.1 by default and has no authentication. Binding it to another address exposes the tools, which read and write files the server's user can reach, to the network.
- Tools read any path the user's account can read; the model chooses the paths. Run Eisen under an account that can reach only the drawings it should.
- A public server (`--data`, §9.4) is the exception: tools reach only the upload workspaces, which are deleted after their last use. Each workspace is as private as its random id; the server itself is open to anyone.
- Training data (v3): drawings from a customer without a training permission record MUST NOT enter a dataset manifest.

### 10.4 Configuration

| Setting | Where |
| --- | --- |
| Model endpoint, model name, API key | `eisen-agent` options or `EISEN_LLM_BASE_URL`, `EISEN_LLM_MODEL`, `EISEN_LLM_API_KEY` |
| MCP registration | The client's MCP settings (`.mcp.json` for Claude Code in this repository) |
| Output folder | `out_dir`, or `$EISEN_OUT_DIR`, or `eisen_out/` beside the drawing |
| Nester profile | `profile` on `export_dxf`: `default`, `r12`, `circles-as-polylines`; defined in `dxf.py` |

Planned (0.1 plan, still valid): shop rules, bend tables and nester profiles as versioned YAML validated by JSON Schema.

### 10.5 DXF output conformance

As specified in FR-14: AC1015 ASCII, `$INSUNITS` 4 (mm) or 1 (inch), only LWPOLYLINE, CIRCLE and etch TEXT, closed contours with true arcs, layers `CUT_OUTER`, `CUT_INNER` and `ETCH` mapped per profile. Every file is read back with ezdxf and checked before the tool reports success.

### 10.6 Observability

- The server logs warnings to stderr; library chatter (pdfminer, ezdxf, Pillow) is silenced.
- `eisen-agent` prints each tool call to stderr, so the user sees what the model is doing.
- Each export writes `….export.json` with issue counts, the profile and the DXF verification result.

### 10.7 Engineering standards

| Area | Standard |
| --- | --- |
| Python style | PEP 8; type hints throughout |
| Tests | pytest; geometry, units, sheet loading, checks, DXF, the MCP protocol over stdio and HTTP, and `eisen-agent` against a scripted model |
| Versions | Semantic Versioning 2.0.0 for the package and the MDF schema |
| Commits | One logical change per commit, under the author's name |
| Supply chain | Licence of every dependency noted in `pyproject.toml`; CycloneDX SBOM per release (planned) |

## 11. Architecture decisions

| ADR | Decision | Status | Main reason |
| --- | --- | --- | --- |
| 001 | The model reads; deterministic code checks and writes all geometry | Accepted (revised) | Every output value is provable |
| 002 | Check readings against the drawn vector geometry first, ink on images | Accepted | Exact and cheap on CAD-exported PDFs |
| 003 | AutoCAD 2000 DXF (AC1015) as the output format; no DWG output | Accepted | Opens in every AutoCAD since 2000 and in almost all nesters; no DWG licence |
| 004 | Nester differences as output profiles | Accepted | No code change per customer or machine |
| 005 | No vision model in v1; ≤ 4B with QLoRA from v3 | Superseded by 011 | A general LLM reads now; in-house models are v3 research |
| 006 | In-house solver on SciPy | Deferred | The evidence checks replace solving for flat parts; needed again for unfolding |
| 007 | Mandatory human approval before cutting | Accepted | Material safety and trust |
| 008 | Valkey instead of Redis; no MinIO | Deferred with the server stack | Still applies if the server stack is built |
| 009 | Single process locally | Accepted (revised) | Eisen is one package; a server is optional |
| 010 | Every value carries evidence; export refuses while anything blocks | Accepted | A model's confidence is not evidence |
| 011 | A general LLM is the reader until in-house models beat it on the gate set | Accepted | Works without a training corpus; approved readings become that corpus |
| 012 | Expose the tools over MCP (stdio and streamable HTTP); connect models without an MCP client through an OpenAI-compatible loop (`eisen-agent`) | Accepted | One interface for Claude, other hosted models and local models |
| 013 | Data locality is an installation choice; local models are first-class | Accepted | NFR-9 for shops that require it, without excluding hosted models where allowed |
| 014 | No database in v0.1; files are the interface | Accepted | Simple install; approval records come with FR-17 |

## 12. Quality scenarios

| ID | Quality | Scenario | Expected response |
| --- | --- | --- | --- |
| QS-1 | Correctness | The model reads a printed 120 as 170 | `PRINTED_MISMATCH` against the cited text (block); `DRAWN_MISMATCH` against the drawn lines |
| QS-2 | Correctness | The model invents a hole position | No evidence: `UNSOURCED` (review); off the drawn circle: `DRAWN_MISMATCH` (block when not printed) |
| QS-3 | Correctness | The model misses a hole | Thick drawn circle inside the part: `UNEXPLAINED_GEOMETRY`; `4×` callout with three holes: `COUNT_MISMATCH` |
| QS-4 | Correctness | The model claims success but a check blocks | `export_dxf` refuses and writes nothing |
| QS-5 | Model independence | The shop moves from a hosted model to Ollama | Change `--base-url` and `--model`; no code change; same checks |
| QS-6 | Confidentiality | A customer forbids sending drawings out | Use setup B or D (§9.1); no outbound traffic |
| QS-7 | Interoperability | A new nester needs R12 | `profile="r12"`; no change to the reading |
| QS-8 | Robustness | A small local model sends malformed tool arguments | The tool result says what is wrong; the model retries; the conversation continues |
| QS-9 | Context limits | A small local model's context fills with images | Only the newest images are kept (`--keep-images`) |

## 13. Risks and technical debt

The full risk register is in the [system design](03-system-design.md#risks-and-mitigations). Architecture-specific items:

| Risk | Mitigation |
| --- | --- |
| Weak local models misread or loop | Checks block wrong values; `--max-steps`; measure each model on the gate set before production use |
| A model with no vision reads only text | `--no-images`; the reader works from the text layer and vector geometry; scans need vision |
| Differences between OpenAI-compatible servers (tool-call format, `$defs` support) | `eisen-agent` accepts arguments as a string or an object, and inlines schema references on request (`--inline-refs`); tested against a scripted model; test each server once |
| HTTP transport exposed without authentication | Localhost by default; document the risk; authentication with FR-17 |
| No approval record yet | FR-17 in v0.2 |
| Hosted model receives confidential drawings | README and §10.3 state it per setup; local setups available |

## 14. Repository layout

```text
eisen/
├── docs/                    01 requirements, 02 architecture, 03 design
├── samples/                 generated sample drawings (PDF)
├── scripts/mcp_call.py      call one tool over a real MCP connection
├── src/eisen/
│   ├── sheet.py             PDF and image loading, primitives, rendering
│   ├── units.py             printed-number parser, unit and scale hints
│   ├── schema.py            MDF part description
│   ├── geometry.py          contours, placement on the sheet
│   ├── validate.py          evidence, geometry and plausibility checks
│   ├── crosscheck.py        reading against drawn lines (PDF) or ink (images)
│   ├── dxf.py               DXF writer, nester profiles, verifier
│   ├── report.py            review report, job CSV
│   ├── server.py            eisen-mcp: MCP tools, instructions, prompt
│   ├── agent.py             eisen-agent: OpenAI-compatible model connector
│   ├── cli.py               eisen command line
│   ├── drawgen.py           synthetic drawings for tests and samples
│   └── samples.py           sample drawing set
├── tests/                   unit, protocol and agent tests; fixtures
├── .mcp.json                Claude Code registration
└── pyproject.toml           package, dependencies (with licences), commands
```

## 15. Glossary

| Term | Meaning |
| --- | --- |
| MDF | Eisen's JSON part description; every value carries evidence. Called Part IR in version 0.1 of these documents. |
| Evidence | Where a value came from: printed, derived, assumed or scaled |
| Reader / model | The LLM that reads the drawing through Eisen's tools |
| MCP | Model Context Protocol: the open protocol through which a model client calls tools |
| MCP client | The application that runs the model and calls the tools (Claude Code, LM Studio, …) |
| `eisen-agent` | Eisen's own client for models that speak the OpenAI chat-completions API |
| Chat-completions endpoint | An HTTP API in OpenAI's format (`/v1/chat/completions`), offered by Ollama, LM Studio, llama.cpp, vLLM and many hosted providers |
| Sheet coordinates | Positions on the drawing: mm for PDFs, pixels for images, origin lower-left, y up |
| View | Where the part sits on the sheet: origin, scale, rotation |
| Flat pattern / blank | The 2D profile that is cut |
| Silent error | A deviation above tolerance in an exported DXF that the system did not flag |
| Automation rate | Share of parts approved with no edit |
| Flag precision | Share of raised issues that were real problems |
| Gate set | 50 real drawings used to decide releases and which models may be used |
| Nester profile | Configuration describing what one nesting package expects from a DXF |

## 16. Referenced standards

| Standard | Used for |
| --- | --- |
| ISO/IEC/IEEE 42010:2022 | Architecture description concepts |
| arc42, C4 model | Document structure and diagrams |
| RFC 2119, RFC 8174 | Requirement keywords |
| Model Context Protocol specification | Reader tool interface (stdio, streamable HTTP) |
| OpenAI chat-completions API (de facto) | `eisen-agent` model interface |
| Autodesk DXF Reference (AutoCAD 2000, AC1015) | Output format |
| ISO 32000 | PDF input |
| ISO 128 series, ISO 129-1 | Technical drawing and dimensioning conventions |
| ISO 5456-2, ASME Y14.3 | First- and third-angle projection |
| ISO 2768-1 | General tolerances when none are stated |
| ASME Y14.5 | Dimensioning and tolerancing on US drawings |
| RFC 4180 | Job CSV |
| JSON Schema 2020-12 | MDF contract |
| Semantic Versioning 2.0.0 | Versioning |
| CycloneDX | Software bill of materials |
