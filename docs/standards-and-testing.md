# Supported Standards and Test Coverage

This document describes how **`haparchida-ifc-json`** relates to European, international, and national AEC digitalisation standards, what has been verified through automated tests and public IFC benchmark models, and what has **not** yet been tested.

"Supported" means that the tool reads, writes or checks data of this kind. It is not a claim of conformance, certification or legal compliance.

## 1. European & International Standards Supported

| Standard / Regulation | Scope in `haparchida-ifc-json` | Status |
| :--- | :--- | :--- |
| **ISO 16739-1** (IFC2x3, IFC4; IFC4.3 not tested) | Parses STEP IFC models via unmodified `IfcOpenShell` into `00_manifest.json`, AI-compact flat JSON (`ifc.compact/1`), light/strict `ifcJSON-4`, storey slices, Markdown Atlas, and RAG chunks; accounts for 100% of STEP entities. | Supported (IFC4.3: not tested) |
| **buildingSMART ifcJSON-4** | Emits both `light` and `strict` ifcJSON-4 profiles alongside AI-compact JSON and cross-compares all three tracks (`comparison_diff.{json,md}`). | Supported |
| **ISO 23386 / ISO 23387 & bSDD** | Supports vendor-neutral parameter injection/overrides (`--params`) with bidirectional round-trip verification, and maps classification references offline to canonical **bSDD** URIs (`https://identifier.buildingsmart.org/uri/...`). | Supported |
| **Georeferencing (`LoGeoRef20` / `LoGeoRef50`)** | Extracts `IfcProjectedCRS`, `IfcMapConversion` (`Eastings`, `Northings`, `OrthogonalHeight`), and `IfcSite` (`RefLatitude`, `RefLongitude`, `RefElevation`) into `manifest["georeferencing"]` and `geo.*` card claims. | Supported |
| **W3C BOT (Building Topology Ontology)** | Exports zero-DB BOT-aligned `_graph/nodes.csv` & `_graph/edges.csv` (`Site` → `Building` → `Storey` → `Space` → `Element`). | Supported |
| **ISO 19650-2** (Container & Card Provenance) | Emits native `<slug>.card.json` (`haparchida.card/1`) with `source.sha256`, `model.ifc_schema`, `space.role` (`architectural_room` vs `mep_space`), `building.id` / `facility.id`, and reads `--context` non-destructively. | Supported |
| **SI Unit Normalization (ISO 80000)** | Attaches `si_value` and `si_unit` (`m`, `m2`, `m3`) next to raw model units without replacing raw values needed for lossless IFC round-trip. | Supported |

## 2. National Classification Systems Supported

| Jurisdiction | National Standard / Classification | What `haparchida-ifc-json` provides |
| :--- | :--- | :--- |
| **Germany (DE)** | **DIN 276**, **DIN 277**, **Fachplaner disciplines**, **DHHN2016** | Offline bSDD URI mapping for `DIN 276` & `DIN 277`; bilingual EN/DE discipline slices (`ARC`, `STR`/`TWP`, `MEP`/`TGA`); `Qto_SpaceBaseQuantities` Net/Gross floor area basis preserved. |
| **United Kingdom (UK)** | **Uniclass 2015** (`EF`, `Ss`, `Pr`, `SL`, `En`, …) | Offline bSDD URI mapping (`nbs/uniclass2015`) including automatic Uniclass code-pattern detection. |
| **Switzerland (CH)** | **eBKP-H (SN 506 511)** | Offline bSDD URI mapping (`crb/ebkp-h`). |
| **Netherlands (NL)** | **NL-SfB** | Offline bSDD URI mapping (`digigo/nlsfb`). |
| **Pan-European / International** | **CCI (ISO 81346-12)**, **OmniClass**, **UniFormat**, **MasterFormat** | Offline bSDD URI mappings (`cci/cci`, `csi/omniclass`, `csi/uniformat`, `csi/masterformat`). |

## 3. What Has Been Tested (Verified)

| Area | Verification Method | Result |
| :--- | :--- | :--- |
| **Public IFC Benchmark Models** | Full pipeline + 11-dimension bidirectional round-trip audit on **FZK-Haus** (IFC4), **Duplex Apartment** (5 discipline models, IFC2x3), and **Schependomlaan** (IFC2x3, mm model units). | Verified (`7/7` models with `0` comparison diffs and `0` differing values; four are `PASS_SEMANTIC_LOSSLESS`, three `PASS_WITH_OMISSIONS` because wall connections are not kept) |
| **Vendor-Neutral Parameters (`--params`)** | Round-trip verification of `sync_to_ifc: true` and JSON-only parameter isolation (`PASS_BIDIRECTIONAL_LOSSLESS`). | Covered by the automated tests |
| **Duplicate Property Sets & Ports** | Revit-style duplicate same-name property sets kept apart (`<Name> #<GlobalId>`); `IfcDistributionPort` and `IfcRelConnectsPorts` round-trip (`970/970` ports on Duplex). | Verified |
| **bSDD URI Mapping, Georeferencing & Native Cards** | Unit tests for 4 of the 9 classification systems (Uniclass 2015, DIN 276, NL-SfB, eBKP-H), `IfcProjectedCRS`/`IfcMapConversion`, native `<slug>.card.json`, and `--context` feedback loop. | Verified |

## 4. What Has NOT Been Tested / Known Limitations

| Area | Status | Notes / Risk |
| :--- | :--- | :--- |
| **IFC 4.3 Infrastructure Models** | Not tested | `IfcFacility`/`IfcBridge`/`IfcRoad`/`IfcRailway` are handled in the code, but no automated test and no real IFC 4.3 file covers them yet. |
| **Live bSDD GraphQL / REST API Lookup** | Intentionally offline | bSDD URI construction is deterministic and offline-only; it does not query the live bSDD API to verify whether a specific class code exists in a given dictionary version. |
| **Exact 3D Geometry (B-Rep / Swept Solids) Round-Trip** | Out of scope by design | Round-trip audit verifies semantic structure, attributes, Psets/Qtos, materials, ports, classifications, and relations — not exact 3D geometric mesh fidelity. |
| **Imperial-Unit IFC Models (Feet / Inches)** | Conversion math implemented, limited real-file testing | `SQUARE_FOOT` / `FOOT` scale factors are unit-tested, but real-building benchmarks so far are metric (`m` and `mm`). |
| **Windows & Linux Runtime Execution** | Developed & tested on macOS | Python code is portable, but tests with `IfcOpenShell` have only been executed on macOS. |
