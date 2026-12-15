# SPDX-License-Identifier: Apache-2.0
"""AEC Discipline / Building-Part (Fachplaner) classifier for IFC elements."""

from __future__ import annotations

from typing import Any

# Canonical discipline definitions (bilingual EN / DE for international & German AEC workflows)
DISCIPLINES: list[dict[str, str]] = [
    {
        "id": "architecture",
        "code": "01_Architecture_Architektur",
        "label": "Architecture / Architektur (Objektplanung)",
        "short": "Architecture",
    },
    {
        "id": "structural",
        "code": "02_Structural_Tragwerksplanung",
        "label": "Structural Engineering / Tragwerksplanung",
        "short": "Structural",
    },
    {
        "id": "mep",
        "code": "03_MEP_TGA",
        "label": "MEP / TGA (Technische Gebäudeausrüstung)",
        "short": "MEP / TGA",
    },
    {
        "id": "interior_furniture",
        "code": "04_Interior_Furniture_Moebel",
        "label": "Interior & Furniture / Möbel & Ausstattung",
        "short": "Furniture",
    },
    {
        "id": "other",
        "code": "05_Site_Proxy_Other_Sonstiges",
        "label": "Site, Proxies & Other / Außenanlagen & Sonstiges",
        "short": "Other",
    },
]

DISCIPLINE_BY_ID: dict[str, dict[str, str]] = {d["id"]: d for d in DISCIPLINES}

_ARCH_PREFIXES = (
    "IfcWall",
    "IfcDoor",
    "IfcWindow",
    "IfcCurtainWall",
    "IfcRoof",
    "IfcCovering",
    "IfcStair",
    "IfcRamp",
    "IfcRailing",
    "IfcSpace",
    "IfcOpeningElement",
    "IfcChimney",
    "IfcShadingDevice",
)

_STRUCT_PREFIXES = (
    "IfcColumn",
    "IfcBeam",
    "IfcSlab",
    "IfcFooting",
    "IfcPile",
    "IfcMember",
    "IfcPlate",
    "IfcReinforcing",
    "IfcTendon",
    "IfcStructural",
)

_MEP_PREFIXES = (
    "IfcFlow",
    "IfcDistribution",
    "IfcPipe",
    "IfcDuct",
    "IfcCable",
    "IfcAirTerminal",
    "IfcSanitaryTerminal",
    "IfcLightFixture",
    "IfcUnitaryEquipment",
    "IfcEnergyConversionDevice",
    "IfcPump",
    "IfcFan",
    "IfcBoiler",
    "IfcChiller",
    "IfcCoil",
    "IfcValve",
    "IfcSensor",
    "IfcActuator",
    "IfcController",
    "IfcAlarm",
    "IfcFireSuppression",
    "IfcElectric",
    "IfcOutlet",
    "IfcSwitchingDevice",
    "IfcSystem",
)

_FURNITURE_PREFIXES = (
    "IfcFurnishingElement",
    "IfcFurniture",
    "IfcSystemFurnitureElement",
)


def _is_load_bearing(el: dict[str, Any]) -> bool:
    """Check Pset_*Common.LoadBearing across an element's flattened properties."""
    for pset_name, pset_vals in (el.get("properties") or {}).items():
        if not isinstance(pset_vals, dict):
            continue
        lb = pset_vals.get("LoadBearing")
        if isinstance(lb, dict):
            lb = lb.get("value")
        if lb is True or (isinstance(lb, str) and lb.strip().lower() in ("true", "yes", "1", "ja")):
            return True
    return False


def classify_disciplines(el: dict[str, Any]) -> list[str]:
    """Return ordered list of discipline IDs for a compact element record.

    Elements like load-bearing walls or slabs naturally appear in both Architecture
    and Structural Engineering so neither Fachplaner misses them.
    """
    cls = str(el.get("ifc_class") or "")
    matched: list[str] = []

    if cls.startswith("IfcBuildingSystem"):
        ptype = str(el.get("predefined_type") or "").upper()
        if ptype in {"FENESTRATION", "SHADING", "OUTERSHELL", "CURTAINWALL"}:
            matched.append("architecture")
        elif ptype in {"LOADBEARING", "FOUNDATION"}:
            matched.append("structural")
        elif ptype in {"TRANSPORT", "BUILDING"}:
            matched.append("mep")
        else:
            matched.append("other")
    if cls.startswith(_MEP_PREFIXES) and not cls.startswith("IfcBuildingSystem"):
        matched.append("mep")
    if cls.startswith(_FURNITURE_PREFIXES):
        matched.append("interior_furniture")
    if cls.startswith(_STRUCT_PREFIXES):
        matched.append("structural")
    if cls.startswith(_ARCH_PREFIXES):
        if "architecture" not in matched:
            matched.insert(0, "architecture")
    # Slabs & roofs are relevant to both Architecture and Structural
    if cls.startswith("IfcSlab") and "architecture" not in matched:
        matched.insert(0, "architecture")
    if cls.startswith("IfcRoof") and "structural" not in matched and _is_load_bearing(el):
        matched.append("structural")
    # Load-bearing walls belong to Structural as well as Architecture
    if cls.startswith("IfcWall") and _is_load_bearing(el) and "structural" not in matched:
        matched.append("structural")

    if not matched:
        matched.append("other")
    return matched


def slugify(text: str, fallback: str = "unnamed") -> str:
    """Create a filesystem- and Obsidian-safe ASCII-friendly slug."""
    out = []
    for ch in (text or "").strip():
        if ch.isalnum() or ch in ("-", "_"):
            out.append(ch)
        elif ch in (" ", "/", "\\", ".", ":", "+"):
            out.append("_")
    cleaned = "_".join(part for part in "".join(out).split("_") if part)
    return cleaned[:64] if cleaned else fallback
