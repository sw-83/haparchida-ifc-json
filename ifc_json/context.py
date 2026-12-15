# SPDX-License-Identifier: Apache-2.0
"""Non-destructive `--context <registry.json>` feedback reader for haparchida-ifc-json.

Reads `haparchida.registry/1`, validates it against `context_v1.schema.json`, never
overwrites observed IFC fields, and produces `context_fills`, `cross_checks`,
`context_meta`, and echo-safe `origin: "context"` claims for `<slug>.card.json`.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

from ifc_json.contract import card_check

_FILLABLE_STATES = {"agreed", "decided", "single_source", "proposed_verified"}
_FILLABLE_CONF = {"exact", "high", "medium"}
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def _valid_context_str(key: str, val: Any) -> bool:
    if not isinstance(val, str) or not val.strip():
        return False
    if _EMAIL_RE.search(val) or card_check.has_local_path(val):
        return False
    vocab = card_check.vocab()
    spec = vocab["claim_keys"].get(key)
    if spec is None:
        return True
    kind = spec.get("type")
    if kind == "enum":
        return val in vocab[spec["table"]]["enum"]
    if kind == "pattern":
        return re.fullmatch(vocab[spec["table"]]["pattern"], val) is not None
    return True


def _esc_ptr(token: str) -> str:
    return token.replace("~", "~0").replace("/", "~1")


def _has_filename_discipline(filename: str) -> bool:
    cid, _rev = card_check.container_from_filename(filename)
    iso = card_check.parse_iso19650(cid)
    if iso and iso.get("role") and card_check.discipline_from_role(iso["role"]):
        return True
    val, _alias = card_check.match_phrase("discipline", re.sub(r"[_\-.]+", " ", Path(filename).stem))
    return bool(val)


def apply_registry_context(
    manifest: dict[str, Any],
    compact_doc: dict[str, Any],
    context_path: str | Path,
) -> dict[str, Any]:
    """Read `haparchida.registry/1` and compute non-destructive `context_fills` and `cross_checks`."""
    p = Path(context_path)
    if not p.is_file():
        raise FileNotFoundError(f"Context registry file not found: {p}")

    registry = json.loads(p.read_text(encoding="utf-8"))
    errors = card_check.validate_context(registry)
    if errors:
        raise ValueError("Invalid --context registry: " + "; ".join(errors[:5]))

    reg_sha = card_check.sha256_file(p)
    reg_ts = str((registry.get("producer") or {}).get("generated_at") or "")
    context_meta = {"registry_sha256": reg_sha, "registry_generated_at": reg_ts}
    warnings: list[str] = []

    # A registry is normally older than the run that reads it, so its date says nothing about staleness.
    # `context_stale` is raised only when the registry does not know this IFC file or links another version.
    src = manifest.get("source") or {}
    fname = Path(str(src.get("filename") or "")).name
    sha = str(src.get("sha256") or "").lower()
    expected_cid = card_check.card_id("haparchida-ifc-json", sha) if len(sha) == 64 else ""

    def _same_source(lk: dict[str, Any]) -> bool:
        # Exact identity: the card_id of this file, or its sha256 if the link carries one.
        if expected_cid and lk.get("card_id") == expected_cid:
            return True
        return bool(sha) and str(lk.get("sha256") or "").lower() == sha

    def _other_version(lk: dict[str, Any]) -> bool:
        # The link names this file but points to different content (another sha256 / card_id).
        # A card_id is made from the tool name and the sha256, so compare with the link's own tool.
        if not expected_cid:
            return False  # this file's content is unknown: nothing to compare
        lsha = str(lk.get("sha256") or "").lower()
        if lsha:
            return lsha != sha
        cid = lk.get("card_id")
        return bool(cid) and cid != card_check.card_id(str(lk.get("tool") or "haparchida-ifc-json"), sha)

    # Locate container entity linked to this IFC file
    linked_container: dict[str, Any] | None = None
    entities = [e for e in (registry.get("entities") or []) if isinstance(e, dict)]
    containers = [e for e in entities if e.get("type") == "container"]
    # 1st pass: exact card_id / sha256 match wins over any filename match on another entity.
    for ent in containers:
        if any(isinstance(lk, dict) and _same_source(lk) for lk in ent.get("links") or []):
            linked_container = ent
            break
    # 2nd pass: fall back to an exact filename match.
    if linked_container is None and fname:
        for ent in containers:
            name_links = [lk for lk in ent.get("links") or [] if isinstance(lk, dict) and lk.get("filename") == fname]
            if name_links:
                linked_container = ent
                # Stale only if every filename link points to another version of the file.
                if all(_other_version(lk) for lk in name_links):
                    warnings.append(
                        f"context_stale: registry links {fname} to a different file version "
                        "(sha256/card_id differs); re-run the orchestrator to refresh it"
                    )
                break

    context_fills: list[dict[str, Any]] = []
    context_claims_by_ref: dict[str, list[dict[str, Any]]] = {}

    if linked_container:
        resolved = linked_container.get("resolved") or {}
        has_disc = _has_filename_discipline(fname)
        for key in ("status", "suitability", "phase", "revision", "discipline", "title"):
            if key == "discipline" and has_disc:
                continue  # CARD_SPEC rule 2: never duplicate/override observed or derived IFC discipline
            slot = resolved.get(key)
            if not isinstance(slot, dict) or slot.get("state") not in _FILLABLE_STATES:
                continue
            conf = slot.get("confidence") or "medium"
            if conf not in _FILLABLE_CONF:
                continue
            val = slot.get("value")
            if not _valid_context_str(key, val):
                continue
            context_fills.append({
                "target": "doc",
                "entity": linked_container["key"],
                "key": key,
                "value": val,
                "state": slot.get("state"),
                "confidence": conf,
                "source_registry_sha256": reg_sha,
            })
            context_claims_by_ref.setdefault("doc", []).append({
                "key": key,
                "value": val,
                "raw": val,
                "origin": "context",
                "method": "context:registry.resolved",
                "evidence": f"registry:/entities/{_esc_ptr(linked_container['key'])}/resolved/{key}",
                "confidence": conf,
            })
    else:
        warnings.append(f"context_stale: IFC source {fname} was not linked in the supplied registry")

    # Fill storey level_code from registry if agreed/decided (supports multi-model list of GlobalIds)
    storey_by_gid: dict[str, dict[str, Any]] = {}
    for ent in entities:
        if ent.get("type") != "storey":
            continue
        gid_val = (ent.get("resolved") or {}).get("storey.global_id", {}).get("value")
        if isinstance(gid_val, list):
            for g in gid_val:
                if isinstance(g, str) and g.strip():
                    storey_by_gid[g.strip()] = ent
        elif isinstance(gid_val, str) and gid_val.strip():
            storey_by_gid[gid_val.strip()] = ent
        for cl in ent.get("claims") or []:
            if cl.get("key") == "storey.global_id" and isinstance(cl.get("value"), str) and cl["value"].strip():
                storey_by_gid.setdefault(cl["value"].strip(), ent)

    for el in compact_doc.get("elements") or []:
        if el.get("ifc_class") == "IfcBuildingStorey" and el.get("global_id") in storey_by_gid:
            ent = storey_by_gid[el["global_id"]]
            lvl_slot = (ent.get("resolved") or {}).get("level_code")
            if isinstance(lvl_slot, dict) and lvl_slot.get("state") in _FILLABLE_STATES:
                lvl_val = lvl_slot.get("value")
                conf = lvl_slot.get("confidence") or "medium"
                if conf in _FILLABLE_CONF and _valid_context_str("level_code", lvl_val):
                    sref = f"storey:{el['global_id']}"
                    context_fills.append({
                        "target": sref,
                        "entity": ent["key"],
                        "key": "level_code",
                        "value": lvl_val,
                        "state": lvl_slot.get("state"),
                        "confidence": conf,
                        "source_registry_sha256": reg_sha,
                    })
                    context_claims_by_ref.setdefault(sref, []).append({
                        "key": "level_code",
                        "value": lvl_val,
                        "raw": lvl_val,
                        "origin": "context",
                        "method": "context:registry.resolved",
                        "evidence": f"registry:/entities/{_esc_ptr(ent['key'])}/resolved/level_code",
                        "confidence": conf,
                    })

    cross_checks: list[dict[str, Any]] = []
    relevant_subjects = {linked_container["key"]} if linked_container else set()
    for q in registry.get("open_questions") or []:
        if not isinstance(q, dict):
            continue
        subj = str(q.get("subject") or q.get("entity") or "")
        # The hub writes the source as "<tool>:<file name>". "A.pdf" must not match "DATA.pdf".
        src_name = Path(str(q.get("source") or "").replace("\\", "/")).name
        same_file = bool(fname) and (src_name == fname or src_name.endswith(":" + fname))
        if subj in relevant_subjects or same_file or q.get("kind") in ("georeferencing_mismatch", "validation_failure"):
            cross_checks.append({
                "question_id": q.get("id") or q.get("question_id"),
                "kind": q.get("kind"),
                "subject": subj,
                "key": q.get("key"),
                "state": q.get("state", "open"),
                "title": q.get("title", ""),
            })

    return {
        "context_meta": context_meta,
        "context_fills": context_fills,
        "cross_checks": cross_checks,
        "context_claims_by_ref": context_claims_by_ref,
        "warnings": warnings,
    }
