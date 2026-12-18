# SPDX-License-Identifier: Apache-2.0
"""Regression tests for wrong room values in the card and for a crash of the default run. All models are synthetic."""

from __future__ import annotations

import json
from pathlib import Path

import ifcopenshell
import ifcopenshell.guid
import pytest

from ifc_json import ConversionConfig, convert_ifc, load_neutral_param_rules
from ifc_json.cli import main
from ifc_json.neutral_params import apply_neutral_parameters
from tests.fixtures_ifc import build_synthetic_house_ifc


def _model(tmp_path: Path, schema: str = "IFC4"):
    path = build_synthetic_house_ifc(tmp_path / "house.ifc", schema)
    return path, ifcopenshell.open(str(path))


def _attach(model, obj, cls: str, name: str, **props) -> None:
    owner = model.by_type("IfcWall")[0].OwnerHistory
    definition = model.create_entity(cls, GlobalId=ifcopenshell.guid.new(), OwnerHistory=owner, Name=name, **props)
    model.create_entity("IfcRelDefinesByProperties", GlobalId=ifcopenshell.guid.new(), OwnerHistory=owner,
                        RelatedObjects=[obj], RelatingPropertyDefinition=definition)


def _space(path: Path, out: Path, gid: str) -> dict:
    res = convert_ifc(path, out, ConversionConfig(roundtrip_audit=False))
    card = json.loads(Path(res.files_written["card_json"]).read_text(encoding="utf-8"))
    return {c["key"]: c["value"] for s in card["subjects"] if s["ref"] == f"space:{gid}" for c in s["claims"]}


@pytest.mark.parametrize("schema", ["IFC2X3", "IFC4"])
@pytest.mark.parametrize("kind", ["bounded", "table"])
def test_bounded_and_table_values_do_not_stop_the_run(tmp_path: Path, schema: str, kind: str) -> None:
    path, model = _model(tmp_path, schema)
    length = lambda v: model.create_entity("IfcLengthMeasure", v)  # noqa: E731
    if kind == "bounded":
        prop = model.create_entity("IfcPropertyBoundedValue", Name="Range", UpperBoundValue=length(5.0), LowerBoundValue=length(1.0))
    else:
        prop = model.create_entity("IfcPropertyTableValue", Name="Table", DefiningValues=[length(1.0), length(2.0)],
                                   DefinedValues=[length(3.0), length(4.0)])
    _attach(model, model.by_type("IfcSlab")[0], "IfcPropertySet", "Pset_Kinds", HasProperties=[prop])
    model.write(str(path))
    res = convert_ifc(path, tmp_path / "out", ConversionConfig())
    assert res.roundtrip_summary["verdict"] == "NEEDS_CONVERTER_REVIEW"     # the kind of value is not rebuilt: reported, not hidden
    assert Path(res.files_written["card_json"]).is_file()


@pytest.mark.parametrize("own_unit, expected", [("square foot", 18.5806), ("DECI", 2.0), ("other", None)])
def test_area_with_its_own_unit(tmp_path: Path, own_unit: str, expected: float | None) -> None:
    path, model = _model(tmp_path)
    space = model.by_type("IfcSpace")[0]
    metre = model.create_entity("IfcSIUnit", UnitType="AREAUNIT", Name="SQUARE_METRE")
    if own_unit == "DECI":
        unit = model.create_entity("IfcSIUnit", UnitType="AREAUNIT", Prefix="DECI", Name="SQUARE_METRE")
    elif own_unit == "other":
        unit = model.create_entity("IfcContextDependentUnit", Dimensions=model.create_entity("IfcDimensionalExponents", 2, 0, 0, 0, 0, 0, 0),
                                   UnitType="AREAUNIT", Name="tatami")
    else:
        unit = model.create_entity("IfcConversionBasedUnit", Dimensions=model.create_entity("IfcDimensionalExponents", 2, 0, 0, 0, 0, 0, 0),
                                   UnitType="AREAUNIT", Name=own_unit,
                                   ConversionFactor=model.create_entity("IfcMeasureWithUnit", ValueComponent=model.create_entity("IfcAreaMeasure", 0.09290304), UnitComponent=metre))
    for rel in model.by_type("IfcRelDefinesByProperties"):
        if space in rel.RelatedObjects:
            model.remove(rel)
    _attach(model, space, "IfcElementQuantity", "Qto_SpaceBaseQuantities",
            Quantities=[model.create_entity("IfcQuantityArea", Name="NetFloorArea", AreaValue=200.0, Unit=unit)])
    gid = space.GlobalId
    model.write(str(path))
    assert _space(path, tmp_path / "out", gid).get("space.area_m2") == (pytest.approx(expected, abs=1e-3) if expected else None)


@pytest.mark.parametrize("object_type, pset, role", [
    ("HVAC plenum", None, "mep_space"),
    (None, "Pset_SpaceThermalRequirements", "architectural_room"),
    (None, "PSet_Revit_Mechanical - Flow", "mep_space"),
])
def test_space_role(tmp_path: Path, object_type: str | None, pset: str | None, role: str) -> None:
    path, model = _model(tmp_path)
    space = model.by_type("IfcSpace")[0]
    space.ObjectType = object_type
    if pset:
        _attach(model, space, "IfcPropertySet", pset,
                HasProperties=[model.create_entity("IfcPropertySingleValue", Name="X", NominalValue=model.create_entity("IfcReal", 20.0))])
    gid = space.GlobalId
    model.write(str(path))
    assert _space(path, tmp_path / "out", gid)["space.role"] == role


# --- parameter files -------------------------------------------------------------------------------------------------
def _rules(tmp_path: Path, text: str, encoding: str = "utf-8", name: str = "p.csv") -> list[dict]:
    path = tmp_path / name
    path.write_text(text, encoding=encoding)
    return load_neutral_param_rules(path)


def test_csv_rule_keeps_its_match(tmp_path: Path) -> None:
    # Excel writes a byte order mark, and semicolons in German: the first column was then lost, and the rule hit every element
    for text, encoding in (("match_global_id,group,name,value\nABC,Cost,UnitCost,120\n", "utf-8-sig"),
                           ("match_global_id;group;name;value\nABC;Cost;UnitCost;120\n", "utf-8-sig"),
                           ("match_global_id;group;name;value\nABC;Kosten;Pr\u00fcfung;120\n", "cp1252")):
        assert [(r["match"], r["value"]) for r in _rules(tmp_path, text, encoding)] == [({"global_id": "ABC"}, 120)]


def test_csv_rule_for_every_element_must_say_so(tmp_path: Path) -> None:
    for head, row in (("group,name,value", "Cost,UnitCost,120"), ("match_class,group,name,value", "IfcWall,Cost,UnitCost,120"),
                      ("match_ifc_class,group,name,value", ",Cost,UnitCost,120")):
        with pytest.raises(ValueError, match=r"line 2.*\*"):
            _rules(tmp_path, f"{head}\n{row}\n")
    assert _rules(tmp_path, "match_ifc_class,name,value\n*,UnitCost,120\n")[0]["match"] == {}
    assert _rules(tmp_path, "match_ifc_class,match_storey,name,value\n*,EG,UnitCost,120\n")[0]["match"] == {"storey": "EG"}


def test_text_stays_text(tmp_path: Path) -> None:
    got = _rules(tmp_path, "match_ifc_class,name,value,data_type\n*,A,007,string\n*,B,12E3,Text\n*,C,true,string\n*,D,007,\n*,E,nan,\n*,F,12.5,\n*,G,0,\n*,H,-3,\n")
    assert [r["value"] for r in got] == ["007", "12E3", "true", "007", "nan", 12.5, 0, -3]
    assert _rules(tmp_path, '[{"match": {}, "name": "A", "value": 7, "data_type": "string"}]', name="p.json")[0]["value"] == "7"


def test_second_override_keeps_the_value_of_the_ifc_file() -> None:
    doc = {"elements": [{"ifc_class": "IfcDoor", "properties": {"Pset_DoorCommon": {"FireRating": {"value": "T30", "source": "direct"}}}}]}
    target = {"pset": "Pset_DoorCommon", "property": "FireRating"}
    rule = {"match": {}, "group": "G", "unit": None, "data_type": "string", "source": "neutral_override", "standard_uri": None, "standard_code": None,
            "sync_to_ifc": True, "ifc_pset_target": "Pset_DoorCommon", "overrides_ifc": target, "reason": None}
    apply_neutral_parameters(doc, [{**rule, "name": "A", "value": "T60"}, {**rule, "name": "B", "value": "T90"}])
    assert doc["elements"][0]["properties"]["Pset_DoorCommon"]["FireRating"]["original_ifc_value"] == "T30"


# --- verdict of the round trip ---------------------------------------------------------------------------------------
def _audit(path: Path, out: Path) -> dict:
    return json.loads(Path(convert_ifc(path, out, ConversionConfig()).files_written["roundtrip_audit_json"]).read_text(encoding="utf-8"))


def _rooted(model, cls: str, **attrs):
    return model.create_entity(cls, GlobalId=ifcopenshell.guid.new(), OwnerHistory=model.by_type("IfcWall")[0].OwnerHistory, **attrs)


@pytest.mark.parametrize("schema", ["IFC2X3", "IFC4"])
def test_left_out_data_is_named_and_not_called_lossless(tmp_path: Path, schema: str) -> None:
    path, model = _model(tmp_path, schema)
    wall, slab, storey = (model.by_type(c)[0] for c in ("IfcWall", "IfcSlab", "IfcBuildingStorey"))
    _rooted(model, "IfcRelReferencedInSpatialStructure", RelatedElements=[wall], RelatingStructure=storey)      # is rebuilt
    _rooted(model, "IfcActor", TheActor=model.create_entity("IfcOrganization", Name="Example"))
    _rooted(model, "IfcRelConnectsElements", RelatingElement=wall, RelatedElement=slab)
    doc = {"DocumentId" if schema == "IFC2X3" else "Identification": "D-1", "Name": "Report"}
    _rooted(model, "IfcRelAssociatesDocument", RelatedObjects=[wall, slab], RelatingDocument=model.create_entity("IfcDocumentInformation", **doc))
    model.write(str(path))
    report = _audit(path, tmp_path / "out")
    assert report["verdict"] == "PASS_WITH_OMISSIONS"
    assert {(x["ifc_class"], x["count"], x["in_compact_json"]) for x in report["not_rebuilt"]} == {
        ("IfcActor", 1, False), ("IfcRelConnectsElements", 1, False)}
    assert "IfcRelConnectsElements" in (tmp_path / "out" / "house.roundtrip_audit.md").read_text(encoding="utf-8")


def test_georeference_that_is_not_rebuilt_is_named(tmp_path: Path) -> None:
    path, model = _model(tmp_path)
    crs = model.create_entity("IfcProjectedCRS", Name="EPSG:25832")
    origin = model.create_entity("IfcAxis2Placement3D", Location=model.create_entity("IfcCartesianPoint", Coordinates=(0.0, 0.0, 0.0)))
    context = model.create_entity("IfcGeometricRepresentationContext", ContextType="Model", CoordinateSpaceDimension=3, WorldCoordinateSystem=origin)
    model.create_entity("IfcMapConversion", SourceCRS=context, TargetCRS=crs,
                        Eastings=500000.0, Northings=5700000.0, OrthogonalHeight=50.0)
    model.write(str(path))
    report = _audit(path, tmp_path / "out")
    assert report["verdict"] == "PASS_WITH_OMISSIONS"
    assert {(x["ifc_class"], x["count"], x["in_compact_json"]) for x in report["not_rebuilt"]} == {
        ("IfcMapConversion", 1, True), ("IfcProjectedCRS", 1, True)}


def test_wrong_parameter_file_gives_a_message(tmp_path: Path, capsys) -> None:
    path, _ = _model(tmp_path)
    params = tmp_path / "params.csv"
    params.write_text("match_ifc_clas,name,value\nIfcWall,A,1\n", encoding="utf-8")
    assert main([str(path), "-o", str(tmp_path / "out"), "--params", str(params)]) == 2
    assert capsys.readouterr().err.startswith("Error: ")


def test_second_object_with_the_same_global_id_is_reported(tmp_path: Path) -> None:
    path, model = _model(tmp_path)
    model.create_entity("IfcSlab", GlobalId=model.by_type("IfcSlab")[0].GlobalId, Name="Copy")
    model.write(str(path))
    report = _audit(path, tmp_path / "out")
    assert "LOSSLESS" not in report["verdict"]


def test_plain_house_is_still_lossless(tmp_path: Path) -> None:
    for schema in ("IFC2X3", "IFC4"):
        report = _audit(build_synthetic_house_ifc(tmp_path / f"{schema}.ifc", schema), tmp_path / schema)
        assert (report["verdict"], report["not_rebuilt"]) == ("PASS_SEMANTIC_LOSSLESS", [])


# --- bounding boxes --------------------------------------------------------------------------------------------------
def test_bounding_box_is_in_building_coordinates(tmp_path: Path) -> None:
    path, model = _model(tmp_path)
    wall = model.by_type("IfcWall")[0]
    point = lambda *c: model.create_entity("IfcCartesianPoint", tuple(map(float, c)))  # noqa: E731
    axis = lambda *c: model.create_entity("IfcAxis2Placement3D", Location=point(*c))  # noqa: E731
    ctx = model.create_entity("IfcGeometricRepresentationContext", ContextType="Model", CoordinateSpaceDimension=3, WorldCoordinateSystem=axis(0, 0, 0))
    model.by_type("IfcProject")[0].RepresentationContexts = [ctx]
    wall.ObjectPlacement = model.create_entity("IfcLocalPlacement", RelativePlacement=axis(10000, 20000, 0))
    profile = model.create_entity("IfcRectangleProfileDef", ProfileType="AREA", XDim=5000.0, YDim=300.0,
                                  Position=model.create_entity("IfcAxis2Placement2D", Location=point(0, 0)))
    solid = model.create_entity("IfcExtrudedAreaSolid", SweptArea=profile, Position=axis(0, 0, 0),
                                ExtrudedDirection=model.create_entity("IfcDirection", (0.0, 0.0, 1.0)), Depth=3000.0)
    body = model.create_entity("IfcShapeRepresentation", ContextOfItems=ctx, RepresentationIdentifier="Body", RepresentationType="SweptSolid", Items=[solid])
    wall.Representation = model.create_entity("IfcProductDefinitionShape", Representations=[body])
    gid = wall.GlobalId
    model.write(str(path))
    box = next(e for e in _elements(path, tmp_path / "out", geometry="bbox") if e["global_id"] == gid)["geometry_proxy"]
    assert (box["bbox_min_m"], box["bbox_max_m"]) == ([7.5, 19.85, 0.0], [12.5, 20.15, 3.0])


def _elements(path: Path, out: Path, **cfg) -> list[dict]:
    res = convert_ifc(path, out, ConversionConfig(roundtrip_audit=False, **cfg))
    return json.loads(Path(res.files_written["compact_json"]).read_text(encoding="utf-8"))["elements"]


# --- property sets of a type -----------------------------------------------------------------------------------------
@pytest.mark.parametrize("schema", ["IFC2X3", "IFC4"])
def test_type_sets_with_the_same_name_are_both_kept(tmp_path: Path, schema: str) -> None:
    path, model = _model(tmp_path, schema)
    wall_type = model.by_type("IfcWallType")[0]
    prop = lambda n, v: model.create_entity("IfcPropertySingleValue", Name=n, NominalValue=model.create_entity("IfcLabel", v))  # noqa: E731
    sets = [_rooted(model, "IfcPropertySet", Name="Pset_Twice", HasProperties=[prop("X", v), prop(v, "only here")]) for v in ("first", "second")]
    wall_type.HasPropertySets = tuple(wall_type.HasPropertySets) + tuple(sets)
    keys = [f"Pset_Twice #{s.GlobalId}" for s in sets]
    type_gid = wall_type.GlobalId
    model.write(str(path))
    for el in _elements(path, tmp_path / "out"):
        if el["global_id"] == type_gid or (el["type_ref"] or {}).get("global_id") == type_gid:
            source = "direct" if el["global_id"] == type_gid else "type_inherited"
            assert [(el["properties"][k]["X"]["value"], el["properties"][k]["X"]["source"]) for k in keys] == [("first", source), ("second", source)]
            assert "Pset_Twice" not in el["properties"]
    report = _audit(path, tmp_path / "audit")
    assert report["verdict"] == "PASS_SEMANTIC_LOSSLESS", report["errors"][:3]


# --- files of an earlier run -----------------------------------------------------------------------------------------
def test_files_of_an_earlier_run_are_named(tmp_path: Path) -> None:
    path, model = _model(tmp_path)
    out = tmp_path / "out"
    first = convert_ifc(path, out, ConversionConfig(roundtrip_audit=False))
    assert first.audit_summary.get("old_output_files", []) == []
    (out / "notes.txt").write_text("mine", encoding="utf-8")
    model.by_type("IfcBuildingStorey")[0].Name = "Ground floor"
    model.write(str(path))
    old = convert_ifc(path, out, ConversionConfig(roundtrip_audit=False)).audit_summary["old_output_files"]
    assert len(old) == 2 and all("Erdgeschoss" in name for name in old), old
    old = convert_ifc(path, out, ConversionConfig(roundtrip_audit=False, profile="light")).audit_summary["old_output_files"]
    assert "house.compact.json" in old and "notes.txt" not in old
    assert json.loads((out / "00_manifest.json").read_text(encoding="utf-8"))["audit"]["old_output_files"] == old
