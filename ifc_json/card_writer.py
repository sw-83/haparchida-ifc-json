# SPDX-License-Identifier: Apache-2.0
"""Native `haparchida.card/1` writer for haparchida-ifc-json.

Writes `<slug>.card.json` next to `00_manifest.json` using the bundled contract kit
(`ifc_json.contract.card_check`). Zero imports from any other haparchida repository.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterator

from ifc_json import __version__
from ifc_json.contract import card_check

SCHEMA = "ifc.manifest/1"
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_EMAIL_RE = card_check.EMAIL_RE
_METHOD_SAFE = re.compile(r"[^A-Za-z0-9_.:()*+/ -]")
ROOM_NUMBER_RE = re.compile(r"[A-Za-z0-9]{1,6}(?:[.\-/][A-Za-z0-9]{1,6})*")
AREA_KEYS = (
    ("Qto_SpaceBaseQuantities", "NetFloorArea"),
    ("BaseQuantities", "NetFloorArea"),
    ("Qto_SpaceBaseQuantities", "GrossFloorArea"),
    ("BaseQuantities", "GrossFloorArea"),
)
_SI_LINEAR_PREFIX = {"MILLI": 1e-3, "CENTI": 1e-2, "DECI": 1e-1, "KILO": 1e3}
_IMPERIAL_AREA_TO_M2 = {
    "SQUARE_FOOT": 0.09290304,
    "SQUARE_FEET": 0.09290304,
    "FOOT": 0.09290304,
    "SQUARE_INCH": 0.00064516,
    "INCH": 0.00064516,
}
_MEP_DISCIPLINES = {"mep", "mechanical", "electrical", "plumbing"}
_MEP_PSET_TOKENS = ("thermal", "hvac", "airflow", "energy", "mechanical", "electrical", "plumbing", "flow", "lighting")


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _safe_str(value: str) -> bool:
    return bool(value) and not _EMAIL_RE.search(value) and not card_check.has_local_path(value)


def _safe_raw(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    return card_check.redact_local_paths(_EMAIL_RE.sub("[redacted-email]", value))


def _pointer(*parts: Any, role: str = "native") -> str:
    escaped = [str(p).replace("~", "~0").replace("/", "~1") for p in parts]
    return f"{role}:/" + "/".join(escaped)


def _claim(
    key: str,
    value: Any,
    raw: Any,
    *,
    method: str,
    evidence: str,
    confidence: str,
    origin: str = "observed",
    unit: str | None = None,
    qualifiers: dict[str, Any] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "key": key,
        "value": value,
        "raw": _safe_raw(raw),
        "origin": origin,
        "method": _METHOD_SAFE.sub("_", method),
        "evidence": evidence,
        "confidence": confidence,
    }
    if unit is not None:
        out["unit"] = unit
    if qualifiers:
        out["qualifiers"] = qualifiers
    return out


def _is_room_number(value: str) -> bool:
    return bool(value and any(ch.isdigit() for ch in value) and ROOM_NUMBER_RE.fullmatch(value))


def _authoring_app_text(app: Any) -> str:
    if isinstance(app, dict):
        name = _text(app.get("name") or app.get("application_full_name") or app.get("identifier"))
        version = _text(app.get("version"))
        if name and version and version not in name:
            return f"{name} {version}"
        return name or version
    return _text(app)


def _walk(
    nodes: list[Any],
    path: tuple = ("spatial_tree",),
    storey: tuple | None = None,
    building: str | None = None,
) -> Iterator[tuple[dict, tuple, tuple | None, str | None]]:
    for i, node in enumerate(nodes or []):
        if not isinstance(node, dict):
            continue
        here = (*path, i)
        cur_building = building
        if node.get("ifc_class") in {"IfcBuilding", "IfcFacility", "IfcBridge", "IfcRoad", "IfcRailway", "IfcMarineFacility"}:
            cur_building = _text(node.get("name")) or _text(node.get("global_id")) or building
        yield node, here, storey, cur_building
        child_storey = (node, here) if node.get("ifc_class") == "IfcBuildingStorey" else storey
        yield from _walk(node.get("children") or [], (*here, "children"), child_storey, cur_building)


def _area_to_m2_scale(manifest: dict[str, Any]) -> float | None:
    units = manifest.get("units") or {}
    explicit = units.get("area_to_m2_scale")
    if isinstance(explicit, (int, float)) and not isinstance(explicit, bool) and explicit > 0:
        return float(explicit)
    for unit in units.get("declared_units") or []:
        if not isinstance(unit, dict) or unit.get("unittype") != "AREAUNIT":
            continue
        name = _text(unit.get("name")).upper()
        prefix = _text(unit.get("prefix")).upper()
        if name == "SQUARE_METRE":
            lin = _SI_LINEAR_PREFIX.get(prefix, 1.0) if prefix else 1.0
            return lin * lin
        if name in _IMPERIAL_AREA_TO_M2:
            return _IMPERIAL_AREA_TO_M2[name]
    return None


def _slot_with_si(value: Any) -> tuple[Any, bool]:
    if isinstance(value, dict):
        if "si_value" in value and value.get("si_value") is not None:
            return value.get("si_value"), True
        return value.get("value"), False
    return value, False


def _basis(name: str) -> str | None:
    low = name.lower()
    if "planned" in low:
        if "net" in low:
            return "net_planned_area"
        if "gross" in low:
            return "gross_planned_area"
    if "net" in low:
        return "net_floor_area"
    if "gross" in low:
        return "gross_floor_area"
    return None


def _space_role(element: dict[str, Any], attrs: dict[str, Any], model_discipline: str | None) -> str:
    if model_discipline in _MEP_DISCIPLINES:
        return "mep_space"
    # compact JSON has both as fields of the element; the spatial tree of the manifest has them in `attributes`
    obj_type = " ".join(_text(v) for v in (element.get("object_type") or attrs.get("ObjectType"),
                                           element.get("predefined_type") or attrs.get("PredefinedType"))).lower()
    if any(tok in obj_type for tok in ("mep", "hvac", "plenum", "mechanical", "electrical", "analytical")):
        return "mep_space"
    for pset_name in element.get("properties") or {}:
        # sets of the IFC standard such as Pset_SpaceThermalRequirements also belong to ordinary rooms
        low = str(pset_name).lower()
        if not str(pset_name).startswith("Pset_") and any(tok in low for tok in _MEP_PSET_TOKENS):
            return "mep_space"
    return "architectural_room"


def _area(element: dict[str, Any], area_scale: float | None) -> tuple[float | None, str | None, str, str | None]:
    def _conv(raw_slot: Any) -> float | None:
        raw_val, is_si = _slot_with_si(raw_slot)
        number = card_check.parse_number(raw_val)
        if number is None:
            return None
        if is_si:
            return number
        if area_scale is None or (isinstance(raw_slot, dict) and raw_slot.get("unit")):
            return None  # the value has a unit of its own that could not be converted
        return number * area_scale

    quantities = element.get("quantities") or {}
    properties = element.get("properties") or {}
    for qset, name in AREA_KEYS:
        group = quantities.get(qset)
        number = _conv(group.get(name)) if isinstance(group, dict) else None
        if number is not None:
            return number, f"quantities.{qset}.{name}", "high", _basis(name)
    common = properties.get("Pset_SpaceCommon")
    for name in ("NetPlannedArea", "GrossPlannedArea"):
        number = _conv(common.get(name)) if isinstance(common, dict) else None
        if number is not None:
            return number, f"properties.Pset_SpaceCommon.{name}", "medium", _basis(name)
    base = {q for q, _n in AREA_KEYS}
    for qset in sorted(k for k in quantities if k not in base and isinstance(quantities[k], dict)):
        for name in sorted(quantities[qset]):
            slot = quantities[qset][name]
            kind = slot.get("ifc_quantity_type") if isinstance(slot, dict) else None
            if "area" not in name.lower() or (kind and kind != "IfcQuantityArea"):
                continue
            number = _conv(slot)
            if number is not None:
                return number, f"quantities.{qset}.{name}", "medium", _basis(name)
    for pset in sorted(k for k in properties if k != "Pset_SpaceCommon" and isinstance(properties[k], dict)):
        for name in sorted(properties[pset]):
            if name.strip().lower() != "area":
                continue
            number = _conv(properties[pset][name])
            if number is not None:
                return number, f"properties.{pset}.{name}", "medium", None
    return None, None, "", None


def _number_property(element: dict[str, Any]) -> tuple[str, str] | None:
    properties = element.get("properties") or {}
    common = properties.get("Pset_SpaceCommon")
    candidates = [("Pset_SpaceCommon", "Reference")] if isinstance(common, dict) else []
    candidates += [
        (p, n)
        for p in sorted(properties)
        if p != "Pset_SpaceCommon" and isinstance(properties[p], dict)
        for n in sorted(properties[p])
        if n.strip().lower() == "number"
    ]
    for pset, name in candidates:
        raw_val, _ = _slot_with_si((properties.get(pset) or {}).get(name))
        value = _text(raw_val)
        if _is_room_number(value):
            return value, f"{pset}.{name}"
    return None


def _discipline(filename: str) -> tuple[str, str, str] | None:
    cid, _rev = card_check.container_from_filename(filename)
    iso = card_check.parse_iso19650(cid)
    if iso and iso.get("role"):
        value = card_check.discipline_from_role(iso["role"])
        if value:
            return value, iso["role"], "source.filename.role"
    value, alias = card_check.match_phrase("discipline", re.sub(r"[_\-.]+", " ", Path(filename).stem))
    if value:
        return value, alias or Path(filename).stem, "source.filename"
    return None


def _georef_claims(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    geo = manifest.get("georeferencing")
    if not isinstance(geo, dict):
        return []
    out: list[dict[str, Any]] = []
    units = manifest.get("units") or {}
    len_scale = units.get("length_to_meter_scale")
    len_scale = float(len_scale) if isinstance(len_scale, (int, float)) and not isinstance(len_scale, bool) and len_scale > 0 else 1.0

    crs_list = [c for c in (geo.get("projected_crs") or []) if isinstance(c, dict)]
    mc_list = [m for m in (geo.get("map_conversions") or []) if isinstance(m, dict)]
    sites = [s for s in (geo.get("sites") or []) if isinstance(s, dict)]

    if crs_list:
        crs0 = crs_list[0]
        crs_name = _text(crs0.get("Name"))
        if _safe_str(crs_name):
            out.append(_claim("geo.crs_epsg", crs_name, crs_name, method="ifc:georeferencing.projected_crs",
                              evidence=_pointer("georeferencing", "projected_crs", 0, "Name"), confidence="exact"))
        vdatum = _text(crs0.get("VerticalDatum"))
        if _safe_str(vdatum):
            out.append(_claim("geo.vertical_datum", vdatum, vdatum, method="ifc:georeferencing.projected_crs",
                              evidence=_pointer("georeferencing", "projected_crs", 0, "VerticalDatum"), confidence="exact"))

    if mc_list:
        mc0 = mc_list[0]
        # IFC stores these in the MapUnit of the target CRS (else the project length unit): convert to metres
        map_scale = mc0.get("map_unit_scale")
        if isinstance(map_scale, (int, float)) and not isinstance(map_scale, bool) and map_scale > 0:
            map_scale, map_conf = float(map_scale), "exact"
        else:
            map_scale, map_conf = len_scale, "medium"  # older manifest without map_unit_scale
        unreadable = mc0.get("map_unit_source") == "unreadable"  # a MapUnit we cannot convert: no metre claims
        for src_k, dst_k in () if unreadable else (("Eastings", "geo.eastings"), ("Northings", "geo.northings"), ("OrthogonalHeight", "geo.orthogonal_height_m")):
            val = mc0.get(src_k)
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                out.append(_claim(dst_k, card_check.round_si(float(val) * map_scale), val, unit="m",
                                  method=f"ifc:georeferencing.map_conversions.{src_k}",
                                  evidence=_pointer("georeferencing", "map_conversions", 0, src_k), confidence=map_conf))
        out.append(_claim("geo.lo_georef", "LoGeoRef50", "IfcMapConversion",
                          method="ifc:georeferencing.lo_georef",
                          evidence=_pointer("georeferencing", "map_conversions", 0), confidence="high", origin="derived"))
    elif sites:
        s0 = sites[0]
        lat, lon, elev = s0.get("ref_latitude"), s0.get("ref_longitude"), s0.get("ref_elevation")
        if isinstance(lat, list) and len(lat) >= 3:
            out.append(_claim("geo.ref_latitude", f"{lat[0]}d{lat[1]}m{lat[2]}s", lat, method="ifc:georeferencing.sites.ref_latitude",
                              evidence=_pointer("georeferencing", "sites", 0, "ref_latitude"), confidence="high"))
        if isinstance(lon, list) and len(lon) >= 3:
            out.append(_claim("geo.ref_longitude", f"{lon[0]}d{lon[1]}m{lon[2]}s", lon, method="ifc:georeferencing.sites.ref_longitude",
                              evidence=_pointer("georeferencing", "sites", 0, "ref_longitude"), confidence="high"))
        if isinstance(elev, (int, float)) and not isinstance(elev, bool):
            out.append(_claim("geo.ref_elevation_m", card_check.round_si(float(elev) * len_scale), elev, unit="m",
                              method="ifc:georeferencing.sites.ref_elevation",
                              evidence=_pointer("georeferencing", "sites", 0, "ref_elevation"), confidence="high"))
        if isinstance(lat, list) and isinstance(lon, list):
            out.append(_claim("geo.lo_georef", "LoGeoRef20", "IfcSite.RefLatitude",
                              method="ifc:georeferencing.lo_georef",
                              evidence=_pointer("georeferencing", "sites", 0), confidence="medium", origin="derived"))
    return out


def build_ifc_card(
    manifest: dict[str, Any],
    compact_doc: dict[str, Any],
    *,
    manifest_filename: str = "00_manifest.json",
    compact_filename: str | None = None,
    generated_at: str | None = None,
    context_meta: dict[str, str] | None = None,
    context_claims_by_ref: dict[str, list[dict[str, Any]]] | None = None,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    """Build and validate a `haparchida.card/1` file card for one IFC model."""
    source = manifest.get("source") or {}
    filename = Path(_text(source.get("filename")).replace("\\", "/")).name or "model.ifc"
    sha = _text(source.get("sha256")).lower()
    if not _SHA_RE.match(sha):
        raise ValueError("IFC manifest is missing a valid 64-hex source.sha256")

    doc_claims: list[dict[str, Any]] = []
    cid, _rev = card_check.container_from_filename(filename)
    iso = card_check.parse_iso19650(cid)
    if iso:
        doc_claims.append(_claim("container_id", card_check.container_key(cid), filename, method="ifc:source.filename",
                                 evidence=_pointer("source", "filename"), confidence="medium", origin="derived"))
        doc_claims.append(_claim("iso19650.conformance", "7_field", filename, method="ifc:source.filename",
                                 evidence=_pointer("source", "filename"), confidence="exact", origin="derived"))
        for field, value in iso.items():
            if f"iso19650.{field}" in card_check.vocab()["claim_keys"]:
                doc_claims.append(_claim(f"iso19650.{field}", value, filename, method="ifc:source.filename",
                                         evidence=_pointer("source", "filename"), confidence="exact", origin="derived"))
    if _text(source.get("schema")):
        doc_claims.append(_claim("model.ifc_schema", _text(source["schema"]), source.get("schema"),
                                 method="ifc:source.schema", evidence=_pointer("source", "schema"), confidence="exact"))
    apps = [_authoring_app_text(a) for a in source.get("authoring_applications") or [] if _authoring_app_text(a)]
    app = apps[0] if apps else _text(source.get("originating_system"))
    if app and not _EMAIL_RE.search(app) and not card_check.has_local_path(app):
        doc_claims.append(_claim("model.authoring_app", app, app, method="ifc:source.authoring_app",
                                 evidence=_pointer("source", "authoring_applications" if apps else "originating_system"),
                                 confidence="high"))
    authored, _q = card_check.normalize_timestamp(source.get("time_stamp"))
    if authored:
        doc_claims.append(_claim("model.authored_at", authored, source.get("time_stamp"), method="ifc:source.time_stamp",
                                 evidence=_pointer("source", "time_stamp"), confidence="high"))

    disc = _discipline(filename)
    model_discipline = disc[0] if disc else None
    if disc:
        doc_claims.append(_claim("discipline", disc[0], disc[1], method=f"ifc:{disc[2]}",
                                 evidence=_pointer("source", "filename"), confidence="medium", origin="derived"))
    doc_claims.extend(_georef_claims(manifest))

    walked = list(_walk(manifest.get("spatial_tree") or []))
    infra_facilities = [
        (node, where)
        for node, where, _s, _b in walked
        if node.get("ifc_class") in {"IfcBridge", "IfcRoad", "IfcRailway", "IfcMarineFacility", "IfcFacility"}
    ]
    if infra_facilities:
        f_node, f_where = infra_facilities[0]
        fid = _text(f_node.get("name")) or _text(f_node.get("global_id"))
        if _safe_str(fid):
            doc_claims.append(_claim("facility.id", fid, fid, method="ifc:spatial_tree.facility",
                                     evidence=_pointer(*f_where), confidence="exact"))
        doc_claims.append(_claim("facility.ifc_class", str(f_node.get("ifc_class")), str(f_node.get("ifc_class")),
                                 method="ifc:spatial_tree.facility_class",
                                 evidence=_pointer(*f_where, "ifc_class"), confidence="exact"))

    if context_claims_by_ref and "doc" in context_claims_by_ref:
        doc_claims.extend(context_claims_by_ref["doc"])

    subjects: list[dict[str, Any]] = [{"ref": "doc", "type": "container", "claims": doc_claims}]
    relations: list[dict[str, Any]] = []

    compact_spaces = {
        e["global_id"]: e
        for e in (compact_doc.get("elements") or [])
        if isinstance(e, dict) and e.get("ifc_class") == "IfcSpace" and e.get("global_id")
    }
    area_scale = _area_to_m2_scale(manifest)
    distinct_buildings = {b for _n, _w, _s, b in walked if b}
    multi_building = len(distinct_buildings) > 1

    seen_refs: set[str] = {"doc"}
    for node, where, storey, building in walked:
        gid = _text(node.get("global_id"))
        if not _safe_str(gid):
            continue
        if node.get("ifc_class") == "IfcBuildingStorey":
            sref = f"storey:{gid}"
            if sref in seen_refs:
                continue
            seen_refs.add(sref)
            claims = [_claim("storey.global_id", gid, gid, method="ifc:spatial_tree.global_id",
                             evidence=_pointer(*where, "global_id"), confidence="exact")]
            if multi_building and building and _safe_str(building):
                claims.append(_claim("building.id", building, building, method="ifc:spatial_tree.building",
                                     evidence=_pointer(*where), confidence="exact"))
            sname = _text(node.get("name"))
            if _safe_str(sname):
                claims.append(_claim("storey.name", sname, node.get("name"), method="ifc:spatial_tree.name",
                                     evidence=_pointer(*where, "name"), confidence="high"))
            long_name = _text((node.get("attributes") or {}).get("LongName") or node.get("long_name"))
            if _safe_str(long_name):
                claims.append(_claim("storey.long_name", long_name, long_name, method="ifc:spatial_tree.long_name",
                                     evidence=_pointer(*where, "attributes", "LongName"), confidence="high"))
            elevation = node.get("elevation_m")
            if isinstance(elevation, (int, float)) and not isinstance(elevation, bool):
                claims.append(_claim("storey.elevation_m", card_check.round_si(float(elevation)), elevation, unit="m",
                                     method="ifc:spatial_tree.elevation_m", evidence=_pointer(*where, "elevation_m"),
                                     confidence="high"))
            if context_claims_by_ref and sref in context_claims_by_ref:
                claims.extend(context_claims_by_ref[sref])
            subjects.append({"ref": sref, "type": "storey", "claims": claims})
        elif node.get("ifc_class") == "IfcSpace":
            spref = f"space:{gid}"
            if spref in seen_refs:
                continue
            seen_refs.add(spref)
            element = compact_spaces.get(gid, {})
            attrs = element.get("attributes") or node.get("attributes") or {}
            claims = [_claim("space.global_id", gid, gid, method="ifc:spatial_tree.global_id",
                             evidence=_pointer(*where, "global_id"), confidence="exact")]
            if multi_building and building and _safe_str(building):
                claims.append(_claim("building.id", building, building, method="ifc:spatial_tree.building",
                                     evidence=_pointer(*where), confidence="exact"))
            role = _space_role(element, attrs, model_discipline)
            claims.append(_claim("space.role", role, element.get("object_type") or attrs.get("ObjectType") or model_discipline or role,
                                 method="ifc:space.role", evidence=_pointer(*where), confidence="medium", origin="derived"))
            name = _text(node.get("name"))
            long_name = _text(attrs.get("LongName") or node.get("long_name"))
            if _is_room_number(name):
                claims.append(_claim("space.number", name, node.get("name"), method="ifc:space.name",
                                     evidence=_pointer(*where, "name"), confidence="high"))
            else:
                if name and not long_name:
                    long_name = name
                number = _number_property(element)
                if number:
                    claims.append(_claim("space.number", number[0], number[0], method=f"ifc:properties.{number[1]}",
                                         evidence="compact:/elements", confidence="medium"))
            if _safe_str(long_name):
                claims.append(_claim("space.name", long_name, long_name, method="ifc:space.long_name",
                                     evidence=_pointer(*where, "attributes", "LongName"), confidence="high"))
            area, qname, confidence, basis = _area(element, area_scale)
            if area is not None:
                claims.append(_claim("space.area_m2", card_check.round_si(area), area, unit="m2",
                                     method=f"ifc:{qname}", evidence="compact:/elements",
                                     confidence=confidence, qualifiers={"area_basis": basis} if basis else None))
            if context_claims_by_ref and spref in context_claims_by_ref:
                claims.extend(context_claims_by_ref[spref])
            subjects.append({"ref": spref, "type": "space", "claims": claims})
            storey_gid = _text(storey[0].get("global_id")) if storey is not None else ""
            if storey_gid:
                relations.append({"from": spref, "rel": "in_storey", "to": f"storey:{storey_gid}"})

    outputs: list[dict[str, Any]] = [
        {"role": "native", "path": manifest_filename, "schema": SCHEMA}
    ]
    if compact_filename:
        outputs.append({"role": "compact", "path": compact_filename, "schema": "ifc.compact/1"})

    safe_warnings = [
        _safe_raw(w) for w in (warnings or []) if isinstance(w, str) and w.strip()
    ]
    ts = card_check.resolve_generated_at(generated_at or (manifest.get("producer") or {}).get("generated_at"))
    card: dict[str, Any] = {
        "schema": card_check.CARD_SCHEMA_ID,
        "card_id": "",
        "producer": {
            "tool": "haparchida-ifc-json",
            "version": __version__,
            "schema": SCHEMA,
            "generated_at": ts,
        },
        "source": {
            "kind": "file",
            "doc_id": "",
            "sha256": sha,
            "filename": filename,
            "size_bytes": source.get("size_bytes") if isinstance(source.get("size_bytes"), int) else None,
            "media_type": "application/x-step",
            "inputs": [],
        },
        "outputs": outputs,
        "context": context_meta,
        "subjects": [s for s in subjects if s["claims"]],
        "relations": relations,
        "warnings": safe_warnings,
    }
    refs = {s["ref"] for s in card["subjects"]}
    card["relations"] = [r for r in card["relations"] if r["from"] in refs and r["to"] in refs]
    card_check.finalize_card(card)

    errors = card_check.validate_card(card)
    if errors:
        raise ValueError("Generated IFC card failed contract validation: " + "; ".join(errors[:5]))
    return card


def write_ifc_card(
    manifest: dict[str, Any],
    compact_doc: dict[str, Any],
    out_dir: str | Path,
    slug: str,
    *,
    manifest_filename: str = "00_manifest.json",
    compact_filename: str | None = None,
    generated_at: str | None = None,
    context_meta: dict[str, str] | None = None,
    context_claims_by_ref: dict[str, list[dict[str, Any]]] | None = None,
    warnings: list[str] | None = None,
) -> Path:
    """Write `<slug>.card.json` in `out_dir` and return its Path."""
    card = build_ifc_card(
        manifest,
        compact_doc,
        manifest_filename=manifest_filename,
        compact_filename=compact_filename,
        generated_at=generated_at,
        context_meta=context_meta,
        context_claims_by_ref=context_claims_by_ref,
        warnings=warnings,
    )
    card_path = Path(out_dir) / f"{slug}.card.json"
    card_path.write_text(card_check.json_text(card), encoding="utf-8")
    return card_path
