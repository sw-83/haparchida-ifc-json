# SPDX-License-Identifier: Apache-2.0
"""Storey-level JSON slicer for compact, LLM-context-friendly model slices."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from .disciplines import classify_disciplines, slugify


def annotate_disciplines(compact_doc: dict[str, Any]) -> dict[str, int]:
    """Tag every element in compact_doc with `disciplines` and return discipline counts."""
    counts: dict[str, int] = defaultdict(int)
    for el in compact_doc.get("elements", []):
        discs = classify_disciplines(el)
        el["disciplines"] = discs
        for d in discs:
            counts[d] += 1
    return dict(sorted(counts.items()))


def ordered_storeys_from_manifest(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract elevation-sorted IfcBuildingStorey entries from manifest spatial_tree."""
    storeys: list[dict[str, Any]] = []

    def _walk(nodes: list[dict[str, Any]]) -> None:
        for n in nodes:
            if n.get("ifc_class") == "IfcBuildingStorey":
                storeys.append(
                    {
                        "name": str(n.get("name") or f"Storey_{n.get('step_id')}"),
                        "global_id": n.get("global_id"),
                        "elevation_m": n.get("elevation_m"),
                        "contained_element_count": n.get("contained_element_count", 0),
                    }
                )
            _walk(n.get("children") or [])

    _walk(manifest.get("spatial_tree") or [])
    return storeys


def group_elements_by_storey(
    manifest: dict[str, Any],
    compact_doc: dict[str, Any],
) -> tuple[list[tuple[str, dict[str, Any], list[dict[str, Any]]]], list[dict[str, Any]]]:
    """Partition compact elements into elevation-ordered storey buckets + unassigned/model-wide bucket.

    Keys primarily by storey GlobalId (`storey_id`) so two buildings sharing a storey name
    (e.g., two 'Erdgeschoss' storeys) never collide.
    """
    manifest_storeys = ordered_storeys_from_manifest(manifest)
    by_gid: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_name_fallback: dict[str, list[dict[str, Any]]] = defaultdict(list)
    unassigned: list[dict[str, Any]] = []

    manifest_gids = {s["global_id"] for s in manifest_storeys if s.get("global_id")}

    for el in compact_doc.get("elements", []):
        st_id = el.get("storey_id")
        st_name = el.get("storey")
        if st_id and st_id in manifest_gids:
            by_gid[str(st_id)].append(el)
        elif el.get("ifc_class") == "IfcBuildingStorey" and el.get("global_id") in manifest_gids:
            by_gid[str(el["global_id"])].append(el)
        elif st_name:
            by_name_fallback[str(st_name)].append(el)
        elif el.get("ifc_class") == "IfcBuildingStorey" and el.get("name"):
            by_name_fallback[str(el["name"])].append(el)
        else:
            unassigned.append(el)

    seen_names: set[str] = set()
    buckets: list[tuple[str, dict[str, Any], list[dict[str, Any]]]] = []
    used_slugs: set[str] = set()

    for idx, smeta in enumerate(manifest_storeys, start=1):
        sname = smeta["name"]
        sgid = smeta.get("global_id")
        els = list(by_gid.get(sgid, [])) if sgid else []
        if sname not in seen_names and sname in by_name_fallback:
            els.extend(by_name_fallback[sname])
            seen_names.add(sname)
        base_fname = f"{idx:02d}_{slugify(sname, f'storey_{idx}')}"
        fname = f"{base_fname}_{sgid[:6]}" if base_fname in used_slugs and sgid else base_fname
        used_slugs.add(fname)
        buckets.append((fname, smeta, els))

    extra_idx = len(buckets) + 1
    for sname in sorted(k for k in by_name_fallback.keys() if k not in seen_names):
        fname = f"{extra_idx:02d}_{slugify(sname, f'storey_{extra_idx}')}"
        buckets.append((fname, {"name": sname, "global_id": None, "elevation_m": None}, by_name_fallback[sname]))
        extra_idx += 1

    return buckets, unassigned


def write_storey_json_slices(
    output_dir: Path,
    manifest: dict[str, Any],
    compact_doc: dict[str, Any],
) -> dict[str, Any]:
    """Write per-storey JSON slices into <output_dir>/storeys_json/ and return slice index."""
    slices_dir = output_dir / "storeys_json"
    slices_dir.mkdir(parents=True, exist_ok=True)

    buckets, unassigned = group_elements_by_storey(manifest, compact_doc)
    index_entries: list[dict[str, Any]] = []

    for fname, smeta, els in buckets:
        out_path = slices_dir / f"{fname}.json"
        payload = {
            "format": "haparchida-ifc-storey-slice",
            "format_version": "0.1.0",
            "source_file": compact_doc.get("source_file"),
            "schema": compact_doc.get("schema"),
            "storey": smeta,
            "element_count": len(els),
            "elements": els,
        }
        text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
        out_path.write_text(text, encoding="utf-8")
        index_entries.append(
            {
                "storey_name": smeta["name"],
                "elevation_m": smeta.get("elevation_m"),
                "file": f"storeys_json/{fname}.json",
                "element_count": len(els),
                "size_bytes": len(text.encode("utf-8")),
            }
        )

    if unassigned:
        out_path = slices_dir / "99_model_wide_and_unassigned.json"
        payload = {
            "format": "haparchida-ifc-storey-slice",
            "format_version": "0.1.0",
            "source_file": compact_doc.get("source_file"),
            "schema": compact_doc.get("schema"),
            "storey": {"name": "Model-Wide & Unassigned (Types, Systems, Spatial Root, Orphans)", "elevation_m": None},
            "element_count": len(unassigned),
            "elements": unassigned,
        }
        text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
        out_path.write_text(text, encoding="utf-8")
        index_entries.append(
            {
                "storey_name": "Model-Wide & Unassigned",
                "elevation_m": None,
                "file": "storeys_json/99_model_wide_and_unassigned.json",
                "element_count": len(unassigned),
                "size_bytes": len(text.encode("utf-8")),
            }
        )

    return {"slice_count": len(index_entries), "slices": index_entries}
