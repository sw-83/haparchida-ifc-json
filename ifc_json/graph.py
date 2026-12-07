# SPDX-License-Identifier: Apache-2.0
"""Plain-file BOT-aligned Knowledge Graph exporter (_graph/nodes.csv, _graph/edges.csv)."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

import ifcopenshell


def _node_id(entity: Any) -> str:
    gid = getattr(entity, "GlobalId", None)
    return str(gid) if gid else f"#{entity.id()}"


def export_bot_graph_csv(
    output_dir: Path,
    model: ifcopenshell.file,
    compact_doc: dict[str, Any],
) -> dict[str, Any]:
    """Export deterministic zero-DB nodes.csv and edges.csv capturing explicit IFC/BOT topology."""
    graph_dir = output_dir / "_graph"
    graph_dir.mkdir(parents=True, exist_ok=True)

    # Index compact metadata by GlobalId / step_id for rich node attributes
    compact_by_id: dict[str, dict[str, Any]] = {}
    for el in compact_doc.get("elements", []):
        nid = el.get("global_id") or f"#{el.get('step_id')}"
        compact_by_id[nid] = el

    nodes: dict[str, dict[str, str]] = {}
    edges: set[tuple[str, str, str, str, str]] = set()

    def _ensure_node(
        nid: str,
        ifc_class: str,
        name: str = "",
        storey: str = "",
        disciplines: str = "",
        spatial_path: str = "",
    ) -> None:
        if nid in nodes:
            return
        c = compact_by_id.get(nid)
        if c:
            nodes[nid] = {
                "node_id": nid,
                "ifc_class": str(c.get("ifc_class") or ifc_class),
                "name": str(c.get("name") or name or ""),
                "storey": str(c.get("storey") or storey or ""),
                "disciplines": ";".join(c.get("disciplines") or []),
                "spatial_path": str(c.get("spatial_path") or spatial_path or ""),
            }
        else:
            nodes[nid] = {
                "node_id": nid,
                "ifc_class": ifc_class,
                "name": name or "",
                "storey": storey or "",
                "disciplines": disciplines or "",
                "spatial_path": spatial_path or "",
            }

    # Seed all semantic compact elements as nodes
    for nid, el in compact_by_id.items():
        _ensure_node(nid, str(el.get("ifc_class") or "Unknown"))

    # 1. AGGREGATES (IfcRelAggregates: Project -> Site -> Building -> Storey -> Space; Assembly -> Parts)
    for rel in model.by_type("IfcRelAggregates"):
        parent = getattr(rel, "RelatingObject", None)
        if not parent:
            continue
        pid = _node_id(parent)
        _ensure_node(pid, parent.is_a(), str(getattr(parent, "Name", "") or ""))
        for child in getattr(rel, "RelatedObjects", None) or []:
            cid = _node_id(child)
            _ensure_node(cid, child.is_a(), str(getattr(child, "Name", "") or ""))
            edges.add((pid, cid, "AGGREGATES", "IfcRelAggregates", "explicit"))

    # 2. CONTAINS (IfcRelContainedInSpatialStructure: Storey/Space -> Element)
    for rel in model.by_type("IfcRelContainedInSpatialStructure"):
        struct = getattr(rel, "RelatingStructure", None)
        if not struct:
            continue
        sid = _node_id(struct)
        _ensure_node(sid, struct.is_a(), str(getattr(struct, "Name", "") or ""))
        for el in getattr(rel, "RelatedElements", None) or []:
            eid = _node_id(el)
            _ensure_node(eid, el.is_a(), str(getattr(el, "Name", "") or ""))
            edges.add((sid, eid, "CONTAINS", "IfcRelContainedInSpatialStructure", "explicit"))

    # 3. VOIDS / FILLS / HOSTED_BY (Wall -> Opening -> Door/Window)
    opening_to_host: dict[str, str] = {}
    for rel in model.by_type("IfcRelVoidsElement"):
        host = getattr(rel, "RelatingBuildingElement", None)
        op = getattr(rel, "RelatedOpeningElement", None)
        if host and op:
            hid, oid = _node_id(host), _node_id(op)
            _ensure_node(hid, host.is_a(), str(getattr(host, "Name", "") or ""))
            _ensure_node(oid, op.is_a(), str(getattr(op, "Name", "") or ""))
            edges.add((hid, oid, "VOIDS", "IfcRelVoidsElement", "explicit"))
            opening_to_host[oid] = hid

    for rel in model.by_type("IfcRelFillsElement"):
        op = getattr(rel, "RelatingOpeningElement", None)
        filler = getattr(rel, "RelatedBuildingElement", None)
        if op and filler:
            oid, fid = _node_id(op), _node_id(filler)
            _ensure_node(oid, op.is_a(), str(getattr(op, "Name", "") or ""))
            _ensure_node(fid, filler.is_a(), str(getattr(filler, "Name", "") or ""))
            edges.add((fid, oid, "FILLS", "IfcRelFillsElement", "explicit"))
            if oid in opening_to_host:
                edges.add((fid, opening_to_host[oid], "HOSTED_BY", "IfcRelFillsElement+IfcRelVoidsElement", "explicit"))

    # 4. BOUNDS (IfcRelSpaceBoundary: Space <-> BuildingElement)
    for rel in model.by_type("IfcRelSpaceBoundary"):
        space = getattr(rel, "RelatingSpace", None)
        el = getattr(rel, "RelatedBuildingElement", None)
        if space and el:
            sid, eid = _node_id(space), _node_id(el)
            _ensure_node(sid, space.is_a(), str(getattr(space, "Name", "") or ""))
            _ensure_node(eid, el.is_a(), str(getattr(el, "Name", "") or ""))
            edges.add((eid, sid, "BOUNDS", "IfcRelSpaceBoundary", "explicit"))

    # 5. HAS_TYPE (IfcRelDefinesByType)
    for rel in model.by_type("IfcRelDefinesByType"):
        t = getattr(rel, "RelatingType", None)
        if not t:
            continue
        tid = _node_id(t)
        _ensure_node(tid, t.is_a(), str(getattr(t, "Name", "") or ""))
        for obj in getattr(rel, "RelatedObjects", None) or []:
            oid = _node_id(obj)
            _ensure_node(oid, obj.is_a(), str(getattr(obj, "Name", "") or ""))
            edges.add((oid, tid, "HAS_TYPE", "IfcRelDefinesByType", "explicit"))

    # 6. IN_SYSTEM / IN_ZONE (IfcRelAssignsToGroup)
    for rel in model.by_type("IfcRelAssignsToGroup"):
        grp = getattr(rel, "RelatingGroup", None)
        if not grp:
            continue
        gid = _node_id(grp)
        _ensure_node(gid, grp.is_a(), str(getattr(grp, "Name", "") or ""))
        rel_label = "IN_ZONE" if grp.is_a("IfcZone") else "IN_SYSTEM"
        for obj in getattr(rel, "RelatedObjects", None) or []:
            oid = _node_id(obj)
            _ensure_node(oid, obj.is_a(), str(getattr(obj, "Name", "") or ""))
            edges.add((oid, gid, rel_label, "IfcRelAssignsToGroup", "explicit"))

    # 7. HAS_MATERIAL & CLASSIFIED_AS from compact_doc (includes inherited materials cleanly)
    for nid, el in compact_by_id.items():
        for m in el.get("materials") or []:
            mname = m.get("name")
            if not mname:
                continue
            mid = f"MAT:{mname}"
            _ensure_node(mid, "IfcMaterial", str(mname))
            edges.add((nid, mid, "HAS_MATERIAL", "IfcRelAssociatesMaterial", "explicit"))
        for c in el.get("classifications") or []:
            code = c.get("code") or c.get("name")
            if not code:
                continue
            sys_name = c.get("system") or "Classification"
            cid = f"CLF:{sys_name}:{code}"
            _ensure_node(cid, "IfcClassificationReference", str(c.get("name") or code))
            edges.add((nid, cid, "CLASSIFIED_AS", "IfcRelAssociatesClassification", "explicit"))

    nodes_csv = graph_dir / "nodes.csv"
    with nodes_csv.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["node_id", "ifc_class", "name", "storey", "disciplines", "spatial_path"])
        for nid in sorted(nodes.keys()):
            n = nodes[nid]
            w.writerow([n["node_id"], n["ifc_class"], n["name"], n["storey"], n["disciplines"], n["spatial_path"]])

    edges_csv = graph_dir / "edges.csv"
    with edges_csv.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["source_id", "target_id", "relation", "evidence_ifc_rel", "confidence"])
        for edge in sorted(edges):
            w.writerow(list(edge))

    return {
        "nodes_csv": str(nodes_csv),
        "edges_csv": str(edges_csv),
        "node_count": len(nodes),
        "edge_count": len(edges),
    }
