# Third-Party Notices & Benchmark Model Attributions

`haparchida-ifc-json` is licensed under the **Apache License 2.0** (see `LICENSE`).
It relies on the open-source libraries and the open standards below. The benchmark models are downloaded on demand and are not redistributed in this repository.

## Runtime Dependencies

- **IfcOpenShell** (`ifcopenshell`) — Direct runtime dependency for reading STEP/IFC files and querying IFC schemas. It is installed separately and imported unmodified as a Python library; no IfcOpenShell code is bundled or modified here, and users can install any compatible version. URL: `https://github.com/IfcOpenShell/IfcOpenShell`; License: `LGPL-3.0-or-later`.

## Optional Dependencies (Not Bundled)

- **PyYAML** (`pyyaml`) — Optional library imported only when loading YAML vendor-neutral parameter sidecar files (`--params *.yaml` / `*.yml`). Installed separately by the user; no code is bundled here. URL: `https://github.com/yaml/pyyaml`; License: `MIT`.
- **pytest** — Used only to run the tests (extra `[dev]`). Installed separately by the user. URL: `https://github.com/pytest-dev/pytest`; License: `MIT`.

## Referenced Open Standards (Not Bundled)

- **IFC (ISO 16739)** — buildingSMART International's open data model. IFC2x3 and IFC4 schemas are read through IfcOpenShell; no schema files are copied into this repository.
- **ifcJSON** — buildingSMART community specification for IFC data in JSON, which the `*.ifcjson.*.json` outputs follow. Referenced only; no files are copied. URL: `https://github.com/buildingsmart-community/ifcJSON`; License: `MIT`.
- **bSDD** (buildingSMART Data Dictionary), **ISO 23386 / ISO 23387** and **W3C BOT** (Building Topology Ontology) — Names and URI patterns only; no dictionary or ontology files are copied.
- **Uniclass 2015, DIN 276, DIN 277, NL-SfB, eBKP-H, CCI, OmniClass, UniFormat, MasterFormat** — Names of classification systems, used to build bSDD URIs. No code tables are included.

## Open Research Benchmark Models (Not Redistributed in Git)

`benchmarks/fetch_and_run.py` downloads these public IFC models into `benchmarks/models/` (git-ignored). Neither the models nor the converted outputs in `benchmarks/output/` are part of this repository.

- **FZK-Haus** (`AC20-FZK-Haus.ifc`, IFC4) — Sample model of the Karlsruhe Institute of Technology (KIT), Institute for Automation and Applied Informatics (IAI), downloaded from the IBPSA Project 1 repository. URL: `https://github.com/ibpsa/project1-wp-2-2-bim/tree/master/IFC_Files/MISC`; License: `BSD-3-Clause-LBNL` (repository licence in `legal.md`).
- **Duplex Apartment** (`Duplex_A_20110907.ifc`, IFC2x3) — Attribution: BSI (2020) "Duplex Apartment Test Files," buildingSMART International. buildingSMART stores the file in Git LFS, so the benchmark downloads it from the public mirror `andyward/XBimDemo`. The four other Duplex models in `docs/test-results.md` (MEP, rooms and spaces, electrical, plumbing) are from the same buildingSMART test files; the benchmark script does not download them. URL: `https://github.com/buildingsmart-community/Community-Sample-Test-Files`; License: `CC-BY-4.0`.
- **Schependomlaan** (`311018_3D_Schependomlaan.ifc`, IFC2x3; upstream file `Design model IFC/IFC Schependomlaan.ifc`) — © the original owners (Hendriks Bouw en Ontwikkeling, ROOT bv, Eindhoven University of Technology). URL: `https://github.com/openBIMstandards/Archive-DataSetSchependomlaan`; DOI: `https://doi.org/10.17605/OSF.IO/NE2YU`; License: `CC-BY-4.0`.
