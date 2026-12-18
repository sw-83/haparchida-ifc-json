# Changelog

All notable changes to this project are documented in this file.

## Unreleased

## 0.4.0 (2026-12-18)

Fixes for wrong room values in the card and the orchestrator's registry, for a crash, and for parameter files that reached the wrong elements.

### Changes that can affect you
- A row of a `--params` CSV file that names no element stops the run with a message. Write `*` in a match column when you mean every element. Before, such a row changed every element, also when only the column name was misspelt or the file came from Excel (see below).
- New verdict `PASS_WITH_OMISSIONS` in the round-trip audit: all compared values match, but the rebuilt IFC file lacks objects or relations of the original. The report lists them by class under `not_rebuilt`, also a georeference (`IfcMapConversion`, `IfcProjectedCRS`), which stays in the compact JSON only. Before, the verdict was `PASS_SEMANTIC_LOSSLESS`. In the benchmark models this concerns the wall connections (`IfcRelConnectsPathElements`) of FZK-Haus, Schependomlaan and Duplex architecture.
- `--geometry bbox` gives the boxes in the coordinates of the building, like `--geometry placement`. Before, each box was in the coordinates of its own element, so two boxes could not be compared.

### Fixed
- `--params` CSV files with a byte order mark, semicolons or tabs, as Excel writes them, are read. Before, the first column could get lost, and with it the match.
- `--params`: `data_type` `string` keeps the text as it is ("007", "12E3"). Without a data type, "007", "+5", "1_000" and "inf" also stay text; a decimal comma ("1,5") stays text as before. A second override of the same property no longer reports the first one as the original IFC value.
- Property sets of a type that share a name are kept apart (`<Name> #<GlobalId>`), on the type and on its elements. Before, only the last one was kept.
- Files in the output folder that the run did not write, for example from an earlier run, are named on the command line and in the manifest (`audit.old_output_files`).
- The round trip also rebuilds references to further storeys (`IfcRelReferencedInSpatialStructure`).
- The default run no longer stops with an error when a model has bounded or table values (`IfcPropertyBoundedValue`, `IfcPropertyTableValue`). The round-trip audit reports them as `NEEDS_CONVERTER_REVIEW`, because the rebuilt IFC file does not keep this kind of value yet.
- A quantity or property with a unit of its own (for example square feet in a metric model) is converted with that unit: `si_value` is now written for it, and `space.area_m2` in the card is right. A unit that cannot be converted gives no area.
- `space.role` in the card reads the object type of the room ("HVAC plenum" is an `mep_space`). Property sets of the IFC standard such as `Pset_SpaceThermalRequirements` no longer turn an ordinary room into an `mep_space`.

### Changed
- New shared contract kit (`c78d70ba213d`): levels such as "Haus 2 OG 3", numbers such as `1'234.50` and dates with a time zone are read correctly, two numbers next to each other are no longer joined, and e-mail addresses with umlauts count as private. The card format is the same.

## 0.3.0 (2026-12-15)

### Changes that can affect you
- Compact JSON follows the IFC structure and leaves nothing out (`format_version` `0.2.0`): it holds the project, every `IfcProduct` (with ports, annotations, grids and proxies), every `IfcGroup` and every `IfcTypeObject`. Each record lists all attributes of its IFC class; unset ones are `null`, and references are `{ifc_class, global_id, step_id}`. No field was removed, but the file is larger: 18 to 47 % in the three benchmark models. `format_version` in `00_manifest.json` also moves from `0.1.0` to `0.2.0`.
- Property sets that share a name on one element are never merged. Each copy is kept under `"<Name> #<GlobalId>"`, and `duplicate_property_sets` shows what differs. Before, the second set overwrote the first.
- The round-trip audit is stricter: it also checks units, the IFC type of every property value, and ports.

### Added
- `<slug>.card.json` (`haparchida.card/1`) for `haparchida-aec-orchestrator`: model, georeference, IFC 4.3 facilities, storeys and spaces with their evidence. The card format is defined by a pinned, byte-identical copy of the contract kit from `haparchida-aec-orchestrator`.
- `--context <registry.json>`: reads the orchestrator's registry and adds `context_fills` and `cross_checks`; observed values are never changed.
- `--generated-at` and `SOURCE_DATE_EPOCH` for repeatable output, a `producer` record, and the field `ifc_schema`.
- `si_value` and `si_unit` next to the raw value of quantities and measures, and the IFC measure type of each property (`ifc_measure_type`).
- Georeferencing (`IfcProjectedCRS`, `IfcMapConversion`) with its map unit, `IfcSpatialZone`, and elements referenced across storeys.
- Ports: `nested_in`, `connected_to` and `has_ports`, also rebuilt and audited in the round-trip.
- `bsdd_uri` and `bsdd_domain` for common classification systems. The URIs are built from the system and code, offline; they are not looked up.
- `benchmarks/fetch_and_run.py`: `--models-dir`, `--output-dir`, `--report-dir` and `--only <id>`.
- `docs/test-results.md` (a recorded run on seven public models), `docs/standards-and-testing.md` (what is and is not tested) and `docs/reference.md`.

### Changed
- The README has the same shape as in the other `haparchida-*` repositories.

### Fixed
- `IfcBuildingSystem` is classified by its `PredefinedType` (for example fenestration as architecture), not always as MEP.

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
