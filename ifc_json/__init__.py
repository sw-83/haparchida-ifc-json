# SPDX-License-Identifier: Apache-2.0
"""haparchida-ifc-json: Local-first IFC to AI-readable JSON & comparison refinery."""

from __future__ import annotations

__version__ = "0.2.0"

from .models import ConversionConfig, ConversionResult
from .neutral_params import apply_neutral_parameters, load_neutral_param_rules
from .pipeline import convert_ifc

__all__ = [
    "__version__",
    "ConversionConfig",
    "ConversionResult",
    "convert_ifc",
    "load_neutral_param_rules",
    "apply_neutral_parameters",
]
