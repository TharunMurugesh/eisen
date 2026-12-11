# Eisen: software requirements specification

| Field | Value |
| --- | --- |
| Document ID | EISEN-SRS-001 |
| Version | 0.1 (draft) |
| Date | 2026-12-11 |
| Owner | @Tharun |
| Related | [Architecture and workflow](02-architecture-and-workflow.md) (EISEN-SAD-001) · [System design](03-system-design.md) (EISEN-SDD-001) |

This document holds the requirements, the output format specification, the training device assessment and the constraints.

## Summary

Eisen reads a customer's sheet metal drawing and outputs one verified flat-pattern **DXF per part, in AutoCAD 2000 DXF format (AC1015, ASCII, millimetres)**. Every AutoCAD and AutoCAD LT release since 2000 opens this format, and so do practically all nesting and CAM packages. Eisen does not write DWG.

All model training runs on one laptop: an RTX 4050 Laptop GPU with 6 GB of VRAM and 7.6 GB of RAM available to WSL2. The two graph models fit easily. A 7B vision model does not fit, so the design now uses no vision model in v1 and caps it at 4B parameters, trained with QLoRA, from v3.

Requirements are numbered (FR = functional, NFR = non-functional, C = constraint) so that tests and issues can cite them.

## 1. Scope

| Release | Input | Output | Status |
| --- | --- | --- | --- |
| v1 | Vector PDF exported from CAD, with a dimensioned flat view; one part per sheet; mm | DXF + job file + report | In scope |
| v1 (unfold path) | Vector PDF with formed views only | Same | Secondary |
| v2 | Customer 2D DXF; DWG converted to DXF internally first | Same | Planned |
| v3 | Scans and phone photos | Same | Planned, highest risk |

**Out of scope for all releases listed here:** DWG output, 3D models, assemblies and weldments, rolled parts (cones, roll forming), hems, louvers and other formed features, nesting, quoting, and inch drawings (accepted only if converted with a flag).

## 2. Functional requirements

### Input

| ID | Requirement |
| --- | --- |
| FR-1 | Accept vector PDF (v1), DXF (v2) and raster images at 300 dpi or more (v3). |
| FR-2 | Reject with a clear reason any input that has no vector content when only vector input is enabled, or that has more than one part per sheet. |
| FR-3 | Extract every line, arc, circle and text item with its position, line weight and dash pattern. |
| FR-4 | Read the title block: material, thickness, quantity, units, scale and projection symbol. A missing thickness or material is a blocking issue, never a default. |

### Interpretation and solving

| ID | Requirement |
| --- | --- |
| FR-5 | Classify each drawing as flat only, flat plus formed, or formed only. |
| FR-6 | Label each primitive (outline, hole, bend line, dimension line, extension line, centre line, border, title block, note). |
| FR-7 | Link each dimension to the entities it measures, and parse Ø, R, nX, THRU, EQ SP, TYP and ± notation. |
| FR-8 | Solve the flat profile so that every printed dimension is reproduced within 0.01 mm. If it is not, stop with a blocking issue that names the conflicting dimensions. Never average conflicting values. |
| FR-9 | Record the source of every dimension: printed, derived (with its arithmetic), assumed (always flagged) or scaled (cross-check only). |
| FR-10 | Cross-check every parsed dimension against the drawn geometry, and flag any disagreement above 0.05 mm. |
| FR-11 | Unfold path: compute BA = θ × (R + K × T), with θ in radians, from a shop bend table keyed by material, thickness, die opening and angle. Re-fold the result and re-measure every printed dimension. |
| FR-12 | When both a flat view and formed views exist, compare them and flag any mismatch. Never pick one silently. |
| FR-13 | Run the manufacturability rules (hole near bend, short flange, hole smaller than thickness, missing relief, part larger than sheet or brake) from a configuration table. |

### Output and review

| ID | Requirement |
| --- | --- |
| FR-14 | Write one DXF per part as specified in section 3. |
| FR-15 | Write a job file (CSV, UTF-8) with part ID, material, thickness, quantity and DXF filename. |
| FR-16 | Write a report per part listing each dimension with its source and arithmetic, each assumption, and each warning. |
| FR-17 | Release nothing without a named person's approval. Record who approved, what and when. |
| FR-18 | Store every operator correction as drawing region, value before, value after and reason, for use as training data. |

## 3. Output format: DXF specification

DXF is AutoCAD's own published interchange format, so AutoCAD opens it natively, with no converter and no DWG licence. AutoCAD 2000 DXF is the default because it is the oldest version that has every entity a flat pattern needs, and nester import filters are widely tested against it. Later versions add nothing a 2D flat pattern uses.

| ID | Rule | Value |
| --- | --- | --- |
| FR-14.1 | Version | AutoCAD 2000 DXF (AC1015). R2010 (AC1024) and R12 (AC1009) are selectable per nester profile. |
| FR-14.2 | Encoding | ASCII DXF, not binary. Text limited to ASCII: write Ø as `%%c`, ° as `%%d` and ± as `%%p`. |
| FR-14.3 | Units | `$INSUNITS = 4` (mm), `$MEASUREMENT = 1` (metric). Geometry at 1:1 in model space, Z = 0. |
| FR-14.4 | Allowed entities | LINE, ARC, CIRCLE, LWPOLYLINE (with bulges for arcs), TEXT. Nothing else on cut layers. |
| FR-14.5 | Forbidden entities | SPLINE, ELLIPSE, HATCH, DIMENSION, MTEXT, block inserts, proxy objects, paper-space content. Curves are written as true arcs (biarc fit within 0.01 mm), never as short line segments. |
| FR-14.6 | Contours | Every cut contour is closed with gaps under 0.001 mm. No duplicate or overlapping entities. Outer contour counter-clockwise, inner contours clockwise; the direction is configurable per nester. |
| FR-14.7 | Layers | `CUT_OUTER`, `CUT_INNER`, `BEND_UP`, `BEND_DOWN`, `ETCH` (part ID). Each nester profile maps these to its own names and ACI colours. Layer 0 stays empty. |
| FR-14.8 | Filename | `<part-id>_<material>_<thickness>mm.dxf`, ASCII characters only |
| FR-14.9 | Validation before release | The file re-opens in ezdxf with a clean `audit()`. Re-measured geometry matches the Part IR within 0.001 mm. Each new nester profile is checked once by opening a sample in AutoCAD (or the free DWG TrueView) and in the nester. |

**DWG handling.** DWG *input* (v2) is converted to DXF with the ODA File Converter, for internal use only, since its terms forbid shipping it inside a commercial application. DWG *output* is out of scope. A customer who needs DWG gets one by opening the DXF in AutoCAD and saving it.

## 4. Non-functional requirements

| ID | Requirement | Target |
| --- | --- | --- |
| NFR-1 | Silent errors (wrong blank released without a flag) | 0 on the gate set; see C-11 for what that proves |
| NFR-2 | Automation rate (approved with no edit) | 60% in v1, 80% in v2, on in-scope drawings |
| NFR-3 | Outer contour deviation from the approved DXF (Hausdorff) | 0.05 mm or less |
| NFR-4 | Overall blank size | within 0.1 mm |
| NFR-5 | Hole position | within 0.05 mm |
| NFR-6 | Processing time per drawing on the training laptop | under 60 s |
| NFR-7 | Operator review time | under 2 min per part |
| NFR-8 | Flag precision (share of flags that are real problems) | 50% or more |
| NFR-9 | Data locality | Drawings never leave the user's machines; no external AI service at runtime |
| NFR-10 | Licences | No GPL or AGPL dependency; a licence scanner fails the build |

## 5. Training device assessment

Measured on this machine on Dec 11, 2026.

| Resource | Measured | Verdict |
| --- | --- | --- |
| Machine | Acer Predator PHN16-71 laptop, Windows host with WSL2, Ubuntu 26.04.1 | Workable |
| CPU | Intel Core i7-13700HX, 16 cores / 24 threads | Good for the synthetic drawing generator and data preparation |
| GPU | NVIDIA GeForce RTX 4050 Laptop, 6 GB VRAM, compute capability 8.9 (Ada), bf16 supported, 99 W power cap | Enough for the graph models; too small for 7B models |
| RAM visible to WSL2 | 7.6 GiB, with 2 GiB swap (host has 15.7 GiB) | **The tightest limit.** Raise it before training (below). |
| Disk | 922 GB free on the WSL ext4 volume | Ample |
| CUDA | Driver supports CUDA 13.5; toolkit 13.3 installed | Fine. PyTorch wheels bundle their own CUDA runtime. |
| Python | System Python 3.14.4; uv installed; PyTorch not installed | Use a Python 3.12 environment made with uv, as the design specifies. ML wheels such as PaddlePaddle can lag on new Python versions. |

### What fits on 6 GB VRAM

| Model | Size | Fits? | Notes |
| --- | --- | --- | --- |
| Primitive classifier (graph network, PyTorch Geometric) | about 1–5 M parameters | Yes, easily | bf16 mixed precision; batch by subgraph if a drawing exceeds about 20,000 primitives |
| Dimension linker (pairwise scorer) | under 5 M parameters | Yes, easily | Shares the classifier's graph encoder |
| Text and notes reader, v1 (vector PDF) | No model | Not needed | Text in a vector PDF is already extractable. A rule-based parser and a small text classifier are enough. |
| Text reader, v3 (scans): PaddleOCR plus parser | small | Yes | First choice for scans |
| Text reader, v3: [Qwen3-VL-4B-Instruct](https://huggingface.co/Qwen/Qwen3-VL-4B-Instruct) (Apache-2.0) with 4-bit QLoRA | 4 B | Marginal | Batch size 1, gradient checkpointing, crops of 768 px or less. Run a pilot before committing. |
| Qwen2.5-VL-7B, LoRA or QLoRA | 7 B | **No** | The 4-bit weights alone take about 5 GB. Rent a 24 GB or larger cloud GPU, or drop it. |

Figures for model memory are estimates, to be confirmed in the phase 0 pilot.

### Set the machine up before training

1. Raise the WSL2 limits in `C:\Users\<you>\.wslconfig`, then run `wsl --shutdown`:

   ```ini
   [wsl2]
   memory=12GB
   swap=16GB
   processors=20
   ```

   Loading a 4B model for 4-bit quantisation briefly needs about 8 GB of RAM, which crashes under the current 7.6 GiB limit.
2. Keep datasets and checkpoints on the WSL ext4 volume (`/home/...`), never under `/mnt/c`, which is many times slower for small files.
3. Create the environment with `uv venv --python 3.12`, then install a PyTorch CUDA build and PyTorch Geometric, and confirm that `torch.cuda.is_available()` returns True.
4. Train on mains power, in the laptop's performance mode, on a cooling stand. Write a checkpoint at least every 15 minutes, because long laptop runs throttle and can be interrupted.
5. Set DataLoader workers to 4–6, not 24: each worker copies the dataset into the limited RAM.

## 6. Constraints and limitations

| ID | Constraint | Consequence |
| --- | --- | --- |
| C-1 | 6 GB VRAM | No model above 4B parameters is trained locally. Graph models are the core; a vision model is optional and v3 only. |
| C-2 | 7.6 GiB RAM in WSL2 (12 GB after the change above) | Stream the synthetic data from disk in shards; never load the corpus into memory. |
| C-3 | A single laptop GPU | Hyperparameter sweeps run one after another. Budget training runs in hours, and expect a full sweep to take days. |
| C-4 | Laptop thermals and power | Throughput falls on long runs; checkpointing is mandatory. |
| C-5 | Output is DXF only | Any request for DWG output is met through AutoCAD itself, not by Eisen. |
| C-6 | AutoCAD 2000 DXF entity set | No splines or ellipses; curves are converted to arcs (FR-14.5). |
| C-7 | v1 accepts vector PDFs only | Scans and photos are rejected until v3. |
| C-8 | Training data | Under about 300 real drawings with approved DXFs makes synthetic data the main source. Results are reported on real drawings only. |
| C-9 | Customer drawings are the customer's IP | Training on them needs written permission from each source company. |
| C-10 | Licences | MIT, BSD and Apache-2.0 only in the product. No PyMuPDF (AGPL), SolveSpace or LibreDWG (GPL). The ODA File Converter stays internal. |
| C-11 | Gate set of 50 drawings | Zero silent errors on 50 drawings only shows, with 95% confidence, that the true rate is below about 6% (3 ÷ 50). Count silent errors per part and per dimension as well, and grow the gate set over time. |
| C-12 | Unfold path accuracy | It is only as good as the shop's measured bend table. Without one, every unfolded part is flagged as assumed. |

## 7. Acceptance criteria for v1

- [ ] Every FR-1 to FR-18 requirement has at least one automated test.
- [ ] The DXF from 20 sample parts opens without warnings in AutoCAD (or DWG TrueView) and imports into the target nester with no manual cleanup.
- [ ] The gate set passes NFR-1 to NFR-5.
- [ ] The graph models train end to end on this laptop with the setup in section 5.
- [ ] The licence scanner passes and a software bill of materials is produced.

## 8. Open questions

- [ ] Which nesting package and version will import the DXFs? This sets the layer names, colours, contour direction and whether R2000 or R12 is needed.
- [ ] Is AutoCAD, AutoCAD LT or only DWG TrueView available for the format check in FR-14.9?
- [ ] How many real drawings with approved DXFs are available, and from how many companies?
- [ ] Is a rented cloud GPU acceptable for the v3 vision model, or must all training stay on this laptop?

## Sources

- [Qwen3-VL-4B-Instruct model card (Apache-2.0)](https://huggingface.co/Qwen/Qwen3-VL-4B-Instruct)
- [ODA community user agreement (File Converter terms)](https://www.opendesign.com/files/2025-09/ODA%20Community%20User%20Agreement%2009-2025.pdf)
- Hardware figures: `lscpu`, `free`, `df` and `nvidia-smi` on this machine, Dec 11, 2026
