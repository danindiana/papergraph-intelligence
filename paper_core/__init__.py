"""Shared core library for Paper Processor ingestion scripts.

Provides a single source of truth for extraction prompts (with epistemic &
bibliographic metadata), sliding-window chunking, Graphviz diagram parsing and
rendering, and Neo4j importer dispatch — eliminating duplication across
paper_proc_smrtevict.py, paper_processor.py, paper_processor_dir.py, and
vram_resident_processor.py.
"""

from paper_core.chunking import build_chunks, map_reduce_chunks
from paper_core.diagrams import ensure_neon_black, parse_diagrams, render_dot
from paper_core.prompts import DIAGRAM_PROMPT, PROMPTS

__all__ = [
    "DIAGRAM_PROMPT",
    "PROMPTS",
    "build_chunks",
    "ensure_neon_black",
    "map_reduce_chunks",
    "parse_diagrams",
    "render_dot",
]
