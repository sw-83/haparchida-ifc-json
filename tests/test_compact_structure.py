# SPDX-License-Identifier: Apache-2.0
"""Compact JSON keeps the IFC structure (2026-12-13 decisions).

- Every object class is kept: ports, types, groups as well as building elements.
- Every schema attribute is written; unset attributes are null; references are stubs.
- Property sets that share a name on one object are kept apart and flagged, never merged.
- The comparison against strict ifcJSON applies the same rules, so it reports no false diffs.
"""

from __future__ import annotations

import json
from pathlib import Path

import ifcopenshell
import ifcopenshell.api
import ifcopenshell.guid
import pytest

from ifc_json import ConversionConfig, convert_ifc


def _mep_model(schema: str) -> tuple[ifcopenshell.file, dict[str, object]]:
    model = ifcopenshell.api.run("project.create_file", version=schema)
    if schema == "IFC2X3":
        person = ifcopenshell.api.run("owner.add_person", model, identification="t", family_name="T", given_name="U")
        org = ifcopenshell.api.run("owner.add_organisation", model, identification="O", name="Lab")
        user = ifcopenshell.api.run("owner.add_person_and_organisation", model, person=person, organisation=org)
        app = ifcopenshell.api.run("owner.add_application", model, application_developer=org, version="0.1",
                                   application_full_name="Synthetic", application_identifier="SYN")
        ifcopenshell.api.owner.settings.get_user = lambda _ifc: user
        ifcopenshell.api.owner.settings.get_application = lambda _ifc: app
    project = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcProject", name="MEP Test")
    ifcopenshell.api.run("unit.assign_unit", model, length={"is_metric": True, "raw": "MILLIMETRES"})
    site = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcSite", name="Site")
    building = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuilding", name="Building")
    storey = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuildingStorey", name="Level 0")
    storey.Elevation = 0.0
    for obj in (site, building, storey):
        obj.CompositionType = "ELEMENT"
    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=project, products=[site])
    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=site, products=[building])
    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=building, products=[storey])

    seg_class = "IfcFlowSegment" if schema == "IFC2X3" else "IfcPipeSegment"
    pipe_a = ifcopenshell.api.run("root.create_entity", model, ifc_class=seg_class, name="Pipe A")
    pipe_b = ifcopenshell.api.run("root.create_entity", model, ifc_class=seg_class, name="Pipe B")
    ifcopenshell.api.run("spatial.assign_container", model, relating_structure=storey, products=[pipe_a, pipe_b])
    pipe_type = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcPipeSegmentType", name="DN50")
    pipe_type.PredefinedType = "RIGIDSEGMENT"
    pipe_type.RepresentationMaps = ()  # an empty list, as Revit 2013 writes it
    ifcopenshell.api.run("type.assign_type", model, related_objects=[pipe_a, pipe_b], relating_type=pipe_type)

    # One port on each pipe, the two ports connected to each other
    port_a = model.create_entity("IfcDistributionPort", GlobalId=ifcopenshell.guid.new(), Name="A-out",
                                 FlowDirection="SOURCE")
    port_b = model.create_entity("IfcDistributionPort", GlobalId=ifcopenshell.guid.new(), Name="B-in",
                                 FlowDirection="SINK")
    for host, port in ((pipe_a, port_a), (pipe_b, port_b)):
        if schema == "IFC2X3":
            model.create_entity("IfcRelConnectsPortToElement", GlobalId=ifcopenshell.guid.new(),
                                RelatingPort=port, RelatedElement=host)
        else:
            model.create_entity("IfcRelNests", GlobalId=ifcopenshell.guid.new(),
                                RelatingObject=host, RelatedObjects=[port])
    model.create_entity("IfcRelConnectsPorts", GlobalId=ifcopenshell.guid.new(),
                        RelatingPort=port_a, RelatedPort=port_b)

    # Pipe B: two sets named "Identity Data" with different properties (as Revit splits instance and type values)
    for props_in in ({"Mark": "PB-1"}, {"Manufacturer": "ACME"}):
        props = [model.create_entity("IfcPropertySingleValue", Name=k, NominalValue=model.create_entity("IfcLabel", v))
                 for k, v in props_in.items()]
        pset = model.create_entity("IfcPropertySet", GlobalId=ifcopenshell.guid.new(), Name="Identity Data", HasProperties=props)
        model.create_entity("IfcRelDefinesByProperties", GlobalId=ifcopenshell.guid.new(),
                            RelatedObjects=[pipe_b], RelatingPropertyDefinition=pset)

    # Two property sets named "Mechanical" on both pipes, from two exports, with different values.
    # Written directly: pset.add_pset would reuse the first set of that name.
    psets = []
    for size in ("50", "65"):
        props = [model.create_entity("IfcPropertySingleValue", Name="Size", NominalValue=model.create_entity("IfcLabel", size)),
                 model.create_entity("IfcPropertySingleValue", Name="System",
                                     NominalValue=model.create_entity("IfcLabel", "Domestic Cold"))]
        pset = model.create_entity("IfcPropertySet", GlobalId=ifcopenshell.guid.new(), Name="Mechanical", HasProperties=props)
        # shared by both pipes through one relation, as Revit writes it
        model.create_entity("IfcRelDefinesByProperties", GlobalId=ifcopenshell.guid.new(),
                            RelatedObjects=[pipe_a, pipe_b], RelatingPropertyDefinition=pset)
        psets.append(pset)

    system = ifcopenshell.api.run("system.add_system", model, ifc_class="IfcSystem")
    system.Name = "Domestic Cold Water"
    ifcopenshell.api.run("system.assign_system", model, products=[pipe_a, pipe_b], system=system)
    return model, {"pipe_a": pipe_a, "pipe_b": pipe_b, "port_a": port_a, "port_b": port_b,
                   "type": pipe_type, "system": system, "storey": storey, "psets": psets}


def _convert(tmp_path: Path, schema: str):
    model, objs = _mep_model(schema)
    src = tmp_path / f"mep_{schema.lower()}.ifc"
    model.write(str(src))
    res = convert_ifc(src, tmp_path / "out", ConversionConfig(profile="all", geometry="none"))
    compact = json.loads(Path(res.files_written["compact_json"]).read_text(encoding="utf-8"))
    manifest = json.loads(Path(res.files_written["manifest"]).read_text(encoding="utf-8"))
    diff = json.loads(Path(res.files_written["comparison_diff_json"]).read_text(encoding="utf-8"))
    by_gid = {e["global_id"]: e for e in compact["elements"]}
    return res, compact, manifest, diff, by_gid, objs


@pytest.mark.parametrize("schema", ["IFC4", "IFC2X3"])
def test_ports_types_and_groups_are_in_compact_with_their_connections(tmp_path: Path, schema: str) -> None:
    _res, compact, _manifest, _diff, by_gid, o = _convert(tmp_path, schema)
    assert compact["format_version"] == "0.2.0"
    port_a = by_gid[o["port_a"].GlobalId]
    port_b = by_gid[o["port_b"].GlobalId]
    assert port_a["ifc_class"] == "IfcDistributionPort"
    assert port_a["relations"]["nested_in"] == o["pipe_a"].GlobalId
    assert port_a["relations"]["connected_to"] == [o["port_b"].GlobalId]
    assert port_b["relations"]["connected_to"] == [o["port_a"].GlobalId]
    assert port_a["attributes"]["FlowDirection"] == "SOURCE"
    assert by_gid[o["pipe_a"].GlobalId]["relations"]["has_ports"] == [o["port_a"].GlobalId]
    assert by_gid[o["type"].GlobalId]["ifc_class"] == "IfcPipeSegmentType"
    assert by_gid[o["system"].GlobalId]["ifc_class"] == "IfcSystem"


def test_unset_attributes_are_null_and_references_are_stubs(tmp_path: Path) -> None:
    _res, _compact, _manifest, _diff, by_gid, o = _convert(tmp_path, "IFC4")
    storey_attrs = by_gid[o["storey"].GlobalId]["attributes"]
    assert "LongName" in storey_attrs and storey_attrs["LongName"] is None
    assert storey_attrs["Elevation"] == pytest.approx(0.0)
    # Same keys for every object of one class
    pipes = [by_gid[o["pipe_a"].GlobalId], by_gid[o["pipe_b"].GlobalId]]
    assert set(pipes[0]["attributes"]) == set(pipes[1]["attributes"])
    assert "ObjectPlacement" in pipes[0]["attributes"]
    owner = pipes[0]["attributes"].get("OwnerHistory")
    if owner is not None:  # IFC4 files made by ifcopenshell.api may have none
        assert set(owner) == {"ifc_class", "global_id", "step_id"}


def test_same_name_property_sets_are_kept_apart_and_flagged(tmp_path: Path) -> None:
    _res, _compact, manifest, _diff, by_gid, o = _convert(tmp_path, "IFC4")
    pipe = by_gid[o["pipe_a"].GlobalId]
    keys = [f"Mechanical #{p.GlobalId}" for p in o["psets"]]
    assert "Mechanical" not in pipe["properties"]
    assert pipe["properties"][keys[0]]["Size"]["value"] == "50"
    assert pipe["properties"][keys[1]]["Size"]["value"] == "65"
    (note,) = pipe["duplicate_property_sets"]
    assert note["name"] == "Mechanical"
    assert sorted(note["keys"]) == sorted(keys)
    assert note["differing_properties"] == ["Size"]
    assert note["properties_in_one_copy"] == []
    assert len(note["owner_history"]) == 2
    # Copies without a shared property are kept apart too, and counted as disjoint, not as differing
    other = {d["name"]: d for d in by_gid[o["pipe_b"].GlobalId]["duplicate_property_sets"]}["Identity Data"]
    assert (other["differing_properties"], other["properties_in_one_copy"]) == ([], ["Manufacturer", "Mark"])
    assert manifest["audit"]["duplicate_property_sets"] == {
        "Identity Data": {"elements": 1, "differing_elements": 0, "disjoint_elements": 1},
        "Mechanical": {"elements": 2, "differing_elements": 2, "disjoint_elements": 0},
    }
    assert any(w.get("code") == "duplicate_pset_name" for w in manifest["audit"]["warnings"])


def test_comparison_uses_the_same_scope_and_keys(tmp_path: Path) -> None:
    _res, _compact, _manifest, diff, _by_gid, _o = _convert(tmp_path, "IFC4")
    categories = [d["category"] for d in diff["diffs"]]
    assert "missing_entity_in_compact" not in categories
    assert "value_mismatch" not in categories
    assert "missing_property" not in categories


@pytest.mark.parametrize("schema", ["IFC4", "IFC2X3"])
def test_round_trip_rebuilds_ports_and_same_name_sets(tmp_path: Path, schema: str) -> None:
    model, o = _mep_model(schema)
    src = tmp_path / "mep.ifc"
    model.write(str(src))
    res = convert_ifc(src, tmp_path / "out", ConversionConfig(profile="all", geometry="none", roundtrip_audit=True))
    s = res.roundtrip_summary
    assert s["verdict"] == "PASS_SEMANTIC_LOSSLESS"
    assert s["express_schema_validation_errors"] == 0
    assert s["total_errors_recorded"] == 0
    audit = json.loads(Path(res.files_written["roundtrip_audit_json"]).read_text(encoding="utf-8"))
    assert audit["summary"]["port_relations_reconstructed"] == 2
    assert audit["summary"]["port_connections_reconstructed"] == 1
    # The copies come back under their own name and GlobalId, not under the compact key
    rebuilt = ifcopenshell.open(res.files_written["reconstructed_ifc"])
    sets = {p.GlobalId: p.Name for p in rebuilt.by_type("IfcPropertySet") if str(p.Name).startswith("Mechanical")}
    assert sets == {p.GlobalId: "Mechanical" for p in o["psets"]}
