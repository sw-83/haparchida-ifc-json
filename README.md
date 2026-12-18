# haparchida-ifc-json

Turns IFC building models (IFC2x3, IFC4) into AI-readable JSON and Markdown: compact element records with their storey, properties and materials, standard ifcJSON, per-storey slices and schedules, and checks its own output by rebuilding the IFC file from the JSON.

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.24953387.svg)](https://doi.org/10.5281/zenodo.24953387)

> **Status: version 0.4.0 (early release).** Developed with AI assistance. It has 76 automated tests on synthetic IFC2x3 and IFC4 models (including SI-normalized quantities/properties, georeferencing, `IfcSpatialZone`, vendor-neutral parameter injection and bidirectional round-trip auditing), and three public IFC models (FZK-Haus, Duplex Apartment, Schependomlaan — 7 models total) convert and rebuild with 0 EXPRESS schema errors, 0 track comparison diffs and 0 differing values in the round trip (4 of the 7 lossless; in 3 the rebuilt file lacks wall connections, which the audit lists), all with Python 3.13 on macOS. Windows and Linux have not been tested yet. Licensed under **Apache-2.0** (see [LICENSE](./LICENSE) and [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md)).

---

## Overview

### What it does

- **Writes the model as compact JSON** that an AI can read without following IFC's `#id` references: each element with its place in the building (site, building, storey, `IfcSpatialZone`, room), its property sets and quantities (with `si_value`/`si_unit` next to the raw model `value`), georeferencing (`IfcProjectedCRS`/`IfcMapConversion`), materials, classifications and the relations that matter (a door in a wall, a wall bounding a room, or an element referenced across storeys via `IfcRelReferencedInSpatialStructure`).
- **Writes standard ifcJSON too** (a light and a strict version) and compares the three JSON versions, so you can see what each one leaves out.
- **Slices and summarizes:** one JSON file per storey, a Markdown atlas (model overview, storeys, disciplines), room and element schedules (CSV), RAG chunks and a small graph of the building.
- **Checks itself:** it rebuilds an IFC file from the JSON alone and compares it with the original in 11 respects; every difference is listed with the converter step to review.
- **Adds your own parameters** (cost, carbon, room book, permit data) from a JSON, YAML or CSV file, in a vendor-neutral form that can be written back into the IFC.
- **Counts every IFC entity,** so nothing is dropped without notice.

### When to use it

| You have or want | Use |
|---|---|
| An IFC model, and an AI should answer questions about rooms, storeys, elements or quantities | `ifc-json <model.ifc> -o <dir>` |
| Room and element lists as CSV, or a Markdown summary per storey or discipline | the same command; see `schedules/`, `storeys/`, `disciplines/` |
| Cost, carbon or room-book data attached to the elements | `--params <file>` |
| Proof that the conversion lost nothing | the round-trip audit (on by default) |
| To compare storeys and rooms with the drawings and the CDE register | `sync` in `haparchida-aec-orchestrator` |
| A 3D viewer or full geometry | not this tool: geometry is left out by default (`--geometry bbox` adds bounding boxes only) |

### Commands, MCP tools and skills

<!-- usage-table:start -->
| To do this | Command | MCP tool | Agent kit |
|---|---|---|---|
| Convert an IFC model (IFC2x3 or IFC4) | `ifc-json <model.ifc> -o <dir>` | — | `ifc-model-conversion` (skill)<br>`ifc-model-specialist` (agent) |
| Add bounding boxes of the elements | `ifc-json <model.ifc> -o <dir> --geometry bbox` | — | `ifc-model-conversion` (skill) |
| Map vendor parameters to neutral names | `ifc-json <model.ifc> -o <dir> --params <params.json>` | — | `ifc-model-conversion` (skill) |
| Convert faster when you need only the compact JSON | `ifc-json <model.ifc> -o <dir> --no-rag --no-markdown --no-compare --no-roundtrip-audit` | — | `ifc-model-conversion` (skill) |
| Print a machine-readable summary for scripts | `ifc-json <model.ifc> -o <dir> --json` | — | `ifc-model-specialist` (agent) |
| Feed back the reconciled registry non-destructively (`--context`) or fix timestamps | `ifc-json <model.ifc> -o <dir> --context <registry> --generated-at <iso8601>` | — | `ifc-model-conversion` (skill) |
| Compare storeys and rooms with drawings and the CDE register | `haparchida-aec-orchestrator sync <project>` | `find_entities` (hub)<br>`get_claims` (hub) | `orchestrator-reconcile` (skill) |

Rows that name `haparchida-aec-orchestrator`, a tool marked "(hub)" or the agent kit use the orchestrator, [`haparchida-aec-orchestrator`](https://github.com/sw-83/haparchida-aec-orchestrator). The agent kit (skills, agents, workflows) lives there and works with any AI assistant.
<!-- usage-table:end -->

The JSON tracks, the geometry policy, the parameter layer and the round-trip audit in detail: [docs/reference.md](docs/reference.md). A one-page picture ([SVG](docs/overview.svg), [PNG](docs/overview.png)) and flowcharts of the steps are in [docs/how-it-works.md](docs/how-it-works.md). Supported standards, and what was tested: [docs/standards-and-testing.md](docs/standards-and-testing.md).

### The haparchida series

<!-- series-map:start -->
`haparchida-ifc-json` is part of the six-repository `haparchida` AEC series (with `haparchida-dms_ecm-json` noted as an optional future external repository). They share no code: each one reads its own inputs and writes plain files (including `haparchida.card/1` cards) that the others can read. Solid lines are implemented; dashed lines mark optional future external extensions.

```mermaid
flowchart LR
    PDFMD["haparchida-pdf-markdown<br/>reports and standards"]
    VPDF["haparchida-vectorpdf-json<br/>vector drawings"]
    IFC["haparchida-ifc-json<br/>IFC models"]
    OUTLOOK["haparchida-outlook-markdown<br/>e-mails (Outlook macro)"]
    CDE["haparchida-cde-json<br/>CDE registers"]
    DMS["haparchida-dms_ecm-json<br/>optional future external repo"]
    CARDS["native cards<br/>haparchida.card/1"]
    ADAPTER["hub adapters<br/>PDF / mail / IDS / SHACL"]
    HUB["haparchida-aec-orchestrator<br/>registry, export, bench, local AI"]
    CTX("--context feedback<br/>cde, ifc, vectorpdf")
    PDFMD -- "vector-drawing pages" --> VPDF
    CDE & IFC & VPDF --> CARDS
    PDFMD & OUTLOOK --> ADAPTER
    CARDS --> HUB
    ADAPTER --> HUB
    DMS -.-> HUB
    HUB --> CTX
    classDef me fill:#dbe4ff,stroke:#3b5bdb,stroke-width:3px
    classDef dev fill:#f8f9fa,stroke:#868e96,stroke-dasharray:5 5
    classDef step fill:#ffffff,stroke:#adb5bd
    class DMS dev
    class CARDS,ADAPTER,CTX step
    class IFC me
```

How `haparchida-ifc-json` relates to the others:

| With | What flows | State |
|---|---|---|
| [`haparchida-cde-json`](https://github.com/sw-83/haparchida-cde-json) | cde-json's `--link-workspace` links the model's `00_manifest.json` to its register container (by SHA-256, then file name) and fills the document type | experimental (superseded by hub sync) |
| [`haparchida-vectorpdf-json`](https://github.com/sw-83/haparchida-vectorpdf-json) | model storeys, elevations and rooms against drawing levels and room stamps, compared in the orchestrator's `sync` | implemented |
| [`haparchida-aec-orchestrator`](https://github.com/sw-83/haparchida-aec-orchestrator) | ifc-json writes its own `haparchida.card/1` file card (model, georef, facilities, storeys, spaces, bSDD URIs) and reads `_orchestrator/registry.json` back with `--context` | implemented |
<!-- series-map:end -->

#### Series Architecture & 6-Repository Static Analysis Snapshot

[![haparchida AEC Series — Architecture and 6-Repository Static Analysis Snapshot](https://raw.githubusercontent.com/sw-83/haparchida-aec-orchestrator/main/docs_repository_visualisation/series_analysis_snapshot.png)](https://github.com/sw-83/haparchida-aec-orchestrator/tree/main/docs_repository_visualisation)

| Scope | Direct links |
|---|---|
| **All 6 repositories** | [`haparchida-aec-orchestrator`](https://github.com/sw-83/haparchida-aec-orchestrator) · [`haparchida-cde-json`](https://github.com/sw-83/haparchida-cde-json) · [`haparchida-ifc-json`](https://github.com/sw-83/haparchida-ifc-json) · [`haparchida-vectorpdf-json`](https://github.com/sw-83/haparchida-vectorpdf-json) · [`haparchida-pdf-markdown`](https://github.com/sw-83/haparchida-pdf-markdown) · [`haparchida-outlook-markdown`](https://github.com/sw-83/haparchida-outlook-markdown) |
| **Hub main folders** | [`aec_orchestrator/contract/`](https://github.com/sw-83/haparchida-aec-orchestrator/tree/main/aec_orchestrator/contract) · [`aec_orchestrator/sync/`](https://github.com/sw-83/haparchida-aec-orchestrator/tree/main/aec_orchestrator/sync) · [`aec_orchestrator/adapters/`](https://github.com/sw-83/haparchida-aec-orchestrator/tree/main/aec_orchestrator/adapters) · [`aec_orchestrator/agent_kit/`](https://github.com/sw-83/haparchida-aec-orchestrator/tree/main/aec_orchestrator/agent_kit) · [`docs/`](https://github.com/sw-83/haparchida-aec-orchestrator/tree/main/docs) · [`docs_repository_visualisation/`](https://github.com/sw-83/haparchida-aec-orchestrator/tree/main/docs_repository_visualisation) |

For the full interactive offline page (2D Dependency Star Map, 3D Data-Flow Layers L0–L6, and filterable repository diagnosis), download [`haparchida-aec-orchestrator`](https://github.com/sw-83/haparchida-aec-orchestrator) and open `docs_repository_visualisation/index.html` in a browser.

---

## Package Structure

```text
haparchida-ifc-json/
├── README.md
├── LICENSE                       # Apache License, Version 2.0
├── THIRD_PARTY_NOTICES.md        # Dependency, standard and benchmark-model attributions
├── CITATION.cff                  # Citation metadata (CFF 1.2.0)
├── CHANGELOG.md                  # Version history
├── SECURITY.md                   # Security and privacy notes
├── pyproject.toml                # Package metadata (Apache-2.0, core dependency: ifcopenshell)
├── requirements.txt
├── benchmarks/
│   ├── fetch_and_run.py          # Downloads the three public benchmark models and converts them
│   ├── BENCHMARK_REPORT.md       # Benchmark results
│   └── benchmark_results.json
├── docs/
│   ├── how-it-works.md           # Flowcharts: steps in order, JSON tracks, round-trip audit
│   ├── standards-and-testing.md  # Supported standards, tested and not tested
│   ├── test-results.md           # A recorded test run on three public building datasets
│   ├── reference.md              # Details: JSON tracks, geometry policy, parameters, round-trip audit
│   ├── overview.svg              # One-page overview picture (vector)
│   └── overview.png              # The same overview as a raster image
├── ifc_json/
│   ├── cli.py                    # Command-line interface
│   ├── pipeline.py               # End-to-end conversion pipeline
│   ├── parser.py                 # IfcOpenShell parser, schema normalizer and AI-Compact extractor
│   ├── ifcjson_writer.py         # Strict and light ifcJSON-4 exporters
│   ├── compare.py                # Cross-comparison of compact, light and strict JSON
│   ├── slicer.py                 # Storey-level JSON slices
│   ├── md_writer.py              # Markdown atlas: overview, storeys, disciplines, schedules
│   ├── disciplines.py            # Discipline / building-part (Fachplaner) classifier
│   ├── chunker.py                # RAG chunks with spatial and discipline breadcrumbs
│   ├── graph.py                  # BOT-aligned graph (_graph/nodes.csv, edges.csv)
│   ├── neutral_params.py         # Vendor-neutral parameter engine (.json/.yaml/.csv sidecar injector)
│   ├── roundtrip.py              # Bidirectional JSON → reconstructed IFC → 11-dimension audit
│   ├── scope.py                  # What compact JSON holds (shared by parser and comparison)
│   ├── bsdd.py                   # bSDD URIs for classification codes (built from the code, offline)
│   ├── card_writer.py            # `haparchida.card/1` card for the orchestrator
│   ├── context.py                # Reads the orchestrator's registry (`--context`)
│   ├── contract/                 # Pinned copy of the card contract kit (do not edit)
│   ├── contract_pin.py           # Expected hash of that copy
│   └── models.py                 # Data models and configuration
└── tests/                        # Synthetic IFC2x3 / IFC4 fixtures (fixtures_ifc.py) and tests
```

---

## Data Schema & Output Format

Converting `<model>.ifc` with `-o <out>` writes into `<out>/`:

| Output | Description |
| :--- | :--- |
| `00_manifest.json` | Schema discovery manifest: IFC schema, unit scale, spatial tree, discovered vocabulary and entity coverage |
| `<slug>.compact.json` | AI-Compact flat JSON: one record per IFC object (elements, spaces, ports, systems, types) with every attribute (null when unset), spatial path, property sets and quantities with provenance (same-name sets kept apart), materials, classifications and relation shortcuts |
| `<slug>.card.json` | Card for `haparchida-aec-orchestrator`, schema `haparchida.card/1`: model, georeference, storeys and spaces with their evidence |
| `<slug>.ifcjson.light.json` | Light ifcJSON-4: semantic objects, relationships and property sets, without geometry, presentation and owner history |
| `<slug>.ifcjson.strict.json` | Strict ifcJSON-4: all `IfcRoot` objects with relationships, property sets and owner history; geometry and presentation entities are counted in `omittedEntitySummary` and included only with `--strict-include-geometry` |
| `<slug>.comparison_diff.json`, `.md` | Cross-comparison of the three JSON tracks, with an LLM review queue |
| `storeys_json/*.json` | One JSON slice per storey, plus model-wide and unassigned elements |
| `00_Model_Overview.md`, `storeys/*.md`, `disciplines/*.md`, `schedules/` | Markdown atlas and CSV schedules |
| `<slug>.chunks.jsonl` | RAG chunks |
| `_graph/nodes.csv`, `_graph/edges.csv` | BOT-aligned graph |
| `<slug>.reconstructed.ifc`, `<slug>.roundtrip_audit.json`, `.md`, `<slug>.roundtrip_errors.jsonl` | Round-trip reconstruction and audit |

Each output is described in detail in [docs/reference.md](docs/reference.md). Property and quantity values keep the units of the source model (for example millimetres); `00_manifest.json` records the model's unit scale.

---

## Quickstart & Usage

**Install** (Python 3.10+; core dependency IfcOpenShell):

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

**Convert** a model (default: no geometry, compact JSON plus both ifcJSON versions and their comparison; `python -m ifc_json` works the same as `ifc-json`):

```bash
ifc-json path/to/model.ifc -o output/model_out
ifc-json path/to/model.ifc -o output/model_out --profile all
ifc-json --help                                   # all options
```

**Common variants:**

```bash
ifc-json path/to/model.ifc -o output/model_out --geometry bbox --max-bbox-elements 5000   # bounding boxes
ifc-json path/to/model.ifc -o output/model_out --params path/to/params.json               # your own parameters
ifc-json path/to/model.ifc -o output/model_out --no-rag --no-markdown --no-roundtrip-audit # faster, JSON only
ifc-json path/to/model.ifc -o output/model_out --context path/to/project/_orchestrator/registry.json   # add what other sources know
```

`--generated-at <time>` or the environment variable `SOURCE_DATE_EPOCH` fixes the timestamp, so two runs on the same model give the same output.

**Tests and benchmark:**

```bash
pytest                                            # synthetic IFC2x3 and IFC4 fixtures
python benchmarks/fetch_and_run.py                # downloads the three public models and converts them
```

---

## Methodology, Provenance & Privacy

- **Provenance:** every property and quantity in the compact JSON says whether it was set on the element or inherited from its type (`source: "direct" | "type_inherited"`). `00_manifest.json` accounts for every STEP entity, so nothing is dropped without notice.
- **Verification:** the three JSON tracks are compared with each other, and the round-trip audit rebuilds an IFC file from the JSON and compares it with the original. Differences are listed with the converter stage to review; they are never hidden.
- **Benchmarks:** `benchmarks/fetch_and_run.py` downloads the public models FZK-Haus, Duplex Apartment and Schependomlaan into `benchmarks/models/` and writes the results to `benchmarks/output/`. Both folders are git-ignored; neither the models nor the outputs are part of this repository. Their licences and attributions are in [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md).
- **Test results:** a recorded run on the Duplex Apartment, Schependomlaan and FZK-Haus models, with all options, is in [docs/test-results.md](./docs/test-results.md).
- **Privacy:** the converter runs locally and makes no network calls; only the benchmark script downloads the public models. It does not call any LLM; the review prompts in the outputs are for you to use. The strict ifcJSON keeps the author and organization records of the source file (`IfcOwnerHistory` with `IfcPerson` and `IfcOrganization`); the light ifcJSON leaves owner history out, and the reconstructed IFC uses a placeholder owner history. Property values (for example COBie contact data) are copied into the outputs as they are. Check the outputs before you share them.

---

## License & Attribution

Licensed under the **[Apache License, Version 2.0](LICENSE)** (`SPDX-License-Identifier: Apache-2.0`).

The converter uses IfcOpenShell (`LGPL-3.0-or-later`), installed separately and used unmodified as a library. The licences of the library, the referenced standards and the benchmark models are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). See [CHANGELOG.md](CHANGELOG.md) for the version history.

---

## Citation, Security & Contributing

- **Citation:** use GitHub's **Cite this repository** button (based on [`CITATION.cff`](CITATION.cff)), or cite via Zenodo Concept DOI [`10.5281/zenodo.24953387`](https://doi.org/10.5281/zenodo.24953387) (all versions; it resolves to the latest).
- **Security & privacy reporting:** see [`SECURITY.md`](SECURITY.md).
- **Issues & contributions:** bug reports and pull requests are welcome through GitHub Issues. Please never attach confidential models; reproduce the problem with a synthetic model (see `tests/fixtures_ifc.py`) or a public one. Run `pytest` before opening a pull request.
