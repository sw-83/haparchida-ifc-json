# SPDX-License-Identifier: Apache-2.0
"""buildingSMART ifcJSON-4 aligned exporters (Strict & Light profiles)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import ifcopenshell

from .parser import _GEOMETRY_PREFIXES, _METADATA_PREFIXES, _PRESENTATION_PREFIXES


def _to_camel_case(name: str) -> str:
    """Convert IFC PascalCase attribute name to ifcJSON camelCase."""
    if not name:
        return name
    return name[0].lower() + name[1:]


def _is_geometry_or_presentation(ifc_class: str) -> bool:
    return ifc_class.startswith(_GEOMETRY_PREFIXES) or ifc_class.startswith(_PRESENTATION_PREFIXES)


def _is_light_excluded(ifc_class: str) -> bool:
    return _is_geometry_or_presentation(ifc_class) or ifc_class.startswith(_METADATA_PREFIXES)


def _serialize_value(
    val: Any,
    *,
    drop_geometry: bool,
    drop_metadata: bool,
    depth: int = 0,
) -> Any:
    """Serialize an IfcOpenShell attribute value to ifcJSON-4 structure."""
    if val is None or isinstance(val, (bool, int, float, str)):
        return val
    if depth > 6:
        return str(val)
    if isinstance(val, (list, tuple)):
        items = []
        for v in val:
            sv = _serialize_value(
                v,
                drop_geometry=drop_geometry,
                drop_metadata=drop_metadata,
                depth=depth + 1,
            )
            if sv is not None:
                items.append(sv)
        return items
    if hasattr(val, "is_a"):
        cls = val.is_a()
        # Handle IFC simple/wrapped select types (e.g., IfcLabel, IfcLengthMeasure)
        if hasattr(val, "wrappedValue"):
            return {"type": cls, "value": _serialize_value(val.wrappedValue, drop_geometry=drop_geometry, drop_metadata=drop_metadata, depth=depth + 1)}
        if drop_geometry and _is_geometry_or_presentation(cls):
            return None
        if drop_metadata and cls.startswith(_METADATA_PREFIXES):
            return None
        # IfcRoot entities are referenced by GlobalId in ifcJSON-4
        gid = getattr(val, "GlobalId", None)
        if gid:
            return {"type": cls, "ref": gid}
        # Non-IfcRoot value entities (IfcPropertySingleValue, IfcQuantityLength, IfcMaterial, etc.) are inlined
        return _serialize_entity_inline(
            val,
            drop_geometry=drop_geometry,
            drop_metadata=drop_metadata,
            depth=depth + 1,
        )
    return str(val)


def _serialize_entity_inline(
    entity: Any,
    *,
    drop_geometry: bool,
    drop_metadata: bool,
    depth: int = 0,
) -> dict[str, Any]:
    """Serialize an IFC entity into an ifcJSON-4 object dict."""
    info = entity.get_info(recursive=False)
    obj: dict[str, Any] = {"type": entity.is_a()}
    for k, v in info.items():
        if k in ("id", "type"):
            continue
        if v is None:
            continue
        if drop_geometry and k in ("ObjectPlacement", "Representation", "Representations", "RepresentationMaps"):
            continue
        if drop_metadata and k == "OwnerHistory":
            continue
        sv = _serialize_value(
            v,
            drop_geometry=drop_geometry,
            drop_metadata=drop_metadata,
            depth=depth + 1,
        )
        if sv is None or sv == []:
            continue
        obj[_to_camel_case(k)] = sv
    return obj


def _build_ifcjson(
    source_path: Path,
    model: ifcopenshell.file,
    *,
    profile_name: str,
    include_geometry: bool,
    include_metadata: bool,
) -> dict[str, Any]:
    """Build an ifcJSON-4 envelope with top-level IfcRoot entities + omission audit."""
    header = getattr(model, "header", None)
    file_name = getattr(header, "file_name", None)
    originating = getattr(file_name, "originating_system", None) or "haparchida-ifc-json"
    ts = getattr(file_name, "time_stamp", None) or datetime.now(timezone.utc).isoformat()

    data: list[dict[str, Any]] = []
    omitted_counts: dict[str, int] = {}

    # Top-level ifcJSON-4 data array holds IfcRoot objects (plus standalone geometry/metadata only if requested)
    root_entities = list(model.by_type("IfcRoot"))
    root_entities.sort(key=lambda e: (e.is_a(), str(getattr(e, "GlobalId", "") or ""), e.id()))

    for ent in root_entities:
        cls = ent.is_a()
        if not include_geometry and _is_geometry_or_presentation(cls):
            omitted_counts[cls] = omitted_counts.get(cls, 0) + 1
            continue
        if not include_metadata and cls.startswith(_METADATA_PREFIXES):
            omitted_counts[cls] = omitted_counts.get(cls, 0) + 1
            continue
        obj = _serialize_entity_inline(
            ent,
            drop_geometry=not include_geometry,
            drop_metadata=not include_metadata,
            depth=0,
        )
        obj["stepId"] = ent.id()
        data.append(obj)

    # Track omitted non-root geometry/presentation entities for transparency
    if not include_geometry:
        for ent in model:
            if ent.is_a("IfcRoot"):
                continue
            cls = ent.is_a()
            if _is_geometry_or_presentation(cls):
                omitted_counts[cls] = omitted_counts.get(cls, 0) + 1

    return {
        "type": "ifcJSON",
        "version": "0.0.1",
        "profile": profile_name,
        "schemaIdentifier": getattr(model, "schema_identifier", model.schema),
        "originatingSystem": f"{originating} (converted by haparchida-ifc-json)",
        "sourceFile": source_path.name,
        "timeStamp": ts,
        "geometryIncluded": include_geometry,
        "omittedEntitySummary": dict(sorted(omitted_counts.items())),
        "dataCount": len(data),
        "data": data,
    }


def build_strict_ifcjson(
    source_path: Path,
    model: ifcopenshell.file,
    *,
    include_geometry: bool = False,
) -> dict[str, Any]:
    """Build Strict ifcJSON-4 output (retains all IfcRoot objects, OwnerHistory, relationships, and properties)."""
    return _build_ifcjson(
        source_path,
        model,
        profile_name="strict_ifcjson",
        include_geometry=include_geometry,
        include_metadata=True,
    )


def build_light_ifcjson(
    source_path: Path,
    model: ifcopenshell.file,
) -> dict[str, Any]:
    """Build Light ifcJSON-4 output (strips geometry, presentation, and OwnerHistory for LLM compactness)."""
    return _build_ifcjson(
        source_path,
        model,
        profile_name="light_ifcjson",
        include_geometry=False,
        include_metadata=False,
    )
