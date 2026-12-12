-- index: idx_anomaly_disp
CREATE INDEX idx_anomaly_disp       ON anomaly_reports(disposition);

-- index: idx_assign_canonical
CREATE INDEX idx_assign_canonical   ON concept_assignments(canonical_id);

-- index: idx_assign_norm_source
CREATE INDEX idx_assign_norm_source ON concept_assignments(normalized_source_name);

-- index: idx_assign_source
CREATE INDEX idx_assign_source      ON concept_assignments(source_concept_name);

-- index: idx_assign_updated
CREATE INDEX idx_assign_updated     ON concept_assignments(updated_at);

-- index: idx_audit_status_prio
CREATE INDEX idx_audit_status_prio  ON audit_queue(status, priority);

-- index: idx_cc_norm_key
CREATE INDEX idx_cc_norm_key        ON canonical_concepts(normalized_key);

-- index: idx_cc_updated
CREATE INDEX idx_cc_updated         ON canonical_concepts(updated_at);

-- index: idx_ckpt_status
CREATE INDEX idx_ckpt_status        ON paper_checkpoints(status);

-- index: idx_claims_paper
CREATE INDEX idx_claims_paper       ON scientific_claims(paper_hash);

-- index: idx_claims_subj
CREATE INDEX idx_claims_subj        ON scientific_claims(subject);

-- index: idx_dep_downstream
CREATE INDEX idx_dep_downstream     ON dependency_links(downstream_type, downstream_id);

-- index: idx_dep_upstream
CREATE INDEX idx_dep_upstream       ON dependency_links(upstream_type, upstream_id);

-- index: idx_epist_name
CREATE INDEX idx_epist_name         ON epistemic_classifications(entity_name);

-- index: idx_epist_paper
CREATE INDEX idx_epist_paper        ON epistemic_classifications(paper_hash);

-- index: idx_id_const_acr
CREATE INDEX idx_id_const_acr       ON identity_constraints(shared_acronym);

-- index: idx_id_const_pair
CREATE INDEX idx_id_const_pair      ON identity_constraints(entity_a_key, entity_b_key);

-- index: idx_mech_canonical
CREATE INDEX idx_mech_canonical     ON formal_mechanisms(canonical_concept_id);

-- index: idx_mech_updated
CREATE INDEX idx_mech_updated       ON formal_mechanisms(updated_at);

-- index: idx_pdf_inv_path
CREATE INDEX idx_pdf_inv_path       ON pdf_inventory(pdf_path);

-- index: idx_prov_status
CREATE INDEX idx_prov_status        ON provenance_records(verification_status);

-- index: idx_rel_src
CREATE INDEX idx_rel_src            ON scientific_relationships(source_type, source_id);

-- index: idx_rel_tgt
CREATE INDEX idx_rel_tgt            ON scientific_relationships(target_type, target_id);

-- index: idx_rel_type
CREATE INDEX idx_rel_type           ON scientific_relationships(rel_type);

-- index: idx_rel_updated
CREATE INDEX idx_rel_updated        ON scientific_relationships(updated_at);

-- index: idx_senses_norm_term
CREATE INDEX idx_senses_norm_term   ON concept_senses(normalized_term);

-- index: sqlite_autoindex_anomaly_reports_1
;

-- index: sqlite_autoindex_anomaly_reports_2
;

-- index: sqlite_autoindex_audit_queue_1
;

-- index: sqlite_autoindex_canonical_concepts_1
;

-- index: sqlite_autoindex_concept_assignments_1
;

-- index: sqlite_autoindex_concept_senses_1
;

-- index: sqlite_autoindex_dependency_links_1
;

-- index: sqlite_autoindex_epistemic_classifications_1
;

-- index: sqlite_autoindex_formal_mechanisms_1
;

-- index: sqlite_autoindex_identity_constraints_1
;

-- index: sqlite_autoindex_math_expressions_1
;

-- index: sqlite_autoindex_paper_checkpoints_1
;

-- index: sqlite_autoindex_pdf_inventory_1
;

-- index: sqlite_autoindex_provenance_records_1
;

-- index: sqlite_autoindex_revision_history_1
;

-- index: sqlite_autoindex_scientific_claims_1
;

-- index: sqlite_autoindex_scientific_primitives_1
;

-- index: sqlite_autoindex_scientific_relationships_1
;

-- index: sqlite_autoindex_sync_watermarks_1
;

-- table: activity_log
CREATE TABLE activity_log (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp               TEXT NOT NULL,
    event_type              TEXT NOT NULL,
    summary                 TEXT NOT NULL,
    details_json            TEXT NOT NULL DEFAULT '{}'
);

-- table: anomaly_reports
CREATE TABLE anomaly_reports (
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

-- table: audit_queue
CREATE TABLE audit_queue (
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

-- table: canonical_concepts
CREATE TABLE canonical_concepts (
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
, lifecycle_state TEXT NOT NULL DEFAULT 'provisional', confirmed_papers_count INTEGER NOT NULL DEFAULT 0, provisional_papers_count INTEGER NOT NULL DEFAULT 0, verified_disciplines_json TEXT NOT NULL DEFAULT '[]');

-- table: canonical_concepts_fts
CREATE VIRTUAL TABLE canonical_concepts_fts USING fts5(
    preferred_name,
    normalized_key,
    aliases_json,
    acronym_expansions_json,
    definition,
    content='canonical_concepts',
    content_rowid='rowid'
);

-- table: canonical_concepts_fts_config
CREATE TABLE 'canonical_concepts_fts_config'(k PRIMARY KEY, v) WITHOUT ROWID;

-- table: canonical_concepts_fts_data
CREATE TABLE 'canonical_concepts_fts_data'(id INTEGER PRIMARY KEY, block BLOB);

-- table: canonical_concepts_fts_docsize
CREATE TABLE 'canonical_concepts_fts_docsize'(id INTEGER PRIMARY KEY, sz BLOB);

-- table: canonical_concepts_fts_idx
CREATE TABLE 'canonical_concepts_fts_idx'(segid, term, pgno, PRIMARY KEY(segid, term)) WITHOUT ROWID;

-- table: concept_assignments
CREATE TABLE concept_assignments (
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

-- table: concept_senses
CREATE TABLE concept_senses (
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

-- table: consolidation_control
CREATE TABLE consolidation_control (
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

-- table: dependency_links
CREATE TABLE dependency_links (
    dep_id                  TEXT PRIMARY KEY,
    upstream_type           TEXT NOT NULL,
    upstream_id             TEXT NOT NULL,
    downstream_type         TEXT NOT NULL,
    downstream_id           TEXT NOT NULL,
    status                  TEXT NOT NULL DEFAULT 'current',
    updated_at              TEXT NOT NULL DEFAULT ''
);

-- table: epistemic_classifications
CREATE TABLE epistemic_classifications (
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

-- table: formal_mechanisms
CREATE TABLE formal_mechanisms (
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
, origin_type TEXT NOT NULL DEFAULT 'manually_seeded', lifecycle_state TEXT NOT NULL DEFAULT 'current', fundamentality_breakdown_json TEXT NOT NULL DEFAULT '{}', ranking_version TEXT NOT NULL DEFAULT 'fundamentality_v1');

-- table: formal_mechanisms_fts
CREATE VIRTUAL TABLE formal_mechanisms_fts USING fts5(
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

-- table: formal_mechanisms_fts_config
CREATE TABLE 'formal_mechanisms_fts_config'(k PRIMARY KEY, v) WITHOUT ROWID;

-- table: formal_mechanisms_fts_data
CREATE TABLE 'formal_mechanisms_fts_data'(id INTEGER PRIMARY KEY, block BLOB);

-- table: formal_mechanisms_fts_docsize
CREATE TABLE 'formal_mechanisms_fts_docsize'(id INTEGER PRIMARY KEY, sz BLOB);

-- table: formal_mechanisms_fts_idx
CREATE TABLE 'formal_mechanisms_fts_idx'(segid, term, pgno, PRIMARY KEY(segid, term)) WITHOUT ROWID;

-- table: identity_constraints
CREATE TABLE identity_constraints (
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

-- table: math_expressions
CREATE TABLE math_expressions (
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

-- table: paper_checkpoints
CREATE TABLE paper_checkpoints (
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

-- table: pdf_inventory
CREATE TABLE pdf_inventory (
    paper_hash              TEXT PRIMARY KEY,
    pdf_path                TEXT NOT NULL,
    file_size               INTEGER NOT NULL DEFAULT 0,
    mtime                   REAL NOT NULL DEFAULT 0.0,
    indexed_at              TEXT NOT NULL DEFAULT ''
);

-- table: provenance_records
CREATE TABLE provenance_records (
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

-- table: revision_history
CREATE TABLE revision_history (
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

-- table: scientific_claims
CREATE TABLE scientific_claims (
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

-- table: scientific_primitives
CREATE TABLE scientific_primitives (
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

-- table: scientific_relationships
CREATE TABLE scientific_relationships (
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
, lifecycle_state TEXT NOT NULL DEFAULT 'current');

-- table: sqlite_sequence
CREATE TABLE sqlite_sequence(name,seq);

-- table: sync_watermarks
CREATE TABLE sync_watermarks (
    key                     TEXT PRIMARY KEY,
    value                   TEXT NOT NULL DEFAULT '',
    updated_at              TEXT NOT NULL DEFAULT ''
);

-- trigger: trg_cc_fts_ad
CREATE TRIGGER trg_cc_fts_ad AFTER DELETE ON canonical_concepts BEGIN
    INSERT INTO canonical_concepts_fts(canonical_concepts_fts, rowid, preferred_name, normalized_key, aliases_json, acronym_expansions_json, definition)
    VALUES ('delete', old.rowid, old.preferred_name, old.normalized_key, old.aliases_json, old.acronym_expansions_json, old.definition);
END;

-- trigger: trg_cc_fts_ai
CREATE TRIGGER trg_cc_fts_ai AFTER INSERT ON canonical_concepts BEGIN
    INSERT INTO canonical_concepts_fts(rowid, preferred_name, normalized_key, aliases_json, acronym_expansions_json, definition)
    VALUES (new.rowid, new.preferred_name, new.normalized_key, new.aliases_json, new.acronym_expansions_json, new.definition);
END;

-- trigger: trg_cc_fts_au
CREATE TRIGGER trg_cc_fts_au AFTER UPDATE ON canonical_concepts BEGIN
    INSERT INTO canonical_concepts_fts(canonical_concepts_fts, rowid, preferred_name, normalized_key, aliases_json, acronym_expansions_json, definition)
    VALUES ('delete', old.rowid, old.preferred_name, old.normalized_key, old.aliases_json, old.acronym_expansions_json, old.definition);
    INSERT INTO canonical_concepts_fts(rowid, preferred_name, normalized_key, aliases_json, acronym_expansions_json, definition)
    VALUES (new.rowid, new.preferred_name, new.normalized_key, new.aliases_json, new.acronym_expansions_json, new.definition);
END;

-- trigger: trg_mech_fts_ad
CREATE TRIGGER trg_mech_fts_ad AFTER DELETE ON formal_mechanisms BEGIN
    INSERT INTO formal_mechanisms_fts(formal_mechanisms_fts, rowid, name, aliases_json, description, applicable_domains_json, equations_json, computational_ops_json, invariants_json)
    VALUES ('delete', old.rowid, old.name, old.aliases_json, old.description, old.applicable_domains_json, old.equations_json, old.computational_ops_json, old.invariants_json);
END;

-- trigger: trg_mech_fts_ai
CREATE TRIGGER trg_mech_fts_ai AFTER INSERT ON formal_mechanisms BEGIN
    INSERT INTO formal_mechanisms_fts(rowid, name, aliases_json, description, applicable_domains_json, equations_json, computational_ops_json, invariants_json)
    VALUES (new.rowid, new.name, new.aliases_json, new.description, new.applicable_domains_json, new.equations_json, new.computational_ops_json, new.invariants_json);
END;

-- trigger: trg_mech_fts_au
CREATE TRIGGER trg_mech_fts_au AFTER UPDATE ON formal_mechanisms BEGIN
    INSERT INTO formal_mechanisms_fts(formal_mechanisms_fts, rowid, name, aliases_json, description, applicable_domains_json, equations_json, computational_ops_json, invariants_json)
    VALUES ('delete', old.rowid, old.name, old.aliases_json, old.description, old.applicable_domains_json, old.equations_json, old.computational_ops_json, old.invariants_json);
    INSERT INTO formal_mechanisms_fts(rowid, name, aliases_json, description, applicable_domains_json, equations_json, computational_ops_json, invariants_json)
    VALUES (new.rowid, new.name, new.aliases_json, new.description, new.applicable_domains_json, new.equations_json, new.computational_ops_json, new.invariants_json);
END;
