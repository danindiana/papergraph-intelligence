"""Configuration for the continuous Paper Consolidator service."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_PAPERS_DB = Path("/mnt/nvme_staging/paper_processor_data/papers.db")
DEFAULT_CONSOLIDATION_DB = Path(
    "/mnt/nvme_staging/paper_processor_data/consolidation.db"
)
DEFAULT_NEO4J_URI = "bolt://localhost:7687"
DEFAULT_NEO4J_USER = "neo4j"
DEFAULT_NEO4J_PASSWORD = "password123"
DEFAULT_PID_PATH = (
    Path.home() / ".config" / "paper_processor" / "paper_consolidator.pid"
)
DEFAULT_LOG_PATH = (
    Path.home() / ".config" / "paper_processor" / "paper_consolidator.log"
)
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _float_env(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _bool_env(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


@dataclass
class ConsolidatorConfig:
    papers_db_path: Path = DEFAULT_PAPERS_DB
    consolidation_db_path: Path = DEFAULT_CONSOLIDATION_DB
    neo4j_uri: str = DEFAULT_NEO4J_URI
    neo4j_user: str = DEFAULT_NEO4J_USER
    neo4j_password: str = DEFAULT_NEO4J_PASSWORD
    sync_to_neo4j: bool = True

    # Processing cadence & resource safety (CPU-first, zero GPU contention by default)
    poll_interval_s: float = 15.0
    backfill_batch_size: int = 25
    rate_limit_papers_per_min: float = 60.0
    settle_grace_seconds: float = 30.0
    max_retries: int = 3

    # Optional LLM adjudication (disabled by default to avoid GPU contention with paper_proc)
    llm_enabled: bool = False
    ollama_url: str = DEFAULT_OLLAMA_URL
    ollama_model: str = "qwen2.5:7b"
    llm_max_concurrency: int = 1
    llm_timeout_s: float = 30.0
    llm_max_calls_per_hour: int = 60

    # Optional local PDF search roots for hash-verified provenance repair
    pdf_search_roots: list[Path] = field(default_factory=list)
    provenance_scan_limit: int = 500

    # Ranking weights for mechanism fundamentality heuristic F(m)
    w_domain_diversity: float = 0.25
    w_compositional: float = 0.25
    w_reusability: float = 0.20
    w_verification: float = 0.20
    w_ambiguity_penalty: float = 0.25

    @classmethod
    def from_env(
        cls,
        *,
        papers_db: str | Path | None = None,
        consolidation_db: str | Path | None = None,
        neo4j_uri: str | None = None,
        sync_to_neo4j: bool | None = None,
        batch_size: int | None = None,
        rate_per_min: float | None = None,
        llm_enabled: bool | None = None,
    ) -> ConsolidatorConfig:
        p_db = Path(
            papers_db or os.environ.get("PAPER_PROCESSOR_DB") or DEFAULT_PAPERS_DB
        ).expanduser()
        c_db = Path(
            consolidation_db
            or os.environ.get("PAPER_CONSOLIDATOR_DB")
            or DEFAULT_CONSOLIDATION_DB
        ).expanduser()

        roots_raw = os.environ.get("CONSOLIDATOR_PDF_ROOTS", "").strip()
        roots: list[Path] = []
        if roots_raw:
            for item in roots_raw.split(":"):
                if item.strip():
                    roots.append(Path(item.strip()).expanduser())
        else:
            default_root = Path("/mnt/raid0/pdf_corpus")
            if default_root.exists():
                roots.append(default_root)

        return cls(
            papers_db_path=p_db,
            consolidation_db_path=c_db,
            neo4j_uri=neo4j_uri or os.environ.get("NEO4J_URI", DEFAULT_NEO4J_URI),
            neo4j_user=os.environ.get("NEO4J_USER", DEFAULT_NEO4J_USER),
            neo4j_password=os.environ.get("NEO4J_PASSWORD", DEFAULT_NEO4J_PASSWORD),
            sync_to_neo4j=(
                sync_to_neo4j
                if sync_to_neo4j is not None
                else _bool_env("CONSOLIDATOR_SYNC_NEO4J", True)
            ),
            poll_interval_s=max(2.0, _float_env("CONSOLIDATOR_POLL_INTERVAL", 15.0)),
            backfill_batch_size=max(
                1,
                min(
                    500,
                    batch_size
                    if batch_size is not None
                    else _int_env("CONSOLIDATOR_BATCH_SIZE", 25),
                ),
            ),
            rate_limit_papers_per_min=max(
                1.0,
                rate_per_min
                if rate_per_min is not None
                else _float_env("CONSOLIDATOR_RATE_PER_MIN", 60.0),
            ),
            settle_grace_seconds=max(
                5.0, _float_env("CONSOLIDATOR_SETTLE_GRACE_S", 30.0)
            ),
            max_retries=max(1, _int_env("CONSOLIDATOR_MAX_RETRIES", 3)),
            llm_enabled=(
                llm_enabled
                if llm_enabled is not None
                else _bool_env("CONSOLIDATOR_LLM_ENABLED", False)
            ),
            ollama_url=os.environ.get(
                "CONSOLIDATOR_OLLAMA_URL", DEFAULT_OLLAMA_URL
            ).rstrip("/"),
            ollama_model=os.environ.get("CONSOLIDATOR_OLLAMA_MODEL", "qwen2.5:7b"),
            llm_max_concurrency=max(1, _int_env("CONSOLIDATOR_LLM_CONCURRENCY", 1)),
            llm_timeout_s=max(5.0, _float_env("CONSOLIDATOR_LLM_TIMEOUT", 30.0)),
            llm_max_calls_per_hour=max(
                0, _int_env("CONSOLIDATOR_LLM_MAX_PER_HOUR", 60)
            ),
            pdf_search_roots=roots,
            provenance_scan_limit=max(
                10, _int_env("CONSOLIDATOR_PROVENANCE_SCAN_LIMIT", 500)
            ),
        )
