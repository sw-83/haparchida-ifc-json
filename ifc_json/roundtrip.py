# SPDX-License-Identifier: Apache-2.0
"""Bidirectional Reverse Checking & Audit Engine:
   Direction 1 (Forward IFC Preservation): original.ifc -> compact.json -> reconstructed.ifc
   Direction 2 (Reverse Neutral Verification): compact.json [neutral_parameters] -> reconstructed.ifc

Reconstructs a fresh, EXPRESS-schema-valid IFC STEP file solely from `00_manifest.json` + `<slug>.compact.json`,
runs `ifcopenshell.validate` + an 11-dimension bidirectional semantic audit against `original.ifc` and
the neutral parameter specification, diagnoses which stage caused any discrepancy, and records all errors to
`<slug>.roundtrip_audit.json`, `<slug>.roundtrip_audit.md`, and `<slug>.roundtrip_errors.jsonl`.
"""

from __future__ import annotations

import json
import math
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import ifcopenshell
import ifcopenshell.guid
import ifcopenshell.util.element as ifc_element
import ifcopenshell.util.unit as ifc_unit
import ifcopenshell.validate

from . import __version__
from .parser import (
    _clean_json_value,
    _extract_direct_attributes,
    _extract_units,
    _format_unit_label,
    _index_material_properties,
    _unit_spec,
    duplicate_pset_key,
    same_name_sets,
)


def _safe_set_attr(entity: Any, attr: str, value: Any) -> None:
    if value is None:
        return
    try:
        if hasattr(entity, attr):
            if isinstance(value, list):
                value = tuple(value)
            setattr(entity, attr, value)
    except Exception:
        pass


def _is_spatial_ent(ent: Any) -> bool:
    if ent.is_a("IfcSpatialStructureElement"):
        return True
    try:
        return bool(ent.is_a("IfcSpatialElement"))
    except Exception:
        return False


def _make_ifc_value(model: ifcopenshell.file, val: Any, measure_type: str | None = None) -> Any:
    """Wrap a Python scalar into an IFC measure/value entity.

    `measure_type` is the original type from compact JSON (`ifc_measure_type`); without it, or if it
    cannot hold the value, the type follows the JSON value and the audit reports `property_type_drift`.
    """
    if measure_type:
        candidates = [val]
        if isinstance(val, int) and not isinstance(val, bool):
            candidates.append(float(val))  # a REAL measure written as a whole number
        for cand in candidates:
            try:
                return model.create_entity(measure_type, cand)
            except Exception:
                continue
    if isinstance(val, bool):
        return model.create_entity("IfcBoolean", val)
    if isinstance(val, int):
        return model.create_entity("IfcInteger", val)
    if isinstance(val, float):
        return model.create_entity("IfcReal", val)
    if isinstance(val, str):
        return model.create_entity("IfcLabel", val)
    return model.create_entity("IfcText", json.dumps(val, ensure_ascii=False))


def _build_unit(model: ifcopenshell.file, spec: Any, cache: dict[str, Any]) -> Any | None:
    """Rebuild a per-property unit from its `ifc_unit` description (parser `_unit_spec`).

    Returns None when the description is missing or cannot be rebuilt; the audit then reports the
    unit change as `property_type_drift`. `cache` makes equal units one shared entity.
    """
    if not isinstance(spec, dict):
        return None
    key = json.dumps(spec, sort_keys=True)
    if key in cache:
        return cache[key]
    cls = spec.get("ifc_class")
    unit_type = spec.get("unit_type")
    try:
        if cls == "IfcSIUnit":
            ent = model.create_entity("IfcSIUnit", UnitType=unit_type, Prefix=spec.get("prefix"), Name=spec.get("name"))
        elif cls in ("IfcConversionBasedUnit", "IfcConversionBasedUnitWithOffset"):
            si_name = getattr(ifc_unit, "si_type_names", {}).get(str(unit_type))
            scale = spec.get("scale_to_si")
            dims = spec.get("dimensions")
            if not si_name or not isinstance(scale, (int, float)) or not isinstance(dims, list) or len(dims) != 7:
                return None
            # factor to the unprefixed SI unit, so the rebuilt unit has exactly the original scale
            base = model.create_entity("IfcSIUnit", UnitType=unit_type, Name=si_name)
            factor = model.create_entity(
                "IfcMeasureWithUnit",
                ValueComponent=model.create_entity("IfcReal", float(scale)),
                UnitComponent=base,
            )
            kwargs: dict[str, Any] = {
                "Dimensions": model.create_entity("IfcDimensionalExponents", *[int(d) for d in dims]),
                "UnitType": unit_type,
                "Name": spec.get("name"),
                "ConversionFactor": factor,
            }
            if cls == "IfcConversionBasedUnitWithOffset":
                kwargs["ConversionOffset"] = float(spec.get("conversion_offset") or 0.0)
            ent = model.create_entity(cls, **kwargs)
        elif cls == "IfcDerivedUnit":
            elements = []
            for el in spec.get("elements") or []:
                sub = _build_unit(model, el.get("unit") if isinstance(el, dict) else None, cache)
                if sub is None:
                    return None
                elements.append(model.create_entity("IfcDerivedUnitElement", Unit=sub, Exponent=int(el.get("exponent"))))
            if not elements:
                return None
            kwargs = {"Elements": elements, "UnitType": unit_type}
            if spec.get("user_defined_type"):
                kwargs["UserDefinedType"] = spec["user_defined_type"]
            ent = model.create_entity("IfcDerivedUnit", **kwargs)
        elif cls == "IfcMonetaryUnit":
            ent = model.create_entity("IfcMonetaryUnit", Currency=spec.get("currency"))
        else:
            return None
    except Exception:
        return None
    cache[key] = ent
    return ent


def _create_property_entity(
    model: ifcopenshell.file,
    key: str,
    val: Any,
    meta: dict[str, Any] | None = None,
    unit_cache: dict[str, Any] | None = None,
) -> Any | None:
    """Create IfcPropertySingleValue, IfcPropertyListValue, or IfcComplexProperty.

    `meta` is the compact JSON slot of the property: its `ifc_measure_type` and `ifc_unit` give the
    original value type and unit back.
    """
    if val is None:
        return None
    meta = meta or {}
    measure_type = meta.get("ifc_measure_type")
    unit = _build_unit(model, meta.get("ifc_unit"), unit_cache if unit_cache is not None else {})
    if isinstance(val, (list, tuple)):
        wrapped = [_make_ifc_value(model, x, measure_type) for x in val if x is not None]
        if not wrapped:
            return None
        list_kwargs: dict[str, Any] = {"Name": str(key), "ListValues": wrapped}
        if unit is not None:
            list_kwargs["Unit"] = unit
        return model.create_entity("IfcPropertyListValue", **list_kwargs)
    if isinstance(val, dict):
        inner = (
            val["properties"]
            if val.get("type") == "IfcComplexProperty" and isinstance(val.get("properties"), dict)
            else val
        )
        usage_name = str(val.get("UsageName") or key)
        sub_props = []
        for sk, sv in sorted(inner.items()):
            if sk == "id":
                continue
            sp = _create_property_entity(model, str(sk), sv)
            if sp is not None:
                sub_props.append(sp)
        if not sub_props:
            return None
        return model.create_entity(
            "IfcComplexProperty",
            Name=str(key),
            UsageName=usage_name,
            HasProperties=sub_props,
        )
    single_kwargs: dict[str, Any] = {"Name": str(key), "NominalValue": _make_ifc_value(model, val, measure_type)}
    if unit is not None:
        single_kwargs["Unit"] = unit
    return model.create_entity("IfcPropertySingleValue", **single_kwargs)


_QTY_FIELD_BY_CLASS = {
    "IfcQuantityLength": "LengthValue",
    "IfcQuantityArea": "AreaValue",
    "IfcQuantityVolume": "VolumeValue",
    "IfcQuantityWeight": "WeightValue",
    "IfcQuantityCount": "CountValue",
    "IfcQuantityTime": "TimeValue",
    "IfcQuantityNumber": "NumberValue",  # IFC4X3 only; never recorded for older schemas
}


def _create_quantity_entity(
    model: ifcopenshell.file,
    name: str,
    val: Any,
    explicit_qty_type: str | None = None,
    unit: Any | None = None,
) -> Any | None:
    """Create a schema-valid IfcPhysicalSimpleQuantity using exact `ifc_quantity_type` when available.

    `unit` is the quantity's own unit (rebuilt from `ifc_unit`); IFC allows only named units here."""
    if not isinstance(val, (int, float)) or isinstance(val, bool):
        return None
    fval = float(val)
    if explicit_qty_type and explicit_qty_type in _QTY_FIELD_BY_CLASS:
        field_name = _QTY_FIELD_BY_CLASS[explicit_qty_type]
        extra: dict[str, Any] = {field_name: fval}
        if unit is not None and unit.is_a("IfcNamedUnit"):
            extra["Unit"] = unit
        return model.create_entity(explicit_qty_type, Name=name, **extra)

    lname = name.lower()
    if any(k in lname for k in ("area", "footprint", "crosssection", "fläche", "flaeche", "oppervlakte")):
        return model.create_entity("IfcQuantityArea", Name=name, AreaValue=fval)
    if any(k in lname for k in ("volume", "volumen", "rauminhalt", "inhoud")):
        return model.create_entity("IfcQuantityVolume", Name=name, VolumeValue=fval)
    if any(k in lname for k in ("weight", "mass", "gewicht", "masse")):
        return model.create_entity("IfcQuantityWeight", Name=name, WeightValue=fval)
    if any(k in lname for k in ("count", "number", "anzahl", "aantal")):
        return model.create_entity("IfcQuantityCount", Name=name, CountValue=fval)
    if any(k in lname for k in ("time", "zeit")):
        return model.create_entity("IfcQuantityTime", Name=name, TimeValue=fval)
    return model.create_entity("IfcQuantityLength", Name=name, LengthValue=fval)


def _build_length_unit(model: ifcopenshell.file, scale: float) -> Any:
    """Create SI or conversion-based length unit matching `length_to_meter_scale` (supports mm, cm, m, ft, in)."""
    if abs(scale - 1.0) < 1e-6:
        return model.create_entity("IfcSIUnit", UnitType="LENGTHUNIT", Name="METRE")
    if abs(scale - 0.001) < 1e-6:
        return model.create_entity("IfcSIUnit", UnitType="LENGTHUNIT", Prefix="MILLI", Name="METRE")
    if abs(scale - 0.01) < 1e-6:
        return model.create_entity("IfcSIUnit", UnitType="LENGTHUNIT", Prefix="CENTI", Name="METRE")
    if abs(scale - 0.1) < 1e-6:
        return model.create_entity("IfcSIUnit", UnitType="LENGTHUNIT", Prefix="DECI", Name="METRE")

    base_metre = model.create_entity("IfcSIUnit", UnitType="LENGTHUNIT", Name="METRE")
    dims = model.create_entity("IfcDimensionalExponents", 1, 0, 0, 0, 0, 0, 0)
    factor = model.create_entity(
        "IfcMeasureWithUnit",
        ValueComponent=model.create_entity("IfcLengthMeasure", float(scale)),
        UnitComponent=base_metre,
    )
    uname = "FOOT" if abs(scale - 0.3048) < 1e-4 else ("INCH" if abs(scale - 0.0254) < 1e-4 else "CUSTOM_LENGTH")
    return model.create_entity(
        "IfcConversionBasedUnit",
        Dimensions=dims,
        UnitType="LENGTHUNIT",
        Name=uname,
        ConversionFactor=factor,
    )


# unit type -> (SI unit name, measure type of the conversion factor, dimensional exponents, known names by scale)
_AREA_VOLUME_UNITS = {
    "AREAUNIT": ("SQUARE_METRE", "IfcAreaMeasure", (2, 0, 0, 0, 0, 0, 0),
                 ((0.09290304, "square foot"), (0.00064516, "square inch"))),
    "VOLUMEUNIT": ("CUBIC_METRE", "IfcVolumeMeasure", (3, 0, 0, 0, 0, 0, 0),
                   ((0.028316846592, "cubic foot"), (1.6387064e-05, "cubic inch"))),
}


def _build_area_volume_unit(model: ifcopenshell.file, unit_type: str, scale: float) -> Any:
    """Project area or volume unit matching `area_to_m2_scale` / `volume_to_m3_scale` of the manifest.

    Compact JSON keeps areas and volumes in model units, so the rebuilt file must declare the same
    unit (e.g. square foot), not always m2 / m3. Any scale other than 1 becomes a conversion-based
    unit over the plain SI unit, so the rebuilt scale equals the original one exactly.
    """
    si_name, measure, dims, known = _AREA_VOLUME_UNITS[unit_type]
    if math.isclose(scale, 1.0, rel_tol=1e-9):
        return model.create_entity("IfcSIUnit", UnitType=unit_type, Name=si_name)
    base = model.create_entity("IfcSIUnit", UnitType=unit_type, Name=si_name)
    factor = model.create_entity(
        "IfcMeasureWithUnit",
        ValueComponent=model.create_entity(measure, float(scale)),
        UnitComponent=base,
    )
    name = next((n for s, n in known if math.isclose(scale, s, rel_tol=1e-6)), f"CUSTOM_{unit_type[:-4]}")
    return model.create_entity(
        "IfcConversionBasedUnit",
        Dimensions=model.create_entity("IfcDimensionalExponents", *dims),
        UnitType=unit_type,
        Name=name,
        ConversionFactor=factor,
    )


def _manifest_scale(units: dict[str, Any], key: str) -> float:
    """A positive unit scale from the manifest. Older manifests without an area or volume scale
    get the length scale squared or cubed, as the parser does."""
    val = units.get(key)
    if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
        return float(val)
    power = {"area_to_m2_scale": 2, "volume_to_m3_scale": 3}.get(key)
    return _manifest_scale(units, "length_to_meter_scale") ** power if power else 1.0


def _create_semantic_entity(
    model: ifcopenshell.file,
    ifc_class: str,
    global_id: str | None,
    rec: dict[str, Any],
    owner_history: Any | None,
    reconstruction_notes: list[dict[str, Any]],
) -> Any | None:
    """Create an IFC entity preserving GlobalId, core fields, and all direct attributes."""
    gid = global_id or ifcopenshell.guid.new()
    try:
        ent = model.create_entity(ifc_class, GlobalId=gid)
    except Exception as exc:
        reconstruction_notes.append(
            {
                "stage": "roundtrip_reconstructor",
                "code": "entity_creation_fallback",
                "ifc_class": ifc_class,
                "global_id": gid,
                "detail": str(exc),
            }
        )
        return None

    if owner_history is not None:
        _safe_set_attr(ent, "OwnerHistory", owner_history)
    _safe_set_attr(ent, "Name", rec.get("name"))
    _safe_set_attr(ent, "Description", rec.get("description"))
    _safe_set_attr(ent, "ObjectType", rec.get("object_type"))
    _safe_set_attr(ent, "Tag", rec.get("tag"))
    if rec.get("predefined_type") is not None:
        _safe_set_attr(ent, "PredefinedType", rec.get("predefined_type"))
    for attr_k, attr_v in (rec.get("attributes") or {}).items():
        # References to other entities are written as {ifc_class, global_id, step_id} stubs;
        # they are rebuilt from the relations, so only plain values are set here. An empty list
        # (some exporters write `()`) is left unset: EXPRESS lists hold at least one item.
        if isinstance(attr_v, dict) or (isinstance(attr_v, list) and (not attr_v or any(isinstance(x, dict) for x in attr_v))):
            continue
        _safe_set_attr(ent, attr_k, attr_v)
    return ent


def _attach_psets_and_qtos(
    model: ifcopenshell.file,
    ent: Any,
    properties: dict[str, Any],
    quantities: dict[str, Any],
    neutral_parameters: dict[str, Any] | None,
    owner_history: Any | None,
    duplicate_sets: list[dict[str, Any]] | None = None,
    sets_by_gid: dict[str, Any] | None = None,
    unit_cache: dict[str, Any] | None = None,
) -> None:
    """Write direct properties, neutral parameters (`sync_to_ifc=True`), and quantities onto `ent`.

    Copies of a property set whose name repeats on the object are keyed `<Name> #<GlobalId>` in
    compact JSON (`duplicate_property_sets`); they are written back under their own name and GlobalId.
    One such set is often shared by many objects: `sets_by_gid` makes sure it is created once and reused,
    since a GlobalId must be unique in the file. Property values keep their original measure type and
    unit (`ifc_measure_type`, `ifc_unit`); `unit_cache` shares rebuilt units across the file.
    """
    if sets_by_gid is None:
        sets_by_gid = {}
    if unit_cache is None:
        unit_cache = {}
    reused: list[Any] = []
    copy_of: dict[str, tuple[str, str | None]] = {}
    for dup in duplicate_sets or []:
        for key, pgid in zip(dup.get("keys") or [], dup.get("pset_global_ids") or []):
            copy_of[str(key)] = (str(dup.get("name")), pgid)

    def _name_and_gid(key: str) -> tuple[str, str]:
        name, pgid = copy_of.get(key, (key, None))
        return name, pgid or ifcopenshell.guid.new()

    def _known(key: str) -> bool:
        pgid = copy_of.get(key, (key, None))[1]
        if pgid and pgid in sets_by_gid:
            reused.append(sets_by_gid[pgid])
            return True
        return False
    # Merge properties + neutral parameters with sync_to_ifc=True into per-pset dicts (avoiding duplicates).
    # Each entry is (value, compact slot); the slot carries the original measure type and unit.
    merged_psets: dict[str, dict[str, tuple[Any, dict[str, Any] | None]]] = defaultdict(dict)
    for pname, pdict in (properties or {}).items():
        if not isinstance(pdict, dict):
            continue
        for k, v in pdict.items():
            source = v.get("source") if isinstance(v, dict) else "direct"
            val = v.get("value") if isinstance(v, dict) else v
            if source == "type_inherited" and not ent.is_a("IfcTypeObject"):
                continue
            if val is not None:
                merged_psets[str(pname)][str(k)] = (val, v if isinstance(v, dict) else None)

    for group_name, ndict in (neutral_parameters or {}).items():
        if not isinstance(ndict, dict):
            continue
        for k, entry in ndict.items():
            if not isinstance(entry, dict) or not entry.get("sync_to_ifc", False):
                continue
            target_pset = str(entry.get("ifc_pset_target") or group_name)
            ov = entry.get("overrides_ifc")
            target_prop = str(ov["property"]) if isinstance(ov, dict) and ov.get("property") else str(k)
            if entry.get("value") is not None:
                # a neutral value is new or replaces the IFC value: it is typed from its JSON value
                merged_psets[target_pset][target_prop] = (entry["value"], None)

    direct_defs: list[Any] = []
    for pname, props_map in sorted(merged_psets.items()):
        if _known(pname):
            continue
        props = []
        for k in sorted(props_map):
            val, meta = props_map[k]
            p_ent = _create_property_entity(model, k, val, meta, unit_cache)
            if p_ent is not None:
                props.append(p_ent)
        if props:
            set_name, set_gid = _name_and_gid(pname)
            pset = model.create_entity(
                "IfcPropertySet",
                GlobalId=set_gid,
                OwnerHistory=owner_history,
                Name=set_name,
                HasProperties=props,
            )
            direct_defs.append(pset)
            if pname in copy_of:
                sets_by_gid[set_gid] = pset

    for qname, qdict in sorted((quantities or {}).items()):
        if not isinstance(qdict, dict) or _known(str(qname)):
            continue
        qtos = []
        for k, v in sorted(qdict.items()):
            source = v.get("source") if isinstance(v, dict) else "direct"
            val = v.get("value") if isinstance(v, dict) else v
            qtype = v.get("ifc_quantity_type") if isinstance(v, dict) else None
            if source == "type_inherited" and not ent.is_a("IfcTypeObject"):
                continue
            q_unit = _build_unit(model, v.get("ifc_unit"), unit_cache) if isinstance(v, dict) else None
            q_ent = _create_quantity_entity(model, str(k), val, explicit_qty_type=qtype, unit=q_unit)
            if q_ent is not None:
                qtos.append(q_ent)
        if qtos:
            set_name, set_gid = _name_and_gid(str(qname))
            qset = model.create_entity(
                "IfcElementQuantity",
                GlobalId=set_gid,
                OwnerHistory=owner_history,
                Name=set_name,
                Quantities=qtos,
            )
            direct_defs.append(qset)
            if str(qname) in copy_of:
                sets_by_gid[set_gid] = qset

    direct_defs.extend(reused)
    if not direct_defs:
        return
    if ent.is_a("IfcTypeObject"):
        existing = list(getattr(ent, "HasPropertySets", None) or [])
        _safe_set_attr(ent, "HasPropertySets", existing + direct_defs)
    else:
        for pdef in direct_defs:
            # a reused set keeps one relation (IFC2x3 allows only one per property set); the object joins it
            existing = [r for r in model.get_inverse(pdef) if r.is_a("IfcRelDefinesByProperties")]
            if existing:
                existing[0].RelatedObjects = tuple(existing[0].RelatedObjects) + (ent,)
                continue
            model.create_entity(
                "IfcRelDefinesByProperties",
                GlobalId=ifcopenshell.guid.new(),
                OwnerHistory=owner_history,
                RelatedObjects=[ent],
                RelatingPropertyDefinition=pdef,
            )


def reconstruct_ifc_from_compact(
    manifest: dict[str, Any],
    compact_doc: dict[str, Any],
    output_ifc_path: Path,
) -> tuple[Path, list[dict[str, Any]]]:
    """Reconstruct an EXPRESS-schema-valid IFC file solely from manifest + AI-Compact JSON (+ neutral params)."""
    schema = str(manifest["source"].get("schema") or "IFC4")
    model = ifcopenshell.file(schema=schema)
    reconstruction_notes: list[dict[str, Any]] = []

    owner_history = None
    if schema.upper() == "IFC2X3":
        person = model.create_entity("IfcPerson", Id="roundtrip", FamilyName="Audit")
        org = model.create_entity("IfcOrganization", Name="haparchida-ifc-json")
        pao = model.create_entity("IfcPersonAndOrganization", ThePerson=person, TheOrganization=org)
        app = model.create_entity(
            "IfcApplication",
            ApplicationDeveloper=org,
            Version=__version__,
            ApplicationFullName="haparchida-ifc-json-roundtrip",
            ApplicationIdentifier="HAPARCHIDA",
        )
        owner_history = model.create_entity(
            "IfcOwnerHistory",
            OwningUser=pao,
            OwningApplication=app,
            ChangeAction="ADDED",
            CreationDate=int(time.time()),
        )

    units = manifest.get("units") or {}
    scale = float(units.get("length_to_meter_scale", 1.0))
    len_unit = _build_length_unit(model, scale)
    # Areas and volumes are written in model units, so declare the model's area/volume units too
    area_unit = _build_area_volume_unit(model, "AREAUNIT", _manifest_scale(units, "area_to_m2_scale"))
    vol_unit = _build_area_volume_unit(model, "VOLUMEUNIT", _manifest_scale(units, "volume_to_m3_scale"))
    unit_cache: dict[str, Any] = {}  # per-property units, shared across the file
    plane_angle = model.create_entity("IfcSIUnit", UnitType="PLANEANGLEUNIT", Name="RADIAN")
    unit_assignment = model.create_entity("IfcUnitAssignment", Units=[len_unit, area_unit, vol_unit, plane_angle])

    origin_pt = model.create_entity("IfcCartesianPoint", Coordinates=(0.0, 0.0, 0.0))
    wcs = model.create_entity("IfcAxis2Placement3D", Location=origin_pt)
    rep_ctx = model.create_entity(
        "IfcGeometricRepresentationContext",
        ContextType="Model",
        CoordinateSpaceDimension=3,
        Precision=1e-5,
        WorldCoordinateSystem=wcs,
    )

    ent_by_gid: dict[str, Any] = {}
    storey_by_name: dict[str, Any] = {}
    spatial_nodes_meta: dict[str, dict[str, Any]] = {}

    def _collect_spatial_meta(nodes: list[dict[str, Any]]) -> None:
        for n in nodes:
            gid = n.get("global_id")
            if gid:
                spatial_nodes_meta[gid] = n
            _collect_spatial_meta(n.get("children") or [])

    _collect_spatial_meta(manifest.get("spatial_tree") or [])

    for pnode in manifest.get("spatial_tree") or []:
        if pnode.get("ifc_class") == "IfcProject":
            pgid = pnode.get("global_id") or ifcopenshell.guid.new()
            proj = model.create_entity(
                "IfcProject",
                GlobalId=pgid,
                OwnerHistory=owner_history,
                Name=pnode.get("name"),
                RepresentationContexts=[rep_ctx],
                UnitsInContext=unit_assignment,
            )
            for ak, av in (pnode.get("attributes") or {}).items():
                _safe_set_attr(proj, ak, av)
            if pnode.get("properties") or pnode.get("quantities"):
                _attach_psets_and_qtos(
                    model,
                    proj,
                    pnode.get("properties") or {},
                    pnode.get("quantities") or {},
                    None,
                    owner_history,
                    unit_cache=unit_cache,
                )
            ent_by_gid[pgid] = proj

    # 2. Create all semantic entities from compact_doc
    elements = compact_doc.get("elements", [])
    for rec in elements:
        gid = rec.get("global_id")
        if gid and gid in ent_by_gid:
            continue
        cls = rec.get("ifc_class") or "IfcBuildingElementProxy"
        ent = _create_semantic_entity(model, cls, gid, rec, owner_history, reconstruction_notes)
        if ent is None:
            continue
        actual_gid = getattr(ent, "GlobalId", None) or gid
        if actual_gid:
            ent_by_gid[actual_gid] = ent
        if ent.is_a("IfcBuildingStorey"):
            smeta = spatial_nodes_meta.get(actual_gid or "", {})
            elev_m = smeta.get("elevation_m")
            if isinstance(elev_m, (int, float)) and scale > 0 and getattr(ent, "Elevation", None) is None:
                _safe_set_attr(ent, "Elevation", float(elev_m) / scale)
            if rec.get("name"):
                storey_by_name[str(rec["name"])] = ent

    # 3. Rebuild spatial aggregation tree (IfcRelAggregates)
    def _link_spatial_tree(nodes: list[dict[str, Any]]) -> None:
        for n in nodes:
            pgid = n.get("global_id")
            parent = ent_by_gid.get(pgid) if pgid else None
            children = []
            for ch in n.get("children") or []:
                cgid = ch.get("global_id")
                cent = ent_by_gid.get(cgid) if cgid else None
                if cent is not None:
                    children.append(cent)
            if parent is not None and children:
                model.create_entity(
                    "IfcRelAggregates",
                    GlobalId=ifcopenshell.guid.new(),
                    OwnerHistory=owner_history,
                    RelatingObject=parent,
                    RelatedObjects=children,
                )
            _link_spatial_tree(n.get("children") or [])

    _link_spatial_tree(manifest.get("spatial_tree") or [])

    # 4. Rebuild containment, assemblies, types, voids/fills, boundaries, groups, materials, classifications, docs, Psets/Qtos/NeutralParams
    contained_by_container_gid: dict[str, list[Any]] = defaultdict(list)
    parts_by_parent_gid: dict[str, list[Any]] = defaultdict(list)
    ports_by_host_gid: dict[str, list[Any]] = defaultdict(list)
    shared_sets_by_gid: dict[str, Any] = {}  # same-name property set copies, created once each
    port_pairs: set[tuple[str, ...]] = set()
    objs_by_type_gid: dict[str, list[Any]] = defaultdict(list)
    objs_by_group_gid: dict[str, list[Any]] = defaultdict(list)
    material_cache: dict[str, Any] = {}
    clf_system_cache: dict[str, Any] = {}

    for rec in elements:
        gid = rec.get("global_id")
        ent = ent_by_gid.get(gid) if gid else None
        if ent is None:
            continue

        rels = rec.get("relations") or {}

        decomp_parent_gid = rels.get("decomposes_parent")
        if decomp_parent_gid and decomp_parent_gid in ent_by_gid and not _is_spatial_ent(ent):
            parts_by_parent_gid[decomp_parent_gid].append(ent)

        container_gid = rels.get("spatial_container_id")
        if container_gid and container_gid in ent_by_gid and ent.is_a("IfcProduct") and not ent.is_a("IfcOpeningElement"):
            contained_by_container_gid[container_gid].append(ent)
        elif (
            not container_gid
            and not decomp_parent_gid
            and ent.is_a("IfcElement")
            and not ent.is_a("IfcOpeningElement")
        ):
            st_gid = rec.get("storey_id")
            sname = rec.get("storey")
            if st_gid and st_gid in ent_by_gid:
                contained_by_container_gid[st_gid].append(ent)
            elif sname and str(sname) in storey_by_name:
                fallback_gid = getattr(storey_by_name[str(sname)], "GlobalId", None)
                if fallback_gid:
                    contained_by_container_gid[fallback_gid].append(ent)

        tref = rec.get("type_ref") or {}
        tgid = tref.get("global_id")
        if tgid and tgid in ent_by_gid and ent.is_a("IfcObject"):
            objs_by_type_gid[tgid].append(ent)

        if "voids_element" in rels and ent.is_a("IfcOpeningElement"):
            host = ent_by_gid.get(rels["voids_element"])
            if host is not None:
                model.create_entity(
                    "IfcRelVoidsElement",
                    GlobalId=ifcopenshell.guid.new(),
                    OwnerHistory=owner_history,
                    RelatingBuildingElement=host,
                    RelatedOpeningElement=ent,
                )
        host = ent_by_gid.get(rels.get("nested_in") or "")
        if host is not None and ent.is_a("IfcPort"):
            ports_by_host_gid[host.GlobalId].append(ent)
        for other_gid in rels.get("connected_to") or []:
            if other_gid in ent_by_gid and ent.is_a("IfcPort") and gid:
                port_pairs.add(tuple(sorted((gid, other_gid))))

        if "fills_opening" in rels and ent.is_a("IfcElement"):
            op = ent_by_gid.get(rels["fills_opening"])
            if op is not None:
                model.create_entity(
                    "IfcRelFillsElement",
                    GlobalId=ifcopenshell.guid.new(),
                    OwnerHistory=owner_history,
                    RelatingOpeningElement=op,
                    RelatedBuildingElement=ent,
                )

        for sp_gid in rels.get("bounds_spaces") or []:
            sp = ent_by_gid.get(sp_gid)
            if sp is not None and ent.is_a("IfcElement"):
                try:
                    model.create_entity(
                        "IfcRelSpaceBoundary",
                        GlobalId=ifcopenshell.guid.new(),
                        OwnerHistory=owner_history,
                        RelatingSpace=sp,
                        RelatedBuildingElement=ent,
                        PhysicalOrVirtualBoundary="PHYSICAL",
                        InternalOrExternalBoundary="NOTDEFINED",
                    )
                except Exception:
                    pass

        for grp in rels.get("groups") or []:
            ggid = grp.get("global_id")
            if ggid and ggid in ent_by_gid:
                objs_by_group_gid[ggid].append(ent)

        # Materials
        mats = rec.get("materials") or []
        if mats:
            has_layers = any(m.get("layer_thickness_m") is not None for m in mats)
            if has_layers:
                layers = []
                for m in mats:
                    mname = str(m.get("name") or "Unnamed")
                    if mname not in material_cache:
                        material_cache[mname] = model.create_entity("IfcMaterial", Name=mname)
                    thick_m = m.get("layer_thickness_m")
                    raw_thick = (float(thick_m) / scale) if isinstance(thick_m, (int, float)) and scale > 0 else 0.0
                    layers.append(
                        model.create_entity(
                            "IfcMaterialLayer",
                            Material=material_cache[mname],
                            LayerThickness=raw_thick,
                        )
                    )
                mat_target = model.create_entity("IfcMaterialLayerSet", MaterialLayers=layers)
            elif len(mats) == 1:
                mname = str(mats[0].get("name") or "Unnamed")
                if mname not in material_cache:
                    material_cache[mname] = model.create_entity("IfcMaterial", Name=mname)
                mat_target = material_cache[mname]
            else:
                mat_objs = []
                for m in mats:
                    mname = str(m.get("name") or "Unnamed")
                    if mname not in material_cache:
                        material_cache[mname] = model.create_entity("IfcMaterial", Name=mname)
                    mat_objs.append(material_cache[mname])
                mat_target = model.create_entity("IfcMaterialList", Materials=mat_objs)

            try:
                model.create_entity(
                    "IfcRelAssociatesMaterial",
                    GlobalId=ifcopenshell.guid.new(),
                    OwnerHistory=owner_history,
                    RelatedObjects=[ent],
                    RelatingMaterial=mat_target,
                )
            except Exception:
                pass

        # Classifications
        for c in rec.get("classifications") or []:
            sys_name = str(c.get("system") or "Classification")
            if sys_name not in clf_system_cache:
                if schema.upper() == "IFC2X3":
                    clf_system_cache[sys_name] = model.create_entity(
                        "IfcClassification", Source="Standard", Edition="1.0", Name=sys_name
                    )
                else:
                    clf_system_cache[sys_name] = model.create_entity("IfcClassification", Name=sys_name)
            clf_kwargs: dict[str, Any] = {
                "Name": c.get("name"),
                "Location": c.get("location"),
                "ReferencedSource": clf_system_cache[sys_name],
            }
            code_val = c.get("code")
            if schema.upper() == "IFC2X3":
                clf_kwargs["ItemReference"] = code_val
            else:
                clf_kwargs["Identification"] = code_val
            try:
                clf_ref = model.create_entity("IfcClassificationReference", **clf_kwargs)
                model.create_entity(
                    "IfcRelAssociatesClassification",
                    GlobalId=ifcopenshell.guid.new(),
                    OwnerHistory=owner_history,
                    RelatedObjects=[ent],
                    RelatingClassification=clf_ref,
                )
            except Exception:
                pass

        # Documents
        for d in rec.get("documents") or []:
            try:
                doc_kwargs: dict[str, Any] = {"Name": d.get("name"), "Location": d.get("location")}
                if schema.upper() == "IFC2X3":
                    doc_kwargs["ItemReference"] = d.get("identification")
                else:
                    doc_kwargs["Identification"] = d.get("identification")
                doc_ref = model.create_entity("IfcDocumentReference", **doc_kwargs)
                model.create_entity(
                    "IfcRelAssociatesDocument",
                    GlobalId=ifcopenshell.guid.new(),
                    OwnerHistory=owner_history,
                    RelatedObjects=[ent],
                    RelatingDocument=doc_ref,
                )
            except Exception:
                pass

        # Properties + Neutral Parameters (sync_to_ifc=True) + Quantities
        _attach_psets_and_qtos(
            model,
            ent,
            rec.get("properties") or {},
            rec.get("quantities") or {},
            rec.get("neutral_parameters"),
            owner_history,
            rec.get("duplicate_property_sets"),
            shared_sets_by_gid,
            unit_cache,
        )

    # Reconstruct material-level properties (IfcMaterialProperties / IfcExtendedMaterialProperties)
    mat_props_catalog = (manifest.get("vocabulary") or {}).get("material_properties") or {}
    for mname, sets in sorted(mat_props_catalog.items()):
        if mname not in material_cache:
            material_cache[mname] = model.create_entity("IfcMaterial", Name=mname)
        mat_ent = material_cache[mname]
        for set_name, pdict in sorted(sets.items()):
            props = []
            for k, slot in sorted(pdict.items()):
                val = slot.get("value") if isinstance(slot, dict) else slot
                pe = _create_property_entity(model, str(k), val, slot if isinstance(slot, dict) else None, unit_cache)
                if pe is not None:
                    props.append(pe)
            if not props:
                continue
            try:
                if schema.upper() == "IFC2X3":
                    model.create_entity(
                        "IfcExtendedMaterialProperties",
                        Material=mat_ent,
                        ExtendedProperties=props,
                        Name=str(set_name),
                    )
                else:
                    model.create_entity(
                        "IfcMaterialProperties",
                        Name=str(set_name),
                        Properties=props,
                        Material=mat_ent,
                    )
            except Exception:
                pass

    # Emit batched containment, element-assembly decomposition, type, and group relations
    for cgid, rel_els in sorted(contained_by_container_gid.items()):
        model.create_entity(
            "IfcRelContainedInSpatialStructure",
            GlobalId=ifcopenshell.guid.new(),
            OwnerHistory=owner_history,
            RelatingStructure=ent_by_gid[cgid],
            RelatedElements=rel_els,
        )
    for pgid, part_els in sorted(parts_by_parent_gid.items()):
        model.create_entity(
            "IfcRelAggregates",
            GlobalId=ifcopenshell.guid.new(),
            OwnerHistory=owner_history,
            RelatingObject=ent_by_gid[pgid],
            RelatedObjects=part_els,
        )
    # Ports: IFC2x3 links a port to its element with IfcRelConnectsPortToElement, IFC4 nests it.
    for hgid, ports in sorted(ports_by_host_gid.items()):
        if model.schema.upper() == "IFC2X3":
            for port in ports:
                model.create_entity(
                    "IfcRelConnectsPortToElement",
                    GlobalId=ifcopenshell.guid.new(),
                    OwnerHistory=owner_history,
                    RelatingPort=port,
                    RelatedElement=ent_by_gid[hgid],
                )
        else:
            model.create_entity(
                "IfcRelNests",
                GlobalId=ifcopenshell.guid.new(),
                OwnerHistory=owner_history,
                RelatingObject=ent_by_gid[hgid],
                RelatedObjects=ports,
            )
    for a_gid, b_gid in sorted(port_pairs):
        model.create_entity(
            "IfcRelConnectsPorts",
            GlobalId=ifcopenshell.guid.new(),
            OwnerHistory=owner_history,
            RelatingPort=ent_by_gid[a_gid],
            RelatedPort=ent_by_gid[b_gid],
        )
    for tgid, rel_objs in sorted(objs_by_type_gid.items()):
        model.create_entity(
            "IfcRelDefinesByType",
            GlobalId=ifcopenshell.guid.new(),
            OwnerHistory=owner_history,
            RelatedObjects=rel_objs,
            RelatingType=ent_by_gid[tgid],
        )
    for ggid, rel_objs in sorted(objs_by_group_gid.items()):
        model.create_entity(
            "IfcRelAssignsToGroup",
            GlobalId=ifcopenshell.guid.new(),
            OwnerHistory=owner_history,
            RelatedObjects=rel_objs,
            RelatingGroup=ent_by_gid[ggid],
        )
    referenced: dict[str, list[Any]] = defaultdict(list)
    for rec in compact_doc.get("elements", []):
        for sgid in (rec.get("relations") or {}).get("referenced_in_spatial") or []:
            if sgid in ent_by_gid and rec.get("global_id") in ent_by_gid:
                referenced[sgid].append(ent_by_gid[rec["global_id"]])
    for sgid, rel_objs in sorted(referenced.items()):
        model.create_entity(
            "IfcRelReferencedInSpatialStructure",
            GlobalId=ifcopenshell.guid.new(),
            OwnerHistory=owner_history,
            RelatedElements=rel_objs,
            RelatingStructure=ent_by_gid[sgid],
        )

    output_ifc_path.parent.mkdir(parents=True, exist_ok=True)
    model.write(str(output_ifc_path))
    return output_ifc_path, reconstruction_notes


def _split_same_name_sets(ent: Any, psets: dict[str, dict[str, Any]]) -> None:
    """Same rule as the parser: copies of a property set name on one object are compared one by one,
    keyed `<Name> #<GlobalId>`; values from the type stay under the plain name."""
    by_name: dict[str, list[Any]] = defaultdict(list)
    for rel in getattr(ent, "IsDefinedBy", None) or []:
        if rel.is_a("IfcRelDefinesByProperties"):
            pdef = rel.RelatingPropertyDefinition
            if pdef is not None and pdef.is_a("IfcPropertySetDefinition") and getattr(pdef, "Name", None):
                by_name[str(pdef.Name)].append(pdef)
    if ent.is_a("IfcTypeObject"):
        for pdef in getattr(ent, "HasPropertySets", None) or []:
            if getattr(pdef, "Name", None):
                by_name[str(pdef.Name)].append(pdef)
    for name, group in by_name.items():
        if len(group) < 2:
            continue
        merged = psets.pop(name, {})
        copy_keys: set[str] = set()
        for pdef in group:
            vals = {k: _clean_json_value(v) for k, v in (ifc_element.get_property_definition(pdef) or {}).items()
                    if k != "id" and v is not None}
            copy_keys.update(vals)
            if vals:
                psets[duplicate_pset_key(name, getattr(pdef, "GlobalId", None), pdef.id())] = vals
        rest = {k: v for k, v in merged.items() if k not in copy_keys}
        if rest:
            psets[name] = rest

    typ = ifc_element.get_type(ent) if ent.is_a("IfcObject") else None
    for name, group in same_name_sets(list(getattr(typ, "HasPropertySets", None) or [])).items():
        own = {k for pdef in by_name.get(name, []) for k in (ifc_element.get_property_definition(pdef) or {})}
        rest = {k: v for k, v in psets.pop(name, {}).items() if k in own}
        if rest:
            psets[name] = rest
        for pdef in group:
            vals = {k: _clean_json_value(v) for k, v in (ifc_element.get_property_definition(pdef) or {}).items()
                    if k != "id" and v is not None and k not in own}
            if vals:
                psets[duplicate_pset_key(name, getattr(pdef, "GlobalId", None), pdef.id())] = vals


def _port_relations(model: ifcopenshell.file) -> tuple[set[tuple[str, str]], set[tuple[str, ...]]]:
    """(host, port) pairs and unordered port-to-port connections."""
    nest_pairs: set[tuple[str, str]] = set()
    rel_classes = ["IfcRelNests"] + (["IfcRelConnectsPortToElement"] if model.schema.upper() == "IFC2X3" else [])
    for cls in rel_classes:
        for rel in model.by_type(cls):
            if cls == "IfcRelNests":
                host, ports = rel.RelatingObject, [p for p in (rel.RelatedObjects or []) if p.is_a("IfcPort")]
            else:
                host, ports = rel.RelatedElement, [rel.RelatingPort]
            for port in ports:
                if host is not None and port is not None and getattr(host, "GlobalId", None) and getattr(port, "GlobalId", None):
                    nest_pairs.add((host.GlobalId, port.GlobalId))
    link_pairs: set[tuple[str, ...]] = set()
    for rel in model.by_type("IfcRelConnectsPorts"):
        a, b = rel.RelatingPort, rel.RelatedPort
        if a is not None and b is not None and getattr(a, "GlobalId", None) and getattr(b, "GlobalId", None):
            link_pairs.add(tuple(sorted((a.GlobalId, b.GlobalId))))
    return nest_pairs, link_pairs


def _value_signature(prop: Any) -> tuple[Any, Any] | None:
    """(measure type(s), unit) of one property or quantity; None for kinds compared by value only."""
    if prop.is_a("IfcPropertySingleValue"):
        nv = getattr(prop, "NominalValue", None)
        if nv is None or not hasattr(nv, "is_a"):
            return None
        mtype: Any = nv.is_a()
    elif prop.is_a("IfcPropertyListValue"):
        mtype = tuple(v.is_a() for v in (getattr(prop, "ListValues", None) or []) if hasattr(v, "is_a"))
    elif prop.is_a("IfcPhysicalSimpleQuantity"):
        mtype = prop.is_a()
    else:
        return None
    unit = getattr(prop, "Unit", None)
    spec = _unit_spec(unit)
    return mtype, (json.dumps(spec, sort_keys=True) if spec else _format_unit_label(unit))


def _property_signatures(ent: Any) -> dict[str, dict[str, tuple[Any, Any]]]:
    """Measure type and unit per property, keyed like the snapshot's `psets` (type sets first, then own sets)."""
    out: dict[str, dict[str, tuple[Any, Any]]] = defaultdict(dict)

    def _add(key: str, pdef: Any) -> None:
        if pdef.is_a("IfcPropertySet"):
            items = getattr(pdef, "HasProperties", None)
        elif pdef.is_a("IfcElementQuantity"):
            items = getattr(pdef, "Quantities", None)
        else:
            items = None
        for p in items or []:
            name = getattr(p, "Name", None)
            sig = _value_signature(p) if name else None
            if sig is not None:
                out[key][str(name)] = sig

    if ent.is_a("IfcTypeObject"):
        own = list(getattr(ent, "HasPropertySets", None) or [])
    else:
        typ = ifc_element.get_type(ent) if ent.is_a("IfcObject") else None
        type_sets = [p for p in getattr(typ, "HasPropertySets", None) or [] if hasattr(p, "is_a") and getattr(p, "Name", None)]
        twice = same_name_sets(type_sets)
        for pdef in type_sets:
            name = str(pdef.Name)
            _add(duplicate_pset_key(name, getattr(pdef, "GlobalId", None), pdef.id()) if name in twice else name, pdef)
        own = [
            rel.RelatingPropertyDefinition
            for rel in getattr(ent, "IsDefinedBy", None) or []
            if rel.is_a("IfcRelDefinesByProperties")
        ]
    own = [p for p in own if hasattr(p, "is_a") and getattr(p, "Name", None)]
    name_counts = Counter(str(p.Name) for p in own)
    for pdef in own:
        name = str(pdef.Name)
        key = name if name_counts[name] < 2 else duplicate_pset_key(name, getattr(pdef, "GlobalId", None), pdef.id())
        _add(key, pdef)
    return out


def _collect_ifc_semantic_snapshot(model: ifcopenshell.file) -> dict[str, Any]:
    """Extract an independent semantic snapshot directly from an opened IFC file across all 11 dimensions."""
    units = _extract_units(model)  # same scales and fallbacks as the parser
    scale = float(units["length_to_meter_scale"])

    container_by_el: dict[str, str] = {}
    for rel in model.by_type("IfcRelContainedInSpatialStructure"):
        st = getattr(rel, "RelatingStructure", None)
        st_gid = getattr(st, "GlobalId", None) if st else None
        if st_gid:
            for el in getattr(rel, "RelatedElements", None) or []:
                gid = getattr(el, "GlobalId", None)
                if gid and not el.is_a("IfcOpeningElement"):
                    container_by_el[gid] = st_gid

    agg_pairs: set[tuple[str, str]] = set()
    for rel in model.by_type("IfcRelAggregates"):
        p = getattr(rel, "RelatingObject", None)
        p_gid = getattr(p, "GlobalId", None) if p else None
        if not p_gid:
            continue
        for ch in getattr(rel, "RelatedObjects", None) or []:
            c_gid = getattr(ch, "GlobalId", None)
            if c_gid and not _is_spatial_ent(ch):
                agg_pairs.add((p_gid, c_gid))

    type_pairs: set[tuple[str, str]] = set()
    for rel in model.by_type("IfcRelDefinesByType"):
        t = getattr(rel, "RelatingType", None)
        t_gid = getattr(t, "GlobalId", None) if t else None
        if not t_gid:
            continue
        for obj in getattr(rel, "RelatedObjects", None) or []:
            o_gid = getattr(obj, "GlobalId", None)
            if o_gid:
                type_pairs.add((o_gid, t_gid))

    group_pairs: set[tuple[str, str]] = set()
    for rel in model.by_type("IfcRelAssignsToGroup"):
        g = getattr(rel, "RelatingGroup", None)
        g_gid = getattr(g, "GlobalId", None) if g else None
        if not g_gid:
            continue
        for obj in getattr(rel, "RelatedObjects", None) or []:
            o_gid = getattr(obj, "GlobalId", None)
            if o_gid:
                group_pairs.add((o_gid, g_gid))

    space_boundary_pairs: set[tuple[str, str]] = set()
    for rel in model.by_type("IfcRelSpaceBoundary"):
        sp = getattr(rel, "RelatingSpace", None)
        el = getattr(rel, "RelatedBuildingElement", None)
        if sp and el and getattr(sp, "GlobalId", None) and getattr(el, "GlobalId", None):
            space_boundary_pairs.add((el.GlobalId, sp.GlobalId))

    clfs_by_gid: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for rel in model.by_type("IfcRelAssociatesClassification"):
        ref = getattr(rel, "RelatingClassification", None)
        if ref is None:
            continue
        code = str(getattr(ref, "Identification", None) or getattr(ref, "ItemReference", None) or getattr(ref, "Name", None) or "")
        src = getattr(ref, "ReferencedSource", None)
        sys_name = str(getattr(src, "Name", None) or "Classification")
        for obj in getattr(rel, "RelatedObjects", None) or []:
            gid = getattr(obj, "GlobalId", None)
            if gid and code:
                clfs_by_gid[gid].add((sys_name, code))

    entities: dict[str, dict[str, Any]] = {}
    for base_type in ("IfcSpatialStructureElement", "IfcSpatialElement", "IfcElement", "IfcPort", "IfcSystem", "IfcZone", "IfcTypeObject"):
        try:
            typed_ents = model.by_type(base_type)
        except RuntimeError:
            continue
        for ent in typed_ents:
            gid = getattr(ent, "GlobalId", None)
            if not gid or gid in entities:
                continue
            psets_raw = ifc_element.get_psets(ent, should_inherit=True) or {}
            psets: dict[str, dict[str, Any]] = {}
            for pname, pvals in psets_raw.items():
                # bounded, table and complex values hold IFC objects, which no report can be written with
                cleaned = {k: _clean_json_value(v) for k, v in pvals.items() if k != "id" and v is not None}
                if cleaned:
                    psets[pname] = cleaned
            _split_same_name_sets(ent, psets)

            mat = ifc_element.get_material(ent, should_inherit=True)
            mat_names: list[str] = []
            layer_thicknesses_m: list[float] = []
            if mat is not None:
                if mat.is_a("IfcMaterial") and getattr(mat, "Name", None):
                    mat_names.append(str(mat.Name))
                elif mat.is_a("IfcMaterialLayerSetUsage") and getattr(mat, "ForLayerSet", None):
                    for l in mat.ForLayerSet.MaterialLayers or []:
                        if getattr(l, "Material", None) and getattr(l.Material, "Name", None):
                            mat_names.append(str(l.Material.Name))
                        if isinstance(getattr(l, "LayerThickness", None), (int, float)):
                            layer_thicknesses_m.append(round(float(l.LayerThickness) * scale, 5))
                elif mat.is_a("IfcMaterialLayerSet"):
                    for l in mat.MaterialLayers or []:
                        if getattr(l, "Material", None) and getattr(l.Material, "Name", None):
                            mat_names.append(str(l.Material.Name))
                        if isinstance(getattr(l, "LayerThickness", None), (int, float)):
                            layer_thicknesses_m.append(round(float(l.LayerThickness) * scale, 5))
                elif mat.is_a("IfcMaterialConstituentSet"):
                    mat_names.extend(
                        str(c.Material.Name)
                        for c in (mat.MaterialConstituents or [])
                        if getattr(c, "Material", None) and getattr(c.Material, "Name", None)
                    )
                elif mat.is_a("IfcMaterialProfileSetUsage") and getattr(mat, "ForProfileSet", None):
                    mat_names.extend(
                        str(p.Material.Name)
                        for p in (mat.ForProfileSet.MaterialProfiles or [])
                        if getattr(p, "Material", None) and getattr(p.Material, "Name", None)
                    )
                elif mat.is_a("IfcMaterialProfileSet"):
                    mat_names.extend(
                        str(p.Material.Name)
                        for p in (mat.MaterialProfiles or [])
                        if getattr(p, "Material", None) and getattr(p.Material, "Name", None)
                    )
                elif mat.is_a("IfcMaterialList"):
                    mat_names.extend(str(m.Name) for m in (mat.Materials or []) if getattr(m, "Name", None))

            entities[gid] = {
                "ifc_class": ent.is_a(),
                "name": getattr(ent, "Name", None),
                "description": getattr(ent, "Description", None),
                "object_type": getattr(ent, "ObjectType", None),
                "tag": getattr(ent, "Tag", None),
                "predefined_type": getattr(ent, "PredefinedType", None),
                "attributes": _extract_direct_attributes(ent),
                "container_gid": container_by_el.get(gid),
                "psets": psets,
                "ptypes": _property_signatures(ent),
                "materials": sorted(set(mat_names)),
                "layer_thicknesses_m": layer_thicknesses_m,
                "classifications": sorted(clfs_by_gid.get(gid, set())),
            }

    void_pairs = set()
    for rel in model.by_type("IfcRelVoidsElement"):
        h = getattr(rel, "RelatingBuildingElement", None)
        o = getattr(rel, "RelatedOpeningElement", None)
        if h and o and getattr(h, "GlobalId", None) and getattr(o, "GlobalId", None):
            void_pairs.add((h.GlobalId, o.GlobalId))

    port_nest_pairs, port_link_pairs = _port_relations(model)

    fill_pairs = set()
    for rel in model.by_type("IfcRelFillsElement"):
        o = getattr(rel, "RelatingOpeningElement", None)
        f = getattr(rel, "RelatedBuildingElement", None)
        if o and f and getattr(o, "GlobalId", None) and getattr(f, "GlobalId", None):
            fill_pairs.add((o.GlobalId, f.GlobalId))

    return {
        "schema": model.schema,
        "length_to_meter_scale": scale,
        "area_to_m2_scale": float(units["area_to_m2_scale"]),
        "volume_to_m3_scale": float(units["volume_to_m3_scale"]),
        "entities": entities,
        "material_properties": _index_material_properties(model),
        "type_pairs": type_pairs,
        "group_pairs": group_pairs,
        "space_boundary_pairs": space_boundary_pairs,
        "agg_pairs": agg_pairs,
        "void_pairs": void_pairs,
        "fill_pairs": fill_pairs,
        "port_nest_pairs": port_nest_pairs,
        "port_link_pairs": port_link_pairs,
    }


# Relations the audit compares one by one, or that only say how the file is organised
_AUDITED_RELATIONS = (
    "IfcRelDefinesByProperties", "IfcRelDefinesByType", "IfcRelDefinesByTemplate", "IfcRelDeclares", "IfcRelAssignsToGroup",
    "IfcRelSpaceBoundary", "IfcRelAggregates", "IfcRelVoidsElement", "IfcRelFillsElement", "IfcRelConnectsPorts",
    "IfcRelConnectsPortToElement", "IfcRelContainedInSpatialStructure", "IfcRelAssociatesMaterial", "IfcRelAssociatesClassification",
)
_RELATIONS_IN_COMPACT_JSON = {"IfcRelAssociatesDocument", "IfcRelReferencedInSpatialStructure"}
_GEOREFERENCE = ("IfcProjectedCRS", "IfcMapConversion")  # kept in compact JSON; not in IFC2x


def _objects_and_relations(model: ifcopenshell.file) -> Counter[tuple[str, ...]]:
    """Every object, and every pair that an unaudited relation connects: what a file holds beyond the compared values."""

    def _key(x: Any) -> str:
        names = (getattr(x, a, None) for a in ("GlobalId", "Identification", "DocumentId", "ItemReference", "Name"))
        return str(next((n for n in names if n), x.is_a()))

    def _ends(rel: Any, prefix: str) -> list[Any]:
        values = [v for k, v in rel.get_info(recursive=False).items() if k.startswith(prefix)]
        flat = [x for v in values for x in (v if isinstance(v, (list, tuple)) else [v])]
        return [x for x in flat if hasattr(x, "is_a")]

    out: Counter[tuple[str, ...]] = Counter((o.is_a(), str(o.GlobalId)) for o in model.by_type("IfcObjectDefinition"))
    if not model.schema.upper().startswith("IFC2"):
        for cls in _GEOREFERENCE:
            out[cls, ""] += len(model.by_type(cls))
    for rel in model.by_type("IfcRelationship"):
        if any(rel.is_a(cls) for cls in _AUDITED_RELATIONS):
            continue
        for a in _ends(rel, "Relating"):
            for b in _ends(rel, "Related"):
                if not (rel.is_a("IfcRelNests") and b.is_a("IfcPort")):
                    out[rel.is_a(), _key(a), _key(b)] += 1
    return out


def _not_rebuilt(original: ifcopenshell.file, rebuilt: ifcopenshell.file, compact_doc: dict[str, Any]) -> list[dict[str, Any]]:
    """What the rebuilt file does not hold, by IFC class, and whether compact JSON still has it. Geometry is left out on purpose."""
    missing = _objects_and_relations(original) - _objects_and_relations(rebuilt)
    in_json = {str(el.get("global_id")) for el in compact_doc.get("elements", [])}
    rows: dict[tuple[str, bool], int] = defaultdict(int)
    for key, count in missing.items():
        kept = key[0] in _GEOREFERENCE or (key[1] in in_json if len(key) == 2 else key[0] in _RELATIONS_IN_COMPACT_JSON)
        rows[key[0], kept] += count
    return [{"ifc_class": cls, "count": n, "in_compact_json": kept} for (cls, kept), n in sorted(rows.items())]


def _vals_match(a: Any, b: Any) -> bool:
    if a == b:
        return True
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool) and not isinstance(b, bool):
        return abs(float(a) - float(b)) <= 1e-4
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)) and len(a) == len(b):
        return all(_vals_match(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        ka = {k for k in a if k != "id"}
        kb = {k for k in b if k != "id"}
        return ka == kb and all(_vals_match(a[k], b[k]) for k in ka)
    return str(a).strip() == str(b).strip()


def run_reverse_roundtrip_audit(
    *,
    original_ifc_path: Path,
    manifest: dict[str, Any],
    compact_doc: dict[str, Any],
    output_dir: Path,
    slug: str,
) -> dict[str, Any]:
    """Run full 11-dimension bidirectional audit (original IFC <-> compact JSON + neutral params <-> reconstructed IFC)."""
    t0 = time.perf_counter()
    reconstructed_path = output_dir / f"{slug}.reconstructed.ifc"
    _, recon_notes = reconstruct_ifc_from_compact(manifest, compact_doc, reconstructed_path)

    errors: list[dict[str, Any]] = []
    err_seq = 0

    def _record_error(
        *,
        direction: str,
        severity: str,
        stage_to_review: str,
        category: str,
        global_id: str | None,
        ifc_class: str,
        field_path: str,
        original_value: Any,
        reconstructed_value: Any,
        diagnosis: str,
    ) -> None:
        nonlocal err_seq
        err_seq += 1
        errors.append(
            {
                "error_id": f"RT-{err_seq:04d}",
                "direction": direction,
                "severity": severity,
                "stage_to_review": stage_to_review,
                "category": category,
                "global_id": global_id,
                "ifc_class": ifc_class,
                "field_path": field_path,
                "original_value": original_value,
                "reconstructed_value": reconstructed_value,
                "diagnosis": diagnosis,
                "llm_review_prompt": (
                    f"Review bidirectional round-trip audit error [{f'RT-{err_seq:04d}'}] "
                    f"(direction={direction}, stage={stage_to_review}, category={category}, "
                    f"entity={ifc_class} {global_id or '—'}, field={field_path}): "
                    f"expected={original_value!r} vs reconstructed_ifc={reconstructed_value!r}. "
                    f"Diagnosis: {diagnosis}. Recommend the exact parser, neutral_params, or roundtrip fix."
                ),
            }
        )

    # 0. EXPRESS Schema Validation on Reconstructed IFC
    val_logger = ifcopenshell.validate.json_logger()
    ifcopenshell.validate.validate(str(reconstructed_path), val_logger)
    schema_validation_errors = len(val_logger.statements)
    for stmt in val_logger.statements[:100]:
        inst = stmt.get("instance")
        inst_cls = inst.is_a() if hasattr(inst, "is_a") else "Unknown"
        inst_gid = getattr(inst, "GlobalId", None) if inst is not None else None
        _record_error(
            direction="schema_validation",
            severity="error",
            stage_to_review="parser.py (_extract_direct_attributes) / roundtrip.py",
            category="express_schema_validation_error",
            global_id=inst_gid,
            ifc_class=inst_cls,
            field_path=str(stmt.get("attribute") or "schema"),
            original_value="VALID",
            reconstructed_value=str(stmt.get("message") or "invalid"),
            diagnosis="Reconstructed IFC violated an EXPRESS schema constraint or required attribute.",
        )

    orig_model = ifcopenshell.open(str(original_ifc_path))
    recon_model = ifcopenshell.open(str(reconstructed_path))

    orig_snap = _collect_ifc_semantic_snapshot(orig_model)
    recon_snap = _collect_ifc_semantic_snapshot(recon_model)

    # Pre-index intentional neutral overrides so Direction 1 does not false-alarm on them
    # Key: (global_id, target_pset, target_prop) -> expected_override_value
    override_index: dict[tuple[str, str, str], Any] = {}
    for el in compact_doc.get("elements", []):
        gid = el.get("global_id")
        if not gid:
            continue
        for gname, ndict in (el.get("neutral_parameters") or {}).items():
            if not isinstance(ndict, dict):
                continue
            for k, entry in ndict.items():
                if not isinstance(entry, dict) or not entry.get("sync_to_ifc", False):
                    continue
                ov = entry.get("overrides_ifc")
                if isinstance(ov, dict) and ov.get("pset") and ov.get("property"):
                    override_index[(gid, str(ov["pset"]), str(ov["property"]))] = entry.get("value")

    # =========================================================================
    # DIRECTION 1 — Native IFC Preservation (original.ifc -> reconstructed.ifc)
    # =========================================================================
    if orig_snap["schema"] != recon_snap["schema"]:
        _record_error(
            direction="forward_ifc_loss",
            severity="error",
            stage_to_review="parser.py / roundtrip.py",
            category="schema_mismatch",
            global_id=None,
            ifc_class="IfcProject",
            field_path="FILE_SCHEMA",
            original_value=orig_snap["schema"],
            reconstructed_value=recon_snap["schema"],
            diagnosis="Reconstructed IFC schema differs from original IFC schema.",
        )
    # Values are written in model units, so a different length, area or volume unit makes them wrong.
    for scale_key, label, builder in (
        ("length_to_meter_scale", "Length", "_build_length_unit"),
        ("area_to_m2_scale", "Area", "_build_area_volume_unit"),
        ("volume_to_m3_scale", "Volume", "_build_area_volume_unit"),
    ):
        o_scale, r_scale = orig_snap[scale_key], recon_snap[scale_key]
        if not math.isclose(o_scale, r_scale, rel_tol=1e-6, abs_tol=0.0):
            _record_error(
                direction="forward_ifc_loss",
                severity="error",
                stage_to_review=f"parser.py (_extract_units) / roundtrip.py ({builder})",
                category="unit_scale_mismatch",
                global_id=None,
                ifc_class="IfcUnitAssignment",
                field_path=scale_key,
                original_value=o_scale,
                reconstructed_value=r_scale,
                diagnosis=f"{label} unit scale was not preserved in reconstructed IFC; "
                f"its {label.lower()} values are off by a factor of {r_scale / o_scale if o_scale else float('nan'):.6g}.",
            )

    orig_ents = orig_snap["entities"]
    recon_ents = recon_snap["entities"]
    props_checked = 0
    props_matched = 0
    intentional_overrides_verified = 0
    attrs_checked = 0
    attrs_matched = 0
    containment_checked = 0
    containment_matched = 0
    materials_checked = 0
    materials_matched = 0
    thicknesses_checked = 0
    thicknesses_matched = 0
    classifications_checked = 0
    classifications_matched = 0

    for gid in sorted(orig_ents.keys()):
        o = orig_ents[gid]
        r = recon_ents.get(gid)
        if r is None:
            _record_error(
                direction="forward_ifc_loss",
                severity="error",
                stage_to_review="parser.py (parse_ifc_to_compact)",
                category="missing_entity_after_roundtrip",
                global_id=gid,
                ifc_class=o["ifc_class"],
                field_path="entity",
                original_value=o["ifc_class"],
                reconstructed_value=None,
                diagnosis="Entity existed in original IFC but was lost during JSON export or reconstruction.",
            )
            continue

        if o["ifc_class"] != r["ifc_class"]:
            _record_error(
                direction="forward_ifc_loss",
                severity="error",
                stage_to_review="parser.py / roundtrip.py",
                category="class_mismatch",
                global_id=gid,
                ifc_class=o["ifc_class"],
                field_path="ifc_class",
                original_value=o["ifc_class"],
                reconstructed_value=r["ifc_class"],
                diagnosis="Entity IFC class changed during round-trip.",
            )

        # Core metadata + direct attributes audit
        for core_field in ("name", "description", "object_type", "tag", "predefined_type"):
            if o[core_field] is not None:
                attrs_checked += 1
                if _vals_match(o[core_field], r[core_field]):
                    attrs_matched += 1
                else:
                    _record_error(
                        direction="forward_ifc_loss",
                        severity="warning",
                        stage_to_review="parser.py / roundtrip.py",
                        category="attribute_drift",
                        global_id=gid,
                        ifc_class=o["ifc_class"],
                        field_path=core_field,
                        original_value=o[core_field],
                        reconstructed_value=r[core_field],
                        diagnosis=f"Core metadata field `{core_field}` differed after round-trip.",
                    )
        for ak, aval in sorted((o.get("attributes") or {}).items()):
            attrs_checked += 1
            rval = (r.get("attributes") or {}).get(ak)
            if _vals_match(aval, rval):
                attrs_matched += 1
            else:
                _record_error(
                    direction="forward_ifc_loss",
                    severity="warning",
                    stage_to_review="parser.py (_extract_direct_attributes) / roundtrip.py",
                    category="attribute_drift",
                    global_id=gid,
                    ifc_class=o["ifc_class"],
                    field_path=f"attributes.{ak}",
                    original_value=aval,
                    reconstructed_value=rval,
                    diagnosis=f"Direct entity attribute `{ak}` differed after round-trip.",
                )

        if o["container_gid"] is not None:
            containment_checked += 1
            if o["container_gid"] == r["container_gid"]:
                containment_matched += 1
            else:
                _record_error(
                    direction="forward_ifc_loss",
                    severity="warning",
                    stage_to_review="parser.py (_resolve_spatial_path) / roundtrip.py",
                    category="spatial_containment_mismatch",
                    global_id=gid,
                    ifc_class=o["ifc_class"],
                    field_path="spatial_container_id",
                    original_value=o["container_gid"],
                    reconstructed_value=r["container_gid"],
                    diagnosis="Exact spatial container (IfcSpace / IfcBuildingStorey) differs after round-trip.",
                )

        # Properties & Quantities (respecting intentional neutral overrides)
        for pname, pdict in sorted(o["psets"].items()):
            r_pdict = r["psets"].get(pname, {})
            for k, oval in sorted(pdict.items()):
                props_checked += 1
                ov_key = (gid, pname, k)
                if ov_key in override_index:
                    # Direction 1 acknowledges intentional neutral override and checks against overridden value
                    expected_ov = override_index[ov_key]
                    if k in r_pdict and _vals_match(expected_ov, r_pdict[k]):
                        props_matched += 1
                        intentional_overrides_verified += 1
                    else:
                        _record_error(
                            direction="reverse_neutral_loss",
                            severity="error",
                            stage_to_review="neutral_params.py / roundtrip.py",
                            category="neutral_override_not_applied",
                            global_id=gid,
                            ifc_class=o["ifc_class"],
                            field_path=f"{pname}.{k}",
                            original_value=expected_ov,
                            reconstructed_value=r_pdict.get(k),
                            diagnosis="Intentional neutral override value was not preserved in reconstructed IFC.",
                        )
                    continue

                if k not in r_pdict:
                    _record_error(
                        direction="forward_ifc_loss",
                        severity="warning",
                        stage_to_review="parser.py (_extract_psets_with_provenance) / roundtrip.py",
                        category="missing_property_after_roundtrip",
                        global_id=gid,
                        ifc_class=o["ifc_class"],
                        field_path=f"{pname}.{k}",
                        original_value=oval,
                        reconstructed_value=None,
                        diagnosis="Property or quantity present in original IFC was missing after JSON -> IFC round-trip.",
                    )
                elif _vals_match(oval, r_pdict[k]):
                    # Equal values can still hide a changed measure type or unit (e.g. IfcLengthMeasure -> IfcReal)
                    o_sig = (o.get("ptypes") or {}).get(pname, {}).get(k)
                    r_sig = (r.get("ptypes") or {}).get(pname, {}).get(k)
                    if o_sig is not None and r_sig is not None and o_sig != r_sig:
                        _record_error(
                            direction="forward_ifc_loss",
                            severity="error",
                            stage_to_review="parser.py (_value_type_info) / roundtrip.py (_create_property_entity)",
                            category="property_type_drift",
                            global_id=gid,
                            ifc_class=o["ifc_class"],
                            field_path=f"{pname}.{k}",
                            original_value={"type": o_sig[0], "unit": o_sig[1]},
                            reconstructed_value={"type": r_sig[0], "unit": r_sig[1]},
                            diagnosis="Property value survived but its IFC measure type or unit changed in reconstructed IFC.",
                        )
                    else:
                        props_matched += 1
                else:
                    _record_error(
                        direction="forward_ifc_loss",
                        severity="warning",
                        stage_to_review="parser.py / roundtrip.py",
                        category="property_value_drift",
                        global_id=gid,
                        ifc_class=o["ifc_class"],
                        field_path=f"{pname}.{k}",
                        original_value=oval,
                        reconstructed_value=r_pdict[k],
                        diagnosis="Property value drifted between original IFC and reconstructed IFC.",
                    )

        # Materials & Layer Thicknesses
        if o["materials"]:
            materials_checked += 1
            if o["materials"] == r["materials"]:
                materials_matched += 1
            else:
                _record_error(
                    direction="forward_ifc_loss",
                    severity="warning",
                    stage_to_review="parser.py (_extract_materials) / roundtrip.py",
                    category="material_mismatch",
                    global_id=gid,
                    ifc_class=o["ifc_class"],
                    field_path="materials",
                    original_value=o["materials"],
                    reconstructed_value=r["materials"],
                    diagnosis="Associated material list differs between original IFC and reconstructed IFC.",
                )
        if o["layer_thicknesses_m"]:
            thicknesses_checked += 1
            if _vals_match(o["layer_thicknesses_m"], r["layer_thicknesses_m"]):
                thicknesses_matched += 1
            else:
                _record_error(
                    direction="forward_ifc_loss",
                    severity="warning",
                    stage_to_review="parser.py (_extract_materials) / roundtrip.py",
                    category="material_layer_thickness_drift",
                    global_id=gid,
                    ifc_class=o["ifc_class"],
                    field_path="materials.layer_thickness_m",
                    original_value=o["layer_thicknesses_m"],
                    reconstructed_value=r["layer_thicknesses_m"],
                    diagnosis="Material layer thicknesses drifted during unit conversion or reconstruction.",
                )

        # Classifications
        if o["classifications"]:
            classifications_checked += 1
            if o["classifications"] == r["classifications"]:
                classifications_matched += 1
            else:
                _record_error(
                    direction="forward_ifc_loss",
                    severity="warning",
                    stage_to_review="parser.py / roundtrip.py",
                    category="classification_mismatch",
                    global_id=gid,
                    ifc_class=o["ifc_class"],
                    field_path="classifications",
                    original_value=o["classifications"],
                    reconstructed_value=r["classifications"],
                    diagnosis="Classification references differed after round-trip.",
                )

    # Material-level physical/thermal properties audit
    mat_props_checked = 0
    mat_props_matched = 0
    for mname, sets in sorted(orig_snap["material_properties"].items()):
        r_sets = recon_snap["material_properties"].get(mname, {})
        for sname, pdict in sorted(sets.items()):
            r_pdict = r_sets.get(sname, {})
            for k, slot in sorted(pdict.items()):
                mat_props_checked += 1
                oval = slot.get("value") if isinstance(slot, dict) else slot
                rslot = r_pdict.get(k)
                rval = rslot.get("value") if isinstance(rslot, dict) else rslot
                if rslot is not None and _vals_match(oval, rval):
                    o_t = {f: slot.get(f) for f in ("ifc_measure_type", "ifc_unit")} if isinstance(slot, dict) else {}
                    r_t = {f: rslot.get(f) for f in ("ifc_measure_type", "ifc_unit")} if isinstance(rslot, dict) else {}
                    if o_t and r_t and o_t != r_t:
                        _record_error(
                            direction="forward_ifc_loss",
                            severity="error",
                            stage_to_review="parser.py (_value_type_info) / roundtrip.py (_create_property_entity)",
                            category="property_type_drift",
                            global_id=None,
                            ifc_class="IfcMaterialProperties",
                            field_path=f"{mname}.{sname}.{k}",
                            original_value=o_t,
                            reconstructed_value=r_t,
                            diagnosis="Material property value survived but its IFC measure type or unit changed.",
                        )
                    else:
                        mat_props_matched += 1
                else:
                    _record_error(
                        direction="forward_ifc_loss",
                        severity="warning",
                        stage_to_review="parser.py (_index_material_properties) / roundtrip.py",
                        category="material_property_mismatch",
                        global_id=None,
                        ifc_class="IfcMaterialProperties",
                        field_path=f"{mname}.{sname}.{k}",
                        original_value=oval,
                        reconstructed_value=rval,
                        diagnosis="Material-level property (e.g. thermal/mechanical) was not preserved identically.",
                    )

    # Topology & Relationship Parity (Types, Groups/Systems, Space Boundaries, Assemblies, Voids, Fills)
    for o_gid, t_gid in sorted(orig_snap["type_pairs"] - recon_snap["type_pairs"]):
        if o_gid in orig_ents and t_gid in orig_ents:
            _record_error(
                direction="forward_ifc_loss",
                severity="warning",
                stage_to_review="parser.py / roundtrip.py",
                category="missing_type_relation",
                global_id=o_gid,
                ifc_class="IfcRelDefinesByType",
                field_path="type_ref",
                original_value=f"{o_gid} -> {t_gid}",
                reconstructed_value=None,
                diagnosis="IfcRelDefinesByType relation was not preserved in round-trip.",
            )
    for o_gid, g_gid in sorted(orig_snap["group_pairs"] - recon_snap["group_pairs"]):
        if o_gid in orig_ents and g_gid in orig_ents:
            _record_error(
                direction="forward_ifc_loss",
                severity="warning",
                stage_to_review="parser.py / roundtrip.py",
                category="missing_group_relation",
                global_id=o_gid,
                ifc_class="IfcRelAssignsToGroup",
                field_path="relations.groups",
                original_value=f"{o_gid} -> {g_gid}",
                reconstructed_value=None,
                diagnosis="System/Zone group membership (IfcRelAssignsToGroup) was not preserved in round-trip.",
            )
    for e_gid, sp_gid in sorted(orig_snap["space_boundary_pairs"] - recon_snap["space_boundary_pairs"]):
        if e_gid in orig_ents and sp_gid in orig_ents:
            _record_error(
                direction="forward_ifc_loss",
                severity="warning",
                stage_to_review="parser.py / roundtrip.py",
                category="missing_space_boundary",
                global_id=e_gid,
                ifc_class="IfcRelSpaceBoundary",
                field_path="relations.bounds_spaces",
                original_value=f"{e_gid} -> {sp_gid}",
                reconstructed_value=None,
                diagnosis="Space boundary (IfcRelSpaceBoundary) was not preserved in round-trip.",
            )
    for p_gid, c_gid in sorted(orig_snap["agg_pairs"] - recon_snap["agg_pairs"]):
        _record_error(
            direction="forward_ifc_loss",
            severity="warning",
            stage_to_review="parser.py / roundtrip.py",
            category="missing_aggregate_relation",
            global_id=c_gid,
            ifc_class="IfcRelAggregates",
            field_path="decomposes_parent",
            original_value=f"{p_gid} -> {c_gid}",
            reconstructed_value=None,
            diagnosis="Element assembly decomposition (IfcRelAggregates) was not preserved in round-trip.",
        )
    for h_gid, o_gid in sorted(orig_snap["void_pairs"] - recon_snap["void_pairs"]):
        _record_error(
            direction="forward_ifc_loss",
            severity="warning",
            stage_to_review="parser.py (_build_relation_maps) / roundtrip.py",
            category="missing_void_relation",
            global_id=o_gid,
            ifc_class="IfcRelVoidsElement",
            field_path="voids_element",
            original_value=f"{h_gid} -> {o_gid}",
            reconstructed_value=None,
            diagnosis="Wall-to-opening IfcRelVoidsElement relation was not preserved in round-trip.",
        )
    for o_gid, f_gid in sorted(orig_snap["fill_pairs"] - recon_snap["fill_pairs"]):
        _record_error(
            direction="forward_ifc_loss",
            severity="warning",
            stage_to_review="parser.py (_build_relation_maps) / roundtrip.py",
            category="missing_fill_relation",
            global_id=f_gid,
            ifc_class="IfcRelFillsElement",
            field_path="fills_opening",
            original_value=f"{o_gid} -> {f_gid}",
            reconstructed_value=None,
            diagnosis="Opening-to-door/window IfcRelFillsElement relation was not preserved in round-trip.",
        )

    for h_gid, p_gid in sorted(orig_snap["port_nest_pairs"] - recon_snap["port_nest_pairs"]):
        _record_error(
            direction="forward_ifc_loss",
            severity="warning",
            stage_to_review="parser.py (_build_relation_maps) / roundtrip.py",
            category="missing_port_relation",
            global_id=p_gid,
            ifc_class="IfcPort",
            field_path="nested_in",
            original_value=f"{h_gid} -> {p_gid}",
            reconstructed_value=None,
            diagnosis="Element-to-port relation (IfcRelNests / IfcRelConnectsPortToElement) was not preserved in round-trip.",
        )
    for pair in sorted(orig_snap["port_link_pairs"] - recon_snap["port_link_pairs"]):
        _record_error(
            direction="forward_ifc_loss",
            severity="warning",
            stage_to_review="parser.py (_build_relation_maps) / roundtrip.py",
            category="missing_port_connection",
            global_id=pair[0],
            ifc_class="IfcRelConnectsPorts",
            field_path="connected_to",
            original_value=" <-> ".join(pair),
            reconstructed_value=None,
            diagnosis="Port-to-port connection (IfcRelConnectsPorts) was not preserved in round-trip.",
        )

    # =========================================================================
    # DIRECTION 2 — Reverse Neutral & Phantom Audit (compact.json -> reconstructed.ifc)
    # =========================================================================
    # 2a. Check zero phantom entities in reconstructed.ifc
    for extra_gid in sorted(set(recon_ents.keys()) - set(orig_ents.keys())):
        _record_error(
            direction="unexpected_extra",
            severity="error",
            stage_to_review="roundtrip.py (reconstruct_ifc_from_compact)",
            category="phantom_entity_in_reconstructed_ifc",
            global_id=extra_gid,
            ifc_class=recon_ents[extra_gid]["ifc_class"],
            field_path="entity",
            original_value=None,
            reconstructed_value=recon_ents[extra_gid]["ifc_class"],
            diagnosis="Reconstructed IFC contains an entity that did not exist in the original IFC.",
        )

    # 2b. Verify every vendor-neutral parameter (`sync_to_ifc=True` must exist & match; `sync_to_ifc=False` must NOT leak)
    neutral_sync_checked = 0
    neutral_sync_matched = 0
    neutral_json_only_checked = 0
    neutral_json_only_clean = 0

    for el in compact_doc.get("elements", []):
        gid = el.get("global_id")
        if not gid or gid not in recon_ents:
            continue
        r_psets = recon_ents[gid]["psets"]
        o_psets = orig_ents.get(gid, {}).get("psets", {})

        for gname, ndict in sorted((el.get("neutral_parameters") or {}).items()):
            if not isinstance(ndict, dict):
                continue
            for k, entry in sorted(ndict.items()):
                if not isinstance(entry, dict):
                    continue
                sync = bool(entry.get("sync_to_ifc", False))
                expected_val = entry.get("value")
                ov = entry.get("overrides_ifc")
                target_pset = str(entry.get("ifc_pset_target") or gname)
                target_prop = str(ov["property"]) if isinstance(ov, dict) and ov.get("property") else str(k)

                if sync:
                    neutral_sync_checked += 1
                    r_val = r_psets.get(target_pset, {}).get(target_prop)
                    if r_val is None and target_prop not in r_psets.get(target_pset, {}):
                        _record_error(
                            direction="reverse_neutral_loss",
                            severity="error",
                            stage_to_review="neutral_params.py / roundtrip.py (_attach_psets_and_qtos)",
                            category="missing_neutral_parameter_in_reconstructed_ifc",
                            global_id=gid,
                            ifc_class=el.get("ifc_class", "Unknown"),
                            field_path=f"{target_pset}.{target_prop}",
                            original_value=expected_val,
                            reconstructed_value=None,
                            diagnosis="Vendor-neutral parameter with sync_to_ifc=True was not written into reconstructed IFC.",
                        )
                    elif _vals_match(expected_val, r_val):
                        neutral_sync_matched += 1
                    else:
                        _record_error(
                            direction="reverse_neutral_loss",
                            severity="error",
                            stage_to_review="neutral_params.py / roundtrip.py",
                            category="neutral_parameter_value_drift",
                            global_id=gid,
                            ifc_class=el.get("ifc_class", "Unknown"),
                            field_path=f"{target_pset}.{target_prop}",
                            original_value=expected_val,
                            reconstructed_value=r_val,
                            diagnosis="Vendor-neutral parameter value drifted when written to reconstructed IFC.",
                        )
                else:
                    neutral_json_only_checked += 1
                    existed_in_orig = target_prop in o_psets.get(gname, {})
                    leaked_in_recon = target_prop in r_psets.get(gname, {})
                    if leaked_in_recon and not existed_in_orig:
                        _record_error(
                            direction="unexpected_extra",
                            severity="warning",
                            stage_to_review="roundtrip.py (_attach_psets_and_qtos)",
                            category="json_only_neutral_parameter_leaked_to_ifc",
                            global_id=gid,
                            ifc_class=el.get("ifc_class", "Unknown"),
                            field_path=f"{gname}.{target_prop}",
                            original_value=None,
                            reconstructed_value=r_psets[gname][target_prop],
                            diagnosis="JSON-only neutral parameter (sync_to_ifc=False) leaked unexpectedly into reconstructed IFC.",
                        )
                    else:
                        neutral_json_only_clean += 1

    sev_counts = Counter(e["severity"] for e in errors)
    cat_counts = Counter(e["category"] for e in errors)
    dir_counts = Counter(e["direction"] for e in errors)
    stage_counts = Counter(e["stage_to_review"] for e in errors)

    has_neutral = (neutral_sync_checked + neutral_json_only_checked) > 0
    not_rebuilt = _not_rebuilt(orig_model, recon_model, compact_doc)
    if len(errors) == 0 and not_rebuilt:
        verdict = "PASS_WITH_OMISSIONS"
    elif len(errors) == 0:
        verdict = "PASS_BIDIRECTIONAL_LOSSLESS" if has_neutral else "PASS_SEMANTIC_LOSSLESS"
    else:
        verdict = "NEEDS_CONVERTER_REVIEW"

    elapsed = round(time.perf_counter() - t0, 3)

    report = {
        "format": "haparchida-ifc-roundtrip-audit",
        "format_version": "0.2.0",
        "verdict": verdict,
        "bidirectional_status": "PASS" if len(errors) == 0 else "FAIL",
        "elapsed_seconds": elapsed,
        "original_ifc": original_ifc_path.name,
        "reconstructed_ifc": reconstructed_path.name,
        "summary": {
            "express_schema_validation_errors": schema_validation_errors,
            "original_semantic_entities": len(orig_ents),
            "reconstructed_semantic_entities": len(recon_ents),
            "entity_match_rate": round(len(set(orig_ents) & set(recon_ents)) / max(1, len(orig_ents)), 4),
            "attributes_checked": attrs_checked,
            "attributes_matched": attrs_matched,
            "attribute_match_rate": round(attrs_matched / attrs_checked, 4) if attrs_checked else 1.0,
            "containment_checked": containment_checked,
            "containment_matched": containment_matched,
            "containment_match_rate": round(containment_matched / containment_checked, 4) if containment_checked else 1.0,
            "properties_checked": props_checked,
            "properties_matched": props_matched,
            "property_match_rate": round(props_matched / props_checked, 4) if props_checked else 1.0,
            "intentional_overrides_verified": intentional_overrides_verified,
            "materials_checked": materials_checked,
            "materials_matched": materials_matched,
            "material_match_rate": round(materials_matched / materials_checked, 4) if materials_checked else 1.0,
            "layer_thicknesses_checked": thicknesses_checked,
            "layer_thicknesses_matched": thicknesses_matched,
            "material_properties_checked": mat_props_checked,
            "material_properties_matched": mat_props_matched,
            "classifications_checked": classifications_checked,
            "classifications_matched": classifications_matched,
            "type_relations_original": len(orig_snap["type_pairs"]),
            "type_relations_reconstructed": len(recon_snap["type_pairs"]),
            "group_relations_original": len(orig_snap["group_pairs"]),
            "group_relations_reconstructed": len(recon_snap["group_pairs"]),
            "space_boundaries_original": len(orig_snap["space_boundary_pairs"]),
            "space_boundaries_reconstructed": len(recon_snap["space_boundary_pairs"]),
            "aggregate_relations_original": len(orig_snap["agg_pairs"]),
            "aggregate_relations_reconstructed": len(recon_snap["agg_pairs"]),
            "void_relations_original": len(orig_snap["void_pairs"]),
            "void_relations_reconstructed": len(recon_snap["void_pairs"]),
            "fill_relations_original": len(orig_snap["fill_pairs"]),
            "fill_relations_reconstructed": len(recon_snap["fill_pairs"]),
            "port_relations_original": len(orig_snap["port_nest_pairs"]),
            "port_relations_reconstructed": len(recon_snap["port_nest_pairs"]),
            "port_connections_original": len(orig_snap["port_link_pairs"]),
            "port_connections_reconstructed": len(recon_snap["port_link_pairs"]),
            "neutral_sync_checked": neutral_sync_checked,
            "neutral_sync_matched": neutral_sync_matched,
            "neutral_sync_match_rate": round(neutral_sync_matched / neutral_sync_checked, 4)
            if neutral_sync_checked
            else 1.0,
            "neutral_json_only_checked": neutral_json_only_checked,
            "neutral_json_only_clean": neutral_json_only_clean,
            "total_errors_recorded": len(errors),
            "not_rebuilt_total": sum(x["count"] for x in not_rebuilt),
            "direction_counts": dict(sorted(dir_counts.items())),
            "severity_counts": dict(sorted(sev_counts.items())),
            "category_counts": dict(sorted(cat_counts.items())),
            "stages_requiring_review": dict(sorted(stage_counts.items())),
        },
        "not_rebuilt": not_rebuilt,
        "reconstruction_notes": recon_notes,
        "errors": errors[:500],
    }

    audit_json_path = output_dir / f"{slug}.roundtrip_audit.json"
    audit_json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    errors_jsonl_path = output_dir / f"{slug}.roundtrip_errors.jsonl"
    with errors_jsonl_path.open("w", encoding="utf-8") as f:
        for e in errors:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")

    audit_md_path = output_dir / f"{slug}.roundtrip_audit.md"
    audit_md_path.write_text(_render_roundtrip_markdown(report), encoding="utf-8")

    return {
        "verdict": verdict,
        "bidirectional_status": report["bidirectional_status"],
        "reconstructed_ifc": str(reconstructed_path),
        "roundtrip_audit_json": str(audit_json_path),
        "roundtrip_audit_md": str(audit_md_path),
        "roundtrip_errors_jsonl": str(errors_jsonl_path),
        "summary": report["summary"],
    }


def _render_roundtrip_markdown(report: dict[str, Any]) -> str:
    s = report["summary"]
    lines = [
        "---",
        f'original_ifc: {json.dumps(report["original_ifc"], ensure_ascii=False)}',
        f'reconstructed_ifc: {json.dumps(report["reconstructed_ifc"], ensure_ascii=False)}',
        f'verdict: {json.dumps(report["verdict"])}',
        f'bidirectional_status: {json.dumps(report["bidirectional_status"])}',
        f'express_schema_validation_errors: {s["express_schema_validation_errors"]}',
        f'total_errors_recorded: {s["total_errors_recorded"]}',
        f'property_match_rate: {s["property_match_rate"]}',
        f'neutral_sync_match_rate: {s["neutral_sync_match_rate"]}',
        "---",
        "",
        f"# Bidirectional Reverse Round-Trip Audit: `{report['original_ifc']}`",
        "",
        f"**Verdict:** `{report['verdict']}` · **EXPRESS Schema Errors:** `{s['express_schema_validation_errors']}` · **Elapsed:** `{report['elapsed_seconds']}s`",
        "",
        "> **Method:** Reconstructed a fresh IFC STEP file solely from `00_manifest.json` + AI-Compact JSON (+ vendor-neutral parameters), validated it with `ifcopenshell.validate`, and ran a **two-way audit**: (1) `original.ifc -> reconstructed.ifc` native IFC fidelity across 10 dimensions, and (2) `compact.json [neutral_parameters] -> reconstructed.ifc` verifying synced neutral additions/overrides and zero JSON-only leakage.",
        "",
        "## 1. Bidirectional Scorecard",
        "",
        "| Direction | Dimension | Expected / Original | Matched / Reconstructed | Match Rate |",
        "| :--- | :--- | ---: | ---: | ---: |",
        f"| Schema | EXPRESS Validation Errors | 0 | {s['express_schema_validation_errors']:,} | — |",
        f"| Forward (IFC→JSON→IFC) | Semantic Entities (`GlobalId`) | {s['original_semantic_entities']:,} | {s['reconstructed_semantic_entities']:,} | {s['entity_match_rate'] * 100:.1f}% |",
        f"| Forward (IFC→JSON→IFC) | Direct Attributes & Metadata | {s['attributes_checked']:,} | {s['attributes_matched']:,} | {s['attribute_match_rate'] * 100:.1f}% |",
        f"| Forward (IFC→JSON→IFC) | Exact Spatial Containment (`IfcSpace`/Storey) | {s['containment_checked']:,} | {s['containment_matched']:,} | {s['containment_match_rate'] * 100:.1f}% |",
        f"| Forward (IFC→JSON→IFC) | Properties & Quantities (incl. PreDefined) | {s['properties_checked']:,} | {s['properties_matched']:,} | {s['property_match_rate'] * 100:.1f}% |",
        f"| Forward (IFC→JSON→IFC) | Materials (Names) | {s['materials_checked']:,} | {s['materials_matched']:,} | {s['material_match_rate'] * 100:.1f}% |",
        f"| Forward (IFC→JSON→IFC) | Material Layer Thicknesses | {s['layer_thicknesses_checked']:,} | {s['layer_thicknesses_matched']:,} | — |",
        f"| Forward (IFC→JSON→IFC) | Material-Level Properties (`IfcMaterialProperties`) | {s['material_properties_checked']:,} | {s['material_properties_matched']:,} | — |",
        f"| Forward (IFC→JSON→IFC) | Classifications (`IfcRelAssociatesClassification`) | {s['classifications_checked']:,} | {s['classifications_matched']:,} | — |",
        f"| Forward (IFC→JSON→IFC) | Relations (Types / Groups / Boundaries / Assemblies / Voids / Fills) | {s['type_relations_original']}/{s['group_relations_original']}/{s['space_boundaries_original']}/{s['aggregate_relations_original']}/{s['void_relations_original']}/{s['fill_relations_original']} | {s['type_relations_reconstructed']}/{s['group_relations_reconstructed']}/{s['space_boundaries_reconstructed']}/{s['aggregate_relations_reconstructed']}/{s['void_relations_reconstructed']}/{s['fill_relations_reconstructed']} | — |",
        f"| **Reverse (Neutral→IFC)** | **Synced Neutral Parameters (`sync_to_ifc=True`)** | **{s['neutral_sync_checked']:,}** | **{s['neutral_sync_matched']:,}** | **{s['neutral_sync_match_rate'] * 100:.1f}%** |",
        f"| **Reverse (Neutral→IFC)** | **Intentional Overrides Verified** | **{s['intentional_overrides_verified']:,}** | **{s['intentional_overrides_verified']:,}** | — |",
        f"| **Reverse (Neutral→IFC)** | **JSON-Only Neutral Isolation (`sync_to_ifc=False`)** | **{s['neutral_json_only_checked']:,}** | **{s['neutral_json_only_clean']:,}** | — |",
        f"| **Total** | **Recorded Discrepancies** | **0** | **{s['total_errors_recorded']:,}** | — |",
        "",
    ]

    if s["total_errors_recorded"] == 0:
        lines.append("## 2. Process Review & Recorded Errors\n\nNo schema, native IFC, or vendor-neutral parameter discrepancies detected.")
    else:
        lines.extend(
            [
                "## 2. Converter Stages Flagged for Review",
                "",
                "| Stage to Review | Error Count |",
                "| :--- | ---: |",
            ]
        )
        for st, cnt in s["stages_requiring_review"].items():
            lines.append(f"| `{st}` | {cnt:,} |")
        lines.extend(
            [
                "",
                "## 3. Recorded Discrepancies (Sample — Full Log in `.roundtrip_errors.jsonl`)",
                "",
                "| Error ID | Direction | Severity | Category | Entity | Field | Expected | Reconstructed IFC |",
                "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
            ]
        )
        for e in report.get("errors", [])[:40]:
            lines.append(
                f"| `{e['error_id']}` | `{e['direction']}` | `{e['severity']}` | `{e['category']}` | "
                f"`{e['ifc_class']}` (`{e.get('global_id') or '—'}`) | `{e['field_path']}` | "
                f"`{e.get('original_value')}` | `{e.get('reconstructed_value')}` |"
            )
    if report["not_rebuilt"]:
        lines.extend([
            "",
            "## Not in the Rebuilt IFC File",
            "",
            "The compared values match, but the original file also holds these objects and relations (geometry is left out on purpose and not listed):",
            "",
            "| IFC Class | Count | In Compact JSON |",
            "| :--- | ---: | :--- |",
            *(f"| `{x['ifc_class']}` | {x['count']:,} | {'yes' if x['in_compact_json'] else 'no'} |" for x in report["not_rebuilt"]),
        ])
    lines.append("")
    return "\n".join(lines)
