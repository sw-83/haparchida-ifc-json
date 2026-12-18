# SPDX-License-Identifier: Apache-2.0
"""Command-line interface for haparchida-ifc-json."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .models import ConversionConfig
from .neutral_params import load_neutral_param_rules
from .pipeline import convert_ifc


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="ifc-json",
        description="Local-first deterministic converter from IFC to AI-readable JSON (Compact + Light/Strict ifcJSON) with cross-comparison.",
    )
    p.add_argument("input", type=Path, help="Path to an .ifc or .ifczip file.")
    p.add_argument("-o", "--output", type=Path, required=True, help="Output directory.")
    p.add_argument(
        "--profile",
        choices=("all", "compact", "light", "strict"),
        default="all",
        help="Output JSON profile (default: all — writes compact + light ifcJSON + strict ifcJSON).",
    )
    p.add_argument(
        "--geometry",
        choices=("none", "placement", "bbox"),
        default="none",
        help="Geometry proxy mode (default: none for rapid compact conversion).",
    )
    p.add_argument(
        "--max-bbox-elements",
        type=int,
        default=500,
        help="Maximum elements to compute bounding boxes for when --geometry bbox is enabled (default: 500).",
    )
    p.add_argument(
        "--strict-include-geometry",
        action="store_true",
        help="Include raw geometry/presentation entities in strict ifcJSON (larger output).",
    )
    p.add_argument(
        "--no-compare",
        action="store_true",
        help="Skip cross-comparison diff between compact, light ifcJSON, and strict ifcJSON.",
    )
    p.add_argument("--no-slice-storeys", action="store_true", help="Disable per-storey JSON slicing.")
    p.add_argument("--no-markdown", action="store_true", help="Skip Markdown Atlas (overview, storeys, disciplines, schedules).")
    p.add_argument("--no-rag", action="store_true", help="Skip RAG .chunks.jsonl generation.")
    p.add_argument("--max-chunk-tokens", type=int, default=800, help="Target max tokens per RAG chunk (default: 800).")
    p.add_argument("--no-graph", action="store_true", help="Skip zero-DB BOT _graph/nodes.csv & edges.csv export.")
    p.add_argument(
        "--params",
        type=Path,
        default=None,
        help="Optional vendor-neutral parameter sidecar file (.json, .yaml, or .csv) to inject/override parameters.",
    )
    p.add_argument("--no-roundtrip-audit", action="store_true", help="Skip bidirectional JSON -> IFC reconstruction & audit.")
    p.add_argument(
        "--generated-at",
        default=None,
        help="Fixed RFC 3339 timestamp for deterministic output (falls back to SOURCE_DATE_EPOCH).",
    )
    p.add_argument(
        "--context",
        type=Path,
        default=None,
        help="Optional haparchida.registry/1 file for non-destructive cross-tool context fills & checks.",
    )
    p.add_argument("--json", action="store_true", help="Print machine-readable run summary as JSON.")
    p.add_argument("--version", action="version", version=f"haparchida-ifc-json {__version__}")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.input.is_file():
        print(f"Error: input file not found: {args.input}", file=sys.stderr)
        return 2

    if args.params is not None and not args.params.is_file():
        print(f"Error: neutral parameter file not found: {args.params}", file=sys.stderr)
        return 2
    if args.params is not None:
        try:
            load_neutral_param_rules(args.params)
        except Exception as exc:  # whatever is wrong in the file, the user needs the reason, not a Python traceback
            print(f"Error: neutral parameter file: {exc}", file=sys.stderr)
            return 2

    if args.context is not None and not args.context.is_file():
        print(f"Error: context registry file not found: {args.context}", file=sys.stderr)
        return 2

    cfg = ConversionConfig(
        profile=args.profile,
        geometry=args.geometry,
        max_bbox_elements=args.max_bbox_elements,
        strict_include_geometry=args.strict_include_geometry,
        compare=not args.no_compare,
        slice_storeys=not args.no_slice_storeys,
        markdown=not args.no_markdown,
        rag_chunks=not args.no_rag,
        max_chunk_tokens=args.max_chunk_tokens,
        graph=not args.no_graph,
        params_file=args.params,
        roundtrip_audit=not args.no_roundtrip_audit,
        generated_at=args.generated_at,
        context_file=args.context,
    )
    res = convert_ifc(args.input, args.output, cfg)

    old_files = res.audit_summary.get("old_output_files") or []
    if old_files:
        print(f"Note: {len(old_files)} file(s) in the output folder are not from this run and may no longer match: {', '.join(old_files[:5])}"
              f"{' ...' if len(old_files) > 5 else ''}. Check them, or use a new folder for each model.", file=sys.stderr)
    if args.json:
        print(
            json.dumps(
                {
                    "source": str(res.source_path),
                    "output_dir": str(res.output_dir),
                    "schema": res.schema,
                    "total_step_entities": res.total_step_entities,
                    "semantic_element_count": res.semantic_element_count,
                    "elapsed_seconds": res.elapsed_seconds,
                    "files_written": res.files_written,
                    "comparison_summary": res.comparison_summary,
                    "roundtrip_summary": res.roundtrip_summary,
                },
                indent=2,
            )
        )
    else:
        print(f"Converted {res.source_path.name} ({res.schema}) in {res.elapsed_seconds}s")
        print(f"  STEP entities: {res.total_step_entities:,} | Semantic elements: {res.semantic_element_count:,}")
        for k, v in res.files_written.items():
            print(f"  - {k}: {v}")
        if res.comparison_summary:
            cs = res.comparison_summary
            print(
                f"  Comparison: {cs['properties_matched']}/{cs['properties_checked']} properties matched "
                f"({cs['property_match_rate'] * 100:.1f}%), {cs['total_diffs']} diffs"
            )
        if res.roundtrip_summary:
            rt = res.roundtrip_summary
            print(
                f"  Reverse Round-Trip Audit: {rt['verdict']} | "
                f"entities {rt['entity_match_rate'] * 100:.1f}% | "
                f"props {rt['property_match_rate'] * 100:.1f}% | "
                f"errors recorded={rt['total_errors_recorded']}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
