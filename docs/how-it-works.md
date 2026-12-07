# How haparchida-ifc-json works

This page explains what happens between an IFC model and the files that `ifc-json` writes. The picture is the quick overview; the sections after it show the order of the steps, the three JSON tracks and vendor-neutral parameters, and how the bidirectional round-trip audit checks the result.

![Overview of haparchida-ifc-json: an IFC model is parsed with optional vendor-neutral parameter rules, elements are classified by discipline and sliced by storey, three JSON tracks and a manifest are written and compared, a Markdown atlas, RAG chunks and a graph follow, and a bidirectional round-trip audit rebuilds an IFC from the JSON and checks both native IFC preservation and neutral parameter sync.](overview.svg)

Vector version: [overview.svg](overview.svg). Raster version: [overview.png](overview.png) (2400 × 1428 pixels).

> **Reading the picture:** solid blue steps run by default (most can be switched off with the flag shown), dashed blue boxes are optional (`--params`), and dotted boxes are planned. Everything except the planned parts exists in version 0.2.0.

---

## 1. The steps in order

```mermaid
flowchart TD
    A["IFC file"] --> B["1 Open and parse (IfcOpenShell)<br/>schema, units, spatial tree, attributes,<br/>Psets/Qtos, materials, docs"]
    P["Neutral parameters<br/>--params .json|.yaml|.csv<br/>(optional)"] -.-> C
    B --> C["2 Classify disciplines,<br/>apply neutral parameters, slice by storey"]
    C --> D["3 Write the JSON tracks<br/>compact, light ifcJSON, strict ifcJSON, manifest"]
    D --> E["4 Compare the tracks"]
    E --> F["5 Atlas, chunks, graph"]
    F --> G["6 Bidirectional round-trip audit"]
    G --> H{"any difference?"}
    H -- no --> I["PASS_SEMANTIC_LOSSLESS<br/>or PASS_BIDIRECTIONAL_LOSSLESS"]
    H -- yes --> J["NEEDS_CONVERTER_REVIEW<br/>each difference is listed"]
```

1. **Open and parse.** IfcOpenShell reads the file. The converter records the IFC schema, the unit scale, the spatial tree (including `IfcProject` property sets), direct entity attributes (`LongName`, `OverallWidth`, `OperationType`, `CompositionType`, and similar), property sets and quantities (including `IfcPreDefinedPropertySet`, exact `IfcQuantity*` subtypes, and per-property units), materials with layer thicknesses and `IfcMaterialProperties`, classifications, document links, and one record per element. Geometry is off by default (`--geometry none`); `placement` adds each element's world origin and `bbox` adds bounding boxes for up to `--max-bbox-elements` elements (500 by default).
2. **Classify, inject neutral parameters, and slice.** Each element gets a discipline (Fachplaner bucket). If `--params <file.json|.yaml|.csv>` is given, vendor-neutral parameters and intentional overrides are matched and attached to elements (`neutral_parameters`). Then one JSON slice per storey is written to `storeys_json/`, plus a slice for model-wide and unassigned elements.
3. **Write the JSON tracks.** See section 2.
4. **Compare the tracks.** The three tracks are compared for entity coverage, properties and quantities (recognizing intentional `neutral_override` entries via `original_ifc_value`), materials and classifications, and relations. Every difference gets a structured entry with a review prompt that you can give to an LLM. The converter itself never calls one.
5. **Atlas, chunks, graph.** A Markdown atlas (overview with a Mermaid spatial tree, one file per storey, bilingual EN/DE discipline files, schedules), RAG chunks (including neutral parameters), and a BOT-aligned graph as two CSV files.
6. **Bidirectional round-trip audit.** See section 3. The manifest is then rewritten with the final chunk, graph and audit counts.

---

## 2. The three JSON tracks and neutral parameters

| Track | Keeps | Leaves out | Use it for |
|---|---|---|---|
| **Compact** (`<slug>.compact.json`) | One flat record per element: spatial path, direct attributes, direct and type-inherited property sets and quantities (with exact `ifc_quantity_type`, per-property units, and `direct` / `type_inherited` / `neutral_override` provenance), materials (with layer thicknesses and `IfcMaterialProperties`), classifications, documents, relation shortcuts (`fills_opening`, `hosted_by`, `bounds_spaces`, `decomposes_parent`), and optional `neutral_parameters` | Raw geometry (only an origin or bounding box if you ask for it with `--geometry`) | AI, search and parameter enrichment; the round-trip audit rebuilds the IFC from this track |
| **Light ifcJSON-4** (`<slug>.ifcjson.light.json`) | Semantic objects, relationships and property sets | Geometry, presentation and owner history | A smaller ifcJSON for tools and prompts |
| **Strict ifcJSON-4** (`<slug>.ifcjson.strict.json`) | All `IfcRoot` objects with relationships, property sets and owner history | Geometry and presentation entities, unless you pass `--strict-include-geometry`; they are counted in `omittedEntitySummary` | A faithful reference to compare the other tracks with |

`00_manifest.json` accounts for every STEP entity of the source file, so nothing is dropped without notice. Property and quantity values keep the units of the source model; the manifest records the model's unit scale, material properties, and any applied neutral parameter catalog.

**Vendor-neutral parameters (`--params`).** External or non-IFC parameters (such as LCA carbon values, 5D costs, room-book rules, or AI review notes) can be supplied in a `.json`, `.yaml`, or `.csv` sidecar using an ISO 23386 / bSDD-aligned entry (`value`, `unit`, `data_type`, `standard_uri`, `standard_code`, `source`, `sync_to_ifc`). Rules match elements by `global_id`, `ifc_class` (including `*StandardCase` / `*ElementedCase` subtypes), `storey`, `material`, `type_name`, `discipline`, `tag`, or `name`. Entries with `sync_to_ifc: true` are written into `IfcPropertySet` on rebuild (and overrides record `original_ifc_value`); entries with `sync_to_ifc: false` stay in JSON, Markdown and RAG chunks without entering the IFC file.

---

## 3. The bidirectional round-trip audit

The audit answers two questions: does the JSON still contain what the converter extracted from the IFC model, and do vendor-neutral additions or overrides behave as declared when rebuilt back to IFC? It rebuilds an IFC file from the JSON alone, runs `ifcopenshell.validate`, and compares both directions.

```mermaid
flowchart TD
    J["00_manifest.json and the compact JSON<br/>(+ optional neutral_parameters;<br/>the original IFC is not used to rebuild)"] --> R["Rebuild a new IFC file<br/>slug.reconstructed.ifc"]
    R --> V["EXPRESS schema validation<br/>(ifcopenshell.validate)"]
    V --> C["Bidirectional audit<br/>(11 dimensions)"]
    O["Original IFC"] --> C
    J --> C
    C --> D1["Direction 1 (IFC → JSON → IFC)<br/>schema & units, entities & GlobalIds,<br/>direct attributes, IfcSpace/storey containment,<br/>Psets/Qtos (override-aware), materials & thicknesses,<br/>IfcMaterialProperties, classifications,<br/>types, groups, boundaries, assemblies, voids & fills"]
    C --> D2["Direction 2 (Neutral JSON → IFC)<br/>sync_to_ifc=true parameters & overrides present,<br/>sync_to_ifc=false parameters isolated (no leak),<br/>zero phantom entities"]
    D1 --> E{"any difference?"}
    D2 --> E
    E -- no --> P["PASS_SEMANTIC_LOSSLESS (native)<br/>or PASS_BIDIRECTIONAL_LOSSLESS (with neutral params)"]
    E -- yes --> N["verdict NEEDS_CONVERTER_REVIEW"]
    N --> L["each difference goes to slug.roundtrip_errors.jsonl<br/>with direction, stage_to_review, diagnosis<br/>and a prompt you can give to an LLM"]
```

Here `slug` is the file name of the model without `.ifc`. The report is also written as `slug.roundtrip_audit.json` and `slug.roundtrip_audit.md`. Switch the audit off with `--no-roundtrip-audit` if you only need the fast forward export.

What a pass means: the reconstructed IFC passes EXPRESS schema validation, every semantic element, attribute, container, property, quantity, material, thickness, classification and relation modeled by the converter survives the trip, and every declared neutral parameter either syncs into IFC or stays isolated in JSON as configured. It does not check geometry. The reconstructed file also uses a placeholder owner history instead of the original one.

The public models in `benchmarks/BENCHMARK_REPORT.md` (FZK-Haus, Duplex Apartment, Schependomlaan) pass with 0 EXPRESS schema errors and 0 recorded discrepancies.

---

## 4. Which file to open first

| You want | Open |
|---|---|
| A readable summary of the model | `00_Model_Overview.md` |
| The data for AI and search | `<slug>.compact.json` and `<slug>.chunks.jsonl` |
| What the converter found and dropped | `00_manifest.json` |
| Whether the tracks agree | `<slug>.comparison_diff.md` |
| Whether native IFC and neutral parameters round-trip cleanly | `<slug>.roundtrip_audit.md` |

The full list of outputs is in the [README](../README.md#data-schema--output-format).

---

## 5. How it fits the haparchida series

`haparchida-ifc-json` is a standalone repository and does not import code from its siblings. Today it works on its own. Two things are planned, both through the `haparchida-aec-orchestrator` hub, which is not released yet: a card file per model that lists its storeys, their elevations and its rooms, and a `--context` option that reads a project registry back.
