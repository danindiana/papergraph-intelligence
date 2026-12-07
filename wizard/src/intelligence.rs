//! Intelligence tab — PGIS MCP server probing, lifecycle control, and queries.

use crossterm::event::{KeyCode, KeyEvent};
use ratatui::{
    layout::{Constraint, Direction, Layout, Rect},
    style::{Color, Modifier, Style},
    text::{Line, Span},
    widgets::{Paragraph, Wrap},
    Frame,
};
use std::{path::PathBuf, process::Command, time::{Duration, Instant}};

use crate::theme::{fancy_block, DIM_GREY, NEON_CYAN, NEON_GREEN, NEON_MAGENTA, NEON_ORANGE, NEON_YELLOW};
use crate::App;

// ──────────────────────────────────────────────────────────────────────
// Intelligence tab — PaperGraph Intelligence Service (PGIS MCP server)
// ──────────────────────────────────────────────────────────────────────
pub struct IntelligenceState {
    pub running: bool,
    pub health_ok: bool,
    pub version: String,
    pub listen_host: String,
    pub listen_port: u16,
    pub local_mcp: String,
    pub lan_mcp: String,
    pub token_file: String,
    pub tls_enabled: bool,
    pub neo4j_connected: bool,
    pub total_nodes: u64,
    pub total_rels: u64,
    pub papers_count: u64,
    pub concepts_count: u64,
    pub theorems_count: u64,
    pub algorithms_count: u64,
    pub neo4j_latest_ts: String,
    pub sqlite_latest_ts: String,
    pub ingestion_active: bool,
    pub queries_served: u64,
    pub cache_hits: u64,
    pub last_ms: f64,
    pub avg_ms: f64,
    pub p95_ms: f64,
    pub active_clients: u64,
    pub clients: Vec<String>,
    pub capabilities: Vec<String>,
    pub recent_requests: Vec<String>,
    pub query_input: String,
    pub editing_query: bool,
    pub query_result: String,
    pub show_hermes_config: bool,
    pub probe_error: Option<String>,
    pub last_checked: Option<Instant>,
}

impl Default for IntelligenceState {
    fn default() -> Self {
        Self {
            running: false,
            health_ok: false,
            version: String::new(),
            listen_host: "0.0.0.0".into(),
            listen_port: 8787,
            local_mcp: "http://127.0.0.1:8787/mcp".into(),
            lan_mcp: "http://<lan-ip>:8787/mcp".into(),
            token_file: "~/.config/paper_processor/pgis.token".into(),
            tls_enabled: false,
            neo4j_connected: false,
            total_nodes: 0,
            total_rels: 0,
            papers_count: 0,
            concepts_count: 0,
            theorems_count: 0,
            algorithms_count: 0,
            neo4j_latest_ts: String::new(),
            sqlite_latest_ts: String::new(),
            ingestion_active: false,
            queries_served: 0,
            cache_hits: 0,
            last_ms: 0.0,
            avg_ms: 0.0,
            p95_ms: 0.0,
            active_clients: 0,
            clients: Vec::new(),
            capabilities: Vec::new(),
            recent_requests: Vec::new(),
            query_input: "linear attention".into(),
            editing_query: false,
            query_result: String::new(),
            show_hermes_config: false,
            probe_error: None,
            last_checked: None,
        }
    }
}


// ──────────────────────────────────────────────────────────────────────
// Intelligence tab — PGIS probing, lifecycle control, and test queries
// ──────────────────────────────────────────────────────────────────────
pub fn pgis_port() -> u16 {
    std::env::var("PGIS_PORT")
        .ok()
        .and_then(|s| s.parse::<u16>().ok())
        .unwrap_or(8787)
}

pub fn pgis_script_path() -> PathBuf {
    let candidates = [
        PathBuf::from("scripts/pgis.sh"),
        PathBuf::from("../scripts/pgis.sh"),
        PathBuf::from("/home/jeb/programs/python_programs/paper_processor/scripts/pgis.sh"),
    ];
    for p in candidates {
        if p.exists() {
            return p;
        }
    }
    PathBuf::from("scripts/pgis.sh")
}

pub fn load_pgis_token() -> Option<String> {
    if let Ok(tok) = std::env::var("PGIS_API_TOKEN") {
        let t = tok.trim().to_string();
        if !t.is_empty() {
            return Some(t);
        }
    }
    let home = std::env::var("HOME").ok()?;
    let path = PathBuf::from(home).join(".config/paper_processor/pgis.token");
    std::fs::read_to_string(path)
        .ok()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
}

pub fn probe_intelligence(intel: &mut IntelligenceState) {
    intel.last_checked = Some(Instant::now());
    intel.probe_error = None;
    let port = pgis_port();
    intel.listen_port = port;
    let base = format!("http://127.0.0.1:{}", port);

    let agent = ureq::AgentBuilder::new()
        .timeout_connect(Duration::from_secs(2))
        .timeout_read(Duration::from_secs(5))
        .build();

    // 1. Minimal health check
    let health_ok = agent
        .get(&format!("{}/health", base))
        .call()
        .map(|r| r.status() == 200)
        .unwrap_or(false);
    intel.health_ok = health_ok;
    intel.running = health_ok;
    if !health_ok {
        intel.neo4j_connected = false;
        intel.probe_error = Some(format!(
            "PGIS not reachable on 127.0.0.1:{} (press 's' to start)",
            port
        ));
        return;
    }

    // 2. Full authenticated /api/status
    let Some(token) = load_pgis_token() else {
        intel.probe_error = Some(
            "PGIS is healthy, but no token found at ~/.config/paper_processor/pgis.token".into(),
        );
        return;
    };

    match agent
        .get(&format!("{}/api/status?refresh=true", base))
        .set("Authorization", &format!("Bearer {}", token))
        .call()
    {
        Ok(resp) => match resp.into_json::<serde_json::Value>() {
            Ok(v) => {
                intel.version = v["version"].as_str().unwrap_or("").to_string();
                let l = &v["listening"];
                intel.listen_host = l["host"].as_str().unwrap_or("0.0.0.0").to_string();
                intel.listen_port = l["port"].as_u64().unwrap_or(port as u64) as u16;
                intel.local_mcp = l["local_mcp"].as_str().unwrap_or("").to_string();
                intel.lan_mcp = l["lan_mcp"].as_str().unwrap_or("").to_string();
                intel.token_file = l["token_file"].as_str().unwrap_or("").to_string();
                intel.tls_enabled = l["tls_enabled"].as_bool().unwrap_or(false);

                let n = &v["neo4j"];
                intel.neo4j_connected = n["connected"].as_bool().unwrap_or(false);
                intel.total_nodes = n["total_nodes"].as_u64().unwrap_or(0);
                intel.total_rels = n["total_relationships"].as_u64().unwrap_or(0);
                intel.papers_count = n["counts"]["papers"].as_u64().unwrap_or(0);
                intel.concepts_count = n["counts"]["concepts"].as_u64().unwrap_or(0);
                intel.theorems_count = n["counts"]["theorems"].as_u64().unwrap_or(0);
                intel.algorithms_count = n["counts"]["algorithms"].as_u64().unwrap_or(0);

                let f = &v["freshness"];
                intel.neo4j_latest_ts = f["neo4j_latest_processed_at"]
                    .as_str()
                    .unwrap_or("")
                    .to_string();
                intel.sqlite_latest_ts = f["sqlite_latest_updated_at"]
                    .as_str()
                    .unwrap_or("")
                    .to_string();
                intel.ingestion_active = f["continuous_ingestion_active"].as_bool().unwrap_or(false);

                let t = &v["telemetry"];
                intel.queries_served = t["queries_served"].as_u64().unwrap_or(0);
                intel.cache_hits = t["cache_hits"].as_u64().unwrap_or(0);
                intel.last_ms = t["latency_ms"]["last"].as_f64().unwrap_or(0.0);
                intel.avg_ms = t["latency_ms"]["avg"].as_f64().unwrap_or(0.0);
                intel.p95_ms = t["latency_ms"]["p95"].as_f64().unwrap_or(0.0);
                intel.active_clients = t["active_clients"].as_u64().unwrap_or(0);

                intel.clients = t["clients"]
                    .as_array()
                    .map(|arr| {
                        arr.iter()
                            .map(|c| {
                                format!(
                                    "{} @ {} ({} req, idle {}s)",
                                    c["client_name"].as_str().unwrap_or("mcp"),
                                    c["client_ip"].as_str().unwrap_or("?"),
                                    c["requests"].as_u64().unwrap_or(0),
                                    c["idle_seconds"].as_f64().unwrap_or(0.0) as u64,
                                )
                            })
                            .collect()
                    })
                    .unwrap_or_default();

                intel.capabilities = v["capabilities"]
                    .as_array()
                    .map(|arr| {
                        arr.iter()
                            .filter_map(|x| x.as_str().map(|s| s.to_string()))
                            .collect()
                    })
                    .unwrap_or_default();

                intel.recent_requests = t["recent_requests"]
                    .as_array()
                    .map(|arr| {
                        arr.iter()
                            .take(6)
                            .map(|r| {
                                let ok = if r["ok"].as_bool().unwrap_or(false) { "✓" } else { "✗" };
                                let cache = if r["cache_hit"].as_bool().unwrap_or(false) { " [cache]" } else { "" };
                                format!(
                                    "{} {} {:<16} {:>5.0}ms  {}  \"{}\"{}",
                                    r["timestamp"].as_str().unwrap_or(""),
                                    ok,
                                    r["tool"].as_str().unwrap_or(""),
                                    r["latency_ms"].as_f64().unwrap_or(0.0),
                                    r["client_ip"].as_str().unwrap_or(""),
                                    r["query_preview"].as_str().unwrap_or(""),
                                    cache,
                                )
                            })
                            .collect()
                    })
                    .unwrap_or_default();
            }
            Err(e) => {
                intel.probe_error = Some(format!("Invalid JSON from /api/status: {}", e));
            }
        },
        Err(e) => {
            intel.probe_error = Some(format!("GET /api/status failed: {}", e));
        }
    }
}

pub fn run_pgis_control(app: &mut App, action: &str) {
    let script = pgis_script_path();
    match Command::new("bash").arg(&script).arg(action).output() {
        Ok(out) => {
            let stdout = String::from_utf8_lossy(&out.stdout).trim().to_string();
            let stderr = String::from_utf8_lossy(&out.stderr).trim().to_string();
            let msg = if !stdout.is_empty() {
                stdout.lines().last().unwrap_or("").to_string()
            } else if !stderr.is_empty() {
                stderr.lines().last().unwrap_or("").to_string()
            } else {
                format!("PGIS {} completed.", action)
            };
            app.status_msg = msg;
        }
        Err(e) => {
            app.status_msg = format!("Failed to run {}: {}", script.display(), e);
        }
    }
    probe_intelligence(&mut app.intelligence);
}

pub fn run_pgis_test_query(app: &mut App) {
    let q = app.intelligence.query_input.trim().to_string();
    if q.is_empty() {
        app.status_msg = "Query is empty.".into();
        return;
    }
    let Some(token) = load_pgis_token() else {
        app.intelligence.query_result = "Error: missing PGIS token file.".into();
        return;
    };
    let port = pgis_port();
    let url = format!("http://127.0.0.1:{}/api/query", port);
    let agent = ureq::AgentBuilder::new()
        .timeout_connect(Duration::from_secs(2))
        .timeout_read(Duration::from_secs(15))
        .build();
    let body = serde_json::json!({
        "query": q,
        "tool": "build_context",
        "token_budget": 1024,
        "focus": "balanced"
    });
    match agent
        .post(&url)
        .set("Authorization", &format!("Bearer {}", token))
        .send_json(body)
    {
        Ok(resp) => match resp.into_json::<serde_json::Value>() {
            Ok(v) => {
                let est = v["estimated_tokens"].as_u64().unwrap_or(0);
                let budget = v["token_budget"].as_u64().unwrap_or(1024);
                let txt = v["context_text"].as_str().unwrap_or("(no context returned)");
                let preview: String = txt.lines().take(18).collect::<Vec<_>>().join("\n");
                app.intelligence.query_result = format!(
                    "OK — ~{}/{} tokens:\n{}",
                    est, budget, preview
                );
                app.status_msg = format!("PGIS query '{}' succeeded (~{} tokens).", q, est);
                probe_intelligence(&mut app.intelligence);
            }
            Err(e) => {
                app.intelligence.query_result = format!("Parse error: {}", e);
            }
        },
        Err(e) => {
            app.intelligence.query_result = format!("Query error: {}", e);
            app.status_msg = "PGIS query failed (is PGIS running?).".into();
        }
    }
}

pub fn handle_intelligence_query_input(app: &mut App, k: KeyEvent) {
    match k.code {
        KeyCode::Esc => {
            app.intelligence.editing_query = false;
            app.status_msg = "Query input cancelled.".into();
        }
        KeyCode::Enter => {
            app.intelligence.editing_query = false;
            run_pgis_test_query(app);
        }
        KeyCode::Backspace => {
            app.intelligence.query_input.pop();
        }
        KeyCode::Char(c) => {
            app.intelligence.query_input.push(c);
        }
        _ => {}
    }
}

pub fn handle_intelligence_key(app: &mut App, k: KeyEvent) {
    match k.code {
        KeyCode::Char('s') => run_pgis_control(app, "start"),
        KeyCode::Char('x') => run_pgis_control(app, "stop"),
        KeyCode::Char('r') => run_pgis_control(app, "restart"),
        KeyCode::Char('h') => {
            probe_intelligence(&mut app.intelligence);
            app.status_msg = if app.intelligence.health_ok {
                "PGIS health check: OK.".into()
            } else {
                "PGIS health check: NOT RUNNING.".into()
            };
        }
        KeyCode::Char('/') => {
            app.intelligence.editing_query = true;
            app.status_msg = "Type scientific query, Enter to run, Esc to cancel.".into();
        }
        KeyCode::Char('c') => {
            app.intelligence.show_hermes_config = !app.intelligence.show_hermes_config;
        }
        _ => {}
    }
}


// ── Intelligence tab (PGIS MCP Server) ────────────────────────────────
pub fn draw_intelligence(f: &mut Frame, app: &App, area: Rect) {
    let intel = &app.intelligence;
    let chunks = Layout::default()
        .direction(Direction::Vertical)
        .constraints([
            Constraint::Length(12), // Service, Endpoint & Graph Freshness
            Constraint::Min(9),     // Recent Requests OR Hermes Config OR Query Output
            Constraint::Length(3),  // Interactive Query / Controls Bar
        ])
        .split(area);

    // ── Top panel: Split left (Service/MCP/LAN) & right (Graph/Freshness/Latency) ──
    let top_cols = Layout::default()
        .direction(Direction::Horizontal)
        .constraints([Constraint::Percentage(52), Constraint::Percentage(48)])
        .split(chunks[0]);

    let status_span = if intel.running {
        Span::styled(
            format!("● RUNNING (v{})", intel.version),
            Style::default().fg(NEON_GREEN).add_modifier(Modifier::BOLD),
        )
    } else {
        Span::styled(
            "○ STOPPED",
            Style::default().fg(Color::Red).add_modifier(Modifier::BOLD),
        )
    };
    let neo_span = if intel.neo4j_connected {
        Span::styled("● CONNECTED", Style::default().fg(NEON_GREEN))
    } else {
        Span::styled("○ DISCONNECTED", Style::default().fg(NEON_ORANGE))
    };

    let mut left_lines = vec![
        Line::from(vec![Span::styled("  Status:       ", Style::default().fg(NEON_YELLOW)), status_span]),
        Line::from(vec![
            Span::styled("  Listen:       ", Style::default().fg(NEON_YELLOW)),
            Span::raw(format!(
                "{}:{}  (TLS: {})",
                intel.listen_host,
                intel.listen_port,
                if intel.tls_enabled { "on" } else { "off" }
            )),
        ]),
        Line::from(vec![
            Span::styled("  LAN MCP URL:  ", Style::default().fg(NEON_YELLOW)),
            Span::styled(intel.lan_mcp.clone(), Style::default().fg(NEON_CYAN)),
        ]),
        Line::from(vec![
            Span::styled("  Local MCP:    ", Style::default().fg(NEON_YELLOW)),
            Span::raw(intel.local_mcp.clone()),
        ]),
        Line::from(vec![
            Span::styled("  Auth Token:   ", Style::default().fg(NEON_YELLOW)),
            Span::raw(intel.token_file.clone()),
        ]),
        Line::from(vec![
            Span::styled("  Clients:      ", Style::default().fg(NEON_YELLOW)),
            Span::raw(format!("{} active MCP session(s)", intel.active_clients)),
        ]),
        Line::from(vec![
            Span::styled("  Capabilities: ", Style::default().fg(NEON_YELLOW)),
            Span::styled(
                if intel.capabilities.is_empty() {
                    "—".into()
                } else {
                    intel.capabilities.join(", ")
                },
                Style::default().fg(DIM_GREY),
            ),
        ]),
    ];
    if let Some(err) = &intel.probe_error {
        left_lines.push(Line::from(Span::styled(
            format!("  ⚠ {}", err),
            Style::default().fg(NEON_ORANGE),
        )));
    }
    let left_p = Paragraph::new(left_lines)
        .wrap(Wrap { trim: false })
        .block(fancy_block(" PGIS Service & LAN Endpoint ", NEON_GREEN));
    f.render_widget(left_p, top_cols[0]);

    let ing_badge = if intel.ingestion_active {
        Span::styled("LIVE (paper_proc active)", Style::default().fg(NEON_GREEN))
    } else {
        Span::styled("idle", Style::default().fg(DIM_GREY))
    };
    let right_lines = vec![
        Line::from(vec![Span::styled("  Neo4j Graph:  ", Style::default().fg(NEON_YELLOW)), neo_span]),
        Line::from(vec![
            Span::styled("  Nodes / Rels: ", Style::default().fg(NEON_YELLOW)),
            Span::styled(
                format!("{} nodes  ·  {} rels", intel.total_nodes, intel.total_rels),
                Style::default().fg(NEON_CYAN),
            ),
        ]),
        Line::from(vec![
            Span::styled("  Breakdown:    ", Style::default().fg(NEON_YELLOW)),
            Span::raw(format!(
                "{} papers · {} concepts · {} thm · {} alg",
                intel.papers_count, intel.concepts_count, intel.theorems_count, intel.algorithms_count
            )),
        ]),
        Line::from(vec![
            Span::styled("  Neo4j Latest: ", Style::default().fg(NEON_YELLOW)),
            Span::raw(if intel.neo4j_latest_ts.is_empty() { "—" } else { &intel.neo4j_latest_ts }),
        ]),
        Line::from(vec![
            Span::styled("  SQLite Live:  ", Style::default().fg(NEON_YELLOW)),
            Span::raw(if intel.sqlite_latest_ts.is_empty() { "—" } else { &intel.sqlite_latest_ts }),
        ]),
        Line::from(vec![Span::styled("  Ingestion:    ", Style::default().fg(NEON_YELLOW)), ing_badge]),
        Line::from(vec![
            Span::styled("  Queries:      ", Style::default().fg(NEON_YELLOW)),
            Span::raw(format!(
                "{} served ({} cache hits) · last {:.0}ms · avg {:.0}ms · p95 {:.0}ms",
                intel.queries_served, intel.cache_hits, intel.last_ms, intel.avg_ms, intel.p95_ms
            )),
        ]),
    ];
    let right_p = Paragraph::new(right_lines)
        .wrap(Wrap { trim: false })
        .block(fancy_block(" Live Knowledge Graph & Telemetry ", NEON_CYAN));
    f.render_widget(right_p, top_cols[1]);

    // ── Middle panel: Hermes Config OR Test Query Result + Recent Requests ──
    if intel.show_hermes_config {
        let cfg_lines = vec![
            Line::from(Span::styled(
                "LAN Hermes Agent Setup (press 'c' to close):",
                Style::default().fg(NEON_GREEN).add_modifier(Modifier::BOLD),
            )),
            Line::from(""),
            Line::from("  1. On this host, print token:  .venv/bin/python -m pgis token --show"),
            Line::from("  2. On each LAN Hermes client, set PGIS_API_TOKEN in ~/.hermes/.env"),
            Line::from("  3. Add to ~/.hermes/config.yaml on the client:"),
            Line::from(Span::styled("     mcp_servers:", Style::default().fg(NEON_CYAN))),
            Line::from(Span::styled("       papergraph:", Style::default().fg(NEON_CYAN))),
            Line::from(Span::styled(format!("         url: {}", intel.lan_mcp), Style::default().fg(NEON_CYAN))),
            Line::from(Span::styled("         headers:", Style::default().fg(NEON_CYAN))),
            Line::from(Span::styled("           Authorization: \"Bearer ${PGIS_API_TOKEN}\"", Style::default().fg(NEON_CYAN))),
            Line::from(""),
            Line::from(format!(
                "  Or CLI:  hermes mcp add papergraph --url {} --auth header",
                intel.lan_mcp
            )),
            Line::from("  Skill:   copy skills/papergraph-research/SKILL.md -> ~/.hermes/skills/research/papergraph-research/"),
        ];
        let p = Paragraph::new(cfg_lines)
            .wrap(Wrap { trim: false })
            .block(fancy_block(" Hermes Agent LAN Client Config ", NEON_MAGENTA));
        f.render_widget(p, chunks[1]);
    } else {
        let mid_cols = Layout::default()
            .direction(Direction::Horizontal)
            .constraints([Constraint::Percentage(52), Constraint::Percentage(48)])
            .split(chunks[1]);

        let mut req_lines: Vec<Line> = Vec::new();
        if intel.recent_requests.is_empty() {
            req_lines.push(Line::from(Span::styled(
                "  No retrieval requests recorded yet. Press '/' to run a test query.",
                Style::default().fg(DIM_GREY),
            )));
        } else {
            for r in &intel.recent_requests {
                req_lines.push(Line::from(format!("  {}", r)));
            }
        }
        if !intel.clients.is_empty() {
            req_lines.push(Line::from(""));
            req_lines.push(Line::from(Span::styled(
                "  Connected MCP Clients:",
                Style::default().fg(NEON_YELLOW),
            )));
            for c in &intel.clients {
                req_lines.push(Line::from(format!("    • {}", c)));
            }
        }
        let req_p = Paragraph::new(req_lines)
            .wrap(Wrap { trim: false })
            .block(fancy_block(" Recent Requests & Clients ", NEON_GREEN));
        f.render_widget(req_p, mid_cols[0]);

        let res_text = if intel.query_result.is_empty() {
            "Press '/' to type a scientific query and press Enter to test live PGIS retrieval."
        } else {
            &intel.query_result
        };
        let res_p = Paragraph::new(res_text)
            .wrap(Wrap { trim: false })
            .block(fancy_block(" Retrieval Test Output ", NEON_CYAN));
        f.render_widget(res_p, mid_cols[1]);
    }

    // ── Bottom bar: Query input + Controls ──
    let bar_text = if intel.editing_query {
        Line::from(vec![
            Span::styled(" Query> ", Style::default().fg(NEON_MAGENTA).add_modifier(Modifier::BOLD)),
            Span::styled(intel.query_input.clone(), Style::default().fg(Color::White)),
            Span::styled("▌  (Enter: run · Esc: cancel)", Style::default().fg(DIM_GREY)),
        ])
    } else {
        Line::from(vec![
            Span::styled(" [s]", Style::default().fg(NEON_GREEN)),
            Span::raw("Start "),
            Span::styled("[x]", Style::default().fg(Color::Red)),
            Span::raw("Stop "),
            Span::styled("[r]", Style::default().fg(NEON_ORANGE)),
            Span::raw("Restart "),
            Span::styled("[h/F5]", Style::default().fg(NEON_CYAN)),
            Span::raw("Health "),
            Span::styled("[/]", Style::default().fg(NEON_MAGENTA)),
            Span::raw(format!("Query(\"{}\") ", intel.query_input)),
            Span::styled("[c]", Style::default().fg(NEON_YELLOW)),
            Span::raw("Hermes Config"),
        ])
    };
    let bar_border = if intel.editing_query { NEON_MAGENTA } else { NEON_GREEN };
    let bar = Paragraph::new(bar_text).block(fancy_block(" Controls ", bar_border));
    f.render_widget(bar, chunks[2]);
}

