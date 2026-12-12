"""Derived consolidation SQLite WAL store (G_2, G_3, G_4 + checkpoints + coverage).

Maintains all consolidated scientific knowledge, provenance reconciliation,
epistemic classifications, reversible canonical assignments, formal mechanisms,
scientific primitives, normalized mathematical expressions, typed scientific
relationships, and incremental processing checkpoints — completely separate
from the live `papers.db` ingestion store so paper ingestion is never blocked.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from paper_consolidator import (
    ALGO_VERSION,
    FUNDAMENTALITY_RANKING_VERSION,
    SCHEMA_VERSION,
)
from paper_consolidator.health import assess_pipeline_health

# Complete typed scientific relationship vocabulary (Sections 3, 11, 13)
SCIENTIFIC_RELATIONSHIP_TYPES: frozenset[str] = frozenset(
    {
        "INSTANCE_OF",
        "ALIAS_OF",
        "HAS_SENSE",
        "CANDIDATE_SAME_AS",
        "SIMILAR_ENTITY",
        "RELATED_ENTITY",
        "CANNOT_LINK",
        "DISTINCT_FROM",
        "INCOMPATIBLE_SENSE",
        "REJECTED_IDENTITY_CANDIDATE",
        "SUPERSEDES",
        "USES_MECHANISM",
        "INSTANTIATES_PRIMITIVE",
        "MATHEMATICALLY_EQUIVALENT_TO",
        "STRUCTURALLY_ANALOGOUS_TO",
        "FUNCTIONALLY_EQUIVALENT_TO",
        "SPECIAL_CASE_OF",
        "GENERALIZES",
        "APPROXIMATES_UNDER",
        "COMPOSES_WITH",
        "DEPENDS_ON",
        "REQUIRES_ASSUMPTION",
        "PRESERVES_INVARIANT",
        "VIOLATES_INVARIANT",
        "INCOMPATIBLE_WITH",
        "SUPPORTS",
        "SUPPORTS_CLAIM",
        "CONFLICTS_WITH_CLAIM",
        "DIRECTLY_CONTRADICTS",
        "EMPIRICALLY_DISAGREES_WITH",
        "INCOMPATIBLE_ASSUMPTIONS",
        "COUNTEREXAMPLE_TO",
        "LIMITS_APPLICABILITY_OF",
        "FAILS_TO_REPLICATE",
        "UNRESOLVED_TENSION",
        "DIFFERENT_EXPERIMENTAL_REGIME",
        "IMPLEMENTED_BY",
        "VERIFIED_AGAINST",
    }
)

NEGATIVE_CONSTRAINT_TYPES: frozenset[str] = frozenset(
    {
        "CANNOT_LINK",
        "DISTINCT_FROM",
        "INCOMPATIBLE_SENSE",
        "REJECTED_IDENTITY_CANDIDATE",
    }
)

LIFECYCLE_STATES: frozenset[str] = frozenset(
    {
        "current",
        "provisional",
        "stale",
        "under_review",
        "superseded",
        "rejected",
        "verified_conditional",
    }
)

ANOMALY_DISPOSITIONS: frozenset[str] = frozenset(
    {
        "pending_investigation",
        "confirmed",
        "corrected",
        "rejected",
        "duplicate",
        "insufficient_evidence",
    }
)

CONFLICT_REL_TYPES: frozenset[str] = frozenset(
    {
        "CONFLICTS_WITH_CLAIM",
        "INCOMPATIBLE_WITH",
        "VIOLATES_INVARIANT",
        "DIRECTLY_CONTRADICTS",
        "EMPIRICALLY_DISAGREES_WITH",
        "INCOMPATIBLE_ASSUMPTIONS",
        "COUNTEREXAMPLE_TO",
        "LIMITS_APPLICABILITY_OF",
        "FAILS_TO_REPLICATE",
        "UNRESOLVED_TENSION",
        "DIFFERENT_EXPERIMENTAL_REGIME",
    }
)

RELATIONSHIP_CREATION_METHODS: frozenset[str] = frozenset(
    {
        "lexical_candidate",
        "semantic_candidate",
        "author_stated",
        "llm_proposed",
        "symbolically_verified",
        "computationally_tested",
        "human_reviewed",
    }
)

PROVENANCE_STATUSES: frozenset[str] = frozenset(
    {
        "source_verified",
        "source_available",
        "metadata_only",
        "extraction_only",
        "neo4j_only",
        "source_missing",
        "source_mismatch",
        "partial_ingestion",
        "unknown",
    }
)

PROCESSING_STATES: frozenset[str] = frozenset(
    {
        "not_yet_processed",
        "processed_unresolved",
        "candidate_available",
        "verified_conditional",
        "verification_unavailable",
        "rejected",
    }
)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS consolidation_control (
    id                      INTEGER PRIMARY KEY CHECK (id = 1),
    service_state           TEXT NOT NULL DEFAULT 'stopped',
    paused                  INTEGER NOT NULL DEFAULT 0,
    rate_limit_per_min      REAL NOT NULL DEFAULT 60.0,
    backfill_batch_size     INTEGER NOT NULL DEFAULT 25,
    llm_enabled             INTEGER NOT NULL DEFAULT 0,
    ollama_url              TEXT NOT NULL DEFAULT 'http://127.0.0.1:11434',
    ollama_model            TEXT NOT NULL DEFAULT 'qwen2.5:7b',
    schema_version          TEXT NOT NULL DEFAULT '1.0.0',
    algo_version            TEXT NOT NULL DEFAULT '1.0.0',
    current_task            TEXT NOT NULL DEFAULT 'idle',
    last_checkpoint_at      TEXT NOT NULL DEFAULT '',
    last_heartbeat_at       TEXT NOT NULL DEFAULT '',
    papers_per_min          REAL NOT NULL DEFAULT 0.0,
    llm_calls_total         INTEGER NOT NULL DEFAULT 0,
    llm_calls_last_hour     INTEGER NOT NULL DEFAULT 0,
    updated_at              TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS paper_checkpoints (
    paper_hash              TEXT PRIMARY KEY,
    paper_name              TEXT NOT NULL DEFAULT '',
    source_revision_hash    TEXT NOT NULL DEFAULT '',
    status                  TEXT NOT NULL DEFAULT 'pending',
    attempts                INTEGER NOT NULL DEFAULT 0,
    last_error              TEXT NOT NULL DEFAULT '',
    provenance_status       TEXT NOT NULL DEFAULT 'unknown',
    document_type           TEXT NOT NULL DEFAULT 'unknown_document',
    completeness_json       TEXT NOT NULL DEFAULT '{}',
    concepts_processed      INTEGER NOT NULL DEFAULT 0,
    mechanisms_linked       INTEGER NOT NULL DEFAULT 0,
    schema_version          TEXT NOT NULL DEFAULT '1.0.0',
    algo_version            TEXT NOT NULL DEFAULT '1.0.0',
    processed_at            TEXT NOT NULL DEFAULT '',
    updated_at              TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS provenance_records (
    paper_hash              TEXT PRIMARY KEY,
    paper_name              TEXT NOT NULL DEFAULT '',
    neo4j_node_count        INTEGER NOT NULL DEFAULT 0,
    in_sqlite               INTEGER NOT NULL DEFAULT 0,
    in_ocr_cache            INTEGER NOT NULL DEFAULT 0,
    registered_pdf_path     TEXT NOT NULL DEFAULT '',
    verified_pdf_path       TEXT NOT NULL DEFAULT '',
    verified_sha256_prefix  TEXT NOT NULL DEFAULT '',
    canonical_title         TEXT NOT NULL DEFAULT '',
    title_source            TEXT NOT NULL DEFAULT 'unknown',
    arxiv_id                TEXT NOT NULL DEFAULT '',
    doi                     TEXT NOT NULL DEFAULT '',
    document_type           TEXT NOT NULL DEFAULT 'unknown_document',
    verification_status     TEXT NOT NULL DEFAULT 'unknown',
    notes                   TEXT NOT NULL DEFAULT '',
    checked_at              TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS canonical_concepts (
    canonical_id                    TEXT PRIMARY KEY,
    preferred_name                  TEXT NOT NULL,
    normalized_key                  TEXT NOT NULL,
    aliases_json                    TEXT NOT NULL DEFAULT '[]',
    acronym_expansions_json         TEXT NOT NULL DEFAULT '[]',
    disciplines_json                TEXT NOT NULL DEFAULT '[]',
    definition                      TEXT NOT NULL DEFAULT '',
    distinguishing_chars_json       TEXT NOT NULL DEFAULT '[]',
    disambiguation_context          TEXT NOT NULL DEFAULT '',
    verification_status             TEXT NOT NULL DEFAULT 'candidate_available',
    processing_state                TEXT NOT NULL DEFAULT 'candidate_available',
    supporting_papers_json          TEXT NOT NULL DEFAULT '[]',
    source_entities_json            TEXT NOT NULL DEFAULT '[]',
    supporting_papers_count         INTEGER NOT NULL DEFAULT 0,
    source_entity_count             INTEGER NOT NULL DEFAULT 0,
    domain_diversity                REAL NOT NULL DEFAULT 0.0,
    ambiguity_score                 REAL NOT NULL DEFAULT 0.0,
    consolidation_version           TEXT NOT NULL DEFAULT '1.0.0',
    created_at                      TEXT NOT NULL DEFAULT '',
    updated_at                      TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS concept_senses (
    sense_id                TEXT PRIMARY KEY,
    term                    TEXT NOT NULL,
    normalized_term         TEXT NOT NULL,
    canonical_id            TEXT NOT NULL REFERENCES canonical_concepts(canonical_id),
    discipline              TEXT NOT NULL DEFAULT '',
    mechanism_summary       TEXT NOT NULL DEFAULT '',
    inputs_outputs          TEXT NOT NULL DEFAULT '',
    governing_assumptions   TEXT NOT NULL DEFAULT '',
    related_terms_json      TEXT NOT NULL DEFAULT '[]',
    disambiguation_clues    TEXT NOT NULL DEFAULT '[]',
    supporting_papers_json  TEXT NOT NULL DEFAULT '[]',
    verification_status     TEXT NOT NULL DEFAULT 'candidate_available',
    updated_at              TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS concept_assignments (
    assignment_id           TEXT PRIMARY KEY,
    source_concept_name     TEXT NOT NULL,
    normalized_source_name  TEXT NOT NULL,
    canonical_id            TEXT NOT NULL REFERENCES canonical_concepts(canonical_id),
    sense_id                TEXT NOT NULL DEFAULT '',
    relation_type           TEXT NOT NULL DEFAULT 'INSTANCE_OF',
    confidence              REAL NOT NULL DEFAULT 0.5,
    match_method            TEXT NOT NULL DEFAULT 'normalized_exact',
    evidence_papers_json    TEXT NOT NULL DEFAULT '[]',
    reversible_active       INTEGER NOT NULL DEFAULT 1,
    creation_method         TEXT NOT NULL DEFAULT 'semantic_candidate',
    verification_status     TEXT NOT NULL DEFAULT 'candidate_available',
    consolidation_version   TEXT NOT NULL DEFAULT '1.0.0',
    created_at              TEXT NOT NULL DEFAULT '',
    updated_at              TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS scientific_primitives (
    primitive_id            TEXT PRIMARY KEY,
    name                    TEXT NOT NULL,
    category                TEXT NOT NULL DEFAULT '',
    description             TEXT NOT NULL DEFAULT '',
    input_signature         TEXT NOT NULL DEFAULT '',
    output_signature        TEXT NOT NULL DEFAULT '',
    invariants_json         TEXT NOT NULL DEFAULT '[]',
    formal_template         TEXT NOT NULL DEFAULT '',
    is_seed                 INTEGER NOT NULL DEFAULT 1,
    version                 TEXT NOT NULL DEFAULT '1.0.0',
    updated_at              TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS formal_mechanisms (
    mechanism_id                TEXT PRIMARY KEY,
    name                        TEXT NOT NULL,
    aliases_json                TEXT NOT NULL DEFAULT '[]',
    description                 TEXT NOT NULL DEFAULT '',
    canonical_concept_id        TEXT NOT NULL DEFAULT '',
    input_types_json            TEXT NOT NULL DEFAULT '[]',
    output_types_json           TEXT NOT NULL DEFAULT '[]',
    parameters_json             TEXT NOT NULL DEFAULT '[]',
    equations_json              TEXT NOT NULL DEFAULT '[]',
    assumptions_json            TEXT NOT NULL DEFAULT '[]',
    constraints_json            TEXT NOT NULL DEFAULT '[]',
    invariants_json             TEXT NOT NULL DEFAULT '[]',
    computational_ops_json      TEXT NOT NULL DEFAULT '[]',
    composition_graph_json      TEXT NOT NULL DEFAULT '{}',
    complexity                  TEXT NOT NULL DEFAULT '',
    applicable_domains_json     TEXT NOT NULL DEFAULT '[]',
    source_entities_json        TEXT NOT NULL DEFAULT '[]',
    source_passages_json        TEXT NOT NULL DEFAULT '[]',
    candidate_equivalences_json TEXT NOT NULL DEFAULT '[]',
    known_limitations_json      TEXT NOT NULL DEFAULT '[]',
    verification_status         TEXT NOT NULL DEFAULT 'candidate_available',
    implementation_refs_json    TEXT NOT NULL DEFAULT '[]',
    fundamentality_score        REAL NOT NULL DEFAULT 0.0,
    version                     TEXT NOT NULL DEFAULT '1.0.0',
    created_at                  TEXT NOT NULL DEFAULT '',
    updated_at                  TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS math_expressions (
    expr_id                 TEXT PRIMARY KEY,
    mechanism_id            TEXT NOT NULL DEFAULT '',
    source_paper_hash       TEXT NOT NULL DEFAULT '',
    raw_latex               TEXT NOT NULL,
    normalized_expr         TEXT NOT NULL DEFAULT '',
    canonical_sympy         TEXT NOT NULL DEFAULT '',
    free_variables_json     TEXT NOT NULL DEFAULT '[]',
    bound_variables_json    TEXT NOT NULL DEFAULT '[]',
    alpha_signature         TEXT NOT NULL DEFAULT '',
    domain_assumptions_json TEXT NOT NULL DEFAULT '[]',
    parse_status            TEXT NOT NULL DEFAULT 'unparsed',
    created_at              TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS scientific_relationships (
    rel_id                      TEXT PRIMARY KEY,
    rel_type                    TEXT NOT NULL,
    source_type                 TEXT NOT NULL,
    source_id                   TEXT NOT NULL,
    target_type                 TEXT NOT NULL,
    target_id                   TEXT NOT NULL,
    supporting_papers_json      TEXT NOT NULL DEFAULT '[]',
    supporting_passages_json    TEXT NOT NULL DEFAULT '[]',
    conditions_json             TEXT NOT NULL DEFAULT '[]',
    variable_mapping_json       TEXT NOT NULL DEFAULT '{}',
    parameter_mapping_json      TEXT NOT NULL DEFAULT '{}',
    preserved_invariants_json   TEXT NOT NULL DEFAULT '[]',
    failure_conditions_json     TEXT NOT NULL DEFAULT '[]',
    derivation                  TEXT NOT NULL DEFAULT '',
    creation_method             TEXT NOT NULL DEFAULT 'semantic_candidate',
    verification_status         TEXT NOT NULL DEFAULT 'candidate_available',
    verification_method         TEXT NOT NULL DEFAULT '',
    consolidation_version       TEXT NOT NULL DEFAULT '1.0.0',
    created_at                  TEXT NOT NULL DEFAULT '',
    updated_at                  TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS epistemic_classifications (
    item_id                 TEXT PRIMARY KEY,
    paper_hash              TEXT NOT NULL,
    entity_type             TEXT NOT NULL,
    entity_name             TEXT NOT NULL,
    epistemic_class         TEXT NOT NULL,
    proof_status            TEXT NOT NULL DEFAULT 'unverified',
    document_type           TEXT NOT NULL DEFAULT 'unknown_document',
    warning                 TEXT NOT NULL DEFAULT '',
    rationale               TEXT NOT NULL DEFAULT '',
    classified_at           TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS activity_log (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp               TEXT NOT NULL,
    event_type              TEXT NOT NULL,
    summary                 TEXT NOT NULL,
    details_json            TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS pdf_inventory (
    paper_hash              TEXT PRIMARY KEY,
    pdf_path                TEXT NOT NULL,
    file_size               INTEGER NOT NULL DEFAULT 0,
    mtime                   REAL NOT NULL DEFAULT 0.0,
    indexed_at              TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS sync_watermarks (
    key                     TEXT PRIMARY KEY,
    value                   TEXT NOT NULL DEFAULT '',
    updated_at              TEXT NOT NULL DEFAULT ''
);

-- Section 3: Versioned, reversible negative identity constraints
CREATE TABLE IF NOT EXISTS identity_constraints (
    constraint_id           TEXT PRIMARY KEY,
    constraint_type         TEXT NOT NULL,
    entity_a_key            TEXT NOT NULL,
    entity_b_key            TEXT NOT NULL,
    entity_a_label          TEXT NOT NULL DEFAULT '',
    entity_b_label          TEXT NOT NULL DEFAULT '',
    shared_acronym          TEXT NOT NULL DEFAULT '',
    rationale               TEXT NOT NULL DEFAULT '',
    evidence_json           TEXT NOT NULL DEFAULT '[]',
    active                  INTEGER NOT NULL DEFAULT 1,
    version                 TEXT NOT NULL DEFAULT '1.0.0',
    created_at              TEXT NOT NULL DEFAULT '',
    updated_at              TEXT NOT NULL DEFAULT ''
);

-- Section 4: Non-destructive revision & supersession history
CREATE TABLE IF NOT EXISTS revision_history (
    revision_id             TEXT PRIMARY KEY,
    target_type             TEXT NOT NULL,
    target_id               TEXT NOT NULL,
    action                  TEXT NOT NULL,
    superseded_by_id        TEXT NOT NULL DEFAULT '',
    prior_snapshot_json     TEXT NOT NULL DEFAULT '{}',
    new_snapshot_json       TEXT NOT NULL DEFAULT '{}',
    rationale               TEXT NOT NULL DEFAULT '',
    created_at              TEXT NOT NULL DEFAULT ''
);

-- Section 5: Dependency graph for scientific invalidation & revalidation
CREATE TABLE IF NOT EXISTS dependency_links (
    dep_id                  TEXT PRIMARY KEY,
    upstream_type           TEXT NOT NULL,
    upstream_id             TEXT NOT NULL,
    downstream_type         TEXT NOT NULL,
    downstream_id           TEXT NOT NULL,
    status                  TEXT NOT NULL DEFAULT 'current',
    updated_at              TEXT NOT NULL DEFAULT ''
);

-- Section 10: Structured scientific claims preserving scope, units & assumptions
CREATE TABLE IF NOT EXISTS scientific_claims (
    claim_id                    TEXT PRIMARY KEY,
    paper_hash                  TEXT NOT NULL,
    paper_name                  TEXT NOT NULL DEFAULT '',
    subject                     TEXT NOT NULL,
    predicate                   TEXT NOT NULL,
    object_outcome              TEXT NOT NULL DEFAULT '',
    quantitative_value          TEXT NOT NULL DEFAULT '',
    units                       TEXT NOT NULL DEFAULT '',
    environment_or_population   TEXT NOT NULL DEFAULT '',
    assumptions_json            TEXT NOT NULL DEFAULT '[]',
    applicability_conditions    TEXT NOT NULL DEFAULT '[]',
    comparator                  TEXT NOT NULL DEFAULT '',
    methodology                 TEXT NOT NULL DEFAULT '',
    math_spec_json              TEXT NOT NULL DEFAULT '{}',
    source_passage              TEXT NOT NULL DEFAULT '',
    epistemic_class             TEXT NOT NULL DEFAULT 'extracted_proposition',
    verification_status         TEXT NOT NULL DEFAULT 'candidate_available',
    lifecycle_state             TEXT NOT NULL DEFAULT 'provisional',
    created_at                  TEXT NOT NULL DEFAULT '',
    updated_at                  TEXT NOT NULL DEFAULT ''
);

-- Section 12: Continuous prioritized knowledge integrity audit queue
CREATE TABLE IF NOT EXISTS audit_queue (
    audit_id                TEXT PRIMARY KEY,
    priority                INTEGER NOT NULL DEFAULT 5,
    audit_category          TEXT NOT NULL,
    target_type             TEXT NOT NULL,
    target_id               TEXT NOT NULL,
    summary                 TEXT NOT NULL DEFAULT '',
    details_json            TEXT NOT NULL DEFAULT '{}',
    status                  TEXT NOT NULL DEFAULT 'pending',
    resolution_notes        TEXT NOT NULL DEFAULT '',
    created_at              TEXT NOT NULL DEFAULT '',
    updated_at              TEXT NOT NULL DEFAULT ''
);

-- Section 13: Controlled external agent anomaly feedback queue (untrusted leads)
CREATE TABLE IF NOT EXISTS anomaly_reports (
    report_id               TEXT PRIMARY KEY,
    fingerprint             TEXT NOT NULL UNIQUE,
    reporter_id             TEXT NOT NULL DEFAULT 'anonymous',
    query_text              TEXT NOT NULL,
    tool_used               TEXT NOT NULL,
    corpus_watermark        TEXT NOT NULL DEFAULT '',
    entity_ids_json         TEXT NOT NULL DEFAULT '[]',
    anomaly_type            TEXT NOT NULL,
    explanation             TEXT NOT NULL,
    supporting_evidence     TEXT NOT NULL DEFAULT '',
    disposition             TEXT NOT NULL DEFAULT 'pending_investigation',
    disposition_notes       TEXT NOT NULL DEFAULT '',
    created_at              TEXT NOT NULL DEFAULT '',
    updated_at              TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_id_const_pair      ON identity_constraints(entity_a_key, entity_b_key);
CREATE INDEX IF NOT EXISTS idx_id_const_acr       ON identity_constraints(shared_acronym);
CREATE INDEX IF NOT EXISTS idx_dep_upstream       ON dependency_links(upstream_type, upstream_id);
CREATE INDEX IF NOT EXISTS idx_dep_downstream     ON dependency_links(downstream_type, downstream_id);
CREATE INDEX IF NOT EXISTS idx_claims_paper       ON scientific_claims(paper_hash);
CREATE INDEX IF NOT EXISTS idx_claims_subj        ON scientific_claims(subject);
CREATE INDEX IF NOT EXISTS idx_audit_status_prio  ON audit_queue(status, priority);
CREATE INDEX IF NOT EXISTS idx_anomaly_disp       ON anomaly_reports(disposition);

CREATE INDEX IF NOT EXISTS idx_cc_norm_key        ON canonical_concepts(normalized_key);
CREATE INDEX IF NOT EXISTS idx_cc_updated         ON canonical_concepts(updated_at);
CREATE INDEX IF NOT EXISTS idx_senses_norm_term   ON concept_senses(normalized_term);
CREATE INDEX IF NOT EXISTS idx_assign_source      ON concept_assignments(source_concept_name);
CREATE INDEX IF NOT EXISTS idx_assign_norm_source ON concept_assignments(normalized_source_name);
CREATE INDEX IF NOT EXISTS idx_assign_canonical   ON concept_assignments(canonical_id);
CREATE INDEX IF NOT EXISTS idx_assign_updated     ON concept_assignments(updated_at);
CREATE INDEX IF NOT EXISTS idx_mech_canonical     ON formal_mechanisms(canonical_concept_id);
CREATE INDEX IF NOT EXISTS idx_mech_updated       ON formal_mechanisms(updated_at);
CREATE INDEX IF NOT EXISTS idx_rel_type           ON scientific_relationships(rel_type);
CREATE INDEX IF NOT EXISTS idx_rel_src            ON scientific_relationships(source_type, source_id);
CREATE INDEX IF NOT EXISTS idx_rel_tgt            ON scientific_relationships(target_type, target_id);
CREATE INDEX IF NOT EXISTS idx_rel_updated        ON scientific_relationships(updated_at);
CREATE INDEX IF NOT EXISTS idx_epist_paper        ON epistemic_classifications(paper_hash);
CREATE INDEX IF NOT EXISTS idx_epist_name         ON epistemic_classifications(entity_name);
CREATE INDEX IF NOT EXISTS idx_prov_status        ON provenance_records(verification_status);
CREATE INDEX IF NOT EXISTS idx_ckpt_status        ON paper_checkpoints(status);
CREATE INDEX IF NOT EXISTS idx_pdf_inv_path       ON pdf_inventory(pdf_path);
"""

_FTS_SCHEMA_SQL = """
CREATE VIRTUAL TABLE IF NOT EXISTS canonical_concepts_fts USING fts5(
    preferred_name,
    normalized_key,
    aliases_json,
    acronym_expansions_json,
    definition,
    content='canonical_concepts',
    content_rowid='rowid'
);

CREATE TRIGGER IF NOT EXISTS trg_cc_fts_ai AFTER INSERT ON canonical_concepts BEGIN
    INSERT INTO canonical_concepts_fts(rowid, preferred_name, normalized_key, aliases_json, acronym_expansions_json, definition)
    VALUES (new.rowid, new.preferred_name, new.normalized_key, new.aliases_json, new.acronym_expansions_json, new.definition);
END;

CREATE TRIGGER IF NOT EXISTS trg_cc_fts_ad AFTER DELETE ON canonical_concepts BEGIN
    INSERT INTO canonical_concepts_fts(canonical_concepts_fts, rowid, preferred_name, normalized_key, aliases_json, acronym_expansions_json, definition)
    VALUES ('delete', old.rowid, old.preferred_name, old.normalized_key, old.aliases_json, old.acronym_expansions_json, old.definition);
END;

CREATE TRIGGER IF NOT EXISTS trg_cc_fts_au AFTER UPDATE ON canonical_concepts BEGIN
    INSERT INTO canonical_concepts_fts(canonical_concepts_fts, rowid, preferred_name, normalized_key, aliases_json, acronym_expansions_json, definition)
    VALUES ('delete', old.rowid, old.preferred_name, old.normalized_key, old.aliases_json, old.acronym_expansions_json, old.definition);
    INSERT INTO canonical_concepts_fts(rowid, preferred_name, normalized_key, aliases_json, acronym_expansions_json, definition)
    VALUES (new.rowid, new.preferred_name, new.normalized_key, new.aliases_json, new.acronym_expansions_json, new.definition);
END;

CREATE VIRTUAL TABLE IF NOT EXISTS formal_mechanisms_fts USING fts5(
    name,
    aliases_json,
    description,
    applicable_domains_json,
    equations_json,
    computational_ops_json,
    invariants_json,
    content='formal_mechanisms',
    content_rowid='rowid'
);

CREATE TRIGGER IF NOT EXISTS trg_mech_fts_ai AFTER INSERT ON formal_mechanisms BEGIN
    INSERT INTO formal_mechanisms_fts(rowid, name, aliases_json, description, applicable_domains_json, equations_json, computational_ops_json, invariants_json)
    VALUES (new.rowid, new.name, new.aliases_json, new.description, new.applicable_domains_json, new.equations_json, new.computational_ops_json, new.invariants_json);
END;

CREATE TRIGGER IF NOT EXISTS trg_mech_fts_ad AFTER DELETE ON formal_mechanisms BEGIN
    INSERT INTO formal_mechanisms_fts(formal_mechanisms_fts, rowid, name, aliases_json, description, applicable_domains_json, equations_json, computational_ops_json, invariants_json)
    VALUES ('delete', old.rowid, old.name, old.aliases_json, old.description, old.applicable_domains_json, old.equations_json, old.computational_ops_json, old.invariants_json);
END;

CREATE TRIGGER IF NOT EXISTS trg_mech_fts_au AFTER UPDATE ON formal_mechanisms BEGIN
    INSERT INTO formal_mechanisms_fts(formal_mechanisms_fts, rowid, name, aliases_json, description, applicable_domains_json, equations_json, computational_ops_json, invariants_json)
    VALUES ('delete', old.rowid, old.name, old.aliases_json, old.description, old.applicable_domains_json, old.equations_json, old.computational_ops_json, old.invariants_json);
    INSERT INTO formal_mechanisms_fts(rowid, name, aliases_json, description, applicable_domains_json, equations_json, computational_ops_json, invariants_json)
    VALUES (new.rowid, new.name, new.aliases_json, new.description, new.applicable_domains_json, new.equations_json, new.computational_ops_json, new.invariants_json);
END;
"""


def _fts_query(raw: str) -> str:
    """Build a safe FTS5 MATCH query from arbitrary user/concept text."""
    tokens = [
        t for t in re.findall(r"[A-Za-z0-9]+", (raw or "").lower()) if len(t) >= 2
    ]
    if not tokens:
        return ""
    return " OR ".join(f'"{t}"*' for t in tokens[:8])


class _TxConnProxy:
    """Wraps an active transaction connection so inner commit()/close() become no-ops."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def execute(self, *args: Any, **kwargs: Any) -> sqlite3.Cursor:
        return self._conn.execute(*args, **kwargs)

    def executemany(self, *args: Any, **kwargs: Any) -> sqlite3.Cursor:
        return self._conn.executemany(*args, **kwargs)

    def executescript(self, *args: Any, **kwargs: Any) -> sqlite3.Cursor:
        return self._conn.executescript(*args, **kwargs)

    def commit(self) -> None:
        return None

    def close(self) -> None:
        return None


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def now_utc_iso(offset_seconds: float = 0.0) -> str:
    """DST-safe UTC ISO-8601 timestamp."""
    dt = datetime.fromtimestamp(time.time() + offset_seconds, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def stable_id(prefix: str, key: str) -> str:
    digest = hashlib.sha256(key.strip().lower().encode("utf-8")).hexdigest()[:16]
    return f"{prefix}_{digest}"


def compute_record_revision(
    entity_id: str,
    updated_at: str,
    verification_status: str,
    lifecycle_state: str,
    extra: str = "",
) -> str:
    """Deterministic revision identifier for derived records & intra-response consistency checks."""
    payload = (
        f"{entity_id}|{updated_at}|{verification_status}|{lifecycle_state}|{extra}"
    )
    return f"rev_{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:12]}"


def _jloads(val: str | None, default: Any) -> Any:
    if not val:
        return default
    try:
        return json.loads(val)
    except Exception:
        return default


def _merge_unique_list(
    existing: list[Any], additions: list[Any], *, limit: int = 200
) -> list[Any]:
    out = list(existing)
    seen = {
        json.dumps(x, sort_keys=True) if isinstance(x, (dict, list)) else str(x).lower()
        for x in out
    }
    for item in additions:
        if item is None or item == "":
            continue
        k = (
            json.dumps(item, sort_keys=True)
            if isinstance(item, (dict, list))
            else str(item).lower()
        )
        if k not in seen:
            seen.add(k)
            out.append(item)
            if len(out) >= limit:
                break
    return out


class ConsolidationStore:
    """Thread-safe SQLite WAL store for consolidated layers G_2, G_3, G_4.

    Supports batched write transactions via `with store.transaction():` so
    multi-entity consolidation commits once per paper/batch rather than once
    per row, plus FTS5 indexes for sub-millisecond concept and mechanism lookup.
    """

    def __init__(self, db_path: Path, *, read_only: bool = False) -> None:
        self.db_path = Path(db_path)
        self.read_only = read_only
        self._local = threading.local()
        if not read_only:
            self.ensure_schema()

    def available(self) -> bool:
        return self.db_path.exists() and self.db_path.is_file()

    def _raw_connect(self) -> sqlite3.Connection:
        if self.read_only:
            uri = f"file:{self.db_path}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=5.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            conn.execute("PRAGMA busy_timeout=5000")
            return conn
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA cache_size=-32000")
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _connect(self) -> sqlite3.Connection | _TxConnProxy:
        active = getattr(self._local, "tx_conn", None)
        if active is not None:
            return _TxConnProxy(active)
        return self._raw_connect()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Batch all writes inside this block into one SQLite transaction."""
        if self.read_only:
            raise RuntimeError(
                "Cannot open write transaction on read-only ConsolidationStore."
            )
        existing = getattr(self._local, "tx_conn", None)
        if existing is not None:
            # Nested transaction participates in outer transaction
            yield existing
            return
        conn = self._raw_connect()
        self._local.tx_conn = conn
        try:
            conn.execute("BEGIN")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            self._local.tx_conn = None
            conn.close()

    def ensure_schema(self) -> None:
        conn = self._raw_connect()
        try:
            conn.executescript(_SCHEMA_SQL)
            # Idempotent additive column migrations for existing consolidation.db instances
            self._ensure_columns(
                conn,
                "canonical_concepts",
                [
                    ("lifecycle_state", "TEXT NOT NULL DEFAULT 'provisional'"),
                    ("confirmed_papers_count", "INTEGER NOT NULL DEFAULT 0"),
                    ("provisional_papers_count", "INTEGER NOT NULL DEFAULT 0"),
                    ("verified_disciplines_json", "TEXT NOT NULL DEFAULT '[]'"),
                ],
            )
            self._ensure_columns(
                conn,
                "formal_mechanisms",
                [
                    ("origin_type", "TEXT NOT NULL DEFAULT 'manually_seeded'"),
                    ("lifecycle_state", "TEXT NOT NULL DEFAULT 'current'"),
                    ("fundamentality_breakdown_json", "TEXT NOT NULL DEFAULT '{}'"),
                    ("ranking_version", "TEXT NOT NULL DEFAULT 'fundamentality_v1'"),
                ],
            )
            # Ensure pre-existing auto-mined candidate mechanisms are never mislabeled manually_seeded
            conn.execute(
                """
                UPDATE formal_mechanisms
                SET origin_type = 'auto_mined_candidate'
                WHERE mechanism_id LIKE 'mech_mined_%' AND origin_type = 'manually_seeded'
                """
            )
            self._ensure_columns(
                conn,
                "scientific_relationships",
                [
                    ("lifecycle_state", "TEXT NOT NULL DEFAULT 'current'"),
                ],
            )
            # Check if FTS5 tables already exist before creating/rebuilding
            fts_exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='canonical_concepts_fts'"
            ).fetchone()
            conn.executescript(_FTS_SCHEMA_SQL)
            if not fts_exists:
                conn.execute(
                    "INSERT INTO canonical_concepts_fts(canonical_concepts_fts) VALUES('rebuild')"
                )
                conn.execute(
                    "INSERT INTO formal_mechanisms_fts(formal_mechanisms_fts) VALUES('rebuild')"
                )
            ts = now_iso()
            conn.execute(
                """
                INSERT OR IGNORE INTO consolidation_control (
                    id, service_state, paused, schema_version, algo_version, updated_at
                ) VALUES (1, 'stopped', 0, ?, ?, ?)
                """,
                (SCHEMA_VERSION, ALGO_VERSION, ts),
            )
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def _ensure_columns(
        conn: sqlite3.Connection, table: str, cols: list[tuple[str, str]]
    ) -> None:
        existing = {
            r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()
        }
        for col_name, col_def in cols:
            if col_name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}")

    # ── Watermarks & Persistent PDF Inventory ────────────────────────────────

    def get_watermark(self, key: str, default: str = "") -> str:
        if not self.available():
            return default
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT value FROM sync_watermarks WHERE key = ?", (key,)
            ).fetchone()
            return str(row["value"]) if row else default
        except sqlite3.OperationalError:
            return default
        finally:
            conn.close()

    def set_watermark(self, key: str, value: str) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT INTO sync_watermarks (key, value, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (key, value, now_iso()),
            )
            conn.commit()
        finally:
            conn.close()

    def upsert_pdf_inventory_batch(
        self, items: list[tuple[str, str, int, float]]
    ) -> int:
        """Persist (paper_hash, pdf_path, file_size, mtime) entries in one transaction."""
        if not items:
            return 0
        ts = now_iso()
        conn = self._connect()
        try:
            conn.executemany(
                """
                INSERT INTO pdf_inventory (paper_hash, pdf_path, file_size, mtime, indexed_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(paper_hash) DO UPDATE SET
                    pdf_path = excluded.pdf_path,
                    file_size = excluded.file_size,
                    mtime = excluded.mtime,
                    indexed_at = excluded.indexed_at
                """,
                [(h, p, sz, mt, ts) for h, p, sz, mt in items],
            )
            conn.commit()
            return len(items)
        finally:
            conn.close()

    def get_indexed_pdf_paths(self) -> dict[str, tuple[int, float]]:
        if not self.available():
            return {}
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT pdf_path, file_size, mtime FROM pdf_inventory"
            ).fetchall()
            return {
                r["pdf_path"]: (int(r["file_size"]), float(r["mtime"])) for r in rows
            }
        except sqlite3.OperationalError:
            return {}
        finally:
            conn.close()

    def lookup_pdf_by_hash(self, paper_hash: str) -> str | None:
        if not self.available() or not paper_hash:
            return None
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT pdf_path FROM pdf_inventory WHERE paper_hash = ?", (paper_hash,)
            ).fetchone()
            return str(row["pdf_path"]) if row else None
        except sqlite3.OperationalError:
            return None
        finally:
            conn.close()

    def get_pdf_inventory_count(self) -> int:
        if not self.available():
            return 0
        conn = self._connect()
        try:
            return int(conn.execute("SELECT COUNT(*) FROM pdf_inventory").fetchone()[0])
        except sqlite3.OperationalError:
            return 0
        finally:
            conn.close()

    # ── Control & Heartbeat ──────────────────────────────────────────────────

    def get_control(self) -> dict[str, Any]:
        if not self.available():
            return {
                "service_state": "not_initialized",
                "paused": False,
                "rate_limit_per_min": 60.0,
                "backfill_batch_size": 25,
                "llm_enabled": False,
                "schema_version": SCHEMA_VERSION,
                "algo_version": ALGO_VERSION,
                "current_task": "uninitialized",
                "last_checkpoint_at": "",
                "last_heartbeat_at": "",
                "papers_per_min": 0.0,
                "llm_calls_total": 0,
                "llm_calls_last_hour": 0,
            }
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM consolidation_control WHERE id = 1"
            ).fetchone()
            if not row:
                return {"service_state": "stopped", "paused": False}
            d = dict(row)
            d["paused"] = bool(d.get("paused"))
            d["llm_enabled"] = bool(d.get("llm_enabled"))
            return d
        finally:
            conn.close()

    def update_control(self, **fields: Any) -> dict[str, Any]:
        allowed = {
            "service_state",
            "paused",
            "rate_limit_per_min",
            "backfill_batch_size",
            "llm_enabled",
            "ollama_url",
            "ollama_model",
            "schema_version",
            "algo_version",
            "current_task",
            "last_checkpoint_at",
            "last_heartbeat_at",
            "papers_per_min",
            "llm_calls_total",
            "llm_calls_last_hour",
        }
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return self.get_control()
        if "paused" in updates:
            updates["paused"] = 1 if updates["paused"] else 0
        if "llm_enabled" in updates:
            updates["llm_enabled"] = 1 if updates["llm_enabled"] else 0
        updates["updated_at"] = now_iso()
        cols = ", ".join(f"{k} = ?" for k in updates)
        vals = list(updates.values())
        conn = self._connect()
        try:
            conn.execute(f"UPDATE consolidation_control SET {cols} WHERE id = 1", vals)
            conn.commit()
        finally:
            conn.close()
        return self.get_control()

    def log_activity(
        self, event_type: str, summary: str, details: dict[str, Any] | None = None
    ) -> None:
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO activity_log (timestamp, event_type, summary, details_json) VALUES (?, ?, ?, ?)",
                (
                    now_iso(),
                    event_type,
                    summary,
                    json.dumps(details or {}, ensure_ascii=False),
                ),
            )
            # Keep log bounded to last 500 events
            conn.execute(
                "DELETE FROM activity_log WHERE id NOT IN (SELECT id FROM activity_log ORDER BY id DESC LIMIT 500)"
            )
            conn.commit()
        finally:
            conn.close()

    def get_recent_activity(self, limit: int = 15) -> list[dict[str, Any]]:
        if not self.available():
            return []
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT timestamp, event_type, summary, details_json FROM activity_log ORDER BY id DESC LIMIT ?",
                (max(1, min(100, limit)),),
            ).fetchall()
            return [
                {
                    "timestamp": r["timestamp"],
                    "event_type": r["event_type"],
                    "summary": r["summary"],
                    "details": _jloads(r["details_json"], {}),
                }
                for r in rows
            ]
        finally:
            conn.close()

    # ── Paper Checkpoints ────────────────────────────────────────────────────

    def get_checkpoint(self, paper_hash: str) -> dict[str, Any] | None:
        if not self.available():
            return None
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM paper_checkpoints WHERE paper_hash = ?", (paper_hash,)
            ).fetchone()
            if not row:
                return None
            d = dict(row)
            d["completeness"] = _jloads(d.pop("completeness_json", "{}"), {})
            return d
        finally:
            conn.close()

    def get_completed_revisions(self) -> dict[str, str]:
        if not self.available():
            return {}
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT paper_hash, source_revision_hash FROM paper_checkpoints WHERE status = 'completed'"
            ).fetchall()
            return {r["paper_hash"]: r["source_revision_hash"] for r in rows}
        finally:
            conn.close()

    def upsert_checkpoint(
        self,
        *,
        paper_hash: str,
        paper_name: str,
        source_revision_hash: str,
        status: str,
        provenance_status: str = "unknown",
        document_type: str = "unknown_document",
        completeness: dict[str, str] | None = None,
        concepts_processed: int = 0,
        mechanisms_linked: int = 0,
        last_error: str = "",
        increment_attempts: bool = False,
    ) -> None:
        ts = now_iso()
        conn = self._connect()
        try:
            existing = conn.execute(
                "SELECT attempts FROM paper_checkpoints WHERE paper_hash = ?",
                (paper_hash,),
            ).fetchone()
            attempts = (int(existing["attempts"]) if existing else 0) + (
                1 if increment_attempts else 0
            )
            conn.execute(
                """
                INSERT INTO paper_checkpoints (
                    paper_hash, paper_name, source_revision_hash, status, attempts,
                    last_error, provenance_status, document_type, completeness_json,
                    concepts_processed, mechanisms_linked, schema_version, algo_version,
                    processed_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(paper_hash) DO UPDATE SET
                    paper_name = excluded.paper_name,
                    source_revision_hash = excluded.source_revision_hash,
                    status = excluded.status,
                    attempts = excluded.attempts,
                    last_error = excluded.last_error,
                    provenance_status = excluded.provenance_status,
                    document_type = excluded.document_type,
                    completeness_json = excluded.completeness_json,
                    concepts_processed = excluded.concepts_processed,
                    mechanisms_linked = excluded.mechanisms_linked,
                    schema_version = excluded.schema_version,
                    algo_version = excluded.algo_version,
                    processed_at = CASE WHEN excluded.status = 'completed' THEN excluded.processed_at ELSE paper_checkpoints.processed_at END,
                    updated_at = excluded.updated_at
                """,
                (
                    paper_hash,
                    paper_name,
                    source_revision_hash,
                    status,
                    attempts,
                    last_error,
                    provenance_status,
                    document_type,
                    json.dumps(completeness or {}, ensure_ascii=False),
                    concepts_processed,
                    mechanisms_linked,
                    SCHEMA_VERSION,
                    ALGO_VERSION,
                    ts,
                    ts,
                ),
            )
            conn.commit()
        finally:
            conn.close()

    # ── Provenance Records ───────────────────────────────────────────────────

    def upsert_provenance(self, rec: dict[str, Any]) -> None:
        status = rec.get("verification_status", "unknown")
        if status not in PROVENANCE_STATUSES:
            status = "unknown"
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT INTO provenance_records (
                    paper_hash, paper_name, neo4j_node_count, in_sqlite, in_ocr_cache,
                    registered_pdf_path, verified_pdf_path, verified_sha256_prefix,
                    canonical_title, title_source, arxiv_id, doi, document_type,
                    verification_status, notes, checked_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(paper_hash) DO UPDATE SET
                    paper_name = COALESCE(NULLIF(excluded.paper_name, ''), provenance_records.paper_name),
                    neo4j_node_count = MAX(provenance_records.neo4j_node_count, excluded.neo4j_node_count),
                    in_sqlite = excluded.in_sqlite,
                    in_ocr_cache = excluded.in_ocr_cache,
                    registered_pdf_path = COALESCE(NULLIF(excluded.registered_pdf_path, ''), provenance_records.registered_pdf_path),
                    verified_pdf_path = COALESCE(NULLIF(excluded.verified_pdf_path, ''), provenance_records.verified_pdf_path),
                    verified_sha256_prefix = COALESCE(NULLIF(excluded.verified_sha256_prefix, ''), provenance_records.verified_sha256_prefix),
                    canonical_title = COALESCE(NULLIF(excluded.canonical_title, ''), provenance_records.canonical_title),
                    title_source = CASE WHEN excluded.canonical_title <> '' THEN excluded.title_source ELSE provenance_records.title_source END,
                    arxiv_id = COALESCE(NULLIF(excluded.arxiv_id, ''), provenance_records.arxiv_id),
                    doi = COALESCE(NULLIF(excluded.doi, ''), provenance_records.doi),
                    document_type = CASE WHEN excluded.document_type <> 'unknown_document' THEN excluded.document_type ELSE provenance_records.document_type END,
                    verification_status = excluded.verification_status,
                    notes = excluded.notes,
                    checked_at = excluded.checked_at
                """,
                (
                    rec["paper_hash"],
                    rec.get("paper_name", ""),
                    int(rec.get("neo4j_node_count", 0)),
                    1 if rec.get("in_sqlite") else 0,
                    1 if rec.get("in_ocr_cache") else 0,
                    rec.get("registered_pdf_path", ""),
                    rec.get("verified_pdf_path", ""),
                    rec.get("verified_sha256_prefix", ""),
                    rec.get("canonical_title", ""),
                    rec.get("title_source", "unknown"),
                    rec.get("arxiv_id", ""),
                    rec.get("doi", ""),
                    rec.get("document_type", "unknown_document"),
                    status,
                    rec.get("notes", ""),
                    rec.get("checked_at") or now_iso(),
                ),
            )
            conn.commit()
        finally:
            conn.close()

    def get_provenance(self, paper_hash: str) -> dict[str, Any] | None:
        if not self.available():
            return None
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM provenance_records WHERE paper_hash = ? OR paper_hash LIKE ? LIMIT 1",
                (paper_hash, f"{paper_hash}%"),
            ).fetchone()
            if not row:
                return None
            d = dict(row)
            d["in_sqlite"] = bool(d["in_sqlite"])
            d["in_ocr_cache"] = bool(d["in_ocr_cache"])
            return d
        finally:
            conn.close()

    # ── Canonical Concepts, Senses & Reversible Assignments ──────────────────

    def upsert_canonical_concept(self, concept: dict[str, Any]) -> str:
        cid = concept.get("canonical_id") or stable_id("cc", concept["normalized_key"])
        ts = now_iso()
        conn = self._connect()
        try:
            existing = conn.execute(
                "SELECT * FROM canonical_concepts WHERE canonical_id = ?", (cid,)
            ).fetchone()
            if existing:
                aliases = _merge_unique_list(
                    _jloads(existing["aliases_json"], []), concept.get("aliases") or []
                )
                acronyms = _merge_unique_list(
                    _jloads(existing["acronym_expansions_json"], []),
                    concept.get("acronym_expansions") or [],
                )
                disciplines = _merge_unique_list(
                    _jloads(existing["disciplines_json"], []),
                    concept.get("disciplines") or [],
                )
                chars = _merge_unique_list(
                    _jloads(existing["distinguishing_chars_json"], []),
                    concept.get("distinguishing_characteristics") or [],
                )
                papers = _merge_unique_list(
                    _jloads(existing["supporting_papers_json"], []),
                    concept.get("supporting_papers") or [],
                    limit=500,
                )
                entities = _merge_unique_list(
                    _jloads(existing["source_entities_json"], []),
                    concept.get("source_entities") or [],
                    limit=500,
                )
                defn = existing["definition"] or ""
                new_defn = (concept.get("definition") or "").strip()
                if len(new_defn) > len(defn):
                    defn = new_defn
                disambig = (
                    concept.get("disambiguation_context")
                    or existing["disambiguation_context"]
                    or ""
                )
                vstatus = (
                    concept.get("verification_status")
                    or existing["verification_status"]
                )
                pstate = concept.get("processing_state") or existing["processing_state"]
                amb = float(
                    concept["ambiguity_score"]
                    if "ambiguity_score" in concept
                    else existing["ambiguity_score"]
                )
                dom_div = round(min(1.0, len(disciplines) / 4.0), 3)
                conn.execute(
                    """
                    UPDATE canonical_concepts SET
                        preferred_name = ?,
                        aliases_json = ?,
                        acronym_expansions_json = ?,
                        disciplines_json = ?,
                        definition = ?,
                        distinguishing_chars_json = ?,
                        disambiguation_context = ?,
                        verification_status = ?,
                        processing_state = ?,
                        supporting_papers_json = ?,
                        source_entities_json = ?,
                        supporting_papers_count = ?,
                        source_entity_count = ?,
                        domain_diversity = ?,
                        ambiguity_score = ?,
                        consolidation_version = ?,
                        updated_at = ?
                    WHERE canonical_id = ?
                    """,
                    (
                        concept.get("preferred_name") or existing["preferred_name"],
                        json.dumps(aliases, ensure_ascii=False),
                        json.dumps(acronyms, ensure_ascii=False),
                        json.dumps(disciplines, ensure_ascii=False),
                        defn,
                        json.dumps(chars, ensure_ascii=False),
                        disambig,
                        vstatus,
                        pstate,
                        json.dumps(papers, ensure_ascii=False),
                        json.dumps(entities, ensure_ascii=False),
                        len(papers),
                        len(entities),
                        dom_div,
                        amb,
                        ALGO_VERSION,
                        ts,
                        cid,
                    ),
                )
            else:
                aliases = _merge_unique_list([], concept.get("aliases") or [])
                acronyms = _merge_unique_list(
                    [], concept.get("acronym_expansions") or []
                )
                disciplines = _merge_unique_list([], concept.get("disciplines") or [])
                chars = _merge_unique_list(
                    [], concept.get("distinguishing_characteristics") or []
                )
                papers = _merge_unique_list(
                    [], concept.get("supporting_papers") or [], limit=500
                )
                entities = _merge_unique_list(
                    [], concept.get("source_entities") or [], limit=500
                )
                dom_div = round(min(1.0, len(disciplines) / 4.0), 3)
                conn.execute(
                    """
                    INSERT INTO canonical_concepts (
                        canonical_id, preferred_name, normalized_key, aliases_json,
                        acronym_expansions_json, disciplines_json, definition,
                        distinguishing_chars_json, disambiguation_context,
                        verification_status, processing_state, supporting_papers_json,
                        source_entities_json, supporting_papers_count, source_entity_count,
                        domain_diversity, ambiguity_score, consolidation_version,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        cid,
                        concept["preferred_name"],
                        concept["normalized_key"],
                        json.dumps(aliases, ensure_ascii=False),
                        json.dumps(acronyms, ensure_ascii=False),
                        json.dumps(disciplines, ensure_ascii=False),
                        (concept.get("definition") or "").strip(),
                        json.dumps(chars, ensure_ascii=False),
                        concept.get("disambiguation_context", ""),
                        concept.get("verification_status", "candidate_available"),
                        concept.get("processing_state", "candidate_available"),
                        json.dumps(papers, ensure_ascii=False),
                        json.dumps(entities, ensure_ascii=False),
                        len(papers),
                        len(entities),
                        dom_div,
                        float(concept.get("ambiguity_score", 0.0)),
                        ALGO_VERSION,
                        ts,
                        ts,
                    ),
                )
            conn.commit()
            return cid
        finally:
            conn.close()

    def _hydrate_canonical(self, row: sqlite3.Row) -> dict[str, Any]:
        keys = row.keys()
        lstate = row["lifecycle_state"] if "lifecycle_state" in keys else "provisional"
        vstat = row["verification_status"]
        sup_cnt = int(row["supporting_papers_count"])
        rev_id = compute_record_revision(
            row["canonical_id"], row["updated_at"], vstat, lstate, str(sup_cnt)
        )
        return {
            "canonical_id": row["canonical_id"],
            "preferred_name": row["preferred_name"],
            "normalized_key": row["normalized_key"],
            "revision_id": rev_id,
            "authoritative_source": "consolidation_store",
            "aliases": _jloads(row["aliases_json"], []),
            "acronym_expansions": _jloads(row["acronym_expansions_json"], []),
            "disciplines": _jloads(row["disciplines_json"], []),
            "definition": row["definition"],
            "distinguishing_characteristics": _jloads(
                row["distinguishing_chars_json"], []
            ),
            "disambiguation_context": row["disambiguation_context"],
            "verification_status": vstat,
            "processing_state": row["processing_state"],
            "lifecycle_state": lstate,
            "is_active": lstate not in ("superseded", "rejected"),
            "supporting_papers": _jloads(row["supporting_papers_json"], []),
            "source_entities": _jloads(row["source_entities_json"], []),
            "supporting_papers_count": sup_cnt,
            "confirmed_papers_count": int(row["confirmed_papers_count"])
            if "confirmed_papers_count" in keys
            else 0,
            "provisional_papers_count": int(row["provisional_papers_count"])
            if "provisional_papers_count" in keys
            else sup_cnt,
            "source_entity_count": int(row["source_entity_count"]),
            "domain_diversity": float(row["domain_diversity"]),
            "ambiguity_score": float(row["ambiguity_score"]),
            "consolidation_version": row["consolidation_version"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def get_canonicals_by_ids(
        self, canonical_ids: list[str]
    ) -> dict[str, dict[str, Any]]:
        """Atomically fetch authoritative canonical records for a batch of IDs."""
        clean_ids = sorted({c for c in canonical_ids if c})
        if not self.available() or not clean_ids:
            return {}
        conn = self._connect()
        try:
            placeholders = ",".join("?" for _ in clean_ids)
            rows = conn.execute(
                f"SELECT * FROM canonical_concepts WHERE canonical_id IN ({placeholders})",
                clean_ids,
            ).fetchall()
            return {r["canonical_id"]: self._hydrate_canonical(r) for r in rows}
        finally:
            conn.close()

    def get_canonical_by_key(self, normalized_key: str) -> list[dict[str, Any]]:
        if not self.available():
            return []
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM canonical_concepts WHERE normalized_key = ?",
                (normalized_key,),
            ).fetchall()
            return [self._hydrate_canonical(r) for r in rows]
        finally:
            conn.close()

    #: Tables reachable through `get_row_by_id`, each pinned to its primary key.
    #: An allowlist rather than caller-supplied SQL identifiers, since table and
    #: column names cannot be parameterized.
    EXACT_LOOKUP_TABLES: dict[str, str] = {
        "canonical_concepts": "canonical_id",
        "concept_senses": "sense_id",
        "scientific_claims": "claim_id",
        "scientific_relationships": "rel_id",
        "math_expressions": "expr_id",
        "anomaly_reports": "report_id",
        "revision_history": "revision_id",
        "formal_mechanisms": "mechanism_id",
        "scientific_primitives": "primitive_id",
        "paper_checkpoints": "paper_hash",
        "provenance_records": "paper_hash",
    }

    def get_row_by_id(
        self, table: str, id_column: str, identifier: str
    ) -> dict[str, Any] | None:
        """Exact, single-row primary-key lookup against an allowlisted table.

        Returns None on a miss so callers can report NOT_FOUND. Never performs
        lexical, prefix or fuzzy matching.
        """
        if not self.available() or not identifier:
            return None
        expected = self.EXACT_LOOKUP_TABLES.get(table)
        if expected is None or expected != id_column:
            raise ValueError(
                f"get_row_by_id: ({table!r}, {id_column!r}) is not an allowlisted exact-lookup target"
            )
        conn = self._connect()
        try:
            row = conn.execute(
                f"SELECT * FROM {table} WHERE {id_column} = ?",  # noqa: S608 - allowlisted above
                (identifier,),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def get_canonical_by_id(self, canonical_id: str) -> dict[str, Any] | None:
        if not self.available():
            return None
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM canonical_concepts WHERE canonical_id = ?",
                (canonical_id,),
            ).fetchone()
            return self._hydrate_canonical(row) if row else None
        finally:
            conn.close()

    def search_canonical_concepts(
        self, query: str, limit: int = 15
    ) -> list[dict[str, Any]]:
        if not self.available() or not query.strip():
            return []
        q = query.strip().lower()
        conn = self._connect()
        try:
            # 1. Fast indexed FTS5 lookup first (sub-ms even at 100k+ concepts)
            fts_q = _fts_query(q)
            if fts_q:
                try:
                    rows = conn.execute(
                        """
                        SELECT c.* FROM canonical_concepts_fts f
                        JOIN canonical_concepts c ON c.rowid = f.rowid
                        WHERE canonical_concepts_fts MATCH ?
                        ORDER BY
                            CASE WHEN lower(c.preferred_name) = ? OR c.normalized_key = ? THEN 0
                                 WHEN lower(c.preferred_name) LIKE ? THEN 1
                                 ELSE 2 END,
                            bm25(canonical_concepts_fts) ASC,
                            c.supporting_papers_count DESC
                        LIMIT ?
                        """,
                        (fts_q, q, q, f"{q}%", limit),
                    ).fetchall()
                    if rows:
                        return [self._hydrate_canonical(r) for r in rows]
                except sqlite3.OperationalError:
                    pass

            # 2. Fallback to bounded LIKE scan when FTS5 unavailable or very short tokens
            like_q = f"%{q}%"
            rows = conn.execute(
                """
                SELECT * FROM canonical_concepts
                WHERE lower(preferred_name) LIKE ?
                   OR normalized_key LIKE ?
                   OR lower(aliases_json) LIKE ?
                   OR lower(acronym_expansions_json) LIKE ?
                   OR lower(definition) LIKE ?
                ORDER BY
                    CASE WHEN lower(preferred_name) = ? OR normalized_key = ? THEN 0
                         WHEN lower(preferred_name) LIKE ? THEN 1
                         ELSE 2 END,
                    supporting_papers_count DESC,
                    source_entity_count DESC
                LIMIT ?
                """,
                (like_q, like_q, like_q, like_q, like_q, q, q, f"{q}%", limit),
            ).fetchall()
            return [self._hydrate_canonical(r) for r in rows]
        finally:
            conn.close()

    def upsert_concept_sense(self, sense: dict[str, Any]) -> str:
        sid = sense.get("sense_id") or stable_id(
            "sense", f"{sense['normalized_term']}::{sense['canonical_id']}"
        )
        ts = now_iso()
        conn = self._connect()
        try:
            existing = conn.execute(
                "SELECT supporting_papers_json FROM concept_senses WHERE sense_id = ?",
                (sid,),
            ).fetchone()
            papers = _merge_unique_list(
                _jloads(existing["supporting_papers_json"], []) if existing else [],
                sense.get("supporting_papers") or [],
            )
            conn.execute(
                """
                INSERT INTO concept_senses (
                    sense_id, term, normalized_term, canonical_id, discipline,
                    mechanism_summary, inputs_outputs, governing_assumptions,
                    related_terms_json, disambiguation_clues, supporting_papers_json,
                    verification_status, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(sense_id) DO UPDATE SET
                    discipline = excluded.discipline,
                    mechanism_summary = CASE WHEN length(excluded.mechanism_summary) > length(concept_senses.mechanism_summary)
                                             THEN excluded.mechanism_summary ELSE concept_senses.mechanism_summary END,
                    inputs_outputs = COALESCE(NULLIF(excluded.inputs_outputs, ''), concept_senses.inputs_outputs),
                    governing_assumptions = COALESCE(NULLIF(excluded.governing_assumptions, ''), concept_senses.governing_assumptions),
                    related_terms_json = excluded.related_terms_json,
                    disambiguation_clues = excluded.disambiguation_clues,
                    supporting_papers_json = excluded.supporting_papers_json,
                    verification_status = excluded.verification_status,
                    updated_at = excluded.updated_at
                """,
                (
                    sid,
                    sense["term"],
                    sense["normalized_term"],
                    sense["canonical_id"],
                    sense.get("discipline", ""),
                    sense.get("mechanism_summary", ""),
                    sense.get("inputs_outputs", ""),
                    sense.get("governing_assumptions", ""),
                    json.dumps(sense.get("related_terms") or [], ensure_ascii=False),
                    json.dumps(
                        sense.get("disambiguation_clues") or [], ensure_ascii=False
                    ),
                    json.dumps(papers, ensure_ascii=False),
                    sense.get("verification_status", "candidate_available"),
                    ts,
                ),
            )
            conn.commit()
            return sid
        finally:
            conn.close()

    def get_senses_for_term(self, normalized_term: str) -> list[dict[str, Any]]:
        if not self.available():
            return []
        t = normalized_term.strip().lower()
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT s.*, c.preferred_name, c.definition AS canonical_definition,
                       c.disciplines_json, c.supporting_papers_count, c.ambiguity_score,
                       c.verification_status AS canonical_verification_status,
                       coalesce(c.lifecycle_state, 'provisional') AS canonical_lifecycle_state,
                       c.updated_at AS canonical_updated_at
                FROM concept_senses s
                JOIN canonical_concepts c ON c.canonical_id = s.canonical_id
                WHERE s.normalized_term = ? OR lower(s.term) = ?
                ORDER BY c.supporting_papers_count DESC, s.sense_id ASC
                """,
                (t, t),
            ).fetchall()
            out = []
            for r in rows:
                c_vstat = r["canonical_verification_status"]
                c_lstate = r["canonical_lifecycle_state"]
                c_sup = int(r["supporting_papers_count"])
                c_rev = compute_record_revision(
                    r["canonical_id"],
                    r["canonical_updated_at"],
                    c_vstat,
                    c_lstate,
                    str(c_sup),
                )
                out.append(
                    {
                        "sense_id": r["sense_id"],
                        "term": r["term"],
                        "normalized_term": r["normalized_term"],
                        "canonical_id": r["canonical_id"],
                        "preferred_name": r["preferred_name"],
                        "revision_id": c_rev,
                        "discipline": r["discipline"],
                        "mechanism_summary": r["mechanism_summary"],
                        "canonical_definition": r["canonical_definition"],
                        "inputs_outputs": r["inputs_outputs"],
                        "governing_assumptions": r["governing_assumptions"],
                        "related_terms": _jloads(r["related_terms_json"], []),
                        "disambiguation_clues": _jloads(r["disambiguation_clues"], []),
                        "supporting_papers": _jloads(r["supporting_papers_json"], []),
                        "supporting_papers_count": c_sup,
                        "verification_status": c_vstat,
                        "lifecycle_state": c_lstate,
                        "is_active": c_lstate not in ("superseded", "rejected"),
                        "sense_verification_status": r["verification_status"],
                    }
                )
            return out
        finally:
            conn.close()

    def upsert_concept_assignment(self, assignment: dict[str, Any]) -> str:
        rel_type = assignment.get("relation_type", "INSTANCE_OF")
        aid = assignment.get("assignment_id") or stable_id(
            "asgn",
            f"{assignment['source_concept_name']}::{rel_type}::{assignment['canonical_id']}",
        )
        ts = now_iso()
        conn = self._connect()
        try:
            existing = conn.execute(
                "SELECT evidence_papers_json FROM concept_assignments WHERE assignment_id = ?",
                (aid,),
            ).fetchone()
            papers = _merge_unique_list(
                _jloads(existing["evidence_papers_json"], []) if existing else [],
                assignment.get("evidence_papers") or [],
            )
            conn.execute(
                """
                INSERT INTO concept_assignments (
                    assignment_id, source_concept_name, normalized_source_name, canonical_id,
                    sense_id, relation_type, confidence, match_method, evidence_papers_json,
                    reversible_active, creation_method, verification_status,
                    consolidation_version, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(assignment_id) DO UPDATE SET
                    sense_id = COALESCE(NULLIF(excluded.sense_id, ''), concept_assignments.sense_id),
                    confidence = MAX(concept_assignments.confidence, excluded.confidence),
                    evidence_papers_json = excluded.evidence_papers_json,
                    reversible_active = excluded.reversible_active,
                    verification_status = excluded.verification_status,
                    updated_at = excluded.updated_at
                """,
                (
                    aid,
                    assignment["source_concept_name"],
                    assignment["normalized_source_name"],
                    assignment["canonical_id"],
                    assignment.get("sense_id", ""),
                    rel_type,
                    float(assignment.get("confidence", 0.5)),
                    assignment.get("match_method", "normalized_exact"),
                    json.dumps(papers, ensure_ascii=False),
                    1 if assignment.get("reversible_active", True) else 0,
                    assignment.get("creation_method", "semantic_candidate"),
                    assignment.get("verification_status", "candidate_available"),
                    ALGO_VERSION,
                    ts,
                    ts,
                ),
            )
            conn.commit()
            return aid
        finally:
            conn.close()

    def revert_concept_assignment(self, assignment_id: str) -> bool:
        """Reversibly deactivate a canonical assignment without deleting audit history."""
        conn = self._connect()
        try:
            cur = conn.execute(
                "UPDATE concept_assignments SET reversible_active = 0, verification_status = 'rejected', updated_at = ? WHERE assignment_id = ?",
                (now_iso(), assignment_id),
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()

    def get_assignments_for_source(
        self, source_concept_name: str
    ) -> list[dict[str, Any]]:
        if not self.available():
            return []
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT a.*, c.preferred_name, c.definition, c.disciplines_json,
                       c.verification_status AS canonical_verification_status,
                       coalesce(c.lifecycle_state, 'provisional') AS canonical_lifecycle_state,
                       c.supporting_papers_count AS canonical_supporting_papers_count,
                       c.updated_at AS canonical_updated_at
                FROM concept_assignments a
                JOIN canonical_concepts c ON c.canonical_id = a.canonical_id
                WHERE a.reversible_active = 1
                  AND (a.source_concept_name = ? OR a.normalized_source_name = ?)
                ORDER BY a.confidence DESC
                """,
                (source_concept_name, source_concept_name.strip().lower()),
            ).fetchall()
            return [
                {
                    "assignment_id": r["assignment_id"],
                    "source_concept_name": r["source_concept_name"],
                    "canonical_id": r["canonical_id"],
                    "preferred_name": r["preferred_name"],
                    "definition": r["definition"],
                    "disciplines": _jloads(r["disciplines_json"], []),
                    "sense_id": r["sense_id"],
                    "relation_type": r["relation_type"],
                    "confidence": float(r["confidence"]),
                    "match_method": r["match_method"],
                    "evidence_papers": _jloads(r["evidence_papers_json"], []),
                    "creation_method": r["creation_method"],
                    # Authoritative canonical state (NEVER conflated with assignment state!)
                    "verification_status": r["canonical_verification_status"],
                    "lifecycle_state": r["canonical_lifecycle_state"],
                    "is_active": r["canonical_lifecycle_state"]
                    not in ("superseded", "rejected"),
                    "supporting_papers_count": int(
                        r["canonical_supporting_papers_count"]
                    ),
                    "revision_id": compute_record_revision(
                        r["canonical_id"],
                        r["canonical_updated_at"],
                        r["canonical_verification_status"],
                        r["canonical_lifecycle_state"],
                        str(int(r["canonical_supporting_papers_count"])),
                    ),
                    # Separate assignment-level verification status
                    "assignment_verification_status": r["verification_status"],
                }
                for r in rows
            ]
        finally:
            conn.close()

    # ── Scientific Primitives & Formal Mechanisms ────────────────────────────

    def upsert_primitive(self, prim: dict[str, Any]) -> str:
        pid = prim.get("primitive_id") or stable_id("prim", prim["name"])
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT INTO scientific_primitives (
                    primitive_id, name, category, description, input_signature,
                    output_signature, invariants_json, formal_template, is_seed,
                    version, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(primitive_id) DO UPDATE SET
                    name = excluded.name,
                    category = excluded.category,
                    description = excluded.description,
                    input_signature = excluded.input_signature,
                    output_signature = excluded.output_signature,
                    invariants_json = excluded.invariants_json,
                    formal_template = excluded.formal_template,
                    updated_at = excluded.updated_at
                """,
                (
                    pid,
                    prim["name"],
                    prim.get("category", ""),
                    prim.get("description", ""),
                    prim.get("input_signature", ""),
                    prim.get("output_signature", ""),
                    json.dumps(prim.get("invariants") or [], ensure_ascii=False),
                    prim.get("formal_template", ""),
                    1 if prim.get("is_seed", True) else 0,
                    prim.get("version", ALGO_VERSION),
                    now_iso(),
                ),
            )
            conn.commit()
            return pid
        finally:
            conn.close()

    def list_primitives(self) -> list[dict[str, Any]]:
        if not self.available():
            return []
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM scientific_primitives ORDER BY is_seed DESC, name ASC"
            ).fetchall()
            return [
                {
                    "primitive_id": r["primitive_id"],
                    "name": r["name"],
                    "category": r["category"],
                    "description": r["description"],
                    "input_signature": r["input_signature"],
                    "output_signature": r["output_signature"],
                    "invariants": _jloads(r["invariants_json"], []),
                    "formal_template": r["formal_template"],
                    "is_seed": bool(r["is_seed"]),
                    "version": r["version"],
                }
                for r in rows
            ]
        finally:
            conn.close()

    def upsert_mechanism(self, mech: dict[str, Any]) -> str:
        mid = mech.get("mechanism_id") or stable_id("mech", mech["name"])
        ts = now_iso()
        conn = self._connect()
        try:
            existing = conn.execute(
                "SELECT * FROM formal_mechanisms WHERE mechanism_id = ?", (mid,)
            ).fetchone()
            if existing:
                aliases = _merge_unique_list(
                    _jloads(existing["aliases_json"], []), mech.get("aliases") or []
                )
                domains = _merge_unique_list(
                    _jloads(existing["applicable_domains_json"], []),
                    mech.get("applicable_domains") or [],
                )
                src_ent = _merge_unique_list(
                    _jloads(existing["source_entities_json"], []),
                    mech.get("source_entities") or [],
                )
                src_psg = _merge_unique_list(
                    _jloads(existing["source_passages_json"], []),
                    mech.get("source_passages") or [],
                )
                cand_eq = _merge_unique_list(
                    _jloads(existing["candidate_equivalences_json"], []),
                    mech.get("candidate_equivalences") or [],
                )
                lims = _merge_unique_list(
                    _jloads(existing["known_limitations_json"], []),
                    mech.get("known_limitations") or [],
                )
                impls = _merge_unique_list(
                    _jloads(existing["implementation_refs_json"], []),
                    mech.get("implementation_references") or [],
                )
                assumptions = _merge_unique_list(
                    _jloads(existing["assumptions_json"], []),
                    mech.get("assumptions") or [],
                )
                invariants = _merge_unique_list(
                    _jloads(existing["invariants_json"], []),
                    mech.get("invariants") or [],
                )
                equations = _merge_unique_list(
                    _jloads(existing["equations_json"], []), mech.get("equations") or []
                )
                conn.execute(
                    """
                    UPDATE formal_mechanisms SET
                        name = ?, aliases_json = ?, description = ?,
                        canonical_concept_id = COALESCE(NULLIF(?, ''), canonical_concept_id),
                        input_types_json = ?, output_types_json = ?, parameters_json = ?,
                        equations_json = ?, assumptions_json = ?, constraints_json = ?,
                        invariants_json = ?, computational_ops_json = ?, composition_graph_json = ?,
                        complexity = COALESCE(NULLIF(?, ''), complexity),
                        applicable_domains_json = ?, source_entities_json = ?,
                        source_passages_json = ?, candidate_equivalences_json = ?,
                        known_limitations_json = ?, verification_status = ?,
                        implementation_refs_json = ?, fundamentality_score = ?,
                        version = ?, updated_at = ?
                    WHERE mechanism_id = ?
                    """,
                    (
                        mech.get("name") or existing["name"],
                        json.dumps(aliases, ensure_ascii=False),
                        mech.get("description") or existing["description"],
                        mech.get("canonical_concept_id", ""),
                        json.dumps(
                            mech.get("input_types")
                            or _jloads(existing["input_types_json"], []),
                            ensure_ascii=False,
                        ),
                        json.dumps(
                            mech.get("output_types")
                            or _jloads(existing["output_types_json"], []),
                            ensure_ascii=False,
                        ),
                        json.dumps(
                            mech.get("parameters")
                            or _jloads(existing["parameters_json"], []),
                            ensure_ascii=False,
                        ),
                        json.dumps(equations, ensure_ascii=False),
                        json.dumps(assumptions, ensure_ascii=False),
                        json.dumps(
                            mech.get("constraints")
                            or _jloads(existing["constraints_json"], []),
                            ensure_ascii=False,
                        ),
                        json.dumps(invariants, ensure_ascii=False),
                        json.dumps(
                            mech.get("computational_operations")
                            or _jloads(existing["computational_ops_json"], []),
                            ensure_ascii=False,
                        ),
                        json.dumps(
                            mech.get("composition_graph")
                            or _jloads(existing["composition_graph_json"], {}),
                            ensure_ascii=False,
                        ),
                        mech.get("complexity", ""),
                        json.dumps(domains, ensure_ascii=False),
                        json.dumps(src_ent, ensure_ascii=False),
                        json.dumps(src_psg, ensure_ascii=False),
                        json.dumps(cand_eq, ensure_ascii=False),
                        json.dumps(lims, ensure_ascii=False),
                        mech.get("verification_status")
                        or existing["verification_status"],
                        json.dumps(impls, ensure_ascii=False),
                        float(
                            mech.get(
                                "fundamentality_score", existing["fundamentality_score"]
                            )
                        ),
                        mech.get("version", ALGO_VERSION),
                        ts,
                        mid,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO formal_mechanisms (
                        mechanism_id, name, aliases_json, description, canonical_concept_id,
                        input_types_json, output_types_json, parameters_json, equations_json,
                        assumptions_json, constraints_json, invariants_json,
                        computational_ops_json, composition_graph_json, complexity,
                        applicable_domains_json, source_entities_json, source_passages_json,
                        candidate_equivalences_json, known_limitations_json,
                        verification_status, implementation_refs_json,
                        fundamentality_score, version, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        mid,
                        mech["name"],
                        json.dumps(mech.get("aliases") or [], ensure_ascii=False),
                        mech.get("description", ""),
                        mech.get("canonical_concept_id", ""),
                        json.dumps(mech.get("input_types") or [], ensure_ascii=False),
                        json.dumps(mech.get("output_types") or [], ensure_ascii=False),
                        json.dumps(mech.get("parameters") or [], ensure_ascii=False),
                        json.dumps(mech.get("equations") or [], ensure_ascii=False),
                        json.dumps(mech.get("assumptions") or [], ensure_ascii=False),
                        json.dumps(mech.get("constraints") or [], ensure_ascii=False),
                        json.dumps(mech.get("invariants") or [], ensure_ascii=False),
                        json.dumps(
                            mech.get("computational_operations") or [],
                            ensure_ascii=False,
                        ),
                        json.dumps(
                            mech.get("composition_graph") or {}, ensure_ascii=False
                        ),
                        mech.get("complexity", ""),
                        json.dumps(
                            mech.get("applicable_domains") or [], ensure_ascii=False
                        ),
                        json.dumps(
                            mech.get("source_entities") or [], ensure_ascii=False
                        ),
                        json.dumps(
                            mech.get("source_passages") or [], ensure_ascii=False
                        ),
                        json.dumps(
                            mech.get("candidate_equivalences") or [], ensure_ascii=False
                        ),
                        json.dumps(
                            mech.get("known_limitations") or [], ensure_ascii=False
                        ),
                        mech.get("verification_status", "candidate_available"),
                        json.dumps(
                            mech.get("implementation_references") or [],
                            ensure_ascii=False,
                        ),
                        float(mech.get("fundamentality_score", 0.0)),
                        mech.get("version", ALGO_VERSION),
                        ts,
                        ts,
                    ),
                )
            # Persist additive metadata columns (origin_type, lifecycle_state, fundamentality_breakdown, ranking_version)
            # Invariant: top-level fundamentality_score MUST ALWAYS agree with fundamentality_breakdown['score'].
            origin = mech.get("origin_type") or (
                "auto_mined_candidate"
                if mid.startswith("mech_mined_")
                else "manually_seeded"
            )
            lstate = mech.get("lifecycle_state") or "current"
            breakdown = mech.get("fundamentality_breakdown")
            rver = (
                mech.get("ranking_version")
                or (
                    breakdown.get("ranking_version")
                    if isinstance(breakdown, dict)
                    else None
                )
                or "fundamentality_v1"
            )
            if isinstance(breakdown, dict) and breakdown:
                f_score = float(
                    mech.get(
                        "fundamentality_score",
                        breakdown.get("score", 0.0),
                    )
                )
                if (
                    "score" in breakdown
                    and abs(float(breakdown["score"]) - f_score) > 1e-6
                ):
                    # Prefer breakdown's deterministic score when breakdown was recomputed alongside score
                    f_score = float(breakdown["score"])
                breakdown = {
                    **breakdown,
                    "score": round(f_score, 4),
                    "ranking_version": rver,
                }
                conn.execute(
                    """
                    UPDATE formal_mechanisms
                    SET fundamentality_score = ?, origin_type = ?, lifecycle_state = ?,
                        fundamentality_breakdown_json = ?, ranking_version = ?
                    WHERE mechanism_id = ?
                    """,
                    (
                        round(f_score, 4),
                        origin,
                        lstate,
                        json.dumps(breakdown, ensure_ascii=False),
                        rver,
                        mid,
                    ),
                )
            else:
                conn.execute(
                    "UPDATE formal_mechanisms SET origin_type = ?, lifecycle_state = ?, ranking_version = ? WHERE mechanism_id = ?",
                    (origin, lstate, rver, mid),
                )
            conn.commit()
            return mid
        finally:
            conn.close()

    def _hydrate_mechanism(self, row: sqlite3.Row) -> dict[str, Any]:
        keys = row.keys()
        lstate = row["lifecycle_state"] if "lifecycle_state" in keys else "current"
        breakdown = _jloads(
            row["fundamentality_breakdown_json"]
            if "fundamentality_breakdown_json" in keys
            else "{}",
            {},
        )
        rver = (
            row["ranking_version"]
            if "ranking_version" in keys and row["ranking_version"]
            else breakdown.get("ranking_version", "fundamentality_v1")
        )
        rev_id = compute_record_revision(
            row["mechanism_id"],
            row["updated_at"],
            row["verification_status"],
            lstate,
            f"{float(row['fundamentality_score']):.4f}|{rver}",
        )
        return {
            "mechanism_id": row["mechanism_id"],
            "revision_id": rev_id,
            "name": row["name"],
            "aliases": _jloads(row["aliases_json"], []),
            "description": row["description"],
            "canonical_concept_id": row["canonical_concept_id"],
            "input_types": _jloads(row["input_types_json"], []),
            "output_types": _jloads(row["output_types_json"], []),
            "parameters": _jloads(row["parameters_json"], []),
            "equations": _jloads(row["equations_json"], []),
            "assumptions": _jloads(row["assumptions_json"], []),
            "constraints": _jloads(row["constraints_json"], []),
            "invariants": _jloads(row["invariants_json"], []),
            "computational_operations": _jloads(row["computational_ops_json"], []),
            "composition_graph": _jloads(row["composition_graph_json"], {}),
            "complexity": row["complexity"],
            "applicable_domains": _jloads(row["applicable_domains_json"], []),
            "source_entities": _jloads(row["source_entities_json"], []),
            "source_passages": _jloads(row["source_passages_json"], []),
            "candidate_equivalences": _jloads(row["candidate_equivalences_json"], []),
            "known_limitations": _jloads(row["known_limitations_json"], []),
            "verification_status": row["verification_status"],
            "implementation_references": _jloads(row["implementation_refs_json"], []),
            "fundamentality_score": float(row["fundamentality_score"]),
            "ranking_version": rver,
            "origin_type": row["origin_type"]
            if "origin_type" in keys
            else (
                "auto_mined_candidate"
                if str(row["mechanism_id"]).startswith("mech_mined_")
                else "manually_seeded"
            ),
            "lifecycle_state": lstate,
            "fundamentality_breakdown": breakdown,
            "version": row["version"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def get_mechanism(self, mechanism_id_or_name: str) -> dict[str, Any] | None:
        if not self.available() or not mechanism_id_or_name.strip():
            return None
        q = mechanism_id_or_name.strip()
        ql = q.lower()
        conn = self._connect()
        try:
            row = conn.execute(
                """
                SELECT * FROM formal_mechanisms
                WHERE mechanism_id = ?
                   OR lower(name) = ?
                   OR lower(aliases_json) LIKE ?
                ORDER BY CASE WHEN mechanism_id = ? OR lower(name) = ? THEN 0 ELSE 1 END,
                         fundamentality_score DESC
                LIMIT 1
                """,
                (q, ql, f'%"{ql}"%', q, ql),
            ).fetchone()
            if not row:
                row = conn.execute(
                    """
                    SELECT * FROM formal_mechanisms
                    WHERE lower(name) LIKE ? OR lower(aliases_json) LIKE ?
                    ORDER BY fundamentality_score DESC LIMIT 1
                    """,
                    (f"%{ql}%", f"%{ql}%"),
                ).fetchone()
            return self._hydrate_mechanism(row) if row else None
        finally:
            conn.close()

    def search_mechanisms(
        self, query: str, limit: int = 10, *, min_score: float = 0.85
    ) -> list[dict[str, Any]]:
        """Sense-aware, stopword-filtered mechanism search.

        Rejects generic single-token lexical false positives (e.g. 'activation function'
        matching 'neural'/'function' inside DDPM) by requiring domain/mechanism-specific
        overlap and excluding rejected/superseded mechanisms.
        """
        if not self.available():
            return []
        generic_mech_stops = frozenset(
            {
                "the",
                "and",
                "for",
                "with",
                "that",
                "this",
                "from",
                "into",
                "over",
                "to",
                "model",
                "models",
                "method",
                "methods",
                "function",
                "functions",
                "neural",
                "network",
                "networks",
                "layer",
                "layers",
                "process",
                "system",
                "systems",
                "mechanism",
                "mechanisms",
                "based",
                "learning",
                "algorithm",
                "algorithms",
                "operation",
                "operations",
                "value",
                "values",
                "input",
                "output",
                "data",
                "deep",
                "training",
                "inference",
                "approach",
                "how",
                "what",
                "why",
                "does",
                "can",
                "related",
                "between",
                "under",
                "using",
                "scale",
                "scaling",
                "scaled",
                "efficient",
                "efficiently",
                "efficiency",
                "large",
                "small",
                "fast",
                "slow",
                "high",
                "low",
                "billion",
                "million",
                "edge",
                "edges",
                "node",
                "nodes",
                "problem",
                "performance",
            }
        )
        raw_tokens = list(
            dict.fromkeys(
                t.lower()
                for t in re.findall(r"[A-Za-z0-9]+", (query or "").replace("-", " "))
                if len(t) >= 2
            )
        )
        specific_tokens = [t for t in raw_tokens if t not in generic_mech_stops]
        conn = self._connect()
        try:
            ql = (query or "").strip().lower()
            if not ql:
                rows = conn.execute(
                    """
                    SELECT * FROM formal_mechanisms
                    WHERE coalesce(lifecycle_state, 'current') NOT IN ('rejected', 'superseded')
                    ORDER BY fundamentality_score DESC LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
                return [self._hydrate_mechanism(r) for r in rows]

            rows: list[sqlite3.Row] = []
            fts_seed = " ".join(specific_tokens) if specific_tokens else ql
            fts_q = _fts_query(fts_seed)
            if fts_q:
                try:
                    rows = conn.execute(
                        """
                        SELECT m.* FROM formal_mechanisms_fts f
                        JOIN formal_mechanisms m ON m.rowid = f.rowid
                        WHERE formal_mechanisms_fts MATCH ?
                          AND coalesce(m.lifecycle_state, 'current') NOT IN ('rejected', 'superseded')
                        ORDER BY bm25(formal_mechanisms_fts) ASC, m.fundamentality_score DESC
                        LIMIT ?
                        """,
                        (fts_q, max(limit * 4, 40)),
                    ).fetchall()
                except sqlite3.OperationalError:
                    rows = []
            if not rows and specific_tokens:
                rows = conn.execute(
                    """
                    SELECT * FROM formal_mechanisms
                    WHERE coalesce(lifecycle_state, 'current') NOT IN ('rejected', 'superseded')
                    ORDER BY fundamentality_score DESC LIMIT 200
                    """
                ).fetchall()

            scored: list[tuple[float, dict[str, Any]]] = []
            match_tokens = specific_tokens or raw_tokens
            for r in rows:
                m = self._hydrate_mechanism(r)
                if m.get("lifecycle_state") in ("rejected", "superseded"):
                    continue
                name_blob = (m["name"] + " " + " ".join(m["aliases"])).lower()
                struct_blob = " ".join(
                    [
                        " ".join(m["equations"]),
                        " ".join(m["computational_operations"]),
                        " ".join(m["invariants"]),
                        " ".join(m["input_types"]),
                        " ".join(m["output_types"]),
                        " ".join(m["applicable_domains"]),
                    ]
                ).lower()
                desc_blob = m["description"].lower()
                full_blob = f"{name_blob} {struct_blob} {desc_blob}"

                # Word-boundary token hits (prevents prefix/substring false positives like 'scale' -> 'scaled')
                name_hits = sum(
                    1
                    for t in match_tokens
                    if re.search(
                        rf"(?<![a-z0-9]){re.escape(t)}s?(?![a-z0-9])", name_blob
                    )
                )
                struct_hits = sum(
                    1
                    for t in match_tokens
                    if re.search(
                        rf"(?<![a-z0-9]){re.escape(t)}s?(?![a-z0-9])", struct_blob
                    )
                )
                desc_hits = sum(
                    1
                    for t in match_tokens
                    if re.search(
                        rf"(?<![a-z0-9]){re.escape(t)}s?(?![a-z0-9])", desc_blob
                    )
                )
                total_distinct = sum(
                    1
                    for t in match_tokens
                    if re.search(
                        rf"(?<![a-z0-9]){re.escape(t)}s?(?![a-z0-9])", full_blob
                    )
                )
                if total_distinct == 0:
                    continue
                # If query has specific tokens, require at least one specific hit in name/structure,
                # or >=2 distinct specific hits in description (blocks single-word lexical accidents!)
                if (
                    specific_tokens
                    and name_hits == 0
                    and struct_hits == 0
                    and desc_hits < 2
                ):
                    continue

                exact_name_or_alias = ql == m["name"].strip().lower() or ql in {
                    a.strip().lower() for a in m["aliases"]
                }
                phrase_bonus = (
                    4.0
                    if exact_name_or_alias
                    else (2.5 if ql in name_blob else (1.2 if ql in full_blob else 0.0))
                )
                coverage = total_distinct / float(max(1, len(match_tokens)))
                relevance = (
                    name_hits * 1.6
                    + struct_hits * 0.9
                    + desc_hits * 0.35
                    + coverage * 1.5
                    + phrase_bonus
                )
                if relevance < min_score:
                    continue
                stale_penalty = 0.5 if m.get("lifecycle_state") == "stale" else 0.0
                intrinsic_f = float(m["fundamentality_score"])
                composite = relevance + intrinsic_f * 0.6 - stale_penalty
                # Explicitly separate intrinsic mechanism ranking, query retrieval relevance, and composite ranking
                m["intrinsic_fundamentality_score"] = round(intrinsic_f, 4)
                m["query_relevance_score"] = round(relevance, 3)
                m["composite_ranking_score"] = round(composite, 3)
                m["retrieval_score"] = round(composite, 3)
                m["score_roles"] = {
                    "intrinsic_fundamentality_score": "Query-independent mechanism heuristic (identical to fundamentality_breakdown.score).",
                    "query_relevance_score": "Query-dependent lexical and structural match score.",
                    "composite_ranking_score": "Blended retrieval ordering: query_relevance_score + 0.6 * intrinsic_fundamentality_score - stale_penalty.",
                }
                m["relevance_match_kind"] = (
                    "direct_mechanism_match"
                    if (name_hits > 0 or phrase_bonus >= 2.0)
                    else "structural_or_domain_match"
                )
                scored.append((composite, m))
            scored.sort(key=lambda x: x[0], reverse=True)
            return [m for _, m in scored[:limit]]
        finally:
            conn.close()

    # ── Math Expressions ─────────────────────────────────────────────────────

    def upsert_math_expression(self, expr: dict[str, Any]) -> str:
        eid = expr.get("expr_id") or stable_id(
            "expr", f"{expr.get('mechanism_id', '')}::{expr['raw_latex']}"
        )
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT INTO math_expressions (
                    expr_id, mechanism_id, source_paper_hash, raw_latex,
                    normalized_expr, canonical_sympy, free_variables_json,
                    bound_variables_json, alpha_signature, domain_assumptions_json,
                    parse_status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(expr_id) DO UPDATE SET
                    normalized_expr = excluded.normalized_expr,
                    canonical_sympy = excluded.canonical_sympy,
                    free_variables_json = excluded.free_variables_json,
                    bound_variables_json = excluded.bound_variables_json,
                    alpha_signature = excluded.alpha_signature,
                    domain_assumptions_json = excluded.domain_assumptions_json,
                    parse_status = excluded.parse_status
                """,
                (
                    eid,
                    expr.get("mechanism_id", ""),
                    expr.get("source_paper_hash", ""),
                    expr["raw_latex"],
                    expr.get("normalized_expr", ""),
                    expr.get("canonical_sympy", ""),
                    json.dumps(expr.get("free_variables") or [], ensure_ascii=False),
                    json.dumps(expr.get("bound_variables") or [], ensure_ascii=False),
                    expr.get("alpha_signature", ""),
                    json.dumps(
                        expr.get("domain_assumptions") or [], ensure_ascii=False
                    ),
                    expr.get("parse_status", "unparsed"),
                    now_iso(),
                ),
            )
            conn.commit()
            return eid
        finally:
            conn.close()

    def get_expressions_for_mechanism(self, mechanism_id: str) -> list[dict[str, Any]]:
        if not self.available():
            return []
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM math_expressions WHERE mechanism_id = ?", (mechanism_id,)
            ).fetchall()
            return [
                {
                    "expr_id": r["expr_id"],
                    "mechanism_id": r["mechanism_id"],
                    "source_paper_hash": r["source_paper_hash"],
                    "raw_latex": r["raw_latex"],
                    "normalized_expr": r["normalized_expr"],
                    "canonical_sympy": r["canonical_sympy"],
                    "free_variables": _jloads(r["free_variables_json"], []),
                    "bound_variables": _jloads(r["bound_variables_json"], []),
                    "alpha_signature": r["alpha_signature"],
                    "domain_assumptions": _jloads(r["domain_assumptions_json"], []),
                    "parse_status": r["parse_status"],
                }
                for r in rows
            ]
        finally:
            conn.close()

    # ── Scientific Relationships (G_4) ───────────────────────────────────────

    def upsert_relationship(self, rel: dict[str, Any]) -> str:
        rtype = rel["rel_type"].upper()
        if rtype not in SCIENTIFIC_RELATIONSHIP_TYPES:
            raise ValueError(f"Unsupported scientific relationship type: {rtype}")
        cmethod = rel.get("creation_method", "semantic_candidate")
        if cmethod not in RELATIONSHIP_CREATION_METHODS:
            cmethod = "semantic_candidate"
        rid = rel.get("rel_id") or stable_id(
            "srel",
            f"{rel['source_type']}:{rel['source_id']}::{rtype}::{rel['target_type']}:{rel['target_id']}",
        )
        ts = now_iso()
        conn = self._connect()
        try:
            existing = conn.execute(
                "SELECT supporting_papers_json, supporting_passages_json FROM scientific_relationships WHERE rel_id = ?",
                (rid,),
            ).fetchone()
            papers = _merge_unique_list(
                _jloads(existing["supporting_papers_json"], []) if existing else [],
                rel.get("supporting_papers") or [],
            )
            passages = _merge_unique_list(
                _jloads(existing["supporting_passages_json"], []) if existing else [],
                rel.get("supporting_passages") or [],
            )
            conn.execute(
                """
                INSERT INTO scientific_relationships (
                    rel_id, rel_type, source_type, source_id, target_type, target_id,
                    supporting_papers_json, supporting_passages_json, conditions_json,
                    variable_mapping_json, parameter_mapping_json, preserved_invariants_json,
                    failure_conditions_json, derivation, creation_method,
                    verification_status, verification_method, consolidation_version,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(rel_id) DO UPDATE SET
                    supporting_papers_json = excluded.supporting_papers_json,
                    supporting_passages_json = excluded.supporting_passages_json,
                    conditions_json = excluded.conditions_json,
                    variable_mapping_json = excluded.variable_mapping_json,
                    parameter_mapping_json = excluded.parameter_mapping_json,
                    preserved_invariants_json = excluded.preserved_invariants_json,
                    failure_conditions_json = excluded.failure_conditions_json,
                    derivation = excluded.derivation,
                    creation_method = excluded.creation_method,
                    verification_status = excluded.verification_status,
                    verification_method = excluded.verification_method,
                    updated_at = excluded.updated_at
                """,
                (
                    rid,
                    rtype,
                    rel["source_type"],
                    rel["source_id"],
                    rel["target_type"],
                    rel["target_id"],
                    json.dumps(papers, ensure_ascii=False),
                    json.dumps(passages, ensure_ascii=False),
                    json.dumps(rel.get("conditions") or [], ensure_ascii=False),
                    json.dumps(rel.get("variable_mapping") or {}, ensure_ascii=False),
                    json.dumps(rel.get("parameter_mapping") or {}, ensure_ascii=False),
                    json.dumps(
                        rel.get("preserved_invariants") or [], ensure_ascii=False
                    ),
                    json.dumps(rel.get("failure_conditions") or [], ensure_ascii=False),
                    rel.get("derivation", ""),
                    cmethod,
                    rel.get("verification_status", "candidate_available"),
                    rel.get("verification_method", ""),
                    ALGO_VERSION,
                    ts,
                    ts,
                ),
            )
            conn.commit()
            return rid
        finally:
            conn.close()

    def _hydrate_relationship(self, r: sqlite3.Row) -> dict[str, Any]:
        return {
            "rel_id": r["rel_id"],
            "rel_type": r["rel_type"],
            "source_type": r["source_type"],
            "source_id": r["source_id"],
            "target_type": r["target_type"],
            "target_id": r["target_id"],
            "supporting_papers": _jloads(r["supporting_papers_json"], []),
            "supporting_passages": _jloads(r["supporting_passages_json"], []),
            "conditions": _jloads(r["conditions_json"], []),
            "variable_mapping": _jloads(r["variable_mapping_json"], {}),
            "parameter_mapping": _jloads(r["parameter_mapping_json"], {}),
            "preserved_invariants": _jloads(r["preserved_invariants_json"], []),
            "failure_conditions": _jloads(r["failure_conditions_json"], []),
            "derivation": r["derivation"],
            "creation_method": r["creation_method"],
            "verification_status": r["verification_status"],
            "verification_method": r["verification_method"],
            "consolidation_version": r["consolidation_version"],
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
        }

    def get_relationships(
        self,
        *,
        entity_id: str | None = None,
        rel_types: list[str] | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        if not self.available():
            return []
        clauses = []
        params: list[Any] = []
        if entity_id:
            clauses.append("(source_id = ? OR target_id = ?)")
            params.extend([entity_id, entity_id])
        if rel_types:
            placeholders = ",".join("?" for _ in rel_types)
            clauses.append(f"rel_type IN ({placeholders})")
            params.extend([r.upper() for r in rel_types])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        conn = self._connect()
        try:
            rows = conn.execute(
                f"SELECT * FROM scientific_relationships {where} ORDER BY verification_status DESC, updated_at DESC LIMIT ?",
                params,
            ).fetchall()
            return [self._hydrate_relationship(r) for r in rows]
        finally:
            conn.close()

    # ── Epistemic Classifications ────────────────────────────────────────────

    def upsert_epistemic(self, item: dict[str, Any]) -> str:
        iid = item.get("item_id") or stable_id(
            "epi", f"{item['paper_hash']}::{item['entity_type']}::{item['entity_name']}"
        )
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT INTO epistemic_classifications (
                    item_id, paper_hash, entity_type, entity_name, epistemic_class,
                    proof_status, document_type, warning, rationale, classified_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(item_id) DO UPDATE SET
                    epistemic_class = excluded.epistemic_class,
                    proof_status = excluded.proof_status,
                    document_type = excluded.document_type,
                    warning = excluded.warning,
                    rationale = excluded.rationale,
                    classified_at = excluded.classified_at
                """,
                (
                    iid,
                    item["paper_hash"],
                    item["entity_type"],
                    item["entity_name"],
                    item["epistemic_class"],
                    item.get("proof_status", "unverified"),
                    item.get("document_type", "unknown_document"),
                    item.get("warning") or "",
                    item.get("rationale", ""),
                    now_iso(),
                ),
            )
            conn.commit()
            return iid
        finally:
            conn.close()

    def get_epistemic_for_entities(
        self, entity_names: list[str]
    ) -> dict[str, dict[str, Any]]:
        if not self.available() or not entity_names:
            return {}
        unique = list(dict.fromkeys(entity_names))
        placeholders = ",".join("?" for _ in unique)
        conn = self._connect()
        try:
            rows = conn.execute(
                f"SELECT * FROM epistemic_classifications WHERE entity_name IN ({placeholders})",
                unique,
            ).fetchall()
            return {r["entity_name"]: dict(r) for r in rows}
        finally:
            conn.close()

    # ── Coverage & Completeness Accounting (Section 18) ──────────────────────

    def get_coverage_stats(
        self, *, total_source_papers: int | None = None
    ) -> dict[str, Any]:
        if not self.available():
            return {
                "available": False,
                "control": self.get_control(),
            }
        conn = self._connect()
        try:
            ctrl = self.get_control()

            ckpt_rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM paper_checkpoints GROUP BY status"
            ).fetchall()
            ckpt_counts = {r["status"]: int(r["cnt"]) for r in ckpt_rows}
            completed_papers = ckpt_counts.get("completed", 0)
            failed_papers = ckpt_counts.get("failed", 0)
            pending_papers = ckpt_counts.get("pending", 0)

            prov_rows = conn.execute(
                "SELECT verification_status, COUNT(*) AS cnt FROM provenance_records GROUP BY verification_status"
            ).fetchall()
            prov_counts = {r["verification_status"]: int(r["cnt"]) for r in prov_rows}
            prov_total = sum(prov_counts.values())
            prov_verified = prov_counts.get("source_verified", 0) + prov_counts.get(
                "source_available", 0
            )
            prov_unresolved = prov_total - prov_verified

            # Orthogonal Section-6 provenance dimensions (explicitly non-linear)
            dim_rows = conn.execute(
                """
                SELECT
                    SUM(CASE WHEN in_sqlite = 1 THEN 1 ELSE 0 END) AS sqlite_present,
                    SUM(CASE WHEN in_sqlite = 0 AND verification_status = 'neo4j_only' THEN 1 ELSE 0 END) AS neo4j_only_presence,
                    SUM(CASE WHEN verified_pdf_path <> '' OR verification_status IN ('source_verified', 'source_available') THEN 1 ELSE 0 END) AS local_pdf_or_source,
                    SUM(CASE WHEN in_ocr_cache = 1 THEN 1 ELSE 0 END) AS ocr_cache_present,
                    SUM(CASE WHEN verified_sha256_prefix <> '' OR verification_status = 'source_verified' THEN 1 ELSE 0 END) AS sha256_verified,
                    SUM(CASE WHEN verified_pdf_path <> '' OR in_ocr_cache = 1 OR verification_status IN ('source_verified', 'source_available') THEN 1 ELSE 0 END) AS verbatim_passage_capable,
                    SUM(CASE WHEN in_sqlite = 1 AND verified_pdf_path = '' AND in_ocr_cache = 0 AND verification_status NOT IN ('source_verified', 'source_available') THEN 1 ELSE 0 END) AS extracted_sections_only
                FROM provenance_records
                """
            ).fetchone()
            prov_dimensions = {
                "semantics_note": "Independent orthogonal dimensions; documents do not follow a single linear provenance lifecycle.",
                "consolidation_processing_state": {
                    "consolidated": completed_papers,
                    "awaiting_consolidation": (
                        max(0, int(total_source_papers) - completed_papers)
                        if total_source_papers is not None
                        else pending_papers
                    ),
                    "failed": failed_papers,
                },
                "document_store_presence": {
                    "sqlite_present": int(dim_rows["sqlite_present"] or 0),
                    "neo4j_only": int(dim_rows["neo4j_only_presence"] or 0),
                },
                "original_source_availability": {
                    "local_pdf_or_source_accessible": int(
                        dim_rows["local_pdf_or_source"] or 0
                    ),
                    "ocr_cache_present": int(dim_rows["ocr_cache_present"] or 0),
                    "no_local_original_source": max(
                        0,
                        prov_total - int(dim_rows["verbatim_passage_capable"] or 0),
                    ),
                },
                "source_identity_verification": {
                    "sha256_verified": int(dim_rows["sha256_verified"] or 0),
                    "unhashed_or_unverified": max(
                        0, prov_total - int(dim_rows["sha256_verified"] or 0)
                    ),
                },
                "passage_retrieval_capability": {
                    "verbatim_pdf_or_ocr": int(
                        dim_rows["verbatim_passage_capable"] or 0
                    ),
                    "extracted_sections_only": int(
                        dim_rows["extracted_sections_only"] or 0
                    ),
                    "unavailable_neo4j_only": int(dim_rows["neo4j_only_presence"] or 0),
                },
            }

            cc_total = conn.execute(
                "SELECT COUNT(*) FROM canonical_concepts"
            ).fetchone()[0]
            cc_ambiguous = conn.execute(
                "SELECT COUNT(*) FROM canonical_concepts WHERE ambiguity_score >= 0.4"
            ).fetchone()[0]
            senses_total = conn.execute(
                "SELECT COUNT(*) FROM concept_senses"
            ).fetchone()[0]
            ambiguous_terms = conn.execute(
                "SELECT COUNT(*) FROM (SELECT normalized_term FROM concept_senses GROUP BY normalized_term HAVING COUNT(*) > 1)"
            ).fetchone()[0]
            asgn_active = conn.execute(
                "SELECT COUNT(*) FROM concept_assignments WHERE reversible_active = 1"
            ).fetchone()[0]
            asgn_candidates = conn.execute(
                "SELECT COUNT(*) FROM concept_assignments WHERE reversible_active = 1 AND relation_type = 'CANDIDATE_SAME_AS'"
            ).fetchone()[0]

            prim_total = conn.execute(
                "SELECT COUNT(*) FROM scientific_primitives"
            ).fetchone()[0]
            mech_total = conn.execute(
                "SELECT COUNT(*) FROM formal_mechanisms WHERE lifecycle_state NOT IN ('rejected', 'superseded')"
            ).fetchone()[0]
            mech_by_origin = {
                r["origin_type"]: int(r["cnt"])
                for r in conn.execute(
                    "SELECT coalesce(origin_type, 'manually_seeded') AS origin_type, COUNT(*) AS cnt FROM formal_mechanisms GROUP BY origin_type"
                ).fetchall()
            }
            mech_by_lifecycle = {
                r["lifecycle_state"]: int(r["cnt"])
                for r in conn.execute(
                    "SELECT coalesce(lifecycle_state, 'current') AS lifecycle_state, COUNT(*) AS cnt FROM formal_mechanisms GROUP BY lifecycle_state"
                ).fetchall()
            }
            mech_by_ranking_ver = {
                r["ranking_version"]: int(r["cnt"])
                for r in conn.execute(
                    "SELECT coalesce(ranking_version, 'fundamentality_v1') AS ranking_version, COUNT(*) AS cnt FROM formal_mechanisms WHERE lifecycle_state NOT IN ('rejected', 'superseded') GROUP BY ranking_version"
                ).fetchall()
            }
            expr_total = conn.execute(
                "SELECT COUNT(*) FROM math_expressions"
            ).fetchone()[0]
            expr_parsed = conn.execute(
                "SELECT COUNT(*) FROM math_expressions WHERE parse_status = 'parsed'"
            ).fetchone()[0]

            rel_total = conn.execute(
                "SELECT COUNT(*) FROM scientific_relationships"
            ).fetchone()[0]
            eq_types = (
                "MATHEMATICALLY_EQUIVALENT_TO",
                "FUNCTIONALLY_EQUIVALENT_TO",
                "STRUCTURALLY_ANALOGOUS_TO",
                "SPECIAL_CASE_OF",
                "APPROXIMATES_UNDER",
            )
            placeholders = ",".join("?" for _ in eq_types)
            eq_verified = conn.execute(
                f"SELECT COUNT(*) FROM scientific_relationships WHERE rel_type IN ({placeholders}) AND creation_method IN ('symbolically_verified', 'computationally_tested', 'human_reviewed')",
                eq_types,
            ).fetchone()[0]
            eq_candidate = conn.execute(
                f"SELECT COUNT(*) FROM scientific_relationships WHERE rel_type IN ({placeholders}) AND creation_method NOT IN ('symbolically_verified', 'computationally_tested', 'human_reviewed')",
                eq_types,
            ).fetchone()[0]

            # Section 14 & 15 accounting: assignments, negative constraints, revisions, dependencies, claims, conflicts, audits, anomalies
            asgn_superseded = conn.execute(
                "SELECT COUNT(*) FROM concept_assignments WHERE reversible_active = 0"
            ).fetchone()[0]
            asgn_confirmed = conn.execute(
                "SELECT COUNT(*) FROM concept_assignments WHERE reversible_active = 1 AND verification_status = 'verified'"
            ).fetchone()[0]
            asgn_provisional = max(0, int(asgn_active) - int(asgn_confirmed))
            neg_constraints = conn.execute(
                "SELECT COUNT(*) FROM identity_constraints WHERE active = 1"
            ).fetchone()[0]
            revisions_total = conn.execute(
                "SELECT COUNT(*) FROM revision_history"
            ).fetchone()[0]
            clusters_repaired = conn.execute(
                "SELECT COUNT(*) FROM revision_history WHERE action IN ('split_and_repair', 'split_contaminated_cluster')"
            ).fetchone()[0]
            deps_stale = conn.execute(
                "SELECT COUNT(*) FROM dependency_links WHERE status = 'stale'"
            ).fetchone()[0]
            deps_revalidated = conn.execute(
                "SELECT COUNT(*) FROM dependency_links WHERE status = 'revalidated'"
            ).fetchone()[0]
            pending_audits = conn.execute(
                "SELECT COUNT(*) FROM audit_queue WHERE status = 'pending'"
            ).fetchone()[0]
            anomalies_by_disp = {
                r["disposition"]: int(r["cnt"])
                for r in conn.execute(
                    "SELECT disposition, COUNT(*) AS cnt FROM anomaly_reports GROUP BY disposition"
                ).fetchall()
            }
            claims_total = conn.execute(
                "SELECT COUNT(*) FROM scientific_claims WHERE lifecycle_state NOT IN ('rejected', 'superseded')"
            ).fetchone()[0]
            c_types = tuple(sorted(CONFLICT_REL_TYPES))
            c_ph = ",".join("?" for _ in c_types)
            conflicts_by_type = {
                r["rel_type"]: int(r["cnt"])
                for r in conn.execute(
                    f"SELECT rel_type, COUNT(*) AS cnt FROM scientific_relationships WHERE rel_type IN ({c_ph}) GROUP BY rel_type",
                    c_types,
                ).fetchall()
            }
            conflicts_verified_math = conn.execute(
                f"SELECT COUNT(*) FROM scientific_relationships WHERE rel_type IN ({c_ph}) AND creation_method IN ('symbolically_verified', 'computationally_tested')",
                c_types,
            ).fetchone()[0]
            conflicts_verified_emp = conn.execute(
                f"SELECT COUNT(*) FROM scientific_relationships WHERE rel_type IN ({c_ph}) AND creation_method = 'human_reviewed'",
                c_types,
            ).fetchone()[0]
            conflicts_verified = int(conflicts_verified_math) + int(
                conflicts_verified_emp
            )
            conflicts_total = sum(conflicts_by_type.values())
            conflicts_candidates = max(0, conflicts_total - conflicts_verified)

            epist_total = conn.execute(
                "SELECT COUNT(*) FROM epistemic_classifications"
            ).fetchone()[0]
            epist_warnings = conn.execute(
                "SELECT COUNT(*) FROM epistemic_classifications WHERE warning <> ''"
            ).fetchone()[0]

            awaiting = (
                max(0, int(total_source_papers) - completed_papers)
                if total_source_papers is not None
                else pending_papers
            )

            return {
                "available": True,
                "db_path": str(self.db_path),
                "schema_version": SCHEMA_VERSION,
                "algo_version": ALGO_VERSION,
                "control": ctrl,
                "pipeline_health": assess_pipeline_health(
                    ctrl, queue_depth=awaiting, failed=failed_papers
                ),
                "papers": {
                    "consolidated": completed_papers,
                    "awaiting_consolidation": awaiting,
                    "pending_queue": pending_papers,
                    "failed": failed_papers,
                    "by_status": ckpt_counts,
                    "total_source_papers": total_source_papers,
                    "coverage_pct": (
                        round((completed_papers / total_source_papers) * 100.0, 2)
                        if total_source_papers and total_source_papers > 0
                        else 0.0
                    ),
                },
                "provenance": {
                    "audited_total": prov_total,
                    "source_verified_or_available": prov_verified,
                    "unresolved_provenance": prov_unresolved,
                    "coverage_pct": round((prov_verified / prov_total) * 100.0, 2)
                    if prov_total
                    else 0.0,
                    "by_status": prov_counts,
                    "dimensions": prov_dimensions,
                },
                "concepts": {
                    "canonical_concepts": int(cc_total),
                    "ambiguous_concepts": int(cc_ambiguous),
                    "ambiguous_terms_with_multiple_senses": int(ambiguous_terms),
                    "concept_senses": int(senses_total),
                    "active_assignments": int(asgn_active),
                    "confirmed_assignments": int(asgn_confirmed),
                    "provisional_assignments": int(asgn_provisional),
                    "superseded_assignments": int(asgn_superseded),
                    "candidate_duplicate_concepts": int(asgn_candidates),
                    "negative_identity_constraints": int(neg_constraints),
                },
                "mechanisms": {
                    "scientific_primitives": int(prim_total),
                    "formal_mechanisms": int(mech_total),
                    "by_origin": mech_by_origin,
                    "by_lifecycle": mech_by_lifecycle,
                    "current_ranking_version": FUNDAMENTALITY_RANKING_VERSION,
                    "ranking_versions": mech_by_ranking_ver,
                    "math_expressions_total": int(expr_total),
                    "math_expressions_parsed": int(expr_parsed),
                },
                "relationships": {
                    "total_derived_relationships": int(rel_total),
                    "verified_equivalences": int(eq_verified),
                    "candidate_equivalences": int(eq_candidate),
                },
                "claims_and_conflicts": {
                    "total_claims": int(claims_total),
                    "total_conflict_edges": int(conflicts_total),
                    "conflict_candidates": int(conflicts_candidates),
                    "verified_conflicts": int(conflicts_verified),
                    "verified_mathematical_properties": int(conflicts_verified_math),
                    "verified_empirical_conflicts": int(conflicts_verified_emp),
                    "by_conflict_type": conflicts_by_type,
                },
                "integrity": {
                    "negative_identity_constraints": int(neg_constraints),
                    "clusters_repaired": int(clusters_repaired),
                    "revisions_total": int(revisions_total),
                    "dependencies_stale": int(deps_stale),
                    "dependencies_revalidated": int(deps_revalidated),
                    "pending_audits": int(pending_audits),
                    "anomalies_total": sum(anomalies_by_disp.values()),
                    "anomalies_by_disposition": anomalies_by_disp,
                },
                "epistemics": {
                    "classified_entities": int(epist_total),
                    "flagged_epistemic_warnings": int(epist_warnings),
                },
                "recent_activity": self.get_recent_activity(limit=12),
            }
        finally:
            conn.close()

    def inspect_unresolved(self, limit: int = 25) -> dict[str, Any]:
        """Return candidate duplicate concepts, ambiguous senses, and candidate equivalences for inspection."""
        if not self.available():
            return {
                "candidate_duplicates": [],
                "ambiguous_terms": [],
                "candidate_equivalences": [],
            }
        conn = self._connect()
        try:
            cands = conn.execute(
                """
                SELECT a.assignment_id, a.source_concept_name, a.relation_type, a.confidence,
                       a.match_method, c.canonical_id, c.preferred_name
                FROM concept_assignments a
                JOIN canonical_concepts c ON c.canonical_id = a.canonical_id
                WHERE a.reversible_active = 1 AND a.relation_type = 'CANDIDATE_SAME_AS'
                ORDER BY a.confidence DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

            amb_terms_rows = conn.execute(
                """
                SELECT normalized_term, COUNT(*) AS sense_count
                FROM concept_senses
                GROUP BY normalized_term
                HAVING COUNT(*) > 1
                ORDER BY sense_count DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            amb_terms = []
            for r in amb_terms_rows:
                senses = self.get_senses_for_term(r["normalized_term"])
                amb_terms.append(
                    {
                        "term": r["normalized_term"],
                        "sense_count": int(r["sense_count"]),
                        "senses": [
                            {
                                "sense_id": s["sense_id"],
                                "preferred_name": s["preferred_name"],
                                "discipline": s["discipline"],
                            }
                            for s in senses
                        ],
                    }
                )

            eq_rows = conn.execute(
                """
                SELECT * FROM scientific_relationships
                WHERE rel_type IN (
                    'MATHEMATICALLY_EQUIVALENT_TO', 'FUNCTIONALLY_EQUIVALENT_TO',
                    'STRUCTURALLY_ANALOGOUS_TO', 'SPECIAL_CASE_OF', 'APPROXIMATES_UNDER'
                )
                ORDER BY verification_status DESC, updated_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

            return {
                "candidate_duplicates": [dict(r) for r in cands],
                "ambiguous_terms": amb_terms,
                "equivalences": [self._hydrate_relationship(r) for r in eq_rows],
            }
        finally:
            conn.close()

    # ── Negative Identity Constraints (Section 3) ────────────────────────────

    def add_identity_constraint(
        self,
        *,
        constraint_type: str,
        entity_a_key: str,
        entity_b_key: str,
        entity_a_label: str = "",
        entity_b_label: str = "",
        shared_acronym: str = "",
        rationale: str = "",
        evidence: list[str] | None = None,
    ) -> str:
        ctype = constraint_type.upper()
        if ctype not in NEGATIVE_CONSTRAINT_TYPES:
            raise ValueError(f"Unsupported negative constraint type: {ctype}")
        ka, kb = sorted([entity_a_key.strip().lower(), entity_b_key.strip().lower()])
        if ka == kb:
            return ""
        cid = stable_id("neg", f"{ctype}::{ka}::{kb}")
        ts = now_iso()
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT INTO identity_constraints (
                    constraint_id, constraint_type, entity_a_key, entity_b_key,
                    entity_a_label, entity_b_label, shared_acronym, rationale,
                    evidence_json, active, version, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
                ON CONFLICT(constraint_id) DO UPDATE SET
                    active = 1,
                    shared_acronym = COALESCE(NULLIF(excluded.shared_acronym, ''), identity_constraints.shared_acronym),
                    rationale = COALESCE(NULLIF(excluded.rationale, ''), identity_constraints.rationale),
                    evidence_json = excluded.evidence_json,
                    updated_at = excluded.updated_at
                """,
                (
                    cid,
                    ctype,
                    ka,
                    kb,
                    entity_a_label or ka,
                    entity_b_label or kb,
                    shared_acronym.upper(),
                    rationale,
                    json.dumps(evidence or [], ensure_ascii=False),
                    ALGO_VERSION,
                    ts,
                    ts,
                ),
            )
            conn.commit()
            return cid
        finally:
            conn.close()

    def has_negative_constraint(self, key_a: str, key_b: str) -> dict[str, Any] | None:
        if not self.available() or not key_a or not key_b:
            return None
        ka, kb = sorted([key_a.strip().lower(), key_b.strip().lower()])
        conn = self._connect()
        try:
            row = conn.execute(
                """
                SELECT * FROM identity_constraints
                WHERE active = 1 AND entity_a_key = ? AND entity_b_key = ?
                LIMIT 1
                """,
                (ka, kb),
            ).fetchone()
            return dict(row) if row else None
        except sqlite3.OperationalError:
            return None
        finally:
            conn.close()

    def deactivate_identity_constraint(self, constraint_id: str) -> bool:
        conn = self._connect()
        try:
            cur = conn.execute(
                "UPDATE identity_constraints SET active = 0, updated_at = ? WHERE constraint_id = ?",
                (now_iso(), constraint_id),
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()

    def list_identity_constraints(
        self,
        *,
        term: str | None = None,
        active_only: bool = True,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        if not self.available():
            return []
        conn = self._connect()
        try:
            clauses = []
            params: list[Any] = []
            if active_only:
                clauses.append("active = 1")
            if term and term.strip():
                tl = term.strip().lower()
                like = f"%{tl}%"
                clauses.append(
                    "(entity_a_key LIKE ? OR entity_b_key LIKE ? OR lower(shared_acronym) = ? "
                    "OR lower(entity_a_label) LIKE ? OR lower(entity_b_label) LIKE ?)"
                )
                params.extend([like, like, tl, like, like])
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            params.append(limit)
            rows = conn.execute(
                f"SELECT * FROM identity_constraints {where} ORDER BY updated_at DESC LIMIT ?",
                params,
            ).fetchall()
            return [dict(r) for r in rows]
        except sqlite3.OperationalError:
            return []
        finally:
            conn.close()

    # ── Revisions & Dependency Tracking (Sections 4 & 5) ─────────────────────

    def record_revision(
        self,
        *,
        target_type: str,
        target_id: str,
        action: str,
        superseded_by_id: str = "",
        prior_snapshot: dict[str, Any] | None = None,
        new_snapshot: dict[str, Any] | None = None,
        rationale: str = "",
    ) -> str:
        ts = now_iso()
        rid = stable_id(
            "rev", f"{target_type}:{target_id}:{action}:{ts}:{time.time_ns()}"
        )
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT INTO revision_history (
                    revision_id, target_type, target_id, action, superseded_by_id,
                    prior_snapshot_json, new_snapshot_json, rationale, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rid,
                    target_type,
                    target_id,
                    action,
                    superseded_by_id,
                    json.dumps(prior_snapshot or {}, ensure_ascii=False),
                    json.dumps(new_snapshot or {}, ensure_ascii=False),
                    rationale,
                    ts,
                ),
            )
            conn.commit()
            return rid
        finally:
            conn.close()

    def add_dependency(
        self,
        upstream_type: str,
        upstream_id: str,
        downstream_type: str,
        downstream_id: str,
        *,
        status: str = "current",
    ) -> str:
        did = stable_id(
            "dep", f"{upstream_type}:{upstream_id}->{downstream_type}:{downstream_id}"
        )
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT INTO dependency_links (
                    dep_id, upstream_type, upstream_id, downstream_type, downstream_id,
                    status, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(dep_id) DO UPDATE SET
                    status = excluded.status,
                    updated_at = excluded.updated_at
                """,
                (
                    did,
                    upstream_type,
                    upstream_id,
                    downstream_type,
                    downstream_id,
                    status,
                    now_iso(),
                ),
            )
            conn.commit()
            return did
        finally:
            conn.close()

    def invalidate_dependents(
        self, upstream_type: str, upstream_id: str, *, reason: str = ""
    ) -> list[dict[str, str]]:
        """Mark all downstream derived records as `stale` and bump watermark to invalidate PGIS caches."""
        ts = now_iso()
        conn = self._connect()
        affected: list[dict[str, str]] = []
        try:
            rows = conn.execute(
                """
                SELECT dep_id, downstream_type, downstream_id FROM dependency_links
                WHERE upstream_type = ? AND upstream_id = ?
                """,
                (upstream_type, upstream_id),
            ).fetchall()
            # Also find FormalMechanisms directly referencing this canonical_concept_id
            if upstream_type == "CanonicalConcept":
                m_rows = conn.execute(
                    "SELECT mechanism_id FROM formal_mechanisms WHERE canonical_concept_id = ?",
                    (upstream_id,),
                ).fetchall()
                existing_pairs = {
                    (r["downstream_type"], r["downstream_id"]) for r in rows
                }
                for mr in m_rows:
                    if ("FormalMechanism", mr["mechanism_id"]) not in existing_pairs:
                        did = stable_id(
                            "dep",
                            f"CanonicalConcept:{upstream_id}->FormalMechanism:{mr['mechanism_id']}",
                        )
                        conn.execute(
                            """
                            INSERT OR IGNORE INTO dependency_links
                            (dep_id, upstream_type, upstream_id, downstream_type, downstream_id, status, updated_at)
                            VALUES (?, 'CanonicalConcept', ?, 'FormalMechanism', ?, 'stale', ?)
                            """,
                            (did, upstream_id, mr["mechanism_id"], ts),
                        )
                        affected.append(
                            {"type": "FormalMechanism", "id": mr["mechanism_id"]}
                        )

            for r in rows:
                dtype, did_val = r["downstream_type"], r["downstream_id"]
                conn.execute(
                    "UPDATE dependency_links SET status = 'stale', updated_at = ? WHERE dep_id = ?",
                    (ts, r["dep_id"]),
                )
                affected.append({"type": dtype, "id": did_val})

            # Propagate staleness to downstream tables (never keep serving invalidated items as verified!)
            for item in affected:
                if item["type"] == "FormalMechanism":
                    conn.execute(
                        "UPDATE formal_mechanisms SET lifecycle_state = 'stale', updated_at = ? WHERE mechanism_id = ?",
                        (ts, item["id"]),
                    )
                    # Also mark relationships attached to this mechanism as stale
                    conn.execute(
                        """
                        UPDATE scientific_relationships
                        SET lifecycle_state = 'stale', updated_at = ?
                        WHERE (source_id = ? OR target_id = ?) AND lifecycle_state = 'current'
                        """,
                        (ts, item["id"], item["id"]),
                    )
                elif item["type"] == "ScientificRelationship":
                    conn.execute(
                        "UPDATE scientific_relationships SET lifecycle_state = 'stale', updated_at = ? WHERE rel_id = ?",
                        (ts, item["id"]),
                    )
                elif item["type"] == "CanonicalConcept":
                    conn.execute(
                        "UPDATE canonical_concepts SET lifecycle_state = 'stale', updated_at = ? WHERE canonical_id = ?",
                        (ts, item["id"]),
                    )

            # Bump consolidation checkpoint timestamp so PGIS freshness watermark invalidates cached packets!
            conn.execute(
                "UPDATE consolidation_control SET last_checkpoint_at = ?, updated_at = ? WHERE id = 1",
                (ts, ts),
            )
            conn.commit()
            return affected
        finally:
            conn.close()

    def mark_dependency_revalidated(
        self, downstream_type: str, downstream_id: str
    ) -> None:
        ts = now_iso()
        conn = self._connect()
        try:
            conn.execute(
                "UPDATE dependency_links SET status = 'revalidated', updated_at = ? WHERE downstream_type = ? AND downstream_id = ?",
                (ts, downstream_type, downstream_id),
            )
            if downstream_type == "FormalMechanism":
                conn.execute(
                    "UPDATE formal_mechanisms SET lifecycle_state = 'current', updated_at = ? WHERE mechanism_id = ?",
                    (ts, downstream_id),
                )
            elif downstream_type == "ScientificRelationship":
                conn.execute(
                    "UPDATE scientific_relationships SET lifecycle_state = 'current', updated_at = ? WHERE rel_id = ?",
                    (ts, downstream_id),
                )
            elif downstream_type == "CanonicalConcept":
                conn.execute(
                    "UPDATE canonical_concepts SET lifecycle_state = 'current', updated_at = ? WHERE canonical_id = ?",
                    (ts, downstream_id),
                )
            conn.commit()
        finally:
            conn.close()

    # ── Structured Scientific Claims (Section 10) ────────────────────────────

    def upsert_claim(self, claim: dict[str, Any]) -> str:
        cid = claim.get("claim_id") or stable_id(
            "clm",
            f"{claim['paper_hash']}::{claim['subject']}::{claim['predicate']}::{claim.get('object_outcome', '')[:80]}",
        )
        ts = now_iso()
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT INTO scientific_claims (
                    claim_id, paper_hash, paper_name, subject, predicate,
                    object_outcome, quantitative_value, units, environment_or_population,
                    assumptions_json, applicability_conditions, comparator, methodology,
                    math_spec_json, source_passage, epistemic_class, verification_status,
                    lifecycle_state, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(claim_id) DO UPDATE SET
                    object_outcome = excluded.object_outcome,
                    quantitative_value = COALESCE(NULLIF(excluded.quantitative_value, ''), scientific_claims.quantitative_value),
                    units = COALESCE(NULLIF(excluded.units, ''), scientific_claims.units),
                    environment_or_population = COALESCE(NULLIF(excluded.environment_or_population, ''), scientific_claims.environment_or_population),
                    assumptions_json = excluded.assumptions_json,
                    applicability_conditions = excluded.applicability_conditions,
                    comparator = COALESCE(NULLIF(excluded.comparator, ''), scientific_claims.comparator),
                    methodology = COALESCE(NULLIF(excluded.methodology, ''), scientific_claims.methodology),
                    math_spec_json = excluded.math_spec_json,
                    source_passage = COALESCE(NULLIF(excluded.source_passage, ''), scientific_claims.source_passage),
                    epistemic_class = excluded.epistemic_class,
                    verification_status = excluded.verification_status,
                    lifecycle_state = excluded.lifecycle_state,
                    updated_at = excluded.updated_at
                """,
                (
                    cid,
                    claim["paper_hash"],
                    claim.get("paper_name", ""),
                    claim["subject"],
                    claim["predicate"],
                    claim.get("object_outcome", ""),
                    claim.get("quantitative_value", ""),
                    claim.get("units", ""),
                    claim.get("environment_or_population", ""),
                    json.dumps(claim.get("assumptions") or [], ensure_ascii=False),
                    json.dumps(
                        claim.get("applicability_conditions") or [], ensure_ascii=False
                    ),
                    claim.get("comparator", ""),
                    claim.get("methodology", ""),
                    json.dumps(claim.get("math_spec") or {}, ensure_ascii=False),
                    claim.get("source_passage", ""),
                    claim.get("epistemic_class", "extracted_proposition"),
                    claim.get("verification_status", "candidate_available"),
                    claim.get("lifecycle_state", "provisional"),
                    ts,
                    ts,
                ),
            )
            conn.commit()
            return cid
        finally:
            conn.close()

    def get_claims_by_ids(self, claim_ids: list[str]) -> dict[str, dict[str, Any]]:
        clean = sorted({c for c in claim_ids if c})
        if not self.available() or not clean:
            return {}
        conn = self._connect()
        try:
            ph = ",".join("?" for _ in clean)
            rows = conn.execute(
                f"SELECT * FROM scientific_claims WHERE claim_id IN ({ph})",
                clean,
            ).fetchall()
            out: dict[str, dict[str, Any]] = {}
            for r in rows:
                out[r["claim_id"]] = {
                    "claim_id": r["claim_id"],
                    "paper_hash": r["paper_hash"],
                    "paper_name": r["paper_name"],
                    "subject": r["subject"],
                    "predicate": r["predicate"],
                    "object_outcome": r["object_outcome"],
                    "quantitative_value": r["quantitative_value"],
                    "units": r["units"],
                    "environment_or_population": r["environment_or_population"],
                    "assumptions": _jloads(r["assumptions_json"], []),
                    "applicability_conditions": _jloads(
                        r["applicability_conditions"], []
                    ),
                    "comparator": r["comparator"],
                    "methodology": r["methodology"],
                    "math_spec": _jloads(r["math_spec_json"], {}),
                    "source_passage": r["source_passage"],
                    "epistemic_class": r["epistemic_class"],
                    "verification_status": r["verification_status"],
                    "lifecycle_state": r["lifecycle_state"],
                }
            return out
        except sqlite3.OperationalError:
            return {}
        finally:
            conn.close()

    def search_claims(self, query: str, limit: int = 15) -> list[dict[str, Any]]:
        if not self.available():
            return []
        q = (query or "").strip().lower()
        like = f"%{q}%"
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT * FROM scientific_claims
                WHERE lifecycle_state NOT IN ('rejected', 'superseded')
                  AND (lower(subject) LIKE ? OR lower(object_outcome) LIKE ? OR lower(source_passage) LIKE ?)
                ORDER BY updated_at DESC LIMIT ?
                """,
                (like, like, like, limit),
            ).fetchall()
            return [
                {
                    "claim_id": r["claim_id"],
                    "paper_hash": r["paper_hash"],
                    "paper_name": r["paper_name"],
                    "subject": r["subject"],
                    "predicate": r["predicate"],
                    "object_outcome": r["object_outcome"],
                    "quantitative_value": r["quantitative_value"],
                    "units": r["units"],
                    "environment_or_population": r["environment_or_population"],
                    "assumptions": _jloads(r["assumptions_json"], []),
                    "applicability_conditions": _jloads(
                        r["applicability_conditions"], []
                    ),
                    "comparator": r["comparator"],
                    "methodology": r["methodology"],
                    "math_spec": _jloads(r["math_spec_json"], {}),
                    "source_passage": r["source_passage"],
                    "epistemic_class": r["epistemic_class"],
                    "verification_status": r["verification_status"],
                    "lifecycle_state": r["lifecycle_state"],
                }
                for r in rows
            ]
        except sqlite3.OperationalError:
            return []
        finally:
            conn.close()

    # ── Integrity Audit Queue (Section 12) ───────────────────────────────────

    def enqueue_audit(
        self,
        *,
        priority: int,
        audit_category: str,
        target_type: str,
        target_id: str,
        summary: str,
        details: dict[str, Any] | None = None,
    ) -> str:
        aid = stable_id("aud", f"{audit_category}::{target_type}::{target_id}")
        ts = now_iso()
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT INTO audit_queue (
                    audit_id, priority, audit_category, target_type, target_id,
                    summary, details_json, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                ON CONFLICT(audit_id) DO UPDATE SET
                    priority = MIN(audit_queue.priority, excluded.priority),
                    summary = excluded.summary,
                    details_json = excluded.details_json,
                    updated_at = excluded.updated_at,
                    -- audit_id is a stable hash of (category, target_type, target_id),
                    -- so re-enqueueing means "this target needs looking at again".
                    -- Leaving a 'completed' row completed made the queue
                    -- write-once: a reopened anomaly, or a fresh report about the
                    -- same entity, could never be re-audited. Reset to pending and
                    -- clear the stale resolution, but never disturb an item another
                    -- worker is currently holding.
                    status = CASE
                        WHEN audit_queue.status = 'in_progress' THEN audit_queue.status
                        ELSE 'pending'
                    END,
                    resolution_notes = CASE
                        WHEN audit_queue.status = 'in_progress' THEN audit_queue.resolution_notes
                        ELSE ''
                    END
                """,
                (
                    aid,
                    int(priority),
                    audit_category,
                    target_type,
                    target_id,
                    summary,
                    json.dumps(details or {}, ensure_ascii=False),
                    ts,
                    ts,
                ),
            )
            conn.commit()
            return aid
        finally:
            conn.close()

    def pop_pending_audits(self, limit: int = 10) -> list[dict[str, Any]]:
        if not self.available():
            return []
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT * FROM audit_queue
                WHERE status = 'pending'
                ORDER BY priority ASC, created_at ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["details"] = _jloads(d.pop("details_json", "{}"), {})
                out.append(d)
            return out
        except sqlite3.OperationalError:
            return []
        finally:
            conn.close()

    def complete_audit(
        self, audit_id: str, *, status: str, resolution_notes: str = ""
    ) -> None:
        conn = self._connect()
        try:
            conn.execute(
                "UPDATE audit_queue SET status = ?, resolution_notes = ?, updated_at = ? WHERE audit_id = ?",
                (status, resolution_notes, now_iso(), audit_id),
            )
            conn.commit()
        finally:
            conn.close()

    # ── Controlled Anomaly Feedback Intake (Section 13) ──────────────────────

    def submit_anomaly_report(
        self,
        *,
        query_text: str,
        tool_used: str,
        anomaly_type: str,
        explanation: str,
        entity_ids: list[str] | None = None,
        supporting_evidence: str = "",
        corpus_watermark: str = "",
        reporter_id: str = "agent",
        max_per_hour: int = 60,
    ) -> dict[str, Any]:
        """Validate, deduplicate, rate-limit, and enqueue an untrusted agent anomaly lead.

        NEVER modifies scientific entities directly — strictly enqueues for controlled audit!
        Uses UTC timestamps for DST-safe rate limiting and atomic BEGIN IMMEDIATE +
        ON CONFLICT(fingerprint) DO NOTHING to eliminate concurrent insert races (G8).
        """
        ts = now_utc_iso()
        ents = sorted(str(e).strip() for e in (entity_ids or []) if str(e).strip())
        fp_src = f"{anomaly_type.lower()}::{tool_used.lower()}::{'|'.join(ents)}::{query_text.strip().lower()[:120]}"
        fp = hashlib.sha256(fp_src.encode("utf-8")).hexdigest()[:20]
        rid = f"anom_{fp[:14]}"

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            # Rate limit check (per reporter over last 3600s in UTC — immune to DST shifts)
            hour_ago = now_utc_iso(-3600.0)
            recent_cnt = conn.execute(
                "SELECT COUNT(*) FROM anomaly_reports WHERE reporter_id = ? AND created_at >= ?",
                (reporter_id, hour_ago),
            ).fetchone()[0]
            if int(recent_cnt) >= max_per_hour:
                conn.rollback()
                return {
                    "accepted": False,
                    "disposition": "rate_limited",
                    "error": f"Rate limit exceeded ({max_per_hour} anomaly reports/hour).",
                }

            cur = conn.execute(
                """
                INSERT INTO anomaly_reports (
                    report_id, fingerprint, reporter_id, query_text, tool_used,
                    corpus_watermark, entity_ids_json, anomaly_type, explanation,
                    supporting_evidence, disposition, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending_investigation', ?, ?)
                ON CONFLICT(fingerprint) DO NOTHING
                """,
                (
                    rid,
                    fp,
                    reporter_id[:64],
                    query_text[:500],
                    tool_used[:64],
                    corpus_watermark[:120],
                    json.dumps(ents[:20], ensure_ascii=False),
                    anomaly_type[:64],
                    explanation[:1500],
                    supporting_evidence[:1500],
                    ts,
                    ts,
                ),
            )
            if cur.rowcount == 0:
                existing = conn.execute(
                    "SELECT report_id, disposition FROM anomaly_reports WHERE fingerprint = ?",
                    (fp,),
                ).fetchone()
                conn.rollback()
                return {
                    "accepted": True,
                    "duplicate": True,
                    "report_id": existing["report_id"] if existing else rid,
                    "disposition": "duplicate",
                    "existing_disposition": (
                        existing["disposition"] if existing else "unknown"
                    ),
                }
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

        # Enqueue into the consolidator's controlled integrity audit queue
        target_id = ents[0] if ents else rid
        self.enqueue_audit(
            priority=2,
            audit_category="agent_reported_anomaly",
            target_type="AnomalyReport",
            target_id=rid,
            summary=f"[{anomaly_type}] {explanation[:140]}",
            details={
                "report_id": rid,
                "entity_ids": ents,
                "query_text": query_text,
                "tool_used": tool_used,
                "anomaly_type": anomaly_type,
                "target_hint": target_id,
            },
        )
        return {
            "accepted": True,
            "duplicate": False,
            "report_id": rid,
            "disposition": "pending_investigation",
            "note": "Recorded as untrusted audit lead; external agents do not modify scientific knowledge directly.",
        }

    def update_anomaly_disposition(
        self, report_id: str, disposition: str, notes: str = ""
    ) -> bool:
        if disposition not in ANOMALY_DISPOSITIONS:
            raise ValueError(f"Invalid anomaly disposition: {disposition}")
        conn = self._connect()
        try:
            cur = conn.execute(
                "UPDATE anomaly_reports SET disposition = ?, disposition_notes = ?, updated_at = ? WHERE report_id = ?",
                (disposition, notes[:1000], now_utc_iso(), report_id),
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()

    def list_anomaly_reports(
        self, *, disposition: str | None = None, limit: int = 30
    ) -> list[dict[str, Any]]:
        if not self.available():
            return []
        conn = self._connect()
        try:
            if disposition:
                rows = conn.execute(
                    "SELECT * FROM anomaly_reports WHERE disposition = ? ORDER BY created_at DESC LIMIT ?",
                    (disposition, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM anomaly_reports ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["entity_ids"] = _jloads(d.pop("entity_ids_json", "[]"), [])
                out.append(d)
            return out
        except sqlite3.OperationalError:
            return []
        finally:
            conn.close()
