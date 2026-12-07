//! paper-wizard — Ratatui TUI for the paper_processor.py pipeline.
//!
//! Tabs: Overview · Scan · Config · Run · Help
//! Key: Tab / Shift-Tab switch tabs, q quits, ? help.

use anyhow::Result;
use crossterm::{
    event::{
        self, DisableMouseCapture, EnableMouseCapture, Event, KeyCode, KeyEvent, KeyEventKind,
        KeyModifiers,
    },
    execute,
    terminal::{disable_raw_mode, enable_raw_mode, EnterAlternateScreen, LeaveAlternateScreen},
};
use ratatui::{
    layout::{Alignment, Constraint, Direction, Layout, Rect},
    style::{Color, Modifier, Style},
    text::{Line, Span},
    widgets::{
        Block, BorderType, Borders, Clear, Gauge, List, ListItem, ListState, Paragraph, Tabs, Wrap,
    },
    Frame, Terminal,
};
use rusqlite::{Connection, OptionalExtension};
use std::{
    io::{self, BufRead, BufReader},
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    sync::{
        mpsc::{self, Receiver, Sender, TryRecvError},
        Arc, Mutex,
    },
    thread,
    time::{Duration, Instant, SystemTime},
};
use walkdir::WalkDir;

// ──────────────────────────────────────────────────────────────────────
// Theme — neon-on-black to match the pipeline's diagram aesthetic
// ──────────────────────────────────────────────────────────────────────
const NEON_GREEN: Color = Color::Rgb(0x00, 0xFF, 0x41);
const NEON_MAGENTA: Color = Color::Rgb(0xFF, 0x00, 0xFF);
const NEON_CYAN: Color = Color::Rgb(0x00, 0xFF, 0xFF);
const NEON_ORANGE: Color = Color::Rgb(0xFF, 0x66, 0x00);
const NEON_YELLOW: Color = Color::Rgb(0xFF, 0xFF, 0x00);
const DIM_GREY: Color = Color::Rgb(0x55, 0x55, 0x55);

const PROCESSOR_PY: &str = "paper_processor.py";
fn default_papers_dir() -> String {
    let home = std::env::var("HOME").unwrap_or_else(|_| "/tmp".to_string());
    format!("{}/Documents/AI-ML_Papers", home)
}
const VENV_PYTHON: &str = "/home/jeb/programs/python_programs/venv/bin/python";
const OLLAMA_URL: &str = "http://localhost:11434";
const TAB_TITLES: &[&str] = &[
    "Overview",
    "Scan",
    "Config",
    "Run",
    "Graphs",
    "Networking",
    "Docker",
    "Intelligence",
    "Consolidation",
    "Help",
];

// Every known entry point for the pipeline, across this repo's forked
// variants — matched against full command lines so a process started
// outside this TUI (nohup, another terminal, a cron job, ...) is still
// detected rather than only ones this TUI itself spawned.
const PIPELINE_SCRIPT_NAMES: &[&str] = &[
    "paper_processor.py",
    "paper_proc_smrtevict.py",
    "paper_processor_dir.py",
    "vram_resident_processor.py",
    "paper_proc_live.py",
];

// ──────────────────────────────────────────────────────────────────────
// Known-good model lists (mirrors paper_processor.py KNOWN_GOOD_* lists)
// ──────────────────────────────────────────────────────────────────────
struct ModelEntry {
    name: &'static str,
    vram: &'static str,
    role: &'static str,
}

const KNOWN_GOOD_MODELS: &[ModelEntry] = &[
    ModelEntry { name: "nemotron-3-nano-30b-small:latest",   vram: "~24 GB", role: "xl_quality — current default" },
    ModelEntry { name: "deepseek-r1:32b",                    vram: "~19 GB", role: "xl_reason — chain-of-thought" },
    ModelEntry { name: "deepseek-r1:14b-qwen-distill-q8_0", vram: "~15 GB", role: "mid_reason — Q8 fidelity" },
    ModelEntry { name: "devstral:24b",                       vram: "~14 GB", role: "mid_code — code + text" },
    ModelEntry { name: "qwen3.6:35b",                        vram: "~23 GB", role: "xl — strong general reasoning" },
    ModelEntry { name: "deepseek-r1:14b",                    vram: "~9 GB",  role: "single — reliable, 9 GB" },
    ModelEntry { name: "gpt-oss:20b",                        vram: "~13 GB", role: "text-only alternative" },
    ModelEntry { name: "deepseek-r1:8b",                     vram: "~5 GB",  role: "fast — quick fallback" },
];

const KNOWN_GOOD_CODE_MODELS: &[ModelEntry] = &[
    ModelEntry { name: "qwen3-coder:30b",              vram: "~18 GB", role: "xl_code — current default, best C++" },
    ModelEntry { name: "devstral:24b",                 vram: "~14 GB", role: "mid_code — strong code, lower VRAM" },
    ModelEntry { name: "qwen2.5-coder:14b-base-q6_K", vram: "~12 GB", role: "single — Q6 fidelity" },
    ModelEntry { name: "qwen2.5-coder:14b",           vram: "~9 GB",  role: "single — reliable, single-GPU" },
    ModelEntry { name: "deepseek-coder-v2:16b",       vram: "~9 GB",  role: "single — fast alternative" },
    ModelEntry { name: "qwen2.5-coder:7b",            vram: "~5 GB",  role: "fast — quick fallback" },
];

// ──────────────────────────────────────────────────────────────────────
// App state
// ──────────────────────────────────────────────────────────────────────
#[derive(Clone, Copy, PartialEq, Eq)]
enum Status {
    NotStarted,
    Partial,
    Complete,
}

struct PaperEntry {
    rel_path: String,
    status: Status,
    model: Option<String>,
}

struct ScanResult {
    entries: Vec<PaperEntry>,
    complete: usize,
    partial: usize,
    pending: usize,
}

#[derive(PartialEq, Eq)]
enum Backend {
    Ollama,
    Openclaw,
}
impl Backend {
    fn as_str(&self) -> &'static str {
        match self {
            Backend::Ollama => "ollama",
            Backend::Openclaw => "openclaw",
        }
    }
}

struct Config {
    papers_dir:          String,
    backend:             Backend,
    model_override:      String, // empty = auto-select by page count
    code_model_override: String, // empty = use CODE_MODEL default (qwen3-coder:30b)
    single_paper:        String, // empty = all
    reprocess:           String, // empty | summary|logic|cpp|diagrams|extras|all
    workers:             u32,
}

impl Default for Config {
    fn default() -> Self {
        Self {
            papers_dir:          default_papers_dir(),
            backend:             Backend::Ollama,
            model_override:      String::new(),
            code_model_override: String::new(),
            single_paper:        String::new(),
            reprocess:           String::new(),
            workers:             1,
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum ConfigField {
    PapersDir,
    Backend,
    Model,
    CodeModel,
    Paper,
    Reprocess,
    Workers,
}
impl ConfigField {
    fn next(self) -> Self {
        match self {
            ConfigField::PapersDir  => ConfigField::Backend,
            ConfigField::Backend    => ConfigField::Model,
            ConfigField::Model      => ConfigField::CodeModel,
            ConfigField::CodeModel  => ConfigField::Paper,
            ConfigField::Paper      => ConfigField::Reprocess,
            ConfigField::Reprocess  => ConfigField::Workers,
            ConfigField::Workers    => ConfigField::PapersDir,
        }
    }
}

struct RunState {
    child: Option<Child>,
    rx: Option<Receiver<String>>,
    log: Vec<String>,
    scroll: u16,
    autoscroll: bool,
    started: Option<Instant>,
    finished: bool,
    exit_code: Option<i32>,
    current_paper: String,
    current_section: String,
    papers_done: usize,
}

impl Default for RunState {
    fn default() -> Self {
        Self {
            child: None,
            rx: None,
            log: Vec::new(),
            scroll: 0,
            autoscroll: true,
            started: None,
            finished: false,
            exit_code: None,
            current_paper: String::new(),
            current_section: String::new(),
            papers_done: 0,
        }
    }
}

/// How long to wait after a graceful SIGTERM before escalating to SIGKILL.
/// Generous because the Python pipeline scripts' `_install_signal_handlers()`
/// only checks for shutdown between work units — possibly mid-LLM-call.
const STOP_GRACE: Duration = Duration::from_secs(20);

#[derive(Clone, Copy, PartialEq, Eq)]
enum InstanceState {
    Alive,
    Paused,
    Gone,
}

/// Unifies "a process this TUI itself launched" and "a process detected
/// running externally" under one selectable, controllable list — the Run
/// tab no longer only knows about its own spawned `Child`.
struct PipelineInstance {
    pid: u32,
    script: String,
    is_own_child: bool,
    state: InstanceState,
    /// Set the moment a graceful stop (SIGTERM) is sent; used to drive
    /// tick-based escalation to SIGKILL after STOP_GRACE, and to know
    /// when it's safe to relaunch during a restart.
    pending_stop: Option<Instant>,
    stop_escalated: bool,
    /// True only for a stop initiated by the restart flow — once this
    /// instance's pid is confirmed Gone, the tick loop relaunches via the
    /// current Config (not an argv replay of whatever this originally
    /// started with).
    restart_after_stop: bool,
}

struct Health {
    ollama_ok: bool,
    ollama_models: usize,
    graphviz_ok: bool,
    gpu_info: String,
    python_ok: bool,
    last_checked: Option<Instant>,
    /// (pid, script name) for every matching pipeline process found running
    /// system-wide that this TUI did NOT itself launch — e.g. started via
    /// `nohup ... &` from a shell, or by another terminal/session entirely.
    external_pipeline: Vec<(u32, String)>,
}

impl Default for Health {
    fn default() -> Self {
        Self {
            ollama_ok: false,
            ollama_models: 0,
            graphviz_ok: false,
            gpu_info: String::from("(not probed yet)"),
            python_ok: false,
            last_checked: None,
            external_pipeline: Vec::new(),
        }
    }
}

// ──────────────────────────────────────────────────────────────────────
// Graphs tab — Neo4j containers, pipeline disk usage, CosmosGL status
// ──────────────────────────────────────────────────────────────────────
struct Neo4jContainerInfo {
    name: String,
    image: String,
    status: String,
    http_port: Option<u16>,
    bolt_port: Option<u16>,
    data_path: Option<PathBuf>,
    data_size: Option<String>,
    node_count: Option<u64>,
    edge_count: Option<u64>,
    query_error: Option<String>,
    is_primary: bool,
}

struct GraphsHealth {
    containers: Vec<Neo4jContainerInfo>,
    docker_error: Option<String>,
    pipeline_db_path: PathBuf,
    pipeline_data_dir_size: Option<String>,
    mount_total: Option<String>,
    mount_used: Option<String>,
    mount_avail: Option<String>,
    mount_point: Option<String>,
    cosmos_systemd_active: bool,
    cosmos_port_listening: bool,
    last_checked: Option<Instant>,
}

impl Default for GraphsHealth {
    fn default() -> Self {
        Self {
            containers: Vec::new(),
            docker_error: None,
            pipeline_db_path: resolve_db_path(),
            pipeline_data_dir_size: None,
            mount_total: None,
            mount_used: None,
            mount_avail: None,
            mount_point: None,
            cosmos_systemd_active: false,
            cosmos_port_listening: false,
            last_checked: None,
        }
    }
}

// ──────────────────────────────────────────────────────────────────────
// Graphs tab — Neo4j backup & restore
// ──────────────────────────────────────────────────────────────────────
struct DumpEntry {
    path: PathBuf,
    size_bytes: u64,
    modified: SystemTime,
}

enum PendingConfirm {
    Backup {
        container: String,
        data_path: PathBuf,
    },
    Restore {
        container: String,
        data_path: PathBuf,
        dump_path: PathBuf,
    },
}

enum BackupJobKind {
    Backup,
    Restore,
}

struct BackupJob {
    kind: BackupJobKind,
    container: String,
    rx: Receiver<String>,
    log: Vec<String>,
    done: bool,
    success: bool,
}

const BACKUP_DIR: &str = "backups/neo4j_snapshots";

// ──────────────────────────────────────────────────────────────────────
// Networking tab — live listening ports vs. this project's known services
// ──────────────────────────────────────────────────────────────────────
struct PortEntry {
    port: u16,
    bind_addr: String,
    pid: Option<u32>,
    process: Option<String>,
}

/// This project's own known ports plus the other Neo4j containers sharing
/// this host, purely for display context — cross-referenced against the
/// live `listening` list at draw time so a documented port that isn't
/// actually bound right now still shows up (as "down"), rather than being
/// silently omitted.
const KNOWN_PORTS: &[(u16, &str)] = &[
    (7474, "Neo4j HTTP — paper-processor-neo4j (this project)"),
    (7687, "Neo4j Bolt — paper-processor-neo4j (this project)"),
    (7475, "Neo4j HTTP — paper-pipeline-neo4j (other project)"),
    (7688, "Neo4j Bolt — paper-pipeline-neo4j (other project)"),
    (17474, "Neo4j HTTP — sessionarchive-neo4j (other project)"),
    (17687, "Neo4j Bolt — sessionarchive-neo4j (other project)"),
    (8585, "webgl dashboard (manually-started)"),
    (8686, "CosmosGL (cosmos-dashboard.service)"),
    (8787, "PaperGraph Intelligence Service (PGIS MCP)"),
    (11434, "Ollama"),
    (11435, "Ollama GPU1 split endpoint (not always running)"),
    (80, "nginx HTTP"),
    (443, "nginx HTTPS"),
    (8090, "kalshi-api"),
    (19999, "Netdata"),
    (3000, "OpenWebUI"),
];

#[derive(Default)]
struct NetworkingHealth {
    listening: Vec<PortEntry>,
    probe_error: Option<String>,
    last_checked: Option<Instant>,
}

// ──────────────────────────────────────────────────────────────────────
// Docker tab — every container on this host, live, never a fixed list
// ──────────────────────────────────────────────────────────────────────
struct ContainerInfo {
    name: String,
    image: String,
    status: String,
    ports: String,
}

#[derive(Default)]
struct DockerHealth {
    containers: Vec<ContainerInfo>,
    docker_available: bool,
    probe_error: Option<String>,
    last_checked: Option<Instant>,
}

// ──────────────────────────────────────────────────────────────────────
// Intelligence tab — PaperGraph Intelligence Service (PGIS MCP server)
// ──────────────────────────────────────────────────────────────────────
struct IntelligenceState {
    running: bool,
    health_ok: bool,
    version: String,
    listen_host: String,
    listen_port: u16,
    local_mcp: String,
    lan_mcp: String,
    token_file: String,
    tls_enabled: bool,
    neo4j_connected: bool,
    total_nodes: u64,
    total_rels: u64,
    papers_count: u64,
    concepts_count: u64,
    theorems_count: u64,
    algorithms_count: u64,
    neo4j_latest_ts: String,
    sqlite_latest_ts: String,
    ingestion_active: bool,
    queries_served: u64,
    cache_hits: u64,
    last_ms: f64,
    avg_ms: f64,
    p95_ms: f64,
    active_clients: u64,
    clients: Vec<String>,
    capabilities: Vec<String>,
    recent_requests: Vec<String>,
    query_input: String,
    editing_query: bool,
    query_result: String,
    show_hermes_config: bool,
    probe_error: Option<String>,
    last_checked: Option<Instant>,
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
// Consolidation tab — Continuous Scientific Knowledge Consolidator
// ──────────────────────────────────────────────────────────────────────
#[derive(Clone, Copy, PartialEq, Eq)]
enum ConsolidationView {
    Activity,
    UnresolvedConcepts,
    CandidateEquivalences,
    MechanismQuery,
}

struct ConsolidationState {
    available: bool,
    service_state: String,
    paused: bool,
    ingestion_active: bool,
    rate_limit_per_min: f64,
    backfill_batch_size: u64,
    papers_per_min: f64,
    llm_enabled: bool,
    llm_calls_total: u64,
    llm_calls_last_hour: u64,
    current_task: String,
    last_checkpoint_at: String,
    papers_consolidated: u64,
    papers_awaiting: u64,
    papers_failed: u64,
    canonical_concepts: u64,
    ambiguous_concepts: u64,
    candidate_duplicates: u64,
    formal_mechanisms: u64,
    scientific_primitives: u64,
    verified_equivalences: u64,
    candidate_equivalences: u64,
    provenance_verified: u64,
    provenance_unresolved: u64,
    provenance_coverage_pct: f64,
    recent_activity: Vec<String>,
    unresolved_lines: Vec<String>,
    equivalence_lines: Vec<String>,
    view: ConsolidationView,
    query_input: String,
    editing_query: bool,
    query_result: String,
    probe_error: Option<String>,
    last_checked: Option<Instant>,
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

struct App {
    tab: usize,
    cfg: Config,
    field: ConfigField,
    scan: Option<ScanResult>,
    scan_state: ListState,
    scanning: bool,
    scan_rx: Option<Receiver<ScanResult>>,
    run: Arc<Mutex<RunState>>,
    instances: Vec<PipelineInstance>,
    selected_instance: usize,
    health: Health,
    graphs: GraphsHealth,
    networking: NetworkingHealth,
    docker: DockerHealth,
    intelligence: IntelligenceState,
    consolidation: ConsolidationState,
    selected_container: usize,
    pending_confirm: Option<PendingConfirm>,
    show_restore_picker: bool,
    restore_candidates: Vec<DumpEntry>,
    backup_job: Option<BackupJob>,
    should_quit: bool,
    show_help_overlay:  bool,
    show_model_picker:  bool,
    show_code_picker:   bool,
    picker_idx:         usize,
    status_msg: String,
}

impl App {
    fn new() -> Self {
        let mut scan_state = ListState::default();
        scan_state.select(Some(0));
        Self {
            tab: 0,
            cfg: Config::default(),
            field: ConfigField::PapersDir,
            scan: None,
            scan_state,
            scanning: false,
            scan_rx: None,
            run: Arc::new(Mutex::new(RunState::default())),
            instances: Vec::new(),
            selected_instance: 0,
            health: Health::default(),
            graphs: GraphsHealth::default(),
            networking: NetworkingHealth::default(),
            docker: DockerHealth::default(),
            intelligence: IntelligenceState::default(),
            consolidation: ConsolidationState::default(),
            selected_container: 0,
            pending_confirm: None,
            show_restore_picker: false,
            restore_candidates: Vec::new(),
            backup_job: None,
            should_quit: false,
            show_help_overlay: false,
            show_model_picker: false,
            show_code_picker:  false,
            picker_idx:        0,
            status_msg: String::from("Welcome. Press ? for help, Tab to switch panels."),
        }
    }
}

// ──────────────────────────────────────────────────────────────────────
// Main
// ──────────────────────────────────────────────────────────────────────
fn main() -> Result<()> {
    enable_raw_mode()?;
    let mut stdout = io::stdout();
    execute!(stdout, EnterAlternateScreen, EnableMouseCapture)?;
    let backend = ratatui::backend::CrosstermBackend::new(stdout);
    let mut terminal = Terminal::new(backend)?;

    let mut app = App::new();
    probe_health(&mut app.health, None);
    rebuild_instances(&mut app);

    let res = run_app(&mut terminal, &mut app);

    disable_raw_mode()?;
    execute!(
        terminal.backend_mut(),
        LeaveAlternateScreen,
        DisableMouseCapture
    )?;
    terminal.show_cursor()?;

    res
}

fn run_app<B: ratatui::backend::Backend>(
    terminal: &mut Terminal<B>,
    app: &mut App,
) -> Result<()> {
    let tick = Duration::from_millis(120);
    let mut last_tick = Instant::now();
    loop {
        terminal.draw(|f| draw(f, app))?;

        let timeout = tick.saturating_sub(last_tick.elapsed());
        if event::poll(timeout)? {
            if let Event::Key(k) = event::read()? {
                if k.kind == KeyEventKind::Press {
                    handle_key(app, k)?;
                }
            }
        }
        if last_tick.elapsed() >= tick {
            on_tick(app);
            last_tick = Instant::now();
        }
        if app.should_quit {
            // Fire-and-forget graceful signal if a child is running — SIGTERM
            // (not the old unconditional SIGKILL) so the pipeline's own
            // _install_signal_handlers() gets a chance to finish the current
            // section and write metadata.json before dying. No wait here:
            // quitting the TUI still exits immediately, this is a courtesy,
            // not a blocking shutdown.
            let rs = app.run.lock().unwrap();
            if let Some(child) = rs.child.as_ref() {
                signal_pid(child.id(), libc::SIGTERM);
            }
            return Ok(());
        }
    }
}

// ──────────────────────────────────────────────────────────────────────
// Tick — drain async results
// ──────────────────────────────────────────────────────────────────────
fn on_tick(app: &mut App) {
    // Scan completion
    if let Some(rx) = app.scan_rx.as_ref() {
        match rx.try_recv() {
            Ok(sr) => {
                app.scan = Some(sr);
                app.scanning = false;
                app.scan_rx = None;
                app.status_msg = format!(
                    "Scan complete: {} papers",
                    app.scan.as_ref().unwrap().entries.len()
                );
            }
            Err(TryRecvError::Empty) => {}
            Err(TryRecvError::Disconnected) => {
                app.scanning = false;
                app.scan_rx = None;
            }
        }
    }

    // Child log pump + exit polling
    let mut rs = app.run.lock().unwrap();
    // Drain the channel without holding an immutable borrow on rs.
    let mut drained: Vec<String> = Vec::new();
    if let Some(rx) = rs.rx.take() {
        for _ in 0..256 {
            match rx.try_recv() {
                Ok(line) => drained.push(line),
                Err(_) => break,
            }
        }
        rs.rx = Some(rx);
    }
    for line in drained {
        update_progress_from_line(&mut rs, &line);
        rs.log.push(line);
    }
    if let Some(child) = rs.child.as_mut() {
        match child.try_wait() {
            Ok(Some(status)) => {
                rs.finished = true;
                rs.exit_code = status.code();
                rs.child = None;
            }
            Ok(None) => {}
            Err(_) => {}
        }
    }
    drop(rs); // must release before refresh_instances_on_tick, which may re-lock via launch_processor
    refresh_instances_on_tick(app);

    poll_backup_job(app);
}

fn update_progress_from_line(rs: &mut RunState, line: &str) {
    let t = line.trim_start();
    if t.starts_with("📄  ") {
        rs.current_paper = t.trim_start_matches("📄  ").to_string();
        rs.current_section.clear();
    } else if t.starts_with("📝") {
        rs.current_section = "summary".into();
    } else if t.starts_with("🔣") {
        rs.current_section = "logic".into();
    } else if t.starts_with("💻") {
        rs.current_section = "cpp".into();
    } else if t.starts_with("📊") {
        rs.current_section = "diagrams".into();
    } else if t.starts_with("💡") {
        rs.current_section = "extras".into();
    } else if t.starts_with("✅  Output →") {
        rs.papers_done += 1;
        rs.current_section = "done".into();
    }
}

// ──────────────────────────────────────────────────────────────────────
// Key handling
// ──────────────────────────────────────────────────────────────────────
fn handle_key(app: &mut App, k: KeyEvent) -> Result<()> {
    if let Some(confirm) = app.pending_confirm.take() {
        match k.code {
            KeyCode::Char('y') | KeyCode::Char('Y') => match confirm {
                PendingConfirm::Backup {
                    container,
                    data_path,
                } => start_backup_job(app, container, data_path),
                PendingConfirm::Restore {
                    container,
                    data_path,
                    dump_path,
                } => start_restore_job(app, container, data_path, dump_path),
            },
            _ => {
                app.status_msg = "Cancelled.".into();
            }
        }
        return Ok(());
    }

    if app.show_restore_picker {
        handle_restore_picker_key(app, k);
        return Ok(());
    }

    if app.show_help_overlay {
        app.show_help_overlay = false;
        return Ok(());
    }

    if app.show_model_picker || app.show_code_picker {
        handle_picker_key(app, k);
        return Ok(());
    }

    if app.tab == 7 && app.intelligence.editing_query {
        handle_intelligence_query_input(app, k);
        return Ok(());
    }

    if app.tab == 8 && app.consolidation.editing_query {
        handle_consolidation_query_input(app, k);
        return Ok(());
    }

    // Global
    match (k.code, k.modifiers) {
        (KeyCode::Char('q'), _) | (KeyCode::Char('c'), KeyModifiers::CONTROL) => {
            app.should_quit = true;
            return Ok(());
        }
        (KeyCode::Char('?'), _) => {
            app.show_help_overlay = true;
            return Ok(());
        }
        (KeyCode::Tab, _) => {
            app.tab = (app.tab + 1) % TAB_TITLES.len();
            probe_tab_on_first_visit(app);
            return Ok(());
        }
        (KeyCode::BackTab, _) => {
            app.tab = (app.tab + TAB_TITLES.len() - 1) % TAB_TITLES.len();
            probe_tab_on_first_visit(app);
            return Ok(());
        }
        (KeyCode::F(5), _) => {
            refresh_current_tab(app);
            return Ok(());
        }
        _ => {}
    }

    match app.tab {
        1 => handle_scan_key(app, k),
        2 => handle_config_key(app, k),
        3 => handle_run_key(app, k),
        4 => handle_graphs_key(app, k),
        7 => handle_intelligence_key(app, k),
        8 => handle_consolidation_key(app, k),
        _ => {}
    }
    Ok(())
}

/// Lazily probes a newly-entered tab's own data source exactly once, so
/// switching through Overview/Scan/Config/Run never pays for Graphs'
/// (Neo4j/disk/docker) probing cost, and vice versa. Subsequent visits are
/// a no-op here — F5 (`refresh_current_tab`) is the explicit re-probe.
fn probe_tab_on_first_visit(app: &mut App) {
    match app.tab {
        4 if app.graphs.last_checked.is_none() => {
            probe_graphs(&mut app.graphs);
            clamp_selected_container(app);
        }
        5 if app.networking.last_checked.is_none() => probe_networking(&mut app.networking),
        6 if app.docker.last_checked.is_none() => probe_docker(&mut app.docker),
        7 if app.intelligence.last_checked.is_none() => probe_intelligence(&mut app.intelligence),
        8 if app.consolidation.last_checked.is_none() => probe_consolidation(&mut app.consolidation),
        _ => {}
    }
}

fn clamp_selected_container(app: &mut App) {
    if app.selected_container >= app.graphs.containers.len() {
        app.selected_container = app.graphs.containers.len().saturating_sub(1);
    }
}

/// F5 is tab-aware: it only re-probes whatever the current tab actually
/// displays, rather than always re-running every health check regardless
/// of what's on screen.
fn refresh_current_tab(app: &mut App) {
    match app.tab {
        4 => {
            probe_graphs(&mut app.graphs);
            clamp_selected_container(app);
            app.status_msg = "Graphs re-probed.".into();
        }
        5 => {
            probe_networking(&mut app.networking);
            app.status_msg = "Networking re-probed.".into();
        }
        6 => {
            probe_docker(&mut app.docker);
            app.status_msg = "Docker re-probed.".into();
        }
        7 => {
            probe_intelligence(&mut app.intelligence);
            app.status_msg = "Intelligence (PGIS) re-probed.".into();
        }
        8 => {
            probe_consolidation(&mut app.consolidation);
            app.status_msg = "Consolidation status re-probed.".into();
        }
        _ => {
            let own_child_pid = app.run.lock().unwrap().child.as_ref().map(|c| c.id());
            probe_health(&mut app.health, own_child_pid);
            rebuild_instances(app);
            app.status_msg = "Health re-probed.".into();
        }
    }
}

fn handle_scan_key(app: &mut App, k: KeyEvent) {
    match k.code {
        KeyCode::Char('s') => start_scan(app),
        KeyCode::Down | KeyCode::Char('j') => {
            if let Some(sr) = &app.scan {
                let i = app.scan_state.selected().unwrap_or(0);
                let ni = (i + 1).min(sr.entries.len().saturating_sub(1));
                app.scan_state.select(Some(ni));
            }
        }
        KeyCode::Up | KeyCode::Char('k') => {
            let i = app.scan_state.selected().unwrap_or(0);
            app.scan_state.select(Some(i.saturating_sub(1)));
        }
        KeyCode::PageDown => {
            if let Some(sr) = &app.scan {
                let i = app.scan_state.selected().unwrap_or(0);
                let ni = (i + 20).min(sr.entries.len().saturating_sub(1));
                app.scan_state.select(Some(ni));
            }
        }
        KeyCode::PageUp => {
            let i = app.scan_state.selected().unwrap_or(0);
            app.scan_state.select(Some(i.saturating_sub(20)));
        }
        KeyCode::Enter => {
            if let Some(sr) = &app.scan {
                if let Some(i) = app.scan_state.selected() {
                    if let Some(e) = sr.entries.get(i) {
                        app.cfg.single_paper = e.rel_path.clone();
                        app.tab = 2;
                        app.field = ConfigField::Paper;
                        app.status_msg =
                            format!("Selected '{}' → jump to Config, then Run.", e.rel_path);
                    }
                }
            }
        }
        _ => {}
    }
}

fn handle_config_key(app: &mut App, k: KeyEvent) {
    // On a free-text field, 'j'/'k' must reach push_field_char like any other
    // letter — a vim-style nav shortcut here would otherwise silently steal
    // those two letters (and derail every keystroke after them onto a
    // different field) out of any typed path/model name that happens to
    // contain one, which is common (e.g. "smoke" contains 'k').
    let on_text_field = matches!(
        app.field,
        ConfigField::PapersDir | ConfigField::Model | ConfigField::CodeModel | ConfigField::Paper
    );
    match k.code {
        KeyCode::Down => app.field = app.field.next(),
        KeyCode::Char('j') if !on_text_field => app.field = app.field.next(),
        KeyCode::Up => {
            // previous: cycle forward (n_fields - 1) times
            let mut f = app.field;
            for _ in 0..6 {
                f = f.next();
            }
            app.field = f;
        }
        KeyCode::Char('k') if !on_text_field => {
            let mut f = app.field;
            for _ in 0..6 {
                f = f.next();
            }
            app.field = f;
        }
        KeyCode::Left | KeyCode::Right => cycle_field_value(app, k.code == KeyCode::Right),
        KeyCode::Backspace => pop_field_char(app),
        KeyCode::Char('i') => {
            if app.field == ConfigField::Model {
                app.show_model_picker = true;
                app.picker_idx = 0;
                app.status_msg = "Model picker — ↑/↓ navigate · Enter select · Esc cancel".into();
            } else if app.field == ConfigField::CodeModel {
                app.show_code_picker = true;
                app.picker_idx = 0;
                app.status_msg = "Code model picker — ↑/↓ navigate · Enter select · Esc cancel".into();
            } else {
                push_field_char(app, 'i');
            }
        }
        KeyCode::Char(c) => {
            push_field_char(app, c);
        }
        KeyCode::Enter => {
            app.tab = 3;
            app.status_msg = "Switched to Run tab. Press L to launch.".into();
        }
        _ => {}
    }
}

fn handle_picker_key(app: &mut App, k: KeyEvent) {
    let list: &[ModelEntry] = if app.show_model_picker {
        KNOWN_GOOD_MODELS
    } else {
        KNOWN_GOOD_CODE_MODELS
    };
    match k.code {
        KeyCode::Up | KeyCode::Char('k') => {
            app.picker_idx = app.picker_idx.saturating_sub(1);
        }
        KeyCode::Down | KeyCode::Char('j') => {
            app.picker_idx = (app.picker_idx + 1).min(list.len().saturating_sub(1));
        }
        KeyCode::Enter => {
            let chosen = list[app.picker_idx].name.to_string();
            if app.show_model_picker {
                app.cfg.model_override = chosen;
                app.status_msg = format!("Main model set to {}", app.cfg.model_override);
            } else {
                app.cfg.code_model_override = chosen;
                app.status_msg = format!("Code model set to {}", app.cfg.code_model_override);
            }
            app.show_model_picker = false;
            app.show_code_picker  = false;
        }
        KeyCode::Esc | KeyCode::Char('q') => {
            app.show_model_picker = false;
            app.show_code_picker  = false;
            app.status_msg = "Picker dismissed.".into();
        }
        _ => {}
    }
}

fn cycle_field_value(app: &mut App, forward: bool) {
    match app.field {
        ConfigField::Backend => {
            app.cfg.backend = match app.cfg.backend {
                Backend::Ollama => Backend::Openclaw,
                Backend::Openclaw => Backend::Ollama,
            };
            let _ = forward;
        }
        ConfigField::Reprocess => {
            let opts = ["", "summary", "logic", "cpp", "diagrams", "extras", "all"];
            let cur = opts
                .iter()
                .position(|s| *s == app.cfg.reprocess)
                .unwrap_or(0);
            let ni = if forward {
                (cur + 1) % opts.len()
            } else {
                (cur + opts.len() - 1) % opts.len()
            };
            app.cfg.reprocess = opts[ni].to_string();
        }
        ConfigField::Workers => {
            if forward {
                app.cfg.workers = (app.cfg.workers + 1).min(8);
            } else {
                app.cfg.workers = app.cfg.workers.saturating_sub(1).max(1);
            }
        }
        _ => {}
    }
}

fn push_field_char(app: &mut App, c: char) {
    let target: Option<&mut String> = match app.field {
        ConfigField::PapersDir  => Some(&mut app.cfg.papers_dir),
        ConfigField::Model      => Some(&mut app.cfg.model_override),
        ConfigField::CodeModel  => Some(&mut app.cfg.code_model_override),
        ConfigField::Paper      => Some(&mut app.cfg.single_paper),
        _ => None,
    };
    if let Some(s) = target {
        s.push(c);
    }
}

fn pop_field_char(app: &mut App) {
    let target: Option<&mut String> = match app.field {
        ConfigField::PapersDir  => Some(&mut app.cfg.papers_dir),
        ConfigField::Model      => Some(&mut app.cfg.model_override),
        ConfigField::CodeModel  => Some(&mut app.cfg.code_model_override),
        ConfigField::Paper      => Some(&mut app.cfg.single_paper),
        _ => None,
    };
    if let Some(s) = target {
        s.pop();
    }
}

fn handle_run_key(app: &mut App, k: KeyEvent) {
    match k.code {
        KeyCode::Char('l') | KeyCode::Char('L') => launch_processor(app),
        KeyCode::Char('c') => clear_log(app),
        KeyCode::Left => {
            if !app.instances.is_empty() {
                app.selected_instance = app.selected_instance.saturating_sub(1);
            }
        }
        KeyCode::Right => {
            if !app.instances.is_empty() {
                app.selected_instance =
                    (app.selected_instance + 1).min(app.instances.len() - 1);
            }
        }
        KeyCode::Char('s') | KeyCode::Char('S') => {
            if !app.instances.is_empty() {
                stop_instance(app, app.selected_instance);
            } else {
                app.status_msg = "No instance selected.".into();
            }
        }
        KeyCode::Char('x') | KeyCode::Char('X') => {
            if !app.instances.is_empty() {
                force_kill_instance(app, app.selected_instance);
            } else {
                app.status_msg = "No instance selected.".into();
            }
        }
        KeyCode::Char('p') | KeyCode::Char('P') => {
            if !app.instances.is_empty() {
                pause_instance(app, app.selected_instance);
            }
        }
        KeyCode::Char('r') | KeyCode::Char('R') => {
            if !app.instances.is_empty() {
                resume_instance(app, app.selected_instance);
            }
        }
        KeyCode::Enter => {
            if !app.instances.is_empty() {
                restart_instance(app, app.selected_instance);
            }
        }
        KeyCode::Char('d') | KeyCode::Char('D') => {
            app.tab = 2;
            app.field = ConfigField::PapersDir;
            app.status_msg = "Editing target directory (papers_dir) — type to edit.".into();
        }
        KeyCode::Up | KeyCode::Char('k') => {
            let mut rs = app.run.lock().unwrap();
            rs.scroll = rs.scroll.saturating_sub(1);
            rs.autoscroll = false;
        }
        KeyCode::Down | KeyCode::Char('j') => {
            let mut rs = app.run.lock().unwrap();
            rs.scroll = rs.scroll.saturating_add(1);
            rs.autoscroll = false;
        }
        KeyCode::PageUp => {
            let mut rs = app.run.lock().unwrap();
            rs.scroll = rs.scroll.saturating_sub(20);
            rs.autoscroll = false;
        }
        KeyCode::PageDown => {
            let mut rs = app.run.lock().unwrap();
            rs.scroll = rs.scroll.saturating_add(20);
            rs.autoscroll = false;
        }
        KeyCode::End => {
            let mut rs = app.run.lock().unwrap();
            rs.autoscroll = true;
        }
        _ => {}
    }
}

fn handle_graphs_key(app: &mut App, k: KeyEvent) {
    match k.code {
        KeyCode::Left => {
            if !app.graphs.containers.is_empty() {
                app.selected_container = app.selected_container.saturating_sub(1);
            }
        }
        KeyCode::Right => {
            if !app.graphs.containers.is_empty() {
                app.selected_container =
                    (app.selected_container + 1).min(app.graphs.containers.len() - 1);
            }
        }
        KeyCode::Char('b') | KeyCode::Char('B') => {
            let Some(c) = app.graphs.containers.get(app.selected_container) else {
                app.status_msg = "No container selected.".into();
                return;
            };
            if matches!(&app.backup_job, Some(j) if !j.done) {
                app.status_msg = "A backup/restore job is already running.".into();
                return;
            }
            let Some(data_path) = c.data_path.clone() else {
                app.status_msg =
                    format!("Can't determine data path for {} — try F5 first.", c.name);
                return;
            };
            app.pending_confirm = Some(PendingConfirm::Backup {
                container: c.name.clone(),
                data_path,
            });
        }
        KeyCode::Char('r') | KeyCode::Char('R') => {
            let Some(c) = app.graphs.containers.get(app.selected_container) else {
                app.status_msg = "No container selected.".into();
                return;
            };
            if matches!(&app.backup_job, Some(j) if !j.done) {
                app.status_msg = "A backup/restore job is already running.".into();
                return;
            }
            if c.data_path.is_none() {
                app.status_msg =
                    format!("Can't determine data path for {} — try F5 first.", c.name);
                return;
            }
            let candidates = list_snapshots(&c.name);
            if candidates.is_empty() {
                app.status_msg = format!("No snapshots found for {}.", c.name);
                return;
            }
            app.restore_candidates = candidates;
            app.picker_idx = 0;
            app.show_restore_picker = true;
        }
        KeyCode::Esc => {
            if matches!(&app.backup_job, Some(j) if j.done) {
                app.backup_job = None;
            }
        }
        _ => {}
    }
}

fn handle_restore_picker_key(app: &mut App, k: KeyEvent) {
    match k.code {
        KeyCode::Up | KeyCode::Char('k') => {
            app.picker_idx = app.picker_idx.saturating_sub(1);
        }
        KeyCode::Down | KeyCode::Char('j') => {
            app.picker_idx = (app.picker_idx + 1).min(app.restore_candidates.len().saturating_sub(1));
        }
        KeyCode::Enter => {
            if let Some(entry) = app.restore_candidates.get(app.picker_idx) {
                let selected = app.graphs.containers.get(app.selected_container);
                let container = selected.map(|c| c.name.clone()).unwrap_or_default();
                let data_path = selected.and_then(|c| c.data_path.clone());
                if let Some(data_path) = data_path {
                    app.pending_confirm = Some(PendingConfirm::Restore {
                        container,
                        data_path,
                        dump_path: entry.path.clone(),
                    });
                } else {
                    app.status_msg = format!("Can't determine data path for {}.", container);
                }
            }
            app.show_restore_picker = false;
        }
        KeyCode::Esc | KeyCode::Char('q') => {
            app.show_restore_picker = false;
            app.status_msg = "Restore cancelled.".into();
        }
        _ => {}
    }
}

// ──────────────────────────────────────────────────────────────────────
// Actions — scan, launch, health
// ──────────────────────────────────────────────────────────────────────
fn start_scan(app: &mut App) {
    if app.scanning {
        app.status_msg = "Scan already in progress…".into();
        return;
    }
    let dir = PathBuf::from(&app.cfg.papers_dir);
    if !dir.exists() {
        app.status_msg = format!("Directory not found: {}", dir.display());
        return;
    }
    let (tx, rx) = mpsc::channel();
    app.scan_rx = Some(rx);
    app.scanning = true;
    app.status_msg = "Scanning PDFs recursively…".into();
    thread::spawn(move || {
        let result = scan_papers(&dir);
        let _ = tx.send(result);
    });
}

fn scan_papers(dir: &Path) -> ScanResult {
    let conn = open_db();
    let mut entries = Vec::new();
    let (mut complete, mut partial, mut pending) = (0usize, 0usize, 0usize);

    for ent in WalkDir::new(dir).into_iter().filter_map(|e| e.ok()) {
        let p = ent.path();
        if !ent.file_type().is_file() {
            continue;
        }
        if p.extension().and_then(|e| e.to_str()).map(|s| s.to_lowercase()) != Some("pdf".into()) {
            continue;
        }

        let rel = p.strip_prefix(dir).unwrap_or(p).to_string_lossy().to_string();
        let (status, model) = classify(conn.as_ref(), p);
        match status {
            Status::Complete => complete += 1,
            Status::Partial => partial += 1,
            Status::NotStarted => pending += 1,
        }
        entries.push(PaperEntry {
            rel_path: rel,
            status,
            model,
        });
    }
    entries.sort_by(|a, b| a.rel_path.cmp(&b.rel_path));
    ScanResult {
        entries,
        complete,
        partial,
        pending,
    }
}

/// Resolves the shared SQLite database path — mirrors paper_store.py's
/// resolve_db_path(): PAPER_PROCESSOR_DB env var, else the fixed default.
fn resolve_db_path() -> PathBuf {
    if let Ok(p) = std::env::var("PAPER_PROCESSOR_DB") {
        if !p.trim().is_empty() {
            return PathBuf::from(p);
        }
    }
    PathBuf::from("/mnt/nvme_staging/paper_processor_data/papers.db")
}

/// Opens the shared DB for read-only status queries. Returns None (rather
/// than erroring) if the DB doesn't exist yet or the papers table isn't
/// there — every paper then classifies as NotStarted, matching the old
/// behaviour when _processed/ hadn't been created yet.
fn open_db() -> Option<Connection> {
    let conn = Connection::open(resolve_db_path()).ok()?;
    let has_papers_table: i64 = conn
        .query_row(
            "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='papers'",
            [],
            |row| row.get(0),
        )
        .ok()?;
    if has_papers_table == 1 {
        Some(conn)
    } else {
        None
    }
}

fn classify(conn: Option<&Connection>, pdf_path: &Path) -> (Status, Option<String>) {
    let conn = match conn {
        Some(c) => c,
        None => return (Status::NotStarted, None),
    };
    let pdf_path_str = pdf_path.to_string_lossy().to_string();
    let row = conn
        .query_row(
            "SELECT model_used, sections_completed FROM papers \
             WHERE pdf_path = ?1 ORDER BY updated_at DESC LIMIT 1",
            [&pdf_path_str],
            |row| {
                let model_used: Option<String> = row.get(0)?;
                let sections_completed: Option<String> = row.get(1)?;
                Ok((model_used, sections_completed))
            },
        )
        .optional();

    match row {
        Ok(Some((model_used, sections_completed_json))) => {
            let completed: Vec<String> = sections_completed_json
                .as_deref()
                .and_then(|s| serde_json::from_str(s).ok())
                .unwrap_or_default();
            let all = ["summary", "logic", "cpp", "diagrams", "extras"];
            let done = all.iter().all(|s| completed.iter().any(|c| c == s));
            if done {
                (Status::Complete, model_used)
            } else {
                (Status::Partial, model_used)
            }
        }
        Ok(None) => (Status::NotStarted, None),
        Err(_) => (Status::NotStarted, None),
    }
}

fn launch_processor(app: &mut App) {
    let mut rs = app.run.lock().unwrap();
    if rs.child.is_some() {
        app.status_msg = "Already running. Press X to kill.".into();
        return;
    }
    rs.log.clear();
    rs.scroll = 0;
    rs.autoscroll = true;
    rs.started = Some(Instant::now());
    rs.finished = false;
    rs.exit_code = None;
    rs.current_paper.clear();
    rs.current_section.clear();
    rs.papers_done = 0;

    let script = find_processor_script();
    let python = if Path::new(VENV_PYTHON).exists() {
        VENV_PYTHON.to_string()
    } else {
        "python3".into()
    };

    let mut cmd = Command::new(&python);
    cmd.arg(&script).arg(&app.cfg.papers_dir);
    cmd.arg("--backend").arg(app.cfg.backend.as_str());
    if !app.cfg.model_override.trim().is_empty() {
        cmd.arg("--model").arg(app.cfg.model_override.trim());
    }
    if !app.cfg.code_model_override.trim().is_empty() {
        cmd.arg("--code-model").arg(app.cfg.code_model_override.trim());
    }
    if !app.cfg.single_paper.trim().is_empty() {
        cmd.arg("--paper").arg(app.cfg.single_paper.trim());
    }
    if !app.cfg.reprocess.trim().is_empty() {
        cmd.arg("--reprocess").arg(app.cfg.reprocess.trim());
    }
    if app.cfg.workers > 1 {
        cmd.arg("--workers").arg(app.cfg.workers.to_string());
    }
    cmd.env("PYTHONUNBUFFERED", "1");
    cmd.stdout(Stdio::piped()).stderr(Stdio::piped());

    let cmdline = format!("{:?}", cmd);
    rs.log.push(format!("$ {}", cmdline));

    match cmd.spawn() {
        Ok(mut child) => {
            let (tx, rx) = mpsc::channel::<String>();
            if let Some(out) = child.stdout.take() {
                let tx2 = tx.clone();
                thread::spawn(move || pump_lines(out, tx2));
            }
            if let Some(err) = child.stderr.take() {
                let tx2 = tx.clone();
                thread::spawn(move || pump_lines(err, tx2));
            }
            rs.child = Some(child);
            rs.rx = Some(rx);
            drop(rs);
            rebuild_instances(app);
            app.status_msg = "Launched paper_processor.py. Streaming log…".into();
        }
        Err(e) => {
            rs.log.push(format!("ERROR spawning: {}", e));
            app.status_msg = format!("Spawn failed: {}", e);
        }
    }
}

fn pump_lines<R: std::io::Read + Send + 'static>(r: R, tx: Sender<String>) {
    let br = BufReader::new(r);
    for line in br.lines().map_while(Result::ok) {
        if tx.send(line).is_err() {
            break;
        }
    }
}

fn clear_log(app: &mut App) {
    let mut rs = app.run.lock().unwrap();
    rs.log.clear();
    rs.scroll = 0;
}

fn find_processor_script() -> PathBuf {
    // Prefer script alongside this binary's project directory.
    let candidates = [
        PathBuf::from(PROCESSOR_PY),
        PathBuf::from("../").join(PROCESSOR_PY),
        PathBuf::from("/home/jeb/programs/python_programs/paper_processor").join(PROCESSOR_PY),
    ];
    for c in candidates.iter() {
        if c.exists() {
            return c.clone();
        }
    }
    PathBuf::from(PROCESSOR_PY)
}

fn probe_health(h: &mut Health, own_child_pid: Option<u32>) {
    h.last_checked = Some(Instant::now());
    // Ollama
    h.ollama_ok = false;
    h.ollama_models = 0;
    if let Ok(resp) = ureq::get(&format!("{}/api/tags", OLLAMA_URL))
        .timeout(Duration::from_secs(3))
        .call()
    {
        if let Ok(v) = resp.into_json::<serde_json::Value>() {
            if let Some(arr) = v.get("models").and_then(|m| m.as_array()) {
                h.ollama_models = arr.len();
                h.ollama_ok = true;
            }
        }
    }
    // Graphviz dot
    h.graphviz_ok = Command::new("dot")
        .arg("-V")
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map(|s| s.success())
        .unwrap_or(false);
    // GPU
    if let Ok(out) = Command::new("nvidia-smi")
        .args([
            "--query-gpu=name,memory.free,memory.total",
            "--format=csv,noheader,nounits",
        ])
        .output()
    {
        let s = String::from_utf8_lossy(&out.stdout);
        h.gpu_info = s
            .lines()
            .enumerate()
            .map(|(i, l)| {
                let parts: Vec<_> = l.split(',').map(|x| x.trim()).collect();
                if parts.len() >= 3 {
                    format!(
                        "GPU{}: {:<24}  free {:>6} MiB / {:>6} MiB",
                        i, parts[0], parts[1], parts[2]
                    )
                } else {
                    l.to_string()
                }
            })
            .collect::<Vec<_>>()
            .join("\n");
    } else {
        h.gpu_info = "nvidia-smi not available".into();
    }
    // Python + script + deps
    let script_found = find_processor_script().exists();
    let py = if Path::new(VENV_PYTHON).exists() {
        VENV_PYTHON
    } else {
        "python3"
    };
    let deps_ok = Command::new(py)
        .args(["-c", "import fitz, requests"])
        .status()
        .map(|s| s.success())
        .unwrap_or(false);
    h.python_ok = script_found && deps_ok;
    h.external_pipeline = detect_external_pipeline_processes(own_child_pid);
}

/// Scans system-wide (not just this TUI's own tracked child) for any
/// process whose full command line matches a known pipeline entry point.
/// Uses `pgrep -f`, which is the simplest portable way to do this without
/// hand-rolling a /proc walk — every target is a Linux-only dev tool
/// already, so the dependency is harmless.
fn detect_external_pipeline_processes(own_child_pid: Option<u32>) -> Vec<(u32, String)> {
    let mut found: Vec<(u32, String)> = Vec::new();
    for name in PIPELINE_SCRIPT_NAMES {
        let Ok(out) = Command::new("pgrep").args(["-f", name]).output() else {
            continue;
        };
        for line in String::from_utf8_lossy(&out.stdout).lines() {
            let Ok(pid) = line.trim().parse::<u32>() else {
                continue;
            };
            if Some(pid) == own_child_pid {
                continue;
            }
            if !found.iter().any(|(p, _)| *p == pid) {
                found.push((pid, (*name).to_string()));
            }
        }
    }
    found.sort_by_key(|(pid, _)| *pid);
    found
}

// ──────────────────────────────────────────────────────────────────────
// Multi-instance process control (Run tab)
// ──────────────────────────────────────────────────────────────────────

/// Reads `/proc/<pid>/status`'s `State:` line directly — zero subprocess
/// cost, unlike every other probe in this file. `T`/`t` is the kernel's
/// stopped state (what SIGSTOP produces); a read failure (ENOENT) means
/// the pid no longer exists.
fn proc_state(pid: u32) -> InstanceState {
    match std::fs::read_to_string(format!("/proc/{}/status", pid)) {
        Ok(s) => {
            let line = s.lines().find(|l| l.starts_with("State:")).unwrap_or("");
            match line.split_whitespace().nth(1) {
                Some("T") | Some("t") => InstanceState::Paused,
                Some(_) => InstanceState::Alive,
                None => InstanceState::Gone,
            }
        }
        Err(_) => InstanceState::Gone,
    }
}

/// Sends a raw signal to `pid`. Returns true if the kernel accepted it
/// (`kill(2)` returned 0) — false covers both "no such process" (already
/// exited) and "permission denied", which is fine to treat the same way
/// here since every target pid either came from this TUI's own `Child` or
/// from `pgrep`-confirmed external discovery, both already owned by this
/// user.
fn signal_pid(pid: u32, sig: i32) -> bool {
    unsafe { libc::kill(pid as libc::pid_t, sig) == 0 }
}

/// Merges the TUI's own spawned child (if any, as instance 0) with every
/// externally-detected pipeline pid from `health.external_pipeline` into
/// one selectable list, preserving in-flight stop/restart bookkeeping for
/// pids that survive the rebuild (matched by pid) rather than resetting
/// it. Called after a successful launch and after `probe_health` — pid
/// *discovery* stays tied to those two points (F5 / launch), while
/// *liveness* is refreshed every tick by `refresh_instances_on_tick`.
fn rebuild_instances(app: &mut App) {
    let own = {
        let rs = app.run.lock().unwrap();
        rs.child.as_ref().map(|c| c.id())
    };

    let mut next: Vec<PipelineInstance> = Vec::new();
    if let Some(pid) = own {
        next.push(PipelineInstance {
            pid,
            script: find_processor_script()
                .file_name()
                .map(|n| n.to_string_lossy().to_string())
                .unwrap_or_else(|| "paper_processor.py".into()),
            is_own_child: true,
            state: proc_state(pid),
            pending_stop: None,
            stop_escalated: false,
            restart_after_stop: false,
        });
    }
    for (pid, script) in &app.health.external_pipeline {
        next.push(PipelineInstance {
            pid: *pid,
            script: script.clone(),
            is_own_child: false,
            state: proc_state(*pid),
            pending_stop: None,
            stop_escalated: false,
            restart_after_stop: false,
        });
    }

    // Preserve in-flight bookkeeping across the rebuild by matching pid.
    for inst in next.iter_mut() {
        if let Some(prev) = app.instances.iter().find(|p| p.pid == inst.pid) {
            inst.pending_stop = prev.pending_stop;
            inst.stop_escalated = prev.stop_escalated;
            inst.restart_after_stop = prev.restart_after_stop;
        }
    }

    app.instances = next;
    if app.instances.is_empty() {
        app.selected_instance = 0;
    } else if app.selected_instance >= app.instances.len() {
        app.selected_instance = app.instances.len() - 1;
    }
}

fn stop_instance(app: &mut App, idx: usize) {
    let Some(inst) = app.instances.get_mut(idx) else {
        return;
    };
    match inst.pending_stop {
        None => {
            signal_pid(inst.pid, libc::SIGTERM);
            inst.pending_stop = Some(Instant::now());
            app.status_msg = format!(
                "SIGTERM sent to PID {} — waiting for graceful shutdown…",
                inst.pid
            );
        }
        Some(_) => {
            // Second explicit press while still pending ⇒ escalate now.
            signal_pid(inst.pid, libc::SIGKILL);
            inst.stop_escalated = true;
            app.status_msg = format!("PID {} unresponsive — sent SIGKILL.", inst.pid);
        }
    }
}

fn force_kill_instance(app: &mut App, idx: usize) {
    let Some(inst) = app.instances.get(idx) else {
        return;
    };
    let pid = inst.pid;
    signal_pid(pid, libc::SIGKILL);
    app.status_msg = format!("Force-killed PID {}.", pid);
}

fn pause_instance(app: &mut App, idx: usize) {
    let Some(inst) = app.instances.get(idx) else {
        return;
    };
    let pid = inst.pid;
    signal_pid(pid, libc::SIGSTOP);
    app.status_msg = format!(
        "PID {} paused (SIGSTOP). Note: pausing mid-LLM-call may trip an Ollama read timeout if left paused too long.",
        pid
    );
}

fn resume_instance(app: &mut App, idx: usize) {
    let Some(inst) = app.instances.get(idx) else {
        return;
    };
    let pid = inst.pid;
    signal_pid(pid, libc::SIGCONT);
    app.status_msg = format!("PID {} resumed (SIGCONT).", pid);
}

fn restart_instance(app: &mut App, idx: usize) {
    let Some(inst) = app.instances.get_mut(idx) else {
        return;
    };
    inst.restart_after_stop = true;
    app.status_msg = format!(
        "Stopping PID {} for restart — will relaunch with current Config once it exits…",
        inst.pid
    );
    stop_instance(app, idx);
}

/// Tick-driven (120ms cadence, called from `on_tick`): pure `/proc` reads
/// plus occasional signal sends — no subprocess spawns, so this is cheap
/// enough to run every tick (unlike `pgrep`-based discovery, which stays
/// F5-only). Escalates a pending graceful stop to SIGKILL once STOP_GRACE
/// elapses, and relaunches via the existing `launch_processor()` (reading
/// live `app.cfg`, not an argv replay) once a restart-flagged instance is
/// confirmed gone.
fn refresh_instances_on_tick(app: &mut App) {
    let mut to_relaunch = false;
    for inst in app.instances.iter_mut() {
        inst.state = proc_state(inst.pid);
        if let Some(since) = inst.pending_stop {
            if inst.state != InstanceState::Gone
                && !inst.stop_escalated
                && since.elapsed() > STOP_GRACE
            {
                signal_pid(inst.pid, libc::SIGKILL);
                inst.stop_escalated = true;
            }
        }
        if inst.restart_after_stop && inst.state == InstanceState::Gone {
            inst.restart_after_stop = false;
            to_relaunch = true;
        }
    }
    app.instances
        .retain(|i| i.state != InstanceState::Gone || i.restart_after_stop);
    if app.selected_instance >= app.instances.len() {
        app.selected_instance = app.instances.len().saturating_sub(1);
    }
    if to_relaunch {
        launch_processor(app);
    }
}

// ──────────────────────────────────────────────────────────────────────
// Graphs tab probing
// ──────────────────────────────────────────────────────────────────────

/// Runs a command with a hard wall-clock timeout, so a hung subprocess
/// (unreachable docker daemon, a `sudo` silently waiting on a password
/// prompt the raw-mode terminal can't show, ...) can never freeze the UI
/// thread indefinitely. Only used for the handful of probes identified as
/// slower/riskier than the long-proven nvidia-smi/dot/pgrep calls above,
/// which stay as plain `.output()` calls.
fn run_with_timeout(mut cmd: Command, timeout: Duration) -> Option<std::process::Output> {
    let (tx, rx) = mpsc::channel();
    thread::spawn(move || {
        let _ = tx.send(cmd.output());
    });
    rx.recv_timeout(timeout).ok().and_then(|r| r.ok())
}

/// One row per container: (id, image, name, status, ports) — the raw
/// `docker ps -a` columns, undecoded.
type DockerPsRow = (String, String, String, String, String);

/// Shared by Graphs' Neo4j discovery and the Docker tab's full listing, so
/// `docker ps` is only ever parsed in one place.
fn docker_ps_all() -> Result<Vec<DockerPsRow>, String> {
    let mut cmd = Command::new("docker");
    cmd.args([
        "ps",
        "-a",
        "--format",
        "{{.ID}}|{{.Image}}|{{.Names}}|{{.Status}}|{{.Ports}}",
    ]);
    let out = run_with_timeout(cmd, Duration::from_secs(3))
        .ok_or_else(|| "docker ps timed out or docker not available".to_string())?;
    if !out.status.success() {
        return Err(String::from_utf8_lossy(&out.stderr).trim().to_string());
    }
    Ok(String::from_utf8_lossy(&out.stdout)
        .lines()
        .filter_map(|line| {
            let parts: Vec<&str> = line.splitn(5, '|').collect();
            if parts.len() == 5 {
                Some((
                    parts[0].to_string(),
                    parts[1].to_string(),
                    parts[2].to_string(),
                    parts[3].to_string(),
                    parts[4].to_string(),
                ))
            } else {
                None
            }
        })
        .collect())
}

/// Parses a `docker ps` Ports column like
/// `127.0.0.1:7474->7474/tcp, 127.0.0.1:7687->7687/tcp` into
/// (host-side HTTP port, host-side Bolt port) by matching on Neo4j's
/// well-known container-side ports.
fn parse_neo4j_ports(ports_col: &str) -> (Option<u16>, Option<u16>) {
    let mut http = None;
    let mut bolt = None;
    for mapping in ports_col.split(',').map(str::trim) {
        let Some((host_side, container_side)) = mapping.split_once("->") else {
            continue;
        };
        let Some(host_port_str) = host_side.rsplit(':').next() else {
            continue;
        };
        let Ok(host_port) = host_port_str.parse::<u16>() else {
            continue;
        };
        if container_side.starts_with("7474") {
            http = Some(host_port);
        } else if container_side.starts_with("7687") {
            bolt = Some(host_port);
        }
    }
    (http, bolt)
}

/// Resolves a Neo4j container's `/data` bind-mount source directory on the
/// host, via `docker inspect`'s Mounts array (parsed with serde_json,
/// already a dependency — no new JSON crate needed).
fn docker_inspect_data_path(container_name: &str) -> Option<PathBuf> {
    let mut cmd = Command::new("docker");
    cmd.args(["inspect", "--format", "{{json .Mounts}}", container_name]);
    let out = run_with_timeout(cmd, Duration::from_secs(3))?;
    if !out.status.success() {
        return None;
    }
    let mounts: serde_json::Value = serde_json::from_slice(&out.stdout).ok()?;
    mounts.as_array()?.iter().find_map(|m| {
        if m.get("Destination")?.as_str()? == "/data" {
            Some(PathBuf::from(m.get("Source")?.as_str()?))
        } else {
            None
        }
    })
}

fn du_sh(path: &Path) -> Option<String> {
    let mut cmd = Command::new("du");
    cmd.args(["-sh", &path.to_string_lossy()]);
    let out = run_with_timeout(cmd, Duration::from_secs(5))?;
    if !out.status.success() {
        return None;
    }
    String::from_utf8_lossy(&out.stdout)
        .split_whitespace()
        .next()
        .map(|s| s.to_string())
}

/// Minimal standard-alphabet base64 encoder — avoids pulling in a `base64`
/// crate for this one call site (Neo4j's HTTP Cypher endpoint wants
/// `Authorization: Basic <base64(user:pass)>`).
fn basic_auth_header(user: &str, pass: &str) -> String {
    const ALPHABET: &[u8] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let input = format!("{}:{}", user, pass);
    let bytes = input.as_bytes();
    let mut out = String::new();
    for chunk in bytes.chunks(3) {
        let b0 = chunk[0] as u32;
        let b1 = *chunk.get(1).unwrap_or(&0) as u32;
        let b2 = *chunk.get(2).unwrap_or(&0) as u32;
        let n = (b0 << 16) | (b1 << 8) | b2;
        out.push(ALPHABET[((n >> 18) & 0x3F) as usize] as char);
        out.push(ALPHABET[((n >> 12) & 0x3F) as usize] as char);
        out.push(if chunk.len() > 1 {
            ALPHABET[((n >> 6) & 0x3F) as usize] as char
        } else {
            '='
        });
        out.push(if chunk.len() > 2 {
            ALPHABET[(n & 0x3F) as usize] as char
        } else {
            '='
        });
    }
    format!("Basic {}", out)
}

/// Runs two cypher statements in one HTTP transaction against a Neo4j
/// container's HTTP endpoint and returns (node_count, edge_count). Chosen
/// over shelling out to `cypher-shell` because that spawns a JVM per
/// invocation (~1-2s cold start) — doing that for every discovered
/// container on every probe would make F5 noticeably sluggish. `ureq` and
/// `serde_json` are already dependencies; nothing new is added for this.
fn query_neo4j_counts(http_port: u16, user: &str, pass: &str) -> Result<(u64, u64), String> {
    let url = format!("http://127.0.0.1:{}/db/neo4j/tx/commit", http_port);
    let body = serde_json::json!({
        "statements": [
            {"statement": "MATCH (n) RETURN count(n) AS c"},
            {"statement": "MATCH ()-->() RETURN count(*) AS c"}
        ]
    });
    let resp = ureq::post(&url)
        .set("Authorization", &basic_auth_header(user, pass))
        .timeout(Duration::from_secs(3))
        .send_json(body)
        .map_err(|e| e.to_string())?;
    let v: serde_json::Value = resp.into_json().map_err(|e| e.to_string())?;
    if let Some(errors) = v.get("errors").and_then(|e| e.as_array()) {
        if !errors.is_empty() {
            let msg = errors[0]
                .get("message")
                .and_then(|m| m.as_str())
                .unwrap_or("unknown Neo4j error");
            return Err(msg.to_string());
        }
    }
    let get_count = |idx: usize| -> Option<u64> {
        v.get("results")?.get(idx)?.get("data")?.get(0)?.get("row")?.get(0)?.as_u64()
    };
    match (get_count(0), get_count(1)) {
        (Some(n), Some(e)) => Ok((n, e)),
        _ => Err("unexpected response shape from Neo4j".to_string()),
    }
}

fn probe_graphs(g: &mut GraphsHealth) {
    g.last_checked = Some(Instant::now());
    g.containers.clear();
    g.docker_error = None;

    match docker_ps_all() {
        Ok(rows) => {
            let user = std::env::var("NEO4J_USER").unwrap_or_else(|_| "neo4j".into());
            let pass = std::env::var("NEO4J_PASSWORD").unwrap_or_else(|_| "password123".into());
            for (_id, image, name, status, ports) in rows {
                if !image.to_lowercase().contains("neo4j") {
                    continue;
                }
                let (http_port, bolt_port) = parse_neo4j_ports(&ports);
                let data_path = docker_inspect_data_path(&name);
                let data_size = data_path.as_deref().and_then(du_sh);
                let (node_count, edge_count, query_error) = match http_port {
                    Some(p) => match query_neo4j_counts(p, &user, &pass) {
                        Ok((n, e)) => (Some(n), Some(e), None),
                        Err(msg) => (None, None, Some(msg)),
                    },
                    None => (None, None, Some("no HTTP port mapped".into())),
                };
                g.containers.push(Neo4jContainerInfo {
                    is_primary: name == "paper-processor-neo4j",
                    name,
                    image,
                    status,
                    http_port,
                    bolt_port,
                    data_path,
                    data_size,
                    node_count,
                    edge_count,
                    query_error,
                });
            }
            g.containers
                .sort_by(|a, b| b.is_primary.cmp(&a.is_primary).then(a.name.cmp(&b.name)));
        }
        Err(e) => g.docker_error = Some(e),
    }

    // Pipeline's own data: reuse resolve_db_path(), never re-derive the path.
    g.pipeline_db_path = resolve_db_path();
    let data_dir = g
        .pipeline_db_path
        .parent()
        .map(Path::to_path_buf)
        .unwrap_or_else(|| PathBuf::from("/"));
    g.pipeline_data_dir_size = du_sh(&data_dir);

    let mut df_cmd = Command::new("df");
    df_cmd.args(["-h", &data_dir.to_string_lossy()]);
    if let Some(out) = run_with_timeout(df_cmd, Duration::from_secs(3)) {
        if out.status.success() {
            if let Some(line) = String::from_utf8_lossy(&out.stdout).lines().nth(1) {
                // Filesystem Size Used Avail Use% Mounted-on
                let cols: Vec<&str> = line.split_whitespace().collect();
                if cols.len() >= 6 {
                    g.mount_total = Some(cols[1].to_string());
                    g.mount_used = Some(cols[2].to_string());
                    g.mount_avail = Some(cols[3].to_string());
                    g.mount_point = Some(cols[5].to_string());
                }
            }
        }
    }

    g.cosmos_systemd_active = Command::new("systemctl")
        .args(["is-active", "cosmos-dashboard"])
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map(|s| s.success())
        .unwrap_or(false);
    g.cosmos_port_listening = std::net::TcpStream::connect_timeout(
        &"127.0.0.1:8686".parse().unwrap(),
        Duration::from_millis(300),
    )
    .is_ok();
}

// ──────────────────────────────────────────────────────────────────────
// Graphs tab — Neo4j backup & restore
// ──────────────────────────────────────────────────────────────────────

/// Existing `<container>_*.dump` files for one container, newest first.
fn list_snapshots(container: &str) -> Vec<DumpEntry> {
    let prefix = format!("{}_", container);
    let mut entries: Vec<DumpEntry> = match std::fs::read_dir(BACKUP_DIR) {
        Ok(rd) => rd
            .filter_map(Result::ok)
            .filter_map(|e| {
                let path = e.path();
                let name = path.file_name()?.to_string_lossy().to_string();
                if !name.starts_with(&prefix) || !name.ends_with(".dump") {
                    return None;
                }
                let meta = e.metadata().ok()?;
                Some(DumpEntry {
                    path,
                    size_bytes: meta.len(),
                    modified: meta.modified().unwrap_or(SystemTime::now()),
                })
            })
            .collect(),
        Err(_) => Vec::new(),
    };
    entries.sort_by_key(|a| std::cmp::Reverse(a.modified));
    entries
}

fn human_ago(since: SystemTime) -> String {
    let secs = SystemTime::now()
        .duration_since(since)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    if secs < 60 {
        format!("{}s ago", secs)
    } else if secs < 3600 {
        format!("{}m ago", secs / 60)
    } else if secs < 86400 {
        format!("{}h ago", secs / 3600)
    } else {
        format!("{}d ago", secs / 86400)
    }
}

fn human_bytes(bytes: u64) -> String {
    const UNITS: &[&str] = &["B", "K", "M", "G", "T"];
    let mut size = bytes as f64;
    let mut unit = 0;
    while size >= 1024.0 && unit < UNITS.len() - 1 {
        size /= 1024.0;
        unit += 1;
    }
    if unit == 0 {
        format!("{}{}", bytes, UNITS[unit])
    } else {
        format!("{:.1}{}", size, UNITS[unit])
    }
}

/// Some containers (e.g. `paper-processor-neo4j`) aren't bare `docker run`
/// instances — they're supervised by a systemd unit running `docker compose
/// up` in the foreground (this project's own convention: unit name matches
/// the container name, same as `cosmos-dashboard.service`). For those, a
/// plain `docker stop <container>` makes the foreground compose process
/// exit, which the unit's own restart policy then races back up — directly
/// recreating the container while a dump/load against it is still in
/// flight, corrupting its database lock file. Detecting the unit and
/// stopping/starting *it* instead avoids the race entirely: `systemctl
/// stop` both tears the container down AND disables the restart policy for
/// the duration, `systemctl start` re-runs compose cleanly afterward.
fn systemd_unit_for(container: &str) -> Option<String> {
    let unit = format!("{}.service", container);
    let out = Command::new("systemctl")
        .args(["show", "-p", "FragmentPath", "--value", &unit])
        .output()
        .ok()?;
    let path = String::from_utf8_lossy(&out.stdout).trim().to_string();
    if path.is_empty() {
        None
    } else {
        Some(unit)
    }
}

fn stop_container(container: &str) -> Result<(), String> {
    let out = if let Some(unit) = systemd_unit_for(container) {
        Command::new("sudo")
            .args(["systemctl", "stop", &unit])
            .output()
    } else {
        Command::new("docker").args(["stop", container]).output()
    }
    .map_err(|e| e.to_string())?;
    if out.status.success() {
        Ok(())
    } else {
        Err(String::from_utf8_lossy(&out.stderr).trim().to_string())
    }
}

fn start_container(container: &str) -> Result<(), String> {
    let out = if let Some(unit) = systemd_unit_for(container) {
        Command::new("sudo")
            .args(["systemctl", "start", &unit])
            .output()
    } else {
        Command::new("docker").args(["start", container]).output()
    }
    .map_err(|e| e.to_string())?;
    if out.status.success() {
        Ok(())
    } else {
        Err(String::from_utf8_lossy(&out.stderr).trim().to_string())
    }
}

fn timestamp_now() -> String {
    Command::new("date")
        .arg("+%Y%m%d_%H%M%S")
        .output()
        .ok()
        .filter(|o| o.status.success())
        .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string())
        .unwrap_or_else(|| "unknown_time".to_string())
}

/// Spawns the stop → dump → start sequence on a background thread, streaming
/// progress lines back over `tx`. `start_container` always runs once
/// `stop_container` has succeeded, on every exit path, so a failed dump
/// never leaves the container/service down. The dump container bind-mounts
/// the container's already-resolved *host* data directory directly (`-v
/// data_path:/data`) rather than `--volumes-from <container>`, since a
/// systemd-managed container may not exist at all while its unit is
/// stopped (compose tears it down on exit) — a host-path bind mount has no
/// such dependency.
fn start_backup_job(app: &mut App, container: String, data_path: PathBuf) {
    if matches!(&app.backup_job, Some(j) if !j.done) {
        app.status_msg = "A backup/restore job is already running.".into();
        return;
    }
    let (tx, rx) = mpsc::channel::<String>();
    let c = container.clone();
    thread::spawn(move || {
        let _ = std::fs::create_dir_all(BACKUP_DIR);
        let _ = tx.send(format!("Stopping {}...", c));
        if let Err(e) = stop_container(&c) {
            let _ = tx.send(format!("DONE:ERROR:stop failed: {}", e));
            return;
        }
        let dump_file = format!("{}/{}_{}.dump", BACKUP_DIR, c, timestamp_now());
        let _ = tx.send("Running neo4j-admin database dump...".to_string());
        let mount = format!("{}:/data", data_path.display());
        let dump_result = (|| -> Result<(), String> {
            let out = Command::new("docker")
                .args(["run", "--rm", "-v", &mount, "neo4j:latest"])
                .args(["neo4j-admin", "database", "dump", "neo4j", "--to-stdout"])
                .output()
                .map_err(|e| e.to_string())?;
            if !out.status.success() {
                return Err(String::from_utf8_lossy(&out.stderr).trim().to_string());
            }
            std::fs::write(&dump_file, &out.stdout).map_err(|e| e.to_string())?;
            Ok(())
        })();
        let _ = tx.send("Restarting container...".to_string());
        let start_result = start_container(&c);
        match (&dump_result, &start_result) {
            (Ok(()), Ok(())) => {
                let _ = tx.send(format!("DONE:OK:{}", dump_file));
            }
            (Err(e), Ok(())) => {
                let _ = tx.send(format!("DONE:ERROR:dump failed: {}", e));
            }
            (Ok(()), Err(e)) => {
                let _ = tx.send(format!(
                    "DONE:ERROR:dump OK but restart failed: {} (container may still be stopped!)",
                    e
                ));
            }
            (Err(de), Err(se)) => {
                let _ = tx.send(format!(
                    "DONE:ERROR:dump failed ({}) AND restart failed ({}) — container may still be stopped!",
                    de, se
                ));
            }
        }
    });
    app.backup_job = Some(BackupJob {
        kind: BackupJobKind::Backup,
        container,
        rx,
        log: Vec::new(),
        done: false,
        success: false,
    });
}

fn start_restore_job(app: &mut App, container: String, data_path: PathBuf, dump_path: PathBuf) {
    if matches!(&app.backup_job, Some(j) if !j.done) {
        app.status_msg = "A backup/restore job is already running.".into();
        return;
    }
    let (tx, rx) = mpsc::channel::<String>();
    let c = container.clone();
    thread::spawn(move || {
        let _ = tx.send(format!("Stopping {}...", c));
        if let Err(e) = stop_container(&c) {
            let _ = tx.send(format!("DONE:ERROR:stop failed: {}", e));
            return;
        }
        let _ = tx.send(format!(
            "Running neo4j-admin database load from {}...",
            dump_path.display()
        ));
        let mount = format!("{}:/data", data_path.display());
        let load_result = (|| -> Result<(), String> {
            let dump_bytes = std::fs::read(&dump_path).map_err(|e| e.to_string())?;
            let mut child = Command::new("docker")
                .args(["run", "--rm", "-i", "-v", &mount, "neo4j:latest"])
                .args([
                    "neo4j-admin",
                    "database",
                    "load",
                    "neo4j",
                    "--from-stdin",
                    "--overwrite-destination=true",
                ])
                .stdin(Stdio::piped())
                .stdout(Stdio::null())
                .stderr(Stdio::piped())
                .spawn()
                .map_err(|e| e.to_string())?;
            {
                use std::io::Write;
                let mut stdin = child.stdin.take().ok_or("no stdin handle")?;
                stdin.write_all(&dump_bytes).map_err(|e| e.to_string())?;
            }
            let out = child.wait_with_output().map_err(|e| e.to_string())?;
            if !out.status.success() {
                return Err(String::from_utf8_lossy(&out.stderr).trim().to_string());
            }
            Ok(())
        })();
        let _ = tx.send("Restarting container...".to_string());
        let start_result = start_container(&c);
        match (&load_result, &start_result) {
            (Ok(()), Ok(())) => {
                let _ = tx.send("DONE:OK:restored".to_string());
            }
            (Err(e), Ok(())) => {
                let _ = tx.send(format!("DONE:ERROR:load failed: {}", e));
            }
            (Ok(()), Err(e)) => {
                let _ = tx.send(format!(
                    "DONE:ERROR:load OK but restart failed: {} (container may still be stopped!)",
                    e
                ));
            }
            (Err(le), Err(se)) => {
                let _ = tx.send(format!(
                    "DONE:ERROR:load failed ({}) AND restart failed ({}) — container may still be stopped!",
                    le, se
                ));
            }
        }
    });
    app.backup_job = Some(BackupJob {
        kind: BackupJobKind::Restore,
        container,
        rx,
        log: Vec::new(),
        done: false,
        success: false,
    });
}

/// Drains the active backup/restore job's channel; called from `on_tick`.
fn poll_backup_job(app: &mut App) {
    let Some(job) = &mut app.backup_job else {
        return;
    };
    if job.done {
        return;
    }
    let mut just_finished = false;
    loop {
        match job.rx.try_recv() {
            Ok(line) => {
                if let Some(rest) = line.strip_prefix("DONE:OK:") {
                    job.log.push(format!("✓ Done: {}", rest));
                    job.done = true;
                    job.success = true;
                    just_finished = true;
                } else if let Some(rest) = line.strip_prefix("DONE:ERROR:") {
                    job.log.push(format!("✗ Error: {}", rest));
                    job.done = true;
                    job.success = false;
                    just_finished = true;
                } else {
                    job.log.push(line);
                }
            }
            Err(TryRecvError::Empty) => break,
            Err(TryRecvError::Disconnected) => {
                if !job.done {
                    job.log.push("✗ Error: job thread exited unexpectedly".into());
                    job.done = true;
                    job.success = false;
                    just_finished = true;
                }
                break;
            }
        }
    }
    if just_finished {
        probe_graphs(&mut app.graphs);
        clamp_selected_container(app);
    }
}

// ──────────────────────────────────────────────────────────────────────
// Networking tab probing
// ──────────────────────────────────────────────────────────────────────
fn probe_networking(n: &mut NetworkingHealth) {
    n.last_checked = Some(Instant::now());
    n.listening.clear();
    n.probe_error = None;

    // `-n` (non-interactive): if passwordless sudo ever regresses, a bare
    // `sudo` would silently block on a TTY prompt that crossterm's raw mode
    // can't display, hanging the whole UI with no visible explanation.
    // `-n` makes that fail fast instead.
    let mut cmd = Command::new("sudo");
    cmd.args(["-n", "ss", "-tlnp"]);
    let Some(out) = run_with_timeout(cmd, Duration::from_secs(3)) else {
        n.probe_error = Some("sudo ss -tlnp timed out or is unavailable".into());
        return;
    };
    if !out.status.success() {
        n.probe_error = Some(String::from_utf8_lossy(&out.stderr).trim().to_string());
        return;
    }

    for line in String::from_utf8_lossy(&out.stdout).lines().skip(1) {
        let cols: Vec<&str> = line.split_whitespace().collect();
        if cols.len() < 4 {
            continue;
        }
        let local = cols[3];
        // Handle both "127.0.0.1:7474" and IPv6 bracket form "[::]:80".
        let (bind_addr, port_str) = if let Some(idx) = local.rfind(']') {
            let (addr, rest) = local.split_at(idx + 1);
            (addr.to_string(), rest.trim_start_matches(':').to_string())
        } else {
            match local.rsplit_once(':') {
                Some((addr, port)) => (addr.to_string(), port.to_string()),
                None => continue,
            }
        };
        let Ok(port) = port_str.parse::<u16>() else {
            continue;
        };

        // Process column looks like: users:(("docker-proxy",pid=1234,fd=4))
        let mut pid = None;
        let mut process = None;
        if let Some(users_idx) = line.find("users:((") {
            let tail = &line[users_idx + "users:((".len()..];
            if let Some(q1) = tail.find('"') {
                if let Some(q2) = tail[q1 + 1..].find('"') {
                    process = Some(tail[q1 + 1..q1 + 1 + q2].to_string());
                }
            }
            if let Some(pid_idx) = tail.find("pid=") {
                let digits: String = tail[pid_idx + 4..]
                    .chars()
                    .take_while(|c| c.is_ascii_digit())
                    .collect();
                pid = digits.parse::<u32>().ok();
            }
        }

        n.listening.push(PortEntry {
            port,
            bind_addr,
            pid,
            process,
        });
    }
    n.listening.sort_by_key(|e| e.port);
}

// ──────────────────────────────────────────────────────────────────────
// Docker tab probing
// ──────────────────────────────────────────────────────────────────────
fn probe_docker(d: &mut DockerHealth) {
    d.last_checked = Some(Instant::now());
    d.containers.clear();
    d.probe_error = None;

    d.docker_available = Command::new("docker")
        .arg("ps")
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map(|s| s.success())
        .unwrap_or(false);
    if !d.docker_available {
        d.probe_error = Some("docker not available (daemon not running, or not installed)".into());
        return;
    }

    match docker_ps_all() {
        Ok(rows) => {
            d.containers = rows
                .into_iter()
                .map(|(_id, image, name, status, ports)| ContainerInfo {
                    name,
                    image,
                    status,
                    ports,
                })
                .collect();
            d.containers.sort_by(|a, b| a.name.cmp(&b.name));
        }
        Err(e) => d.probe_error = Some(e),
    }
}

// ──────────────────────────────────────────────────────────────────────
// Intelligence tab — PGIS probing, lifecycle control, and test queries
// ──────────────────────────────────────────────────────────────────────
fn pgis_port() -> u16 {
    std::env::var("PGIS_PORT")
        .ok()
        .and_then(|s| s.parse::<u16>().ok())
        .unwrap_or(8787)
}

fn pgis_script_path() -> PathBuf {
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

fn load_pgis_token() -> Option<String> {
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

fn probe_intelligence(intel: &mut IntelligenceState) {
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

fn run_pgis_control(app: &mut App, action: &str) {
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

fn run_pgis_test_query(app: &mut App) {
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

fn handle_intelligence_query_input(app: &mut App, k: KeyEvent) {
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

fn handle_intelligence_key(app: &mut App, k: KeyEvent) {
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

// ──────────────────────────────────────────────────────────────────────
// Consolidation tab — probing, lifecycle control, inspection & queries
// ──────────────────────────────────────────────────────────────────────
fn consolidator_script_path() -> PathBuf {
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

fn probe_consolidation(cons: &mut ConsolidationState) {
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

                let r = &c["relationships"];
                cons.verified_equivalences = r["verified_equivalences"].as_u64().unwrap_or(0);
                cons.candidate_equivalences = r["candidate_equivalences"].as_u64().unwrap_or(0);

                let pr = &c["provenance"];
                cons.provenance_verified = pr["source_verified_or_available"].as_u64().unwrap_or(0);
                cons.provenance_unresolved = pr["unresolved_provenance"].as_u64().unwrap_or(0);
                cons.provenance_coverage_pct = pr["coverage_pct"].as_f64().unwrap_or(0.0);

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

fn probe_consolidation_inspect(cons: &mut ConsolidationState) {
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

fn run_consolidator_script(app: &mut App, action: &str) {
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

fn post_consolidation_control(app: &mut App, payload: serde_json::Value, desc: &str) {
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

fn run_mechanism_query(app: &mut App) {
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

fn handle_consolidation_query_input(app: &mut App, k: KeyEvent) {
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

fn handle_consolidation_key(app: &mut App, k: KeyEvent) {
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

// ──────────────────────────────────────────────────────────────────────
// Rendering
// ──────────────────────────────────────────────────────────────────────
fn draw(f: &mut Frame, app: &App) {
    let size = f.area();
    let vchunks = Layout::default()
        .direction(Direction::Vertical)
        .constraints([
            Constraint::Length(3), // header tabs
            Constraint::Min(5),    // body
            Constraint::Length(3), // footer
        ])
        .split(size);

    draw_header(f, app, vchunks[0]);
    match app.tab {
        0 => draw_overview(f, app, vchunks[1]),
        1 => draw_scan(f, app, vchunks[1]),
        2 => draw_config(f, app, vchunks[1]),
        3 => draw_run(f, app, vchunks[1]),
        4 => draw_graphs(f, app, vchunks[1]),
        5 => draw_networking(f, app, vchunks[1]),
        6 => draw_docker(f, app, vchunks[1]),
        7 => draw_intelligence(f, app, vchunks[1]),
        8 => draw_consolidation(f, app, vchunks[1]),
        9 => draw_help(f, app, vchunks[1]),
        _ => {}
    }
    draw_footer(f, app, vchunks[2]);

    if app.show_help_overlay {
        draw_help_overlay(f, size);
    }
    if app.show_model_picker || app.show_code_picker {
        draw_model_picker(f, app, size);
    }
    if app.show_restore_picker {
        draw_restore_picker(f, app, size);
    }
    if let Some(confirm) = &app.pending_confirm {
        draw_confirm_overlay(f, confirm, size);
    }
}

fn draw_header(f: &mut Frame, app: &App, area: Rect) {
    let titles: Vec<Line> = TAB_TITLES
        .iter()
        .map(|t| Line::from(Span::styled(*t, Style::default().fg(NEON_CYAN))))
        .collect();
    let tabs = Tabs::new(titles)
        .select(app.tab)
        .block(
            Block::default()
                .borders(Borders::ALL)
                .border_type(BorderType::Rounded)
                .border_style(Style::default().fg(NEON_MAGENTA))
                .title(Span::styled(
                    " 🦞 paper-wizard ",
                    Style::default().fg(NEON_GREEN).add_modifier(Modifier::BOLD),
                )),
        )
        .highlight_style(
            Style::default()
                .fg(NEON_YELLOW)
                .bg(Color::Rgb(0x20, 0x00, 0x30))
                .add_modifier(Modifier::BOLD),
        )
        .divider(Span::styled("│", Style::default().fg(DIM_GREY)));
    f.render_widget(tabs, area);
}

fn draw_footer(f: &mut Frame, app: &App, area: Rect) {
    let left = Span::styled(
        format!(" ● {}", app.status_msg),
        Style::default().fg(NEON_GREEN),
    );
    let keys = " [Tab] panels   [q] quit   [?] help   [F5] re-probe ";
    let text = Line::from(vec![
        left,
        Span::raw("   "),
        Span::styled(keys, Style::default().fg(DIM_GREY)),
    ]);
    let p = Paragraph::new(text).block(
        Block::default()
            .borders(Borders::ALL)
            .border_type(BorderType::Rounded)
            .border_style(Style::default().fg(NEON_MAGENTA)),
    );
    f.render_widget(p, area);
}

// ── Overview tab ──────────────────────────────────────────────────────
fn draw_overview(f: &mut Frame, app: &App, area: Rect) {
    let cols = Layout::default()
        .direction(Direction::Horizontal)
        .constraints([Constraint::Percentage(58), Constraint::Percentage(42)])
        .split(area);

    let body = vec![
        Line::from(vec![Span::styled(
            "OpenClaw / Ollama — AI·ML Paper Processing Pipeline",
            Style::default().fg(NEON_GREEN).add_modifier(Modifier::BOLD),
        )]),
        Line::from(""),
        Line::from("For every PDF in the target tree, the pipeline produces a"),
        Line::from("structured research dossier:"),
        Line::from(""),
        neon_row("  01_summary.md          ", NEON_CYAN, " comprehensive summary"),
        neon_row("  02_symbolic_logic.md   ", NEON_CYAN, " formal-logic / math"),
        neon_row("  03_cpp_examples.md     ", NEON_CYAN, " C++20/23 reference impl"),
        neon_row("  diagrams/ *.dot *.svg  ", NEON_CYAN, " 6 neon Graphviz diagrams"),
        neon_row("  04_extras.md           ", NEON_CYAN, " open questions, critique"),
        neon_row("  metadata.json          ", NEON_CYAN, " resume / audit trail"),
        Line::from(""),
        Line::from(Span::styled(
            "Model auto-selection by page count:",
            Style::default().fg(NEON_ORANGE),
        )),
        Line::from("  ≤  8 pp  →  deepseek-r1:8b          (~5 GB)"),
        Line::from("  ≤ 18 pp  →  deepseek-r1:14b         (~9 GB)"),
        Line::from("  > 18 pp  →  nemotron-3-nano-30b-small (~24 GB dual-GPU)"),
        Line::from("  C++ stage →  qwen3-coder:30b        (~17 GB dual-GPU)"),
        Line::from(""),
        Line::from(Span::styled(
            "Workflow:",
            Style::default().fg(NEON_MAGENTA),
        )),
        Line::from("  0. Run ./pp.py for interactive model selection before launch."),
        Line::from("  1. Press Tab → Scan, then S to index your corpus."),
        Line::from("  2. Tab → Config to set options (or pick Enter on a"),
        Line::from("     scan row to queue a single paper)."),
        Line::from("  3. Tab → Run, press L to launch. Log streams live."),
        Line::from("  4. Press X to abort; the next launch resumes via"),
        Line::from("     metadata.json — no wasted work."),
    ];

    let left = Paragraph::new(body)
        .wrap(Wrap { trim: false })
        .block(fancy_block(" Pipeline ", NEON_MAGENTA));
    f.render_widget(left, cols[0]);

    // Right column: health
    let h = &app.health;
    let icon = |ok: bool| {
        if ok {
            Span::styled("●", Style::default().fg(NEON_GREEN))
        } else {
            Span::styled("●", Style::default().fg(Color::Red))
        }
    };
    let rows = vec![
        Line::from(vec![
            icon(h.ollama_ok),
            Span::raw(format!(
                "  Ollama @ {}   ({} models)",
                OLLAMA_URL, h.ollama_models
            )),
        ]),
        Line::from(vec![
            icon(h.graphviz_ok),
            Span::raw("  Graphviz dot  (SVG rendering)"),
        ]),
        Line::from(vec![
            icon(h.python_ok),
            Span::raw(format!(
                "  Python + pymupdf + requests  ({})",
                if Path::new(VENV_PYTHON).exists() {
                    "venv"
                } else {
                    "python3"
                }
            )),
        ]),
        Line::from(""),
        Line::from(Span::styled(
            "GPU status:",
            Style::default().fg(NEON_ORANGE),
        )),
    ]
    .into_iter()
    .chain(
        h.gpu_info
            .lines()
            .map(|l| Line::from(Span::styled(l.to_string(), Style::default().fg(NEON_CYAN)))),
    )
    .chain(std::iter::once(Line::from("")))
    .chain(std::iter::once(Line::from(Span::styled(
        "Pipeline process (system-wide):",
        Style::default().fg(NEON_ORANGE),
    ))))
    .chain(if h.external_pipeline.is_empty() {
        vec![Line::from(vec![
            icon(true),
            Span::raw("  none detected outside this TUI"),
        ])]
    } else {
        h.external_pipeline
            .iter()
            .map(|(pid, script)| {
                Line::from(vec![
                    Span::styled("⚠", Style::default().fg(NEON_YELLOW)),
                    Span::raw(format!(
                        "  PID {:<7} {}  (not launched by this TUI — nohup/other session?)",
                        pid, script
                    )),
                ])
            })
            .collect::<Vec<_>>()
    })
    .chain(std::iter::once(Line::from("")))
    .chain(std::iter::once(Line::from(Span::styled(
        "Press F5 to re-probe.",
        Style::default().fg(DIM_GREY),
    ))))
    .collect::<Vec<_>>();

    let right = Paragraph::new(rows)
        .wrap(Wrap { trim: false })
        .block(fancy_block(" Environment ", NEON_GREEN));
    f.render_widget(right, cols[1]);
}

fn neon_row(k: &str, col: Color, v: &str) -> Line<'static> {
    Line::from(vec![
        Span::styled(k.to_string(), Style::default().fg(col)),
        Span::raw(v.to_string()),
    ])
}

// ── Graphs tab ────────────────────────────────────────────────────────
fn draw_graphs(f: &mut Frame, app: &App, area: Rect) {
    let rows = if app.backup_job.is_some() {
        Layout::default()
            .direction(Direction::Vertical)
            .constraints([Constraint::Min(10), Constraint::Length(8)])
            .split(area)
    } else {
        Layout::default()
            .direction(Direction::Vertical)
            .constraints([Constraint::Min(10)])
            .split(area)
    };

    let cols = Layout::default()
        .direction(Direction::Horizontal)
        .constraints([
            Constraint::Percentage(40),
            Constraint::Percentage(30),
            Constraint::Percentage(30),
        ])
        .split(rows[0]);

    let g = &app.graphs;
    let icon = |ok: bool| {
        if ok {
            Span::styled("●", Style::default().fg(NEON_GREEN))
        } else {
            Span::styled("●", Style::default().fg(Color::Red))
        }
    };

    let mut left_lines: Vec<Line> = Vec::new();
    if let Some(err) = &g.docker_error {
        left_lines.push(Line::from(Span::styled(
            format!("⚠ docker ps failed: {}", err),
            Style::default().fg(Color::Red),
        )));
    } else if g.containers.is_empty() {
        left_lines.push(Line::from(if g.last_checked.is_some() {
            "No Neo4j containers detected."
        } else {
            "(not probed yet — press F5)"
        }));
    } else {
        left_lines.push(Line::from(Span::styled(
            "←/→ select · B backup · R restore",
            Style::default().fg(DIM_GREY),
        )));
        for (i, c) in g.containers.iter().enumerate() {
            let title_col = if c.is_primary { NEON_GREEN } else { DIM_GREY };
            let marker = if i == app.selected_container { "▶ " } else { "  " };
            left_lines.push(Line::from(vec![
                Span::raw(marker),
                icon(c.node_count.is_some()),
                Span::styled(
                    format!(
                        "  {}{}",
                        c.name,
                        if c.is_primary {
                            "  (this project)"
                        } else {
                            "  (other project on this host)"
                        }
                    ),
                    Style::default().fg(title_col).add_modifier(Modifier::BOLD),
                ),
            ]));
            left_lines.push(Line::from(format!(
                "     image: {}   status: {}",
                c.image, c.status
            )));
            match (c.http_port, c.bolt_port) {
                (Some(h), Some(b)) => {
                    left_lines.push(Line::from(format!("     HTTP :{}   Bolt :{}", h, b)))
                }
                _ => left_lines.push(Line::from("     (ports not mapped)")),
            }
            if let Some(err) = &c.query_error {
                left_lines.push(Line::from(Span::styled(
                    format!("     ⚠ query failed: {}", err),
                    Style::default().fg(NEON_YELLOW),
                )));
            } else if let (Some(n), Some(e)) = (c.node_count, c.edge_count) {
                left_lines.push(Line::from(Span::styled(
                    format!("     nodes: {:>10}   edges: {:>12}", n, e),
                    Style::default().fg(NEON_CYAN),
                )));
            }
            match (&c.data_path, &c.data_size) {
                (Some(p), Some(sz)) => {
                    left_lines.push(Line::from(format!("     data: {} ({})", p.display(), sz)))
                }
                (Some(p), None) => left_lines.push(Line::from(format!("     data: {}", p.display()))),
                _ => {}
            }
            left_lines.push(Line::from(""));
        }
    }

    let left = Paragraph::new(left_lines)
        .wrap(Wrap { trim: false })
        .block(fancy_block(" Neo4j Databases ", NEON_GREEN));
    f.render_widget(left, cols[0]);

    let mut right_lines: Vec<Line> = vec![
        Line::from(Span::styled(
            "PaperGraph data (this pipeline):",
            Style::default().fg(NEON_ORANGE),
        )),
        Line::from(format!(
            "  dir:  {}",
            g.pipeline_db_path
                .parent()
                .map(|p| p.display().to_string())
                .unwrap_or_default()
        )),
        Line::from(format!("  db:   {}", g.pipeline_db_path.display())),
        Line::from(format!(
            "  size: {} (whole directory)",
            g.pipeline_data_dir_size.as_deref().unwrap_or("(unknown)")
        )),
        Line::from(""),
        Line::from(Span::styled("Disk (mount):", Style::default().fg(NEON_ORANGE))),
    ];
    match (&g.mount_point, &g.mount_total, &g.mount_used, &g.mount_avail) {
        (Some(mp), Some(t), Some(u), Some(a)) => {
            right_lines.push(Line::from(format!("  {}", mp)));
            right_lines.push(Line::from(format!(
                "  total {}   used {}   available {}",
                t, u, a
            )));
        }
        _ => right_lines.push(Line::from("  (not probed / df failed)")),
    }
    right_lines.push(Line::from(""));
    right_lines.push(Line::from(Span::styled("CosmosGL:", Style::default().fg(NEON_ORANGE))));
    right_lines.push(Line::from(vec![
        icon(g.cosmos_systemd_active),
        Span::raw(format!(
            "  systemd (cosmos-dashboard): {}",
            if g.cosmos_systemd_active { "active" } else { "inactive" }
        )),
    ]));
    right_lines.push(Line::from(vec![
        icon(g.cosmos_port_listening),
        Span::raw(format!(
            "  port 8686: {}",
            if g.cosmos_port_listening {
                "listening"
            } else {
                "not listening"
            }
        )),
    ]));
    right_lines.push(Line::from(""));
    right_lines.push(Line::from(Span::styled(
        "Press F5 to re-probe.",
        Style::default().fg(DIM_GREY),
    )));

    let right = Paragraph::new(right_lines)
        .wrap(Wrap { trim: false })
        .block(fancy_block(" Pipeline Data & CosmosGL ", NEON_CYAN));
    f.render_widget(right, cols[1]);

    let selected_name = g
        .containers
        .get(app.selected_container)
        .map(|c| c.name.as_str());
    let mut snap_lines: Vec<Line> = Vec::new();
    let snap_title = match selected_name {
        Some(name) => format!(" Snapshots — {} ", name),
        None => " Snapshots ".to_string(),
    };
    match selected_name {
        None => snap_lines.push(Line::from("(no container selected)")),
        Some(name) => {
            let entries = list_snapshots(name);
            if entries.is_empty() {
                snap_lines.push(Line::from("No snapshots yet. Press B to back up."));
            } else {
                for e in entries.iter().take(5) {
                    snap_lines.push(Line::from(format!(
                        "  {}",
                        e.path.file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_default()
                    )));
                    snap_lines.push(Line::from(Span::styled(
                        format!("    {}   {}", human_bytes(e.size_bytes), human_ago(e.modified)),
                        Style::default().fg(DIM_GREY),
                    )));
                }
            }
        }
    }
    let snapshots = Paragraph::new(snap_lines)
        .wrap(Wrap { trim: false })
        .block(fancy_block(&snap_title, NEON_MAGENTA));
    f.render_widget(snapshots, cols[2]);

    if let (Some(job), Some(job_area)) = (&app.backup_job, rows.get(1)) {
        let kind_label = match job.kind {
            BackupJobKind::Backup => "Backup",
            BackupJobKind::Restore => "Restore",
        };
        let mut job_lines: Vec<Line> = job
            .log
            .iter()
            .rev()
            .take(5)
            .rev()
            .map(|l| Line::from(l.as_str()))
            .collect();
        if job.done {
            job_lines.push(Line::from(Span::styled(
                "Press Esc to dismiss.",
                Style::default().fg(DIM_GREY),
            )));
        }
        let col = if !job.done {
            NEON_YELLOW
        } else if job.success {
            NEON_GREEN
        } else {
            Color::Red
        };
        let job_p = Paragraph::new(job_lines)
            .wrap(Wrap { trim: false })
            .block(fancy_block(
                &format!(" {} — {} ", kind_label, job.container),
                col,
            ));
        f.render_widget(job_p, *job_area);
    }
}

// ── Networking tab ───────────────────────────────────────────────────
fn draw_networking(f: &mut Frame, app: &App, area: Rect) {
    let n = &app.networking;
    let mut lines: Vec<Line> = Vec::new();

    if let Some(err) = &n.probe_error {
        lines.push(Line::from(Span::styled(
            format!("⚠ probe failed: {}", err),
            Style::default().fg(Color::Red),
        )));
        lines.push(Line::from(""));
    }

    for (port, label) in KNOWN_PORTS {
        let live = n.listening.iter().find(|e| e.port == *port);
        let (icon, detail) = match live {
            Some(e) => (
                Span::styled("●", Style::default().fg(NEON_GREEN)),
                format!(
                    "{}  pid {}  {}",
                    e.bind_addr,
                    e.pid.map(|p| p.to_string()).unwrap_or_else(|| "?".into()),
                    e.process.as_deref().unwrap_or("?")
                ),
            ),
            None => (
                Span::styled("○", Style::default().fg(DIM_GREY)),
                "not listening".to_string(),
            ),
        };
        lines.push(Line::from(vec![
            icon,
            Span::styled(
                format!("  :{:<6} {}", port, label),
                Style::default().add_modifier(Modifier::BOLD),
            ),
        ]));
        lines.push(Line::from(Span::styled(
            format!("           {}", detail),
            Style::default().fg(NEON_CYAN),
        )));
    }

    // Anything listening on a port with no label above (e.g. an ephemeral
    // dev server) is still surfaced here, rather than silently hidden.
    let known: std::collections::HashSet<u16> = KNOWN_PORTS.iter().map(|(p, _)| *p).collect();
    let extra: Vec<&PortEntry> = n
        .listening
        .iter()
        .filter(|e| !known.contains(&e.port))
        .collect();
    if !extra.is_empty() {
        lines.push(Line::from(""));
        lines.push(Line::from(Span::styled(
            "Other listening ports (not in this project's known list):",
            Style::default().fg(NEON_ORANGE),
        )));
        for e in extra {
            lines.push(Line::from(format!(
                "  {:<5} {}  pid {}  {}",
                e.port,
                e.bind_addr,
                e.pid.map(|p| p.to_string()).unwrap_or_else(|| "?".into()),
                e.process.as_deref().unwrap_or("?")
            )));
        }
    }

    lines.push(Line::from(""));
    lines.push(Line::from(Span::styled(
        "Press F5 to re-probe.",
        Style::default().fg(DIM_GREY),
    )));

    let p = Paragraph::new(lines)
        .wrap(Wrap { trim: false })
        .block(fancy_block(" Networking ", NEON_GREEN));
    f.render_widget(p, area);
}

// ── Docker tab ────────────────────────────────────────────────────────
fn draw_docker(f: &mut Frame, app: &App, area: Rect) {
    let d = &app.docker;
    let mut lines: Vec<Line> = Vec::new();

    if let Some(err) = &d.probe_error {
        lines.push(Line::from(Span::styled(
            format!("⚠ {}", err),
            Style::default().fg(Color::Red),
        )));
    } else if d.containers.is_empty() {
        lines.push(Line::from(if d.last_checked.is_some() {
            "Docker is available, but no containers exist (running or stopped)."
        } else {
            "(not probed yet — press F5)"
        }));
    } else {
        for c in &d.containers {
            let running = c.status.starts_with("Up");
            let icon = if running {
                Span::styled("●", Style::default().fg(NEON_GREEN))
            } else {
                Span::styled("○", Style::default().fg(DIM_GREY))
            };
            lines.push(Line::from(vec![
                icon,
                Span::styled(
                    format!("  {}", c.name),
                    Style::default()
                        .fg(if running { NEON_GREEN } else { DIM_GREY })
                        .add_modifier(Modifier::BOLD),
                ),
            ]));
            lines.push(Line::from(format!("     image:  {}", c.image)));
            lines.push(Line::from(format!("     status: {}", c.status)));
            lines.push(Line::from(format!(
                "     ports:  {}",
                if c.ports.is_empty() { "(none)" } else { &c.ports }
            )));
            lines.push(Line::from(""));
        }
    }

    lines.push(Line::from(Span::styled(
        "Press F5 to re-probe.",
        Style::default().fg(DIM_GREY),
    )));

    let p = Paragraph::new(lines)
        .wrap(Wrap { trim: false })
        .block(fancy_block(" Docker ", NEON_GREEN));
    f.render_widget(p, area);
}

// ── Intelligence tab (PGIS MCP Server) ────────────────────────────────
fn draw_intelligence(f: &mut Frame, app: &App, area: Rect) {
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

// ── Consolidation tab (Continuous Knowledge Consolidation) ────────────
fn draw_consolidation(f: &mut Frame, app: &App, area: Rect) {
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
            Span::raw(format!("  (seed primitives: {})", cons.scientific_primitives)),
        ]),
        Line::from(vec![
            Span::styled("  Equivalences:       ", Style::default().fg(NEON_YELLOW)),
            Span::styled(format!("{} verified", cons.verified_equivalences), Style::default().fg(NEON_GREEN)),
            Span::raw(format!(" · {} candidate/analogy", cons.candidate_equivalences)),
        ]),
        Line::from(vec![
            Span::styled("  Source Provenance:  ", Style::default().fg(NEON_YELLOW)),
            Span::styled(format!("{:.1}% verified/avail", cons.provenance_coverage_pct), Style::default().fg(NEON_CYAN)),
            Span::raw(format!(" ({} ok · {} unresolved)", cons.provenance_verified, cons.provenance_unresolved)),
        ]),
        Line::from(""),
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

// ── Scan tab ──────────────────────────────────────────────────────────
fn draw_scan(f: &mut Frame, app: &App, area: Rect) {
    let rows = Layout::default()
        .direction(Direction::Vertical)
        .constraints([Constraint::Length(4), Constraint::Min(5)])
        .split(area);

    // Summary strip
    let (total, complete, partial, pending) = match &app.scan {
        Some(sr) => (sr.entries.len(), sr.complete, sr.partial, sr.pending),
        None => (0, 0, 0, 0),
    };
    let pct = if total > 0 {
        (complete as f64) / (total as f64)
    } else {
        0.0
    };
    let gauge = Gauge::default()
        .block(fancy_block(
            &format!(
                " Corpus: {}   ✅ {}   ⚠ {}   ⬜ {} ",
                total, complete, partial, pending
            ),
            NEON_MAGENTA,
        ))
        .gauge_style(Style::default().fg(NEON_GREEN).bg(Color::Rgb(0x10, 0x00, 0x20)))
        .ratio(pct)
        .label(format!(
            "{:.1}% complete   ({}/{} papers)",
            pct * 100.0,
            complete,
            total
        ));
    f.render_widget(gauge, rows[0]);

    let items: Vec<ListItem> = app
        .scan
        .as_ref()
        .map(|sr| {
            sr.entries
                .iter()
                .map(|e| {
                    let (icon, col) = match e.status {
                        Status::Complete => ("✅", NEON_GREEN),
                        Status::Partial => ("⚠", NEON_YELLOW),
                        Status::NotStarted => ("⬜", DIM_GREY),
                    };
                    let model = e.model.clone().unwrap_or_default();
                    ListItem::new(Line::from(vec![
                        Span::styled(format!(" {}  ", icon), Style::default().fg(col)),
                        Span::styled(
                            truncate(&e.rel_path, 74),
                            Style::default().fg(Color::White),
                        ),
                        Span::styled(
                            format!("  {}", model),
                            Style::default().fg(NEON_CYAN),
                        ),
                    ]))
                })
                .collect()
        })
        .unwrap_or_default();

    let title = if app.scanning {
        " Scanning… "
    } else if items.is_empty() {
        " Press [S] to scan — then [Enter] to queue a paper "
    } else {
        " Papers  (↑/↓ navigate · PgUp/PgDn jump · Enter = select → Config) "
    };

    let list = List::new(items)
        .block(fancy_block(title, NEON_CYAN))
        .highlight_style(
            Style::default()
                .bg(Color::Rgb(0x20, 0x00, 0x30))
                .fg(NEON_YELLOW)
                .add_modifier(Modifier::BOLD),
        )
        .highlight_symbol("▶ ");
    let mut state = app.scan_state.clone();
    f.render_stateful_widget(list, rows[1], &mut state);
}

fn truncate(s: &str, n: usize) -> String {
    if s.chars().count() <= n {
        s.to_string()
    } else {
        let cut: String = s.chars().take(n - 1).collect();
        format!("{}…", cut)
    }
}

// ── Config tab ────────────────────────────────────────────────────────
fn draw_config(f: &mut Frame, app: &App, area: Rect) {
    let fields = [
        ConfigField::PapersDir,
        ConfigField::Backend,
        ConfigField::Model,
        ConfigField::CodeModel,
        ConfigField::Paper,
        ConfigField::Reprocess,
        ConfigField::Workers,
    ];
    let labels = [
        "papers_dir",
        "--backend",
        "--model",
        "--code-model",
        "--paper",
        "--reprocess",
        "--workers",
    ];

    let values = [
        app.cfg.papers_dir.clone(),
        app.cfg.backend.as_str().to_string(),
        if app.cfg.model_override.is_empty() {
            "(auto-select)".to_string()
        } else {
            app.cfg.model_override.clone()
        },
        if app.cfg.code_model_override.is_empty() {
            "(qwen3-coder:30b)".to_string()
        } else {
            app.cfg.code_model_override.clone()
        },
        if app.cfg.single_paper.is_empty() {
            "(all papers)".to_string()
        } else {
            app.cfg.single_paper.clone()
        },
        if app.cfg.reprocess.is_empty() {
            "(off)".to_string()
        } else {
            app.cfg.reprocess.clone()
        },
        app.cfg.workers.to_string(),
    ];
    let hints = [
        "text: type to edit",
        "←/→: toggle ollama ↔ openclaw",
        "text: type model name  or  [i] interactive picker",
        "text: type model name  or  [i] interactive picker (C++ sections)",
        "text: basename or relative path",
        "←/→: cycle off|summary|logic|cpp|diagrams|extras|all",
        "←/→: 1 – 8  (⚠ OOM if >1 with 30B models)",
    ];

    let lines: Vec<Line> = fields
        .iter()
        .enumerate()
        .flat_map(|(i, field)| {
            let selected = *field == app.field;
            let label_style = if selected {
                Style::default()
                    .fg(NEON_YELLOW)
                    .add_modifier(Modifier::BOLD)
            } else {
                Style::default().fg(NEON_CYAN)
            };
            let val_style = if selected {
                Style::default()
                    .fg(Color::White)
                    .bg(Color::Rgb(0x20, 0x00, 0x30))
            } else {
                Style::default().fg(Color::White)
            };
            let marker = if selected { "▶ " } else { "  " };
            vec![
                Line::from(vec![
                    Span::styled(marker, Style::default().fg(NEON_YELLOW)),
                    Span::styled(format!("{:<14}", labels[i]), label_style),
                    Span::raw("  "),
                    Span::styled(format!(" {} ", values[i]), val_style),
                ]),
                Line::from(vec![
                    Span::raw("                  "),
                    Span::styled(hints[i], Style::default().fg(DIM_GREY)),
                ]),
                Line::from(""),
            ]
        })
        .collect();

    let mut body = lines;
    body.push(Line::from(""));
    body.push(Line::from(Span::styled(
        "Press [Enter] to switch to Run tab · ↑/↓ select field · Tab switches panels",
        Style::default().fg(NEON_MAGENTA),
    )));

    let p = Paragraph::new(body)
        .wrap(Wrap { trim: false })
        .block(fancy_block(" Configuration ", NEON_MAGENTA));
    f.render_widget(p, area);
}

// ── Run tab ───────────────────────────────────────────────────────────
fn draw_run(f: &mut Frame, app: &App, area: Rect) {
    let rs = app.run.lock().unwrap();
    let instance_rows = app.instances.len().max(1) as u16;
    let rows = Layout::default()
        .direction(Direction::Vertical)
        .constraints([
            Constraint::Length(instance_rows + 3), // instance selector + papers_dir line + borders
            Constraint::Length(5),                 // status strip
            Constraint::Min(5),                     // log pane
        ])
        .split(area);

    // Instance selector panel
    let mut inst_lines: Vec<Line> = vec![Line::from(vec![
        Span::styled("papers_dir: ", Style::default().fg(NEON_CYAN)),
        Span::raw(app.cfg.papers_dir.clone()),
        Span::styled("   [D] edit in Config", Style::default().fg(DIM_GREY)),
    ])];
    if app.instances.is_empty() {
        inst_lines.push(Line::from(Span::styled(
            "(no pipeline instances detected — press L to launch, or F5 to re-scan for external ones)",
            Style::default().fg(DIM_GREY),
        )));
    } else {
        for (i, inst) in app.instances.iter().enumerate() {
            let marker = if i == app.selected_instance { "▶ " } else { "  " };
            let (state_txt, col) = match inst.state {
                InstanceState::Paused => ("PAUSED", NEON_MAGENTA),
                _ if inst.pending_stop.is_some() => ("STOPPING", NEON_ORANGE),
                _ if inst.is_own_child => ("RUNNING", NEON_YELLOW),
                _ => ("EXTERNAL", NEON_ORANGE),
            };
            inst_lines.push(Line::from(vec![
                Span::styled(marker, Style::default().fg(NEON_YELLOW)),
                Span::raw(format!("[{}] PID {:<7} {:<24} ", i, inst.pid, inst.script)),
                Span::styled(
                    state_txt,
                    Style::default().fg(col).add_modifier(Modifier::BOLD),
                ),
                Span::raw(if inst.is_own_child {
                    "  (own child)"
                } else {
                    "  (external)"
                }),
            ]));
        }
    }
    let inst_p = Paragraph::new(inst_lines).block(fancy_block(
        " Instances — [←/→] select · [S] stop · [X] force-kill · [P] pause · [R] resume · [Enter] restart · [D] edit dir ",
        NEON_CYAN,
    ));
    f.render_widget(inst_p, rows[0]);

    // Status strip
    let elapsed = rs
        .started
        .map(|t| t.elapsed().as_secs())
        .unwrap_or(0);
    let (h, m, s) = (elapsed / 3600, (elapsed / 60) % 60, elapsed % 60);
    let selected = app.instances.get(app.selected_instance);
    let state_col = if rs.finished {
        match rs.exit_code {
            Some(0) => NEON_GREEN,
            _ => Color::Red,
        }
    } else if let Some(inst) = selected {
        match inst.state {
            InstanceState::Paused => NEON_MAGENTA,
            _ if inst.pending_stop.is_some() => NEON_ORANGE,
            _ if inst.is_own_child => NEON_YELLOW,
            _ => NEON_ORANGE,
        }
    } else {
        DIM_GREY
    };
    let state_label = if rs.finished {
        match rs.exit_code {
            Some(0) => "FINISHED ✓".into(),
            Some(c) => format!("EXITED ({})", c),
            None => "EXITED".into(),
        }
    } else if let Some(inst) = selected {
        let tag = if inst.is_own_child { "own" } else { "external" };
        match inst.state {
            InstanceState::Paused => format!("PAUSED ({}, PID {})", tag, inst.pid),
            _ if inst.pending_stop.is_some() => format!("STOPPING ({}, PID {})", tag, inst.pid),
            _ => format!("RUNNING ({}, PID {})", tag, inst.pid),
        }
    } else {
        "IDLE".into()
    };

    let status_lines = vec![
        Line::from(vec![
            Span::styled(
                format!(" {} ", state_label),
                Style::default()
                    .fg(Color::Black)
                    .bg(state_col)
                    .add_modifier(Modifier::BOLD),
            ),
            Span::raw(format!("  ⏱  {:02}:{:02}:{:02}", h, m, s)),
            Span::raw(format!("   📄 done: {}", rs.papers_done)),
        ]),
        Line::from(vec![
            Span::styled("  paper:   ", Style::default().fg(NEON_CYAN)),
            Span::styled(
                rs.current_paper.clone(),
                Style::default().fg(Color::White).add_modifier(Modifier::BOLD),
            ),
        ]),
        Line::from(vec![
            Span::styled("  section: ", Style::default().fg(NEON_CYAN)),
            Span::styled(
                rs.current_section.clone(),
                Style::default().fg(NEON_MAGENTA),
            ),
        ]),
    ];
    let status_p = Paragraph::new(status_lines).block(fancy_block(
        " Status — [L] launch new · [c] clear · [↑/↓/PgUp/PgDn] scroll · [End] autoscroll ",
        NEON_MAGENTA,
    ));
    f.render_widget(status_p, rows[1]);

    // Log pane
    let log_area = rows[2];
    let inner_h = log_area.height.saturating_sub(2);
    let total = rs.log.len() as u16;
    let scroll = if rs.autoscroll {
        total.saturating_sub(inner_h)
    } else {
        rs.scroll.min(total.saturating_sub(1))
    };

    let visible: Vec<Line> = rs
        .log
        .iter()
        .skip(scroll as usize)
        .take(inner_h as usize)
        .map(|l| colourise_log_line(l))
        .collect();

    let log_p = Paragraph::new(visible).block(fancy_block(
        &format!(
            " Log  ({} lines  scroll={}/{}{}) ",
            total,
            scroll,
            total.saturating_sub(inner_h),
            if rs.autoscroll { "  AUTO" } else { "" }
        ),
        NEON_CYAN,
    ));
    f.render_widget(log_p, rows[2]);
}

fn colourise_log_line(l: &str) -> Line<'static> {
    let (col, modif) = if l.contains("❌") || l.contains("Error") || l.contains("error") {
        (Color::Red, Modifier::BOLD)
    } else if l.contains("✅") || l.contains("✓") || l.contains("🟢") {
        (NEON_GREEN, Modifier::empty())
    } else if l.contains("⚠") || l.contains("WARNING") {
        (NEON_YELLOW, Modifier::empty())
    } else if l.starts_with('$') {
        (NEON_MAGENTA, Modifier::BOLD)
    } else if l.contains("📄") || l.contains("📝") || l.contains("🔣") || l.contains("💻")
        || l.contains("📊") || l.contains("💡")
    {
        (NEON_CYAN, Modifier::BOLD)
    } else {
        (Color::White, Modifier::empty())
    };
    Line::from(Span::styled(
        l.to_string(),
        Style::default().fg(col).add_modifier(modif),
    ))
}

// ── Help tab ──────────────────────────────────────────────────────────
fn draw_help(f: &mut Frame, _app: &App, area: Rect) {
    let text = vec![
        Line::from(Span::styled(
            "Keybindings",
            Style::default().fg(NEON_GREEN).add_modifier(Modifier::BOLD),
        )),
        Line::from(""),
        Line::from(" Global"),
        kv("   Tab / Shift-Tab", "switch panels"),
        kv("   q   or  Ctrl-C ", "quit"),
        kv("   ?              ", "pop-up help overlay"),
        kv("   F5             ", "re-probe environment (Overview)"),
        Line::from(""),
        Line::from(" Scan panel"),
        kv("   s              ", "start recursive scan"),
        kv("   ↑/↓ · j/k      ", "navigate list"),
        kv("   PgUp/PgDn      ", "jump 20 rows"),
        kv("   Enter          ", "queue highlighted paper → Config"),
        Line::from(""),
        Line::from(" Config panel"),
        kv("   ↑/↓ · j/k      ", "next/prev field"),
        kv("   ←/→            ", "cycle value (backend · reprocess · workers)"),
        kv("   type / Backspace", "edit text fields"),
        kv("   i              ", "interactive model picker (--model / --code-model fields)"),
        kv("   Enter          ", "jump to Run"),
        Line::from(""),
        Line::from(" Run panel"),
        kv("   L              ", "launch a new paper_processor.py"),
        kv("   ←/→            ", "select an instance (own or external)"),
        kv("   S              ", "stop selected (SIGTERM, escalates to SIGKILL)"),
        kv("   X              ", "force-kill selected (SIGKILL immediately)"),
        kv("   P / R          ", "pause (SIGSTOP) / resume (SIGCONT) selected"),
        kv("   Enter          ", "restart selected (stop, then relaunch via Config)"),
        kv("   D              ", "jump to Config tab to edit papers_dir"),
        kv("   c              ", "clear log"),
        kv("   ↑/↓/PgUp/PgDn  ", "scroll log"),
        kv("   End            ", "re-enable autoscroll"),
        Line::from(""),
        Line::from(" Graphs panel"),
        kv("   ←/→            ", "select a Neo4j container"),
        kv("   B              ", "back up selected container (confirm required)"),
        kv("   R              ", "restore selected container from a snapshot (confirm required)"),
        kv("   Esc            ", "dismiss a finished backup/restore result"),
        Line::from(""),
        Line::from(" Intelligence panel (PGIS MCP)"),
        kv("   s / x / r      ", "start / stop / restart PGIS service"),
        kv("   h  or  F5      ", "check PGIS health & refresh live graph stats"),
        kv("   /              ", "enter scientific retrieval test query (Enter runs)"),
        kv("   c              ", "toggle Hermes Agent LAN client configuration"),
        Line::from(""),
        Line::from(" Consolidation panel (G2/G3/G4 Knowledge Consolidator)"),
        kv("   s / x / p      ", "start / stop / pause-or-resume consolidation daemon"),
        kv("   +/-  and  [/]  ", "adjust rate limit (papers/min) and backfill batch size"),
        kv("   a / u / e      ", "view Activity / Unresolved Concepts / Equivalences"),
        kv("   /  and  r/F5   ", "run formal mechanism query / refresh live coverage"),
        Line::from(""),
        Line::from(Span::styled(
            "Tips",
            Style::default().fg(NEON_ORANGE).add_modifier(Modifier::BOLD),
        )),
        Line::from("  • The pipeline is resumable — metadata.json tracks"),
        Line::from("    which sections completed. Kill anytime."),
        Line::from("  • On worlock, OLLAMA_MAX_LOADED_MODELS=1 forces a"),
        Line::from("    model reload between summary-model and code-model"),
        Line::from("    (~60s). Forcing a single --model avoids this."),
        Line::from("  • --workers > 1 will OOM with 30B models (22 GB"),
        Line::from("    total VRAM); safe only with small models."),
        Line::from("  • Scan uses the same slug logic as the Python — if"),
        Line::from("    slugs drift, the scan status may miss completions."),
    ];
    let p = Paragraph::new(text)
        .wrap(Wrap { trim: false })
        .block(fancy_block(" Help ", NEON_CYAN));
    f.render_widget(p, area);
}

fn kv(k: &str, v: &str) -> Line<'static> {
    Line::from(vec![
        Span::styled(k.to_string(), Style::default().fg(NEON_YELLOW)),
        Span::raw("  "),
        Span::styled(v.to_string(), Style::default().fg(Color::White)),
    ])
}

fn draw_model_picker(f: &mut Frame, app: &App, area: Rect) {
    let list_data: &[ModelEntry] = if app.show_model_picker {
        KNOWN_GOOD_MODELS
    } else {
        KNOWN_GOOD_CODE_MODELS
    };
    let title = if app.show_model_picker {
        " Main Model — ↑/↓ · Enter select · Esc cancel "
    } else {
        " C++ / Code Model — ↑/↓ · Enter select · Esc cancel "
    };

    let h = (list_data.len() as u16 + 2).min(area.height.saturating_sub(4));
    let w = 100.min(area.width.saturating_sub(4));
    let x = area.x + (area.width.saturating_sub(w)) / 2;
    let y = area.y + (area.height.saturating_sub(h)) / 2;
    let r = Rect::new(x, y, w, h);
    f.render_widget(Clear, r);

    let items: Vec<ListItem> = list_data
        .iter()
        .enumerate()
        .map(|(i, m)| {
            ListItem::new(Line::from(vec![
                Span::raw(format!("  {:2}  ", i + 1)),
                Span::styled(format!("{:<36}", m.name), Style::default().fg(NEON_CYAN)),
                Span::raw("  "),
                Span::styled(format!("{:<8}", m.vram), Style::default().fg(NEON_GREEN)),
                Span::raw("  "),
                Span::styled(m.role, Style::default().fg(DIM_GREY)),
            ]))
        })
        .collect();

    let list = List::new(items)
        .block(fancy_block(title, NEON_MAGENTA))
        .highlight_style(
            Style::default()
                .fg(NEON_YELLOW)
                .add_modifier(Modifier::BOLD),
        )
        .highlight_symbol("▶ ");

    let mut state = ListState::default();
    state.select(Some(app.picker_idx));
    f.render_stateful_widget(list, r, &mut state);
}

fn draw_restore_picker(f: &mut Frame, app: &App, area: Rect) {
    let title = " Restore from snapshot — ↑/↓ · Enter select · Esc cancel ";
    let h = (app.restore_candidates.len() as u16 + 2).min(area.height.saturating_sub(4));
    let w = 80.min(area.width.saturating_sub(4));
    let x = area.x + (area.width.saturating_sub(w)) / 2;
    let y = area.y + (area.height.saturating_sub(h)) / 2;
    let r = Rect::new(x, y, w, h);
    f.render_widget(Clear, r);

    let items: Vec<ListItem> = app
        .restore_candidates
        .iter()
        .map(|e| {
            let name = e
                .path
                .file_name()
                .map(|n| n.to_string_lossy().to_string())
                .unwrap_or_default();
            ListItem::new(Line::from(vec![
                Span::styled(format!("{:<42}", name), Style::default().fg(NEON_CYAN)),
                Span::raw("  "),
                Span::styled(format!("{:>8}", human_bytes(e.size_bytes)), Style::default().fg(NEON_GREEN)),
                Span::raw("  "),
                Span::styled(human_ago(e.modified), Style::default().fg(DIM_GREY)),
            ]))
        })
        .collect();

    let list = List::new(items)
        .block(fancy_block(title, NEON_MAGENTA))
        .highlight_style(Style::default().fg(NEON_YELLOW).add_modifier(Modifier::BOLD))
        .highlight_symbol("▶ ");

    let mut state = ListState::default();
    state.select(Some(app.picker_idx));
    f.render_stateful_widget(list, r, &mut state);
}

fn draw_confirm_overlay(f: &mut Frame, confirm: &PendingConfirm, area: Rect) {
    let (title, col, lines): (&str, Color, Vec<Line>) = match confirm {
        PendingConfirm::Backup { container, .. } => (
            " Confirm backup ",
            NEON_YELLOW,
            vec![
                Line::from(format!("Back up {}?", container)),
                Line::from(""),
                Line::from("This briefly stops the container to take a native"),
                Line::from("neo4j-admin dump, then restarts it."),
                Line::from(""),
                Line::from(Span::styled(
                    "[Y] confirm      [any other key] cancel",
                    Style::default().add_modifier(Modifier::BOLD),
                )),
            ],
        ),
        PendingConfirm::Restore {
            container,
            dump_path,
            ..
        } => (
            " ⚠ Confirm restore ",
            Color::Red,
            vec![
                Line::from(Span::styled(
                    format!("Restore {} from:", container),
                    Style::default().add_modifier(Modifier::BOLD),
                )),
                Line::from(format!(
                    "  {}",
                    dump_path
                        .file_name()
                        .map(|n| n.to_string_lossy().to_string())
                        .unwrap_or_default()
                )),
                Line::from(""),
                Line::from(Span::styled(
                    "This OVERWRITES the container's current data.",
                    Style::default().fg(Color::Red),
                )),
                Line::from(""),
                Line::from(Span::styled(
                    "[Y] confirm      [any other key] cancel",
                    Style::default().add_modifier(Modifier::BOLD),
                )),
            ],
        ),
    };

    let w = 56.min(area.width.saturating_sub(4));
    let h = (lines.len() as u16 + 2).min(area.height.saturating_sub(4));
    let x = area.x + (area.width.saturating_sub(w)) / 2;
    let y = area.y + (area.height.saturating_sub(h)) / 2;
    let r = Rect::new(x, y, w, h);
    f.render_widget(Clear, r);
    let p = Paragraph::new(lines)
        .wrap(Wrap { trim: false })
        .block(fancy_block(title, col));
    f.render_widget(p, r);
}

fn draw_help_overlay(f: &mut Frame, area: Rect) {
    let w = 60.min(area.width.saturating_sub(4));
    let h = 16.min(area.height.saturating_sub(4));
    let x = area.x + (area.width.saturating_sub(w)) / 2;
    let y = area.y + (area.height.saturating_sub(h)) / 2;
    let r = Rect::new(x, y, w, h);
    f.render_widget(Clear, r);
    let lines = vec![
        Line::from(Span::styled(
            "paper-wizard — quick keys",
            Style::default().fg(NEON_GREEN).add_modifier(Modifier::BOLD),
        )),
        Line::from(""),
        kv("  Tab / Shift-Tab", "switch panels"),
        kv("  q              ", "quit"),
        kv("  F5             ", "re-probe environment"),
        kv("  s              ", "scan (Scan panel)"),
        kv("  i              ", "interactive model picker (Config → --model / --code-model)"),
        kv("  L              ", "launch (Run panel)"),
        kv("  ←/→ S/X/P/R    ", "select/stop/kill/pause/resume instance (Run panel)"),
        kv("  Enter          ", "restart selected instance (Run panel)"),
        kv("  D              ", "edit papers_dir (Run panel)"),
        kv("  ←/→ B/R        ", "select container / backup / restore (Graphs panel)"),
        Line::from(""),
        Line::from(Span::styled(
            "Press any key to dismiss.",
            Style::default().fg(DIM_GREY),
        )),
    ];
    let p = Paragraph::new(lines)
        .alignment(Alignment::Left)
        .block(fancy_block(" Help ", NEON_MAGENTA));
    f.render_widget(p, r);
}

fn fancy_block(title: &str, col: Color) -> Block<'static> {
    Block::default()
        .borders(Borders::ALL)
        .border_type(BorderType::Rounded)
        .border_style(Style::default().fg(col))
        .title(Span::styled(
            title.to_string(),
            Style::default().fg(col).add_modifier(Modifier::BOLD),
        ))
}
