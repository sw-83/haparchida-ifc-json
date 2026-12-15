# SPDX-License-Identifier: Apache-2.0
"""Regression tests for the pre-release code audit fixes (2026-12-15):
area/volume units in the round-trip, property measure types and units, georeferencing map units,
the context_stale rule, and the card path filter. All models are synthetic."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import ifcopenshell
import ifcopenshell.api
import ifcopenshell.guid
import ifcopenshell.util.unit as ifc_unit
import pytest

from ifc_json import ConversionConfig, context, convert_ifc, parser
from ifc_json.card_writer import _safe_raw, _safe_str
from ifc_json.context import _valid_context_str, apply_registry_context
from ifc_json.contract import card_check
from ifc_json.roundtrip import run_reverse_roundtrip_audit


def _skeleton(units: dict) -> tuple[ifcopenshell.file, object]:
    """IFC4 project > site > building > storey with the given `unit.assign_unit` arguments."""
    model = ifcopenshell.api.run("project.create_file", version="IFC4")
    proj = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcProject", name="Audit Fixes")
    ifcopenshell.api.run("unit.assign_unit", model, **units)
    site = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcSite", name="Site")
    bldg = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuilding", name="B1")
    storey = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuildingStorey", name="EG")
    storey.Elevation = 0.0
    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=proj, products=[site])
    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=site, products=[bldg])
    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=bldg, products=[storey])
    return model, storey


def _no_extras(**kw) -> ConversionConfig:
    return ConversionConfig(profile="compact", geometry="none", markdown=False, rag_chunks=False, graph=False, **kw)


# --- 1. Area / volume units in the rebuilt IFC -------------------------------------------------

def _feet_model(path: Path) -> Path:
    feet = {"is_metric": False, "raw": "FEET"}
    model, storey = _skeleton({"length": feet, "area": feet, "volume": feet})
    space = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcSpace", name="101")
    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=storey, products=[space])
    qto = ifcopenshell.api.run("pset.add_qto", model, product=space, name="Qto_SpaceBaseQuantities")
    ifcopenshell.api.run("pset.edit_qto", model, qto=qto, properties={"NetFloorArea": 100.0, "NetVolume": 1000.0})
    model.write(str(path))
    return path


def test_roundtrip_keeps_square_and_cubic_foot_units(tmp_path: Path) -> None:
    src = _feet_model(tmp_path / "feet.ifc")
    res = convert_ifc(src, tmp_path / "out", _no_extras(roundtrip_audit=True))
    assert res.roundtrip_summary["verdict"] == "PASS_SEMANTIC_LOSSLESS"
    assert res.roundtrip_summary["total_errors_recorded"] == 0
    rebuilt = ifcopenshell.open(res.files_written["reconstructed_ifc"])
    assert ifc_unit.calculate_unit_scale(rebuilt, "AREAUNIT") == pytest.approx(0.09290304, rel=1e-9)
    assert ifc_unit.calculate_unit_scale(rebuilt, "VOLUMEUNIT") == pytest.approx(0.028316846592, rel=1e-6)


def test_roundtrip_audit_fails_on_area_unit_scale_mismatch(tmp_path: Path) -> None:
    src = _feet_model(tmp_path / "feet.ifc")
    res = convert_ifc(src, tmp_path / "out", _no_extras(roundtrip_audit=False))
    manifest = json.loads(Path(res.files_written["manifest"]).read_text(encoding="utf-8"))
    compact = json.loads(Path(res.files_written["compact_json"]).read_text(encoding="utf-8"))
    broken = copy.deepcopy(manifest)
    broken["units"]["area_to_m2_scale"] = 1.0  # the old behaviour: always m2
    rt = run_reverse_roundtrip_audit(original_ifc_path=src, manifest=broken, compact_doc=compact,
                                     output_dir=tmp_path / "audit", slug="feet")
    assert rt["verdict"] == "NEEDS_CONVERTER_REVIEW"
    errors = [json.loads(x) for x in Path(rt["roundtrip_errors_jsonl"]).read_text(encoding="utf-8").splitlines() if x.strip()]
    mismatches = [e for e in errors if e["category"] == "unit_scale_mismatch"]
    assert [e["field_path"] for e in mismatches] == ["area_to_m2_scale"]
    assert mismatches[0]["severity"] == "error"


# --- 2. Property measure types and units ---------------------------------------------------------

def _typed_model(path: Path) -> Path:
    model, storey = _skeleton({"length": {"is_metric": True, "raw": "MILLIMETRES"}})
    wall = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcWall", name="W1")
    ifcopenshell.api.run("spatial.assign_container", model, relating_structure=storey, products=[wall])

    metre = model.create_entity("IfcSIUnit", UnitType="LENGTHUNIT", Name="METRE")
    foot = ifcopenshell.api.run("unit.add_conversion_based_unit", model, name="foot")
    watt = model.create_entity("IfcSIUnit", UnitType="POWERUNIT", Name="WATT")
    sqm = model.create_entity("IfcSIUnit", UnitType="AREAUNIT", Name="SQUARE_METRE")
    kelvin = model.create_entity("IfcSIUnit", UnitType="THERMODYNAMICTEMPERATUREUNIT", Name="KELVIN")
    u_value_unit = model.create_entity("IfcDerivedUnit", UnitType="THERMALTRANSMITTANCEUNIT", Elements=[
        model.create_entity("IfcDerivedUnitElement", Unit=watt, Exponent=1),
        model.create_entity("IfcDerivedUnitElement", Unit=sqm, Exponent=-1),
        model.create_entity("IfcDerivedUnitElement", Unit=kelvin, Exponent=-1),
    ])

    def single(name: str, mtype: str, value, unit=None):
        return model.create_entity("IfcPropertySingleValue", Name=name,
                                   NominalValue=model.create_entity(mtype, value), Unit=unit)

    props = [
        single("Width", "IfcPositiveLengthMeasure", 250.0),
        single("Code", "IfcIdentifier", "W-1"),
        single("Note", "IfcText", "Long note"),
        single("CoverInMetres", "IfcLengthMeasure", 0.03, metre),
        single("SpanInFeet", "IfcLengthMeasure", 12.0, foot),
        single("UValue", "IfcThermalTransmittanceMeasure", 0.24, u_value_unit),
        model.create_entity("IfcPropertyListValue", Name="Widths", ListValues=[
            model.create_entity("IfcPositiveLengthMeasure", 100.0),
            model.create_entity("IfcPositiveLengthMeasure", 200.0),
        ]),
    ]
    pset = model.create_entity("IfcPropertySet", GlobalId=ifcopenshell.guid.new(), Name="Pset_Typed", HasProperties=props)
    model.create_entity("IfcRelDefinesByProperties", GlobalId=ifcopenshell.guid.new(),
                        RelatedObjects=[wall], RelatingPropertyDefinition=pset)
    model.write(str(path))
    return path


def _wall(compact: dict) -> dict:
    return next(e for e in compact["elements"] if e["ifc_class"] == "IfcWall")


def test_plain_real_property_does_not_take_type_from_same_named_property(tmp_path: Path) -> None:
    """Two walls share pset/property names, but only one `Length` is an IfcLengthMeasure."""
    model, storey = _skeleton({"length": {"is_metric": True, "raw": "MILLIMETRES"}})
    for name, mtype in (("W1", "IfcLengthMeasure"), ("W2", "IfcReal")):
        wall = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcWall", name=name)
        ifcopenshell.api.run("spatial.assign_container", model, relating_structure=storey, products=[wall])
        prop = model.create_entity("IfcPropertySingleValue", Name="Length",
                                   NominalValue=model.create_entity(mtype, 5000.0))
        pset = model.create_entity("IfcPropertySet", GlobalId=ifcopenshell.guid.new(), Name="Dimensions", HasProperties=[prop])
        model.create_entity("IfcRelDefinesByProperties", GlobalId=ifcopenshell.guid.new(),
                            RelatedObjects=[wall], RelatingPropertyDefinition=pset)
    src = tmp_path / "same_name.ifc"
    model.write(str(src))
    res = convert_ifc(src, tmp_path / "out", _no_extras(roundtrip_audit=True))
    compact = json.loads(Path(res.files_written["compact_json"]).read_text(encoding="utf-8"))
    slots = {e["name"]: e["properties"]["Dimensions"]["Length"] for e in compact["elements"] if e["ifc_class"] == "IfcWall"}
    assert slots["W1"]["ifc_measure_type"] == "IfcLengthMeasure"
    assert slots["W1"]["si_value"] == pytest.approx(5.0)
    assert "ifc_measure_type" not in slots["W2"] and "si_value" not in slots["W2"]
    assert res.roundtrip_summary["verdict"] == "PASS_SEMANTIC_LOSSLESS"


def test_roundtrip_keeps_property_measure_types_and_units(tmp_path: Path) -> None:
    src = _typed_model(tmp_path / "typed.ifc")
    res = convert_ifc(src, tmp_path / "out", _no_extras(roundtrip_audit=True))
    compact = json.loads(Path(res.files_written["compact_json"]).read_text(encoding="utf-8"))
    slots = _wall(compact)["properties"]["Pset_Typed"]
    assert slots["Width"]["ifc_measure_type"] == "IfcPositiveLengthMeasure"
    assert slots["Code"]["ifc_measure_type"] == "IfcIdentifier"
    assert slots["UValue"]["ifc_unit"]["ifc_class"] == "IfcDerivedUnit"
    assert res.roundtrip_summary["verdict"] == "PASS_SEMANTIC_LOSSLESS"
    assert res.roundtrip_summary["total_errors_recorded"] == 0

    rebuilt = ifcopenshell.open(res.files_written["reconstructed_ifc"])
    props = {p.Name: p for p in rebuilt.by_type("IfcPropertySet") if p.Name == "Pset_Typed"}["Pset_Typed"].HasProperties
    by_name = {p.Name: p for p in props}
    assert by_name["Width"].NominalValue.is_a() == "IfcPositiveLengthMeasure"
    assert by_name["Code"].NominalValue.is_a() == "IfcIdentifier"
    assert by_name["Note"].NominalValue.is_a() == "IfcText"
    assert by_name["CoverInMetres"].Unit.Name == "METRE"
    assert by_name["SpanInFeet"].Unit.Name == "foot"
    assert ifc_unit.get_unit_scale(by_name["SpanInFeet"].Unit) == pytest.approx(0.3048)
    assert by_name["UValue"].Unit.is_a() == "IfcDerivedUnit"
    assert [v.is_a() for v in by_name["Widths"].ListValues] == ["IfcPositiveLengthMeasure"] * 2

    # A second conversion of the rebuilt file still knows Width is a length (si_value in metres)
    res2 = convert_ifc(Path(res.files_written["reconstructed_ifc"]), tmp_path / "out2", _no_extras())
    compact2 = json.loads(Path(res2.files_written["compact_json"]).read_text(encoding="utf-8"))
    assert _wall(compact2)["properties"]["Pset_Typed"]["Width"]["si_value"] == pytest.approx(0.25)


def test_roundtrip_audit_reports_property_type_drift(tmp_path: Path) -> None:
    src = _typed_model(tmp_path / "typed.ifc")
    res = convert_ifc(src, tmp_path / "out", _no_extras(roundtrip_audit=False))
    manifest = json.loads(Path(res.files_written["manifest"]).read_text(encoding="utf-8"))
    compact = json.loads(Path(res.files_written["compact_json"]).read_text(encoding="utf-8"))
    broken = copy.deepcopy(compact)
    del _wall(broken)["properties"]["Pset_Typed"]["Code"]["ifc_measure_type"]  # rebuilt as IfcLabel
    rt = run_reverse_roundtrip_audit(original_ifc_path=src, manifest=manifest, compact_doc=broken,
                                     output_dir=tmp_path / "audit", slug="typed")
    assert rt["verdict"] == "NEEDS_CONVERTER_REVIEW"
    errors = [json.loads(x) for x in Path(rt["roundtrip_errors_jsonl"]).read_text(encoding="utf-8").splitlines() if x.strip()]
    drift = [e for e in errors if e["category"] == "property_type_drift"]
    assert [e["field_path"] for e in drift] == ["Pset_Typed.Code"]
    assert drift[0]["original_value"]["type"] == "IfcIdentifier"
    assert drift[0]["reconstructed_value"]["type"] == "IfcLabel"


# --- 3. Georeferencing in metres ------------------------------------------------------------------

def _georef_card(tmp_path: Path, eastings: float, northings: float, height: float, map_unit_metre: bool) -> dict:
    model, _storey = _skeleton({"length": {"is_metric": True, "raw": "MILLIMETRES"}})
    ctx = ifcopenshell.api.run("context.add_context", model, context_type="Model")
    crs_kwargs = {"Name": "EPSG:25832"}
    if map_unit_metre:
        crs_kwargs["MapUnit"] = model.create_entity("IfcSIUnit", UnitType="LENGTHUNIT", Name="METRE")
    crs = model.create_entity("IfcProjectedCRS", **crs_kwargs)
    model.create_entity("IfcMapConversion", SourceCRS=ctx, TargetCRS=crs,
                        Eastings=eastings, Northings=northings, OrthogonalHeight=height)
    src = tmp_path / ("geo_m.ifc" if map_unit_metre else "geo_mm.ifc")
    model.write(str(src))
    res = convert_ifc(src, tmp_path / src.stem, _no_extras(roundtrip_audit=False))
    card = json.loads(Path(res.files_written["card_json"]).read_text(encoding="utf-8"))
    assert card_check.validate_card(card) == []
    return {c["key"]: c for s in card["subjects"] for c in s["claims"]}


def test_georef_mm_project_without_map_unit_is_converted_to_metres(tmp_path: Path) -> None:
    claims = _georef_card(tmp_path, 500_000_000.0, 5_700_000_000.0, 45_000.0, map_unit_metre=False)
    assert claims["geo.eastings"]["value"] == pytest.approx(500_000.0)
    assert claims["geo.northings"]["value"] == pytest.approx(5_700_000.0)
    assert claims["geo.orthogonal_height_m"]["value"] == pytest.approx(45.0)
    assert claims["geo.eastings"]["unit"] == "m"


def test_georef_map_unit_metre_wins_over_mm_project_unit(tmp_path: Path) -> None:
    claims = _georef_card(tmp_path, 500_000.0, 5_700_000.0, 45.0, map_unit_metre=True)
    assert claims["geo.eastings"]["value"] == pytest.approx(500_000.0)
    assert claims["geo.orthogonal_height_m"]["value"] == pytest.approx(45.0)


# --- 4. context_stale only for a missing or different link ---------------------------------------

_SHA = "a" * 64
_OTHER_SHA = "b" * 64


def _context_warnings(tmp_path: Path, links: list[dict]) -> list[str]:
    reg = tmp_path / "registry.json"
    reg.write_text(json.dumps({
        "schema": "haparchida.registry/1",
        "producer": {"tool": "haparchida-aec-orchestrator", "version": "0.1.0",
                     "schema": "haparchida.registry/1", "generated_at": "2026-11-18T12:00:00Z"},
        "entities": [{"key": "container:P-01", "type": "container",
                      "resolved": {"phase": {"value": "Construction", "state": "agreed", "confidence": "high"}},
                      "links": links}],
        "open_questions": [],
    }), encoding="utf-8")
    # the run is a month after the registry: this alone must not warn
    manifest = {"producer": {"generated_at": "2026-12-15T10:00:00Z"}, "source": {"filename": "A.ifc", "sha256": _SHA}}
    return apply_registry_context(manifest, {"elements": []}, reg)["warnings"]


def test_context_not_stale_when_linked_by_card_id_or_filename(tmp_path: Path) -> None:
    cid = card_check.card_id("haparchida-ifc-json", _SHA)
    assert _context_warnings(tmp_path, [{"card_id": cid, "filename": "A.ifc", "confidence": "exact"}]) == []
    assert _context_warnings(tmp_path, [{"filename": "A.ifc", "confidence": "high"}]) == []


def test_context_stale_when_link_points_to_other_version_or_is_missing(tmp_path: Path) -> None:
    old_cid = card_check.card_id("haparchida-ifc-json", _OTHER_SHA)
    stale = _context_warnings(tmp_path, [{"card_id": old_cid, "filename": "A.ifc", "confidence": "exact"}])
    assert len(stale) == 1 and stale[0].startswith("context_stale:")
    missing = _context_warnings(tmp_path, [{"filename": "OTHER.ifc", "confidence": "high"}])
    assert len(missing) == 1 and missing[0].startswith("context_stale:")


# --- 5. Card path filter ----------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "file:///home/user/model.ifc",
    "~/projects/model.ifc",
    "exported from /Users/username/model.ifc",
    "path=/Volumes/Example/model.ifc",
    "see /mnt/share/model.ifc",
    "C:\\Projects\\example\\model.ifc",
    "D:/Projects/example/model.ifc",
    "\\\\server\\share\\model.ifc",
])
def test_card_path_filter_finds_local_paths_anywhere(text: str) -> None:
    assert _safe_str(text) is False


def test_card_path_filter_keeps_web_links_and_plain_text() -> None:
    assert _safe_str("https://example.org/Users/guide") is True
    assert _safe_str("Revit 2024") is True
    assert _safe_raw("file:///Users/username/model.ifc") == "model.ifc"


# --- 6. Context path filter and removed helpers -----------------------------------------------------

def test_context_path_filter_finds_local_paths_anywhere() -> None:
    for text in ("exported from /Users/username/model.ifc", "see C:\\Projects\\example\\model.ifc", "/home/username/model.ifc"):
        assert _valid_context_str("title", text) is False, text
    for text in ("see https://example.org/Users/guide", "models/home/model.ifc", "Ground floor plan"):
        assert _valid_context_str("title", text) is True, text


def test_unused_helpers_are_removed() -> None:
    assert not hasattr(context, "_parse_utc")
    assert not hasattr(parser, "_SI_MEASURES")
