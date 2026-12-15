# SPDX-License-Identifier: Apache-2.0
"""Which IFC objects the compact JSON holds: one definition for the parser and the comparison.

Compact JSON follows the IFC object structure, so no object class is left out:

- the project (`IfcProject`);
- every `IfcProduct`: spatial elements, building and MEP elements, ports, annotations, grids, proxies;
- every `IfcGroup`: systems, zones, assets;
- every `IfcTypeObject`.

Relationships (`IfcRel*`) and property definitions are not objects of their own: they appear as
the `relations`, `properties` and `quantities` of the objects they connect.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any

COMPACT_ROOTS = ("IfcProject", "IfcProduct", "IfcGroup", "IfcTypeObject")
_SCHEMA_ALIASES = {"IFC4X3": "IFC4X3_ADD2"}


def compact_entities(model: Any) -> list[Any]:
    """All objects of the compact scope, each once, in a stable order (class, GlobalId, STEP id)."""
    seen: set[int] = set()
    out: list[Any] = []
    for root in COMPACT_ROOTS:
        try:
            found = model.by_type(root)
        except RuntimeError:  # class not in this schema
            continue
        for ent in found:
            if ent.id() not in seen:
                seen.add(ent.id())
                out.append(ent)
    out.sort(key=lambda e: (e.is_a(), str(getattr(e, "GlobalId", "") or ""), e.id()))
    return out


@lru_cache(maxsize=4096)
def is_compact_class(ifc_class: str, schema: str | None) -> bool:
    """True when objects of `ifc_class` belong in compact JSON (subtype test against the IFC schema)."""
    if not ifc_class or ifc_class.startswith("IfcRel"):
        return False
    decl = _declaration(ifc_class, schema)
    if decl is None:
        return _heuristic(ifc_class)
    while decl is not None:
        if decl.name() in COMPACT_ROOTS:
            return True
        decl = decl.supertype()
    return False


def _declaration(ifc_class: str, schema: str | None) -> Any | None:
    try:
        import ifcopenshell.ifcopenshell_wrapper as wrapper
    except ImportError:
        return None
    for name in (str(schema or "").upper(), _SCHEMA_ALIASES.get(str(schema or "").upper(), "")):
        if not name:
            continue
        try:
            return wrapper.schema_by_name(name).declaration_by_name(ifc_class).as_entity()
        except (RuntimeError, AttributeError, IndexError):
            continue
    return None


def _heuristic(ifc_class: str) -> bool:
    """Fallback when the schema is unknown. Only `IfcRoot` objects (with a GlobalId) are tested here:
    objects, relationships and property definitions; the last two are not compact objects."""
    if ifc_class.endswith("Properties") or ifc_class.endswith("Template"):
        return False
    return not ifc_class.startswith(("IfcProperty", "IfcElementQuantity", "IfcQuantity", "IfcPreDefined"))
