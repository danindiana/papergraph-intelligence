"""Optional bounded CPU/LAN Ollama embedding recall for canonical concept & mechanism matching.

Disabled by default (`CONSOLIDATOR_EMBED_ENABLED=false`) so zero GPU VRAM is ever
touched on the ingestion host unless explicitly configured (ideally pointing at a
remote LAN Ollama host or CPU-only embedding model like `nomic-embed-text`).

Strictly used for bounded candidate recall (`CANDIDATE_SAME_AS`), NEVER for
irreversible entity merging (`SimilarEntity != SameEntity`).
"""

from __future__ import annotations

import json
import logging
import math
import os
import sqlite3
from pathlib import Path
from typing import Any

import httpx

logger = logging.getLogger("paper_consolidator.embeddings")


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


class EmbeddingIndex:
    """Lightweight SQLite-backed embedding cache and bounded cosine top-k search."""

    def __init__(
        self,
        db_path: Path,
        *,
        enabled: bool | None = None,
        ollama_url: str | None = None,
        model: str | None = None,
        timeout_s: float = 10.0,
    ) -> None:
        self.db_path = Path(db_path)
        env_en = os.environ.get("CONSOLIDATOR_EMBED_ENABLED", "false").strip().lower()
        self.enabled = (
            enabled if enabled is not None else (env_en in ("1", "true", "yes", "on"))
        )
        self.ollama_url = (
            ollama_url
            or os.environ.get("CONSOLIDATOR_EMBED_URL", "http://127.0.0.1:11434")
        ).rstrip("/")
        self.model = model or os.environ.get(
            "CONSOLIDATOR_EMBED_MODEL", "nomic-embed-text"
        )
        self.timeout_s = timeout_s
        if self.enabled:
            self._ensure_table()

    def _ensure_table(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS concept_embeddings (
                    entity_id   TEXT PRIMARY KEY,
                    entity_type TEXT NOT NULL,
                    label       TEXT NOT NULL,
                    model       TEXT NOT NULL,
                    vector_json TEXT NOT NULL
                )
                """
            )
            conn.commit()
        finally:
            conn.close()

    def embed_text(self, text: str) -> list[float] | None:
        if not self.enabled or not text.strip():
            return None
        try:
            r = httpx.post(
                f"{self.ollama_url}/api/embeddings",
                json={"model": self.model, "prompt": text[:1000]},
                timeout=self.timeout_s,
            )
            r.raise_for_status()
            vec = r.json().get("embedding")
            if isinstance(vec, list) and vec:
                return [float(x) for x in vec]
        except Exception as exc:
            logger.debug("Embedding call skipped (%s): %s", self.ollama_url, exc)
        return None

    def upsert_vector(
        self, entity_id: str, entity_type: str, label: str, text: str
    ) -> bool:
        vec = self.embed_text(text)
        if not vec:
            return False
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        try:
            conn.execute(
                """
                INSERT INTO concept_embeddings (entity_id, entity_type, label, model, vector_json)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(entity_id) DO UPDATE SET
                    label = excluded.label,
                    model = excluded.model,
                    vector_json = excluded.vector_json
                """,
                (entity_id, entity_type, label, self.model, json.dumps(vec)),
            )
            conn.commit()
            return True
        finally:
            conn.close()

    def search_similar(
        self,
        query_text: str,
        *,
        entity_type: str = "CanonicalConcept",
        top_k: int = 5,
        min_cosine: float = 0.72,
        scan_cap: int = 2000,
    ) -> list[dict[str, Any]]:
        """Return bounded top-k cosine candidates (never auto-merged)."""
        if not self.enabled or not self.db_path.exists():
            return []
        qvec = self.embed_text(query_text)
        if not qvec:
            return []
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT entity_id, label, vector_json FROM concept_embeddings WHERE entity_type = ? AND model = ? LIMIT ?",
                (entity_type, self.model, scan_cap),
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        finally:
            conn.close()

        scored: list[tuple[float, dict[str, Any]]] = []
        for r in rows:
            try:
                vec = json.loads(r["vector_json"])
            except Exception:
                logger.debug("Skipping malformed cached embedding")
                continue
            sim = _cosine(qvec, vec)
            if sim >= min_cosine:
                scored.append(
                    (
                        sim,
                        {
                            "entity_id": r["entity_id"],
                            "label": r["label"],
                            "cosine_similarity": round(sim, 4),
                        },
                    )
                )
        scored.sort(key=lambda x: x[0], reverse=True)
        return [item for _, item in scored[:top_k]]
