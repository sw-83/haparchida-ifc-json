# SPDX-License-Identifier: Apache-2.0
"""RAG-ready semantic chunker (<slug>.chunks.jsonl) with spatial/discipline breadcrumbs."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from .disciplines import DISCIPLINES, DISCIPLINE_BY_ID
from .slicer import group_elements_by_storey


def _est_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def _format_element_bullet(el: dict[str, Any]) -> str:
    cls = el.get("ifc_class", "Unknown")
    name = el.get("name") or "(unnamed)"
    gid = el.get("global_id") or f"#{el.get('step_id')}"
    tname = (el.get("type_ref") or {}).get("name")
    mats = [m.get("name") for m in (el.get("materials") or []) if m.get("name")]
    parts = [f"- {cls} `{name}` (GUID: {gid})"]
    if tname:
        parts.append(f"Type: {tname}")
    if mats:
        parts.append("Materials: " + ", ".join(mats[:3]))
    # Include up to 4 concise properties
    prop_snippets: list[str] = []
    for pdict in (el.get("properties") or {}).values():
        if not isinstance(pdict, dict):
            continue
        for k, v in pdict.items():
            val = v.get("value") if isinstance(v, dict) else v
            if val is not None and val != "":
                prop_snippets.append(f"{k}={val}")
            if len(prop_snippets) >= 4:
                break
        if len(prop_snippets) >= 4:
            break
    if prop_snippets:
        parts.append("Props: " + "; ".join(prop_snippets))
    neutral_snippets: list[str] = []
    for gname, ndict in sorted((el.get("neutral_parameters") or {}).items()):
        if not isinstance(ndict, dict):
            continue
        for nk, nv in sorted(ndict.items()):
            val = nv.get("value") if isinstance(nv, dict) else nv
            unit = nv.get("unit") if isinstance(nv, dict) else None
            if val is not None and val != "":
                neutral_snippets.append(f"{gname}.{nk}={val}" + (f" {unit}" if unit else ""))
            if len(neutral_snippets) >= 4:
                break
        if len(neutral_snippets) >= 4:
            break
    if neutral_snippets:
        parts.append("Neutral: " + "; ".join(neutral_snippets))
    return " | ".join(parts)


def build_rag_chunks(
    manifest: dict[str, Any],
    compact_doc: dict[str, Any],
    discipline_counts: dict[str, int],
    *,
    max_chunk_tokens: int = 800,
) -> list[dict[str, Any]]:
    """Generate deterministic, token-bounded RAG chunks covering manifest, storeys, disciplines, spaces, and groups."""
    src_name = manifest["source"]["filename"]
    schema = manifest["source"]["schema"]
    audit_flags = [f"geometry:{manifest['audit']['geometry_mode']}"]
    if manifest["audit"]["warning_count"] > 0:
        audit_flags.append(f"warnings:{manifest['audit']['warning_count']}")

    chunks: list[dict[str, Any]] = []
    seq = 0

    def _emit(
        *,
        chunk_type: str,
        text: str,
        storey: str | None,
        discipline: str | None,
        spatial_path: str,
        global_ids: list[str],
        md_file: str,
        md_anchor: str,
    ) -> None:
        nonlocal seq
        seq += 1
        chunks.append(
            {
                "chunk_id": f"CHK-{seq:05d}",
                "chunk_type": chunk_type,
                "source_file": src_name,
                "schema": schema,
                "storey": storey,
                "discipline": discipline,
                "spatial_path": spatial_path,
                "global_ids": global_ids,
                "md_file": md_file,
                "md_anchor": md_anchor,
                "token_estimate": _est_tokens(text),
                "audit_flags": audit_flags,
                "text": text,
            }
        )

    # 1. Manifest / Vocabulary Discovery chunk
    vocab = manifest["vocabulary"]
    manifest_text = (
        f"IFC Model Overview: {src_name} (Schema: {schema}, STEP entities: {manifest['audit']['total_step_entities']}, "
        f"Semantic elements: {compact_doc['element_count']}, Geometry mode: {manifest['audit']['geometry_mode']}).\n"
        f"Disciplines: " + ", ".join(f"{DISCIPLINE_BY_ID[k]['short']}={v}" for k, v in sorted(discipline_counts.items())) + ".\n"
        f"IFC Classes: " + ", ".join(f"{k}({v})" for k, v in list(vocab["ifc_class_counts"].items())[:25]) + ".\n"
        f"Property Sets: " + (", ".join(list(vocab["property_sets"].keys())[:20]) or "None") + ".\n"
        f"Quantity Sets: " + (", ".join(list(vocab["quantity_sets"].keys())[:20]) or "None") + "."
    )
    _emit(
        chunk_type="manifest",
        text=manifest_text,
        storey=None,
        discipline=None,
        spatial_path=src_name,
        global_ids=[],
        md_file="00_Model_Overview.md",
        md_anchor="#model-overview",
    )

    # 2. Discipline Overview chunks (Fachplaner rollups)
    for d in DISCIPLINES:
        cnt = discipline_counts.get(d["id"], 0)
        if cnt == 0:
            continue
        d_els = [e for e in compact_doc["elements"] if d["id"] in (e.get("disciplines") or [])]
        top_classes = Counter(e.get("ifc_class") for e in d_els).most_common(10)
        storeys = sorted({str(e.get("storey") or "Model-Wide") for e in d_els})
        d_text = (
            f"Discipline View — {d['label']} in {src_name}: {cnt} elements across storeys {', '.join(storeys)}.\n"
            f"Top IFC Classes: " + ", ".join(f"{k} ({v})" for k, v in top_classes) + "."
        )
        _emit(
            chunk_type="discipline_overview",
            text=d_text,
            storey=None,
            discipline=d["id"],
            spatial_path=f"{src_name} > Discipline: {d['short']}",
            global_ids=[],
            md_file=f"disciplines/{d['code']}.md",
            md_anchor=f"#{d['id']}",
        )

    # 3. Per-Storey overview, Space cards, and bounded (Storey × Discipline × Class) groups
    storey_buckets, unassigned = group_elements_by_storey(manifest, compact_doc)
    all_groups = list(storey_buckets)
    if unassigned:
        all_groups.append(
            ("99_model_wide_and_unassigned", {"name": "Model-Wide & Unassigned", "elevation_m": None}, unassigned)
        )

    max_chars = max_chunk_tokens * 4

    for fname, smeta, els in all_groups:
        sname = smeta["name"]
        elev = smeta.get("elevation_m")
        md_file = f"storeys/{fname}.md"

        # Storey overview chunk
        cc = Counter(e.get("ifc_class") for e in els).most_common(12)
        s_overview = (
            f"Storey Overview: {sname} (Elevation: {elev if elev is not None else 'N/A'} m) in {src_name}.\n"
            f"Total elements: {len(els)}. Breakdown: " + ", ".join(f"{k}({v})" for k, v in cc) + "."
        )
        _emit(
            chunk_type="storey_overview",
            text=s_overview,
            storey=sname,
            discipline=None,
            spatial_path=f"{src_name} > {sname}",
            global_ids=[smeta["global_id"]] if smeta.get("global_id") else [],
            md_file=md_file,
            md_anchor=f"#storey-{fname}",
        )

        # Space chunks
        for sp in [e for e in els if e.get("ifc_class") == "IfcSpace"]:
            sp_gid = sp.get("global_id") or f"#{sp.get('step_id')}"
            bounded = (sp.get("relations") or {}).get("bounded_by_elements") or []
            sp_text = (
                f"Room / Space: {sp.get('name') or '(unnamed)'} on {sname} (GUID: {sp_gid}).\n"
                f"Spatial path: {sp.get('spatial_path')}.\n"
                f"Bounded by {len(bounded)} elements.\n"
                + _format_element_bullet(sp)
            )
            _emit(
                chunk_type="space",
                text=sp_text,
                storey=sname,
                discipline="architecture",
                spatial_path=str(sp.get("spatial_path") or sname),
                global_ids=[sp_gid],
                md_file=md_file,
                md_anchor="#rooms-spaces",
            )

        # Group non-space elements by (primary_discipline, ifc_class) and split cleanly by max_chars
        grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for e in els:
            if e.get("ifc_class") == "IfcSpace":
                continue
            p_disc = (e.get("disciplines") or ["other"])[0]
            grouped[(p_disc, str(e.get("ifc_class") or "Unknown"))].append(e)

        for (disc_id, cls), g_els in sorted(grouped.items()):
            header = f"{sname} | {DISCIPLINE_BY_ID[disc_id]['short']} | {cls} ({len(g_els)} total):\n"
            buf_lines: list[str] = [header]
            buf_gids: list[str] = []
            buf_len = len(header)

            for e in g_els:
                line = _format_element_bullet(e) + "\n"
                if buf_gids and buf_len + len(line) > max_chars:
                    _emit(
                        chunk_type="element_group",
                        text="".join(buf_lines).strip(),
                        storey=sname,
                        discipline=disc_id,
                        spatial_path=f"{src_name} > {sname} > {cls}",
                        global_ids=buf_gids,
                        md_file=md_file,
                        md_anchor=f"#{cls.lower()}",
                    )
                    buf_lines = [header]
                    buf_gids = []
                    buf_len = len(header)
                buf_lines.append(line)
                if e.get("global_id"):
                    buf_gids.append(e["global_id"])
                buf_len += len(line)

            if buf_gids or len(buf_lines) > 1:
                _emit(
                    chunk_type="element_group",
                    text="".join(buf_lines).strip(),
                    storey=sname,
                    discipline=disc_id,
                    spatial_path=f"{src_name} > {sname} > {cls}",
                    global_ids=buf_gids,
                    md_file=md_file,
                    md_anchor=f"#{cls.lower()}",
                )

    return chunks


def write_rag_chunks(
    output_dir: Path,
    slug: str,
    manifest: dict[str, Any],
    compact_doc: dict[str, Any],
    discipline_counts: dict[str, int],
    *,
    max_chunk_tokens: int = 800,
) -> dict[str, Any]:
    """Write <slug>.chunks.jsonl and return summary metrics."""
    chunks = build_rag_chunks(
        manifest, compact_doc, discipline_counts, max_chunk_tokens=max_chunk_tokens
    )
    out_path = output_dir / f"{slug}.chunks.jsonl"
    with out_path.open("w", encoding="utf-8") as f:
        for ch in chunks:
            f.write(json.dumps(ch, ensure_ascii=False) + "\n")
    return {
        "chunks_jsonl": str(out_path),
        "chunk_count": len(chunks),
        "total_est_tokens": sum(c["token_estimate"] for c in chunks),
    }
