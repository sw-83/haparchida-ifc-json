# SPDX-License-Identifier: Apache-2.0
"""End-to-end conversion pipeline."""

from __future__ import annotations

from glob import escape as glob_escape
import json
import time
from pathlib import Path

import ifcopenshell

from .card_writer import write_ifc_card
from .chunker import write_rag_chunks
from .compare import compare_outputs, render_comparison_markdown
from .context import apply_registry_context
from .graph import export_bot_graph_csv
from .ifcjson_writer import build_light_ifcjson, build_strict_ifcjson
from .md_writer import write_markdown_atlas
from .models import ConversionConfig, ConversionResult
from .neutral_params import apply_neutral_parameters, load_neutral_param_rules
from .parser import parse_ifc_to_compact
from .roundtrip import run_reverse_roundtrip_audit
from .slicer import annotate_disciplines, write_storey_json_slices


_OUTPUT_KINDS = ("compact.json", "ifcjson.light.json", "ifcjson.strict.json", "comparison_diff.json", "comparison_diff.md", "chunks.jsonl",
                 "roundtrip_audit.json", "roundtrip_audit.md", "roundtrip_errors.jsonl", "reconstructed.ifc")
_OUTPUT_FOLDERS = ("storeys", "storeys_json", "disciplines", "schedules", "_graph")


def _write_json(path: Path, payload: dict) -> int:
    text = json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=False) + "\n"
    path.write_text(text, encoding="utf-8")
    return len(text.encode("utf-8"))


def _output_files(out: Path, slug: str) -> dict[str, int]:
    """Files in the output folder that this converter writes, with the time they were written."""
    patterns = [f"{glob_escape(slug)}.{kind}" for kind in _OUTPUT_KINDS] + [f"{folder}/*" for folder in _OUTPUT_FOLDERS] + ["00_Model_Overview.md"]
    return {f.relative_to(out).as_posix(): f.stat().st_mtime_ns for pattern in patterns for f in out.glob(pattern) if f.is_file()}


def convert_ifc(
    source_path: str | Path,
    output_dir: str | Path,
    config: ConversionConfig | None = None,
) -> ConversionResult:
    """Convert an IFC file into Manifest + AI-Compact JSON + Light/Strict ifcJSON + Comparison Diff."""
    t0 = time.perf_counter()
    cfg = config or ConversionConfig()
    src = Path(source_path).resolve()
    out = Path(output_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    slug = src.stem

    before = _output_files(out, slug)
    model = ifcopenshell.open(str(src))
    manifest, compact_doc = parse_ifc_to_compact(src, model, cfg)
    discipline_counts = annotate_disciplines(compact_doc)
    manifest["vocabulary"]["disciplines"] = discipline_counts

    # Optional vendor-neutral parameter injection (JSON / YAML / CSV sidecar)
    if cfg.params_file is not None:
        rules = load_neutral_param_rules(cfg.params_file)
        neutral_catalog = apply_neutral_parameters(compact_doc, rules)
        manifest["vocabulary"]["neutral_parameters"] = neutral_catalog
        compact_doc["neutral_parameters_applied"] = neutral_catalog["parameters_applied"]

    files_written: dict[str, str] = {}

    # Storey-level JSON slicing
    slice_index = None
    if cfg.slice_storeys and cfg.profile in ("all", "compact"):
        slice_index = write_storey_json_slices(out, manifest, compact_doc)
        manifest["storey_slices"] = slice_index
        files_written["storeys_json_dir"] = str(out / "storeys_json")

    manifest_path = out / "00_manifest.json"
    _write_json(manifest_path, manifest)
    files_written["manifest"] = str(manifest_path)

    compact_bytes = 0
    light_bytes = 0
    strict_bytes = 0
    light_doc = None
    strict_doc = None

    if cfg.profile in ("all", "compact"):
        p = out / f"{slug}.compact.json"
        compact_bytes = _write_json(p, compact_doc)
        files_written["compact_json"] = str(p)

    if cfg.profile in ("all", "light"):
        light_doc = build_light_ifcjson(src, model)
        p = out / f"{slug}.ifcjson.light.json"
        light_bytes = _write_json(p, light_doc)
        files_written["light_ifcjson"] = str(p)

    if cfg.profile in ("all", "strict"):
        strict_doc = build_strict_ifcjson(src, model, include_geometry=cfg.strict_include_geometry)
        p = out / f"{slug}.ifcjson.strict.json"
        strict_bytes = _write_json(p, strict_doc)
        files_written["strict_ifcjson"] = str(p)

    comparison_summary: dict = {}
    if cfg.compare and cfg.profile == "all" and light_doc is not None and strict_doc is not None:
        diff_report = compare_outputs(
            raw_ifc_bytes=src.stat().st_size,
            compact_doc=compact_doc,
            light_doc=light_doc,
            strict_doc=strict_doc,
            compact_bytes=compact_bytes,
            light_bytes=light_bytes,
            strict_bytes=strict_bytes,
        )
        diff_json_path = out / f"{slug}.comparison_diff.json"
        _write_json(diff_json_path, diff_report)
        files_written["comparison_diff_json"] = str(diff_json_path)

        diff_md_path = out / f"{slug}.comparison_diff.md"
        diff_md_path.write_text(render_comparison_markdown(diff_report, src.name), encoding="utf-8")
        files_written["comparison_diff_md"] = str(diff_md_path)
        comparison_summary = diff_report["summary"]

    # Structured Markdown Atlas: Overview + Storeys + Disciplines (Fachplaner) + Schedules
    if cfg.markdown:
        md_info = write_markdown_atlas(out, manifest, compact_doc, discipline_counts, slice_index)
        files_written["overview_md"] = md_info["overview_md"]
        files_written["materials_passport_md"] = md_info["materials_passport_md"]
        files_written["spaces_csv"] = md_info["spaces_csv"]
        files_written["elements_summary_csv"] = md_info["elements_summary_csv"]

    # RAG-ready .chunks.jsonl
    if cfg.rag_chunks:
        rag_info = write_rag_chunks(
            out,
            slug,
            manifest,
            compact_doc,
            discipline_counts,
            max_chunk_tokens=cfg.max_chunk_tokens,
        )
        files_written["chunks_jsonl"] = rag_info["chunks_jsonl"]
        manifest["audit"]["rag_chunk_count"] = rag_info["chunk_count"]

    # Zero-DB BOT-aligned Knowledge Graph CSVs
    if cfg.graph:
        g_info = export_bot_graph_csv(out, model, compact_doc)
        files_written["graph_nodes_csv"] = g_info["nodes_csv"]
        files_written["graph_edges_csv"] = g_info["edges_csv"]
        manifest["audit"]["graph_nodes"] = g_info["node_count"]
        manifest["audit"]["graph_edges"] = g_info["edge_count"]

    # Reverse Checking & Round-Trip Audit: JSON -> Reconstructed IFC -> Semantic Diff vs. Original IFC
    roundtrip_summary: dict = {}
    if cfg.roundtrip_audit and cfg.profile in ("all", "compact"):
        rt_info = run_reverse_roundtrip_audit(
            original_ifc_path=src,
            manifest=manifest,
            compact_doc=compact_doc,
            output_dir=out,
            slug=slug,
        )
        files_written["reconstructed_ifc"] = rt_info["reconstructed_ifc"]
        files_written["roundtrip_audit_json"] = rt_info["roundtrip_audit_json"]
        files_written["roundtrip_audit_md"] = rt_info["roundtrip_audit_md"]
        files_written["roundtrip_errors_jsonl"] = rt_info["roundtrip_errors_jsonl"]
        roundtrip_summary = {"verdict": rt_info["verdict"], **rt_info["summary"]}
        manifest["audit"]["roundtrip_verdict"] = rt_info["verdict"]
        manifest["audit"]["roundtrip_errors"] = rt_info["summary"]["total_errors_recorded"]

    # Optional --context feedback loop (non-destructive fills & cross-checks)
    context_info: dict = {}
    if cfg.context_file is not None:
        context_info = apply_registry_context(manifest, compact_doc, cfg.context_file)
        if context_info.get("context_fills"):
            manifest["context_fills"] = context_info["context_fills"]
        if context_info.get("cross_checks"):
            manifest["cross_checks"] = context_info["cross_checks"]
        if context_info.get("warnings"):
            manifest["audit"].setdefault("warnings", []).extend(
                {"code": "context_warning", "message": w} for w in context_info["warnings"]
            )

    # Files that an earlier run left here and this run did not write again: they describe an older state of the model
    now = _output_files(out, slug)
    old_files = sorted(name for name, written in before.items() if now.get(name) == written)
    if old_files:
        manifest["audit"]["old_output_files"] = old_files

    # Re-write manifest with final RAG, Graph, Round-Trip & Context counts
    if old_files or cfg.rag_chunks or cfg.graph or cfg.roundtrip_audit or cfg.context_file is not None:
        _write_json(manifest_path, manifest)

    # Native haparchida.card/1 output
    compact_fname = f"{slug}.compact.json" if "compact_json" in files_written else None
    card_path = write_ifc_card(
        manifest,
        compact_doc,
        out,
        slug,
        manifest_filename=manifest_path.name,
        compact_filename=compact_fname,
        generated_at=cfg.generated_at,
        context_meta=context_info.get("context_meta"),
        context_claims_by_ref=context_info.get("context_claims_by_ref"),
        warnings=context_info.get("warnings"),
    )
    files_written["card_json"] = str(card_path)

    elapsed = round(time.perf_counter() - t0, 3)
    return ConversionResult(
        source_path=src,
        output_dir=out,
        schema=manifest["source"]["schema"],
        total_step_entities=manifest["audit"]["total_step_entities"],
        semantic_element_count=compact_doc["element_count"],
        elapsed_seconds=elapsed,
        files_written=files_written,
        audit_summary=manifest["audit"],
        comparison_summary=comparison_summary,
        roundtrip_summary=roundtrip_summary,
    )
