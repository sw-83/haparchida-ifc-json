# SPDX-License-Identifier: Apache-2.0
"""Tests for Reverse Checking & Audit Process (JSON -> Reconstructed IFC -> Diff vs. Original IFC)."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
import yaml

from ifc_json import ConversionConfig, convert_ifc
from ifc_json.roundtrip import run_reverse_roundtrip_audit
from tests.fixtures_ifc import build_synthetic_house_ifc


@pytest.mark.parametrize("schema", ["IFC4", "IFC2X3"])
def test_reverse_roundtrip_lossless_on_synthetic(tmp_path: Path, schema: str) -> None:
    ifc_path = build_synthetic_house_ifc(tmp_path / f"rt_{schema.lower()}.ifc", schema=schema)
    out_dir = tmp_path / f"out_rt_{schema.lower()}"

    res = convert_ifc(ifc_path, out_dir, ConversionConfig(profile="all", geometry="none", roundtrip_audit=True))

    assert Path(res.files_written["reconstructed_ifc"]).is_file()
    assert Path(res.files_written["roundtrip_audit_json"]).is_file()
    assert Path(res.files_written["roundtrip_audit_md"]).is_file()
    assert Path(res.files_written["roundtrip_errors_jsonl"]).is_file()

    assert res.roundtrip_summary["verdict"] == "PASS_SEMANTIC_LOSSLESS"
    assert res.roundtrip_summary["entity_match_rate"] == pytest.approx(1.0)
    assert res.roundtrip_summary["containment_match_rate"] == pytest.approx(1.0)
    assert res.roundtrip_summary["property_match_rate"] == pytest.approx(1.0)
    assert res.roundtrip_summary["material_match_rate"] == pytest.approx(1.0)
    assert res.roundtrip_summary["total_errors_recorded"] == 0

    # Verify Markdown audit frontmatter is valid YAML 1.2
    md_text = Path(res.files_written["roundtrip_audit_md"]).read_text(encoding="utf-8")
    fm = yaml.safe_load(md_text.split("---", 2)[1])
    assert fm["verdict"] == "PASS_SEMANTIC_LOSSLESS"


def test_reverse_roundtrip_fault_injection_catches_and_logs_errors(tmp_path: Path) -> None:
    """Deliberately corrupt converted JSON and prove reverse audit catches, diagnoses, and logs every error."""
    ifc_path = build_synthetic_house_ifc(tmp_path / "fault.ifc", schema="IFC4")
    out_dir = tmp_path / "out_fault"
    res = convert_ifc(ifc_path, out_dir, ConversionConfig(profile="compact", geometry="none", roundtrip_audit=False))

    manifest = json.loads(Path(res.files_written["manifest"]).read_text(encoding="utf-8"))
    compact = json.loads(Path(res.files_written["compact_json"]).read_text(encoding="utf-8"))

    # Inject 2 synthetic converter bugs into compact JSON:
    # (1) Corrupt Door FireRating from "T30" -> "T90"
    # (2) Drop the Slab element entirely
    corrupted = copy.deepcopy(compact)
    kept = []
    for el in corrupted["elements"]:
        if el["ifc_class"] == "IfcSlab":
            continue
        if el["ifc_class"] == "IfcDoor":
            el["properties"]["Pset_DoorCommon"]["FireRating"]["value"] = "T90"
        kept.append(el)
    corrupted["elements"] = kept

    rt = run_reverse_roundtrip_audit(
        original_ifc_path=ifc_path,
        manifest=manifest,
        compact_doc=corrupted,
        output_dir=tmp_path / "out_fault_audit",
        slug="fault",
    )

    assert rt["verdict"] == "NEEDS_CONVERTER_REVIEW"
    assert rt["summary"]["total_errors_recorded"] >= 2

    logged = [
        json.loads(line)
        for line in Path(rt["roundtrip_errors_jsonl"]).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    categories = {e["category"] for e in logged}
    assert "missing_entity_after_roundtrip" in categories
    assert "property_value_drift" in categories
    assert all(e["stage_to_review"] and e["diagnosis"] and e["llm_review_prompt"] for e in logged)
