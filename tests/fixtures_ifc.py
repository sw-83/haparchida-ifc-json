# SPDX-License-Identifier: Apache-2.0
"""Synthetic IFC2x3 & IFC4 test model builders using ifcopenshell.api (zero third-party binaries)."""

from __future__ import annotations

from pathlib import Path

import ifcopenshell
import ifcopenshell.api


def build_synthetic_house_ifc(dest: Path, schema: str = "IFC4") -> Path:
    """Create a rich, 100% synthetic multi-storey building IFC model for deterministic testing."""
    model = ifcopenshell.api.run("project.create_file", version=schema)
    if schema.upper() == "IFC2X3":
        person = ifcopenshell.api.run("owner.add_person", model, identification="tester", family_name="Test", given_name="User")
        org = ifcopenshell.api.run("owner.add_organisation", model, identification="ORG", name="Synthetic Lab")
        user = ifcopenshell.api.run("owner.add_person_and_organisation", model, person=person, organisation=org)
        app = ifcopenshell.api.run("owner.add_application", model, application_developer=org, version="0.1", application_full_name="Synthetic", application_identifier="SYN")
        ifcopenshell.api.owner.settings.get_user = lambda _ifc: user
        ifcopenshell.api.owner.settings.get_application = lambda _ifc: app

    project = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcProject", name="Synthetic House")

    # Use millimetres to verify SI normalization (length_to_meter_scale == 0.001)
    ifcopenshell.api.run(
        "unit.assign_unit",
        model,
        length={"is_metric": True, "raw": "MILLIMETRES"},
    )

    site = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcSite", name="Plot 01")
    building = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuilding", name="House A")
    storey_gf = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuildingStorey", name="Erdgeschoss")
    storey_gf.Elevation = 0.0
    storey_1f = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuildingStorey", name="Obergeschoss")
    storey_1f.Elevation = 3000.0

    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=project, products=[site])
    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=site, products=[building])
    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=building, products=[storey_gf, storey_1f])

    space = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcSpace", name="Wohnzimmer 01")
    if schema.upper() == "IFC2X3":
        space.InteriorOrExteriorSpace = "INTERNAL"
        space.CompositionType = "ELEMENT"
        site.CompositionType = "ELEMENT"
        building.CompositionType = "ELEMENT"
        storey_gf.CompositionType = "ELEMENT"
        storey_1f.CompositionType = "ELEMENT"
    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=storey_gf, products=[space])

    # Create Wall + WallType (with inherited Pset & multi-layer material)
    wall_type = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcWallType", name="AW_Beton_300")
    pset_wt = ifcopenshell.api.run("pset.add_pset", model, product=wall_type, name="Pset_WallCommon")
    ifcopenshell.api.run(
        "pset.edit_pset",
        model,
        pset=pset_wt,
        properties={"IsExternal": True, "LoadBearing": True, "FireRating": "F90"},
    )

    wall = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcWall", name="Wall_North_01")
    ifcopenshell.api.run("spatial.assign_container", model, relating_structure=storey_gf, products=[wall])
    ifcopenshell.api.run("type.assign_type", model, related_objects=[wall], relating_type=wall_type)

    # Direct Pset override + direct Quantity set on the wall instance
    pset_w = ifcopenshell.api.run("pset.add_pset", model, product=wall, name="Pset_WallCommon")
    ifcopenshell.api.run("pset.edit_pset", model, pset=pset_w, properties={"Reference": "W-N-01"})
    qto_w = ifcopenshell.api.run("pset.add_qto", model, product=wall, name="Qto_WallBaseQuantities")
    ifcopenshell.api.run("pset.edit_qto", model, qto=qto_w, properties={"Length": 5000.0, "Height": 3000.0})

    # Material layer set on wall
    mat_set = ifcopenshell.api.run("material.add_material_set", model, name="Exterior_Wall_Layers", set_type="IfcMaterialLayerSet")
    mat_conc = ifcopenshell.api.run("material.add_material", model, name="Reinforced Concrete")
    mat_ins = ifcopenshell.api.run("material.add_material", model, name="Mineral Wool")
    layer1 = ifcopenshell.api.run("material.add_layer", model, layer_set=mat_set, material=mat_conc)
    ifcopenshell.api.run("material.edit_layer", model, layer=layer1, attributes={"LayerThickness": 200.0})
    layer2 = ifcopenshell.api.run("material.add_layer", model, layer_set=mat_set, material=mat_ins)
    ifcopenshell.api.run("material.edit_layer", model, layer=layer2, attributes={"LayerThickness": 100.0})
    ifcopenshell.api.run("material.assign_material", model, products=[wall], material=mat_set)

    # Opening + Door (tests IfcRelVoidsElement + IfcRelFillsElement -> hosted_by)
    opening = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcOpeningElement", name="Op_Door_01")
    model.create_entity(
        "IfcRelVoidsElement",
        GlobalId=ifcopenshell.guid.new(),
        RelatingBuildingElement=wall,
        RelatedOpeningElement=opening,
    )
    door = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcDoor", name="Tür_EG_01")
    ifcopenshell.api.run("spatial.assign_container", model, relating_structure=storey_gf, products=[door])
    model.create_entity(
        "IfcRelFillsElement",
        GlobalId=ifcopenshell.guid.new(),
        RelatingOpeningElement=opening,
        RelatedBuildingElement=door,
    )
    pset_d = ifcopenshell.api.run("pset.add_pset", model, product=door, name="Pset_DoorCommon")
    ifcopenshell.api.run("pset.edit_pset", model, pset=pset_d, properties={"FireRating": "T30", "IsExternal": True})

    # Slab on upper storey
    slab = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcSlab", name="Decke_OG_01")
    ifcopenshell.api.run("spatial.assign_container", model, relating_structure=storey_1f, products=[slab])

    # Uncontained orphan element to verify audit warning detection
    _orphan = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuildingElementProxy", name="Orphan_Proxy")

    # System grouping
    sys_hvac = ifcopenshell.api.run("system.add_system", model, ifc_class="IfcSystem")
    sys_hvac.Name = "HVAC_Main"
    ifcopenshell.api.run("system.assign_system", model, products=[door], system=sys_hvac)

    # Classification
    clf = ifcopenshell.api.run("classification.add_classification", model, classification="DIN 276")
    ifcopenshell.api.run(
        "classification.add_reference",
        model,
        products=[wall],
        identification="331",
        name="Tragende Außenwände",
        classification=clf,
    )

    dest.parent.mkdir(parents=True, exist_ok=True)
    model.write(str(dest))
    return dest
