# SPDX-License-Identifier: Apache-2.0
"""Core IfcOpenShell parser, schema normalizer, and AI-Compact extractor."""

from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import ifcopenshell
import ifcopenshell.util.element as ifc_element
import ifcopenshell.util.placement as ifc_placement
import ifcopenshell.util.unit as ifc_unit

from .models import ConversionConfig

# Entity class buckets for 100% STEP coverage accounting ("Nothing Dropped Without Notice")
_GEOMETRY_PREFIXES = (
    "IfcCartesian",
    "IfcDirection",
    "IfcAxis",
    "IfcLocalPlacement",
    "IfcProductDefinitionShape",
    "IfcShapeRepresentation",
    "IfcGeometricRepresentation",
    "IfcExtrudedAreaSolid",
    "IfcFacetedBrep",
    "IfcTriangulatedFaceSet",
    "IfcPolygonalFaceSet",
    "IfcPolyline",
    "IfcIndexedPolyCurve",
    "IfcIndexedPolygonalFace",
    "IfcPolyLoop",
    "IfcFace",
    "IfcClosedShell",
    "IfcOpenShell",
    "IfcConnectedFaceSet",
    "IfcBooleanClippingResult",
    "IfcBooleanResult",
    "IfcHalfSpaceSolid",
    "IfcPlane",
    "IfcRectangleProfileDef",
    "IfcArbitraryClosedProfileDef",
    "IfcArbitraryProfileDefWithVoids",
    "IfcCircleProfileDef",
    "IfcIShapeProfileDef",
    "IfcMappedItem",
    "IfcRepresentationMap",
    "IfcCartesianTransformationOperator",
    "IfcCurve",
    "IfcTrimmedCurve",
    "IfcCircle",
    "IfcLine",
    "IfcVector",
    "IfcCompositeCurve",
    "IfcBSpline",
    "IfcBoundingBox",
    "IfcConnectionSurfaceGeometry",
    "IfcSurfaceOfLinearExtrusion",
    "IfcSweptDiskSolid",
    "IfcRevolvedAreaSolid",
    "IfcShellBasedSurfaceModel",
    "IfcFaceBasedSurfaceModel",
    "IfcGeometricSet",
    "IfcTopologyRepresentation",
)

_PRESENTATION_PREFIXES = (
    "IfcStyled",
    "IfcPresentation",
    "IfcSurfaceStyle",
    "IfcColour",
    "IfcCurveStyle",
    "IfcFillAreaStyle",
    "IfcTextStyle",
    "IfcAnnotation",
    "IfcDraughting",
)

_METADATA_PREFIXES = (
    "IfcOwnerHistory",
    "IfcPerson",
    "IfcOrganization",
    "IfcApplication",
    "IfcSIUnit",
    "IfcConversionBasedUnit",
    "IfcDerivedUnit",
    "IfcDimensionalExponents",
    "IfcUnitAssignment",
    "IfcMeasureWithUnit",
    "IfcMonetaryUnit",
    "IfcPostalAddress",
    "IfcTelecomAddress",
    "IfcActorRole",
    "IfcGridPlacement",
)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _clean_json_value(val: Any) -> Any:
    """Convert IfcOpenShell primitive/entity values into deterministic JSON-safe scalars."""
    if val is None or isinstance(val, (bool, int, float, str)):
        return val
    if isinstance(val, (list, tuple)):
        return [_clean_json_value(v) for v in val]
    if isinstance(val, dict):
        return {str(k): _clean_json_value(v) for k, v in sorted(val.items())}
    if hasattr(val, "wrappedValue"):
        return _clean_json_value(val.wrappedValue)
    if hasattr(val, "is_a"):
        gid = getattr(val, "GlobalId", None)
        return {"ifc_class": val.is_a(), "global_id": gid, "step_id": val.id()}
    return str(val)


def _extract_units(model: ifcopenshell.file) -> dict[str, Any]:
    """Extract project unit scale (length -> meters) and declared unit summary."""
    try:
        length_scale = float(ifc_unit.calculate_unit_scale(model))
    except Exception:
        length_scale = 1.0

    units_info: dict[str, Any] = {
        "length_to_meter_scale": length_scale,
        "normalized_target": {"length": "m", "area": "m2", "volume": "m3"},
        "declared_units": [],
    }
    for ua in model.by_type("IfcUnitAssignment"):
        for u in getattr(ua, "Units", None) or []:
            entry: dict[str, Any] = {"ifc_class": u.is_a()}
            for attr in ("UnitType", "Prefix", "Name"):
                v = getattr(u, attr, None)
                if v is not None:
                    entry[attr.lower()] = str(v)
            units_info["declared_units"].append(entry)
    return units_info


def _extract_authoring_metadata(model: ifcopenshell.file) -> dict[str, Any]:
    """Extract header schema, description, and authoring application."""
    header = getattr(model, "header", None)
    file_desc = list(getattr(getattr(header, "file_description", None), "description", None) or [])
    file_name = getattr(header, "file_name", None)
    apps: list[dict[str, Any]] = []
    for app in model.by_type("IfcApplication"):
        apps.append(
            {
                "name": getattr(app, "ApplicationFullName", None),
                "version": getattr(app, "Version", None),
                "identifier": getattr(app, "ApplicationIdentifier", None),
            }
        )
    return {
        "schema": model.schema,
        "schema_identifier": getattr(model, "schema_identifier", model.schema),
        "file_description": file_desc,
        "originating_system": getattr(file_name, "originating_system", None),
        "authoring_applications": apps,
        "time_stamp": getattr(file_name, "time_stamp", None),
    }


def _format_unit_label(unit_ent: Any) -> str | None:
    """Return compact human-readable label for an IFC unit entity (e.g. 'MILLIMETRE', 'SQUARE_METRE', 'FOOT')."""
    if unit_ent is None:
        return None
    prefix = getattr(unit_ent, "Prefix", None)
    name = getattr(unit_ent, "Name", None)
    if name:
        return f"{prefix}{name}" if prefix else str(name)
    return unit_ent.is_a()


def _index_material_properties(model: ifcopenshell.file) -> dict[str, dict[str, dict[str, Any]]]:
    """Index material-level parameters (IfcMaterialProperties / IFC2X3 thermal/mechanical/general material props) by material name."""
    by_mat: dict[str, dict[str, dict[str, Any]]] = defaultdict(lambda: defaultdict(dict))
    try:
        mat_props = list(model.by_type("IfcMaterialProperties"))
    except Exception:
        mat_props = []

    for mp in mat_props:
        mat = getattr(mp, "Material", None)
        mname = getattr(mat, "Name", None) if mat else None
        if not mname:
            continue
        set_name = getattr(mp, "Name", None) or mp.is_a()
        # IFC4+ IfcMaterialProperties / IFC2X3 IfcExtendedMaterialProperties have `.Properties` / `.ExtendedProperties`
        prop_list = getattr(mp, "Properties", None) or getattr(mp, "ExtendedProperties", None) or []
        for p in prop_list:
            pname = getattr(p, "Name", None)
            if not pname:
                continue
            if p.is_a("IfcPropertySingleValue"):
                val = _clean_json_value(getattr(p, "NominalValue", None))
                u = _format_unit_label(getattr(p, "Unit", None))
                entry: dict[str, Any] = {"value": val}
                if u:
                    entry["unit"] = u
                by_mat[str(mname)][str(set_name)][str(pname)] = entry
            elif p.is_a("IfcPropertyListValue"):
                by_mat[str(mname)][str(set_name)][str(pname)] = {
                    "value": _clean_json_value(getattr(p, "ListValues", None))
                }
        # IFC2X3 typed subclasses (IfcThermalMaterialProperties, IfcMechanicalMaterialProperties, IfcGeneralMaterialProperties, etc.)
        if not prop_list:
            skip = {"id", "type", "Material", "Name", "Description", "ExtendedProperties", "Properties"}
            for k, v in mp.get_info(recursive=False).items():
                if k in skip or v is None:
                    continue
                if isinstance(v, (bool, int, float, str)):
                    by_mat[str(mname)][str(set_name)][str(k)] = {"value": v}

    return {m: {s: dict(sorted(ps.items())) for s, ps in sorted(sets.items())} for m, sets in sorted(by_mat.items())}


def _index_pset_value_metadata(model: ifcopenshell.file) -> dict[tuple[str, str], dict[str, Any]]:
    """Index exact IFC quantity subtypes (IfcQuantityArea/Volume/Length...) and per-property units/subtypes."""
    meta: dict[tuple[str, str], dict[str, Any]] = {}
    for qset in model.by_type("IfcElementQuantity"):
        qname = getattr(qset, "Name", None)
        if not qname:
            continue
        for q in getattr(qset, "Quantities", None) or []:
            k = getattr(q, "Name", None)
            if not k:
                continue
            info: dict[str, Any] = {"ifc_quantity_type": q.is_a()}
            u = _format_unit_label(getattr(q, "Unit", None))
            if u:
                info["unit"] = u
            meta[(str(qname), str(k))] = info

    for pset in model.by_type("IfcPropertySet"):
        pname = getattr(pset, "Name", None)
        if not pname:
            continue
        for p in getattr(pset, "HasProperties", None) or []:
            k = getattr(p, "Name", None)
            if not k:
                continue
            pcls = p.is_a()
            u = _format_unit_label(getattr(p, "Unit", None))
            info = {}
            if pcls != "IfcPropertySingleValue":
                info["ifc_property_type"] = pcls
            if u:
                info["unit"] = u
            if info:
                meta[(str(pname), str(k))] = info
    return meta


def _extract_materials(
    entity: Any,
    length_scale: float,
    mat_props_index: dict[str, dict[str, dict[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    """Extract materials / layer sets / constituent sets / profile sets cleanly, including material-level properties."""
    mat = ifc_element.get_material(entity, should_inherit=True)
    if mat is None:
        return []

    out: list[dict[str, Any]] = []

    def _attach_mat_props(entry: dict[str, Any]) -> dict[str, Any]:
        mname = entry.get("name")
        if mat_props_index and mname and str(mname) in mat_props_index:
            entry["material_properties"] = mat_props_index[str(mname)]
        return entry

    def _add_layer(layer: Any) -> None:
        m = getattr(layer, "Material", None)
        thickness = getattr(layer, "LayerThickness", None)
        out.append(
            _attach_mat_props(
                {
                    "name": getattr(m, "Name", None) if m else None,
                    "category": getattr(m, "Category", None) if m else None,
                    "layer_thickness_m": round(float(thickness) * length_scale, 6)
                    if isinstance(thickness, (int, float))
                    else None,
                    "is_ventilated": getattr(layer, "IsVentilated", None),
                }
            )
        )

    if mat.is_a("IfcMaterial"):
        out.append(
            _attach_mat_props(
                {
                    "name": getattr(mat, "Name", None),
                    "category": getattr(mat, "Category", None),
                    "layer_thickness_m": None,
                }
            )
        )
    elif mat.is_a("IfcMaterialLayerSetUsage"):
        ls = getattr(mat, "ForLayerSet", None)
        for layer in getattr(ls, "MaterialLayers", None) or []:
            _add_layer(layer)
    elif mat.is_a("IfcMaterialLayerSet"):
        for layer in getattr(mat, "MaterialLayers", None) or []:
            _add_layer(layer)
    elif mat.is_a("IfcMaterialConstituentSet"):
        for c in getattr(mat, "MaterialConstituents", None) or []:
            m = getattr(c, "Material", None)
            out.append(
                _attach_mat_props(
                    {
                        "name": getattr(m, "Name", None) if m else getattr(c, "Name", None),
                        "constituent_name": getattr(c, "Name", None),
                        "category": getattr(c, "Category", None),
                        "fraction": getattr(c, "Fraction", None),
                    }
                )
            )
    elif mat.is_a("IfcMaterialProfileSetUsage"):
        ps = getattr(mat, "ForProfileSet", None)
        for p in getattr(ps, "MaterialProfiles", None) or []:
            m = getattr(p, "Material", None)
            out.append(
                _attach_mat_props(
                    {
                        "name": getattr(m, "Name", None) if m else getattr(p, "Name", None),
                        "profile_name": getattr(p, "Name", None),
                    }
                )
            )
    elif mat.is_a("IfcMaterialProfileSet"):
        for p in getattr(mat, "MaterialProfiles", None) or []:
            m = getattr(p, "Material", None)
            out.append(
                _attach_mat_props(
                    {
                        "name": getattr(m, "Name", None) if m else getattr(p, "Name", None),
                        "profile_name": getattr(p, "Name", None),
                    }
                )
            )
    elif mat.is_a("IfcMaterialList"):
        for m in getattr(mat, "Materials", None) or []:
            out.append(
                _attach_mat_props({"name": getattr(m, "Name", None), "category": getattr(m, "Category", None)})
            )
    return out


def _extract_direct_attributes(entity: Any) -> dict[str, Any]:
    """Extract non-null direct scalar/enum/tuple attributes (e.g. LongName, OverallWidth, OperationType, CompositionType)."""
    skip = {
        "id",
        "type",
        "GlobalId",
        "OwnerHistory",
        "Name",
        "Description",
        "ObjectType",
        "Tag",
        "PredefinedType",
        "ObjectPlacement",
        "Representation",
        "Representations",
        "RepresentationMaps",
        "HasPropertySets",
        "UnitsInContext",
    }
    attrs: dict[str, Any] = {}
    for k, v in entity.get_info(recursive=False).items():
        if k in skip or v is None:
            continue
        if isinstance(v, (bool, int, float, str)):
            attrs[k] = v
        elif isinstance(v, (list, tuple)) and v and all(isinstance(x, (bool, int, float, str)) for x in v):
            attrs[k] = list(v)
    return attrs


def _extract_psets_with_provenance(
    entity: Any,
    value_meta: dict[tuple[str, str], dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return (properties_dict, quantities_dict) tagging direct vs. type_inherited provenance,
    exact `ifc_quantity_type` (for non-English quantities), and per-property `unit`/`ifc_property_type`.
    """
    direct_qtos = ifc_element.get_psets(entity, qtos_only=True, should_inherit=False) or {}
    all_qtos = ifc_element.get_psets(entity, qtos_only=True, should_inherit=True) or {}

    direct_all = ifc_element.get_psets(entity, should_inherit=False) or {}
    combined_all = ifc_element.get_psets(entity, should_inherit=True) or {}

    direct_psets = {k: v for k, v in direct_all.items() if k not in direct_qtos}
    all_psets = {k: v for k, v in combined_all.items() if k not in all_qtos}

    def _merge(direct: dict[str, dict[str, Any]], combined: dict[str, dict[str, Any]]) -> dict[str, Any]:
        merged: dict[str, Any] = {}
        for pset_name in sorted(combined.keys()):
            props = combined[pset_name]
            direct_props = direct.get(pset_name, {})
            cleaned_pset: dict[str, Any] = {}
            for k in sorted(props.keys()):
                if k == "id":
                    continue
                v = props[k]
                source = "direct" if k in direct_props else "type_inherited"
                slot: dict[str, Any] = {"value": _clean_json_value(v), "source": source}
                if value_meta and (pset_name, k) in value_meta:
                    slot.update(value_meta[(pset_name, k)])
                cleaned_pset[k] = slot
            if cleaned_pset:
                merged[pset_name] = cleaned_pset
        return merged

    return _merge(direct_psets, all_psets), _merge(direct_qtos, all_qtos)


def _build_relation_maps(model: ifcopenshell.file) -> dict[str, Any]:
    """Pre-index key IFC relationships in O(N) passes for fast flat resolution."""
    parent_by_agg: dict[int, Any] = {}
    children_by_agg: dict[int, list[Any]] = defaultdict(list)
    for rel in model.by_type("IfcRelAggregates"):
        parent = getattr(rel, "RelatingObject", None)
        if parent is None:
            continue
        for child in getattr(rel, "RelatedObjects", None) or []:
            parent_by_agg[child.id()] = parent
            children_by_agg[parent.id()].append(child)

    container_by_el: dict[int, Any] = {}
    contained_by_spatial: dict[int, list[Any]] = defaultdict(list)
    for rel in model.by_type("IfcRelContainedInSpatialStructure"):
        container = getattr(rel, "RelatingStructure", None)
        if container is None:
            continue
        for el in getattr(rel, "RelatedElements", None) or []:
            container_by_el[el.id()] = container
            contained_by_spatial[container.id()].append(el)

    opening_host: dict[int, Any] = {}
    element_openings: dict[int, list[Any]] = defaultdict(list)
    for rel in model.by_type("IfcRelVoidsElement"):
        host = getattr(rel, "RelatingBuildingElement", None)
        opening = getattr(rel, "RelatedOpeningElement", None)
        if host and opening:
            opening_host[opening.id()] = host
            element_openings[host.id()].append(opening)

    fills_opening: dict[int, Any] = {}
    opening_filled_by: dict[int, list[Any]] = defaultdict(list)
    for rel in model.by_type("IfcRelFillsElement"):
        opening = getattr(rel, "RelatingOpeningElement", None)
        filler = getattr(rel, "RelatedBuildingElement", None)
        if opening and filler:
            fills_opening[filler.id()] = opening
            opening_filled_by[opening.id()].append(filler)

    bounds_spaces: dict[int, list[str]] = defaultdict(list)
    space_bounded_by: dict[int, list[str]] = defaultdict(list)
    for rel in model.by_type("IfcRelSpaceBoundary"):
        space = getattr(rel, "RelatingSpace", None)
        el = getattr(rel, "RelatedBuildingElement", None)
        if space and el:
            s_gid = getattr(space, "GlobalId", None) or f"#{space.id()}"
            e_gid = getattr(el, "GlobalId", None) or f"#{el.id()}"
            if s_gid not in bounds_spaces[el.id()]:
                bounds_spaces[el.id()].append(s_gid)
            if e_gid not in space_bounded_by[space.id()]:
                space_bounded_by[space.id()].append(e_gid)

    classifications_by_el: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for rel in model.by_type("IfcRelAssociatesClassification"):
        ref = getattr(rel, "RelatingClassification", None)
        if ref is None:
            continue
        entry = {
            "ifc_class": ref.is_a(),
            "code": getattr(ref, "Identification", None) or getattr(ref, "ItemReference", None),
            "name": getattr(ref, "Name", None),
            "location": getattr(ref, "Location", None),
        }
        ref_src = getattr(ref, "ReferencedSource", None)
        if ref_src is not None:
            entry["system"] = getattr(ref_src, "Name", None)
        for obj in getattr(rel, "RelatedObjects", None) or []:
            classifications_by_el[obj.id()].append(entry)

    groups_by_el: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for rel in model.by_type("IfcRelAssignsToGroup"):
        grp = getattr(rel, "RelatingGroup", None)
        if grp is None:
            continue
        g_entry = {
            "ifc_class": grp.is_a(),
            "global_id": getattr(grp, "GlobalId", None),
            "name": getattr(grp, "Name", None),
        }
        for obj in getattr(rel, "RelatedObjects", None) or []:
            groups_by_el[obj.id()].append(g_entry)

    documents_by_el: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for rel in model.by_type("IfcRelAssociatesDocument"):
        doc = getattr(rel, "RelatingDocument", None)
        if doc is None:
            continue
        d_entry = {
            "ifc_class": doc.is_a(),
            "identification": getattr(doc, "Identification", None) or getattr(doc, "ItemReference", None) or getattr(doc, "DocumentId", None),
            "name": getattr(doc, "Name", None),
            "location": getattr(doc, "Location", None),
        }
        for obj in getattr(rel, "RelatedObjects", None) or []:
            documents_by_el[obj.id()].append(d_entry)

    return {
        "parent_by_agg": parent_by_agg,
        "children_by_agg": children_by_agg,
        "container_by_el": container_by_el,
        "contained_by_spatial": contained_by_spatial,
        "opening_host": opening_host,
        "element_openings": element_openings,
        "fills_opening": fills_opening,
        "opening_filled_by": opening_filled_by,
        "bounds_spaces": bounds_spaces,
        "space_bounded_by": space_bounded_by,
        "classifications_by_el": classifications_by_el,
        "groups_by_el": groups_by_el,
        "documents_by_el": documents_by_el,
    }


def _resolve_spatial_path(entity: Any, rels: dict[str, Any]) -> dict[str, str | None]:
    """Walk containment & aggregation upward to resolve spatial_path, storey, storey_id, space, and container_id."""
    chain: list[str] = []
    storey_name: str | None = None
    storey_id: str | None = None
    building_name: str | None = None
    space_name: str | None = None
    direct_container = rels["container_by_el"].get(entity.id())
    spatial_container_id = (
        (getattr(direct_container, "GlobalId", None) or f"#{direct_container.id()}")
        if direct_container is not None
        else None
    )
    if direct_container is not None and direct_container.is_a("IfcSpace"):
        space_name = str(getattr(direct_container, "Name", None) or getattr(direct_container, "LongName", None) or "") or None

    seen: set[int] = set()
    first_parent = direct_container or rels["parent_by_agg"].get(entity.id())
    if first_parent is None and entity.id() in rels["fills_opening"]:
        op = rels["fills_opening"][entity.id()]
        host = rels["opening_host"].get(op.id())
        if host is not None:
            first_parent = rels["container_by_el"].get(host.id()) or rels["parent_by_agg"].get(host.id())

    cur = first_parent
    while cur is not None and cur.id() not in seen:
        seen.add(cur.id())
        label = getattr(cur, "Name", None) or getattr(cur, "LongName", None) or cur.is_a()
        chain.append(str(label))
        if cur.is_a("IfcBuildingStorey") and storey_name is None:
            storey_name = str(label)
            storey_id = getattr(cur, "GlobalId", None) or f"#{cur.id()}"
        if cur.is_a("IfcBuilding") and building_name is None:
            building_name = str(label)
        cur = rels["parent_by_agg"].get(cur.id()) or rels["container_by_el"].get(cur.id())

    chain.reverse()
    return {
        "spatial_path": " > ".join(chain) if chain else "UNCONTAINED",
        "building": building_name,
        "storey": storey_name,
        "storey_id": storey_id,
        "space": space_name,
        "spatial_container_id": spatial_container_id,
    }


def _extract_geometry_proxy(
    entity: Any,
    mode: str,
    length_scale: float,
    geom_settings: Any | None = None,
) -> dict[str, Any] | None:
    """Return optional placement or AABB proxy; returns None when mode == 'none'."""
    if mode == "none":
        return None
    placement = getattr(entity, "ObjectPlacement", None)
    if mode == "placement":
        if placement is None:
            return None
        try:
            mat = ifc_placement.get_local_placement(placement)
            origin = [round(float(mat[i][3]) * length_scale, 4) for i in range(3)]
            return {"mode": "placement", "origin_m": origin}
        except Exception as exc:
            return {"mode": "placement", "error": str(exc)}

    if mode == "bbox":
        try:
            import ifcopenshell.geom as ifc_geom  # lazy import only when opt-in bbox requested

            settings = geom_settings or ifc_geom.settings()
            shape = ifc_geom.create_shape(settings, entity)
            verts = shape.geometry.verts
            if not verts or len(verts) < 3:
                return {"mode": "bbox", "error": "empty_vertices"}
            xs = verts[0::3]
            ys = verts[1::3]
            zs = verts[2::3]
            bmin = [round(min(xs), 4), round(min(ys), 4), round(min(zs), 4)]
            bmax = [round(max(xs), 4), round(max(ys), 4), round(max(zs), 4)]
            centroid = [round((bmin[i] + bmax[i]) / 2.0, 4) for i in range(3)]
            dims = [round(bmax[i] - bmin[i], 4) for i in range(3)]
            return {
                "mode": "bbox",
                "bbox_min_m": bmin,
                "bbox_max_m": bmax,
                "centroid_m": centroid,
                "dimensions_m": dims,
            }
        except Exception as exc:
            return {"mode": "bbox", "error": str(exc)}
    return None


def _classify_step_entity(entity: Any, extracted_ids: set[int]) -> str:
    """Classify every STEP entity for 100% coverage accounting."""
    eid = entity.id()
    cls = entity.is_a()
    if eid in extracted_ids:
        return "extracted_semantic"
    if cls.startswith("IfcRel"):
        return "relationship_entities"
    if cls.startswith("IfcProperty") or cls.startswith("IfcPhysical") or cls.startswith("IfcElementQuantity") or cls.startswith("IfcMaterial") or cls.startswith("IfcClassification"):
        return "property_and_material_entities"
    if cls.startswith(_GEOMETRY_PREFIXES):
        return "abstracted_geometry"
    if cls.startswith(_PRESENTATION_PREFIXES):
        return "abstracted_presentation"
    if cls.startswith(_METADATA_PREFIXES):
        return "metadata_and_unit_entities"
    return "unmapped_other"


def _build_spatial_tree(model: ifcopenshell.file, rels: dict[str, Any], length_scale: float) -> list[dict[str, Any]]:
    """Build deterministic hierarchical spatial skeleton for 00_manifest.json."""

    def _node(obj: Any, seen: set[int]) -> dict[str, Any]:
        seen.add(obj.id())
        node: dict[str, Any] = {
            "ifc_class": obj.is_a(),
            "global_id": getattr(obj, "GlobalId", None),
            "step_id": obj.id(),
            "name": getattr(obj, "Name", None),
        }
        attrs = _extract_direct_attributes(obj)
        if attrs:
            node["attributes"] = attrs
        if obj.is_a("IfcProject"):
            p_psets, p_qtos = _extract_psets_with_provenance(obj)
            if p_psets:
                node["properties"] = p_psets
            if p_qtos:
                node["quantities"] = p_qtos
        if obj.is_a("IfcBuildingStorey"):
            elev = getattr(obj, "Elevation", None)
            node["elevation_m"] = round(float(elev) * length_scale, 4) if isinstance(elev, (int, float)) else None
        contained = rels["contained_by_spatial"].get(obj.id(), [])
        node["contained_element_count"] = len(contained)

        children = [
            c
            for c in rels["children_by_agg"].get(obj.id(), [])
            if c.is_a("IfcSpatialStructureElement") and c.id() not in seen
        ]
        # Sort storeys by elevation then name, others by name then step_id
        children.sort(
            key=lambda c: (
                float(getattr(c, "Elevation", 0.0) or 0.0) if c.is_a("IfcBuildingStorey") else 0.0,
                str(getattr(c, "Name", "") or ""),
                c.id(),
            )
        )
        if children:
            node["children"] = [_node(c, seen) for c in children]
        return node

    projects = sorted(model.by_type("IfcProject"), key=lambda p: p.id())
    return [_node(p, set()) for p in projects]


def parse_ifc_to_compact(
    source_path: Path,
    model: ifcopenshell.file,
    config: ConversionConfig,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Parse an opened IfcOpenShell model into (manifest_dict, compact_json_dict)."""
    meta = _extract_authoring_metadata(model)
    units = _extract_units(model)
    length_scale = units["length_to_meter_scale"]
    rels = _build_relation_maps(model)
    mat_props_index = _index_material_properties(model)
    pset_value_meta = _index_pset_value_metadata(model)

    # Collect semantic targets: spatial elements, building/MEP products, systems, zones, types
    semantic_entities: list[Any] = []
    seen_ids: set[int] = set()
    for base_type in ("IfcSpatialStructureElement", "IfcElement", "IfcSystem", "IfcZone", "IfcTypeObject"):
        for ent in model.by_type(base_type):
            if ent.id() not in seen_ids:
                seen_ids.add(ent.id())
                semantic_entities.append(ent)
    # Deterministic ordering: class -> GlobalId -> step_id
    semantic_entities.sort(key=lambda e: (e.is_a(), str(getattr(e, "GlobalId", "") or ""), e.id()))

    geom_settings = None
    if config.geometry == "bbox":
        try:
            import ifcopenshell.geom as ifc_geom

            geom_settings = ifc_geom.settings()
        except Exception:
            geom_settings = None

    bbox_used = 0
    bbox_capped = 0
    elements_out: list[dict[str, Any]] = []
    class_counts: Counter[str] = Counter()
    pset_catalog: dict[str, set[str]] = defaultdict(set)
    qto_catalog: dict[str, set[str]] = defaultdict(set)
    material_names: Counter[str] = Counter()
    classification_codes: Counter[str] = Counter()
    system_names: list[str] = []
    warnings: list[dict[str, Any]] = []
    global_id_counts: Counter[str] = Counter()

    for ent in semantic_entities:
        cls = ent.is_a()
        gid = getattr(ent, "GlobalId", None)
        class_counts[cls] += 1
        if gid:
            global_id_counts[gid] += 1
        else:
            warnings.append({"code": "missing_global_id", "step_id": ent.id(), "ifc_class": cls})

        psets, qtos = _extract_psets_with_provenance(ent, pset_value_meta)
        for pn, pv in psets.items():
            pset_catalog[pn].update(pv.keys())
        for qn, qv in qtos.items():
            qto_catalog[qn].update(qv.keys())

        mats = _extract_materials(ent, length_scale, mat_props_index)
        for m in mats:
            if m.get("name"):
                material_names[str(m["name"])] += 1

        classifications = rels["classifications_by_el"].get(ent.id(), [])
        for c in classifications:
            code = c.get("code") or c.get("name")
            if code:
                classification_codes[f"{c.get('system') or 'Unknown'}:{code}"] += 1

        if ent.is_a("IfcSystem") or ent.is_a("IfcZone"):
            system_names.append(str(getattr(ent, "Name", None) or gid or f"#{ent.id()}"))

        sp_info = _resolve_spatial_path(ent, rels)
        spatial_path = sp_info["spatial_path"] or "UNCONTAINED"
        if ent.is_a("IfcElement") and not ent.is_a("IfcOpeningElement") and spatial_path == "UNCONTAINED":
            warnings.append(
                {
                    "code": "uncontained_element",
                    "global_id": gid,
                    "step_id": ent.id(),
                    "ifc_class": cls,
                }
            )

        type_obj = ifc_element.get_type(ent) if ent.is_a("IfcObject") else None
        type_ref = (
            {
                "ifc_class": type_obj.is_a(),
                "global_id": getattr(type_obj, "GlobalId", None),
                "name": getattr(type_obj, "Name", None),
            }
            if type_obj is not None
            else None
        )

        # Resolve flat relation shortcuts (including element assemblies IfcRelAggregates)
        rel_shortcuts: dict[str, Any] = {}
        if sp_info["spatial_container_id"]:
            rel_shortcuts["spatial_container_id"] = sp_info["spatial_container_id"]
        agg_parent = rels["parent_by_agg"].get(ent.id())
        if agg_parent is not None and not ent.is_a("IfcSpatialStructureElement"):
            rel_shortcuts["decomposes_parent"] = getattr(agg_parent, "GlobalId", None) or f"#{agg_parent.id()}"
        agg_children = [
            c for c in rels["children_by_agg"].get(ent.id(), []) if not c.is_a("IfcSpatialStructureElement")
        ]
        if agg_children:
            rel_shortcuts["has_parts"] = sorted(
                getattr(c, "GlobalId", None) or f"#{c.id()}" for c in agg_children
            )
        if ent.id() in rels["fills_opening"]:
            op = rels["fills_opening"][ent.id()]
            rel_shortcuts["fills_opening"] = getattr(op, "GlobalId", None) or f"#{op.id()}"
            host = rels["opening_host"].get(op.id())
            if host is not None:
                rel_shortcuts["hosted_by"] = getattr(host, "GlobalId", None) or f"#{host.id()}"
        if ent.id() in rels["opening_host"]:
            host = rels["opening_host"][ent.id()]
            rel_shortcuts["voids_element"] = getattr(host, "GlobalId", None) or f"#{host.id()}"
        if ent.id() in rels["element_openings"]:
            rel_shortcuts["has_openings"] = sorted(
                getattr(o, "GlobalId", None) or f"#{o.id()}" for o in rels["element_openings"][ent.id()]
            )
        if ent.id() in rels["bounds_spaces"]:
            rel_shortcuts["bounds_spaces"] = sorted(rels["bounds_spaces"][ent.id()])
        if ent.id() in rels["space_bounded_by"]:
            rel_shortcuts["bounded_by_elements"] = sorted(rels["space_bounded_by"][ent.id()])
        if ent.id() in rels["groups_by_el"]:
            rel_shortcuts["groups"] = rels["groups_by_el"][ent.id()]

        # Geometry proxy (default: none — fast path!)
        geom_proxy = None
        if config.geometry != "none" and ent.is_a("IfcProduct"):
            if config.geometry == "bbox":
                if bbox_used < config.max_bbox_elements:
                    geom_proxy = _extract_geometry_proxy(ent, "bbox", length_scale, geom_settings)
                    bbox_used += 1
                else:
                    bbox_capped += 1
                    geom_proxy = {"mode": "bbox_skipped_cap", "max_bbox_elements": config.max_bbox_elements}
            else:
                geom_proxy = _extract_geometry_proxy(ent, config.geometry, length_scale)

        direct_attrs = _extract_direct_attributes(ent)

        documents = rels["documents_by_el"].get(ent.id(), [])

        rec: dict[str, Any] = {
            "global_id": gid,
            "step_id": ent.id(),
            "ifc_class": cls,
            "predefined_type": _clean_json_value(getattr(ent, "PredefinedType", None)),
            "name": getattr(ent, "Name", None),
            "description": getattr(ent, "Description", None),
            "object_type": getattr(ent, "ObjectType", None),
            "tag": getattr(ent, "Tag", None),
            "attributes": direct_attrs,
            "spatial_path": spatial_path,
            "building": sp_info["building"],
            "storey": sp_info["storey"],
            "storey_id": sp_info["storey_id"],
            "space": sp_info["space"],
            "type_ref": type_ref,
            "relations": rel_shortcuts,
            "properties": psets,
            "quantities": qtos,
            "materials": mats,
            "classifications": classifications,
        }
        if documents:
            rec["documents"] = documents
        if geom_proxy is not None:
            rec["geometry_proxy"] = geom_proxy
        elements_out.append(rec)

    # Check duplicate GlobalIds
    for gid, count in sorted(global_id_counts.items()):
        if count > 1:
            warnings.append({"code": "duplicate_global_id", "global_id": gid, "count": count})

    # 100% STEP entity coverage audit
    coverage_counts: Counter[str] = Counter()
    unmapped_classes: Counter[str] = Counter()
    total_step = 0
    for ent in model:
        total_step += 1
        bucket = _classify_step_entity(ent, seen_ids)
        coverage_counts[bucket] += 1
        if bucket == "unmapped_other":
            unmapped_classes[ent.is_a()] += 1

    # Urban extension readiness probe (building-first Phase 1, urban-ready hooks)
    building_count = len(model.by_type("IfcBuilding"))
    site_count = len(model.by_type("IfcSite"))
    facility_count = len(model.by_type("IfcFacility")) if "IFC4X3" in meta["schema"].upper() else 0

    audit = {
        "total_step_entities": total_step,
        "coverage_buckets": dict(sorted(coverage_counts.items())),
        "coverage_conserved": sum(coverage_counts.values()) == total_step,
        "geometry_mode": config.geometry,
        "bbox_computed": bbox_used,
        "bbox_capped": bbox_capped,
        "unmapped_classes": dict(sorted(unmapped_classes.items())),
        "warning_count": len(warnings),
        "warnings": warnings[:200],  # cap inline warnings; full count preserved
    }

    manifest = {
        "format": "haparchida-ifc-manifest",
        "format_version": "0.1.0",
        "scope": config.scope,
        "source": {
            "filename": source_path.name,
            "size_bytes": source_path.stat().st_size,
            "sha256": _sha256_file(source_path),
            **meta,
        },
        "units": units,
        "spatial_tree": _build_spatial_tree(model, rels, length_scale),
        "urban_extension_hooks": {
            "site_count": site_count,
            "building_count": building_count,
            "facility_count": facility_count,
            "multi_building_ready": building_count > 1 or facility_count > 0,
        },
        "vocabulary": {
            "ifc_class_counts": dict(sorted(class_counts.items())),
            "property_sets": {k: sorted(v) for k, v in sorted(pset_catalog.items())},
            "quantity_sets": {k: sorted(v) for k, v in sorted(qto_catalog.items())},
            "materials": dict(sorted(material_names.items())),
            "material_properties": mat_props_index,
            "classifications": dict(sorted(classification_codes.items())),
            "systems_and_zones": sorted(set(system_names)),
        },
        "audit": audit,
    }

    compact_doc = {
        "format": "haparchida-ifc-compact-json",
        "format_version": "0.1.0",
        "schema": meta["schema"],
        "source_file": source_path.name,
        "geometry_mode": config.geometry,
        "element_count": len(elements_out),
        "elements": elements_out,
    }

    return manifest, compact_doc
