# SPDX-License-Identifier: Apache-2.0
"""Fetch open, cite-acceptable research IFC benchmark models and run the converter on them.

Models are downloaded into benchmarks/models/ (git-ignored) and NEVER committed to git.
See THIRD_PARTY_NOTICES.md for exact attribution & licenses.

Options (all optional; the defaults keep everything under benchmarks/):
  --models-dir DIR   where the IFC models are read from or downloaded to
  --output-dir DIR   where the per-model conversion outputs are written
  --report-dir DIR   where benchmark_results.json and BENCHMARK_REPORT.md are written
  --only ID [ID ...] run only these benchmark ids (fzk_haus, duplex, schependomlaan)
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path
from typing import Any

# Allow running directly as a script from repo root
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from ifc_json import ConversionConfig, convert_ifc

BENCHMARKS: list[dict[str, str]] = [
    {
        "id": "fzk_haus",
        "name": "FZK-Haus (Single-Family Pitched-Roof House)",
        "filename": "AC20-FZK-Haus.ifc",
        "schema_expected": "IFC4",
        "license": "BSD-3-Clause-LBNL (IBPSA Project 1 repository; model by KIT IAI)",
        "url": "https://raw.githubusercontent.com/ibpsa/project1-wp-2-2-bim/master/IFC_Files/MISC/AC20-FZK-Haus.ifc",
    },
    {
        "id": "duplex",
        "name": "Duplex Apartment (Multi-Unit Residential + COBie)",
        "filename": "Duplex_A_20110907.ifc",
        "schema_expected": "IFC2X3",
        "license": "CC-BY-4.0 (BSI (2020) \"Duplex Apartment Test Files,\" buildingSMART International)",
        "url": "https://raw.githubusercontent.com/andyward/XBimDemo/master/Xbim.TestApp/Duplex_A_20110907.ifc",
    },
    {
        "id": "schependomlaan",
        "name": "Schependomlaan (Multi-Family Apartment Project)",
        "filename": "311018_3D_Schependomlaan.ifc",
        "schema_expected": "IFC2X3",
        "license": "CC-BY-4.0 (original owners: Hendriks Bouw en Ontwikkeling, ROOT bv, TU Eindhoven)",
        "url": "https://raw.githubusercontent.com/openBIMstandards/Archive-DataSetSchependomlaan/master/Design%20model%20IFC/IFC%20Schependomlaan.ifc",
    },
]


def download_if_missing(item: dict[str, str], models_dir: Path) -> Path | None:
    models_dir.mkdir(parents=True, exist_ok=True)
    dest = models_dir / item["filename"]
    if dest.is_file() and dest.stat().st_size > 1024:
        return dest
    print(f"Downloading {item['id']} from {item['url']} ...")
    try:
        req = urllib.request.Request(item["url"], headers={"User-Agent": "haparchida-ifc-json-benchmark/0.1"})
        with urllib.request.urlopen(req, timeout=45) as resp:
            data = resp.read()
        if len(data) < 512 or b"ISO-10303-21" not in data[:4096]:
            print(f"  WARN: downloaded file for {item['id']} does not look like an IFC STEP file.")
            return None
        dest.write_bytes(data)
        print(f"  Saved {dest.name} ({len(data):,} bytes)")
        return dest
    except Exception as exc:
        print(f"  FAILED to download {item['id']}: {exc}")
        return None


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Download the public benchmark IFC models and convert them.")
    parser.add_argument("--models-dir", type=Path, default=REPO_ROOT / "benchmarks" / "models",
                        help="Folder the IFC models are read from or downloaded to (default: benchmarks/models).")
    parser.add_argument("--output-dir", type=Path, default=REPO_ROOT / "benchmarks" / "output",
                        help="Folder for the per-model conversion outputs (default: benchmarks/output).")
    parser.add_argument("--report-dir", type=Path, default=REPO_ROOT / "benchmarks",
                        help="Folder for benchmark_results.json and BENCHMARK_REPORT.md (default: benchmarks).")
    parser.add_argument("--only", nargs="+", choices=[b["id"] for b in BENCHMARKS], metavar="ID",
                        help="Run only these benchmark ids: " + ", ".join(b["id"] for b in BENCHMARKS) + ".")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    models_dir = args.models_dir
    out_root = args.output_dir
    report_dir = args.report_dir
    report_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []

    for item in BENCHMARKS:
        if args.only and item["id"] not in args.only:
            continue
        ifc_path = download_if_missing(item, models_dir)
        if ifc_path is None:
            results.append({"id": item["id"], "name": item["name"], "status": "download_failed"})
            continue

        out_dir = out_root / item["id"]
        try:
            res = convert_ifc(ifc_path, out_dir, ConversionConfig(profile="all", geometry="none", compare=True))
            diff = json.loads(Path(res.files_written["comparison_diff_json"]).read_text(encoding="utf-8"))
            results.append(
                {
                    "id": item["id"],
                    "name": item["name"],
                    "license": item["license"],
                    "status": "ok",
                    "schema": res.schema,
                    "elapsed_s": res.elapsed_seconds,
                    "total_step_entities": res.total_step_entities,
                    "semantic_elements": res.semantic_element_count,
                    "coverage_conserved": res.audit_summary["coverage_conserved"],
                    "unmapped_classes": res.audit_summary["unmapped_classes"],
                    "warning_count": res.audit_summary["warning_count"],
                    "storey_slices": len(list((out_dir / "storeys_json").glob("*.json"))),
                    "rag_chunks": res.audit_summary.get("rag_chunk_count", 0),
                    "graph_nodes": res.audit_summary.get("graph_nodes", 0),
                    "graph_edges": res.audit_summary.get("graph_edges", 0),
                    "comparison": diff["summary"],
                    "roundtrip": res.roundtrip_summary,
                    "compression": diff["compression_metrics"],
                }
            )
            print(
                f"  OK {item['id']} ({res.schema}): {res.total_step_entities:,} STEP -> "
                f"{res.semantic_element_count:,} semantic in {res.elapsed_seconds}s | "
                f"slices={len(list((out_dir / 'storeys_json').glob('*.json')))} | "
                f"chunks={res.audit_summary.get('rag_chunk_count', 0)} | "
                f"graph={res.audit_summary.get('graph_nodes', 0)}N/{res.audit_summary.get('graph_edges', 0)}E | "
                f"prop match {diff['summary']['property_match_rate'] * 100:.1f}% | "
                f"roundtrip={res.roundtrip_summary.get('verdict')} "
                f"(schema_errs={res.roundtrip_summary.get('express_schema_validation_errors')}, "
                f"rt_errs={res.roundtrip_summary.get('total_errors_recorded')})"
            )
        except Exception as exc:
            results.append({"id": item["id"], "name": item["name"], "status": f"error: {exc}"})
            print(f"  ERROR converting {item['id']}: {exc}")

    report_json = report_dir / "benchmark_results.json"
    report_json.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # Render concise Markdown report (safe to commit — contains only metrics, zero third-party IFC binaries)
    lines = [
        "# Benchmark Report (Dual JSON, Storey Slicing, Disciplines, RAG, BOT Graph & Reverse Round-Trip Audit)",
        "",
        "Tested with `--profile all --geometry none` (fast default, no bounding boxes) + built-in `ifcopenshell.validate` EXPRESS schema check.",
        "",
        "| Model | Schema | Raw IFC | AI-Compact JSON | Time (s) | Semantic | Slices | RAG Chunks | Graph (N / E) | Forward Diffs | Reverse Round-Trip Verdict | Schema Errors |",
        "| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- | ---: |",
    ]
    for r in results:
        if r["status"] != "ok":
            lines.append(f"| {r['name']} | — | — | — | — | — | — | — | — | — | `{r['status']}` | — |")
            continue
        c = r["compression"]
        s = r["comparison"]
        rt = r.get("roundtrip") or {}
        lines.append(
            f"| {r['name']} | `{r['schema']}` | {c['raw_ifc_bytes']:,} B | {c['compact_json_bytes']:,} B | "
            f"{r['elapsed_s']}s | {r['semantic_elements']:,} | "
            f"{r['storey_slices']} | {r['rag_chunks']:,} | {r['graph_nodes']:,} / {r['graph_edges']:,} | "
            f"{s['total_diffs']} ({s['property_match_rate'] * 100:.1f}%) | "
            f"`{rt.get('verdict', '—')}` ({rt.get('total_errors_recorded', 0)} errs) | "
            f"{rt.get('express_schema_validation_errors', 0)} |"
        )
    lines.append("")
    (report_dir / "BENCHMARK_REPORT.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote {report_dir / 'BENCHMARK_REPORT.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
