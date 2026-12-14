# Eisen: system design (sheet metal drawing to flat pattern)

| Field | Value |
| --- | --- |
| Document ID | EISEN-SDD-001 |
| Version | 0.3 (draft) |
| Date | 2026-12-13 |
| Owner | @Tharun |
| Related | [Requirements specification](01-requirements-specification.md) (EISEN-SRS-001) · [Architecture and workflow](02-architecture-and-workflow.md) (EISEN-SAD-001) · [README](../README.md) (setup per model) |

**Changes in 0.3.** Version 0.2 designed a pipeline of trained models and a constraint solver. Version 0.3 describes what was built: a general LLM reads the drawing through Eisen's tools, and evidence checks take the solver's place for flat parts. Any model can read, hosted or local. Inch drawings, images, multi-page PDFs and batches are in scope. The trained models, unfolding and the review workstation stay in the design as later phases.

## Summary

The system reads a customer's sheet metal drawing, usually one that already shows a dimensioned flat pattern, and redraws that profile as a verified DXF (AutoCAD 2000 format) ready for nesting. When the drawing does not fully determine the part, it stops and asks a person.

The core principle is unchanged: **models read and deterministic geometry decides**. What changed is the model. Instead of small in-house models that label primitives, a general language model reads the whole drawing with Eisen's tools and writes the part description. It never gets the last word. Every value it writes cites its evidence, and the checks prove that evidence against the printed text and the drawn geometry. A DXF exists only when nothing blocks.

Because the reader sits behind an open protocol (MCP), the model is a choice, not a dependency:

- **Claude or another hosted model** through any MCP client: the strongest readers, but the drawing leaves the machine.
- **A local model** through LM Studio, or through `eisen-agent` with Ollama, llama.cpp or vLLM: the drawing stays on the machine.

The defensible assets are the same as in 0.2, and the LLM reader helps build them:

1. A corpus of real drawings paired with approved part descriptions. Each approved MDF reading links printed texts to features, which is labelled data.
2. Encoded shop knowledge: nester profiles now; bend tables, drafting conventions and tooling limits later.
3. A correction loop that turns every operator fix into training data (planned).

## Scope and requirements

Version 0.1 reads vector PDFs and raster images of flat parts, in millimetres or inches, one part per page, singly or in batches. It outputs one DXF per part, with layers mapped to the nesting software. Full requirements, with status, are in the [requirements specification](01-requirements-specification.md).

**Inputs**

1. Built: vector PDF from CAD (exact text and geometry; the checks are strongest here)
2. Built: raster images and scans (the model reads by eye; the checks compare with the ink)
3. Planned: customer DXF/DWG of the 2D drawing (v2)

**Outputs**

- DXF per part (AutoCAD 2000 DXF, AC1015, ASCII, mm or inch; R12 selectable). Closed outer contour on `CUT_OUTER`, cutouts on `CUT_INNER`, optional part id on `ETCH`. Bend layers come with unfolding.
- The MDF JSON part description, with evidence for every value
- A report for each part: every value with its source and arithmetic, every assumption, every item to review, and the DXF checks
- A job file (part, revision, material, thickness, units, quantity, DXF) for a batch
- No DWG output. AutoCAD opens the DXF natively, and a customer who needs DWG can save it from AutoCAD.

**Success metrics** (measured per model; targets to recalibrate after the first gate-set run)

| Metric | Target | Why it matters |
| --- | --- | --- |
| Silent errors: a wrong blank exported without a flag | 0 on the gate set | One scrapped batch costs more than the tool saves in a month |
| Automation rate: approved with no edit | 60% on drawings in scope | Sets the labour saved, and decides which models are good enough |
| Blank size versus approved DXF | within 0.1 mm | Nesting and fit-up tolerance |
| Hole position versus approved DXF | within 0.05 mm | Assembly fit |
| Operator review time | under 2 min per part | Must beat manual CAD by a wide margin |

**Not in v0.1:** bends and unfolding, 3D model output, assemblies and weldments, rolled and formed parts, nesting itself (handed to the existing nester), quoting, and approval records.

## Architecture overview

```mermaid
flowchart TB
    d["Drawing<br/>PDF / image"] --> t["Eisen tools<br/>open · text with ids · geometry · zoom"]
    t <--> m["Reading model<br/>(any: hosted or local)"]
    m --> r["MDF reading<br/>every value with evidence"]
    r --> c{"Checks<br/>text · arithmetic · drawn geometry ·<br/>plausibility · mass"}
    c -- "block" --> m
    c -- "nothing blocks" --> w["Write + verify DXF<br/>MDF JSON · report"]
    w --> p["Person approves"]
    p -- "correction" --> m
    p -- "approve" --> n(["Nester"])
```

The model loops between the tools and the checks until nothing blocks, asking the user for anything the drawing does not say. The export tool runs every check again, so no model can write a DXF that fails them.

## MDF: the shared data model

Every tool reads or writes one JSON record of the part, the MDF part description (called Part IR in 0.2). **Every number in it says where it came from.** That one rule makes review fast, makes errors traceable, and turns each approved part into training data. The field-level definition is in the [architecture document, §8.1](02-architecture-and-workflow.md#81-mdf-part-description); `eisen schema` prints the JSON Schema.

| Entity | Key fields |
| --- | --- |
| Part | units (mm or in), id, name, revision, material, thickness, quantity, general tolerance, printed mass |
| Outline | rectangle with corner radius, or a closed profile of lines and arcs |
| Cutout | circle, slot (centre-to-centre or overall length), rectangle with corner radius and angle, or a closed profile |
| Evidence | per value: source, text id or text, calculation, rule |
| Source | drawing file, page, and the view (origin, scale, rotation) that places the part on the sheet |

A value's **source** is one of four:

- **printed**: read from the drawing, citing the text id from `get_text` (or the text, where there is no text layer)
- **derived**: arithmetic on printed numbers, stored with the calculation (for example "120 − 15")
- **assumed**: not on the drawing, inferred by a stated rule (for example symmetry about a drawn centre line); always reviewed
- **scaled**: measured from the drawn geometry; needs a person's approval

Planned for 0.2 of the format: bends and faces for formed parts (the 0.2 design's face graph), and an approval block.

## Stage designs

### 1. Ingestion (`sheet.py`)

This stage reduces any input to primitives, served to the model through the tools.

- **Vector PDF:** pdfminer.six for paths and text, with line widths scaled by the transformation matrix; Bézier curves fitted to exact arcs; text items with stable ids (`p1:T12`); dash flags. pypdfium2 renders previews and crops.
- **Images:** loaded with Pillow; sheet coordinates are pixels. No vectors and no text layer: the model reads by eye.
- **Hints:** `units.py` suggests the unit (mm or inch) and scale from the sheet's text, and recognises the sheet format (A4, A3, …).
- **DXF (planned, v2):** ezdxf. DWG needs the ODA File Converter (see Licensing).

### 2. Reading (the model, guided by the workflow instructions)

The model performs what 0.2 assigned to the primitive classifier and dimension linker. The server's instructions tell it how:

1. Open the drawing; read the title block and notes (part id, revision, material, thickness, units, scale, mass) with `get_text` and `view_region`.
2. Find the flat view. List the drawn geometry with `get_geometry`; the thickest solid lines are the outline. Set the view's origin (the outline's lower-left corner on the sheet) and scale (sheet units per part unit: 1 at 1:1 in mm, 0.5 at 1:2, 25.4 for an inch part at 1:1, pixels per unit on images).
3. Write the part: outline and features, each value with evidence. For slots, decide whether the printed length is centre-to-centre or overall from where its extension lines end.
4. Leave material and thickness empty if the drawing does not print them, and export anyway; the report flags them. Never default them.
5. Check, look at the overlay, fix, export.

Reading quality depends on the model. Strong hosted models read complete drawings reliably. Small local models misread more often and need vision for images and scans. The checks catch wrong values in both cases; a missed feature is caught by `UNEXPLAINED_GEOMETRY` on vector PDFs and by callout counts.

**Connecting models** (`server.py`, `agent.py`):

| Client | Transport | Used for |
| --- | --- | --- |
| Any MCP client | stdio | Claude Code, Claude Desktop, Cursor, VS Code, Gemini CLI, Codex CLI, LM Studio (local models) |
| URL-based MCP client | streamable HTTP, `eisen-mcp --http` | Open WebUI and others; a shared server |
| `eisen-agent` | MCP in-process (or `--mcp-url`); OpenAI chat completions to the model | Ollama, LM Studio's server, llama.cpp, vLLM, OpenAI, OpenRouter, Gemini, and any compatible endpoint |

`eisen-agent` handles the differences between the chat-completions API and MCP:

- Tool schemas: MCP input schemas become function definitions as they are. The definitions take about 10,000 tokens, so small models need a context window of 32k tokens or more. `--inline-refs` replaces `$ref` with the definitions for servers that reject `$defs`, at about 1.7 times the size.
- Images: the chat-completions API allows only text in tool results, so the text goes in the tool result and the images follow in a user message.
- Context: only the newest images are kept (`--keep-images`, default 3); older ones are replaced by a note.
- Robustness: malformed arguments and tool errors go back to the model as messages; the loop stops after `--max-steps` turns.
- Models without vision: `--no-images` leaves images out and tells the model to work from text and geometry.
- Conversation: after the model answers, the user can reply (for example with a thickness), and the loop continues.

### 3. Checks (`validate.py`, `crosscheck.py`)

The checks replace the 0.2 constraint solver for flat parts. Instead of solving for the geometry, Eisen proves the model's geometry.

1. **Evidence.** Each cited text exists and contains the value (with Ø, R, ×, inch fractions and CAD codes normalised). A derived value equals its calculation, and its calculation uses printed numbers. Callout counts (`4×Ø6.6`) match the number of features citing them.
2. **Geometry.** The outline and cutouts are valid and closed; cutouts lie inside the part and do not overlap; ids are unique.
3. **Against the drawing, vector PDFs.** Each feature, placed with the view fitted to the drawn outline, lies within 0.05 mm of the drawn lines, or within two steps of the grid the PDF's coordinates are rounded to when that is coarser (plotter-style exports use 600 dpi: 0.042 mm on the sheet, 0.31 mm on the part at 1:7.4). Thick lines inside the part that no feature explains are reported. A mismatch blocks for features with any value that was not printed, since the drawing is their only evidence.
4. **Against the drawing, images.** Stroke centres are located to a fraction of a pixel and compared with each contour; the placement is fitted to the drawn outline, and a corrected view is suggested when the given one is off. On a 6.4 px/mm screenshot of the mounting plate, contours were within 0.024 mm, which catches a hole moved 0.3 mm or a diameter 0.2 mm wrong.
5. **Plausibility.** Webs thinner than the material, near-equal sizes (4 against 4.123), thread holes, printed mass against computed mass, missing part id or quantity.

Conflicting values are never averaged: the checks report which evidence disagrees, and the model or the user decides.

### 4. Unfold (planned, v1)

Unchanged from 0.2. It unfolds from a root face. Bend allowance is BA = θ·(R + K·T), with θ in radians, and the dimension convention is set per dimension: outside, inside, or mold line.

- **Bend data:** a shop table keyed by material, thickness, die opening and angle. Prefer measured bend-deduction values to a single K-factor. In air bending, the inner radius is set by the die opening, not by the drawing's radius callout.
- **Reliefs and corners:** relief type and size come from shop rules.
- **Verification:** every part is folded back geometrically and every printed dimension re-measured. A failure blocks export.

The in-house solver on SciPy (0.2) returns here, because unfolding needs it.

### 5. Manufacturability checks

Built: thin webs, overlapping cutouts, cutouts outside the part. Planned, as configurable table entries:

- hole or cutout too close to a bend
- flange shorter than the die allows
- hole diameter below thickness (when punching)
- missing bend relief
- part larger than the sheet or the brake bed

### 6. Output (`dxf.py`, `report.py`)

This stage writes an AutoCAD 2000 DXF (ASCII, mm or inch) that AutoCAD and the nesting software open without cleanup. The full format rules are in the [requirements specification](01-requirements-specification.md), FR-14.

- closed LWPOLYLINEs with bulges for arcs, and CIRCLEs; no splines, ellipses, hatches, dimensions or blocks
- outer contour counter-clockwise, inner contours clockwise (per profile)
- profiles: `default`, `r12`, `circles-as-polylines`
- read back with ezdxf and verified independently of the writer before success is reported

It also writes the MDF JSON, the report and an export record, and, for a batch, a job CSV that includes only exported parts and flags duplicates.

## Reader options and training data

**The model reads; it does not draw unchecked.** The 0.2 design ruled out models that generate geometry end to end, because they cannot prove their output. The LLM reader does generate the part description, but every value must be proven by its evidence before anything is written, which gives the same guarantee for flat parts.

| Reader | Strengths | Weaknesses | Status |
| --- | --- | --- | --- |
| Hosted frontier model (Claude and others) | Reads complex drawings, notes and conventions; strong vision | Drawing leaves the machine; cost per drawing | Built |
| Local vision model (Ollama, LM Studio, llama.cpp, vLLM) | Drawing stays local; no per-drawing cost | Smaller models misread more; a 6 GB GPU limits size (requirements §5) | Built (connector); quality to measure |
| In-house primitive classifier and dimension linker (0.2 design) | Small, fast, trained on the shop's drawings | Needs a labelled corpus | Planned (v3) |

**Training data, cheapest first** (for v3):

1. **Approved LLM readings.** Each one links printed texts to geometry through evidence, and the cross-check links features to drawn primitives: labels at no extra cost.
2. **Synthetic drawings.** `drawgen.py` already makes parts drawn with dimensions in varied styles; it extends to any notation.
3. **Review corrections.** Every operator fix becomes a labelled example (FR-18).

Report results on real drawings only, because a model can score well on synthetic data and still fail on customer drawings.

**Research protocol:** the LLM readers are the baseline. An in-house model is kept only if it beats them on the gate set. Compare readers on silent errors, automation rate and flags per part, with and without the drawing cross-check.

## Review workstation and data flywheel

No DXF reaches nesting without a person approving it.

**Today:** the report (`….report.md`) lists every value with its source, colour-coded in words (printed, derived, assumed, scaled), the items to review and the DXF checks. The overlay image shows the reading over the drawing. The operator approves by passing the DXF to the nester, or tells the model what to fix.

**Planned (0.2 design, still the target):**

- **Layout:** the original drawing with the rebuilt profile overlaid; each dimension coloured by source.
- **Fixes:** click a flagged item, type the correct value, and the checks re-run straight away.
- **Approval:** releases the DXF and the job line, and records who approved what and when, with the model that read it.
- **Flywheel:** each correction is stored as the drawing region, the value before, the value after, and the reason. Corrections become training data and candidate rules.

Track corrections per customer and per model. Drafting habits cluster by customer, so one rule often fixes a whole customer's drawings; model weaknesses cluster too.

## Licensing

Eisen is open source under the [Apache License 2.0](../LICENSE). Everything it ships with is permissive too, so anyone, Eisen's own authors included, may build a closed product on it. The model is chosen per installation and is not part of the product.

| Component | Role | Licence | Use in a closed product |
| --- | --- | --- | --- |
| MCP Python SDK | Tool server and client | MIT | Safe |
| httpx2 | Model API calls in `eisen-agent` | BSD-3 | Safe |
| ezdxf | DXF read and write | MIT | Safe |
| Shapely (GEOS) | 2D geometry | BSD (GEOS is LGPL, dynamically linked) | Safe |
| NumPy | Numerics | BSD | Safe |
| pdfminer.six | PDF vectors and text | MIT | Safe |
| pypdfium2 | PDF rendering | Apache-2.0 / BSD | Safe |
| Pillow | Images | MIT-CMU | Safe |
| pydantic | Schema | MIT | Safe |
| Hosted model APIs | Reader | Provider's terms | Not shipped. Check the provider's terms on customer data and retention. |
| Local model weights | Reader | Varies by model (Apache-2.0, Llama, Gemma, Qwen and other licences) | Not shipped; the user downloads them. Check each model's licence for commercial use. |
| Ollama, llama.cpp, vLLM | Local model servers | MIT, MIT, Apache-2.0 | Not shipped; separate programs |
| LM Studio | Local model app and MCP client | Proprietary, own terms | Not shipped; check its terms for business use |
| PyTorch, PyTorch Geometric | v3 training | BSD / MIT | Safe. Trained weights are yours. |
| [PyMuPDF](https://artifex.com/licensing) | PDF | AGPL-3.0 or commercial | Avoid, or buy the Artifex licence |
| SolveSpace, LibreDWG | Solver, DWG | GPL-3.0 | Avoid |
| [ODA File Converter](https://www.opendesign.com/files/2025-09/ODA%20Community%20User%20Agreement%2009-2025.pdf) | DWG conversion (v2) | ODA community terms | Internal use only |

**Two rules keep the product clean:**

1. Run a licence scanner (for example pip-licenses) in CI and fail the build on any GPL or AGPL dependency.
2. Keep a software bill of materials for each release.

**Customer drawings are the customer's IP.** Sending them to a hosted model and training on them each need written permission from the source company. Have a lawyer review this and the table above before launch; this section is not legal advice.

## Evaluation

Nothing ships without a measured result on drawings the system has never seen, now **per model**: the gate set decides which models a shop may use.

**Test set:** about 300 real drawings with their production-approved DXFs:

- 200 for development
- 50 for gating. Zero silent errors on 50 drawings only bounds the true rate below about 6% (95% confidence), so also count per part and per dimension, and grow this set over time.
- 50 kept unseen, checked once per quarter

Spread them across customers, materials, units (mm and inch), input kind (vector PDF, scan) and complexity.

**Metrics, compared against the approved DXF:**

- Outer contour: maximum deviation (Hausdorff distance), within 0.05 mm
- Holes: every hole matched by position and diameter. Missing or extra holes count as failures.
- Silent errors: a mismatch above tolerance that the system did not flag. This is the release-blocking metric.
- Flag precision: the share of flags that were real problems. Below about 50%, operators stop reading flags.
- Per model: automation rate, tool calls and time per drawing, and how often the model gave up or looped

**Today:** 97 automated tests on generated drawings and one screenshot, including the MCP protocol over stdio and HTTP and `eisen-agent` against a scripted model. No real drawings and no real local model have been evaluated yet.

## Security, deployment and tech stack

Customer drawings are confidential. Where they go depends on the model the installation chooses; the [architecture document, §9](02-architecture-and-workflow.md#9-deployment-view), lists the setups. With a local model, nothing leaves the machine.

| Layer | Choice |
| --- | --- |
| Language | Python 3.12, in a uv environment |
| Reader interface | MCP (stdio, streamable HTTP); OpenAI-compatible chat completions through `eisen-agent` |
| Storage | Files: drawings in, `eisen_out/` out. No database in v0.1. |
| Geometry | NumPy, Shapely, ezdxf |
| Models | Chosen per installation. Local: Ollama, LM Studio, llama.cpp or vLLM. Hosted: any MCP client's model, or any OpenAI-compatible API. |
| Compute | Eisen's tools run on CPU. A local model wants a GPU; the 6 GB laptop runs small models (requirements §5), and a larger GPU on the network can serve the whole shop. |
| Packaging | Python package with three commands (`eisen`, `eisen-mcp`, `eisen-agent`). Installer for non-developers: open (requirements §8). |

**What needs protecting is the drawings, not the code.** The code is open source. Customer drawings sent to a hosted Eisen server stay in that server's workspace folders until they expire (see Hosting in the README).

## Risks and mitigations

The risk that ends projects like this is not technical. It is a tool that is right 95% of the time with no way to tell which 5% is wrong, so operators stop trusting it.

| Risk | Likelihood | Impact | Mitigation |
| --- | --- | --- | --- |
| Wrong blank exported without a flag | Medium | Very high: scrapped material, late orders | Evidence checks, cross-check against drawn geometry, export refuses on block, mandatory human approval |
| The model misreads or invents values | High (small models), medium (large) | High | Every value proven against text and drawing; `assumed` and `scaled` always reviewed |
| The model misses a feature | Medium | High | `UNEXPLAINED_GEOMETRY` on vector PDFs; callout counts; overlay; no coverage check on images yet (C-15) |
| Local models too weak for the shop's drawings | Medium | Medium: lower automation rate, not silent errors | Measure each model on the gate set; a larger GPU server on the network; hosted model where allowed |
| Confidential drawings sent to a hosted provider | Medium | High | Local setups; README states the data flow per setup; customer permission (C-9) |
| Model or API changes alter behaviour | Medium | Medium | Checks do not depend on the model; re-run the gate set when changing models |
| HTTP server exposed without authentication | Low if documented | High | Localhost by default; authentication before shared use |
| Drawing variety exceeds what the reader and checks cover | High | High | Narrow scope per phase, track per customer, let the corpus set priorities |
| Inaccurate bend data on unfolded parts (v1) | High on the unfold route | High | Test bends per material, thickness and die; bend-deduction tables |
| No rights to train on or send source drawings | Medium | High | Written permission or a data agreement per source |
| Licence contamination | Low if managed | High | Licence scanner in CI, software bill of materials |

## Roadmap

| Phase | Delivers | Gate |
| --- | --- | --- |
| P0 (done) | Tools, checks, DXF writer, MDF; MCP server (stdio, HTTP); `eisen-agent`; mm and inch; images; batches | Tests pass on generated drawings |
| P1 | Gate set of real drawings; evaluate one hosted and one local model; nester import test | 0 silent errors on the gate set for each model allowed in production |
| P2 | Approval records and corrections (FR-17, FR-18); installer | Operators review in under 2 min per part |
| P3 | DXF input; unfold path and bend layers | Re-fold check passes on formed gate-set parts |
| P4 | In-house trained reader from the corpus | Beats the LLM readers on the gate set |

P1 matters most: until real drawings are measured, no model's automation rate or silent-error rate is known.

## Open decisions

- [ ] **Production model:** hosted, local, or local by default with hosted allowed for cleared customers? This sets the hardware to buy and the data agreements to sign.
- [ ] **Installation form:** desktop program for one user, or a shared server for a shop?
- [ ] **Research goal:** a publishable result, a working internal tool, or a path to a product?
- [ ] **Data access:** how many real flat drawings with approved DXFs, from how many companies?
- [ ] **Input mix:** share of vector PDF, DXF/DWG and scans; share with a flat view. Measure on the last 3 months of orders.
- [ ] **Nesting software:** which package and version, and which layer names and contour rules it expects
- [x] **Reader interface:** MCP, plus an OpenAI-compatible connector for models without an MCP client
- [x] **Units:** mm and inch, each kept end to end
- [x] **Output format:** AutoCAD 2000 DXF only, no DWG output

## Sources

- [Model Context Protocol specification](https://modelcontextprotocol.io/specification)
- [ODA community user agreement (File Converter terms)](https://www.opendesign.com/files/2025-09/ODA%20Community%20User%20Agreement%2009-2025.pdf)
- [Artifex licensing (PyMuPDF / MuPDF)](https://artifex.com/licensing)
- [Qwen3-VL-4B-Instruct model card](https://huggingface.co/Qwen/Qwen3-VL-4B-Instruct)
