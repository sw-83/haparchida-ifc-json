# SPDX-License-Identifier: Apache-2.0
"""Core IfcOpenShell parser, schema normalizer, and AI-Compact extractor."""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import ifcopenshell
import ifcopenshell.util.element as ifc_element
import ifcopenshell.util.placement as ifc_placement
import ifcopenshell.util.unit as ifc_unit

from .models import ConversionConfig
from .scope import compact_entities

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
    "IfcProjectedCRS",
    "IfcMapConversion",
    "IfcMapConversionScaled",
    "IfcCoordinateReferenceSystem",
    "IfcCoordinateOperation",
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
    """Extract project unit scales (length -> m, area -> m2, volume -> m3) and declared unit summary."""
    try:
        length_scale = float(ifc_unit.calculate_unit_scale(model))
    except Exception:
        length_scale = 1.0
    try:
        area_scale = float(ifc_unit.calculate_unit_scale(model, "AREAUNIT"))
    except Exception:
        area_scale = length_scale * length_scale
    try:
        volume_scale = float(ifc_unit.calculate_unit_scale(model, "VOLUMEUNIT"))
    except Exception:
        volume_scale = length_scale * length_scale * length_scale

    units_info: dict[str, Any] = {
        "length_to_meter_scale": length_scale,
        "area_to_m2_scale": area_scale,
        "volume_to_m3_scale": volume_scale,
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


def _map_unit_scale(conversion: Any, length_scale: float | None) -> tuple[float | None, str | None]:
    """Metres per unit of Eastings / Northings / OrthogonalHeight of an IfcMapConversion.

    IFC gives them in the MapUnit of the target CRS; without a MapUnit the project length unit applies.
    """
    target = getattr(conversion, "TargetCRS", None)
    map_unit = getattr(target, "MapUnit", None) if target is not None else None
    if map_unit is not None:
        try:
            return float(ifc_unit.get_unit_scale(map_unit)), "MapUnit"
        except Exception:
            return None, "unreadable"  # give no scale rather than a wrong one
    if length_scale is not None:
        return float(length_scale), "project_length_unit"
    return None, None


def _extract_georeferencing(model: ifcopenshell.file, length_scale: float | None = None) -> dict[str, Any]:
    """Extract IFC4+ IfcProjectedCRS / IfcMapConversion and IfcSite reference coordinates.

    Each map conversion also gets `map_unit_scale` (metres per map unit) and `map_unit_source`, so
    Eastings / Northings / OrthogonalHeight can be read in metres.
    """
    geo: dict[str, Any] = {"projected_crs": [], "map_conversions": [], "sites": []}
    for cls_name, key in (("IfcProjectedCRS", "projected_crs"), ("IfcMapConversion", "map_conversions")):
        try:
            ents = list(model.by_type(cls_name))
        except Exception:
            ents = []
        for ent in sorted(ents, key=lambda e: e.id()):
            info = {}
            for attr, val in ent.get_info(recursive=False).items():
                if attr in ("id", "type", "SourceCRS", "TargetCRS"):
                    continue
                if val is not None:
                    info[attr] = _clean_json_value(val)
            info["step_id"] = ent.id()
            info["ifc_class"] = ent.is_a()
            if key == "map_conversions":
                map_scale, map_source = _map_unit_scale(ent, length_scale)
                if map_scale is not None:
                    info["map_unit_scale"] = map_scale
                    info["map_unit_source"] = map_source
            geo[key].append(info)
    for site in sorted(model.by_type("IfcSite"), key=lambda s: s.id()):
        lat = getattr(site, "RefLatitude", None)
        lon = getattr(site, "RefLongitude", None)
        elev = getattr(site, "RefElevation", None)
        if lat is not None or lon is not None or elev is not None:
            geo["sites"].append({
                "global_id": getattr(site, "GlobalId", None),
                "name": getattr(site, "Name", None),
                "ref_latitude": list(lat) if lat is not None else None,
                "ref_longitude": list(lon) if lon is not None else None,
                "ref_elevation": float(elev) if isinstance(elev, (int, float)) else None,
            })
    geo["has_map_conversion"] = bool(geo["map_conversions"])
    return geo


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


_DIM_ATTRS = (
    "LengthExponent",
    "MassExponent",
    "TimeExponent",
    "ElectricCurrentExponent",
    "ThermodynamicTemperatureExponent",
    "AmountOfSubstanceExponent",
    "LuminousIntensityExponent",
)


def _unit_spec(unit_ent: Any) -> dict[str, Any] | None:
    """Describe an explicit property or quantity unit well enough for the round-trip to rebuild it.

    Covers SI, conversion-based (as a factor to the SI unit), derived and monetary units;
    returns None for anything else (the `unit` label is still kept).
    """
    if unit_ent is None or not hasattr(unit_ent, "is_a"):
        return None
    try:
        if unit_ent.is_a("IfcSIUnit"):
            prefix = getattr(unit_ent, "Prefix", None)
            return {
                "ifc_class": "IfcSIUnit",
                "unit_type": str(unit_ent.UnitType),
                "prefix": str(prefix) if prefix else None,
                "name": str(unit_ent.Name),
            }
        if unit_ent.is_a("IfcConversionBasedUnit"):
            dims = getattr(unit_ent, "Dimensions", None)
            spec: dict[str, Any] = {
                "ifc_class": unit_ent.is_a(),
                "unit_type": str(unit_ent.UnitType),
                "name": str(unit_ent.Name),
                "scale_to_si": float(ifc_unit.get_unit_scale(unit_ent)),
                "dimensions": [int(getattr(dims, a, 0) or 0) for a in _DIM_ATTRS],
            }
            if unit_ent.is_a("IfcConversionBasedUnitWithOffset"):
                spec["conversion_offset"] = float(unit_ent.ConversionOffset)
            return spec
        if unit_ent.is_a("IfcDerivedUnit"):
            elements = []
            for el in getattr(unit_ent, "Elements", None) or []:
                sub = _unit_spec(getattr(el, "Unit", None))
                if sub is None:
                    return None
                elements.append({"exponent": int(el.Exponent), "unit": sub})
            # Elements is an unordered SET in IFC: sort so equal units always give equal specs
            elements.sort(key=lambda e: json.dumps(e, sort_keys=True))
            spec = {"ifc_class": "IfcDerivedUnit", "unit_type": str(unit_ent.UnitType), "elements": elements}
            udt = getattr(unit_ent, "UserDefinedType", None)
            if udt:
                spec["user_defined_type"] = str(udt)
            return spec
        if unit_ent.is_a("IfcMonetaryUnit"):
            return {"ifc_class": "IfcMonetaryUnit", "currency": str(unit_ent.Currency)}
    except Exception:
        return None
    return None


def _default_measure_type(val: Any) -> str | None:
    """IFC type the round-trip writes for a plain JSON value when no measure type is recorded."""
    if isinstance(val, bool):
        return "IfcBoolean"
    if isinstance(val, int):
        return "IfcInteger"
    if isinstance(val, float):
        return "IfcReal"
    if isinstance(val, str):
        return "IfcLabel"
    return None


def _value_type_info(prop: Any) -> dict[str, Any]:
    """Measure type and unit of one property or quantity, as the round-trip needs them.

    `ifc_measure_type` (NominalValue / ListValues type) is written only when it differs from the
    type the JSON value alone would give (text -> IfcLabel, whole number -> IfcInteger, decimal ->
    IfcReal, true/false -> IfcBoolean), so compact JSON stays small. `unit` is the readable unit
    label, `ifc_unit` the rebuildable unit description (see `_unit_spec`).
    """
    info: dict[str, Any] = {}
    if prop.is_a("IfcPropertySingleValue"):
        nv = getattr(prop, "NominalValue", None)
        items = [nv] if nv is not None and hasattr(nv, "is_a") else []
    elif prop.is_a("IfcPropertyListValue"):
        items = [v for v in (getattr(prop, "ListValues", None) or []) if hasattr(v, "is_a")]
    else:
        items = []
    types = {v.is_a() for v in items}
    if len(types) == 1:
        mtype = next(iter(types))
        if any(mtype != _default_measure_type(_clean_json_value(v)) for v in items):
            info["ifc_measure_type"] = mtype
    unit = getattr(prop, "Unit", None)
    label = _format_unit_label(unit)
    if label:
        info["unit"] = label
    spec = _unit_spec(unit)
    if spec:
        info["ifc_unit"] = spec
    return info


def _index_material_properties(model: ifcopenshell.file) -> dict[str, dict[str, dict[str, Any]]]:
    """Index material-level parameters by material name (used by manifest vocabulary and roundtrip audit)."""
    by_name, _by_id = _index_material_properties_both(model)
    return by_name


def _index_material_properties_both(model: ifcopenshell.file) -> tuple[dict[str, dict[str, dict[str, Any]]], dict[int, dict[str, dict[str, Any]]]]:
    """Index material-level parameters by both material STEP ID (collision-free) and material name."""
    by_mat: dict[str, dict[str, dict[str, Any]]] = defaultdict(lambda: defaultdict(dict))
    by_id: dict[int, dict[str, dict[str, Any]]] = defaultdict(lambda: defaultdict(dict))
    try:
        mat_props = list(model.by_type("IfcMaterialProperties"))
    except Exception:
        mat_props = []

    for mp in mat_props:
        mat = getattr(mp, "Material", None)
        if mat is None:
            continue
        mname = getattr(mat, "Name", None)
        mid = mat.id()
        set_name = getattr(mp, "Name", None) or mp.is_a()
        prop_list = getattr(mp, "Properties", None) or getattr(mp, "ExtendedProperties", None) or []
        for p in prop_list:
            pname = getattr(p, "Name", None)
            if not pname:
                continue
            if p.is_a("IfcPropertySingleValue"):
                val = _clean_json_value(getattr(p, "NominalValue", None))
                entry: dict[str, Any] = {"value": val, **_value_type_info(p)}
                by_id[mid][str(set_name)][str(pname)] = entry
                if mname:
                    by_mat[str(mname)][str(set_name)][str(pname)] = entry
            elif p.is_a("IfcPropertyListValue"):
                entry = {"value": _clean_json_value(getattr(p, "ListValues", None)), **_value_type_info(p)}
                by_id[mid][str(set_name)][str(pname)] = entry
                if mname:
                    by_mat[str(mname)][str(set_name)][str(pname)] = entry
        if not prop_list:
            skip = {"id", "type", "Material", "Name", "Description", "ExtendedProperties", "Properties"}
            for k, v in mp.get_info(recursive=False).items():
                if k in skip or v is None:
                    continue
                if isinstance(v, (bool, int, float, str)):
                    by_id[mid][str(set_name)][str(k)] = {"value": v}
                    if mname:
                        by_mat[str(mname)][str(set_name)][str(k)] = {"value": v}

    by_name_out = {m: {s: dict(sorted(ps.items())) for s, ps in sorted(sets.items())} for m, sets in sorted(by_mat.items())}
    by_id_out = {mid: {s: dict(sorted(ps.items())) for s, ps in sorted(sets.items())} for mid, sets in sorted(by_id.items())}
    return by_name_out, by_id_out


_LENGTH_MEASURES = {"IfcLengthMeasure", "IfcPositiveLengthMeasure", "IfcNonNegativeLengthMeasure"}
_AREA_MEASURES = {"IfcAreaMeasure"}
_VOLUME_MEASURES = {"IfcVolumeMeasure"}


def _index_pset_value_metadata(model: ifcopenshell.file) -> tuple[dict[tuple[int, str], dict[str, Any]], dict[tuple[str, str], dict[str, Any]]]:
    """Index exact IFC quantity subtypes, measure types, and per-property units keyed by (pset_step_id, prop_name)
    so two same-name sets with different units never overwrite each other, plus safe name fallback."""
    by_id: dict[tuple[int, str], dict[str, Any]] = {}
    by_name_candidates: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for qset in model.by_type("IfcElementQuantity"):
        qname = getattr(qset, "Name", None)
        if not qname:
            continue
        qid = qset.id()
        for q in getattr(qset, "Quantities", None) or []:
            k = getattr(q, "Name", None)
            if not k:
                continue
            info: dict[str, Any] = {"ifc_quantity_type": q.is_a()}
            q_unit = getattr(q, "Unit", None)
            u = _format_unit_label(q_unit)
            if u:
                info["unit"] = u
            q_spec = _unit_spec(q_unit)
            if q_spec:
                info["ifc_unit"] = q_spec
            by_id[(qid, str(k))] = info
            by_name_candidates[(str(qname), str(k))].append(info)

    for pset in model.by_type("IfcPropertySet"):
        pname = getattr(pset, "Name", None)
        if not pname:
            continue
        pid = pset.id()
        for p in getattr(pset, "HasProperties", None) or []:
            k = getattr(p, "Name", None)
            if not k:
                continue
            pcls = p.is_a()
            info = {}
            if pcls != "IfcPropertySingleValue":
                info["ifc_property_type"] = pcls
            # Original measure type (when the JSON value alone would not give it back) and unit
            info.update(_value_type_info(p))
            # Register plain values too (empty info): otherwise the name fallback would give this
            # property the measure type of a same-named property on another object.
            by_id[(pid, str(k))] = info
            by_name_candidates[(str(pname), str(k))].append(info)

    # Only expose name-level fallback when all definitions agree (no silent cross-element unit overwrite).
    by_name: dict[tuple[str, str], dict[str, Any]] = {}
    for key, infos in by_name_candidates.items():
        first = infos[0]
        if all(x == first for x in infos[1:]):
            by_name[key] = first
    return by_id, by_name


def _extract_materials(
    entity: Any,
    length_scale: float,
    mat_props_index: dict[str, dict[str, dict[str, Any]]] | None = None,
    mat_props_by_id: dict[int, dict[str, dict[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    """Extract materials / layer sets / constituent sets / profile sets cleanly, including material-level properties."""
    mat = ifc_element.get_material(entity, should_inherit=True)
    if mat is None:
        return []

    out: list[dict[str, Any]] = []

    def _attach_mat_props(entry: dict[str, Any], mat_ent: Any = None) -> dict[str, Any]:
        if mat_props_by_id and mat_ent is not None and mat_ent.id() in mat_props_by_id:
            entry["material_properties"] = mat_props_by_id[mat_ent.id()]
            return entry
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
                },
                m,
            )
        )

    if mat.is_a("IfcMaterial"):
        out.append(
            _attach_mat_props(
                {
                    "name": getattr(mat, "Name", None),
                    "category": getattr(mat, "Category", None),
                    "layer_thickness_m": None,
                },
                mat,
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
                    },
                    m,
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
                    },
                    m,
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
                    },
                    m,
                )
            )
    elif mat.is_a("IfcMaterialList"):
        for m in getattr(mat, "Materials", None) or []:
            out.append(
                _attach_mat_props({"name": getattr(m, "Name", None), "category": getattr(m, "Category", None)}, m)
            )
    return out


# Attributes that compact JSON writes as top-level keys of an element (name, description, ...).
_CORE_ATTRIBUTES = {"id", "type", "GlobalId", "Name", "Description", "ObjectType", "Tag", "PredefinedType"}


def _extract_all_attributes(entity: Any) -> dict[str, Any]:
    """Every direct attribute of the entity's IFC class, in schema order (compact JSON).

    Unset attributes are written as null, so the structure is the same for every object of a class.
    References to other entities (owner history, placement, representation, ...) are written as
    `{ifc_class, global_id, step_id}`; geometry itself is not expanded.
    """
    return {k: _clean_json_value(v) for k, v in entity.get_info(recursive=False).items() if k not in _CORE_ATTRIBUTES}


def _extract_direct_attributes(entity: Any) -> dict[str, Any]:
    """Extract non-null direct scalar/enum/tuple attributes (e.g. LongName, OverallWidth, OperationType, CompositionType).

    Used for the manifest's spatial tree and for the round-trip comparison, where references
    (STEP ids differ between the two files) cannot be compared.
    """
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


def _index_direct_property_definitions(model: ifcopenshell.file) -> dict[int, list[Any]]:
    """Property sets and quantity sets attached to each object (IfcRelDefinesByProperties) or held by each type."""
    out: dict[int, list[Any]] = defaultdict(list)
    for rel in model.by_type("IfcRelDefinesByProperties"):
        pdef = getattr(rel, "RelatingPropertyDefinition", None)
        if pdef is None or not pdef.is_a("IfcPropertySetDefinition"):
            continue
        for obj in getattr(rel, "RelatedObjects", None) or []:
            out[obj.id()].append(pdef)
    for typ in model.by_type("IfcTypeObject"):
        out[typ.id()].extend(p for p in getattr(typ, "HasPropertySets", None) or [] if p.is_a("IfcPropertySetDefinition"))
    return out


def same_name_sets(pdefs: list[Any]) -> dict[str, list[Any]]:
    """Property sets that share their name with another one in the list, in file order."""
    by_name: dict[str, list[Any]] = defaultdict(list)
    for pdef in pdefs:
        if getattr(pdef, "Name", None):
            by_name[str(pdef.Name)].append(pdef)
    return {name: sorted(group, key=lambda p: p.id()) for name, group in sorted(by_name.items()) if len(group) > 1}


def duplicate_pset_key(name: str, global_id: str | None, step_id: int) -> str:
    """Key of one copy of a property set whose name repeats on an object: `<Name> #<GlobalId>`."""
    return f"{name} #{global_id or step_id}"


def _owner_info(pdef: Any) -> dict[str, Any]:
    oh = getattr(pdef, "OwnerHistory", None)
    if oh is None:
        return {"creation_date": None, "application": None, "application_version": None}
    app = getattr(oh, "OwningApplication", None)
    return {
        "creation_date": getattr(oh, "CreationDate", None),
        "application": getattr(app, "ApplicationFullName", None) if app is not None else None,
        "application_version": getattr(app, "Version", None) if app is not None else None,
    }


_SI_PREFIX = {"EXA": 1e18, "PETA": 1e15, "TERA": 1e12, "GIGA": 1e9, "MEGA": 1e6, "KILO": 1e3, "HECTO": 1e2, "DECA": 1e1, "DECI": 1e-1,
              "CENTI": 1e-2, "MILLI": 1e-3, "MICRO": 1e-6, "NANO": 1e-9, "PICO": 1e-12, "FEMTO": 1e-15, "ATTO": 1e-18}
_SI_POWER = {"METRE": ("LENGTHUNIT", 1), "SQUARE_METRE": ("AREAUNIT", 2), "CUBIC_METRE": ("VOLUMEUNIT", 3)}


def _own_unit_scale(spec: Any, unit_type: str) -> float | None:
    """Factor to m, m2 or m3 of a unit written on one value (see `_unit_spec`), or None when it cannot be converted."""
    if not isinstance(spec, dict) or spec.get("unit_type") != unit_type:
        return None
    if spec.get("ifc_class") == "IfcSIUnit":
        kind, power = _SI_POWER.get(str(spec.get("name")), ("", 0))
        factor = _SI_PREFIX.get(str(spec["prefix"])) if spec.get("prefix") else 1.0
        return factor ** power if kind == unit_type and factor else None
    scale = spec.get("scale_to_si")
    return float(scale) if isinstance(scale, (int, float)) and scale > 0 and not spec.get("conversion_offset") else None


def _attach_si(slot: dict[str, Any], units: dict[str, Any] | None) -> None:
    """Add `si_value` and `si_unit` next to raw `value` for typed quantities and length/area/volume properties.

    A unit written on the value itself counts before the unit of the project.
    """
    if not units:
        return
    val = slot.get("value")
    if not isinstance(val, (int, float)) or isinstance(val, bool):
        return
    qtype = slot.get("ifc_quantity_type")
    mtype = slot.get("ifc_measure_type")
    if qtype == "IfcQuantityLength" or mtype in _LENGTH_MEASURES:
        unit_type, project_key, si_unit = "LENGTHUNIT", "length_to_meter_scale", "m"
    elif qtype == "IfcQuantityArea" or mtype in _AREA_MEASURES:
        unit_type, project_key, si_unit = "AREAUNIT", "area_to_m2_scale", "m2"
    elif qtype == "IfcQuantityVolume" or mtype in _VOLUME_MEASURES:
        unit_type, project_key, si_unit = "VOLUMEUNIT", "volume_to_m3_scale", "m3"
    else:
        return
    scale = _own_unit_scale(slot.get("ifc_unit"), unit_type) if slot.get("unit") else float(units.get(project_key, 1.0))
    if scale is not None:
        slot["si_value"] = round(float(val) * scale, 6)
        slot["si_unit"] = si_unit


def _set_entry(pdef: Any, source: str, value_meta_by_id: dict[tuple[int, str], dict[str, Any]] | None, units: dict[str, Any] | None) -> dict[str, Any]:
    """Slots of one property or quantity set, read from that set alone."""
    entry: dict[str, Any] = {}
    for k, v in sorted((ifc_element.get_property_definition(pdef) or {}).items()):
        if k == "id":
            continue
        slot: dict[str, Any] = {"value": _clean_json_value(v), "source": source}
        if value_meta_by_id and (pdef.id(), k) in value_meta_by_id:
            slot.update(value_meta_by_id[(pdef.id(), k)])
        _attach_si(slot, units)
        entry[k] = slot
    return entry


def _split_inherited_property_sets(
    type_pdefs: list[Any],
    psets: dict[str, Any],
    qtos: dict[str, Any],
    value_meta_by_id: dict[tuple[int, str], dict[str, Any]] | None = None,
    units: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Same rule for what an object inherits: sets of its type that share a name are kept apart. Returns key -> name."""
    names: dict[str, str] = {}
    for name, group in same_name_sets(type_pdefs).items():
        target = qtos if all(p.is_a("IfcElementQuantity") for p in group) else psets
        own = {k: v for k, v in (target.pop(name, None) or {}).items() if v.get("source") != "type_inherited"}
        if own:
            target[name] = own
        for pdef in group:
            entry = {k: v for k, v in _set_entry(pdef, "type_inherited", value_meta_by_id, units).items() if k not in own}
            if entry:
                key = duplicate_pset_key(name, getattr(pdef, "GlobalId", None), pdef.id())
                target[key] = entry
                names[key] = name
    return names


def _split_duplicate_property_sets(
    pdefs: list[Any],
    psets: dict[str, Any],
    qtos: dict[str, Any],
    value_meta_by_id: dict[tuple[int, str], dict[str, Any]] | None = None,
    units: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Keep property sets that share a name on one object apart; never merge them.

    `ifcopenshell.util.element.get_psets` returns one entry per name, so a second set of the same
    name overwrites the first. For such names the merged entry is replaced by one entry per copy,
    keyed `<Name> #<GlobalId>`, and the object gets a `duplicate_property_sets` note that a person
    can use to decide whether the copies may be merged (other versions, other authoring dates).
    """
    notes: list[dict[str, Any]] = []
    for name, group in same_name_sets(pdefs).items():
        target = qtos if all(p.is_a("IfcElementQuantity") for p in group) else psets
        inherited = {k: v for k, v in (target.pop(name, None) or {}).items()
                     if isinstance(v, dict) and v.get("source") == "type_inherited"}
        keys, values_by_copy = [], []
        for pdef in group:
            key = duplicate_pset_key(name, getattr(pdef, "GlobalId", None), pdef.id())
            entry = _set_entry(pdef, "direct", value_meta_by_id, units)
            target[key] = entry
            keys.append(key)
            values_by_copy.append({k: v["value"] for k, v in entry.items()})
        if inherited:
            target[name] = inherited  # values from the type stay under the plain name
        prop_names = sorted({k for vals in values_by_copy for k in vals})
        in_copies = {k: [vals[k] for vals in values_by_copy if k in vals] for k in prop_names}
        # the same property in two or more copies with different values: a real disagreement
        differing = [k for k, vals in in_copies.items() if len(vals) > 1 and len({repr(v) for v in vals}) > 1]
        # properties that only one copy has (authoring tools often split instance and type values this way)
        one_copy = [k for k, vals in in_copies.items() if len(vals) == 1]
        notes.append({
            "name": name,
            "keys": keys,
            "pset_global_ids": [getattr(p, "GlobalId", None) for p in group],
            "owner_history": [_owner_info(p) for p in group],
            "differing_properties": differing,
            "properties_in_one_copy": one_copy,
            "shares_properties": any(len(vals) > 1 for vals in in_copies.values()),
        })
    return notes


def _extract_psets_with_provenance(
    entity: Any,
    value_meta: dict[tuple[str, str], dict[str, Any]] | None = None,
    value_meta_by_id: dict[tuple[int, str], dict[str, Any]] | None = None,
    units: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return (properties_dict, quantities_dict) tagging direct vs. type_inherited provenance,
    exact `ifc_quantity_type` (for non-English quantities), per-property `unit`/`ifc_property_type`,
    and SI values (`si_value`/`si_unit`) alongside raw `value`.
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
            pset_id = props.get("id")
            cleaned_pset: dict[str, Any] = {}
            for k in sorted(props.keys()):
                if k == "id":
                    continue
                v = props[k]
                source = "direct" if k in direct_props else "type_inherited"
                slot: dict[str, Any] = {"value": _clean_json_value(v), "source": source}
                if value_meta_by_id and isinstance(pset_id, int) and (pset_id, k) in value_meta_by_id:
                    slot.update(value_meta_by_id[(pset_id, k)])
                elif value_meta and (pset_name, k) in value_meta:
                    slot.update(value_meta[(pset_name, k)])
                _attach_si(slot, units)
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

    referenced_in_spatial_by_el: dict[int, list[str]] = defaultdict(list)
    for rel in model.by_type("IfcRelReferencedInSpatialStructure"):
        struct = getattr(rel, "RelatingStructure", None)
        if struct is None:
            continue
        sid = getattr(struct, "GlobalId", None) or f"#{struct.id()}"
        for el in getattr(rel, "RelatedElements", None) or []:
            referenced_in_spatial_by_el[el.id()].append(sid)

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
        from .bsdd import enrich_classification

        entry = enrich_classification(entry)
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

    # Ports: host element (IFC4 IfcRelNests, IFC2x3 IfcRelConnectsPortToElement) and connected ports.
    port_host: dict[int, Any] = {}
    ports_by_el: dict[int, list[str]] = defaultdict(list)

    def _host_port(host: Any, port: Any) -> None:
        if host is None or port is None or not port.is_a("IfcPort"):
            return
        port_host[port.id()] = host
        ports_by_el[host.id()].append(getattr(port, "GlobalId", None) or f"#{port.id()}")

    for rel in model.by_type("IfcRelNests"):
        for obj in getattr(rel, "RelatedObjects", None) or []:
            _host_port(getattr(rel, "RelatingObject", None), obj)
    try:
        for rel in model.by_type("IfcRelConnectsPortToElement"):
            _host_port(getattr(rel, "RelatedElement", None), getattr(rel, "RelatingPort", None))
    except RuntimeError:  # not in this schema
        pass
    port_links: dict[int, list[str]] = defaultdict(list)
    for rel in model.by_type("IfcRelConnectsPorts"):
        a, b = getattr(rel, "RelatingPort", None), getattr(rel, "RelatedPort", None)
        if a is not None and b is not None:
            port_links[a.id()].append(getattr(b, "GlobalId", None) or f"#{b.id()}")
            port_links[b.id()].append(getattr(a, "GlobalId", None) or f"#{a.id()}")

    return {
        "port_host": port_host,
        "ports_by_el": ports_by_el,
        "port_links": port_links,
        "parent_by_agg": parent_by_agg,
        "children_by_agg": children_by_agg,
        "container_by_el": container_by_el,
        "contained_by_spatial": contained_by_spatial,
        "referenced_in_spatial_by_el": referenced_in_spatial_by_el,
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


def _geometry_settings(ifc_geom: Any) -> Any:
    """Coordinates of the building (metres), not of the single element, so boxes can be compared with each other."""
    settings = ifc_geom.settings()
    settings.set("use-world-coords", True)
    return settings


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

            settings = geom_settings or _geometry_settings(ifc_geom)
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
    if cls.startswith("IfcProperty") or cls.startswith("IfcPhysical") or cls.startswith("IfcQuantity") or cls.startswith("IfcElementQuantity") or cls.startswith("IfcMaterial") or cls.startswith("IfcClassification"):
        return "property_and_material_entities"
    if cls.startswith(_GEOMETRY_PREFIXES):
        return "abstracted_geometry"
    if cls.startswith(_PRESENTATION_PREFIXES):
        return "abstracted_presentation"
    if cls.startswith(_METADATA_PREFIXES):
        return "metadata_and_unit_entities"
    return "unmapped_other"


def _build_spatial_tree(
    model: ifcopenshell.file,
    rels: dict[str, Any],
    length_scale: float,
    value_meta: dict[tuple[str, str], dict[str, Any]] | None = None,
    value_meta_by_id: dict[tuple[int, str], dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Build deterministic hierarchical spatial skeleton for 00_manifest.json.

    `value_meta` / `value_meta_by_id` carry measure types and units of IfcProject property sets."""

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
            p_psets, p_qtos = _extract_psets_with_provenance(obj, value_meta, value_meta_by_id)
            if p_psets:
                node["properties"] = p_psets
            if p_qtos:
                node["quantities"] = p_qtos
        if obj.is_a("IfcBuildingStorey"):
            elev = getattr(obj, "Elevation", None)
            node["elevation_m"] = round(float(elev) * length_scale, 4) if isinstance(elev, (int, float)) else None
        contained = rels["contained_by_spatial"].get(obj.id(), [])
        node["contained_element_count"] = len(contained)

        def _is_spatial_node(obj_c: Any) -> bool:
            if obj_c.is_a("IfcSpatialStructureElement"):
                return True
            try:
                return bool(obj_c.is_a("IfcSpatialElement"))
            except Exception:
                return False

        children = [
            c
            for c in rels["children_by_agg"].get(obj.id(), [])
            if _is_spatial_node(c) and c.id() not in seen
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
    georef = _extract_georeferencing(model, length_scale)
    rels = _build_relation_maps(model)
    mat_props_index, mat_props_by_id = _index_material_properties_both(model)
    pset_meta_by_id, pset_value_meta = _index_pset_value_metadata(model)

    # Objects of the compact scope (scope.py): project, products incl. ports, groups, types.
    # Deterministic ordering: class -> GlobalId -> step_id
    semantic_entities = compact_entities(model)
    seen_ids: set[int] = {e.id() for e in semantic_entities}
    direct_psets_by_el = _index_direct_property_definitions(model)

    geom_settings = None
    if config.geometry == "bbox":
        try:
            import ifcopenshell.geom as ifc_geom

            geom_settings = _geometry_settings(ifc_geom)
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
    duplicate_pset_elements: Counter[str] = Counter()
    duplicate_pset_differing: Counter[str] = Counter()
    duplicate_pset_disjoint: Counter[str] = Counter()

    for ent in semantic_entities:
        cls = ent.is_a()
        gid = getattr(ent, "GlobalId", None)
        class_counts[cls] += 1
        if gid:
            global_id_counts[gid] += 1
        else:
            warnings.append({"code": "missing_global_id", "step_id": ent.id(), "ifc_class": cls})

        psets, qtos = _extract_psets_with_provenance(ent, pset_value_meta, pset_meta_by_id, units)
        duplicate_sets = _split_duplicate_property_sets(direct_psets_by_el.get(ent.id(), []), psets, qtos, pset_meta_by_id, units)
        for dup in duplicate_sets:
            duplicate_pset_elements[dup["name"]] += 1
            if dup["differing_properties"]:
                duplicate_pset_differing[dup["name"]] += 1
            if not dup["shares_properties"]:
                duplicate_pset_disjoint[dup["name"]] += 1
            warnings.append({"code": "duplicate_pset_name", "global_id": gid, "step_id": ent.id(),
                             "ifc_class": cls, "name": dup["name"], "keys": dup["keys"]})
        type_obj = ifc_element.get_type(ent) if ent.is_a("IfcObject") else None
        base_name = {key: dup["name"] for dup in duplicate_sets for key in dup["keys"]}
        if type_obj is not None:
            base_name.update(_split_inherited_property_sets(direct_psets_by_el.get(type_obj.id(), []), psets, qtos, pset_meta_by_id, units))
        for pn, pv in psets.items():
            pset_catalog[base_name.get(pn, pn)].update(pv.keys())
        for qn, qv in qtos.items():
            qto_catalog[base_name.get(qn, qn)].update(qv.keys())

        mats = _extract_materials(ent, length_scale, mat_props_index, mat_props_by_id)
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
        def _is_sp(obj_x: Any) -> bool:
            if obj_x.is_a("IfcSpatialStructureElement"):
                return True
            try:
                return bool(obj_x.is_a("IfcSpatialElement"))
            except Exception:
                return False

        agg_parent = rels["parent_by_agg"].get(ent.id())
        if agg_parent is not None and not _is_sp(ent):
            rel_shortcuts["decomposes_parent"] = getattr(agg_parent, "GlobalId", None) or f"#{agg_parent.id()}"
        agg_children = [
            c for c in rels["children_by_agg"].get(ent.id(), []) if not _is_sp(c)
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
        if ent.id() in rels["port_host"]:
            host = rels["port_host"][ent.id()]
            rel_shortcuts["nested_in"] = getattr(host, "GlobalId", None) or f"#{host.id()}"
        if ent.id() in rels["ports_by_el"]:
            rel_shortcuts["has_ports"] = sorted(rels["ports_by_el"][ent.id()])
        if ent.id() in rels["port_links"]:
            rel_shortcuts["connected_to"] = sorted(rels["port_links"][ent.id()])
        if ent.id() in rels["referenced_in_spatial_by_el"]:
            rel_shortcuts["referenced_in_spatial"] = sorted(set(rels["referenced_in_spatial_by_el"][ent.id()]))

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

        direct_attrs = _extract_all_attributes(ent)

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
        if duplicate_sets:
            rec["duplicate_property_sets"] = duplicate_sets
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

    # Urban extension readiness probe (building first, hooks for urban scale)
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
        # Property sets with the same name on one object: kept apart, for a person to review.
        "duplicate_property_sets": {
            name: {
                "elements": duplicate_pset_elements[name],
                "differing_elements": duplicate_pset_differing[name],
                "disjoint_elements": duplicate_pset_disjoint[name],
            }
            for name in sorted(duplicate_pset_elements)
        },
    }

    import os
    from datetime import datetime, timezone
    from . import __version__
    from .contract import card_check

    if config.generated_at or os.environ.get("SOURCE_DATE_EPOCH", "").strip().isdigit():
        run_ts = card_check.resolve_generated_at(config.generated_at)
    else:
        run_ts = datetime.fromtimestamp(source_path.stat().st_mtime, tz=timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")

    manifest = {
        "format": "haparchida-ifc-manifest",
        "format_version": "0.2.0",
        "producer": {
            "tool": "haparchida-ifc-json",
            "version": __version__,
            "schema": "ifc.manifest/1",
            "generated_at": run_ts,
        },
        "scope": config.scope,
        "source": {
            "filename": source_path.name,
            "size_bytes": source_path.stat().st_size,
            "sha256": _sha256_file(source_path),
            **meta,
        },
        "units": units,
        "georeferencing": georef,
        "spatial_tree": _build_spatial_tree(model, rels, length_scale, pset_value_meta, pset_meta_by_id),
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
        "format_version": "0.2.0",
        "producer": {
            "tool": "haparchida-ifc-json",
            "version": __version__,
            "schema": "ifc.compact/1",
            "generated_at": run_ts,
        },
        "schema": meta["schema"],
        "ifc_schema": meta["schema"],
        "source_file": source_path.name,
        "geometry_mode": config.geometry,
        "element_count": len(elements_out),
        "elements": elements_out,
    }

    return manifest, compact_doc
