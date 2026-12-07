# SPDX-License-Identifier: Apache-2.0
"""Tests for 0.2.0: Vendor-neutral parameters (JSON/YAML/CSV), full IFC parameters, and bidirectional audit."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import ifcopenshell
import ifcopenshell.api
import ifcopenshell.guid
import pytest

from ifc_json import ConversionConfig, convert_ifc
from ifc_json.cli import main as cli_main
from ifc_json.neutral_params import load_neutral_param_rules
from ifc_json.roundtrip import run_reverse_roundtrip_audit
from tests.fixtures_ifc import build_synthetic_house_ifc


def test_vendor_neutral_json_injection_override_and_bidirectional_audit(tmp_path: Path) -> None:
    """Verify neutral_injected (sync=True), neutral_override, and JSON-only (sync=False) end-to-end."""
    ifc_path = build_synthetic_house_ifc(tmp_path / "neutral_house.ifc", schema="IFC4")

    params_file = tmp_path / "extra_params.json"
    params_file.write_text(
        json.dumps(
            {
                "parameters": [
                    {
                        "match": {"ifc_class": "IfcWall", "material": "Concrete"},
                        "group": "Sustainability_LCA",
                        "name": "GWP_A1_A3",
                        "value": 245.5,
                        "unit": "kgCO2e/m3",
                        "standard_code": "EN 15978",
                        "sync_to_ifc": True,
                    },
                    {
                        "match": {"ifc_class": "IfcDoor"},
                        "group": "Permit_Overrides",
                        "name": "FireRating",
                        "value": "T90",
                        "source": "neutral_override",
                        "overrides_ifc": {"pset": "Pset_DoorCommon", "property": "FireRating"},
                        "reason": "Upgraded fire compartment per permit revision 2",
                        "sync_to_ifc": True,
                    },
                    {
                        "match": {"ifc_class": "IfcSpace"},
                        "group": "AI_Review",
                        "name": "PermitNote",
                        "value": "Check daylight ratio >= 1/8",
                        "source": "ai_enriched",
                        "sync_to_ifc": False,
                    },
                ]
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    out_dir = tmp_path / "out_neutral"
    res = convert_ifc(
        ifc_path,
        out_dir,
        ConversionConfig(profile="all", geometry="none", params_file=params_file, roundtrip_audit=True),
    )

    # Forward comparison recognizes neutral_override without false alarms
    assert res.comparison_summary["total_diffs"] == 0
    assert res.comparison_summary["property_match_rate"] == pytest.approx(1.0)

    # Bidirectional round-trip audit passes cleanly!
    rt = res.roundtrip_summary
    assert rt["verdict"] == "PASS_BIDIRECTIONAL_LOSSLESS"
    assert rt["express_schema_validation_errors"] == 0
    assert rt["total_errors_recorded"] == 0
    assert rt["neutral_sync_checked"] == 2
    assert rt["neutral_sync_matched"] == 2
    assert rt["intentional_overrides_verified"] == 1
    assert rt["neutral_json_only_checked"] == 1
    assert rt["neutral_json_only_clean"] == 1

    # Verify reconstructed IFC actually contains synced GWP + overridden FireRating=T90, and NOT PermitNote
    recon = ifcopenshell.open(res.files_written["reconstructed_ifc"])
    wall = recon.by_type("IfcWall")[0]
    door = recon.by_type("IfcDoor")[0]
    space = recon.by_type("IfcSpace")[0]
    import ifcopenshell.util.element as ie

    wall_psets = ie.get_psets(wall, should_inherit=True)
    door_psets = ie.get_psets(door, should_inherit=True)
    space_psets = ie.get_psets(space, should_inherit=True)
    assert wall_psets["Sustainability_LCA"]["GWP_A1_A3"] == pytest.approx(245.5)
    assert door_psets["Pset_DoorCommon"]["FireRating"] == "T90"
    assert "AI_Review" not in space_psets

    # Verify neutral parameters appear in RAG chunks and Markdown
    chunks_text = Path(res.files_written["chunks_jsonl"]).read_text(encoding="utf-8")
    assert "GWP_A1_A3=245.5 kgCO2e/m3" in chunks_text
    assert "PermitNote=Check daylight ratio" in chunks_text


def test_csv_and_yaml_neutral_param_loaders_and_cli(tmp_path: Path) -> None:
    ifc_path = build_synthetic_house_ifc(tmp_path / "csv_house.ifc", schema="IFC4")

    csv_file = tmp_path / "params.csv"
    csv_file.write_text(
        "match_ifc_class,group,name,value,unit,data_type,sync_to_ifc\n"
        "IfcSlab,Cost_5D,UnitCost_EUR_m2,185.0,EUR/m2,real,true\n"
        "IfcWall,Internal_Notes,ReviewFlag,true,,boolean,false\n",
        encoding="utf-8",
    )
    yaml_file = tmp_path / "params.yaml"
    yaml_file.write_text(
        "parameters:\n"
        "  - match: { ifc_class: IfcSlab }\n"
        "    group: Cost_5D\n"
        "    name: UnitCost_EUR_m2\n"
        "    value: 185.0\n"
        "    unit: EUR/m2\n"
        "    sync_to_ifc: true\n",
        encoding="utf-8",
    )

    csv_rules = load_neutral_param_rules(csv_file)
    yaml_rules = load_neutral_param_rules(yaml_file)
    assert len(csv_rules) == 2
    assert csv_rules[0]["value"] == pytest.approx(185.0)
    assert csv_rules[1]["value"] is True and csv_rules[1]["sync_to_ifc"] is False
    assert len(yaml_rules) == 1

    out_dir = tmp_path / "out_cli_csv"
    rc = cli_main([str(ifc_path), "-o", str(out_dir), "--params", str(csv_file), "--json"])
    assert rc == 0


def test_full_ifc_parameters_material_props_non_english_qtos_and_docs(tmp_path: Path) -> None:
    """Verify IfcMaterialProperties, exact non-English IfcQuantityArea/Volume types, documents, and 11-dim audit."""
    model = ifcopenshell.api.run("project.create_file", version="IFC4")
    proj = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcProject", name="Full BIM Params")
    ifcopenshell.api.run("unit.assign_unit", model, length={"is_metric": True, "raw": "MILLIMETRES"})

    site = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcSite", name="Site")
    bldg = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuilding", name="Bldg")
    storey = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuildingStorey", name="EG")
    space = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcSpace", name="R01")
    space.LongName = "Büro Nord"
    wall = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcWall", name="W01")
    wall.Description = "Außenwand gedämmt"
    wall.Tag = "W-001"

    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=proj, products=[site])
    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=site, products=[bldg])
    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=bldg, products=[storey])
    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=storey, products=[space])
    ifcopenshell.api.run("spatial.assign_container", model, relating_structure=storey, products=[wall])

    # Non-English German quantities (previously guessed wrong without ifc_quantity_type!)
    q_area = model.create_entity("IfcQuantityArea", Name="Bruttofläche", AreaValue=24.5)
    q_vol = model.create_entity("IfcQuantityVolume", Name="Rauminhalt", VolumeValue=73.5)
    qset = model.create_entity(
        "IfcElementQuantity",
        GlobalId=ifcopenshell.guid.new(),
        Name="Qto_Raum_DE",
        Quantities=[q_area, q_vol],
    )
    model.create_entity(
        "IfcRelDefinesByProperties",
        GlobalId=ifcopenshell.guid.new(),
        RelatedObjects=[space],
        RelatingPropertyDefinition=qset,
    )

    # Material with IfcMaterialProperties (thermal conductivity)
    mat_ins = model.create_entity("IfcMaterial", Name="Mineralwolle WLG 035")
    model.create_entity(
        "IfcMaterialProperties",
        Name="Pset_MaterialThermal",
        Properties=[
            model.create_entity(
                "IfcPropertySingleValue",
                Name="ThermalConductivity",
                NominalValue=model.create_entity("IfcReal", 0.035),
            )
        ],
        Material=mat_ins,
    )
    model.create_entity(
        "IfcRelAssociatesMaterial",
        GlobalId=ifcopenshell.guid.new(),
        RelatedObjects=[wall],
        RelatingMaterial=mat_ins,
    )

    # Document reference
    doc = model.create_entity("IfcDocumentReference", Identification="DOC-01", Name="Baubeschreibung", Location="specs/wall.pdf")
    model.create_entity(
        "IfcRelAssociatesDocument",
        GlobalId=ifcopenshell.guid.new(),
        RelatedObjects=[wall],
        RelatingDocument=doc,
    )

    # Space boundary
    model.create_entity(
        "IfcRelSpaceBoundary",
        GlobalId=ifcopenshell.guid.new(),
        RelatingSpace=space,
        RelatedBuildingElement=wall,
        PhysicalOrVirtualBoundary="PHYSICAL",
        InternalOrExternalBoundary="EXTERNAL",
    )

    ifc_path = tmp_path / "full_params.ifc"
    model.write(str(ifc_path))

    out_dir = tmp_path / "out_full"
    res = convert_ifc(ifc_path, out_dir, ConversionConfig(profile="all", geometry="none", roundtrip_audit=True))

    assert res.roundtrip_summary["verdict"] == "PASS_SEMANTIC_LOSSLESS"
    assert res.roundtrip_summary["express_schema_validation_errors"] == 0
    assert res.roundtrip_summary["material_properties_matched"] == 1
    assert res.roundtrip_summary["space_boundaries_reconstructed"] == 1
    assert res.roundtrip_summary["attributes_matched"] == res.roundtrip_summary["attributes_checked"]

    # Verify exact IfcQuantityArea and IfcQuantityVolume STEP classes survived for German names
    recon = ifcopenshell.open(res.files_written["reconstructed_ifc"])
    q_by_name = {q.Name: q.is_a() for q in recon.by_type("IfcPhysicalSimpleQuantity")}
    assert q_by_name["Bruttofläche"] == "IfcQuantityArea"
    assert q_by_name["Rauminhalt"] == "IfcQuantityVolume"


def test_bidirectional_fault_injection_catches_both_directions(tmp_path: Path) -> None:
    """Prove bidirectional audit catches (1) forward IFC attribute/classification loss and (2) reverse neutral drift."""
    ifc_path = build_synthetic_house_ifc(tmp_path / "bi_fault.ifc", schema="IFC4")
    out_dir = tmp_path / "out_prep"
    res = convert_ifc(ifc_path, out_dir, ConversionConfig(profile="compact", geometry="none", roundtrip_audit=False))

    manifest = json.loads(Path(res.files_written["manifest"]).read_text(encoding="utf-8"))
    compact = json.loads(Path(res.files_written["compact_json"]).read_text(encoding="utf-8"))

    corrupted = copy.deepcopy(compact)
    for el in corrupted["elements"]:
        if el["ifc_class"] == "IfcWall":
            # Forward fault 1: drop DIN 276 classification
            el["classifications"] = []
            # Forward fault 2: alter material layer thickness (0.2 -> 0.25)
            el["materials"][0]["layer_thickness_m"] = 0.25
        if el["ifc_class"] == "IfcDoor":
            # Forward fault 3: corrupt direct Name metadata
            el["name"] = "WRONG_DOOR_NAME"

    rt = run_reverse_roundtrip_audit(
        original_ifc_path=ifc_path,
        manifest=manifest,
        compact_doc=corrupted,
        output_dir=tmp_path / "out_bi_fault",
        slug="bi_fault",
    )
    assert rt["verdict"] == "NEEDS_CONVERTER_REVIEW"
    logged = [
        json.loads(line)
        for line in Path(rt["roundtrip_errors_jsonl"]).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    cats = {e["category"] for e in logged}
    assert "classification_mismatch" in cats
    assert "material_layer_thickness_drift" in cats
    assert "attribute_drift" in cats
    assert all(e["direction"] == "forward_ifc_loss" for e in logged)


def test_reverse_direction_fault_catches_unsynced_neutral_param(tmp_path: Path) -> None:
    """Prove Direction 2 audit catches a neutral parameter (sync_to_ifc=True) whose value fails to match."""
    ifc_path = build_synthetic_house_ifc(tmp_path / "rev_fault.ifc", schema="IFC4")
    out_dir = tmp_path / "out_rev_prep"
    res = convert_ifc(ifc_path, out_dir, ConversionConfig(profile="compact", geometry="none", roundtrip_audit=False))

    manifest = json.loads(Path(res.files_written["manifest"]).read_text(encoding="utf-8"))
    compact = json.loads(Path(res.files_written["compact_json"]).read_text(encoding="utf-8"))

    # Add a neutral parameter with value=None (cannot materialize) while sync_to_ifc=True -> audit must catch it!
    for el in compact["elements"]:
        if el["ifc_class"] == "IfcWall":
            el["neutral_parameters"] = {
                "Sustainability_LCA": {
                    "GWP_Missing": {
                        "value": None,
                        "unit": "kgCO2e/m3",
                        "source": "neutral_injected",
                        "sync_to_ifc": True,
                        "ifc_pset_target": "Sustainability_LCA",
                    }
                }
            }

    rt = run_reverse_roundtrip_audit(
        original_ifc_path=ifc_path,
        manifest=manifest,
        compact_doc=compact,
        output_dir=tmp_path / "out_rev_fault",
        slug="rev_fault",
    )
    assert rt["verdict"] == "NEEDS_CONVERTER_REVIEW"
    logged = [
        json.loads(line)
        for line in Path(rt["roundtrip_errors_jsonl"]).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert any(
        e["direction"] == "reverse_neutral_loss" and e["category"] == "missing_neutral_parameter_in_reconstructed_ifc"
        for e in logged
    )
