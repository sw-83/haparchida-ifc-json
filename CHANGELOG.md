# Changelog

All notable changes to this project are documented in this file.

## Unreleased

### Added
- Recorded Zenodo Concept DOI (`10.5281/zenodo.24953387`) and version `0.2.0` DOI (`10.5281/zenodo.24953388`) in `CITATION.cff` and `README.md`.

## 0.2.0 (2026-12-07)

Expanded native IFC parameter coverage, added a vendor-neutral parameter layer (`neutral_params.py` + `--params`), and upgraded reverse checking into an 11-dimension **bidirectional audit**. Passes 17 automated tests on synthetic IFC2x3 and IFC4 models and verified on FZK-Haus (`IFC4`) and Duplex Apartment (`IFC2X3`).

### Added
- **Vendor-neutral parameter layer (`ifc_json/neutral_params.py`, CLI `--params <file.json|.yaml|.csv>`):** ISO 23386 / bSDD-aligned parameter injection and intentional override support (`neutral_injected`, `neutral_override`, `ai_enriched`, `sync_to_ifc: true|false`) matching elements by `global_id`, `ifc_class` (including `*StandardCase` subtypes), `storey`, `material`, `type_name`, `discipline`, `tag`, or `name`. Surfaced in compact JSON, `00_manifest.json`, Markdown tables, and RAG chunks.
- **Complete native IFC parameter extraction (`ifc_json/parser.py`):** Preserves exact `ifc_quantity_type` (`IfcQuantityArea`, `IfcQuantityVolume`, etc., fixing non-English quantity names such as German `Bruttofläche` / `Rauminhalt`), per-property `unit` & `ifc_property_type`, material-level properties (`IfcMaterialProperties` / `IfcExtendedMaterialProperties`), document associations (`IfcRelAssociatesDocument`), and `IfcProject`-level property/quantity sets.
- **11-dimension bidirectional reverse audit (`ifc_json/roundtrip.py`):**
  - Direction 1 (`original.ifc -> reconstructed.ifc`): now also audits direct entity attributes (`Name`, `Description`, `Tag`, `LongName`, `OverallWidth`, etc.), material layer thicknesses, `IfcMaterialProperties`, classifications, systems/zones, type links, and space boundaries, while respecting intentional `neutral_override`s.
  - Direction 2 (`compact.json [neutral_parameters] -> reconstructed.ifc`): verifies every `sync_to_ifc=True` neutral parameter/override materialized accurately in `reconstructed.ifc`, verifies `sync_to_ifc=False` parameters do not leak into IFC, and checks for zero phantom entities (`PASS_BIDIRECTIONAL_LOSSLESS`).
- New test suite `tests/test_neutral_and_bidirectional.py` (5 tests covering JSON/YAML/CSV injection, overrides, non-English quantities, `IfcMaterialProperties`, and both-direction fault injection).

## 0.1.0 (2026-12-07)

First public release. It passes 12 automated tests on synthetic IFC2x3 and IFC4 models with Python 3.13 on macOS. Three public IFC models (FZK-Haus IFC4, Duplex Apartment IFC2X3, Schependomlaan IFC2X3) convert with 0 schema errors and rebuild with the round-trip verdict `PASS_SEMANTIC_LOSSLESS` (see `benchmarks/BENCHMARK_REPORT.md`). It has not been tested on Windows or Linux yet.

### Added
- Command-line interface `ifc-json` (also `python -m ifc_json`) with output profiles (`--profile all|compact|light|strict`), geometry modes (`--geometry none|placement|bbox`, `--max-bbox-elements`) and switches for each output.
- AI-Compact flat JSON (`<slug>.compact.json`): element records with spatial path, direct and type-inherited property sets and quantities with their source, materials, classifications and relation shortcuts (`fills_opening`, `hosted_by_wall`, `bounds_spaces`).
- Light and strict ifcJSON-4 (`<slug>.ifcjson.light.json`, `<slug>.ifcjson.strict.json`). Omitted entities are counted in `omittedEntitySummary`.
- Cross-comparison of the three JSON tracks (`<slug>.comparison_diff.json` and `.md`) with a review prompt for each difference.
- Schema discovery manifest (`00_manifest.json`): IFC schema, unit scale, spatial tree, discovered vocabulary and an account of every STEP entity.
- Storey slices (`storeys_json/`), a Markdown atlas (model overview, storeys, bilingual EN/DE discipline files, schedules), RAG chunks (`<slug>.chunks.jsonl`) and a BOT-aligned graph (`_graph/nodes.csv`, `edges.csv`).
- Round-trip audit: rebuilds an IFC file from the JSON alone (`<slug>.reconstructed.ifc`) and compares it with the original in six dimensions (schema and units, entities and GlobalIds, storey containment, properties, materials, voids and fills). Results go to `<slug>.roundtrip_audit.json`, `.md` and `<slug>.roundtrip_errors.jsonl`; `--no-roundtrip-audit` switches it off.
- Benchmark script (`benchmarks/fetch_and_run.py`) that downloads the three public models and converts them. The models are not included in this repository.
- Documentation: `docs/how-it-works.md` with flowcharts and a one-page overview picture (`docs/overview.svg`, `docs/overview.png`).
