# IFC to AI-Readable JSON & Markdown (`haparchida-ifc-json`)

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.24953387.svg)](https://doi.org/10.5281/zenodo.24953387)

A local-first, deterministic command-line converter that transforms **IFC (Industry Foundation Classes / OpenBIM)** files into **AI-readable JSON** (dual-track: **AI-Compact Flat JSON** + **Light/Strict `ifcJSON`**), automated **cross-comparison diff reports** (with LLM-ready adjudication payloads to catch conversion losses), and structured **Markdown** summaries.

> **Status: version 0.2.0 (early release).** Developed with AI assistance. It passes 17 automated tests on synthetic IFC2x3 and IFC4 models (including vendor-neutral parameter injection and bidirectional round-trip auditing), and three public IFC models (FZK-Haus, Duplex Apartment, Schependomlaan) convert and rebuild with 0 EXPRESS schema errors and lossless round-trip verdicts, all with Python 3.13 on macOS. Windows and Linux have not been tested yet. Licensed under **Apache-2.0** (see [LICENSE](./LICENSE) and [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md)).

---

## Overview

A one-page picture of how it works ([SVG](docs/overview.svg), [PNG](docs/overview.png)) and flowcharts of the steps are in [docs/how-it-works.md](docs/how-it-works.md).

The converter is currently focused on **building-scale** IFC models (`IfcSite` → `IfcBuilding` → `IfcBuildingStorey` → `IfcSpace` → building elements), with clean architectural hooks for urban/district-scale extensions later.

### Features

1. **Dual-Track JSON Conversion & Cross-Comparison (`--profile all`)**
   - **`<slug>.compact.json` (AI-Compact Flat JSON):** Flattens `#id` indirections into self-contained element records with `spatial_path`, direct & type-inherited `Pset_*` / `Qto_*` (with `source: "direct" | "type_inherited"` provenance), materials, classifications, and resolved relation shortcuts (`fills_opening`, `hosted_by_wall`, `bounds_spaces`).
   - **`<slug>.ifcjson.light.json` (Light `ifcJSON`):** buildingSMART `ifcJSON-4`-aligned entity list retaining semantic objects, relationships, and property sets while stripping heavy raw geometry meshes.
   - **`<slug>.ifcjson.strict.json` (Strict `ifcJSON`):** Full schema-faithful `ifcJSON-4` representation (`type`, `version`, `schemaIdentifier`, `originatingSystem`, `timeStamp`, `data[]` with `type`, `globalId`, and `ref` references) used as a deterministic ground-truth baseline.
   - **`<slug>.comparison_diff.json` & `.md` (Automated Cross-Comparison + LLM Adjudication Queue):** Compares `compact` vs. `light_ifcjson` vs. `strict_ifcjson` across entity coverage, property/quantity fidelity, material/classification preservation, and relation completeness. Every discrepancy is emitted as a structured item with a ready-to-use LLM review prompt so an LLM can assist in diagnosing and refining conversion rules.
2. **Fast Default Geometry Policy (`--geometry none`)**
   - Bounding-box computation (`ifcopenshell.geom`) is **disabled by default** for rapid, low-footprint conversion.
   - Opt-in `--geometry placement` (world origin only) or `--geometry bbox --max-bbox-elements N` for controlled spatial proxies on large files.
3. **Runtime Schema Discovery Manifest (`00_manifest.json`) & Storey Slicing (`storeys_json/`)**
   - Emits IFC schema version (`IFC2X3` / `IFC4` / `IFC4X3`), SI-normalized unit scale, spatial hierarchy tree, discovered `ifc_class` / `Pset_*` / `Qto_*` / material / classification vocabulary, mandatory per-storey JSON slices, and 100% STEP entity coverage accounting ("Nothing Dropped Without Notice").
4. **Structured Markdown Atlas, RAG & Zero-DB BOT Graph**
   - `00_Model_Overview.md` (Mermaid spatial tree + "Not Converted / Abstracted" table), `storeys/*.md`, bilingual EN/DE **Building-Part / Fachplaner** slices (`disciplines/01_Architecture_Architektur.md`, `02_Structural_Tragwerksplanung.md`, `03_MEP_TGA.md`, `04_Interior_Furniture_Moebel.md`, `05_Site_Proxy_Other_Sonstiges.md`), `schedules/` (`spaces.csv`, `elements_summary.csv`, `materials_passport.md`), `<slug>.chunks.jsonl`, and `_graph/{nodes,edges}.csv`.
5. **Vendor-Neutral Parameter Layer (`neutral_params.py`, `--params`)**
   - ISO 23386 / bSDD-aligned vendor-neutral parameter schema (`value`, `unit`, `data_type`, `standard_uri`, `standard_code`, `source: "neutral_injected" | "neutral_override" | "ai_enriched"`, `sync_to_ifc: true | false`).
   - Inject external LCA/carbon, 5D cost, room-book, permit, or AI-enriched parameters from `.json`, `.yaml`, or `.csv` sidecars matching elements by `global_id`, `ifc_class` (including `*StandardCase` subtypes), `storey`, `material`, `type_name`, `discipline`, `tag`, or `name`.
6. **Signature Feature — Bidirectional Reverse Checking & Round-Trip Audit (`roundtrip.py`)**
   - Reconstructs a brand-new, EXPRESS-validated IFC STEP file (`<slug>.reconstructed.ifc`) **solely from the converted JSON** (`00_manifest.json` + `<slug>.compact.json`), then runs a **two-way 11-dimension audit**:
     - **Direction 1 (`original.ifc → reconstructed.ifc`):** EXPRESS schema validation (`ifcopenshell.validate`), schema/units, entities & `GlobalId`s, direct entity attributes (`LongName`, `OverallWidth`, `Description`, `Tag`, etc.), exact spatial containment (`IfcSpace`/storey), `Pset_*`/`Qto_*` (preserving exact `IfcQuantity*` subtypes for non-English quantity names and respecting intentional `neutral_override`s), materials + layer thicknesses + `IfcMaterialProperties`, classifications, systems/zones, types, space boundaries, element assemblies, and voids/fills.
     - **Direction 2 (`compact.json [neutral_parameters] → reconstructed.ifc`):** Verifies that every `sync_to_ifc=True` neutral parameter and override materialized with exact values in `reconstructed.ifc`, that `sync_to_ifc=False` JSON-only parameters did not leak into IFC, and that zero phantom entities exist.
   - Emits `<slug>.roundtrip_audit.json`, `<slug>.roundtrip_audit.md` (`PASS_BIDIRECTIONAL_LOSSLESS` / `PASS_SEMANTIC_LOSSLESS` vs. `NEEDS_CONVERTER_REVIEW`), and `<slug>.roundtrip_errors.jsonl` tagged by `direction`, `stage_to_review`, `diagnosis`, and an LLM review prompt. Disable with `--no-roundtrip-audit`.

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
│   └── models.py                 # Data models and configuration
└── tests/                        # Synthetic IFC2x3 / IFC4 fixtures (fixtures_ifc.py) and tests
```

---

## Data Schema & Output Format

Converting `<model>.ifc` with `-o <out>` writes into `<out>/`:

| Output | Description |
| :--- | :--- |
| `00_manifest.json` | Schema discovery manifest: IFC schema, unit scale, spatial tree, discovered vocabulary and entity coverage |
| `<slug>.compact.json` | AI-Compact flat JSON: element records with spatial path, property sets and quantities with provenance, materials, classifications and relation shortcuts |
| `<slug>.ifcjson.light.json` | Light ifcJSON-4: semantic objects, relationships and property sets, without geometry, presentation and owner history |
| `<slug>.ifcjson.strict.json` | Strict ifcJSON-4: all `IfcRoot` objects with relationships, property sets and owner history; geometry and presentation entities are counted in `omittedEntitySummary` and included only with `--strict-include-geometry` |
| `<slug>.comparison_diff.json`, `.md` | Cross-comparison of the three JSON tracks, with an LLM review queue |
| `storeys_json/*.json` | One JSON slice per storey, plus model-wide and unassigned elements |
| `00_Model_Overview.md`, `storeys/*.md`, `disciplines/*.md`, `schedules/` | Markdown atlas and CSV schedules |
| `<slug>.chunks.jsonl` | RAG chunks |
| `_graph/nodes.csv`, `_graph/edges.csv` | BOT-aligned graph |
| `<slug>.reconstructed.ifc`, `<slug>.roundtrip_audit.json`, `.md`, `<slug>.roundtrip_errors.jsonl` | Round-trip reconstruction and audit |

Property and quantity values keep the units of the source model (for example millimetres); `00_manifest.json` records the model's unit scale.

---

## Quickstart & Usage

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# Convert an IFC file (default: fast --geometry none, dual JSON + comparison diff)
python -m ifc_json path/to/model.ifc -o output/model_out --profile all

# The same with the installed command; --help lists all options
ifc-json path/to/model.ifc -o output/model_out
ifc-json --help

# Run tests (synthetic IFC2x3 & IFC4 fixtures)
pytest

# Benchmark: download the three public models and convert them
python benchmarks/fetch_and_run.py
```

---

## Methodology, Provenance & Privacy

- **Provenance:** every property and quantity in the compact JSON says whether it was set on the element or inherited from its type (`source: "direct" | "type_inherited"`). `00_manifest.json` accounts for every STEP entity, so nothing is dropped without notice.
- **Verification:** the three JSON tracks are compared with each other, and the round-trip audit rebuilds an IFC file from the JSON and compares it with the original. Differences are listed with the converter stage to review; they are never hidden.
- **Benchmarks:** `benchmarks/fetch_and_run.py` downloads the public models FZK-Haus, Duplex Apartment and Schependomlaan into `benchmarks/models/` and writes the results to `benchmarks/output/`. Both folders are git-ignored; neither the models nor the outputs are part of this repository. Their licences and attributions are in [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md).
- **Privacy:** the converter runs locally and makes no network calls; only the benchmark script downloads the public models. It does not call any LLM; the review prompts in the outputs are for you to use. The strict ifcJSON keeps the author and organization records of the source file (`IfcOwnerHistory` with `IfcPerson` and `IfcOrganization`); the light ifcJSON leaves owner history out, and the reconstructed IFC uses a placeholder owner history. Property values (for example COBie contact data) are copied into the outputs as they are. Check the outputs before you share them.

---

## License & Attribution

Licensed under the **[Apache License, Version 2.0](LICENSE)** (`SPDX-License-Identifier: Apache-2.0`).

The converter uses IfcOpenShell (`LGPL-3.0-or-later`), installed separately and used unmodified as a library. The licences of the library, the referenced standards and the benchmark models are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). See [CHANGELOG.md](CHANGELOG.md) for the version history.

---

## Citation, Security & Contributing

- **Citation:** use GitHub's **Cite this repository** button (based on [`CITATION.cff`](CITATION.cff)), or cite via Zenodo Concept DOI [`10.5281/zenodo.24953387`](https://doi.org/10.5281/zenodo.24953387) (version `0.2.0`: [`10.5281/zenodo.24953388`](https://doi.org/10.5281/zenodo.24953388)).
- **Security & privacy reporting:** see [`SECURITY.md`](SECURITY.md).
- **Issues & contributions:** bug reports and pull requests are welcome through GitHub Issues. Please never attach confidential models; reproduce the problem with a synthetic model (see `tests/fixtures_ifc.py`) or a public one. Run `pytest` before opening a pull request.
