# SPDX-License-Identifier: Apache-2.0
"""Tests: --context non-destructive feedback loop in haparchida-ifc-json."""

from __future__ import annotations

import json
from pathlib import Path

from ifc_json.contract import card_check
from ifc_json.models import ConversionConfig
from ifc_json.pipeline import convert_ifc


def test_ifc_context_feedback_non_destructive(tmp_path: Path) -> None:
    import ifcopenshell.api

    ifc_path = tmp_path / "PRJ01-ARC-B1-ZZ-M3-A-0001_C01.ifc"
    model = ifcopenshell.api.run("project.create_file", version="IFC4")
    proj = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcProject", name="PRJ01")
    ifcopenshell.api.run("unit.assign_unit", model)
    site = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcSite", name="Site")
    bldg = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuilding", name="B1")
    storey = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuildingStorey", name="EG")
    storey.Elevation = 0.0
    ifcopenshell.api.run("aggregate.assign_object", model, products=[site], relating_object=proj)
    ifcopenshell.api.run("aggregate.assign_object", model, products=[bldg], relating_object=site)
    ifcopenshell.api.run("aggregate.assign_object", model, products=[storey], relating_object=bldg)
    model.write(str(ifc_path))

    reg_path = tmp_path / "registry.json"
    reg_path.write_text(
        json.dumps({
            "schema": "haparchida.registry/1",
            "producer": {
                "tool": "haparchida-aec-orchestrator",
                "version": "0.1.0",
                "schema": "haparchida.registry/1",
                "generated_at": "2026-11-18T12:00:00Z",
            },
            "entities": [
                {
                    "key": "container:PRJ01-ARC-B1-ZZ-M3-A-0001",
                    "type": "container",
                    "resolved": {
                        "status": {"value": "published", "state": "agreed", "confidence": "high"},
                        "phase": {"value": "Construction", "state": "single_source", "confidence": "high"},
                    },
                    "links": [{"filename": ifc_path.name, "tier": "T1", "confidence": "exact"}],
                },
                {
                    "key": "storey:00",
                    "type": "storey",
                    "resolved": {
                        "storey.global_id": {"value": storey.GlobalId, "state": "single_source", "confidence": "exact"},
                        "level_code": {"value": "00", "state": "agreed", "confidence": "high"},
                    },
                    "links": [],
                },
            ],
            "open_questions": [
                {
                    "id": "Q-abcdef12",
                    "kind": "georeferencing_mismatch",
                    "subject": "site:project",
                    "key": "geo.crs_epsg",
                    "title": "CRS mismatch",
                }
            ],
        }),
        encoding="utf-8",
    )

    cfg = ConversionConfig(
        profile="compact",
        markdown=False,
        rag_chunks=False,
        graph=False,
        roundtrip_audit=False,
        generated_at="2026-11-18T12:00:00Z",
        context_file=reg_path,
    )
    res = convert_ifc(ifc_path, tmp_path / "out", cfg)
    manifest = json.loads(Path(res.files_written["manifest"]).read_text(encoding="utf-8"))
    assert any(f["key"] == "status" and f["value"] == "published" for f in manifest["context_fills"])
    assert any(f["key"] == "level_code" and f["value"] == "00" for f in manifest["context_fills"])
    assert len(manifest["cross_checks"]) == 1

    card = json.loads(Path(res.files_written["card_json"]).read_text(encoding="utf-8"))
    assert card_check.validate_card(card) == []
    assert card["context"]["registry_generated_at"] == "2026-11-18T12:00:00Z"
    ctx_claims = [c for s in card["subjects"] for c in s["claims"] if c["origin"] == "context"]
    assert any(c["key"] == "status" and c["value"] == "published" for c in ctx_claims)
