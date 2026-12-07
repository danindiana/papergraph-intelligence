"""Sliding-window page chunking and map-reduce summarization."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


def build_chunks(pages: list[str], window: int = 12, overlap: int = 2) -> list[str]:
    """Sliding-window chunking with overlap to preserve cross-page context."""
    if len(pages) <= window:
        return ["\n\n".join(pages)]
    chunks: list[str] = []
    i = 0
    while i < len(pages):
        end = min(i + window, len(pages))
        chunks.append("\n\n".join(pages[i:end]))
        if end == len(pages):
            break
        i += window - overlap
    return chunks


def map_reduce_chunks(
    chunks: list[str],
    backend: Any,
    model: str,
    *,
    ctx_tokens: int = 16384,
    should_stop: Callable[[], bool] | None = None,
    on_stop_exc: type[BaseException] | None = None,
) -> str:
    """Summarise each chunk, then return joined summaries as condensed context."""
    if len(chunks) == 1:
        return chunks[0]

    print(f"      ↳ Map-reduce: {len(chunks)} chunks …")
    partial: list[str] = []
    for idx, chunk in enumerate(chunks, 1):
        if should_stop is not None and should_stop():
            if on_stop_exc is not None:
                raise on_stop_exc()
            raise KeyboardInterrupt("Shutdown requested during map-reduce")
        prompt = (
            f"You are reading chunk {idx} of {len(chunks)} of an AI/ML research paper. "
            "Summarise this chunk concisely, preserving all technical details, "
            "equations, and experimental results:\n\n" + chunk[:18000]
        )
        summary = backend.call(prompt, model, ctx_tokens=ctx_tokens)
        partial.append(f"### Chunk {idx}/{len(chunks)}\n{summary}")
        print(f"        chunk {idx}/{len(chunks)} ✓")

    return "\n\n---\n\n".join(partial)
