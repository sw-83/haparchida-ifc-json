# Benchmark Report (Dual JSON, Storey Slicing, Disciplines, RAG, BOT Graph & Reverse Round-Trip Audit)

Tested with `--profile all --geometry none` (fast default, no bounding boxes) + built-in `ifcopenshell.validate` EXPRESS schema check.

| Model | Schema | Raw IFC | AI-Compact JSON | Time (s) | Semantic | Slices | RAG Chunks | Graph (N / E) | Forward Diffs | Reverse Round-Trip Verdict | Schema Errors |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- | ---: |
| FZK-Haus (Single-Family Pitched-Roof House) | `IFC4` | 2,526,544 B | 1,520,935 B | 1.749s | 146 | 3 | 46 | 153 / 395 | 0 (100.0%) | `PASS_SEMANTIC_LOSSLESS` (0 errs) | 0 |
| Duplex Apartment (Multi-Unit Residential + COBie) | `IFC2X3` | 2,380,763 B | 2,268,597 B | 3.143s | 333 | 5 | 77 | 351 / 901 | 0 (100.0%) | `PASS_SEMANTIC_LOSSLESS` (0 errs) | 0 |
| Schependomlaan (Multi-Family Apartment Project) | `IFC2X3` | 49,286,967 B | 61,929,138 B | 57.488s | 4,010 | 7 | 531 | 4,117 / 15,625 | 0 (100.0%) | `PASS_SEMANTIC_LOSSLESS` (0 errs) | 0 |
