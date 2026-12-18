# SPDX-License-Identifier: Apache-2.0
"""Vendor-neutral BIM parameter layer (ISO 23386 / bSDD-aligned) & sidecar injector.

Allows attaching or overriding non-IFC / external / AI-enriched parameters (JSON, YAML, or CSV)
onto compact element records independently of EXPRESS schemas, with explicit provenance:
- `neutral_injected`: new parameter added outside the source IFC
- `neutral_override`: intentional override of an existing IFC property (records original value)
- `sync_to_ifc`: True to materialize into `IfcPropertySet` on JSON -> IFC rebuild, False to keep JSON/MD/RAG-only.
"""

from __future__ import annotations

import csv
import io
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any


VALID_NEUTRAL_SOURCES = {"neutral_injected", "neutral_override", "ai_enriched", "external_schedule", "user"}
_TEXT_TYPES = {"string", "str", "text", "label"}
_NUMBER_RE = re.compile(r"-?(?:(?:0|[1-9]\d*)(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")
_MATCH_COLUMNS = {
    "match_global_id": "global_id",
    "match_ifc_class": "ifc_class",
    "match_storey": "storey",
    "match_name": "name",
    "match_tag": "tag",
    "match_type_name": "type_name",
    "match_material": "material",
    "match_discipline": "discipline",
}


def _infer_data_type(val: Any) -> str:
    if isinstance(val, bool):
        return "boolean"
    if isinstance(val, int):
        return "integer"
    if isinstance(val, float):
        return "real"
    if isinstance(val, list):
        return "list"
    if isinstance(val, dict):
        return "complex"
    return "string"


def _coerce_csv_value(raw: str, data_type: str | None) -> Any:
    s = raw.strip()
    dt = (data_type or "").strip().lower()
    if dt in ("bool", "boolean"):
        return s.lower() in ("true", "1", "yes", "ja")
    if dt in ("int", "integer"):
        try:
            return int(s)
        except ValueError:
            return s
    if dt in ("float", "real", "number"):
        try:
            return float(s)
        except ValueError:
            return s
    if dt in ("list", "json", "complex"):
        try:
            return json.loads(s)
        except Exception:
            return [x.strip() for x in s.split(";") if x.strip()]
    if dt in _TEXT_TYPES:
        return s
    # Auto-detect simple scalars when data_type is omitted. "007" is a code and "nan" a word, not a number.
    if s.lower() in ("true", "false"):
        return s.lower() == "true"
    if _NUMBER_RE.fullmatch(s):
        return float(s) if set(s) & set(".eE") else int(s)
    return s


def _read_csv(path: Path) -> list[tuple[int, dict[str, str]]]:
    """(line number, row) of a parameter CSV; comma, semicolon or tab, with or without byte order mark."""
    data = path.read_bytes()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", errors="replace")
    header = next((line for line in text.splitlines() if line.strip()), "")
    delimiter = max(",;\t", key=header.count)
    reader = csv.DictReader(io.StringIO(text, newline=""), delimiter=delimiter)
    out = []
    for row in reader:
        clean = {str(k).strip(): (v or "").strip() for k, v in row.items() if isinstance(k, str) and not isinstance(v, list)}
        if any(clean.values()):
            out.append((reader.line_num, clean))
    return out


def load_neutral_param_rules(path: str | Path) -> list[dict[str, Any]]:
    """Load vendor-neutral parameter rules from a JSON, YAML, or CSV sidecar file.

    Supported JSON/YAML top-level shapes:
    - `{"parameters": [ { "match": {...}, "group": "...", "name": "...", "value": ..., ... } ]}`
    - `[ { "match": {...}, "group": "...", "name": "...", "value": ..., ... } ]`

    Supported CSV columns:
    `match_global_id, match_ifc_class, match_storey, match_name, match_tag, match_type_name,
     match_material, match_discipline, group, name, value, unit, data_type, source,
     standard_uri, standard_code, sync_to_ifc, ifc_pset_target, override_pset, override_property, reason`
    A CSV rule needs a match column; `*` in one of them means every element.
    """
    p = Path(path)
    suffix = p.suffix.lower()

    if suffix == ".json":
        raw = json.loads(p.read_text(encoding="utf-8-sig"))
        rules = raw.get("parameters", []) if isinstance(raw, dict) else raw
        if not isinstance(rules, list):
            raise ValueError(f"Expected list or {{'parameters': [...]}} in {p}")
        return [_normalize_rule(r) for r in rules]

    if suffix in (".yaml", ".yml"):
        import yaml

        raw = yaml.safe_load(p.read_text(encoding="utf-8-sig"))
        rules = raw.get("parameters", []) if isinstance(raw, dict) else raw
        if not isinstance(rules, list):
            raise ValueError(f"Expected list or {{'parameters': [...]}} in {p}")
        return [_normalize_rule(r) for r in rules]

    if suffix == ".csv":
        rules_out: list[dict[str, Any]] = []
        for line, row in _read_csv(p):
            stated = {mkey: row[col] for col, mkey in _MATCH_COLUMNS.items() if row.get(col)}
            match = {mkey: v for mkey, v in stated.items() if v != "*"}
            if not stated:
                raise ValueError(
                    f"{p.name}, line {line}: the rule names no element. Fill one of the columns {', '.join(_MATCH_COLUMNS)}, "
                    "or write * in one of them for every element."
                )
            dt = (row.get("data_type") or "").strip() or None
            val = _coerce_csv_value(row.get("value") or "", dt)
            sync_raw = (row.get("sync_to_ifc") or "true").strip().lower()
            sync_to_ifc = sync_raw not in ("false", "0", "no", "nein")
            overrides_ifc = None
            if (row.get("override_pset") or "").strip() and (row.get("override_property") or "").strip():
                overrides_ifc = {
                    "pset": row["override_pset"].strip(),
                    "property": row["override_property"].strip(),
                }
            rules_out.append(
                _normalize_rule(
                    {
                        "match": match,
                        "group": (row.get("group") or "Neutral_Parameters").strip(),
                        "name": (row.get("name") or "").strip(),
                        "value": val,
                        "unit": (row.get("unit") or "").strip() or None,
                        "data_type": dt,
                        "source": (row.get("source") or "").strip() or None,
                        "standard_uri": (row.get("standard_uri") or "").strip() or None,
                        "standard_code": (row.get("standard_code") or "").strip() or None,
                        "sync_to_ifc": sync_to_ifc,
                        "ifc_pset_target": (row.get("ifc_pset_target") or "").strip() or None,
                        "overrides_ifc": overrides_ifc,
                        "reason": (row.get("reason") or "").strip() or None,
                    }
                )
            )
        return rules_out

    raise ValueError(f"Unsupported neutral parameter file format: {p.suffix} (use .json, .yaml, or .csv)")


def _normalize_rule(rule: dict[str, Any]) -> dict[str, Any]:
    name = str(rule.get("name") or "").strip()
    if not name:
        raise ValueError(f"Neutral parameter rule missing required 'name': {rule!r}")
    group = str(rule.get("group") or "Neutral_Parameters").strip()
    val = rule.get("value")
    if str(rule.get("data_type") or "").lower() in _TEXT_TYPES and isinstance(val, (int, float)):
        val = str(val)
    overrides_ifc = rule.get("overrides_ifc")
    source = str(rule.get("source") or ("neutral_override" if overrides_ifc else "neutral_injected")).strip()
    if source not in VALID_NEUTRAL_SOURCES:
        source = "neutral_injected"
    sync_to_ifc = bool(rule.get("sync_to_ifc", True))
    ifc_pset_target = rule.get("ifc_pset_target")
    if sync_to_ifc and not ifc_pset_target:
        if isinstance(overrides_ifc, dict) and overrides_ifc.get("pset"):
            ifc_pset_target = str(overrides_ifc["pset"])
        else:
            ifc_pset_target = group
    return {
        "match": dict(rule.get("match") or {}),
        "group": group,
        "name": name,
        "value": val,
        "unit": rule.get("unit"),
        "data_type": rule.get("data_type") or _infer_data_type(val),
        "source": source,
        "standard_uri": rule.get("standard_uri"),
        "standard_code": rule.get("standard_code"),
        "sync_to_ifc": sync_to_ifc,
        "ifc_pset_target": ifc_pset_target if sync_to_ifc else None,
        "overrides_ifc": overrides_ifc if isinstance(overrides_ifc, dict) else None,
        "reason": rule.get("reason"),
    }


def _element_matches(el: dict[str, Any], match: dict[str, Any]) -> bool:
    """Return True if an element satisfies all key/value match constraints (empty match = all elements)."""
    if not match:
        return True
    for k, expected in match.items():
        exp_list = expected if isinstance(expected, list) else [expected]
        exp_strs = {str(x).strip().lower() for x in exp_list}
        if k == "global_id":
            if str(el.get("global_id") or "").lower() not in exp_strs:
                return False
        elif k == "ifc_class":
            actual_cls = str(el.get("ifc_class") or "").lower()
            # Match exact class OR standard/elemented subtypes (e.g. "IfcWall" matches "IfcWallStandardCase")
            if actual_cls not in exp_strs and not any(
                actual_cls in (f"{e}standardcase", f"{e}elementedcase") for e in exp_strs
            ):
                return False
        elif k == "storey":
            if str(el.get("storey") or "").lower() not in exp_strs:
                return False
        elif k == "name":
            actual = str(el.get("name") or "").lower()
            if not any(e in actual for e in exp_strs):
                return False
        elif k == "tag":
            if str(el.get("tag") or "").lower() not in exp_strs:
                return False
        elif k == "type_name":
            tname = str((el.get("type_ref") or {}).get("name") or "").lower()
            if not any(e in tname for e in exp_strs):
                return False
        elif k == "material":
            mats = [str(m.get("name") or "").lower() for m in (el.get("materials") or [])]
            if not any(any(e in m for m in mats) for e in exp_strs):
                return False
        elif k == "discipline":
            discs = {str(d).lower() for d in (el.get("disciplines") or [])}
            if not (discs & exp_strs):
                return False
        else:
            # Generic attribute/field fallback
            if str(el.get(k) or "").lower() not in exp_strs:
                return False
    return True


def _ifc_value(slot: Any) -> Any:
    """Value of the source IFC, also when an earlier rule has already replaced it."""
    if not isinstance(slot, dict):
        return slot
    return slot.get("original_ifc_value") if slot.get("source") == "neutral_override" else slot.get("value")


def apply_neutral_parameters(
    compact_doc: dict[str, Any],
    rules: list[dict[str, Any]],
) -> dict[str, Any]:
    """Attach vendor-neutral parameters onto matching elements in `compact_doc` (in-place).

    Returns a catalog summary for `00_manifest.json -> vocabulary.neutral_parameters`.
    """
    applied_total = 0
    override_total = 0
    sync_true_total = 0
    sync_false_total = 0
    group_counts: Counter[str] = Counter()
    param_catalog: dict[str, set[str]] = {}

    for el in compact_doc.get("elements", []):
        el.setdefault("neutral_parameters", {})

    for rule in rules:
        for el in compact_doc.get("elements", []):
            if not _element_matches(el, rule["match"]):
                continue
            group = rule["group"]
            name = rule["name"]
            entry: dict[str, Any] = {
                "value": rule["value"],
                "unit": rule["unit"],
                "data_type": rule["data_type"],
                "source": rule["source"],
                "standard_uri": rule["standard_uri"],
                "standard_code": rule["standard_code"],
                "sync_to_ifc": rule["sync_to_ifc"],
                "ifc_pset_target": rule["ifc_pset_target"],
            }
            if rule["reason"]:
                entry["reason"] = rule["reason"]

            # Detect intentional override of an existing IFC property (explicit or implicit same target)
            ov = rule.get("overrides_ifc")
            if ov and ov.get("pset") and ov.get("property"):
                t_pset = str(ov["pset"])
                t_prop = str(ov["property"])
                orig_val = _ifc_value((el.get("properties") or {}).get(t_pset, {}).get(t_prop))
                entry["source"] = "neutral_override"
                entry["overrides_ifc"] = {
                    "pset": t_pset,
                    "property": t_prop,
                    "original_ifc_value": orig_val,
                }
                entry["ifc_pset_target"] = t_pset if rule["sync_to_ifc"] else None
                # Reflect effective override in properties while tagging provenance clearly
                el.setdefault("properties", {}).setdefault(t_pset, {})[t_prop] = {
                    "value": rule["value"],
                    "source": "neutral_override",
                    "original_ifc_value": orig_val,
                    "unit": rule["unit"],
                }
                override_total += 1
            elif rule["sync_to_ifc"] and rule["ifc_pset_target"]:
                t_pset = rule["ifc_pset_target"]
                existing = (el.get("properties") or {}).get(t_pset, {}).get(name)
                if existing is not None:
                    orig_val = _ifc_value(existing)
                    entry["source"] = "neutral_override"
                    entry["overrides_ifc"] = {
                        "pset": t_pset,
                        "property": name,
                        "original_ifc_value": orig_val,
                    }
                    el["properties"][t_pset][name] = {
                        "value": rule["value"],
                        "source": "neutral_override",
                        "original_ifc_value": orig_val,
                        "unit": rule["unit"],
                    }
                    override_total += 1

            el["neutral_parameters"].setdefault(group, {})[name] = entry
            applied_total += 1
            group_counts[group] += 1
            param_catalog.setdefault(group, set()).add(name)
            if rule["sync_to_ifc"]:
                sync_true_total += 1
            else:
                sync_false_total += 1

    # Remove empty neutral_parameters dicts when zero rules applied to an element (keeps compact JSON clean)
    for el in compact_doc.get("elements", []):
        if not el.get("neutral_parameters"):
            el.pop("neutral_parameters", None)

    return {
        "rules_loaded": len(rules),
        "parameters_applied": applied_total,
        "overrides_applied": override_total,
        "sync_to_ifc_count": sync_true_total,
        "json_only_count": sync_false_total,
        "groups": {g: sorted(v) for g, v in sorted(param_catalog.items())},
        "group_counts": dict(sorted(group_counts.items())),
    }
