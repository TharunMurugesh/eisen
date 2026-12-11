# Eisen: software architecture and workflow

| Field | Value |
| --- | --- |
| Document ID | EISEN-SAD-001 |
| Version | 0.1 (draft) |
| Date | 2026-12-11 |
| Owner | @Tharun |
| Status | Draft for review |
| Related | [Requirements specification](01-requirements-specification.md) (EISEN-SRS-001; FR, NFR and C numbers below refer to it) · [System design](03-system-design.md) (EISEN-SDD-001) |
| Template | [arc42](https://arc42.org) sections, [C4 model](https://c4model.com) diagrams, concepts from ISO/IEC/IEEE 42010:2022 (stakeholders, concerns, views, decisions) |

The key words MUST, MUST NOT, SHOULD and MAY are used as defined in RFC 2119 and RFC 8174.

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

Eisen turns a customer's sheet metal drawing into a verified flat-pattern DXF (AutoCAD 2000, mm) and a job line for the nesting software. Models label what is on the drawing. A deterministic solver decides the geometry and must reproduce every printed dimension before a person approves release.

**Quality goals, in priority order.** When two goals conflict, the higher one wins.

| Priority | Goal | Measure |
| --- | --- | --- |
| 1 | Correctness: no wrong blank released silently | 0 silent errors on the gate set (NFR-1) |
| 2 | Traceability: every number explains its origin | 100% of Part IR values carry a source (FR-9) |
| 3 | Interoperability: output opens in AutoCAD and the nester with no cleanup | FR-14 checks pass |
| 4 | Operator efficiency | Review under 2 min per part (NFR-7) |
| 5 | Trainability on one laptop | All v1 models train on a 6 GB GPU (C-1) |

## 2. Stakeholders and concerns

| Stakeholder | Main concerns | Addressed in |
| --- | --- | --- |
| Researcher and developer (owner) | Trainable on the laptop, measurable results, clean licences | §5, §7.4, §9.1, §11 |
| Review operator | Fast, trustworthy review; never redraws geometry | §7.3, §10.2 |
| Production planner | DXF and job file import cleanly into the nester | §6.2, §10.5 |
| Shop floor | Correct blank size and bend lines | §7.2, §12 |
| Customer (drawing owner) | Confidentiality and permission to train on their drawings | §10.3 |
| Future maintainer | Clear stage contracts, replaceable models | §6, §8 |

## 3. Constraints

The binding list is in the requirements specification (C-1 to C-12). Those that shape the architecture:

- **Hardware (C-1 to C-4):** training on an RTX 4050 Laptop (6 GB VRAM), 7.6 GiB RAM in WSL2 (raise to 12 GB), on laptop thermals.
- **Output (C-5, C-6):** AutoCAD 2000 DXF only, with a limited entity set. No DWG output.
- **Licences (C-10):** only MIT, BSD, Apache-2.0, PostgreSQL or similarly permissive components in the product. No GPL, AGPL, SSPL or source-available licences.
- **Data (C-8, C-9):** drawings stay on the user's machines; training needs per-customer written permission.

## 4. System context

C4 level 1: Eisen and the people and systems around it.

```mermaid
flowchart LR
    cust["Customer<br/>(sends drawings)"]
    planner["Production planner"]
    op["Review operator"]
    dev["Researcher / developer"]

    subgraph eisen["Eisen (single-tenant, on-premises)"]
        sys["Eisen<br/>drawing → verified flat-pattern DXF"]
    end

    nester["Nesting software<br/>(existing)"]
    acad["AutoCAD / DWG TrueView<br/>(format check, optional DWG save)"]
    oda["ODA File Converter<br/>(internal, v2 DWG input only)"]

    cust -- "PDF / DXF / DWG / scan" --> planner
    planner -- "uploads drawing batch" --> sys
    sys -- "issues, overlay" --> op
    op -- "fixes, approval" --> sys
    sys -- "DXF (AC1015) + job CSV" --> nester
    sys -. "sample DXFs" .-> acad
    oda -. "DWG → DXF" .-> sys
    dev -- "rules, bend tables, models" --> sys
```

**Interfaces at the boundary**

| Interface | Direction | Format | Standard / spec |
| --- | --- | --- | --- |
| Drawing input | In | Vector PDF (v1), DXF (v2), PNG, JPEG or TIFF at 300 dpi or more (v3) | ISO 32000 (PDF), AutoCAD DXF reference |
| Flat pattern | Out | DXF AC1015, ASCII, mm | AutoCAD DXF reference; FR-14 |
| Job file | Out | CSV, UTF-8, comma-separated, header row | RFC 4180 |
| Report | Out | PDF and JSON per part | FR-16 |
| Operator API | In/out | HTTPS + JSON | OpenAPI 3.1 |

## 5. Solution strategy

| Problem | Approach | Why |
| --- | --- | --- |
| A model can be wrong without knowing it | Models label and link; they never output coordinates. A solver computes geometry and must close on every printed dimension. | Each output line traces back to a printed or proven value (ADR-001). |
| Most drawings already show the flat pattern | Lift the exact vector geometry, then prove it against the printed dimensions. Rebuild from dimensions only as a fallback. | Cheapest and most accurate route (ADR-002). |
| Little labelled real data | Synthetic drawings with free labels, auto-labelled real PDF/DXF pairs, and operator corrections | Builds the corpus without manual labelling (ADR-006). |
| Small training GPU | Small graph models for v1; no vision model until v3, and then at most 4B with QLoRA | Fits 6 GB VRAM (ADR-005). |
| Nesters differ | Output profiles as configuration (layers, colours, direction, DXF version) | No code change per nester (ADR-004). |
| Trust | Mandatory human approval, colour-coded provenance, audit trail | Operators keep trusting flags (ADR-007). |

## 6. Building blocks

### 6.1 Containers (C4 level 2)

```mermaid
flowchart TB
    ui["Review UI<br/>TypeScript, React, SVG"]
    api["API service<br/>Python 3.12, FastAPI"]
    q[("Job queue<br/>Valkey")]
    wk["Pipeline worker(s)<br/>Python 3.12"]
    inf["Model inference<br/>PyTorch, PyG"]
    db[("PostgreSQL<br/>Part IR, issues, audit,<br/>corrections, labels")]
    fs[("File store<br/>drawings, DXFs, reports,<br/>datasets, checkpoints")]
    trn["Training workbench<br/>PyTorch, MLflow"]
    cfg["Configuration<br/>rules, bend tables,<br/>nester profiles (YAML, versioned)"]

    ui <-- "HTTPS / JSON" --> api
    api -- "enqueue job" --> q
    q -- "dequeue" --> wk
    wk -- "classify / link" --> inf
    wk <--> db
    wk <--> fs
    api <--> db
    api <--> fs
    cfg --> wk
    db -- "corrections, labels" --> trn
    fs -- "datasets" --> trn
    trn -- "approved model version" --> inf
```

| Container | Responsibility | Technology | Licence |
| --- | --- | --- | --- |
| Review UI | Overlay, fixes, approval | React, SVG | MIT |
| API service | Upload, job control, review endpoints, auth | FastAPI | MIT |
| Job queue | Hand jobs to workers | Valkey (BSD-3). Not Redis 7.4+, whose licences break C-10. | BSD-3 |
| Pipeline worker | Runs stages 1–6 on one drawing | Python, ezdxf, Shapely, SciPy, pdfplumber | MIT / BSD |
| Model inference | Primitive classifier, dimension linker | PyTorch, PyTorch Geometric | BSD / MIT |
| PostgreSQL | System of record | PostgreSQL 16+ | PostgreSQL |
| File store | Binary artefacts, content-addressed | Local filesystem (dev); S3-compatible bucket in your own cloud account (prod). Not MinIO, which is AGPL. | n/a |
| Training workbench | Data generation, training, evaluation | PyTorch, MLflow | BSD / Apache-2.0 |
| Configuration | Shop knowledge as data | YAML validated by JSON Schema | n/a |

On the laptop, the API, worker and inference MAY run in one process with an in-memory queue, to save RAM. The stage contracts stay the same.

### 6.2 Pipeline components (C4 level 3)

Each stage reads and writes the Part IR (§8.1) and MUST be a pure function of its inputs plus versioned configuration, so any job can be replayed.

```mermaid
flowchart LR
    s1["1 Ingest<br/>file → primitives"]
    s2["2 Interpret<br/>primitives → candidate Part IRs"]
    s3["3 Solve<br/>close every printed dimension"]
    s4["4 Unfold<br/>formed views → flat<br/>(only when needed)"]
    s5["5 Check<br/>manufacturability rules"]
    s6["6 Write<br/>DXF, job CSV, report"]
    g{"Gate<br/>blocking issues?"}
    r["Review<br/>operator"]

    s1 --> s2 --> s3
    s2 -- "formed views only" --> s4 --> s3
    s3 --> s5 --> s6 --> g
    g -- "none" --> r
    g -- "any" --> r
    r -- "fix → re-solve" --> s3
    r -- "approve" --> rel(["Release to nester"])
```

| Stage | Input | Output | Main libraries | Fails with |
| --- | --- | --- | --- | --- |
| 1 Ingest | Drawing file | `primitives[]` (segments, arcs, circles, text, style) | pdfplumber, pdfminer.six, pypdfium2, ezdxf; OpenCV and PaddleOCR in v3 | `INGEST_*` issues |
| 2 Interpret | Primitives | 1–n candidate Part IRs with labels and links | Classifier, linker, rule parser | `INTERP_*` issues |
| 3 Solve | Candidate IRs | One IR, every dimension sourced | NumPy, SciPy (in-house solver) | `SOLVE_CONFLICT`, `SOLVE_UNDERCONSTRAINED` |
| 4 Unfold | IR with formed views and bends | Flat outline + bend lines | In-house, bend tables | `UNFOLD_*` |
| 5 Check | Solved IR | Issues (block, review, info) | Rule table | Rule IDs |
| 6 Write | Solved IR + nester profile | DXF, CSV line, report | ezdxf | `WRITE_*` (e.g. open contour) |

Models sit behind one interface, so a better model replaces an older one without changing the pipeline:

```python
class PrimitiveLabeler(Protocol):
    model_id: str                      # e.g. "classifier/2027.01.0"
    def label(self, g: PrimitiveGraph) -> list[Label]: ...   # Label = (primitive_id, cls, confidence)
```

## 7. Runtime view: end-to-end workflows

### 7.1 Overview of the four workflows

| # | Workflow | Trigger | Ends with |
| --- | --- | --- | --- |
| W1 | Drawing processing | Upload | Part in review queue |
| W2 | Review and release | Operator opens part | DXF released or part rejected |
| W3 | Model training and promotion | New data or code | A new model version in production, or none |
| W4 | Software release | Commit or tag | Versioned, scanned Docker image |

### 7.2 W1: drawing processing

```mermaid
sequenceDiagram
    autonumber
    actor P as Planner
    participant API
    participant Q as Queue
    participant W as Worker
    participant M as Models
    participant DB as PostgreSQL
    participant FS as File store

    P->>API: POST /jobs (drawing, customer, nester profile)
    API->>FS: store drawing (SHA-256 name)
    API->>DB: job RECEIVED
    API->>Q: enqueue job id
    API-->>P: 202 Accepted + job id
    Q->>W: job id
    W->>FS: read drawing
    W->>W: 1 Ingest → primitives
    W->>M: 2 label primitives, link dimensions
    M-->>W: labels + confidences
    W->>W: 2 build candidate Part IRs
    W->>W: 3 solve each candidate, drop inconsistent ones
    alt formed views only
        W->>W: 4 unfold, re-fold, re-measure
    end
    W->>W: 5 manufacturability checks
    W->>W: 6 write DXF + CSV line + report
    W->>FS: store artefacts
    W->>DB: Part IR v1, issues, job AWAITING_REVIEW
```

**Job states**

```mermaid
stateDiagram-v2
    [*] --> RECEIVED
    RECEIVED --> PROCESSING
    PROCESSING --> AWAITING_REVIEW: pipeline finished (with or without issues)
    PROCESSING --> FAILED: system error (bug, timeout)
    FAILED --> RECEIVED: retry (max 3)
    AWAITING_REVIEW --> PROCESSING: operator fix → re-solve
    AWAITING_REVIEW --> APPROVED: no open blocking issue
    AWAITING_REVIEW --> REJECTED: out of scope or unusable
    APPROVED --> RELEASED: DXF + job line delivered
    RELEASED --> [*]
    REJECTED --> [*]
```

Rules:

- A drawing problem (contradiction, missing thickness) is an **issue**, not a failure. The job still reaches review.
- `FAILED` is only for system errors. It is retried at most 3 times, then alerts the developer.
- Processing MUST finish within 60 s per drawing on the laptop (NFR-6), or the job fails with `TIMEOUT`.

### 7.3 W2: review and release

```mermaid
flowchart TD
    a["Operator opens part"] --> b["Overlay: original drawing + rebuilt profile<br/>dimensions coloured by source"]
    b --> c{"Open issues?"}
    c -- "blocking or review" --> d["Click issue, type correct value<br/>or choose candidate reading"]
    d --> e["Solver re-runs (< 2 s)"]
    e --> f["Correction stored:<br/>region, before, after, reason"]
    f --> c
    c -- "none open" --> g{"Profile looks right?"}
    g -- "yes" --> h["Approve: name, time, IR version"]
    g -- "no, cannot fix" --> i["Reject with reason"]
    h --> j["Release DXF + job line to nester folder"]
```

- Approve MUST be disabled while any blocking issue is open.
- Every approval writes an immutable audit record: user, timestamp, Part IR version, DXF SHA-256, model and config versions.
- A released DXF is never overwritten. A change makes a new revision and a new audit record.

### 7.4 W3: model training and promotion (on the laptop)

```mermaid
flowchart LR
    subgraph data["Data (CPU, ext4 volume)"]
        syn["Synthetic generator<br/>16 cores"]
        auto["Auto-labeller<br/>real PDF + approved DXF pairs"]
        corr["Operator corrections<br/>(from PostgreSQL)"]
        man["Dataset manifest<br/>files + SHA-256 + split"]
    end
    subgraph train["Training (GPU, 6 GB)"]
        t["Train classifier + linker<br/>bf16, checkpoint every 15 min"]
        ml["MLflow: params, metrics,<br/>dataset + code version"]
    end
    subgraph gate["Evaluation"]
        dv["Dev set (200 real)"]
        gs["Gate set (50 real)"]
        ok{"Beats current model<br/>and rules baseline,<br/>0 silent errors?"}
    end
    syn --> man
    auto --> man
    corr --> man
    man --> t --> ml --> dv --> gs --> ok
    ok -- "yes" --> reg["Register model version<br/>→ inference"]
    ok -- "no" --> keep["Keep current model"]
```

Rules:

- Splits are by **customer**, not by drawing, so the gate set measures drawings from unseen drafting habits.
- The 50-drawing holdout set is evaluated at most once per quarter and never used for tuning.
- Every model version records the dataset manifest hash, git commit and config hash, so any result can be reproduced.
- Datasets are streamed from sharded files (for example 1,000 drawings per shard); the full corpus is never loaded into RAM (C-2).

### 7.5 W4: software release

```mermaid
flowchart LR
    c["Commit<br/>(Conventional Commits)"] --> l["Lint + type check<br/>ruff, mypy, eslint"]
    l --> u["Unit + property tests<br/>pytest, hypothesis"]
    u --> lic["Licence scan<br/>fail on GPL / AGPL / SSPL"]
    lic --> ev["Evaluation suite<br/>gate set"]
    ev --> dx["DXF conformance<br/>FR-14 checks"]
    dx --> b["Build Docker image<br/>+ SBOM (CycloneDX)"]
    b --> t["Tag SemVer release"]
```

A release MUST NOT be tagged if any stage fails, if a silent error appears on the gate set, or if the automation rate or flag precision falls.

## 8. Data architecture

### 8.1 Part IR

One versioned JSON document per part, validated against a JSON Schema (draft 2020-12). Every numeric value carries its provenance.

```json
{
  "schema_version": "1.0.0",
  "part_id": "C042-1187-A",
  "ir_version": 3,
  "units": "mm",
  "material": {"grade": "S235JR", "thickness": 2.0, "source": "printed", "region": [612, 40, 700, 52]},
  "projection": "first_angle",
  "faces": [{"id": "F0", "outline": "…", "parent": null}],
  "bends": [{"id": "B1", "faces": ["F0", "F1"], "angle_deg": 90, "direction": "up",
             "inner_radius": 2.0, "allowance_source": "bend_table:S235-2.0-V16"}],
  "features": [{"id": "H1", "type": "hole", "face": "F0", "center": [25.0, 15.0], "diameter": 6.6}],
  "dimensions": [
    {"id": "D7", "value": 170.0, "kind": "linear", "refs": ["E3", "E9"],
     "source": "derived", "derivation": "250 - 2 * 40", "confidence": 1.0}
  ],
  "issues": [{"id": "I2", "severity": "review", "code": "ASSUMED_SYMMETRY",
              "refs": ["D11"], "status": "open", "resolved_by": null}],
  "provenance": {"pipeline": "0.4.1", "models": {"classifier": "2027.01.0"}, "config": "sha256:…"}
}
```

Rules:

- `source` is one of `printed`, `derived`, `assumed`, `scaled` and MUST be present on every dimension.
- A `scaled` value MUST NOT reach a released DXF without explicit operator approval.
- IR versions are append-only. Issues are never deleted, only resolved with who, when and how.
- `schema_version` follows SemVer: a breaking change bumps the major version and ships a migration.

### 8.2 Stores and retention

| Data | Store | Key | Retention |
| --- | --- | --- | --- |
| Original drawings | File store | SHA-256 of content | Per customer contract |
| Part IR versions, issues | PostgreSQL | part_id + ir_version | Life of the system |
| Released DXF, job CSV, report | File store | SHA-256, linked from audit | Life of the system |
| Audit records | PostgreSQL, append-only table | Sequence id | Life of the system |
| Corrections and labels | PostgreSQL | correction id | Life of the system (training data) |
| Datasets | File store, sharded | Manifest SHA-256 | Until superseded + 1 year |
| Model checkpoints | File store, tracked in MLflow | Model version | Promoted: permanent; others: 90 days |

### 8.3 Data lineage

```mermaid
flowchart LR
    d["Drawing<br/>sha256"] --> ir["Part IR v1..vn"]
    cfg["Config<br/>sha256"] --> ir
    m["Model version"] --> ir
    ir --> dxf["DXF<br/>sha256"]
    ir --> c["Corrections"]
    c --> ds["Dataset manifest"]
    ds --> m2["Next model version"]
    dxf --> au["Audit record"]
    ir --> au
```

From any released DXF, the audit record leads back to the drawing, the IR version, the model version and the configuration that produced it.

## 9. Deployment view

### 9.1 Development and training: the laptop

| Node | Spec | Runs |
| --- | --- | --- |
| Windows host | Acer Predator PHN16-71, 15.7 GiB RAM | WSL2, AutoCAD or DWG TrueView for format checks |
| WSL2 Ubuntu 26.04 | i7-13700HX (24 threads), 12 GB RAM and 16 GB swap after `.wslconfig` change, 922 GB ext4 | All Eisen services, single process in dev; uv environment with Python 3.12 |
| GPU | RTX 4050 Laptop, 6 GB, CUDA driver 13.5 | Training and inference |

```mermaid
flowchart TB
    subgraph host["Windows host"]
        acad["AutoCAD / DWG TrueView"]
        subgraph wsl["WSL2 Ubuntu 26.04 (12 GB RAM)"]
            app["eisen (API + worker + inference, one process)"]
            pg[("PostgreSQL")]
            mlf["MLflow (local file backend)"]
            data[("~/eisen-data<br/>ext4: drawings, shards, checkpoints")]
        end
        gpu["RTX 4050 Laptop 6 GB"]
    end
    app --> pg
    app --> data
    app --> gpu
    mlf --> data
    app -. "sample DXFs via \\\\wsl$" .-> acad
```

Data MUST live on the ext4 volume, not under `/mnt/c`.

### 9.2 Production: single-tenant, on-premises

One Linux server or VM inside the user's network, running Docker Compose: `api`, `worker` (1 per 2 CPU cores), `valkey`, `postgres`, and a reverse proxy with TLS. A GPU is optional: the graph models run on CPU within NFR-6. No outbound internet access is needed at runtime. Backups: nightly PostgreSQL dump and file-store copy, restore tested quarterly.

## 10. Cross-cutting concepts

### 10.1 Units, tolerances and numerics

- Internal unit is the millimetre, as 64-bit floats. Inch drawings are converted at ingest and flagged (exactly 25.4 mm per inch).
- Tolerances used in the system:

| Purpose | Value |
| --- | --- |
| Solver closure on printed dimensions | 0.01 mm |
| Printed versus drawn cross-check | 0.05 mm |
| Contour closure gap in DXF | 0.001 mm |
| Arc fitting of curves | 0.01 mm |
| DXF re-read versus Part IR | 0.001 mm |

- Unspecified tolerances on a drawing follow its title block; if none is stated, assume ISO 2768-1 class m and record it as `assumed`.
- Angles are degrees in the IR and radians inside formulas (BA = θ × (R + K × T)).

### 10.2 Issues and error handling

| Severity | Meaning | Effect |
| --- | --- | --- |
| block | Output would be wrong or unknown | Approve disabled |
| review | Assumption or doubtful reading | Must be acknowledged |
| info | Note for the operator | None |

Issue codes are stable strings (`SOLVE_CONFLICT`, `MISSING_THICKNESS`, `HOLE_NEAR_BEND`, …) listed in one registry file, so metrics and the UI can count them.

### 10.3 Security and confidentiality

- Single tenant; no external AI or cloud API at runtime (NFR-9).
- TLS on all HTTP traffic; local accounts with roles `planner`, `operator`, `admin`; passwords hashed with Argon2id.
- Drawings and training data are tagged by customer. Data from a customer without a training permission record MUST NOT enter a dataset manifest; the manifest builder enforces this.
- Audit table is append-only (no UPDATE or DELETE granted to the application role).

### 10.4 Configuration as data

Shop knowledge is versioned YAML, validated by JSON Schema at load, with its hash stored in every IR:

- `rules/manufacturability.yaml` — rule id, condition, threshold, severity
- `bend_tables/<material>.yaml` — thickness, die opening, angle → bend deduction
- `profiles/<nester>.yaml` — DXF version, layer names, ACI colours, contour direction

### 10.5 DXF output conformance

As specified in FR-14: AC1015 ASCII, `$INSUNITS = 4`, only LINE, ARC, CIRCLE, LWPOLYLINE and TEXT, closed contours, true arcs, layers `CUT_OUTER`, `CUT_INNER`, `BEND_UP`, `BEND_DOWN`, `ETCH` mapped per profile. Every file is re-read with ezdxf and audited before release.

### 10.6 Observability

- Structured JSON logs with `job_id`, `part_id` and stage on every line.
- Metrics per stage: duration, issue counts by code, model confidence histogram.
- Weekly report: automation rate, flag precision, corrections per customer.

### 10.7 Engineering standards

| Area | Standard |
| --- | --- |
| Python style | PEP 8, enforced by ruff; type hints checked by mypy (strict on `core/`) |
| TypeScript | ESLint + Prettier |
| Tests | pytest; hypothesis for geometry and solver property tests; ≥ 90% line coverage on `core/` |
| API | OpenAPI 3.1, generated by FastAPI; versioned under `/api/v1` |
| Versions | Semantic Versioning 2.0.0 for code, schema and models (models: `YYYY.MM.n`) |
| Commits | Conventional Commits 1.0.0 |
| Decisions | One ADR per decision in `docs/adr/`, Michael Nygard format |
| Supply chain | CycloneDX SBOM per release; licence scan in CI |

## 11. Architecture decisions

| ADR | Decision | Status | Main reason |
| --- | --- | --- | --- |
| 001 | Models label; a deterministic solver produces all geometry | Accepted | Every output value is provable |
| 002 | Lift vector geometry first; rebuild from dimensions only as fallback | Accepted | Exact and cheap on CAD-exported PDFs |
| 003 | AutoCAD 2000 DXF (AC1015) as the only output format; no DWG output | Accepted | Opens in every AutoCAD since 2000 and in almost all nesters; no DWG licence |
| 004 | Nester differences as configuration profiles | Accepted | No code change per customer or machine |
| 005 | No vision model in v1; ≤ 4B with QLoRA from v3 | Accepted | Vector PDF text is extractable; 6 GB VRAM limit |
| 006 | In-house solver on SciPy | Accepted | Core IP; open-source solvers are GPL or LGPL |
| 007 | Mandatory human approval before release | Accepted | Material safety and trust |
| 008 | Valkey instead of Redis; no MinIO | Accepted | Redis 7.4+ and MinIO licences break C-10 |
| 009 | Single process on the laptop, containers in production, same stage contracts | Accepted | Saves RAM in dev without a second architecture |

## 12. Quality scenarios

| ID | Quality | Scenario | Expected response |
| --- | --- | --- | --- |
| QS-1 | Correctness | A printed 120 is misread as 170 | Cross-check against drawn geometry raises `PRINTED_DRAWN_MISMATCH` (block) |
| QS-2 | Correctness | Two printed dimensions contradict | `SOLVE_CONFLICT` names both; nothing is averaged |
| QS-3 | Traceability | A blank is scrapped two months later | Audit record yields drawing, IR version, approver, model and config within one query |
| QS-4 | Interoperability | A new nester needs R12 and other layer names | New profile YAML only; no code change |
| QS-5 | Efficiency | Operator fixes a hole diameter | Re-solve and redraw in under 2 s |
| QS-6 | Trainability | Retrain the classifier on 50,000 synthetic + 200 real drawings | Fits in 6 GB VRAM and 12 GB RAM; resumes from the last checkpoint after interruption |
| QS-7 | Confidentiality | A customer has not granted training permission | Their drawings are processed but never enter a dataset manifest |

## 13. Risks and technical debt

The full risk register is in the [system design](03-system-design.md#risks-and-mitigations). Architecture-specific items:

| Risk | Mitigation |
| --- | --- |
| RAM exhaustion on the laptop during training or PDF parsing | Sharded streaming, 4–6 data workers, raised WSL limit, per-job memory cap |
| A model update silently lowers quality | Promotion gate in W3; previous model kept for rollback |
| Schema drift between stages | Single JSON Schema, validated at every stage boundary |
| Nester rejects a DXF that passes FR-14 | One-time import test per profile; sample files kept as regression fixtures |
| Single-process dev diverges from production | Same stage code and contracts; CI runs the containerised build |

## 14. Repository layout

```text
eisen/
├── docs/                    01 requirements, 02 architecture, 03 design, adr/
├── schemas/                 part_ir.schema.json, config schemas
├── config/                  rules/, bend_tables/, profiles/
├── src/eisen/
│   ├── core/                Part IR types, units, tolerances, issue registry
│   ├── ingest/              pdf.py, dxf.py, raster.py (v3)
│   ├── interpret/           graph builder, labeler interface, rule parser
│   ├── solve/               constraint solver, rank analysis
│   ├── unfold/              bend tree, bend tables
│   ├── check/               manufacturability rules engine
│   ├── output/              dxf_writer.py, job_csv.py, report.py
│   ├── api/                 FastAPI app
│   └── worker/              job runner
├── ml/
│   ├── synth/               synthetic drawing generator
│   ├── autolabel/           PDF + DXF pair matcher
│   ├── train/               classifier, linker
│   └── eval/                metrics, gate runner
├── ui/                      React review workstation
├── tests/                   unit, property, golden DXF fixtures
└── deploy/                  Dockerfiles, compose.yaml
```

## 15. Glossary

| Term | Meaning |
| --- | --- |
| Part IR | The versioned JSON record of one part, shared by all stages |
| Flat pattern / blank | The unfolded 2D profile that is cut before bending |
| Primitive | One line, arc, circle or text item extracted from a drawing |
| Silent error | A deviation above tolerance in a released DXF that the system did not flag |
| Automation rate | Share of parts approved with no edit |
| Flag precision | Share of raised issues that were real problems |
| BA, BD, K-factor | Bend allowance, bend deduction, neutral-axis position as a fraction of thickness |
| Gate set | 50 real drawings used to decide releases and model promotion |
| Nester profile | Configuration describing what one nesting package expects from a DXF |

## 16. Referenced standards

| Standard | Used for |
| --- | --- |
| ISO/IEC/IEEE 42010:2022 | Architecture description concepts |
| arc42, C4 model | Document structure and diagrams |
| RFC 2119, RFC 8174 | Requirement keywords |
| Autodesk DXF Reference (AutoCAD 2000, AC1015) | Output format |
| ISO 32000 | PDF input |
| ISO 128 series, ISO 129-1 | Technical drawing and dimensioning conventions read by the interpreter |
| ISO 5456-2, ASME Y14.3 | First- and third-angle projection |
| ISO 2768-1 | Default general tolerances when none are stated |
| ASME Y14.5 | Dimensioning and tolerancing on US drawings |
| RFC 4180 | Job CSV |
| JSON Schema 2020-12, OpenAPI 3.1 | IR and API contracts |
| Semantic Versioning 2.0.0, Conventional Commits 1.0.0 | Versioning and commit history |
| CycloneDX | Software bill of materials |
