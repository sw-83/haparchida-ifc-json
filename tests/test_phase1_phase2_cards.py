# SPDX-License-Identifier: Apache-2.0
"""Tests: contract kit pin, --generated-at determinism, bSDD URIs, native card writer."""

from __future__ import annotations

import json
import os
from pathlib import Path

from ifc_json.bsdd import enrich_classification, resolve_bsdd_uri
from ifc_json.contract import card_check
from ifc_json.contract_pin import EXPECTED_KIT_SHA256
from ifc_json.models import ConversionConfig
from ifc_json.pipeline import convert_ifc


def test_contract_kit_intact_and_pinned() -> None:
    assert card_check.verify_kit() == []
    assert card_check.kit_hash() == EXPECTED_KIT_SHA256


def test_bsdd_uri_enrichment() -> None:
    uri, dom = resolve_bsdd_uri("Uniclass 2015", "Pr_30_59_24")
    assert uri == "https://identifier.buildingsmart.org/uri/nbs/uniclass2015/class/Pr_30_59_24"
    assert dom == "nbs/uniclass2015"

    uri_de, dom_de = resolve_bsdd_uri("DIN 276", "331")
    assert uri_de == "https://identifier.buildingsmart.org/uri/din/din276/class/331"
    assert dom_de == "din/din276"

    uri_nl, dom_nl = resolve_bsdd_uri("NL-SfB", "21.22")
    assert uri_nl == "https://identifier.buildingsmart.org/uri/digigo/nlsfb/class/21.22"
    assert dom_nl == "digigo/nlsfb"

    enriched = enrich_classification({"system": "eBKP-H", "code": "C02.01", "name": "Exterior Wall"})
    assert enriched["bsdd_uri"].endswith("/crb/ebkp-h/class/C02.01")
    assert enriched["bsdd_domain"] == "crb/ebkp-h"


def test_native_ifc_card_valid_and_deterministic(tmp_path: Path) -> None:
    import ifcopenshell.api

    ifc_path = tmp_path / "PRJ01-ARC-B1-ZZ-M3-A-0001.ifc"
    model = ifcopenshell.api.run("project.create_file", version="IFC4")
    proj = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcProject", name="PRJ01")
    ifcopenshell.api.run("unit.assign_unit", model)
    site = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcSite", name="Site")
    bldg = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuilding", name="B1")
    storey = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuildingStorey", name="EG")
    storey.Elevation = 0.0
    space = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcSpace", name="1.01")
    space.LongName = "Office"
    ifcopenshell.api.run("aggregate.assign_object", model, products=[site], relating_object=proj)
    ifcopenshell.api.run("aggregate.assign_object", model, products=[bldg], relating_object=site)
    ifcopenshell.api.run("aggregate.assign_object", model, products=[storey], relating_object=bldg)
    ifcopenshell.api.run("aggregate.assign_object", model, products=[space], relating_object=storey)
    model.write(str(ifc_path))

    fixed_ts = "2026-11-18T12:00:00Z"
    cfg = ConversionConfig(profile="compact", markdown=False, rag_chunks=False, graph=False, roundtrip_audit=False, generated_at=fixed_ts)
    res_a = convert_ifc(ifc_path, tmp_path / "out_a", cfg)
    res_b = convert_ifc(ifc_path, tmp_path / "out_b", cfg)

    card_a = Path(res_a.files_written["card_json"])
    card_b = Path(res_b.files_written["card_json"])
    assert card_a.is_file()
    assert card_a.read_bytes() == card_b.read_bytes()

    card_data = json.loads(card_a.read_text(encoding="utf-8"))
    assert card_check.validate_card(card_data) == []
    assert card_data["producer"]["tool"] == "haparchida-ifc-json"
    assert card_data["producer"]["generated_at"] == fixed_ts
    assert any(s["type"] == "space" for s in card_data["subjects"])

    compact = json.loads(Path(res_a.files_written["compact_json"]).read_text(encoding="utf-8"))
    assert compact["producer"]["tool"] == "haparchida-ifc-json"
    assert compact["ifc_schema"] == compact["schema"]


def test_source_date_epoch_determinism(tmp_path: Path) -> None:
    import ifcopenshell.api

    ifc_path = tmp_path / "epoch_model.ifc"
    model = ifcopenshell.api.run("project.create_file", version="IFC4")
    ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcProject", name="Epoch")
    ifcopenshell.api.run("unit.assign_unit", model)
    model.write(str(ifc_path))

    old = os.environ.get("SOURCE_DATE_EPOCH")
    os.environ["SOURCE_DATE_EPOCH"] = "1763467200"
    try:
        res = convert_ifc(
            ifc_path,
            tmp_path / "out",
            ConversionConfig(profile="compact", markdown=False, rag_chunks=False, graph=False, roundtrip_audit=False),
        )
    finally:
        if old is None:
            os.environ.pop("SOURCE_DATE_EPOCH", None)
        else:
            os.environ["SOURCE_DATE_EPOCH"] = old

    card_data = json.loads(Path(res.files_written["card_json"]).read_text(encoding="utf-8"))
    assert card_data["producer"]["generated_at"] == "2025-11-18T12:00:00Z"
    assert card_check.validate_card(card_data) == []
