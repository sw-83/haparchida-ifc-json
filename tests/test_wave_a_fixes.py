# SPDX-License-Identifier: Apache-2.0
"""Regression tests for haparchida-ifc-json."""

from __future__ import annotations

import json
from pathlib import Path

import ifcopenshell
import ifcopenshell.api

from ifc_json.disciplines import classify_disciplines
from ifc_json.models import ConversionConfig
from ifc_json.parser import parse_ifc_to_compact
from ifc_json.pipeline import convert_ifc


def _build_mm_ifc4_with_crs_and_zones(path: Path) -> Path:
    model = ifcopenshell.api.run("project.create_file", version="IFC4")
    project = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcProject", name="EU Project")
    ifcopenshell.api.run("unit.assign_unit", model, length={"is_metric": True, "raw": "MILLIMETRE"})

    # Georeferencing: IfcProjectedCRS + IfcMapConversion
    ctx = ifcopenshell.api.run("context.add_context", model, context_type="Model")
    crs = model.create_entity(
        "IfcProjectedCRS",
        Name="EPSG:25832",
        Description="ETRS89 / UTM zone 32N",
        GeodeticDatum="ETRS89",
        VerticalDatum="DHHN2016",
    )
    model.create_entity(
        "IfcMapConversion",
        SourceCRS=ctx,
        TargetCRS=crs,
        Eastings=356000.0,
        Northings=5645000.0,
        OrthogonalHeight=52.3,
    )

    site = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcSite", name="Campus")
    site.RefElevation = 52.3
    building = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuilding", name="Bldg A")
    storey0 = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuildingStorey", name="00 EG")
    storey0.Elevation = 0.0
    storey1 = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuildingStorey", name="01 OG")
    storey1.Elevation = 3200.0
    zone = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcSpatialZone", name="FireZone 1")
    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=project, products=[site])
    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=site, products=[building])
    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=building, products=[storey0, storey1, zone])

    wall = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcWall", name="CurtainShaft")
    ifcopenshell.api.run("spatial.assign_container", model, relating_structure=storey0, products=[wall])
    model.create_entity(
        "IfcRelReferencedInSpatialStructure",
        GlobalId=ifcopenshell.guid.new(),
        RelatedElements=[wall],
        RelatingStructure=storey1,
    )
    qto = ifcopenshell.api.run("pset.add_qto", model, product=wall, name="Qto_WallBaseQuantities")
    ifcopenshell.api.run("pset.edit_qto", model, qto=qto, properties={"Height": 3200.0, "NetSideArea": 12.5})
    pset = ifcopenshell.api.run("pset.add_pset", model, product=wall, name="CustomDims")
    prop_len = model.create_entity(
        "IfcPropertySingleValue",
        Name="ClearHeight",
        NominalValue=model.create_entity("IfcLengthMeasure", 2710.0),
    )
    pset.HasProperties = (prop_len,)

    model.write(str(path))
    return path


def test_si_values_georeferencing_spatial_zone_referenced_and_roundtrip(tmp_path: Path) -> None:
    ifc_path = _build_mm_ifc4_with_crs_and_zones(tmp_path / "eu_model.ifc")
    model = ifcopenshell.open(str(ifc_path))
    manifest, compact = parse_ifc_to_compact(ifc_path, model, ConversionConfig(geometry="none"))

    # Georeferencing extracted cleanly and not in unmapped_other
    geo = manifest["georeferencing"]
    assert geo["has_map_conversion"] is True
    assert geo["projected_crs"][0]["Name"] == "EPSG:25832"
    assert geo["projected_crs"][0]["VerticalDatum"] == "DHHN2016"
    assert geo["map_conversions"][0]["Eastings"] == 356000.0
    assert "IfcProjectedCRS" not in manifest["audit"]["unmapped_classes"]
    assert "IfcMapConversion" not in manifest["audit"]["unmapped_classes"]
    assert "IfcQuantityLength" not in manifest["audit"]["unmapped_classes"]

    # IfcSpatialZone included in spatial_tree
    bldg_children = manifest["spatial_tree"][0]["children"][0]["children"][0]["children"]
    assert any(c["ifc_class"] == "IfcSpatialZone" for c in bldg_children)

    # SI value added next to raw mm value, and IfcRelReferencedInSpatialStructure recorded
    wall_rec = next(e for e in compact["elements"] if e["ifc_class"] == "IfcWall")
    height_slot = wall_rec["quantities"]["Qto_WallBaseQuantities"]["Height"]
    assert height_slot["value"] == 3200.0
    assert height_slot["si_value"] == 3.2
    assert height_slot["si_unit"] == "m"
    # Typed IfcLengthMeasure property inside properties also gets si_value/si_unit
    clear_h = wall_rec["properties"]["CustomDims"]["ClearHeight"]
    assert clear_h["value"] == 2710.0
    assert clear_h["si_value"] == 2.71
    assert clear_h["si_unit"] == "m"
    assert wall_rec["relations"]["referenced_in_spatial"]

    # Every compared value matches; only the georeference is not rebuilt, and the audit says so
    out_dir = tmp_path / "out"
    res = convert_ifc(ifc_path, out_dir, ConversionConfig(geometry="none"))
    report = json.loads(Path(res.files_written["roundtrip_audit_json"]).read_text(encoding="utf-8"))
    assert report["verdict"] == "PASS_WITH_OMISSIONS"
    assert [(x["ifc_class"], x["in_compact_json"]) for x in report["not_rebuilt"]] == [("IfcMapConversion", True), ("IfcProjectedCRS", True)]


def test_building_system_classified_by_predefined_type() -> None:
    assert classify_disciplines({"ifc_class": "IfcBuildingSystem", "predefined_type": "FENESTRATION"}) == ["architecture"]
    assert classify_disciplines({"ifc_class": "IfcBuildingSystem", "predefined_type": "LOADBEARING"}) == ["structural"]
    assert classify_disciplines({"ifc_class": "IfcBuildingSystem", "predefined_type": "TRANSPORT"}) == ["mep"]
