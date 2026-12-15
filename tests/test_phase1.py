# SPDX-License-Identifier: Apache-2.0
"""Test suite: parser, dual JSON profiles, cross-comparison, coverage, determinism."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from ifc_json import ConversionConfig, convert_ifc
from ifc_json.cli import main as cli_main
from tests.fixtures_ifc import build_synthetic_house_ifc


@pytest.mark.parametrize("schema", ["IFC4", "IFC2X3"])
def test_dual_json_conversion_and_parity(tmp_path: Path, schema: str) -> None:
    ifc_path = build_synthetic_house_ifc(tmp_path / f"house_{schema.lower()}.ifc", schema=schema)
    out_dir = tmp_path / f"out_{schema.lower()}"

    res = convert_ifc(ifc_path, out_dir, ConversionConfig(profile="all", geometry="none", compare=True))

    assert res.schema == schema
    assert res.audit_summary["coverage_conserved"] is True
    assert res.audit_summary["geometry_mode"] == "none"
    assert res.audit_summary["bbox_computed"] == 0

    # All expected files exist
    for key in ("manifest", "compact_json", "light_ifcjson", "strict_ifcjson", "comparison_diff_json", "comparison_diff_md"):
        assert key in res.files_written
        assert Path(res.files_written[key]).is_file()

    manifest = json.loads(Path(res.files_written["manifest"]).read_text(encoding="utf-8"))
    compact = json.loads(Path(res.files_written["compact_json"]).read_text(encoding="utf-8"))
    diff = json.loads(Path(res.files_written["comparison_diff_json"]).read_text(encoding="utf-8"))

    # Unit normalization: mm -> 0.001 m
    assert manifest["units"]["length_to_meter_scale"] == pytest.approx(0.001, rel=1e-6)

    # Spatial tree & uncontained orphan warning
    assert len(manifest["spatial_tree"]) == 1
    warn_codes = {w["code"] for w in manifest["audit"]["warnings"]}
    assert "uncontained_element" in warn_codes

    # Find wall and verify direct + type_inherited property provenance + material layers + classification
    walls = [e for e in compact["elements"] if e["ifc_class"] == "IfcWall"]
    assert len(walls) == 1
    wall = walls[0]
    assert wall["storey"] == "Erdgeschoss"
    ref_slot = wall["properties"]["Pset_WallCommon"]["Reference"]
    assert (ref_slot["value"], ref_slot["source"]) == ("W-N-01", "direct")
    assert wall["properties"]["Pset_WallCommon"]["FireRating"] == {"value": "F90", "source": "type_inherited"}
    assert wall["quantities"]["Qto_WallBaseQuantities"]["Length"]["value"] == pytest.approx(5000.0)
    assert len(wall["materials"]) == 2
    assert wall["materials"][0]["layer_thickness_m"] == pytest.approx(0.2)
    assert wall["materials"][1]["layer_thickness_m"] == pytest.approx(0.1)
    assert any(c.get("code") == "331" for c in wall["classifications"])

    # Find door and verify void/fill hosted_by relation + German umlaut preservation
    doors = [e for e in compact["elements"] if e["ifc_class"] == "IfcDoor"]
    assert len(doors) == 1
    door = doors[0]
    assert door["name"] == "Tür_EG_01"
    assert door["relations"]["hosted_by"] == wall["global_id"]
    assert "fills_opening" in door["relations"]
    assert any(g["name"] == "HVAC_Main" for g in door["relations"].get("groups", []))

    # Cross-comparison parity: 100% property match, 0 errors on clean synthetic model
    assert diff["summary"]["properties_checked"] >= 6
    assert diff["summary"]["property_match_rate"] == pytest.approx(1.0)
    assert diff["summary"]["severity_counts"]["error"] == 0

    # Verify Markdown report YAML frontmatter is valid YAML 1.2
    md_text = Path(res.files_written["comparison_diff_md"]).read_text(encoding="utf-8")
    fm = md_text.split("---", 2)[1]
    parsed_fm = yaml.safe_load(fm)
    assert parsed_fm["total_diffs"] == 0


def test_determinism_across_runs(tmp_path: Path) -> None:
    ifc_path = build_synthetic_house_ifc(tmp_path / "det.ifc", schema="IFC4")
    out1 = tmp_path / "run1"
    out2 = tmp_path / "run2"

    convert_ifc(ifc_path, out1, ConversionConfig(profile="all", geometry="none"))
    convert_ifc(ifc_path, out2, ConversionConfig(profile="all", geometry="none"))

    for fname in ("00_manifest.json", "det.compact.json", "det.ifcjson.light.json", "det.comparison_diff.json"):
        assert (out1 / fname).read_text(encoding="utf-8") == (out2 / fname).read_text(encoding="utf-8")


def test_cli_json_output(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ifc_path = build_synthetic_house_ifc(tmp_path / "cli_house.ifc", schema="IFC4")
    out_dir = tmp_path / "cli_out"
    rc = cli_main([str(ifc_path), "-o", str(out_dir), "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema"] == "IFC4"
    assert payload["comparison_summary"]["total_diffs"] == 0
