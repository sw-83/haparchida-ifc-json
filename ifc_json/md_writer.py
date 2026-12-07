# SPDX-License-Identifier: Apache-2.0
"""Structured Markdown Atlas writer: Overview, Per-Storey slices, Per-Discipline (Fachplaner) slices, and Schedules."""

from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from .disciplines import DISCIPLINES, DISCIPLINE_BY_ID, slugify
from .slicer import group_elements_by_storey


def _yaml_str(val: Any) -> str:
    """Emit a JSON string literal (valid YAML 1.2) so colons/quotes/umlauts never break YAML."""
    return json.dumps(str(val) if val is not None else "", ensure_ascii=False)


def _md_escape(val: Any, max_len: int = 80) -> str:
    if val is None:
        return "—"
    s = str(val).replace("|", "\\|").replace("\n", " ").strip()
    if len(s) > max_len:
        s = s[: max_len - 1] + "…"
    return s or "—"


def _summarize_key_props(el: dict[str, Any], limit: int = 4) -> str:
    """Extract up to `limit` high-signal compliance/design properties for Markdown tables."""
    priority_keys = ("FireRating", "IsExternal", "LoadBearing", "ThermalTransmittance", "AcousticRating", "Reference", "Status")
    found: list[str] = []
    seen: set[str] = set()
    for pdict in (el.get("properties") or {}).values():
        if not isinstance(pdict, dict):
            continue
        for pk in priority_keys:
            if pk in pdict and pk not in seen:
                v = pdict[pk].get("value") if isinstance(pdict[pk], dict) else pdict[pk]
                if v is not None and v != "":
                    found.append(f"{pk}={v}")
                    seen.add(pk)
                    if len(found) >= limit:
                        return "; ".join(found)
    # Surface vendor-neutral parameters first if present
    for gname, ndict in (el.get("neutral_parameters") or {}).items():
        if not isinstance(ndict, dict):
            continue
        for nk, nv in sorted(ndict.items()):
            if nk in seen:
                continue
            val = nv.get("value") if isinstance(nv, dict) else nv
            unit = nv.get("unit") if isinstance(nv, dict) else None
            if val is not None and val != "":
                u_str = f" {unit}" if unit else ""
                found.append(f"[N]{nk}={val}{u_str}")
                seen.add(nk)
                if len(found) >= limit:
                    return "; ".join(found)
    # Fallback to first quantities if few properties found
    if len(found) < limit:
        for qdict in (el.get("quantities") or {}).values():
            if not isinstance(qdict, dict):
                continue
            for qk, qv in qdict.items():
                if qk in seen:
                    continue
                v = qv.get("value") if isinstance(qv, dict) else qv
                if isinstance(v, (int, float)):
                    found.append(f"{qk}={round(v, 3)}")
                    seen.add(qk)
                    if len(found) >= limit:
                        return "; ".join(found)
    return "; ".join(found) if found else "—"


def _render_mermaid_spatial_tree(manifest: dict[str, Any]) -> list[str]:
    lines = ["```mermaid", "flowchart TD"]
    node_id = 0

    def _walk(nodes: list[dict[str, Any]], parent_nid: str | None) -> None:
        nonlocal node_id
        for n in nodes:
            node_id += 1
            nid = f"N{node_id}"
            cls = n.get("ifc_class", "Node").replace("Ifc", "")
            name = (n.get("name") or cls).replace('"', "'")
            extra = ""
            if n.get("ifc_class") == "IfcBuildingStorey":
                elev = n.get("elevation_m")
                cnt = n.get("contained_element_count", 0)
                elev_s = f"{elev:+.2f}m, " if isinstance(elev, (int, float)) else ""
                extra = f" ({elev_s}{cnt} elements)"
            elif n.get("contained_element_count"):
                extra = f" ({n['contained_element_count']} elements)"
            lines.append(f'    {nid}["{cls}: {name}{extra}"]')
            if parent_nid:
                lines.append(f"    {parent_nid} --> {nid}")
            # Stop diagram expansion at Storey level so large models stay readable
            if n.get("ifc_class") != "IfcBuildingStorey":
                _walk(n.get("children") or [], nid)

    _walk(manifest.get("spatial_tree") or [], None)
    lines.append("```")
    return lines


def _render_type_grouped_section(elements: list[dict[str, Any]], heading_prefix: str = "###") -> list[str]:
    """Group elements by (ifc_class, type_name) so 50 identical doors don't bloat Markdown."""
    lines: list[str] = []
    by_class: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for el in elements:
        by_class[el.get("ifc_class", "Unknown")].append(el)

    for cls in sorted(by_class.keys()):
        els = by_class[cls]
        lines.append(f"{heading_prefix} `{cls}` ({len(els)})")
        lines.append("")
        # Group by type name for compact summary
        by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for e in els:
            tref = e.get("type_ref") or {}
            tname = tref.get("name") or e.get("object_type") or "(Untyped)"
            by_type[str(tname)].append(e)

        lines.extend(
            [
                "| Type / ObjectType | Count | Materials | Key Properties & Quantities | Sample GlobalIds |",
                "| :--- | ---: | :--- | :--- | :--- |",
            ]
        )
        for tname in sorted(by_type.keys()):
            group = by_type[tname]
            mats = sorted({m.get("name") for e in group for m in (e.get("materials") or []) if m.get("name")})
            mat_str = ", ".join(mats[:3]) + ("…" if len(mats) > 3 else "") if mats else "—"
            key_props = _summarize_key_props(group[0])
            gids = [e.get("global_id") for e in group if e.get("global_id")]
            gid_str = ", ".join(f"`{g}`" for g in gids[:2]) + (f" (+{len(gids) - 2})" if len(gids) > 2 else "")
            lines.append(
                f"| {_md_escape(tname, 55)} | {len(group)} | {_md_escape(mat_str, 40)} | "
                f"{_md_escape(key_props, 60)} | {gid_str or '—'} |"
            )
        lines.append("")
    return lines


def _write_overview_md(
    output_dir: Path,
    manifest: dict[str, Any],
    compact_doc: dict[str, Any],
    storey_buckets: list[tuple[str, dict[str, Any], list[dict[str, Any]]]],
    unassigned: list[dict[str, Any]],
    discipline_counts: dict[str, int],
    slice_index: dict[str, Any] | None,
) -> Path:
    src = manifest["source"]
    audit = manifest["audit"]
    vocab = manifest["vocabulary"]

    lines = [
        "---",
        f'title: {_yaml_str("IFC Model Overview: " + src["filename"])}',
        f'source_file: {_yaml_str(src["filename"])}',
        f'schema: {_yaml_str(src["schema"])}',
        f'sha256: {_yaml_str(src["sha256"])}',
        f'geometry_mode: {_yaml_str(audit["geometry_mode"])}',
        f'total_step_entities: {audit["total_step_entities"]}',
        f'semantic_elements: {compact_doc["element_count"]}',
        f'storey_count: {len(storey_buckets)}',
        f'warnings: {audit["warning_count"]}',
        "---",
        "",
        f"# Model Overview: `{src['filename']}`",
        "",
        f"- **IFC Schema:** `{src['schema']}` (`{src.get('schema_identifier')}`)",
        f"- **Originating System:** `{src.get('originating_system') or 'Unknown'}`",
        f"- **Length Scale to Meters:** `{manifest['units']['length_to_meter_scale']}` (SI normalized)",
        f"- **Geometry Policy:** `{audit['geometry_mode']}` (fast default — raw meshes excluded; see *Not Converted* below)",
        f"- **Total STEP Entities:** `{audit['total_step_entities']:,}` → **Semantic Elements:** `{compact_doc['element_count']:,}`",
        "",
        "## 1. Spatial Hierarchy",
        "",
    ]
    lines.extend(_render_mermaid_spatial_tree(manifest))
    lines.extend(
        [
            "",
            "## 2. Storey-Level Slices (Spatial View)",
            "",
            "| Storey | Elevation (m) | Elements | Markdown Slice | JSON Slice |",
            "| :--- | ---: | ---: | :--- | :--- |",
        ]
    )
    for fname, smeta, els in storey_buckets:
        elev = smeta.get("elevation_m")
        elev_s = f"{elev:+.2f}" if isinstance(elev, (int, float)) else "—"
        json_link = f"[`{fname}.json`](./storeys_json/{fname}.json)" if slice_index else "—"
        lines.append(
            f"| {_md_escape(smeta['name'], 50)} | {elev_s} | {len(els)} | "
            f"[`{fname}.md`](./storeys/{fname}.md) | {json_link} |"
        )
    if unassigned:
        json_link = "[`99_model_wide_and_unassigned.json`](./storeys_json/99_model_wide_and_unassigned.json)" if slice_index else "—"
        lines.append(
            f"| Model-Wide & Unassigned (Types, Systems, Orphans) | — | {len(unassigned)} | "
            f"[`99_model_wide_and_unassigned.md`](./storeys/99_model_wide_and_unassigned.md) | {json_link} |"
        )

    lines.extend(
        [
            "",
            "## 3. Building Parts & Disciplines (Fachplaner View)",
            "",
            "| Discipline / Fachplaner | Elements | Markdown View |",
            "| :--- | ---: | :--- |",
        ]
    )
    for d in DISCIPLINES:
        cnt = discipline_counts.get(d["id"], 0)
        lines.append(f"| **{d['label']}** | {cnt:,} | [`{d['code']}.md`](./disciplines/{d['code']}.md) |")

    lines.extend(
        [
            "",
            "## 4. Schedules, RAG & Knowledge Graph",
            "",
            "- **Schedules:** [`schedules/spaces.csv`](./schedules/spaces.csv) · [`schedules/elements_summary.csv`](./schedules/elements_summary.csv) · [`schedules/materials_passport.md`](./schedules/materials_passport.md)",
            "- **Knowledge Graph (Zero-DB BOT CSV):** [`_graph/nodes.csv`](./_graph/nodes.csv) · [`_graph/edges.csv`](./_graph/edges.csv)",
            "",
            "## 5. Discovered Vocabulary (Runtime Schema Discovery)",
            "",
            f"- **IFC Classes ({len(vocab['ifc_class_counts'])}):** "
            + ", ".join(f"`{k}` ({v})" for k, v in list(vocab["ifc_class_counts"].items())[:25])
            + (" …" if len(vocab["ifc_class_counts"]) > 25 else ""),
            f"- **Property Sets ({len(vocab['property_sets'])}):** "
            + (", ".join(f"`{k}`" for k in list(vocab["property_sets"].keys())[:20]) or "None"),
            f"- **Quantity Sets ({len(vocab['quantity_sets'])}):** "
            + (", ".join(f"`{k}`" for k in list(vocab["quantity_sets"].keys())[:20]) or "None"),
            "",
            "## 6. Not Converted / Abstracted, and Why (Coverage Audit)",
            "",
            f"Coverage conserved: **`{audit['coverage_conserved']}`** (`{sum(audit['coverage_buckets'].values()):,}` / `{audit['total_step_entities']:,}` STEP entities accounted for).",
            "",
            "| STEP Bucket | Entity Count | Handling & Rationale |",
            "| :--- | ---: | :--- |",
        ]
    )
    bucket_notes = {
        "extracted_semantic": "Converted to AI-Compact JSON, Storey/Discipline Markdown, RAG chunks, and Graph nodes.",
        "relationship_entities": "Resolved into flat element relations (`hosted_by`, `bounds_spaces`, `spatial_path`) and `_graph/edges.csv`.",
        "property_and_material_entities": "Flattened onto elements with direct vs. `type_inherited` provenance and `materials_passport.md`.",
        "abstracted_geometry": "**Not converted by default (`--geometry none`):** raw 3D B-Rep/mesh coordinates burn LLM tokens; opt in via `--geometry placement|bbox`.",
        "abstracted_presentation": "**Not converted:** CAD colors, line styles, and visual styling are non-semantic.",
        "metadata_and_unit_entities": "Summarized in `00_manifest.json` header & SI unit normalization.",
        "unmapped_other": "Inspect `00_manifest.json -> audit.unmapped_classes` for schema-specific entities.",
    }
    for bname, bcnt in audit["coverage_buckets"].items():
        lines.append(f"| `{bname}` | {bcnt:,} | {bucket_notes.get(bname, '—')} |")
    lines.append("")

    path = output_dir / "00_Model_Overview.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def _write_storey_markdowns(
    output_dir: Path,
    source_name: str,
    storey_buckets: list[tuple[str, dict[str, Any], list[dict[str, Any]]]],
    unassigned: list[dict[str, Any]],
) -> list[str]:
    storeys_dir = output_dir / "storeys"
    storeys_dir.mkdir(parents=True, exist_ok=True)
    written: list[str] = []

    all_groups = list(storey_buckets)
    if unassigned:
        all_groups.append(
            (
                "99_model_wide_and_unassigned",
                {"name": "Model-Wide & Unassigned (Types, Systems, Orphans)", "elevation_m": None},
                unassigned,
            )
        )

    for fname, smeta, els in all_groups:
        elev = smeta.get("elevation_m")
        elev_s = f"{elev:+.2f} m" if isinstance(elev, (int, float)) else "N/A"
        spaces = [e for e in els if e.get("ifc_class") == "IfcSpace"]
        non_spaces = [e for e in els if e.get("ifc_class") != "IfcSpace"]

        disc_counts = Counter(d for e in els for d in (e.get("disciplines") or ["other"]))

        lines = [
            "---",
            f'title: {_yaml_str("Storey: " + smeta["name"])}',
            f'source_file: {_yaml_str(source_name)}',
            f'storey: {_yaml_str(smeta["name"])}',
            f'elevation_m: {elev if isinstance(elev, (int, float)) else "null"}',
            f'element_count: {len(els)}',
            f'space_count: {len(spaces)}',
            "---",
            "",
            f"# Storey: {smeta['name']}",
            "",
            f"← Back to [`00_Model_Overview.md`](../00_Model_Overview.md) · **Elevation:** `{elev_s}` · **Elements:** `{len(els)}` · **Spaces:** `{len(spaces)}`",
            "",
            "**Disciplines on this storey:** "
            + (", ".join(f"{DISCIPLINE_BY_ID[d]['short']} ({c})" for d, c in sorted(disc_counts.items())) or "None"),
            "",
        ]

        if spaces:
            lines.extend(
                [
                    "## Rooms / Spaces",
                    "",
                    "| Space Name | GlobalId | Key Properties / Quantities | Bounded By (Count) |",
                    "| :--- | :--- | :--- | ---: |",
                ]
            )
            for sp in spaces:
                bcount = len((sp.get("relations") or {}).get("bounded_by_elements") or [])
                lines.append(
                    f"| {_md_escape(sp.get('name') or sp.get('description'), 45)} | "
                    f"`{sp.get('global_id') or '—'}` | {_md_escape(_summarize_key_props(sp), 60)} | {bcount} |"
                )
            lines.append("")

        if non_spaces:
            lines.extend(["## Elements by IFC Class & Type", ""])
            lines.extend(_render_type_grouped_section(non_spaces, heading_prefix="###"))

        out_path = storeys_dir / f"{fname}.md"
        out_path.write_text("\n".join(lines), encoding="utf-8")
        written.append(str(out_path))

    return written


def _write_discipline_markdowns(
    output_dir: Path,
    source_name: str,
    compact_doc: dict[str, Any],
) -> list[str]:
    disc_dir = output_dir / "disciplines"
    disc_dir.mkdir(parents=True, exist_ok=True)
    written: list[str] = []

    by_disc: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for el in compact_doc.get("elements", []):
        for d_id in el.get("disciplines") or ["other"]:
            by_disc[d_id].append(el)

    for d in DISCIPLINES:
        els = by_disc.get(d["id"], [])
        by_storey: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for e in els:
            by_storey[str(e.get("storey") or "Model-Wide / Unassigned")].append(e)

        lines = [
            "---",
            f'title: {_yaml_str(d["label"])}',
            f'source_file: {_yaml_str(source_name)}',
            f'discipline: {_yaml_str(d["id"])}',
            f'element_count: {len(els)}',
            "---",
            "",
            f"# {d['label']}",
            "",
            f"← Back to [`00_Model_Overview.md`](../00_Model_Overview.md) · **Total Elements:** `{len(els):,}`",
            "",
        ]
        if not els:
            lines.append("*No elements classified into this discipline in this model.*")
            lines.append("")
        else:
            lines.extend(
                [
                    "## Distribution by Storey",
                    "",
                    "| Storey | Elements | Top IFC Classes |",
                    "| :--- | ---: | :--- |",
                ]
            )
            for sname in sorted(by_storey.keys()):
                sels = by_storey[sname]
                cc = Counter(e.get("ifc_class", "Unknown") for e in sels).most_common(4)
                top_s = ", ".join(f"`{k}` ({v})" for k, v in cc)
                lines.append(f"| {_md_escape(sname, 45)} | {len(sels)} | {top_s} |")
            lines.append("")
            lines.extend(["## Elements by IFC Class & Type", ""])
            lines.extend(_render_type_grouped_section(els, heading_prefix="###"))

        out_path = disc_dir / f"{d['code']}.md"
        out_path.write_text("\n".join(lines), encoding="utf-8")
        written.append(str(out_path))

    return written


def _write_schedules(output_dir: Path, source_name: str, compact_doc: dict[str, Any]) -> dict[str, str]:
    sched_dir = output_dir / "schedules"
    sched_dir.mkdir(parents=True, exist_ok=True)
    elements = compact_doc.get("elements", [])

    # 1. spaces.csv
    spaces_csv = sched_dir / "spaces.csv"
    with spaces_csv.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["global_id", "name", "storey", "spatial_path", "bounded_by_count", "key_properties"])
        for el in elements:
            if el.get("ifc_class") == "IfcSpace":
                w.writerow(
                    [
                        el.get("global_id") or "",
                        el.get("name") or "",
                        el.get("storey") or "",
                        el.get("spatial_path") or "",
                        len((el.get("relations") or {}).get("bounded_by_elements") or []),
                        _summarize_key_props(el, limit=6),
                    ]
                )

    # 2. elements_summary.csv
    elems_csv = sched_dir / "elements_summary.csv"
    with elems_csv.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["global_id", "ifc_class", "name", "storey", "disciplines", "type_name", "materials", "classifications"])
        for el in elements:
            tname = (el.get("type_ref") or {}).get("name") or ""
            mats = "; ".join(m.get("name") for m in (el.get("materials") or []) if m.get("name"))
            clfs = "; ".join(
                f"{c.get('system') or ''}:{c.get('code') or c.get('name') or ''}"
                for c in (el.get("classifications") or [])
            )
            w.writerow(
                [
                    el.get("global_id") or "",
                    el.get("ifc_class") or "",
                    el.get("name") or "",
                    el.get("storey") or "",
                    ";".join(el.get("disciplines") or []),
                    tname,
                    mats,
                    clfs,
                ]
            )

    # 3. materials_passport.md (for urban mining / LCA / Digital Building Logbook)
    mat_elements: dict[str, list[dict[str, Any]]] = defaultdict(list)
    mat_thicknesses: dict[str, set[float]] = defaultdict(set)
    for el in elements:
        for m in el.get("materials") or []:
            mname = m.get("name")
            if not mname:
                continue
            mat_elements[str(mname)].append(el)
            if isinstance(m.get("layer_thickness_m"), (int, float)):
                mat_thicknesses[str(mname)].add(round(float(m["layer_thickness_m"]), 4))

    mp_lines = [
        "---",
        f'title: {_yaml_str("Material & Component Passport: " + source_name)}',
        f'source_file: {_yaml_str(source_name)}',
        f'unique_materials: {len(mat_elements)}',
        "---",
        "",
        f"# Material & Component Passport: `{source_name}`",
        "",
        "← Back to [`00_Model_Overview.md`](../00_Model_Overview.md)",
        "",
        "| Material | Element Count | IFC Classes | Observed Layer Thicknesses (m) | Storeys |",
        "| :--- | ---: | :--- | :--- | :--- |",
    ]
    for mname in sorted(mat_elements.keys(), key=lambda k: (-len(mat_elements[k]), k)):
        mels = mat_elements[mname]
        classes = ", ".join(f"`{k}` ({v})" for k, v in Counter(e.get("ifc_class") for e in mels).most_common(3))
        thicks = ", ".join(f"{t:.3f}" for t in sorted(mat_thicknesses.get(mname, set()))[:5]) or "—"
        storeys = ", ".join(sorted({str(e.get("storey") or "Unassigned") for e in mels})[:4])
        mp_lines.append(f"| {_md_escape(mname, 50)} | {len(mels)} | {classes} | {thicks} | {_md_escape(storeys, 45)} |")
    mp_lines.append("")

    passport_md = sched_dir / "materials_passport.md"
    passport_md.write_text("\n".join(mp_lines), encoding="utf-8")

    return {
        "spaces_csv": str(spaces_csv),
        "elements_summary_csv": str(elems_csv),
        "materials_passport_md": str(passport_md),
    }


def write_markdown_atlas(
    output_dir: Path,
    manifest: dict[str, Any],
    compact_doc: dict[str, Any],
    discipline_counts: dict[str, int],
    slice_index: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Write the complete structured Markdown Atlas (overview + storeys + disciplines + schedules)."""
    storey_buckets, unassigned = group_elements_by_storey(manifest, compact_doc)
    src_name = manifest["source"]["filename"]

    overview = _write_overview_md(
        output_dir, manifest, compact_doc, storey_buckets, unassigned, discipline_counts, slice_index
    )
    storey_files = _write_storey_markdowns(output_dir, src_name, storey_buckets, unassigned)
    disc_files = _write_discipline_markdowns(output_dir, src_name, compact_doc)
    sched_files = _write_schedules(output_dir, src_name, compact_doc)

    return {
        "overview_md": str(overview),
        "storey_md_count": len(storey_files),
        "discipline_md_count": len(disc_files),
        **sched_files,
    }
