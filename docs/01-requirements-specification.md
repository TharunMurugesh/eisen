# Eisen: software requirements specification

| Field | Value |
| --- | --- |
| Document ID | EISEN-SRS-001 |
| Version | 0.2 (draft) |
| Date | 2026-12-13 |
| Owner | @Tharun |
| Related | [Architecture and workflow](02-architecture-and-workflow.md) (EISEN-SAD-001) · [System design](03-system-design.md) (EISEN-SDD-001) · [README](../README.md) (setup) |

This document holds the requirements, the output format specification, the device assessment and the constraints.

**Changes in 0.2.** Version 0.1 planned trained graph models as the reader and a server stack. What was built first is different. A general LLM reads the drawing through Eisen's tools (MCP), and deterministic code checks every value before a DXF is written. The model can be Claude, another hosted model, or a local model. Inch drawings, raster images, multi-page PDFs and batches are now in scope. The part description is the MDF JSON format (called Part IR in 0.1). Each requirement now carries a status: **Built**, **Partly** or **Planned**.

## Summary

Eisen reads a customer's sheet metal drawing and outputs one verified flat-pattern **DXF per part, in AutoCAD 2000 DXF format (AC1015, ASCII, millimetres or inches)**. Every AutoCAD and AutoCAD LT release since 2000 opens this format, and so do practically all nesting and CAM packages. Eisen does not write DWG.

An LLM does the reading, and Eisen does not trust it. Every value in the part description cites its evidence: a printed text, a calculation from printed numbers, a stated assumption or a measurement. The checks compare the reading with the printed text and with the drawn geometry. Export is refused while anything blocks, and a person approves every part before it is cut.

Eisen is independent of the model. Any MCP client can use its tools, and `eisen-agent` connects any OpenAI-compatible endpoint, including local servers such as Ollama. A local model keeps drawings on the user's machine (NFR-9).

Requirements are numbered (FR = functional, NFR = non-functional, C = constraint) so that tests and issues can cite them.

## 1. Scope

| Release | Input | Reader | Output | Status |
| --- | --- | --- | --- | --- |
| v0.1 | Vector PDF (one part per page, several pages per file), raster images and scans; mm and inch; batches of files | Any tool-calling LLM through MCP, hosted or local | DXF + MDF JSON + report per part; job CSV per batch | **Built** |
| v0.2 | Same | Same | Review and approval records (FR-17, FR-18) | Planned |
| v1 | Formed views (unfold path, bend lines) | Same | Same, plus bend layers | Planned |
| v2 | Customer 2D DXF; DWG converted to DXF internally first | Same | Same | Planned |
| v3 | Same | In-house trained models behind the same tools, as an option to a general LLM | Same | Planned, research |

**Out of scope for all releases listed here:** DWG output, 3D models, assemblies and weldments, rolled parts (cones, roll forming), hems, louvers and other formed features, nesting and quoting.

## 2. Functional requirements

### Input

| ID | Requirement | Status |
| --- | --- | --- |
| FR-1 | Accept vector PDF and raster images (PNG, JPEG, TIFF, BMP, WebP). DXF input in v2. | Built (PDF, images) |
| FR-2 | Treat each page of a PDF as one part. List the drawings in a folder for batch work. Report a page with no vector content as an image (no text layer, no geometry), not as an error. | Built |
| FR-3 | Extract every line, arc, circle and text item with its position, line weight and dash pattern. Fit Bézier curves to exact arcs where they are arcs. | Built |
| FR-4 | The reader reads the title block: part id, revision, material, thickness, units, scale, mass. A missing thickness or material is never defaulted: the part exports without it and the report flags it for review. Quantity normally comes from the order. | Built |

### Reading and checking

In 0.1 these requirements described trained models and a constraint solver. In 0.2 the reading model performs FR-5 to FR-7, and the checks in FR-8 to FR-10 decide whether its reading is acceptable.

| ID | Requirement | Status |
| --- | --- | --- |
| FR-5 | Find the flat view on the sheet and place it: origin, scale (sheet units per part unit) and rotation. | Built (by the reader) |
| FR-6 | Separate the part outline and cutouts from dimension, extension and centre lines, borders and the title block. | Built (by the reader) |
| FR-7 | Parse Ø, R, n×, ±, angle, thread (M6) and fractional inch notation in printed dimensions, including the CAD codes `%%c`, `%%d` and `%%p`. THRU, EQ SP and TYP are left to the reader. | Built |
| FR-8 | Every printed value must match the text it cites, and every derived value must equal its calculation. A mismatch blocks export (`PRINTED_MISMATCH`, `DERIVED_MISMATCH`). Conflicting values are never averaged. | Built |
| FR-9 | Record the source of every value: printed (with a text id or the text), derived (with its arithmetic), assumed (with its rule; always reviewed) or scaled (measured; needs a person's approval). | Built |
| FR-10 | Cross-check the reading against the drawn geometry: within 0.05 mm of the drawn lines on vector PDFs (or the sheet's own precision when that is coarser), and against the stroke centres on images. Report thick lines inside the part that no feature explains. A mismatch blocks export for a feature with any value that was not printed. | Built |
| FR-11 | Unfold path: compute BA = θ × (R + K × T), with θ in radians, from a shop bend table keyed by material, thickness, die opening and angle. Re-fold the result and re-measure every printed dimension. | Planned (v1) |
| FR-12 | When both a flat view and formed views exist, compare them and flag any mismatch. Never pick one silently. | Planned (v1) |
| FR-13 | Run manufacturability and plausibility checks. Built: cutouts outside the part or overlapping, webs thinner than the material, near-equal sizes, thread holes, callout counts, printed mass against computed mass. Planned: hole near bend, short flange, missing relief, part larger than sheet or brake, from a configuration table. | Partly |

### Output and review

| ID | Requirement | Status |
| --- | --- | --- |
| FR-14 | Write one DXF per part as specified in section 3, and verify it by reading it back. | Built |
| FR-15 | Write a job file (CSV, UTF-8) with part id, revision, material, thickness, units, quantity, DXF file, source and open issues. Include only parts that were exported and passed the checks, and flag a part listed twice. | Built |
| FR-16 | Write a report per part listing each value with its source and arithmetic, each assumption, each item to review and the DXF checks. | Built |
| FR-17 | Release nothing without a named person's approval. Record who approved, what and when. | Partly: the report says approval is needed; no approval record yet |
| FR-18 | Store every operator correction as drawing region, value before, value after and reason, for use as training data. | Planned |

### Units, batches and models

| ID | Requirement | Status |
| --- | --- | --- |
| FR-19 | Support inch drawings fully, not by conversion: the part, the DXF (`$INSUNITS = 1`) and the file name stay in inches. Parse fractional inch notation such as `1 1/2"`. | Built |
| FR-20 | Process several drawings in one batch: a folder of files, a multi-page PDF, or both. Group the job file by material and thickness for nesting. | Built |
| FR-21 | Offer the reading tools to any model. Serve them over MCP on stdio and on streamable HTTP, and connect any OpenAI-compatible chat-completions endpoint through `eisen-agent`. The checks and the output must not depend on which model read the drawing. | Built |
| FR-22 | Work with models that have no vision: the text layer and the vector geometry are available as text, and the agent can leave images out. | Built |
| FR-23 | Install as software: a Python package with the commands `eisen` (command line), `eisen-mcp` (server) and `eisen-agent` (model connector). The same functions work from the command line without a model. | Built (package); desktop installer open (§8) |

## 3. Output format: DXF specification

DXF is AutoCAD's own published interchange format, so AutoCAD opens it natively, with no converter and no DWG licence. AutoCAD 2000 DXF is the default because it is the oldest version that has every entity a flat pattern needs, and nester import filters are widely tested against it. Later versions add nothing a 2D flat pattern uses.

| ID | Rule | Value |
| --- | --- | --- |
| FR-14.1 | Version | AutoCAD 2000 DXF (AC1015). R12 (AC1009) is selectable per nester profile; R2010 (AC1024) is recognised by the verifier. |
| FR-14.2 | Encoding | ASCII DXF, not binary. Text limited to ASCII. |
| FR-14.3 | Units | The part's own unit. mm: `$INSUNITS = 4`, `$MEASUREMENT = 1`. Inch: `$INSUNITS = 1`, `$MEASUREMENT = 0`. Geometry at 1:1 in model space, Z = 0. R12 has no unit field, so the unit is set in the nester. |
| FR-14.4 | Entities written | LWPOLYLINE with bulges for arcs (POLYLINE in R12), CIRCLE, and TEXT on the etch layer when enabled. Profile `circles-as-polylines` writes circles as polylines for nesters that refuse circles. |
| FR-14.5 | Forbidden entities | SPLINE, ELLIPSE, HATCH, DIMENSION, MTEXT, block inserts, proxy objects, paper-space content. Curves are true arcs, never short line segments. |
| FR-14.6 | Contours | Every cut contour is a closed polyline or a circle. Outer contour counter-clockwise, inner contours clockwise; the direction is set per nester profile. |
| FR-14.7 | Layers | `CUT_OUTER`, `CUT_INNER`, `ETCH` (part id, optional). Each nester profile maps these to its own names and ACI colours. Layer 0 stays empty. `BEND_UP` and `BEND_DOWN` come with the unfold path (v1). |
| FR-14.8 | Filename | `<part-id>_<material>_<thickness><unit>.dxf`, for example `BRK-120-70-5_S235JR_5mm.dxf`, ASCII characters only. A page of a multi-page PDF without a part id gets `_p<page>`. |
| FR-14.9 | Verification | After writing, the file is read back with ezdxf and checked independently of the writer: version, units, extents, one closed outer contour, closed inner contours, direction, areas, allowed entities and layers. Each new nester profile is checked once by opening a sample in AutoCAD (or the free DWG TrueView) and in the nester. |

**DWG handling.** DWG *input* (v2) is converted to DXF with the ODA File Converter, for internal use only, since its terms forbid shipping it inside a commercial application. DWG *output* is out of scope. A customer who needs DWG gets one by opening the DXF in AutoCAD and saving it.

## 4. Non-functional requirements

| ID | Requirement | Target |
| --- | --- | --- |
| NFR-1 | Silent errors (wrong blank exported without a flag) | 0 on the gate set; see C-11 for what that proves |
| NFR-2 | Automation rate (approved with no edit) | 60% on in-scope drawings; measure per model |
| NFR-3 | Outer contour deviation from the approved DXF (Hausdorff) | 0.05 mm or less |
| NFR-4 | Overall blank size | within 0.1 mm |
| NFR-5 | Hole position | within 0.05 mm |
| NFR-6 | Processing time per drawing | Eisen's own tools: a few seconds per call on the laptop. End to end: under 5 min per drawing with the chosen model (not yet measured). |
| NFR-7 | Operator review time | under 2 min per part |
| NFR-8 | Flag precision (share of flags that are real problems) | 50% or more |
| NFR-9 | Data locality | Configurable per installation. With a local model, drawings never leave the user's machines. A hosted model receives the drawing's text and images; use one only for drawings the customer allows to be shared, and record which model read each part. |
| NFR-10 | Licences | No GPL or AGPL dependency; a licence scanner fails the build |
| NFR-11 | Model independence | Changing the model needs configuration only, no code change. The same checks gate every model's reading. |
| NFR-12 | Platforms | Linux, macOS and Windows (including WSL2), Python 3.12, installed with uv |

## 5. Device assessment

Measured on this machine on Dec 11, 2026. The laptop serves two roles: running a local reading model (now), and training in-house models (v3).

| Resource | Measured | Verdict |
| --- | --- | --- |
| Machine | Acer Predator PHN16-71 laptop, Windows host with WSL2, Ubuntu 26.04.1 | Workable |
| CPU | Intel Core i7-13700HX, 16 cores / 24 threads | Good for the synthetic drawing generator and data preparation |
| GPU | NVIDIA GeForce RTX 4050 Laptop, 6 GB VRAM, compute capability 8.9 (Ada), bf16 supported, 99 W power cap | Enough for small local models and the graph models; too small for 7B training |
| RAM visible to WSL2 | 7.6 GiB, with 2 GiB swap (host has 15.7 GiB) | **The tightest limit.** Raise it before running large local models or training (below). |
| Disk | 922 GB free on the WSL ext4 volume | Ample |
| CUDA | Driver supports CUDA 13.5; toolkit 13.3 installed | Fine. PyTorch wheels and Ollama bundle their own CUDA runtime. |
| Python | System Python 3.14.4; uv installed | Eisen uses a Python 3.12 environment made with uv. |

### Local reading models on 6 GB VRAM

The model needs tool calling and, to read drawings well, vision. Figures are estimates for 4-bit weights, to be confirmed by running them.

| Model size (4-bit) | Fits in 6 GB? | Notes |
| --- | --- | --- |
| 3–4 B vision models | Yes | Fast, but expect more misreadings. The checks catch values that disagree with the text or the drawing; missing features show up only as unexplained geometry or callout counts. |
| 7–8 B vision models | Barely | Weights take about 5–6 GB plus the image tokens; the runtime moves some layers to the CPU, which is slower. |
| Larger | No | Use a hosted model, or a machine with a larger GPU on the local network (`eisen-agent --base-url`). |

Images take a large part of a small model's context. `eisen-agent` keeps only the newest images (`--keep-images`, default 3).

### What fits for training (v3)

| Model | Size | Fits? | Notes |
| --- | --- | --- | --- |
| Primitive classifier (graph network, PyTorch Geometric) | about 1–5 M parameters | Yes, easily | bf16 mixed precision; batch by subgraph if a drawing exceeds about 20,000 primitives |
| Dimension linker (pairwise scorer) | under 5 M parameters | Yes, easily | Shares the classifier's graph encoder |
| [Qwen3-VL-4B-Instruct](https://huggingface.co/Qwen/Qwen3-VL-4B-Instruct) (Apache-2.0) with 4-bit QLoRA | 4 B | Marginal | Batch size 1, gradient checkpointing, crops of 768 px or less. Run a pilot before committing. |
| Qwen2.5-VL-7B, LoRA or QLoRA | 7 B | **No** | The 4-bit weights alone take about 5 GB. Rent a 24 GB or larger cloud GPU, or drop it. |

### Set the machine up

1. Raise the WSL2 limits in `C:\Users\<you>\.wslconfig`, then run `wsl --shutdown`:

   ```ini
   [wsl2]
   memory=12GB
   swap=16GB
   processors=20
   ```

   Loading a 4B model for 4-bit quantisation briefly needs about 8 GB of RAM, which crashes under the current 7.6 GiB limit.
2. Keep datasets, checkpoints and model files on the WSL ext4 volume (`/home/...`), never under `/mnt/c`, which is many times slower for small files.
3. Create the environment with `uv sync` (Python 3.12). For training, add a PyTorch CUDA build and PyTorch Geometric, and confirm that `torch.cuda.is_available()` returns True.
4. Train on mains power, in the laptop's performance mode, on a cooling stand. Write a checkpoint at least every 15 minutes, because long laptop runs throttle and can be interrupted.
5. Set DataLoader workers to 4–6, not 24: each worker copies the dataset into the limited RAM.

## 6. Constraints and limitations

| ID | Constraint | Consequence |
| --- | --- | --- |
| C-1 | 6 GB VRAM | Local reading models are small (§5). No model above 4B parameters is trained locally. |
| C-2 | 7.6 GiB RAM in WSL2 (12 GB after the change above) | Stream training data from disk in shards; never load the corpus into memory. |
| C-3 | A single laptop GPU | Training runs and sweeps run one after another. |
| C-4 | Laptop thermals and power | Throughput falls on long runs; checkpointing is mandatory. |
| C-5 | Output is DXF only | Any request for DWG output is met through AutoCAD itself, not by Eisen. |
| C-6 | AutoCAD 2000 DXF entity set | No splines or ellipses; curves are arcs (FR-14.5). |
| C-7 | Flat parts only in v0.1 | Bends, flanges and unfolding wait for v1. |
| C-8 | Training data (v3) | Under about 300 real drawings with approved DXFs makes synthetic data the main source. Results are reported on real drawings only. |
| C-9 | Customer drawings are the customer's IP | Sending them to a hosted model, and training on them, each need the customer's permission. |
| C-10 | Licences | MIT, BSD and Apache-2.0 only in the product. No PyMuPDF (AGPL), SolveSpace or LibreDWG (GPL). The ODA File Converter stays internal. Local model weights carry their own licences: check each one. |
| C-11 | Gate set of 50 drawings | Zero silent errors on 50 drawings only shows, with 95% confidence, that the true rate is below about 6% (3 ÷ 50). Count silent errors per part and per dimension as well, and grow the gate set over time. |
| C-12 | Unfold path accuracy | It is only as good as the shop's measured bend table. Without one, every unfolded part is flagged as assumed. |
| C-13 | The reading model is not deterministic | Two runs on the same drawing can differ. The checks, not the model, decide what is exported, and every result is recorded with its evidence. Temperature 0 is the default in `eisen-agent`. |
| C-14 | No OCR | On images and scans the model reads the printed values by eye; they can't be confirmed against a text layer (`TEXT_NOT_VERIFIABLE`), so a person confirms them. |
| C-15 | No coverage check on images | A hole drawn on an image but missing from the reading shows up only through a callout count or the overlay. |

## 7. Acceptance criteria for v0.1

- [x] Every built FR has at least one automated test (97 tests, including the MCP protocol over stdio and HTTP, and `eisen-agent` against a scripted model).
- [ ] The DXF from 20 sample parts opens without warnings in AutoCAD (or DWG TrueView) and imports into the target nester with no manual cleanup.
- [ ] The gate set passes NFR-1 to NFR-5, measured for each model that will be used in production.
- [ ] At least one local model and one hosted model read the sample drawings end to end.
- [ ] The licence scanner passes and a software bill of materials is produced.

## 8. Open questions

- [ ] Which model or models will read drawings in production: a hosted model, a local model, or local by default with hosted allowed for cleared customers?
- [ ] Is "installable software" a desktop program for one user, or a server install for a shop? The package works for both; the installer differs.
- [ ] Which nesting package and version will import the DXFs? This sets the layer names, colours, contour direction and whether R2000 or R12 is needed.
- [ ] Is AutoCAD, AutoCAD LT or only DWG TrueView available for the format check in FR-14.9?
- [ ] How many real drawings with approved DXFs are available, and from how many companies?
- [ ] Is a rented cloud GPU acceptable for training in v3, or must all training stay on this laptop?

## Sources

- [Qwen3-VL-4B-Instruct model card (Apache-2.0)](https://huggingface.co/Qwen/Qwen3-VL-4B-Instruct)
- [ODA community user agreement (File Converter terms)](https://www.opendesign.com/files/2025-09/ODA%20Community%20User%20Agreement%2009-2025.pdf)
- [Model Context Protocol specification](https://modelcontextprotocol.io/specification)
- Hardware figures: `lscpu`, `free`, `df` and `nvidia-smi` on this machine, Dec 11, 2026
