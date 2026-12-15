# SPDX-License-Identifier: Apache-2.0
"""Data models and configuration for haparchida-ifc-json."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class ConversionConfig:
    """Configuration controlling IFC-to-JSON conversion and cross-comparison."""

    profile: str = "all"  # "all" | "compact" | "light" | "strict"
    geometry: str = "none"  # "none" | "placement" | "bbox"
    max_bbox_elements: int = 500  # Safety cap when geometry == "bbox"
    strict_include_geometry: bool = False  # If True, strict ifcJSON includes raw geometry entities
    compare: bool = True  # Run compact vs light vs strict cross-comparison
    slice_storeys: bool = True  # Always slice compact JSON by building storey
    markdown: bool = True  # Emit structured Markdown Atlas (overview + storeys + disciplines + schedules)
    rag_chunks: bool = True  # Emit RAG-ready <slug>.chunks.jsonl
    max_chunk_tokens: int = 800  # Token budget per RAG chunk
    graph: bool = True  # Emit zero-DB BOT-aligned _graph/nodes.csv & edges.csv
    roundtrip_audit: bool = True  # Reconstruct IFC from JSON and audit bidirectionally
    params_file: Path | None = None  # Optional vendor-neutral parameter sidecar (.json/.yaml/.csv)
    scope: str = "building"  # "building" (default); future: "urban"
    generated_at: str | None = None  # Optional RFC 3339 UTC timestamp (or SOURCE_DATE_EPOCH)
    context_file: Path | None = None  # Optional haparchida.registry/1 file for --context feedback loop


@dataclass
class ConversionResult:
    """Summary of outputs produced by a single IFC conversion run."""

    source_path: Path
    output_dir: Path
    schema: str
    total_step_entities: int
    semantic_element_count: int
    elapsed_seconds: float
    files_written: dict[str, str] = field(default_factory=dict)
    audit_summary: dict[str, Any] = field(default_factory=dict)
    comparison_summary: dict[str, Any] = field(default_factory=dict)
    roundtrip_summary: dict[str, Any] = field(default_factory=dict)
