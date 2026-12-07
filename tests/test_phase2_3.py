# SPDX-License-Identifier: Apache-2.0
"""Phase 2 & 3 tests: storey slicing, discipline (Fachplaner) Markdown, RAG chunks, and BOT CSV graph."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import yaml

from ifc_json import ConversionConfig, convert_ifc
from tests.fixtures_ifc import build_synthetic_house_ifc


def test_storey_slicing_and_element_conservation(tmp_path: Path) -> None:
    ifc_path = build_synthetic_house_ifc(tmp_path / "sliced_house.ifc", schema="IFC4")
    out_dir = tmp_path / "out_sliced"
    res = convert_ifc(ifc_path, out_dir, ConversionConfig(profile="all", geometry="none"))

    manifest = json.loads(Path(res.files_written["manifest"]).read_text(encoding="utf-8"))
    compact = json.loads(Path(res.files_written["compact_json"]).read_text(encoding="utf-8"))

    slices_dir = out_dir / "storeys_json"
    assert slices_dir.is_dir()
    slice_files = sorted(slices_dir.glob("*.json"))
    assert len(slice_files) >= 3  # Erdgeschoss, Obergeschoss, Model-Wide & Unassigned

    # Verify 100% element conservation across storey slices
    total_in_slices = 0
    for sf in slice_files:
        data = json.loads(sf.read_text(encoding="utf-8"))
        total_in_slices += data["element_count"]
    assert total_in_slices == compact["element_count"]
    assert manifest["storey_slices"]["slice_count"] == len(slice_files)


def test_markdown_atlas_storeys_and_disciplines(tmp_path: Path) -> None:
    ifc_path = build_synthetic_house_ifc(tmp_path / "atlas_house.ifc", schema="IFC4")
    out_dir = tmp_path / "out_atlas"
    convert_ifc(ifc_path, out_dir, ConversionConfig(profile="all", geometry="none"))

    # Check Overview + Storeys + All 5 Disciplines + Material Passport exist
    assert (out_dir / "00_Model_Overview.md").is_file()
    assert (out_dir / "storeys" / "01_Erdgeschoss.md").is_file()
    assert (out_dir / "storeys" / "02_Obergeschoss.md").is_file()
    assert (out_dir / "disciplines" / "01_Architecture_Architektur.md").is_file()
    assert (out_dir / "disciplines" / "02_Structural_Tragwerksplanung.md").is_file()
    assert (out_dir / "disciplines" / "03_MEP_TGA.md").is_file()
    assert (out_dir / "disciplines" / "04_Interior_Furniture_Moebel.md").is_file()
    assert (out_dir / "disciplines" / "05_Site_Proxy_Other_Sonstiges.md").is_file()
    assert (out_dir / "schedules" / "spaces.csv").is_file()
    assert (out_dir / "schedules" / "elements_summary.csv").is_file()
    assert (out_dir / "schedules" / "materials_passport.md").is_file()

    # Every generated Markdown file must have valid YAML 1.2 frontmatter
    md_files = list(out_dir.rglob("*.md"))
    assert len(md_files) >= 10
    for mf in md_files:
        text = mf.read_text(encoding="utf-8")
        assert text.startswith("---\n"), f"{mf.name} missing YAML frontmatter"
        fm = text.split("---", 2)[1]
        parsed = yaml.safe_load(fm)
        assert isinstance(parsed, dict)

    # Overview has Mermaid spatial diagram & Not Converted section
    overview_text = (out_dir / "00_Model_Overview.md").read_text(encoding="utf-8")
    assert "```mermaid" in overview_text
    assert "Not Converted / Abstracted" in overview_text

    # Load-bearing wall appears in BOTH Architecture & Structural (Tragwerksplanung)
    arch_text = (out_dir / "disciplines" / "01_Architecture_Architektur.md").read_text(encoding="utf-8")
    struct_text = (out_dir / "disciplines" / "02_Structural_Tragwerksplanung.md").read_text(encoding="utf-8")
    mep_text = (out_dir / "disciplines" / "03_MEP_TGA.md").read_text(encoding="utf-8")
    assert "AW_Beton_300" in arch_text
    assert "AW_Beton_300" in struct_text
    assert "IfcSystem" in mep_text


def test_rag_chunks_and_bot_graph_csv(tmp_path: Path) -> None:
    ifc_path = build_synthetic_house_ifc(tmp_path / "rag_graph.ifc", schema="IFC4")
    out_dir = tmp_path / "out_rag_graph"
    res = convert_ifc(ifc_path, out_dir, ConversionConfig(profile="all", geometry="none"))

    # RAG chunks
    chunks_path = Path(res.files_written["chunks_jsonl"])
    chunks = [json.loads(line) for line in chunks_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    chunk_types = {c["chunk_type"] for c in chunks}
    assert {"manifest", "discipline_overview", "storey_overview", "space", "element_group"}.issubset(chunk_types)
    assert all(c["token_estimate"] > 0 and c["md_file"] for c in chunks)

    # BOT CSV graph
    nodes_csv = Path(res.files_written["graph_nodes_csv"])
    edges_csv = Path(res.files_written["graph_edges_csv"])
    with nodes_csv.open(encoding="utf-8") as f:
        nodes = list(csv.DictReader(f))
    with edges_csv.open(encoding="utf-8") as f:
        edges = list(csv.DictReader(f))

    assert len(nodes) >= 10
    relations = {e["relation"] for e in edges}
    for expected_rel in ("AGGREGATES", "CONTAINS", "VOIDS", "FILLS", "HOSTED_BY", "HAS_TYPE", "HAS_MATERIAL", "IN_SYSTEM", "CLASSIFIED_AS"):
        assert expected_rel in relations, f"Missing expected graph relation {expected_rel}"
