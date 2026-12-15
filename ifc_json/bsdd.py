# SPDX-License-Identifier: Apache-2.0
"""Deterministic buildingSMART Data Dictionary (bSDD) URI mapper for European AEC classification systems.

Maps common European and international classification systems (Uniclass 2015, DIN 276,
CCI, NL-SfB, eBKP-H, OmniClass, MasterFormat, UniFormat) to canonical bSDD dictionary
URIs (`https://identifier.buildingsmart.org/uri/...`). Purely additive and offline-first.
"""

from __future__ import annotations

import re
import urllib.parse
from typing import Any

# Canonical bSDD dictionary base URIs (buildingSMART Data Dictionary public namespace).
BSDD_DOMAINS: dict[str, dict[str, str]] = {
    "uniclass": {
        "domain": "nbs/uniclass2015",
        "base_uri": "https://identifier.buildingsmart.org/uri/nbs/uniclass2015/class/",
        "standard": "Uniclass 2015 (UK / ISO 12006-2)",
    },
    "din276": {
        "domain": "din/din276",
        "base_uri": "https://identifier.buildingsmart.org/uri/din/din276/class/",
        "standard": "DIN 276 (DE)",
    },
    "din277": {
        "domain": "din/din277",
        "base_uri": "https://identifier.buildingsmart.org/uri/din/din277/class/",
        "standard": "DIN 277 (DE)",
    },
    "cci": {
        "domain": "cci/cci",
        "base_uri": "https://identifier.buildingsmart.org/uri/cci/cci/class/",
        "standard": "Construction Classification International (EU / ISO 81346-12)",
    },
    "nlsfb": {
        "domain": "digigo/nlsfb",
        "base_uri": "https://identifier.buildingsmart.org/uri/digigo/nlsfb/class/",
        "standard": "NL-SfB (NL)",
    },
    "ebkph": {
        "domain": "crb/ebkp-h",
        "base_uri": "https://identifier.buildingsmart.org/uri/crb/ebkp-h/class/",
        "standard": "eBKP-H (CH / SN 506 511)",
    },
    "omniclass": {
        "domain": "csi/omniclass",
        "base_uri": "https://identifier.buildingsmart.org/uri/csi/omniclass/class/",
        "standard": "OmniClass (ISO 12006-2)",
    },
    "uniformat": {
        "domain": "csi/uniformat",
        "base_uri": "https://identifier.buildingsmart.org/uri/csi/uniformat/class/",
        "standard": "UniFormat",
    },
    "masterformat": {
        "domain": "csi/masterformat",
        "base_uri": "https://identifier.buildingsmart.org/uri/csi/masterformat/class/",
        "standard": "MasterFormat",
    },
}

_SYSTEM_ALIASES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\buniclass\b", re.I), "uniclass"),
    (re.compile(r"\bdin\s*276\b", re.I), "din276"),
    (re.compile(r"\bdin\s*277\b", re.I), "din277"),
    (re.compile(r"\b(cci|iso\s*81346)\b", re.I), "cci"),
    (re.compile(r"\b(nl[\s\-_]*sfb|sfb)\b", re.I), "nlsfb"),
    (re.compile(r"\b(ebkp[\s\-_]*h|sn\s*506\s*511|bkp)\b", re.I), "ebkph"),
    (re.compile(r"\bomniclass\b", re.I), "omniclass"),
    (re.compile(r"\buniformat\b", re.I), "uniformat"),
    (re.compile(r"\bmasterformat\b", re.I), "masterformat"),
)

_UNICLASS_CODE_RE = re.compile(r"^(?:Ac|Co|EF|En|FI|PM|Pr|Ro|SL|Ss|TE|Zz)_\d{2}(?:_\d{2}){0,3}$")


def resolve_bsdd_uri(system: str | None, code: str | None, location: str | None = None) -> tuple[str | None, str | None]:
    """Return `(bsdd_uri, bsdd_domain)` for a classification reference, or `(None, None)` if unrecognized."""
    loc = str(location or "").strip()
    if loc.startswith("https://identifier.buildingsmart.org/uri/") or loc.startswith("http://identifier.buildingsmart.org/uri/"):
        norm = loc.replace("http://", "https://", 1)
        parts = [p for p in norm.split("/uri/", 1)[1].split("/") if p]
        domain = "/".join(parts[:2]) if len(parts) >= 2 else (parts[0] if parts else "buildingsmart")
        return norm, domain

    code_s = str(code or "").strip()
    if not code_s:
        return None, None

    sys_s = str(system or "").strip()
    key: str | None = None
    for pat, domain_key in _SYSTEM_ALIASES:
        if pat.search(sys_s):
            key = domain_key
            break
    if key is None and _UNICLASS_CODE_RE.match(code_s):
        key = "uniclass"
    if key is None:
        return None, None

    meta = BSDD_DOMAINS[key]
    encoded = urllib.parse.quote(code_s.replace(" ", "_"), safe="._-")
    return meta["base_uri"] + encoded, meta["domain"]


def enrich_classification(entry: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of a classification dict enriched with `bsdd_uri` and `bsdd_domain` when resolvable."""
    out = dict(entry)
    uri, domain = resolve_bsdd_uri(out.get("system"), out.get("code"), out.get("location"))
    if uri:
        out["bsdd_uri"] = uri
        out["bsdd_domain"] = domain
    return out
