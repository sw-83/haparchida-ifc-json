# SPDX-License-Identifier: Apache-2.0
"""Cross-comparison engine between AI-Compact JSON, Light ifcJSON, and Strict ifcJSON.

Detects conversion discrepancies independently from the serialized JSON outputs and
produces an LLM-ready adjudication queue so an LLM can assist in diagnosing edge cases.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from .scope import is_compact_class


def _is_semantic_target(ifc_type: str, schema: str | None = None) -> bool:
    """True when strict ifcJSON objects of this class must appear in compact JSON (see `scope`)."""
    return is_compact_class(ifc_type, schema)


def _unwrap_ifcjson_scalar(val: Any) -> Any:
    """Unwrap ifcJSON typed scalar dicts like {'type': 'IfcLabel', 'value': 'T30'}."""
    if isinstance(val, dict) and "type" in val and "value" in val and len(val) == 2:
        return _unwrap_ifcjson_scalar(val["value"])
    if isinstance(val, list):
        return [_unwrap_ifcjson_scalar(v) for v in val]
    return val


def _extract_strict_pset_map(strict_doc: dict[str, Any]) -> dict[str, dict[str, dict[str, Any]]]:
    """Reconstruct {element_global_id: {pset_name: {prop_name: value}}} purely from strict_ifcjson."""
    by_gid: dict[str, dict[str, Any]] = {}
    for item in strict_doc.get("data", []):
        gid = item.get("globalId")
        if gid:
            by_gid[gid] = item

    # Map type_gid -> list of direct psets defined on that type
    type_psets: dict[str, dict[str, dict[str, Any]]] = defaultdict(lambda: defaultdict(dict))
    for gid, item in by_gid.items():
        has_psets = item.get("hasPropertySets") or []
        for pset_ref in has_psets:
            pset_obj = by_gid.get(pset_ref.get("ref", "")) if isinstance(pset_ref, dict) else None
            if pset_obj:
                _ingest_pset_or_qto(pset_obj, type_psets[gid])

    # Map element_gid -> type_gid via IfcRelDefinesByType
    el_to_type: dict[str, str] = {}
    for item in strict_doc.get("data", []):
        if item.get("type") == "IfcRelDefinesByType":
            rel_type = item.get("relatingType")
            t_gid = rel_type.get("ref") if isinstance(rel_type, dict) else None
            if not t_gid:
                continue
            for rel_obj in item.get("relatedObjects") or []:
                o_gid = rel_obj.get("ref") if isinstance(rel_obj, dict) else None
                if o_gid:
                    el_to_type[o_gid] = t_gid

    # Map element_gid -> property definitions via IfcRelDefinesByProperties
    el_pdefs: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in strict_doc.get("data", []):
        if item.get("type") == "IfcRelDefinesByProperties":
            pdef = item.get("relatingPropertyDefinition")
            pdef_obj = by_gid.get(pdef.get("ref", "")) if isinstance(pdef, dict) else None
            if not pdef_obj:
                continue
            for rel_obj in item.get("relatedObjects") or []:
                o_gid = rel_obj.get("ref") if isinstance(rel_obj, dict) else None
                if o_gid:
                    el_pdefs[o_gid].append(pdef_obj)

    # Same rule as the parser: property sets that share a name on one element are never merged;
    # each copy is keyed `<Name> #<GlobalId>`.
    el_psets: dict[str, dict[str, dict[str, Any]]] = defaultdict(lambda: defaultdict(dict))
    el_duplicated: dict[str, dict[str, set[str]]] = defaultdict(dict)
    for o_gid, pdefs in el_pdefs.items():
        name_count = Counter(p.get("name") for p in pdefs if p.get("name"))
        for pdef_obj in pdefs:
            name = pdef_obj.get("name")
            if name and name_count[name] > 1:
                key = f"{name} #{pdef_obj.get('globalId')}"
                tmp: dict[str, dict[str, Any]] = defaultdict(dict)
                _ingest_pset_or_qto(pdef_obj, tmp)
                el_psets[o_gid][key] = dict(tmp.get(name, {}))
                el_duplicated[o_gid].setdefault(name, set()).update(tmp.get(name, {}).keys())
            else:
                _ingest_pset_or_qto(pdef_obj, el_psets[o_gid])

    # Merge type-inherited psets into elements (direct wins on collision). For a duplicated name
    # the type's values stay under the plain name, without the keys the copies already hold.
    for o_gid, t_gid in el_to_type.items():
        for pname, pdict in type_psets.get(t_gid, {}).items():
            direct_keys = el_duplicated.get(o_gid, {}).get(pname)
            for k, v in pdict.items():
                if direct_keys is not None and k in direct_keys:
                    continue
                el_psets[o_gid][pname].setdefault(k, v)
    for o_gid in list(el_psets):
        for pname in [n for n, d in el_psets[o_gid].items() if not d]:
            del el_psets[o_gid][pname]

    return el_psets


def _ingest_pset_or_qto(pset_obj: dict[str, Any], target: dict[str, dict[str, Any]]) -> None:
    pname = pset_obj.get("name")
    if not pname:
        return
    p_type = pset_obj.get("type", "")
    if p_type == "IfcPropertySet":
        for prop in pset_obj.get("hasProperties") or []:
            if not isinstance(prop, dict):
                continue
            k = prop.get("name")
            if not k:
                continue
            if "nominalValue" in prop:
                target[pname][k] = _unwrap_ifcjson_scalar(prop["nominalValue"])
            elif "enumerationValues" in prop:
                target[pname][k] = _unwrap_ifcjson_scalar(prop["enumerationValues"])
            elif "listValues" in prop:
                target[pname][k] = _unwrap_ifcjson_scalar(prop["listValues"])
    elif p_type == "IfcElementQuantity":
        for q in pset_obj.get("quantities") or []:
            if not isinstance(q, dict):
                continue
            k = q.get("name")
            if not k:
                continue
            for qfield in ("lengthValue", "areaValue", "volumeValue", "weightValue", "countValue", "timeValue"):
                if qfield in q:
                    target[pname][k] = _unwrap_ifcjson_scalar(q[qfield])
                    break
    elif p_type.endswith("Properties"):
        # IfcPreDefinedPropertySet (e.g. IfcDoorLiningProperties, IfcWindowPanelProperties):
        # attributes in ifcJSON are camelCase; convert first letter to UpperCase to match IFC attribute names
        skip = {"type", "globalId", "ownerHistory", "name", "description", "stepId", "shapeAspectStyle"}
        for k, v in pset_obj.items():
            if k in skip or v is None or isinstance(v, dict):
                continue
            pascal_k = k[0].upper() + k[1:]
            target[pname][pascal_k] = _unwrap_ifcjson_scalar(v)


def _values_equivalent(a: Any, b: Any) -> bool:
    if a == b:
        return True
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) <= 1e-4
    if str(a).strip() == str(b).strip():
        return True
    return False


def _make_llm_prompt(diff: dict[str, Any]) -> str:
    return (
        f"Adjudicate IFC-to-JSON conversion discrepancy [{diff['diff_id']}] "
        f"(category={diff['category']}, severity={diff['severity']}, "
        f"entity={diff['ifc_class']} {diff.get('global_id') or 'NO_GUID'}): "
        f"compact={diff.get('compact_value')!r} vs strict_ifcjson={diff.get('strict_ifcjson_value')!r}. "
        f"Determine whether this difference is (A) intentional AI-compact simplification, "
        f"(B) unit/type normalization difference, or (C) conversion bug requiring a parser fix, "
        f"and propose the canonical value."
    )


def compare_outputs(
    *,
    raw_ifc_bytes: int,
    compact_doc: dict[str, Any],
    light_doc: dict[str, Any],
    strict_doc: dict[str, Any],
    compact_bytes: int,
    light_bytes: int,
    strict_bytes: int,
) -> dict[str, Any]:
    """Compare compact JSON, light ifcJSON, and strict ifcJSON and produce diff + LLM adjudication queue."""
    diffs: list[dict[str, Any]] = []
    diff_counter = 0

    def _add_diff(
        *,
        severity: str,
        category: str,
        ifc_class: str,
        global_id: str | None,
        field_path: str,
        compact_value: Any,
        light_value: Any,
        strict_value: Any,
        note: str,
    ) -> None:
        nonlocal diff_counter
        diff_counter += 1
        entry = {
            "diff_id": f"DIFF-{diff_counter:04d}",
            "severity": severity,
            "category": category,
            "ifc_class": ifc_class,
            "global_id": global_id,
            "field_path": field_path,
            "compact_value": compact_value,
            "light_ifcjson_value": light_value,
            "strict_ifcjson_value": strict_value,
            "note": note,
        }
        entry["llm_adjudication_prompt"] = _make_llm_prompt(entry)
        diffs.append(entry)

    compact_by_gid: dict[str, dict[str, Any]] = {
        e["global_id"]: e for e in compact_doc.get("elements", []) if e.get("global_id")
    }
    light_by_gid: dict[str, dict[str, Any]] = {
        e["globalId"]: e for e in light_doc.get("data", []) if e.get("globalId")
    }
    strict_by_gid: dict[str, dict[str, Any]] = {
        e["globalId"]: e for e in strict_doc.get("data", []) if e.get("globalId")
    }

    # 1. Entity coverage parity (strict -> compact & light)
    strict_semantic_gids = {
        gid for gid, obj in strict_by_gid.items()
        if _is_semantic_target(obj.get("type", ""), compact_doc.get("schema"))
    }
    for gid in sorted(strict_semantic_gids):
        s_obj = strict_by_gid[gid]
        s_cls = s_obj.get("type", "Unknown")
        in_compact = gid in compact_by_gid
        in_light = gid in light_by_gid
        if not in_compact and s_cls != "IfcProject":
            _add_diff(
                severity="error",
                category="missing_entity_in_compact",
                ifc_class=s_cls,
                global_id=gid,
                field_path="elements[]",
                compact_value=None,
                light_value=in_light,
                strict_value=True,
                note=f"Semantic entity {s_cls} present in strict ifcJSON is missing from compact JSON.",
            )
        if not in_light:
            _add_diff(
                severity="error",
                category="missing_entity_in_light",
                ifc_class=s_cls,
                global_id=gid,
                field_path="data[]",
                compact_value=in_compact,
                light_value=False,
                strict_value=True,
                note=f"Semantic entity {s_cls} present in strict ifcJSON is missing from light ifcJSON.",
            )

    # 2. Property & Quantity fidelity parity (strict reconstructed psets -> compact)
    strict_psets = _extract_strict_pset_map(strict_doc)
    checked_properties = 0
    matched_properties = 0
    for gid, pset_map in sorted(strict_psets.items()):
        c_el = compact_by_gid.get(gid)
        if c_el is None:
            continue
        c_cls = c_el.get("ifc_class", "Unknown")
        # Combine compact properties + quantities for lookup (preserve neutral_override original value for forward parity)
        c_combined: dict[str, dict[str, Any]] = {}
        c_override_orig: dict[tuple[str, str], Any] = {}
        for pname, pdict in c_el.get("properties", {}).items():
            c_combined[pname] = {}
            for k, v in pdict.items():
                if isinstance(v, dict):
                    c_combined[pname][k] = v.get("value")
                    if v.get("source") == "neutral_override" and "original_ifc_value" in v:
                        c_override_orig[(pname, k)] = v["original_ifc_value"]
                else:
                    c_combined[pname][k] = v
        for qname, qdict in c_el.get("quantities", {}).items():
            c_combined[qname] = {k: v.get("value") if isinstance(v, dict) else v for k, v in qdict.items()}

        for pname, props in sorted(pset_map.items()):
            for k, s_val in sorted(props.items()):
                checked_properties += 1
                if pname not in c_combined or k not in c_combined[pname]:
                    _add_diff(
                        severity="warning",
                        category="missing_property",
                        ifc_class=c_cls,
                        global_id=gid,
                        field_path=f"{pname}.{k}",
                        compact_value=None,
                        light_value=s_val,
                        strict_value=s_val,
                        note=f"Property {pname}.{k} exists in strict ifcJSON but was not found in compact JSON.",
                    )
                else:
                    c_val = c_override_orig[(pname, k)] if (pname, k) in c_override_orig else c_combined[pname][k]
                    if _values_equivalent(c_val, s_val):
                        matched_properties += 1
                    else:
                        _add_diff(
                            severity="warning",
                            category="value_mismatch",
                            ifc_class=c_cls,
                            global_id=gid,
                            field_path=f"{pname}.{k}",
                            compact_value=c_val,
                            light_value=s_val,
                            strict_value=s_val,
                            note=f"Value differs between compact JSON ({c_val!r}) and strict ifcJSON ({s_val!r}).",
                        )

    # 3. Compression & Token Budget Metrics
    def _est_tokens(num_bytes: int) -> int:
        return max(1, num_bytes // 4)

    metrics = {
        "raw_ifc_bytes": raw_ifc_bytes,
        "raw_ifc_est_tokens": _est_tokens(raw_ifc_bytes),
        "strict_ifcjson_bytes": strict_bytes,
        "strict_ifcjson_est_tokens": _est_tokens(strict_bytes),
        "light_ifcjson_bytes": light_bytes,
        "light_ifcjson_est_tokens": _est_tokens(light_bytes),
        "compact_json_bytes": compact_bytes,
        "compact_json_est_tokens": _est_tokens(compact_bytes),
        "compact_vs_raw_ratio": round(compact_bytes / raw_ifc_bytes, 4) if raw_ifc_bytes else None,
        "compact_vs_strict_ratio": round(compact_bytes / strict_bytes, 4) if strict_bytes else None,
    }

    severity_counts = {"error": 0, "warning": 0, "info": 0}
    for d in diffs:
        severity_counts[d["severity"]] = severity_counts.get(d["severity"], 0) + 1

    return {
        "format": "haparchida-ifc-comparison-diff",
        "format_version": "0.1.0",
        "summary": {
            "strict_semantic_entities": len(strict_semantic_gids),
            "compact_entities": len(compact_by_gid),
            "light_entities": len(light_by_gid),
            "properties_checked": checked_properties,
            "properties_matched": matched_properties,
            "property_match_rate": round(matched_properties / checked_properties, 4)
            if checked_properties
            else 1.0,
            "total_diffs": len(diffs),
            "severity_counts": severity_counts,
            "llm_adjudication_required": len(diffs) > 0,
        },
        "compression_metrics": metrics,
        "diffs": diffs,
    }


def render_comparison_markdown(report: dict[str, Any], source_name: str) -> str:
    """Render a clean human- & LLM-readable Markdown summary of the cross-comparison."""
    s = report["summary"]
    m = report["compression_metrics"]
    lines = [
        "---",
        f'source_file: "{source_name}"',
        'report_type: "ifc_json_cross_comparison"',
        f'total_diffs: {s["total_diffs"]}',
        f'property_match_rate: {s["property_match_rate"]}',
        "---",
        "",
        f"# Cross-Comparison Report: `{source_name}`",
        "",
        "## 1. Parity Summary (AI-Compact vs. Light `ifcJSON` vs. Strict `ifcJSON`)",
        "",
        "| Metric | Value |",
        "| :--- | ---: |",
        f"| Strict `ifcJSON` semantic entities | {s['strict_semantic_entities']} |",
        f"| AI-Compact JSON entities | {s['compact_entities']} |",
        f"| Light `ifcJSON` root entities | {s['light_entities']} |",
        f"| Properties & quantities checked | {s['properties_checked']} |",
        f"| Properties & quantities matched | {s['properties_matched']} ({s['property_match_rate'] * 100:.1f}%) |",
        f"| Total discrepancies | {s['total_diffs']} (errors: {s['severity_counts']['error']}, warnings: {s['severity_counts']['warning']}) |",
        "",
        "## 2. Size & Token Compression",
        "",
        "| Representation | Size (bytes) | Est. Tokens | Ratio vs. Raw IFC |",
        "| :--- | ---: | ---: | ---: |",
        f"| Raw IFC STEP (`.ifc`) | {m['raw_ifc_bytes']:,} | {m['raw_ifc_est_tokens']:,} | 1.00× |",
        f"| Strict `ifcJSON` | {m['strict_ifcjson_bytes']:,} | {m['strict_ifcjson_est_tokens']:,} | {m['strict_ifcjson_bytes'] / max(1, m['raw_ifc_bytes']):.2f}× |",
        f"| Light `ifcJSON` | {m['light_ifcjson_bytes']:,} | {m['light_ifcjson_est_tokens']:,} | {m['light_ifcjson_bytes'] / max(1, m['raw_ifc_bytes']):.2f}× |",
        f"| **AI-Compact JSON** | **{m['compact_json_bytes']:,}** | **{m['compact_json_est_tokens']:,}** | **{m['compact_json_bytes'] / max(1, m['raw_ifc_bytes']):.2f}×** |",
        "",
        "## 3. Discrepancies & LLM Adjudication Queue",
        "",
    ]
    diffs = report.get("diffs", [])
    if not diffs:
        lines.append("No discrepancies detected between AI-Compact JSON, Light `ifcJSON`, and Strict `ifcJSON`.")
    else:
        lines.extend(
            [
                "| Diff ID | Severity | Category | Entity | Field | Compact | Strict `ifcJSON` |",
                "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
            ]
        )
        for d in diffs[:50]:
            lines.append(
                f"| `{d['diff_id']}` | `{d['severity']}` | `{d['category']}` | "
                f"`{d['ifc_class']}` (`{d.get('global_id') or '—'}`) | `{d['field_path']}` | "
                f"`{d.get('compact_value')}` | `{d.get('strict_ifcjson_value')}` |"
            )
        if len(diffs) > 50:
            lines.append(f"\n*… {len(diffs) - 50} additional discrepancies recorded in `.comparison_diff.json`.*")
        lines.extend(
            [
                "",
                "### Sample LLM Adjudication Prompts",
                "",
            ]
        )
        for d in diffs[:10]:
            lines.append(f"- **{d['diff_id']}:** {d['llm_adjudication_prompt']}")

    lines.append("")
    return "\n".join(lines)
