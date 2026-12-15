# SPDX-License-Identifier: Apache-2.0
"""Regression tests for all 7 edge-case bugs uncovered during deep debugging & schema validation."""

from __future__ import annotations

import json
from pathlib import Path

import ifcopenshell
import ifcopenshell.api
import ifcopenshell.guid
import pytest

from ifc_json import ConversionConfig, convert_ifc


def test_predefined_psets_space_containment_assemblies_and_express_validation(tmp_path: Path) -> None:
    """Covers Bugs 1, 2, 3, 4, and 7:
    - IfcDoorLiningProperties (IfcPreDefinedPropertySet) on IfcDoorType
    - Direct attributes (LongName, OverallWidth, OperationType, CompositionType, ShapeType)
    - Furniture contained directly in IfcSpace (not IfcBuildingStorey)
    - Element assembly decomposition (IfcStair -> IfcStairFlight via IfcRelAggregates)
    - List & Complex properties (IfcPropertyListValue, IfcComplexProperty)
    - Zero EXPRESS schema validation errors on reconstructed IFC
    """
    model = ifcopenshell.api.run("project.create_file", version="IFC4")
    proj = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcProject", name="Debug Project")
    ifcopenshell.api.run("unit.assign_unit", model, length={"is_metric": True, "raw": "MILLIMETRES"})

    site = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcSite", name="Site A")
    site.CompositionType = "ELEMENT"
    bldg = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuilding", name="Bldg A")
    bldg.CompositionType = "ELEMENT"
    bldg.LongName = "Main Apartment Building"
    storey = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuildingStorey", name="Level 0")
    storey.CompositionType = "ELEMENT"
    storey.Elevation = 0.0

    space = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcSpace", name="R101")
    space.LongName = "Living Room"
    space.CompositionType = "ELEMENT"

    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=proj, products=[site])
    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=site, products=[bldg])
    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=bldg, products=[storey])
    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=storey, products=[space])

    # Furniture contained directly inside IfcSpace (Bug 3)
    sofa = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcFurniture", name="Sofa_01")
    ifcopenshell.api.run("spatial.assign_container", model, relating_structure=space, products=[sofa])

    # Stair assembly decomposing into StairFlight (Bug 4)
    stair = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcStair", name="Stair_Main")
    stair.PredefinedType = "STRAIGHT_RUN_STAIR"
    ifcopenshell.api.run("spatial.assign_container", model, relating_structure=storey, products=[stair])
    flight = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcStairFlight", name="Flight_01")
    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=stair, products=[flight])

    # Door + DoorType with IfcDoorLiningProperties & required OperationType (Bugs 1 & 2)
    door_type = model.create_entity(
        "IfcDoorType",
        GlobalId=ifcopenshell.guid.new(),
        Name="DT_900",
        PredefinedType="DOOR",
        OperationType="SINGLE_SWING_LEFT",
    )
    lining = model.create_entity(
        "IfcDoorLiningProperties",
        GlobalId=ifcopenshell.guid.new(),
        Name="Door Lining Properties",
        LiningDepth=114.0,
        LiningThickness=67.0,
    )
    door_type.HasPropertySets = [lining]

    door = model.create_entity(
        "IfcDoor",
        GlobalId=ifcopenshell.guid.new(),
        Name="Door_101",
        OverallHeight=2100.0,
        OverallWidth=900.0,
    )
    ifcopenshell.api.run("spatial.assign_container", model, relating_structure=storey, products=[door])
    ifcopenshell.api.run("type.assign_type", model, related_objects=[door], relating_type=door_type)

    # List & Complex property on sofa (Bug 7)
    list_prop = model.create_entity(
        "IfcPropertyListValue",
        Name="Tags",
        ListValues=[model.create_entity("IfcLabel", "modular"), model.create_entity("IfcLabel", "fabric")],
    )
    sub_prop = model.create_entity(
        "IfcPropertySingleValue",
        Name="SeatCount",
        NominalValue=model.create_entity("IfcInteger", 3),
    )
    complex_prop = model.create_entity(
        "IfcComplexProperty",
        Name="Ergonomics",
        UsageName="Ergonomics",
        HasProperties=[sub_prop],
    )
    pset_sofa = model.create_entity(
        "IfcPropertySet",
        GlobalId=ifcopenshell.guid.new(),
        Name="Pset_CustomFurniture",
        HasProperties=[list_prop, complex_prop],
    )
    model.create_entity(
        "IfcRelDefinesByProperties",
        GlobalId=ifcopenshell.guid.new(),
        RelatedObjects=[sofa],
        RelatingPropertyDefinition=pset_sofa,
    )

    ifc_path = tmp_path / "debug_all.ifc"
    model.write(str(ifc_path))

    out_dir = tmp_path / "out_debug"
    res = convert_ifc(ifc_path, out_dir, ConversionConfig(profile="all", geometry="none", roundtrip_audit=True))

    assert res.comparison_summary["total_diffs"] == 0
    assert res.roundtrip_summary["verdict"] == "PASS_SEMANTIC_LOSSLESS"
    assert res.roundtrip_summary["express_schema_validation_errors"] == 0
    assert res.roundtrip_summary["total_errors_recorded"] == 0
    assert res.roundtrip_summary["aggregate_relations_reconstructed"] == 1

    compact = json.loads(Path(res.files_written["compact_json"]).read_text(encoding="utf-8"))
    by_name = {e["name"]: e for e in compact["elements"]}
    assert by_name["Sofa_01"]["space"] == "R101"
    assert by_name["Sofa_01"]["relations"]["spatial_container_id"] == space.GlobalId
    assert by_name["Flight_01"]["relations"]["decomposes_parent"] == stair.GlobalId
    assert by_name["Door_101"]["attributes"]["OverallWidth"] == pytest.approx(900.0)
    assert by_name["Door_101"]["properties"]["Door Lining Properties"]["LiningDepth"]["value"] == pytest.approx(114.0)


def test_duplicate_storey_names_and_imperial_foot_units(tmp_path: Path) -> None:
    """Covers Bugs 5 & 6:
    - Two buildings each containing a storey named 'Ground Floor' (no collision in storey slicer!)
    - Imperial FEET length units (scale = 0.3048) round-tripped with exact unit scale
    """
    model = ifcopenshell.api.run("project.create_file", version="IFC4")
    proj = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcProject", name="Campus Imperial")
    ifcopenshell.api.run("unit.assign_unit", model, length={"is_metric": False, "raw": "FEET"})

    site = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcSite", name="Campus")
    site.CompositionType = "ELEMENT"
    b1 = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuilding", name="Tower A")
    b1.CompositionType = "ELEMENT"
    b2 = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuilding", name="Tower B")
    b2.CompositionType = "ELEMENT"
    st1 = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuildingStorey", name="Ground Floor")
    st1.CompositionType = "ELEMENT"
    st2 = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuildingStorey", name="Ground Floor")
    st2.CompositionType = "ELEMENT"

    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=proj, products=[site])
    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=site, products=[b1, b2])
    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=b1, products=[st1])
    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=b2, products=[st2])

    w1 = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcWall", name="Wall_TowerA")
    w2 = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcWall", name="Wall_TowerB")
    ifcopenshell.api.run("spatial.assign_container", model, relating_structure=st1, products=[w1])
    ifcopenshell.api.run("spatial.assign_container", model, relating_structure=st2, products=[w2])

    ifc_path = tmp_path / "campus_ft.ifc"
    model.write(str(ifc_path))

    out_dir = tmp_path / "out_campus"
    res = convert_ifc(ifc_path, out_dir, ConversionConfig(profile="all", geometry="none", roundtrip_audit=True))

    assert res.roundtrip_summary["verdict"] == "PASS_SEMANTIC_LOSSLESS"
    assert res.roundtrip_summary["express_schema_validation_errors"] == 0
    assert res.roundtrip_summary["total_errors_recorded"] == 0

    # Verify two distinct Ground Floor slice files were written without overwriting each other
    slice_files = sorted((out_dir / "storeys_json").glob("*Ground_Floor*.json"))
    assert len(slice_files) == 2


def test_benchmark_script_writes_only_into_the_given_folders(tmp_path: Path) -> None:
    import importlib.util

    from tests.fixtures_ifc import build_synthetic_house_ifc

    script = Path(__file__).resolve().parent.parent / "benchmarks" / "fetch_and_run.py"
    spec = importlib.util.spec_from_file_location("fetch_and_run_under_test", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    models, out, reports = tmp_path / "models", tmp_path / "out", tmp_path / "reports"
    models.mkdir()
    # a local model under the expected file name, so nothing is downloaded
    build_synthetic_house_ifc(models / "AC20-FZK-Haus.ifc")
    rc = module.main(["--models-dir", str(models), "--output-dir", str(out),
                      "--report-dir", str(reports), "--only", "fzk_haus"])
    assert rc == 0
    results = json.loads((reports / "benchmark_results.json").read_text(encoding="utf-8"))
    assert [r["id"] for r in results] == ["fzk_haus"]
    assert results[0]["status"] == "ok"
    assert (out / "fzk_haus").is_dir()
    assert (reports / "BENCHMARK_REPORT.md").is_file()
