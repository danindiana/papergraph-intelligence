//! Consolidation tab — Continuous Scientific Knowledge Consolidator (G2/G3/G4).

use crossterm::event::{KeyCode, KeyEvent};
use ratatui::{
    layout::{Constraint, Direction, Layout, Rect},
    style::{Color, Modifier, Style},
    text::{Line, Span},
    widgets::{Paragraph, Wrap},
    Frame,
};
use std::{path::PathBuf, process::Command, time::{Duration, Instant}};

use crate::intelligence::{load_pgis_token, pgis_port};
use crate::theme::{fancy_block, DIM_GREY, NEON_CYAN, NEON_GREEN, NEON_MAGENTA, NEON_ORANGE, NEON_YELLOW};
use crate::App;

// ──────────────────────────────────────────────────────────────────────
// Consolidation tab — Continuous Scientific Knowledge Consolidator
// ──────────────────────────────────────────────────────────────────────
#[derive(Clone, Copy, PartialEq, Eq)]
pub enum ConsolidationView {
    Activity,
    UnresolvedConcepts,
    CandidateEquivalences,
    MechanismQuery,
}

pub struct ConsolidationState {
    pub available: bool,
    pub service_state: String,
    pub paused: bool,
    pub ingestion_active: bool,
    pub rate_limit_per_min: f64,
    pub backfill_batch_size: u64,
    pub papers_per_min: f64,
    pub llm_enabled: bool,
    pub llm_calls_total: u64,
    pub llm_calls_last_hour: u64,
    pub current_task: String,
    pub last_checkpoint_at: String,
    pub papers_consolidated: u64,
    pub papers_awaiting: u64,
    pub papers_failed: u64,
    pub canonical_concepts: u64,
    pub ambiguous_concepts: u64,
    pub candidate_duplicates: u64,
    pub formal_mechanisms: u64,
    pub scientific_primitives: u64,
    pub verified_equivalences: u64,
    pub candidate_equivalences: u64,
    pub provenance_verified: u64,
    pub provenance_unresolved: u64,
    pub provenance_coverage_pct: f64,
    pub prov_verbatim_capable: u64,
    pub prov_extracted_only: u64,
    pub prov_sha256_verified: u64,
    pub prov_neo4j_only: u64,
    pub ranking_version: String,
    pub verified_math_properties: u64,
    pub negative_constraints: u64,
    pub clusters_repaired: u64,
    pub pending_audits: u64,
    pub anomalies_total: u64,
    pub claims_total: u64,
    pub conflict_candidates: u64,
    pub recent_activity: Vec<String>,
    pub unresolved_lines: Vec<String>,
    pub equivalence_lines: Vec<String>,
    pub view: ConsolidationView,
    pub query_input: String,
    pub editing_query: bool,
    pub query_result: String,
    pub probe_error: Option<String>,
    pub last_checked: Option<Instant>,
}

impl Default for ConsolidationState {
    fn default() -> Self {
        Self {
            available: false,
            service_state: "unknown".into(),
            paused: false,
            ingestion_active: false,
            rate_limit_per_min: 60.0,
            backfill_batch_size: 25,
            papers_per_min: 0.0,
            llm_enabled: false,
            llm_calls_total: 0,
            llm_calls_last_hour: 0,
            current_task: "idle".into(),
            last_checkpoint_at: String::new(),
            papers_consolidated: 0,
            papers_awaiting: 0,
            papers_failed: 0,
            canonical_concepts: 0,
            ambiguous_concepts: 0,
            candidate_duplicates: 0,
            formal_mechanisms: 0,
            scientific_primitives: 0,
            verified_equivalences: 0,
            candidate_equivalences: 0,
            provenance_verified: 0,
            provenance_unresolved: 0,
            provenance_coverage_pct: 0.0,
            prov_verbatim_capable: 0,
            prov_extracted_only: 0,
            prov_sha256_verified: 0,
            prov_neo4j_only: 0,
            ranking_version: "fundamentality_v2.1".into(),
            verified_math_properties: 0,
            negative_constraints: 0,
            clusters_repaired: 0,
            pending_audits: 0,
            anomalies_total: 0,
            claims_total: 0,
            conflict_candidates: 0,
            recent_activity: Vec::new(),
            unresolved_lines: Vec::new(),
            equivalence_lines: Vec::new(),
            view: ConsolidationView::Activity,
            query_input: "Softmax".into(),
            editing_query: false,
            query_result: String::new(),
            probe_error: None,
            last_checked: None,
        }
    }
}


// ──────────────────────────────────────────────────────────────────────
// Consolidation tab — probing, lifecycle control, inspection & queries
// ──────────────────────────────────────────────────────────────────────
pub fn consolidator_script_path() -> PathBuf {
    let candidates = [
        PathBuf::from("scripts/consolidator.sh"),
        PathBuf::from("../scripts/consolidator.sh"),
        PathBuf::from("/home/jeb/programs/python_programs/paper_processor/scripts/consolidator.sh"),
    ];
    for p in candidates {
        if p.exists() {
            return p;
        }
    }
    PathBuf::from("scripts/consolidator.sh")
}

pub fn probe_consolidation(cons: &mut ConsolidationState) {
    cons.last_checked = Some(Instant::now());
    cons.probe_error = None;
    let port = pgis_port();
    let base = format!("http://127.0.0.1:{}", port);
    let Some(token) = load_pgis_token() else {
        cons.probe_error = Some("Missing PGIS token (~/.config/paper_processor/pgis.token)".into());
        return;
    };
    let agent = ureq::AgentBuilder::new()
        .timeout_connect(Duration::from_secs(2))
        .timeout_read(Duration::from_secs(5))
        .build();

    match agent
        .get(&format!("{}/api/consolidation/status", base))
        .set("Authorization", &format!("Bearer {}", token))
        .call()
    {
        Ok(resp) => match resp.into_json::<serde_json::Value>() {
            Ok(v) => {
                cons.ingestion_active = v["freshness"]["continuous_ingestion_active"]
                    .as_bool()
                    .unwrap_or(false);
                let c = &v["consolidation"];
                cons.available = c["available"].as_bool().unwrap_or(false);
                if !cons.available {
                    cons.service_state = "not_initialized".into();
                    cons.probe_error = Some(
                        c["note"]
                            .as_str()
                            .unwrap_or("Consolidation DB not initialized (press 's' to start)")
                            .into(),
                    );
                    return;
                }
                let ctrl = &c["control"];
                cons.service_state = ctrl["service_state"].as_str().unwrap_or("stopped").into();
                cons.paused = ctrl["paused"].as_bool().unwrap_or(false);
                cons.rate_limit_per_min = ctrl["rate_limit_per_min"].as_f64().unwrap_or(60.0);
                cons.backfill_batch_size = ctrl["backfill_batch_size"].as_u64().unwrap_or(25);
                cons.papers_per_min = ctrl["papers_per_min"].as_f64().unwrap_or(0.0);
                cons.llm_enabled = ctrl["llm_enabled"].as_bool().unwrap_or(false);
                cons.llm_calls_total = ctrl["llm_calls_total"].as_u64().unwrap_or(0);
                cons.llm_calls_last_hour = ctrl["llm_calls_last_hour"].as_u64().unwrap_or(0);
                cons.current_task = ctrl["current_task"].as_str().unwrap_or("idle").into();
                cons.last_checkpoint_at = ctrl["last_checkpoint_at"].as_str().unwrap_or("").into();

                let p = &c["papers"];
                cons.papers_consolidated = p["consolidated"].as_u64().unwrap_or(0);
                cons.papers_awaiting = p["awaiting_consolidation"].as_u64().unwrap_or(0);
                cons.papers_failed = p["failed"].as_u64().unwrap_or(0);

                let cc = &c["concepts"];
                cons.canonical_concepts = cc["canonical_concepts"].as_u64().unwrap_or(0);
                cons.ambiguous_concepts = cc["ambiguous_concepts"].as_u64().unwrap_or(0);
                cons.candidate_duplicates = cc["candidate_duplicate_concepts"].as_u64().unwrap_or(0);

                let m = &c["mechanisms"];
                cons.formal_mechanisms = m["formal_mechanisms"].as_u64().unwrap_or(0);
                cons.scientific_primitives = m["scientific_primitives"].as_u64().unwrap_or(0);
                cons.ranking_version = m["current_ranking_version"]
                    .as_str()
                    .unwrap_or("fundamentality_v2.1")
                    .into();

                let r = &c["relationships"];
                cons.verified_equivalences = r["verified_equivalences"].as_u64().unwrap_or(0);
                cons.candidate_equivalences = r["candidate_equivalences"].as_u64().unwrap_or(0);

                let pr = &c["provenance"];
                cons.provenance_verified = pr["source_verified_or_available"].as_u64().unwrap_or(0);
                cons.provenance_unresolved = pr["unresolved_provenance"].as_u64().unwrap_or(0);
                cons.provenance_coverage_pct = pr["coverage_pct"].as_f64().unwrap_or(0.0);
                let pdims = &pr["dimensions"];
                cons.prov_verbatim_capable = pdims["passage_retrieval_capability"]["verbatim_pdf_or_ocr"].as_u64().unwrap_or(0);
                cons.prov_extracted_only = pdims["passage_retrieval_capability"]["extracted_sections_only"].as_u64().unwrap_or(0);
                cons.prov_sha256_verified = pdims["source_identity_verification"]["sha256_verified"].as_u64().unwrap_or(0);
                cons.prov_neo4j_only = pdims["document_store_presence"]["neo4j_only"].as_u64().unwrap_or(0);

                let integ = &c["integrity"];
                cons.negative_constraints = integ["negative_identity_constraints"].as_u64().unwrap_or(0);
                cons.clusters_repaired = integ["clusters_repaired"].as_u64().unwrap_or(0);
                cons.pending_audits = integ["pending_audits"].as_u64().unwrap_or(0);
                cons.anomalies_total = integ["anomalies_total"].as_u64().unwrap_or(0);

                let cc_clm = &c["claims_and_conflicts"];
                cons.claims_total = cc_clm["total_claims"].as_u64().unwrap_or(0);
                cons.conflict_candidates = cc_clm["conflict_candidates"].as_u64().unwrap_or(0);
                cons.verified_math_properties = cc_clm["verified_mathematical_properties"].as_u64().unwrap_or(0);

                cons.recent_activity = c["recent_activity"]
                    .as_array()
                    .map(|arr| {
                        arr.iter()
                            .take(10)
                            .map(|ev| {
                                format!(
                                    "{} [{}] {}",
                                    ev["timestamp"].as_str().unwrap_or(""),
                                    ev["event_type"].as_str().unwrap_or(""),
                                    ev["summary"].as_str().unwrap_or("")
                                )
                            })
                            .collect()
                    })
                    .unwrap_or_default();
            }
            Err(e) => {
                cons.probe_error = Some(format!("Invalid JSON from /api/consolidation/status: {}", e));
            }
        },
        Err(e) => {
            cons.probe_error = Some(format!("PGIS unreachable ({}): start PGIS on Intelligence tab", e));
        }
    }
}

pub fn probe_consolidation_inspect(cons: &mut ConsolidationState) {
    let port = pgis_port();
    let Some(token) = load_pgis_token() else {
        return;
    };
    let agent = ureq::AgentBuilder::new()
        .timeout_connect(Duration::from_secs(2))
        .timeout_read(Duration::from_secs(5))
        .build();
    if let Ok(resp) = agent
        .get(&format!("http://127.0.0.1:{}/api/consolidation/inspect?limit=15", port))
        .set("Authorization", &format!("Bearer {}", token))
        .call()
    {
        if let Ok(v) = resp.into_json::<serde_json::Value>() {
            let mut u_lines = Vec::new();
            if let Some(arr) = v["ambiguous_terms"].as_array() {
                for t in arr {
                    let term = t["term"].as_str().unwrap_or("?");
                    let cnt = t["sense_count"].as_u64().unwrap_or(0);
                    let senses: Vec<String> = t["senses"]
                        .as_array()
                        .map(|sa| {
                            sa.iter()
                                .map(|s| {
                                    format!(
                                        "{} [{}]",
                                        s["preferred_name"].as_str().unwrap_or("?"),
                                        s["discipline"].as_str().unwrap_or("?")
                                    )
                                })
                                .collect()
                        })
                        .unwrap_or_default();
                    u_lines.push(format!("  AMBIGUOUS '{}' ({} senses): {}", term, cnt, senses.join(" | ")));
                }
            }
            if let Some(arr) = v["candidate_duplicates"].as_array() {
                for c in arr {
                    u_lines.push(format!(
                        "  CANDIDATE '{}' ~ '{}' (conf={:.2}, via {})",
                        c["source_concept_name"].as_str().unwrap_or("?"),
                        c["preferred_name"].as_str().unwrap_or("?"),
                        c["confidence"].as_f64().unwrap_or(0.0),
                        c["match_method"].as_str().unwrap_or("?"),
                    ));
                }
            }
            cons.unresolved_lines = u_lines;

            cons.equivalence_lines = v["equivalences"]
                .as_array()
                .map(|arr| {
                    arr.iter()
                        .map(|e| {
                            format!(
                                "  [{} | {}] {} <-> {} — {}",
                                e["rel_type"].as_str().unwrap_or("?"),
                                e["creation_method"].as_str().unwrap_or("?"),
                                e["source_id"].as_str().unwrap_or("?"),
                                e["target_id"].as_str().unwrap_or("?"),
                                e["derivation"].as_str().unwrap_or("").chars().take(90).collect::<String>()
                            )
                        })
                        .collect()
                })
                .unwrap_or_default();
        }
    }
}

pub fn run_consolidator_script(app: &mut App, action: &str) {
    let script = consolidator_script_path();
    match Command::new("bash").arg(&script).arg(action).output() {
        Ok(out) => {
            let stdout = String::from_utf8_lossy(&out.stdout).trim().to_string();
            let stderr = String::from_utf8_lossy(&out.stderr).trim().to_string();
            let msg = if !stdout.is_empty() {
                stdout.lines().last().unwrap_or("").to_string()
            } else if !stderr.is_empty() {
                stderr.lines().last().unwrap_or("").to_string()
            } else {
                format!("paper_consolidator {} completed.", action)
            };
            app.status_msg = msg;
        }
        Err(e) => {
            app.status_msg = format!("Failed to run {}: {}", script.display(), e);
        }
    }
    probe_consolidation(&mut app.consolidation);
}

pub fn post_consolidation_control(app: &mut App, payload: serde_json::Value, desc: &str) {
    let port = pgis_port();
    let Some(token) = load_pgis_token() else {
        app.status_msg = "Missing PGIS token.".into();
        return;
    };
    let agent = ureq::AgentBuilder::new()
        .timeout_connect(Duration::from_secs(2))
        .timeout_read(Duration::from_secs(5))
        .build();
    match agent
        .post(&format!("http://127.0.0.1:{}/api/consolidation/control", port))
        .set("Authorization", &format!("Bearer {}", token))
        .send_json(payload)
    {
        Ok(_) => {
            app.status_msg = desc.to_string();
            probe_consolidation(&mut app.consolidation);
        }
        Err(e) => {
            app.status_msg = format!("Consolidation control failed: {}", e);
        }
    }
}

pub fn run_mechanism_query(app: &mut App) {
    let q = app.consolidation.query_input.trim().to_string();
    if q.is_empty() {
        app.status_msg = "Mechanism query is empty.".into();
        return;
    }
    let Some(token) = load_pgis_token() else {
        app.consolidation.query_result = "Error: missing PGIS token.".into();
        return;
    };
    let port = pgis_port();
    let agent = ureq::AgentBuilder::new()
        .timeout_connect(Duration::from_secs(2))
        .timeout_read(Duration::from_secs(10))
        .build();
    let body = serde_json::json!({
        "query": q,
        "tool": "search_mechanisms",
        "limit": 5
    });
    match agent
        .post(&format!("http://127.0.0.1:{}/api/query", port))
        .set("Authorization", &format!("Bearer {}", token))
        .send_json(body)
    {
        Ok(resp) => match resp.into_json::<serde_json::Value>() {
            Ok(v) => {
                let mut lines = Vec::new();
                let cnt = v["count"].as_u64().unwrap_or(0);
                lines.push(format!("Matched {} formal mechanism(s) for '{}':", cnt, q));
                if let Some(arr) = v["mechanisms"].as_array() {
                    for m in arr.iter().take(4) {
                        let eqs = m["equations"]
                            .as_array()
                            .and_then(|a| a.first())
                            .and_then(|s| s.as_str())
                            .unwrap_or("—");
                        lines.push(format!(
                            "• {} [{} | F={:.2}] Eq: {}",
                            m["name"].as_str().unwrap_or("?"),
                            m["verification_status"].as_str().unwrap_or("?"),
                            m["fundamentality_score"].as_f64().unwrap_or(0.0),
                            eqs
                        ));
                    }
                }
                if let Some(note) = v["coverage_note"].as_str() {
                    lines.push(format!("Note: {}", note));
                }
                app.consolidation.query_result = lines.join("\n");
                app.consolidation.view = ConsolidationView::MechanismQuery;
                app.status_msg = format!("Mechanism query '{}' returned {} result(s).", q, cnt);
            }
            Err(e) => {
                app.consolidation.query_result = format!("Parse error: {}", e);
            }
        },
        Err(e) => {
            app.consolidation.query_result = format!("Query failed: {}", e);
        }
    }
}

pub fn handle_consolidation_query_input(app: &mut App, k: KeyEvent) {
    match k.code {
        KeyCode::Esc => {
            app.consolidation.editing_query = false;
            app.status_msg = "Mechanism query cancelled.".into();
        }
        KeyCode::Enter => {
            app.consolidation.editing_query = false;
            run_mechanism_query(app);
        }
        KeyCode::Backspace => {
            app.consolidation.query_input.pop();
        }
        KeyCode::Char(c) => {
            app.consolidation.query_input.push(c);
        }
        _ => {}
    }
}

pub fn handle_consolidation_key(app: &mut App, k: KeyEvent) {
    match k.code {
        KeyCode::Char('s') => run_consolidator_script(app, "start"),
        KeyCode::Char('x') => run_consolidator_script(app, "stop"),
        KeyCode::Char('p') => {
            let next_paused = !app.consolidation.paused;
            post_consolidation_control(
                app,
                serde_json::json!({ "paused": next_paused }),
                if next_paused { "Consolidation paused." } else { "Consolidation resumed." },
            );
        }
        KeyCode::Char('+') | KeyCode::Char('=') => {
            let next = (app.consolidation.rate_limit_per_min + 15.0).min(600.0);
            post_consolidation_control(
                app,
                serde_json::json!({ "rate_limit_per_min": next }),
                &format!("Consolidation rate limit set to {:.0} papers/min.", next),
            );
        }
        KeyCode::Char('-') => {
            let next = (app.consolidation.rate_limit_per_min - 15.0).max(5.0);
            post_consolidation_control(
                app,
                serde_json::json!({ "rate_limit_per_min": next }),
                &format!("Consolidation rate limit set to {:.0} papers/min.", next),
            );
        }
        KeyCode::Char(']') => {
            let next = (app.consolidation.backfill_batch_size + 10).min(500);
            post_consolidation_control(
                app,
                serde_json::json!({ "backfill_batch_size": next }),
                &format!("Backfill batch size set to {}.", next),
            );
        }
        KeyCode::Char('[') => {
            let next = app.consolidation.backfill_batch_size.saturating_sub(10).max(5);
            post_consolidation_control(
                app,
                serde_json::json!({ "backfill_batch_size": next }),
                &format!("Backfill batch size set to {}.", next),
            );
        }
        KeyCode::Char('u') => {
            probe_consolidation_inspect(&mut app.consolidation);
            app.consolidation.view = ConsolidationView::UnresolvedConcepts;
            app.status_msg = "Inspecting unresolved concepts & ambiguous senses.".into();
        }
        KeyCode::Char('e') => {
            probe_consolidation_inspect(&mut app.consolidation);
            app.consolidation.view = ConsolidationView::CandidateEquivalences;
            app.status_msg = "Inspecting verified & candidate equivalences.".into();
        }
        KeyCode::Char('a') => {
            app.consolidation.view = ConsolidationView::Activity;
        }
        KeyCode::Char('/') => {
            app.consolidation.editing_query = true;
            app.status_msg = "Type formal mechanism query, Enter to run, Esc to cancel.".into();
        }
        KeyCode::Char('r') => {
            probe_consolidation(&mut app.consolidation);
            app.status_msg = "Consolidation status refreshed.".into();
        }
        _ => {}
    }
}


// ── Consolidation tab (Continuous Knowledge Consolidation) ────────────
pub fn draw_consolidation(f: &mut Frame, app: &App, area: Rect) {
    let cons = &app.consolidation;
    let chunks = Layout::default()
        .direction(Direction::Vertical)
        .constraints([
            Constraint::Length(12), // Service Status + Knowledge Coverage
            Constraint::Min(9),     // Activity / Unresolved / Equivalences / Mechanism Query
            Constraint::Length(3),  // Controls / Query Input Bar
        ])
        .split(area);

    let top_cols = Layout::default()
        .direction(Direction::Horizontal)
        .constraints([Constraint::Percentage(50), Constraint::Percentage(50)])
        .split(chunks[0]);

    let svc_span = match cons.service_state.as_str() {
        "running" if !cons.paused => Span::styled("● RUNNING", Style::default().fg(NEON_GREEN).add_modifier(Modifier::BOLD)),
        "paused" => Span::styled("❚❚ PAUSED", Style::default().fg(NEON_YELLOW).add_modifier(Modifier::BOLD)),
        _ => Span::styled(format!("○ {}", cons.service_state.to_uppercase()), Style::default().fg(NEON_ORANGE).add_modifier(Modifier::BOLD)),
    };
    let ing_span = if cons.ingestion_active {
        Span::styled("● ACTIVE (uninterrupted)", Style::default().fg(NEON_GREEN))
    } else {
        Span::styled("idle", Style::default().fg(DIM_GREY))
    };

    let mut left_lines = vec![
        Line::from(vec![Span::styled("  Consolidator:   ", Style::default().fg(NEON_YELLOW)), svc_span]),
        Line::from(vec![Span::styled("  Ingestion:      ", Style::default().fg(NEON_YELLOW)), ing_span]),
        Line::from(vec![
            Span::styled("  Backlog / Done: ", Style::default().fg(NEON_YELLOW)),
            Span::styled(
                format!("{} consolidated · {} awaiting · {} failed", cons.papers_consolidated, cons.papers_awaiting, cons.papers_failed),
                Style::default().fg(NEON_CYAN),
            ),
        ]),
        Line::from(vec![
            Span::styled("  Throughput:     ", Style::default().fg(NEON_YELLOW)),
            Span::raw(format!(
                "{:.1} papers/min  (limit {:.0}/min · batch {})",
                cons.papers_per_min, cons.rate_limit_per_min, cons.backfill_batch_size
            )),
        ]),
        Line::from(vec![
            Span::styled("  Local LLM Use:  ", Style::default().fg(NEON_YELLOW)),
            Span::raw(format!(
                "{}  (total={} · last_hr={})",
                if cons.llm_enabled { "ENABLED" } else { "CPU-ONLY (off)" },
                cons.llm_calls_total,
                cons.llm_calls_last_hour
            )),
        ]),
        Line::from(vec![
            Span::styled("  Current Task:   ", Style::default().fg(NEON_YELLOW)),
            Span::raw(cons.current_task.clone()),
        ]),
        Line::from(vec![
            Span::styled("  Last Checkpt:   ", Style::default().fg(NEON_YELLOW)),
            Span::raw(if cons.last_checkpoint_at.is_empty() { "—" } else { &cons.last_checkpoint_at }),
        ]),
    ];
    if let Some(err) = &cons.probe_error {
        left_lines.push(Line::from(Span::styled(format!("  ⚠ {}", err), Style::default().fg(NEON_ORANGE))));
    }
    f.render_widget(
        Paragraph::new(left_lines)
            .wrap(Wrap { trim: false })
            .block(fancy_block(" Consolidation Service & Pipeline ", NEON_GREEN)),
        top_cols[0],
    );

    let right_lines = vec![
        Line::from(vec![
            Span::styled("  Canonical Concepts: ", Style::default().fg(NEON_YELLOW)),
            Span::styled(format!("{}", cons.canonical_concepts), Style::default().fg(NEON_CYAN)),
            Span::raw(format!("  (ambiguous: {} · cand dups: {})", cons.ambiguous_concepts, cons.candidate_duplicates)),
        ]),
        Line::from(vec![
            Span::styled("  Formal Mechanisms:  ", Style::default().fg(NEON_YELLOW)),
            Span::styled(format!("{}", cons.formal_mechanisms), Style::default().fg(NEON_CYAN)),
            Span::raw(format!("  (primitives: {} · {})", cons.scientific_primitives, cons.ranking_version)),
        ]),
        Line::from(vec![
            Span::styled("  Equivalences:       ", Style::default().fg(NEON_YELLOW)),
            Span::styled(format!("{} verified", cons.verified_equivalences), Style::default().fg(NEON_GREEN)),
            Span::raw(format!(" · {} candidate/analogy", cons.candidate_equivalences)),
        ]),
        Line::from(vec![
            Span::styled("  Provenance (ortho): ", Style::default().fg(NEON_YELLOW)),
            Span::styled(format!("{} verbatim", cons.prov_verbatim_capable), Style::default().fg(NEON_CYAN)),
            Span::raw(format!(
                " · {} extr-only · {} sha256 · {} neo4j-only",
                cons.prov_extracted_only, cons.prov_sha256_verified, cons.prov_neo4j_only
            )),
        ]),
        Line::from(vec![
            Span::styled("  Integrity & Audits: ", Style::default().fg(NEON_YELLOW)),
            Span::styled(format!("{} repaired", cons.clusters_repaired), Style::default().fg(NEON_GREEN)),
            Span::raw(format!(
                " · {} neg-links · {} pending · {} anom",
                cons.negative_constraints, cons.pending_audits, cons.anomalies_total
            )),
        ]),
        Line::from(vec![
            Span::styled("  Claims / Conflicts: ", Style::default().fg(NEON_YELLOW)),
            Span::styled(format!("{} claims", cons.claims_total), Style::default().fg(NEON_CYAN)),
            Span::raw(format!(
                " · {} cand · {} ver-math-prop",
                cons.conflict_candidates, cons.verified_math_properties
            )),
        ]),
        Line::from(Span::styled(
            "  Views: [a] Activity  [u] Unresolved Concepts  [e] Equivalences  [/] Mechanism Query",
            Style::default().fg(DIM_GREY),
        )),
    ];
    f.render_widget(
        Paragraph::new(right_lines)
            .wrap(Wrap { trim: false })
            .block(fancy_block(" Consolidated Knowledge Coverage (G2/G3/G4) ", NEON_CYAN)),
        top_cols[1],
    );

    let (mid_title, mid_lines) = match cons.view {
        ConsolidationView::Activity => (
            " Recent Consolidation Activity ",
            if cons.recent_activity.is_empty() {
                vec![Line::from(Span::styled("  No consolidation activity recorded yet.", Style::default().fg(DIM_GREY)))]
            } else {
                cons.recent_activity.iter().map(|s| Line::from(format!("  {}", s))).collect()
            },
        ),
        ConsolidationView::UnresolvedConcepts => (
            " Ambiguous Senses & Candidate Duplicate Concepts ",
            if cons.unresolved_lines.is_empty() {
                vec![Line::from(Span::styled("  No unresolved candidates found (press 'u' to refresh).", Style::default().fg(DIM_GREY)))]
            } else {
                cons.unresolved_lines.iter().map(|s| Line::from(s.clone())).collect()
            },
        ),
        ConsolidationView::CandidateEquivalences => (
            " Verified & Candidate Mechanism Equivalences ",
            if cons.equivalence_lines.is_empty() {
                vec![Line::from(Span::styled("  No equivalences found yet (press 'e' to refresh).", Style::default().fg(DIM_GREY)))]
            } else {
                cons.equivalence_lines.iter().map(|s| Line::from(s.clone())).collect()
            },
        ),
        ConsolidationView::MechanismQuery => (
            " Formal Mechanism Query Result ",
            if cons.query_result.is_empty() {
                vec![Line::from(Span::styled("  Press '/' to run a formal mechanism query.", Style::default().fg(DIM_GREY)))]
            } else {
                cons.query_result.lines().map(|l| Line::from(format!("  {}", l))).collect()
            },
        ),
    };
    f.render_widget(
        Paragraph::new(mid_lines)
            .wrap(Wrap { trim: false })
            .block(fancy_block(mid_title, NEON_MAGENTA)),
        chunks[1],
    );

    let bar_text = if cons.editing_query {
        Line::from(vec![
            Span::styled(" Mechanism> ", Style::default().fg(NEON_MAGENTA).add_modifier(Modifier::BOLD)),
            Span::styled(cons.query_input.clone(), Style::default().fg(Color::White)),
            Span::styled("▌  (Enter: search · Esc: cancel)", Style::default().fg(DIM_GREY)),
        ])
    } else {
        Line::from(vec![
            Span::styled(" [s]", Style::default().fg(NEON_GREEN)),
            Span::raw("Start "),
            Span::styled("[x]", Style::default().fg(Color::Red)),
            Span::raw("Stop "),
            Span::styled("[p]", Style::default().fg(NEON_YELLOW)),
            Span::raw(if cons.paused { "Resume " } else { "Pause " }),
            Span::styled("[+/-]", Style::default().fg(NEON_CYAN)),
            Span::raw("Rate "),
            Span::styled("[ / ]", Style::default().fg(NEON_CYAN)),
            Span::raw("Batch "),
            Span::styled("[u]", Style::default().fg(NEON_MAGENTA)),
            Span::raw("Unresolved "),
            Span::styled("[e]", Style::default().fg(NEON_MAGENTA)),
            Span::raw("Equiv "),
            Span::styled("[/]", Style::default().fg(NEON_MAGENTA)),
            Span::raw("MechQuery "),
            Span::styled("[r]", Style::default().fg(NEON_ORANGE)),
            Span::raw("Refresh"),
        ])
    };
    let bar_border = if cons.editing_query { NEON_MAGENTA } else { NEON_GREEN };
    f.render_widget(Paragraph::new(bar_text).block(fancy_block(" Controls ", bar_border)), chunks[2]);
}

