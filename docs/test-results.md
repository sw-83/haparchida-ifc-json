# haparchida-ifc-json: test results on open building models

This page records a test run of `haparchida-ifc-json` on three openly licensed buildings. It lists what was run, what came out, and what the run does not show. The models and the outputs are not part of this repository.

- **Date:** 2026-12-15 with the release code (earlier runs on 2026-12-11 and 2026-12-13)
- **Version:** `haparchida-ifc-json` 0.3.0
- **Repeated:** 2026-12-16 with the release code of 0.4.0; every run ended with the expected exit code. Three models now have the verdict `PASS_WITH_OMISSIONS`; see "Limits" below. The tables are from the run with 0.3.0.
- **Environment:** macOS 27.2, Python 3.13.11, IfcOpenShell 0.9.0.post1. One run per model; the times are wall-clock times on one laptop and only show the order of magnitude.

## Datasets

| Building | Files used | Licence | Attribution |
| :--- | :--- | :--- | :--- |
| Duplex Apartment | 5 IFC2x3 models: architecture, MEP, rooms and spaces, electrical, plumbing | CC BY 4.0 | BSI (2020) "Duplex Apartment Test Files," buildingSMART International. <https://github.com/buildingsmart-community/Community-Sample-Test-Files> |
| Schependomlaan | design model IFC2x3 | CC BY 4.0 | Schependomlaan dataset, TU Eindhoven, DOI [10.17605/OSF.IO/NE2YU](https://doi.org/10.17605/OSF.IO/NE2YU). <https://github.com/openBIMstandards/Archive-DataSetSchependomlaan> |
| FZK-Haus | `AC20-FZK-Haus.ifc` (IFC4) | BSD-3-Clause-LBNL | KIT IAI sample model, from the IBPSA Project 1 repository. <https://github.com/ibpsa/project1-wp-2-2-bim> |

The files were used unchanged. Details are in [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md).

## How to repeat it

```bash
# one model, all outputs (default options)
ifc-json path/to/Duplex_A_20110907.ifc -o out/Duplex_A_20110907 --json

# the three benchmark models, with models, outputs and reports outside the repository
python benchmarks/fetch_and_run.py --models-dir ~/ifc-models --output-dir ~/ifc-out --report-dir ~/ifc-out
```

## Results: default run per model

Default options: `--profile all --geometry none`, comparison, storey slices, Markdown, RAG chunks, graph and round-trip audit all on.

| Model | Schema | IFC size | STEP entities | Compact objects | Compact JSON | Storeys | RAG chunks | Property match | Round-trip verdict | Schema errors | Time |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- | ---: | ---: |
| Duplex architecture | IFC2X3 | 2.4 MB | 38,898 | 333 | 2.3 MB | 5 | 77 | 100 % | `PASS_SEMANTIC_LOSSLESS` (0.4.0: `PASS_WITH_OMISSIONS`) | 0 | 4.0 s |
| Duplex electrical | IFC2X3 | 1.6 MB | 30,554 | 126 | 1.4 MB | 4 | 40 | 100 % | `PASS_SEMANTIC_LOSSLESS` | 0 | 1.8 s |
| Duplex MEP | IFC2X3 | 17.9 MB | 311,480 | 1,487 | 9.8 MB | 4 | 163 | 100 % | `PASS_SEMANTIC_LOSSLESS` | 0 | 14.6 s |
| Duplex rooms and spaces | IFC2X3 | 8.8 MB | 155,212 | 585 | 5.0 MB | 4 | 103 | 100 % | `PASS_SEMANTIC_LOSSLESS` | 0 | 7.6 s |
| Duplex plumbing | IFC2X3 | 31.6 MB | 566,909 | 1,548 | 9.0 MB | 4 | 88 | 100 % | `PASS_SEMANTIC_LOSSLESS` | 0 | 12.0 s |
| Schependomlaan | IFC2X3 | 49.3 MB | 714,485 | 4,010 | 61.9 MB | 7 | 531 | 100 % | `PASS_SEMANTIC_LOSSLESS` (0.4.0: `PASS_WITH_OMISSIONS`) | 0 | 57.2 s |
| FZK-Haus | IFC4 | 2.5 MB | 44,249 | 146 | 1.5 MB | 3 | 46 | 100 % | `PASS_SEMANTIC_LOSSLESS` (0.4.0: `PASS_WITH_OMISSIONS`) | 0 | 2.3 s |

`coverage_conserved` was `true` for all seven models: every STEP entity is counted in one coverage bucket of `00_manifest.json`.

"Compact objects" counts the objects in the compact JSON (format 0.2.0): the project, every product (spatial elements, elements, ports, annotations), every group and every type object. The comparison found 0 differences between the JSON tracks in all seven models. In FZK-Haus the compact JSON holds 14 `IfcAnnotation` objects that the strict ifcJSON leaves out by default, because it treats annotations as presentation entities.

## Results: options

All options were run on the Duplex architecture model. Every run ended with exit code 0.

| Options | Result |
| :--- | :--- |
| `--profile compact`, `--profile light`, `--profile strict` | one JSON track each (with Markdown, chunks and graph); the round-trip audit runs with `compact` |
| `--geometry placement`, `--geometry bbox --max-bbox-elements 50` | placements; or 50 bounding boxes computed and 245 elements over the cap recorded in the manifest |
| `--profile strict --strict-include-geometry` | strict ifcJSON with geometry entities |
| `--no-compare --no-slice-storeys --no-markdown --no-rag --no-graph --no-roundtrip-audit` | JSON tracks only, no verdict |
| `--max-chunk-tokens 300` | 112 RAG chunks instead of 77 |
| `--params params.json`, `--params params.yaml` | neutral parameters applied; verdict `PASS_BIDIRECTIONAL_LOSSLESS` |
| `--version` | prints the version |
| a missing input file | exit code 2 with a message |

The benchmark script `benchmarks/fetch_and_run.py` was also run with `--models-dir`, `--output-dir`, `--report-dir` and `--only` (automated test `test_benchmark_script_writes_only_into_the_given_folders`).

## MEP ports and property sets with the same name

The two MEP models of the Duplex show what changed after the first run (2026-12-11).

- **Ports.** The plumbing model has 970 `IfcDistributionPort` objects. In the first run the compact JSON left them out, and the comparison listed each one as `missing_entity_in_compact`. The compact JSON now holds every port with its host element (`nested_in`) and the port it connects to (`connected_to`). The rebuilt IFC has the same 970 port-to-element relations and 485 port connections as the source.
- **Property sets with the same name.** Revit 2013 exports often attach two property sets with the same name to one element. The compact JSON keeps each copy under `"<Name> #<GlobalId>"` instead of letting one replace the other, and lists them in the element's `duplicate_property_sets` and in the manifest under `audit.duplicate_property_sets`. Whether two such sets mean the same thing is left to a person.

| Model | Names that repeat on one element | Elements affected | Elements where one property has different values |
| :--- | ---: | ---: | ---: |
| Duplex electrical | 7 | up to 103 per name | 0 (the copies share no property) |
| Duplex plumbing | 7 | up to 498 per name | 225 (all in `Mechanical`, for example `Loss Method` 5 and 1) |

In the first run these 225 fittings gave 147 `value_mismatch` warnings in the plumbing comparison; with the copies kept apart there are none.

## Defects found and fixed in the earlier runs

The rerun of 2026-12-13 of the round-trip audit on the electrical and plumbing models failed the EXPRESS rules at first. Three causes were fixed, each with an automated test in `tests/test_compact_structure.py`:

- The rebuilt IFC created one property set per element even when the source shared one set between several elements, which gave duplicate GlobalIds (rule `IfcRoot.UR1`). Shared sets are now created once and reused.
- In IFC2x3 a property set may belong to only one `IfcRelDefinesByProperties`. A reused set now joins the existing relation.
- An empty list in the source (for example `RepresentationMaps ()`) was written back as an empty aggregate that the schema does not allow. Empty lists are now skipped, as unset attributes are.

## Limits

- One run on one machine (macOS). Windows and Linux were not tested in this run.
- Times include the comparison and the round-trip audit; a run with `--no-compare --no-roundtrip-audit` is faster.
- **Repeated with 0.4.0 on 2026-12-16** (the seven models, default options): apart from the version, the compact JSON, cards, chunks and graphs are the same as with 0.3.0. The audit now also looks for objects and relations that the rebuilt file lacks. Duplex architecture (82), FZK-Haus (16) and Schependomlaan (635) miss their wall connections (`IfcRelConnectsPathElements`), so their verdict is `PASS_WITH_OMISSIONS`. The other four stay `PASS_SEMANTIC_LOSSLESS`.
- `PASS_SEMANTIC_LOSSLESS` means the semantic content round-trips; geometry is abstracted with `--geometry none` and is not part of that verdict.
- Three buildings from three authoring tools are a small sample. Other exporters can produce structures that this run did not meet.
