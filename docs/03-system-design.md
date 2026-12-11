# Eisen: system design (sheet metal drawing to flat pattern)

| Field | Value |
| --- | --- |
| Document ID | EISEN-SDD-001 |
| Version | 0.2 (draft) |
| Date | 2026-12-11 |
| Owner | @Tharun |
| Related | [Requirements specification](01-requirements-specification.md) (EISEN-SRS-001) · [Architecture and workflow](02-architecture-and-workflow.md) (EISEN-SAD-001) |

## Summary

The system reads a customer's sheet metal drawing, usually one that already shows a dimensioned flat pattern, and redraws that profile as a verified DXF (AutoCAD 2000 format) ready for nesting. When the drawing does not fully determine the part, it stops and asks a person. Unfolding formed views is a secondary path, for drawings without a flat view.

The core principle is that **models read and deterministic geometry decides**. The proprietary model never outputs a coordinate. It labels and links what is on the drawing, and a constraint solver must reproduce every printed dimension exactly before anything is released.

The code is not the moat: every component has an open-source or commercial equivalent. The defensible assets are:

1. A labelled corpus of real drawings paired with approved flat patterns
2. Encoded shop knowledge: bend tables, drafting conventions, tooling limits
3. A correction loop that turns every operator fix into training data

The proprietary model is trained from these three, so the design builds them first. This is a research project built only from open-source tools and in-house models. Its deliverable is a working pipeline plus measured results on drawings it has never seen.

## Scope and requirements

Version 1 reads vector PDFs exported from CAD that include a dimensioned flat view, which covers most incoming drawings: one part per sheet, millimetres. It outputs one DXF per part, with layers mapped to your nesting software.

**Inputs by release**

1. v1: vector PDF from CAD, single part, first- or third-angle projection
2. v2: customer DXF/DWG of the 2D drawing. This is often easier than PDF because the geometry is exact.
3. v3: scans and phone photos, which carry the most risk

**Outputs**

- DXF per part (AutoCAD 2000 DXF, AC1015, ASCII, mm; R2010 or R12 selectable per nester). Closed outer contour plus inner contours on the cut layer, bend lines up and down on separate layers, and part ID on an etch layer.
- A job file (part, material, thickness, quantity) for the nesting software to import
- A report for each part: every derived dimension with its arithmetic, every assumption, and every manufacturability warning
- No DWG output. AutoCAD opens the DXF natively, and a customer who needs DWG can save it from AutoCAD.

**Success metrics** (targets to recalibrate after the baseline in phase 0)

| Metric | Target | Why it matters |
| --- | --- | --- |
| Silent errors: a wrong blank released without a flag | 0 on the gate set | One scrapped batch costs more than the tool saves in a month |
| Automation rate: approved with no edit | 60% in v1, 80% in v2, on drawings in scope | Sets the labour saved |
| Blank size versus approved DXF | within 0.1 mm | Nesting and fit-up tolerance |
| Hole position versus approved DXF | within 0.05 mm | Assembly fit |
| Operator review time | under 2 min per part | Must beat manual CAD by a wide margin |
| Processing time | under 60 s per drawing | Batch jobs finish within a shift |

**Not in v1:** 3D model output, assemblies and weldments, rolled and formed parts (cones, roll forming), hems, louvers and other formed features, nesting itself (handed to your existing nester), and quoting.

## Architecture overview

&#91;embedded content: pipeline · 6 stages, 1 gate, review loop\]

Drawings with a flat view go straight down the centre. Formed-only drawings detour through Unfold. Anything the solver cannot fully determine goes to a person, and every fix they make feeds the corpus that trains the reader.

## Part IR: the shared data model

Every stage reads and writes one versioned JSON record of the part, called the Part IR. **Every number in it says where it came from.** That one rule makes review fast, makes errors traceable, and turns each approved part into training data.

The part is a graph of flat faces joined by bends, not a base with flanges. This generalises the v0.1 engine to any bend tree.

| Entity | Key fields |
| --- | --- |
| Part | material, thickness, grain direction, quantity, units, general tolerance, projection angle |
| Face | 2D outline in its own plane, ID, parent face |
| Bend | the two faces it joins, angle, direction (up or down), inner radius, K-factor or bend-deduction source, relief type |
| Feature | type (hole, slot, cutout, countersink, PEM insert, extrusion), face, position, size |
| Dimension | value, tolerance, kind (linear, angular, radius, diameter), referenced entities, convention (outside, inside, mold line, centreline), **source**, derivation, confidence, region on the drawing |
| Note | free text plus parsed meaning (finish, deburr, "all bends R1", "TYP") |
| Issue | severity (block, review, info), message, linked entities |

A dimension's **source** is one of four values:

- **printed**: read from the drawing
- **derived**: solved from other dimensions, stored with the arithmetic (for example "250 − 2 × 40")
- **assumed**: a shop default or convention, always flagged for review
- **scaled**: measured from the drawn geometry, used only as a cross-check and never for production unless a person approves it

Issues are never deleted. A resolved issue keeps a record of who resolved it and how.

## Stage designs

Interpretation (stage 2) and dimension inference (stage 3) hold almost all of the technical risk. The other stages are well-understood engineering.

**Most drawings arrive with a dimensioned flat pattern.** The main job is to rebuild that 2D profile exactly, not to unfold a formed part. Interpretation therefore starts by classifying the drawing.

| Drawing type | Share | Route |
| --- | --- | --- |
| Flat view only, fully dimensioned | Most drawings (measure in phase 0) | Rebuild the 2D profile, then write the DXF |
| Flat view plus formed views | To measure | Rebuild the flat view. Also unfold the formed views and compare the two, to catch drafting errors before cutting. |
| Formed views only | Minority | Unfold (stage 4) |

In a CAD-exported vector PDF, the flat view's lines are usually exact geometry at a known scale. The fastest reliable route takes four steps:

1. Lift those entities.
2. Separate the part outline from dimension lines, centre lines and borders.
3. Scale them.
4. Prove them against every printed dimension.

Rebuilding from dimensions alone is the fallback, for scans and for drawings where the drawn geometry disagrees with the printed text.

### 1. Ingestion

This stage reduces any input to a list of primitives: line segments, arcs, circles, and text with positions, plus line weight and dash pattern. Dash patterns separate hidden lines, centre lines and bend lines from outlines.

- **Vector PDF:** pdfminer.six or pdfplumber for paths and text (both MIT), pypdfium2 for rendering previews
- **DXF:** ezdxf. DWG needs the ODA SDK (see Licensing).
- **Raster (v3):** render at 300 to 400 dpi, deskew, detect lines and arcs with OpenCV, read text with PaddleOCR

### 2. Interpretation

This stage turns primitives into a candidate Part IR. The proprietary model labels every primitive and links each dimension to the geometry it measures. Rules and schema checks wrap its output.

1. Split the sheet into regions: title block, notes, views, tables.
2. Read the title block: material, thickness, quantity, units, scale, projection symbol.
3. Parse each dimension. Link its text to its extension lines, arrows and target entities, and parse the notation (Ø, R, 4X, THRU, EQ SP, TYP, ±).
4. Match views by projection alignment. Find flanges as pairs of parallel lines one thickness apart, and find bend lines and bend notes ("UP 90° R1").
5. Build one or more candidate Part IRs. When the drawing is ambiguous, for example first- versus third-angle projection, keep each reading as a separate candidate and let the solver eliminate the inconsistent ones.

The models behind these steps are described in the next section. They sit behind one interface, so a better model replaces an older one without changing the pipeline.

### 3. Dimension inference

This stage fills in the dimensions the drafter left out, or proves that it can't. The unknowns are the positions of every edge and feature. The constraints are:

- printed dimensions
- geometric relations (parallel, perpendicular, collinear, tangent, equal)
- equalities between views
- thickness

On the flat-drawing route, the solver works in 2D on the outline. It handles chain, baseline and ordinate dimensions, hole tables, bolt circles, EQ SP patterns and symmetry. If the lifted vector geometry already matches every printed dimension within 0.01 mm, the solver only confirms it, which is the common case.

The solver works in this order:

1. Solve with printed constraints only. Use nonlinear least squares in SciPy, and analyse rank to find which degrees of freedom remain free.
2. If the part is under-constrained, add implied constraints one at a time, most plausible first: symmetry about a drawn centre line, EQ SP, TYP, holes sharing a line, a feature aligned with a bend. Stop at the smallest set that fully determines the part. Each one is recorded as assumed.
3. If residuals exceed tolerance, the drawing contradicts itself. Report which dimensions conflict; never average them.
4. Cross-check every dimension against the drawn geometry. CAD-exported PDFs are usually drawn exactly to scale, so a parsed value that disagrees with the drawn length usually means misread text. This is the cheapest strong check in the system.

Write this solver in-house on SciPy. It is core IP, and the mature open-source solvers carry GPL or LGPL terms.

### 4. Unfold (only when no flat view is given, or as a cross-check)

This is the v0.1 engine generalised to a bend tree. It unfolds from a root face. Bend allowance is BA = θ·(R + K·T), with θ in radians, and the dimension convention is set per dimension: outside, inside, or mold line.

- **Bend data:** a shop table keyed by material, thickness, die opening and angle. Prefer measured bend-deduction values to a single K-factor. In air bending, the inner radius is set by the die opening, not by the drawing's radius callout.
- **Reliefs and corners:** relief type and size come from shop rules, with corner treatment chosen per part family.
- **Verification:** every part is folded back geometrically and every printed dimension re-measured. A failure blocks release.

### 5. Manufacturability checks

Each rule is a configurable table entry, not code:

- hole or cutout too close to a bend
- flange shorter than the die allows
- hole diameter below thickness (when punching)
- missing bend relief
- part larger than the sheet or the brake bed

Bend-sequence collision checking comes later.

### 6. Output

This stage writes an AutoCAD 2000 DXF (ASCII, mm) that AutoCAD and the nesting software open without cleanup. The full format rules are in the [requirements specification](01-requirements-specification.md), FR-14.

- only LINE, ARC, CIRCLE, LWPOLYLINE and TEXT; no splines, ellipses, hatches, dimensions or blocks
- closed contours with true arcs (no short-segment approximations)
- no duplicate or overlapping entities
- contour direction as the nester expects
- a layer-name profile for each nesting package

It also writes a job file listing part, material, thickness and quantity.

## Proprietary model and training data

**The model reads; it does not draw.** It labels every primitive and links each dimension to the geometry it measures. The solver and the DXF writer then produce the drawing, so every output line traces back to a printed or proven dimension. A model that generates geometry end to end cannot give that guarantee, and one wrong digit scraps a batch.

**Three models, each small and testable on its own:**

| Model | Input | Output | Approach |
| --- | --- | --- | --- |
| Primitive classifier | Vector primitives with geometry, line style and nearby text | One class per primitive: outline, hole, bend line, dimension line, extension line, centre line, border, title block, note | Graph neural network over a graph of neighbouring primitives (PyTorch Geometric) |
| Dimension linker | A dimension's text and arrows, plus candidate entities | Which entities it measures, and its type | Pairwise scorer on the same graph |
| Text and notes reader | v1: text already extracted from the vector PDF. v3: cropped regions of scans | Structured fields: material, thickness, quantity, bend notes | v1: rule-based parser, no vision model. v3: PaddleOCR plus the parser; optionally a ≤4B vision model such as Qwen3-VL-4B (Apache-2.0) fine-tuned with QLoRA. A 7B model does not fit the 6 GB training GPU. |

For scans (v3), a raster detector first turns pixels into the same primitives, so the later models stay unchanged.

**Training data, cheapest first:**

1. **Synthetic drawings.** A generator makes random flat parts, draws them with dimensions in varied drafting styles, and exports PDFs. Every primitive comes labelled for free, so the supply is unlimited and each notation can be tested in isolation.
2. **Auto-labelled real drawings.** Where a real PDF has a matching approved DXF, geometric matching labels the outline, hole and bend-line primitives automatically. A person labels only the annotation.
3. **Review corrections.** Every operator fix in the workstation becomes a labelled example.

Synthetic data teaches notation; real drawings teach the mess. Report results on real drawings only, because a model can score well on synthetic data and still fail on customer drawings.

**Research protocol:**

- **Baseline:** rules only, no model. Each model must beat it on the gate set to be kept.
- **Ablations:** synthetic data only, real only, and both. Results with and without the solver cross-check.
- **Reporting:** per-model scores (primitive classification F1, linking accuracy), plus end-to-end silent errors and automation rate.

## Review workstation and data flywheel

No DXF reaches nesting without a person approving it. The design goal is to make that approval take seconds rather than minutes.

- **Layout:** the original drawing on the left, with the rebuilt profile overlaid on it. Each dimension is coloured by source: printed, derived, assumed or scaled.
- **Fixes:** click a flagged item, type the correct value, and the solver re-runs straight away. The operator never redraws geometry by hand.
- **Approval:** releases the DXF and the job line, and records who approved what and when. This audit trail matters when a batch is scrapped.
- **Flywheel:** each correction is stored as the drawing region, the value before, the value after, and the reason. Corrections become labelled training data and candidate new rules, so the automation rate rises with use.

Track corrections per customer. Drafting habits cluster by customer, so one rule often fixes a whole customer's drawings.

## Licensing for a proprietary product

A closed-source system can be built entirely from permissive components, with no paid AI service. Three popular choices would force you either to release your source or to buy a licence, so they are avoided or bought deliberately.

| Component | Role | Licence | Use in a closed system |
| --- | --- | --- | --- |
| ezdxf | DXF read and write | MIT | Safe |
| Shapely (GEOS) | 2D geometry | BSD (GEOS is LGPL, dynamically linked) | Safe |
| NumPy, SciPy | Solver | BSD | Safe |
| pdfminer.six, pdfplumber | PDF vectors and text | MIT | Safe |
| pypdfium2 | PDF rendering | Apache-2.0 / BSD | Safe |
| PyTorch, PyTorch Geometric | Model training and inference | BSD / MIT | Safe. Your trained weights are yours. |
| OpenCV, PaddleOCR | Raster input and OCR | Apache-2.0 | Safe |
| [Qwen3-VL-4B](https://huggingface.co/Qwen/Qwen3-VL-4B-Instruct) | Optional base for the v3 text reader | Apache-2.0 | Safe. Fits the 6 GB training GPU with 4-bit QLoRA. |
| [Qwen2.5-VL-7B](https://huggingface.co/Qwen/Qwen2.5-VL-7B-Instruct) | Not used: too large for the training GPU | Apache-2.0 | Safe at 7B. The 3B and 72B sizes carry Qwen licences, so check each size. |
| [PyMuPDF](https://artifex.com/licensing) | PDF | AGPL-3.0 or commercial | Avoid, or buy the Artifex licence. AGPL obliges you to release your source. |
| SolveSpace | Constraint solver | GPL-3.0 | Avoid. Build the solver in-house. |
| LibreDWG | DWG | GPL-3.0 | Avoid in the product |
| [ODA File Converter](https://www.opendesign.com/files/2025-09/ODA%20Community%20User%20Agreement%2009-2025.pdf) | DWG conversion | ODA community terms | Internal use only. It may not be shipped inside a commercial application. |
| [ODA Drawings SDK](https://www.opendesign.com/pricing.md) | DWG read and write | Paid membership | Not needed: output is DXF only. Commercial tier: $3,000 first year, limited commercial use. |

**Two rules keep the product clean:**

1. Run a licence scanner (for example pip-licenses) in CI and fail the build on any GPL or AGPL dependency.
2. Keep a software bill of materials for each release.

**Customer drawings are the customer's IP.** Training the model on them needs written permission from each source company: a clause in your terms, or a research data agreement. Without it, the corpus and the model trained on it are legally fragile. Have a lawyer review this clause and the table above before launch; this section is not legal advice.

## Evaluation

Nothing ships without a measured result on drawings the system has never seen. Build the test harness before the reader, because every later design decision depends on it.

**Test set:** about 300 real drawings with their production-approved DXFs, split into three groups:

- 200 for development
- 50 for gating. Zero silent errors on 50 drawings only bounds the true rate below about 6% (95% confidence), so also count per part and per dimension, and grow this set over time.
- 50 kept unseen, checked once per quarter

Spread them across customers, materials, complexity, and drawing type (flat only, flat plus formed, formed only).

**Metrics, compared against the approved DXF:**

- Outer contour: maximum deviation (Hausdorff distance), within 0.05 mm
- Holes: every hole matched by position and diameter. Missing or extra holes count as failures.
- Bend lines: position and up or down direction
- Silent errors: a mismatch above tolerance that the system did not flag. This is the release-blocking metric.
- Flag precision: the share of flags that were real problems. Below about 50%, operators stop reading flags.
- Per-stage accuracy: view classification, and dimension-reading F1 score

**Release gate:** run the full suite on every commit. A release is blocked if any silent error appears on the gate set, or if automation rate or flag precision falls.

## Security, deployment and tech stack

Customer drawings are confidential, so the system runs single-tenant: on-premises or in your own cloud account. No external AI service is called, so drawings never leave your infrastructure.

**Everything at runtime is open source or your own code and weights.** A coding assistant such as Claude Code can speed up writing the pipeline and tests, but nothing in the running system depends on it.

| Layer | Choice |
| --- | --- |
| Language | Python 3.12 for the core, in a uv environment (the system Python is 3.14). The review UI in TypeScript and React, drawing with SVG. |
| API and jobs | FastAPI, with a Redis-backed job queue |
| Storage | PostgreSQL for Part IRs, corrections, labels and audit. Object storage for drawings, DXFs and model checkpoints. |
| Geometry | ezdxf, Shapely, NumPy, SciPy |
| Models | PyTorch and PyTorch Geometric. Experiment tracking with MLflow (Apache-2.0). |
| Compute | Training runs on one laptop: RTX 4050 Laptop GPU (6 GB), i7-13700HX, 7.6 GiB RAM in WSL2 (raise to 12 GB). The graph models fit easily; vision models are capped at 4B with QLoRA. Inference runs on the GPU, or on CPU for the graph models. See the [requirements specification](01-requirements-specification.md), section 5. |
| Packaging | Docker images. A licence scanner and the evaluation suite in CI. |

**Protecting your code:** if you install the system at a customer site, plain Python is readable. Either keep the core as a service you host, or compile it with Cython or Nuitka and add licence keys. The corpus and the rules never leave your infrastructure.

## Risks and mitigations

The risk that ends projects like this is not technical. It is a tool that is right 95% of the time with no way to tell which 5% is wrong, so operators stop trusting it.

| Risk | Likelihood | Impact | Mitigation |
| --- | --- | --- | --- |
| Wrong blank released without a flag | Medium | Very high: scrapped material, late orders | Solver closure, cross-check against drawn geometry, re-fold check, mandatory human approval |
| Too little labelled real data to train the model | High | High | Synthetic drawing generator, auto-labels from PDF and DXF pairs, rules as a fallback |
| Model scores well on synthetic data but fails on real drawings | High | High | Report results on real drawings only; hold out whole customers, not just drawings |
| Drawing variety exceeds what the model and rules cover | High | High | Narrow scope per phase, track per customer, let the corpus set priorities |
| Drafter errors on customer drawings (flat view disagrees with formed views) | Medium | High | Compare both views when both exist; flag, never pick one |
| Inaccurate bend data on unfolded parts | High on the unfold route | High | Test bends per material, thickness and die; bend-deduction tables |
| No rights to train on source drawings | Medium | High: the corpus can't be used | Written permission or a research data agreement per source |
| Licence contamination | Low if managed | High | Licence scanner in CI, software bill of materials |
| Prior research and commercial tools already cover part of this | Unknown | High: weakens the contribution | Survey related work on CAD drawing parsing before phase 1; position the contribution as flat-drawing reconstruction with every dimension proven |

## Roadmap

&#91;embedded content: roadmap · 5 phases, 5 gates\]

P1 delivers most of the value because flat drawings are most of the volume. Its gate, zero silent errors, is the one that protects material. Formed-only drawings wait until P3.

## Open decisions

The first decision changes almost everything else in this design. The rest set phase 0.

- [ ] **Research goal:** a publishable result, a working internal tool, or a path to a product? This sets how much effort goes into the review UI and deployment, versus the models and evaluation.
- [ ] **Data access:** how many real flat drawings with approved DXFs can you get, and from how many companies? Fewer than about 300 makes the synthetic generator the main training source.
- [ ] **Input mix:** what share of drawings are vector PDF, DXF/DWG or scans, and what share include a flat view? Measure this on the last 3 months of orders.
- [ ] **Nesting software:** which package and version, and which layer names and contour rules it expects
- [x] **Compute:** training runs on the RTX 4050 Laptop (6 GB). Graph models only locally; a 7B vision model would need a rented GPU.
- [x] **Output format:** AutoCAD 2000 DXF only, no DWG output. DWG input is converted internally in v2.

## Sources

- [ODA community user agreement (File Converter terms)](https://www.opendesign.com/files/2025-09/ODA%20Community%20User%20Agreement%2009-2025.pdf)
- [ODA membership pricing](https://www.opendesign.com/pricing.md)
- [Artifex licensing (PyMuPDF / MuPDF)](https://artifex.com/licensing)
- [Qwen2.5-VL-7B-Instruct model card](https://huggingface.co/Qwen/Qwen2.5-VL-7B-Instruct)
- [Qwen3-VL-4B-Instruct model card](https://huggingface.co/Qwen/Qwen3-VL-4B-Instruct)
