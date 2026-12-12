#!/usr/bin/env -S ./.venv/bin/python
"""
paper_processor.py — OpenClaw / Ollama AI-ML Paper Processing Pipeline
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
For each PDF in the target directory, produces:
  01_summary.md          — Comprehensive paper summary
  02_symbolic_logic.md   — Core insights in formal symbolic logic
  03_cpp_examples.md     — C++20/23 implementations of key algorithms
  diagrams/              — 6+ Graphviz DOT + rendered SVG (neon/black)
  04_extras.md           — Open questions, connections, critical assessment
  metadata.json          — Audit trail (model, hash, timestamps, strategy)

Usage:
  python paper_processor.py                               # all papers, ollama backend
  python paper_processor.py --backend openclaw            # use OpenClaw agent CLI
  python paper_processor.py --model deepseek-r1:14b      # force a model
  python paper_processor.py --paper "attention.pdf"      # single paper
  python paper_processor.py --list                        # show status table
  python paper_processor.py --reprocess diagrams         # redo one section
  python paper_processor.py --workers 2                  # parallel (VRAM permitting)
  python paper_processor.py --override                   # evict loaded models, restart if stuck
"""

import argparse
import functools
import hashlib
import json
import os
import signal
import sqlite3
import subprocess
import sys
import textwrap
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

# ── Third-party imports ────────────────────────────────────────────────────
try:
    import pymupdf  # noqa: F401  (availability probe; OCR/extraction uses it via ocr_fallback)
except ImportError:
    sys.exit(
        "❌  pymupdf not installed.\n    Fix: pip install pymupdf --break-system-packages"
    )

try:
    import requests
except ImportError:
    sys.exit(
        "❌  requests not installed.\n    Fix: pip install requests --break-system-packages"
    )

# Local-first OCR fallback for scanned / image-only PDFs (optional at runtime).
import paper_store
from ocr_fallback import (
    DEFAULT_DPI,
    DEFAULT_LANG,
    DEFAULT_MIN_CHARS,
    extract_pages_with_ocr,
)
from paper_core.chunking import build_chunks
from paper_core.chunking import map_reduce_chunks as _core_map_reduce
from paper_core.diagrams import ensure_neon_black, parse_diagrams, render_dot
from paper_core.prompts import DIAGRAM_PROMPT, PROMPTS

# Per-document OCR rasterisation budget (caps blast radius on huge scanned
# books). Pages beyond this fall back to native text; 0 disables the cap.
DEFAULT_OCR_MAX_PAGES = 40


# ══════════════════════════════════════════════════════════════════════════════
# GRACEFUL SHUTDOWN
# ══════════════════════════════════════════════════════════════════════════════
_shutdown = threading.Event()
_sync_lock = threading.Lock()


def _install_signal_handlers() -> None:
    def _handler(signum, frame):
        if _shutdown.is_set():
            print("\n  🚨  Forced exit requested — stopping immediately!")
            os._exit(1)
        print(
            "\n\n  ⚡  Shutdown requested — finishing current section then stopping …"
        )
        print("      (Press Ctrl+C again to force exit immediately)")
        _shutdown.set()

    signal.signal(signal.SIGINT, _handler)
    signal.signal(signal.SIGTERM, _handler)


class _ShutdownRequested(Exception):
    """Raised when _shutdown fires during a blocking LLM call or map-reduce loop."""


# ══════════════════════════════════════════════════════════════════════════════
# HARDWARE CONTEXT
# RTX 3080  → 10 240 MiB VRAM   (GPU 0, display attached)
# RTX 3060  → 12 288 MiB VRAM   (GPU 1)
# Total     →  ~22 GB  (Ollama auto-spans with CUDA_VISIBLE_DEVICES or its own scheduler)
# RAM       → 128 GB   (no OOM concern for CPU offload)
# ══════════════════════════════════════════════════════════════════════════════

# Models in approximate VRAM-fit order (dual-GPU first, then single-GPU)
MODEL_TIERS = {
    # ── Dual-GPU tier  (~18–20 GB) ──────────────────────────────────────
    "xl_quality": "gemma4:26b-a4b-it-q4_K_M",  # MoE a4b (~17 GB); swapped from nemotron-3-nano-30b 2026-06-11
    "xl_reason": "deepseek-r1:32b",  # Strong chain-of-thought
    "xl_code": "qwen3-coder:30b",  # Best for C++ sections
    # ── Mid tier  (~14–17 GB) ───────────────────────────────────────────
    "mid_code": "devstral:24b",  # Good code, fits dual-GPU
    "mid_reason": "deepseek-r1:14b-qwen-distill-q8_0",  # Q8 fidelity at 14B
    # ── Single-GPU tier  (≤12 GB, fits on 3060) ─────────────────────────
    "single": "deepseek-r1:14b",  # Reliable, 9 GB
    "single_code": "qwen3:14b",  # Code tasks, ~9 GB (swapped from qwen2.5-coder:14b 2026-06-11)
    # ── Fast fallback  (≤6 GB) ──────────────────────────────────────────
    "fast": "deepseek-r1:8b",  # 5 GB, very quick
}

# Page-count → primary model mapping
TIER_BY_PAGES: list[tuple[int, str]] = [
    (8, "fast"),  # tiny paper / abstract
    (18, "single"),  # short paper
    (35, "xl_quality"),  # standard conference paper
    (200, "xl_quality"),  # long paper — chunking handles context overflow
    # >200 pages (books/theses): route to the lighter 14B tier. The 30B model
    # with a near-max context overflows VRAM → CPU fallback (~12-core grind,
    # 25+ min/section); the smaller model keeps its KV cache resident on-GPU.
    (999, "single"),  # very large book → lighter model, stays GPU-resident
]

# Model for the C++ section. Reuse the xl_quality prose model (gemma4) rather
# than a separate code-specialised model: for the common case (standard papers,
# where gemma4 is already the prose model) this keeps a SINGLE model resident,
# so the C++ section runs on the warm, fully-VRAM-resident model with no second
# load — no eviction, no CPU-offloaded layers, no VRAM churn. gemma4:26b handles
# code well enough for the extracted C++ examples. (Was qwen3:14b; before that
# qwen2.5-coder:14b. The separate-coder approach forced a 2nd model into ~26 GB
# total VRAM, OOM-ing the runner until capped via num_gpu — now moot.)
CODE_MODEL = MODEL_TIERS["xl_quality"]

# Per-model GPU layer caps (Ollama options.num_gpu) for any model that should be
# bounded when co-resident with a larger one. Empty by default: with prose and
# code sharing one model there is no second model to cap. Add an entry
# {"<model>": <n_layers>} to force a smaller GPU footprint (0 = pure CPU).
MODEL_GPU_LAYERS = {}

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")

# Curated list of known-good models for the interactive selector (-s flag).
# Ordered by preference: best/largest first, fast fallback last.
# (model_name, vram_label, role_label, is_default)
KNOWN_GOOD_MODELS: list[tuple] = [
    ("gemma4:26b-a4b-it-q4_K_M", "~17 GB", "xl_quality — current default", True),
    ("nemotron-3-nano-30b-small:latest", "~24 GB", "xl_quality — text-only alt", False),
    ("deepseek-r1:32b", "~19 GB", "xl_reason — chain-of-thought", False),
    ("deepseek-r1:14b-qwen-distill-q8_0", "~15 GB", "mid_reason — Q8 fidelity", False),
    ("devstral:24b", "~14 GB", "mid_code — code + text", False),
    ("qwen3.6:35b", "~23 GB", "xl — strong general reasoning", False),
    ("deepseek-r1:14b", "~9 GB", "single — reliable, 9 GB", False),
    ("gpt-oss:20b", "~13 GB", "text-only alternative", False),
    ("deepseek-r1:8b", "~5 GB", "fast — quick fallback", False),
]

# Curated code-specialist models for the C++ section selector (-c flag).
KNOWN_GOOD_CODE_MODELS: list[tuple] = [
    ("qwen3-coder:30b", "~18 GB", "xl_code — current default, best C++", True),
    ("devstral:24b", "~14 GB", "mid_code — strong code, lower VRAM", False),
    ("qwen2.5-coder:14b-base-q6_K", "~12 GB", "single — Q6 fidelity", False),
    ("qwen2.5-coder:14b", "~9 GB", "single — reliable, single-GPU", False),
    ("deepseek-coder-v2:16b", "~9 GB", "single — fast alternative", False),
    ("qwen2.5-coder:7b", "~5 GB", "fast — quick fallback", False),
]


# ══════════════════════════════════════════════════════════════════════════════
# OLLAMA GPU PROVISIONER  (--override mode)
# ══════════════════════════════════════════════════════════════════════════════


def _ollama_get_loaded() -> list[str]:
    """Return names of models currently resident in VRAM via /api/ps."""
    try:
        r = requests.get(f"{OLLAMA_URL}/api/ps", timeout=5)
        r.raise_for_status()
        return [m["name"] for m in r.json().get("models", [])]
    except Exception:
        return []


def _ollama_evict(model: str) -> bool:
    """Ask Ollama to unload a model immediately (keep_alive=0)."""
    try:
        r = requests.post(
            f"{OLLAMA_URL}/api/generate",
            json={"model": model, "keep_alive": 0},
            timeout=20,
        )
        return r.status_code == 200
    except Exception:
        return False


def _ollama_wait_clean(timeout: int = 30, interval: float = 2.0) -> bool:
    """Poll /api/ps until no models are loaded or timeout expires."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _ollama_get_loaded():
            return True
        time.sleep(interval)
    return False


def _ollama_restart_service() -> bool:
    """Restart the ollama systemd service and wait for it to come back online."""
    print("  🔄  Restarting ollama service …")
    try:
        r = subprocess.run(
            ["sudo", "systemctl", "restart", "ollama"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if r.returncode != 0:
            print(f"  ⚠️   systemctl restart failed: {r.stderr.strip()}")
            return False
    except Exception as exc:
        print(f"  ❌  Could not restart ollama: {exc}")
        return False

    print("  ⏳  Waiting for Ollama to come back up …", end="", flush=True)
    deadline = time.time() + 45
    while time.time() < deadline:
        time.sleep(2)
        try:
            r = requests.get(f"{OLLAMA_URL}/api/tags", timeout=3)
            if r.status_code == 200:
                print(" up!")
                return True
        except Exception:
            pass
        print(".", end="", flush=True)
    print(" timed out")
    return False


def provision_ollama(verbose: bool = False) -> bool:
    """
    Aggressively free GPU VRAM before processing starts.

    Escalation ladder:
      1. Evict every loaded model via keep_alive=0 generate requests.
      2. If any model is still loaded after 20 s, restart the ollama service.
      3. Verify clean state; warn but do not abort if it cannot be confirmed.

    Returns True when Ollama is up and VRAM appears free (or after best effort).
    """
    print("\n  🎯  Override: provisioning Ollama for exclusive GPU use …")

    loaded = _ollama_get_loaded()
    if not loaded:
        print("  ✓   No models currently loaded — GPU is free")
        return True

    # Level 1: graceful eviction via keep_alive=0
    print(f"  ⚡  Evicting {len(loaded)} loaded model(s): {', '.join(loaded)}")
    for model in loaded:
        print(f"       → {model} …", end="", flush=True)
        ok = _ollama_evict(model)
        print(" ✓" if ok else " ✗")

    if _ollama_wait_clean(timeout=20):
        print("  ✅  All models evicted — GPU is free\n")
        return True

    # Level 2: force a service restart
    remaining = _ollama_get_loaded()
    print(
        f"  ⚠️   {len(remaining)} model(s) still loaded — escalating to service restart"
    )
    if not _ollama_restart_service():
        print("  ⚠️   Service restart failed — proceeding anyway\n")
        return False

    if _ollama_wait_clean(timeout=15):
        print("  ✅  Ollama restarted clean\n")
        return True

    print("  ⚠️   Could not confirm clean VRAM — proceeding anyway\n")
    return False


# ══════════════════════════════════════════════════════════════════════════════
# PROMPTS (shared single source of truth in paper_core/)
# ══════════════════════════════════════════════════════════════════════════════
# Imported from paper_core at top of module.


# ══════════════════════════════════════════════════════════════════════════════
# STORAGE — per-paper metadata/sections/diagrams live in the shared SQLite
# database (paper_store.py), not in per-paper output folders.
# ══════════════════════════════════════════════════════════════════════════════
ALL_SECTIONS = paper_store.ALL_SECTIONS


# ══════════════════════════════════════════════════════════════════════════════
# BACKEND  (Ollama direct API  or  OpenClaw agent CLI)
# ══════════════════════════════════════════════════════════════════════════════
class Backend:
    """
    Thin abstraction over LLM backends.
    Ollama  → POST /api/generate  (reliable, full model control)
    OpenClaw → `openclaw agent --message "..."` subprocess
               (model selection via OPENCLAW_MODEL env var or pre-configured gateway)
    """

    def __init__(self, name: str, default_model: str):
        self.name = name
        self.default_model = default_model

    def call(
        self,
        prompt: str,
        model: str | None = None,
        ctx_tokens: int = 32768,
    ) -> str:
        m = model or self.default_model
        if self.name == "ollama":
            return self._call_ollama(prompt, m, ctx_tokens)
        return self._call_openclaw(prompt, m)

    # ── Ollama ────────────────────────────────────────────────────────────
    def _call_ollama(self, prompt: str, model: str, ctx: int) -> str:
        url = f"{OLLAMA_URL}/api/generate"
        options = {
            "num_ctx": ctx,
            "temperature": 0.20,
            "top_p": 0.90,
            "repeat_penalty": 1.10,
        }
        if model in MODEL_GPU_LAYERS:
            options["num_gpu"] = MODEL_GPU_LAYERS[model]
        payload = {
            "model": model,
            "prompt": prompt,
            "stream": True,  # Enable streaming for interruptibility
            "options": options,
        }
        for attempt in range(1, 3):
            if _shutdown.is_set():
                return ""

            try:
                r = requests.post(url, json=payload, timeout=1200, stream=True)
                if not r.ok:
                    try:
                        body = r.json().get("error", r.text[:200])
                    except Exception:
                        body = r.text[:200]
                    raise RuntimeError(
                        f"Ollama HTTP {r.status_code} (model={model}): {body}"
                    )

                full_response = []
                for line in r.iter_lines():
                    if _shutdown.is_set():
                        r.close()
                        raise _ShutdownRequested()
                    if line:
                        data = json.loads(line)
                        if "response" in data:
                            full_response.append(data["response"])
                        if data.get("done"):
                            break
                return "".join(full_response).strip()

            except requests.exceptions.ConnectionError:
                sys.exit(
                    f"❌  Cannot reach Ollama at {OLLAMA_URL}\n"
                    "    Is `ollama serve` running?"
                )
            except requests.exceptions.Timeout as exc:
                if attempt == 1 and not _shutdown.is_set():
                    print(
                        f"     ⏱  Ollama timed out — restarting and retrying (model={model}) …"
                    )
                    _ollama_restart_service()
                    continue
                raise RuntimeError(f"Ollama error (model={model}): {exc}") from exc
            except (_ShutdownRequested, RuntimeError):
                raise
            except Exception as exc:
                raise RuntimeError(f"Ollama error (model={model}): {exc}") from exc

    # ── OpenClaw ──────────────────────────────────────────────────────────
    def _call_openclaw(self, prompt: str, model: str) -> str:
        """
        Calls:  openclaw agent --agent main --message "<prompt>"
        Routes via the gateway and uses the agent's configured default model
        (set in ~/.openclaw/openclaw.json). OPENCLAW_MODEL is exported for
        builds that honour it, but the gateway path ignores per-call overrides
        unless the caller is authorised — so per-page-count routing is a
        no-op here. To restore per-call model selection, switch to
        `openclaw agent --local --agent main --model <model> --message <p>`.
        """
        env = os.environ.copy()
        env["OPENCLAW_MODEL"] = model  # no-op against the gateway path

        cmd = ["openclaw", "agent", "--agent", "main", "--message", prompt]

        try:
            # Using Popen + poll for interruptibility
            with subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
            ) as proc:
                deadline = time.time() + 1200
                while proc.poll() is None:
                    if _shutdown.is_set():
                        proc.terminate()
                        try:
                            proc.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                        return ""
                    if time.time() > deadline:
                        proc.kill()
                        raise RuntimeError("OpenClaw agent timed out (>20 min)")
                    time.sleep(1.0)

                stdout, stderr = proc.communicate()
                if proc.returncode != 0:
                    raise RuntimeError(
                        f"openclaw agent exited {proc.returncode}: {stderr.strip() or '(no stderr)'}"
                    )

                output = stdout.strip()
                if not output:
                    raise RuntimeError("openclaw agent returned empty response")
                return output

        except FileNotFoundError:
            sys.exit("❌  `openclaw` not found in PATH.")
        except Exception as exc:
            if isinstance(exc, RuntimeError):
                raise
            raise RuntimeError(f"OpenClaw error: {exc}") from exc


# ══════════════════════════════════════════════════════════════════════════════
# PDF  UTILITIES
# ══════════════════════════════════════════════════════════════════════════════
def extract_pages(pdf_path: Path) -> list[str]:
    """Return list of non-empty page texts (back-compat: no OCR, native only)."""
    pages, _ = extract_pages_with_ocr(pdf_path, mode="never")
    return pages


def select_model(page_count: int, user_override: str | None) -> str:
    if user_override:
        return user_override
    for threshold, tier_key in TIER_BY_PAGES:
        if page_count <= threshold:
            return MODEL_TIERS[tier_key]
    return MODEL_TIERS["xl_quality"]


def list_ollama_models() -> list[tuple[str, str]]:
    """Every model in Ollama's local library as (name, vram_label), name-sorted."""
    r = requests.get(f"{OLLAMA_URL}/api/tags", timeout=10)
    r.raise_for_status()
    out = [
        (m["name"], f"~{m.get('size', 0) / 1e9:.1f} GB")
        for m in r.json().get("models", [])
    ]
    return sorted(out, key=lambda x: x[0].lower())


def prompt_model_selection_tui(
    models: list[tuple[str, str]],
    title: str = "Select model",
    default_name: str | None = None,
) -> str | None:
    """Full-screen curses picker over `models` [(name, vram_label), …].

    ↑/↓ (or k/j) scroll, Enter selects, q/Esc cancels. Returns the chosen model
    name, or None if cancelled / no TTY / curses unavailable — callers fall back
    to the numbered menu.
    """
    if not (sys.stdin.isatty() and sys.stdout.isatty()) or not models:
        return None
    try:
        import curses
    except ImportError:
        return None

    chosen: dict = {"name": None}

    def _ui(stdscr) -> None:
        curses.curs_set(0)
        idx = next((i for i, (n, _) in enumerate(models) if n == default_name), 0)
        top = 0
        while True:
            stdscr.erase()
            h, w = stdscr.getmaxyx()
            body_h = max(1, h - 4)  # rows reserved for header(2) + footer(1) + pad
            # keep cursor visible
            if idx < top:
                top = idx
            elif idx >= top + body_h:
                top = idx - body_h + 1
            header = f"  {title} — {len(models)} local Ollama models"
            cols = f"  {'Model':<48} Size"
            stdscr.addnstr(0, 0, header, w - 1, curses.A_BOLD)
            stdscr.addnstr(1, 0, cols, w - 1, curses.A_DIM)
            for row in range(body_h):
                m = top + row
                if m >= len(models):
                    break
                name, vram = models[m]
                line = f"  {name:<48} {vram}"
                attr = curses.A_REVERSE if m == idx else curses.A_NORMAL
                stdscr.addnstr(2 + row, 0, line.ljust(w - 1)[: w - 1], w - 1, attr)
            footer = "  ↑/↓ move · Enter select · q cancel"
            stdscr.addnstr(h - 1, 0, footer, w - 1, curses.A_DIM)
            stdscr.refresh()

            k = stdscr.getch()
            # ESC may begin an arrow sequence (ESC [ A/B/H/F/5~/6~) on terminals
            # where keypad translation doesn't fire — disambiguate from a bare
            # ESC (cancel) by peeking with a short non-blocking read.
            if k == 27:
                stdscr.nodelay(True)
                b1 = stdscr.getch()
                b2 = stdscr.getch()
                b3 = stdscr.getch()
                stdscr.nodelay(False)
                if b1 == -1:  # bare ESC → cancel
                    return
                if b1 == ord("["):
                    if b2 == ord("A"):
                        k = curses.KEY_UP
                    elif b2 == ord("B"):
                        k = curses.KEY_DOWN
                    elif b2 == ord("H"):
                        k = curses.KEY_HOME
                    elif b2 == ord("F"):
                        k = curses.KEY_END
                    elif b2 == ord("5") and b3 == ord("~"):
                        k = curses.KEY_PPAGE
                    elif b2 == ord("6") and b3 == ord("~"):
                        k = curses.KEY_NPAGE
                    else:
                        continue
                else:
                    continue

            if k in (curses.KEY_UP, ord("k")):
                idx = max(0, idx - 1)
            elif k in (curses.KEY_DOWN, ord("j")):
                idx = min(len(models) - 1, idx + 1)
            elif k == curses.KEY_HOME:
                idx = 0
            elif k == curses.KEY_END:
                idx = len(models) - 1
            elif k == curses.KEY_NPAGE:
                idx = min(len(models) - 1, idx + body_h)
            elif k == curses.KEY_PPAGE:
                idx = max(0, idx - body_h)
            elif k in (curses.KEY_ENTER, 10, 13):
                chosen["name"] = models[idx][0]
                return
            elif k == ord("q"):
                return

    try:
        curses.wrapper(_ui)
    except Exception:
        return None
    if chosen["name"]:
        print(f"  → {chosen['name']}\n")
    return chosen["name"]


def prompt_model_selection(models: list[tuple] | None = None) -> str:
    """Numbered menu of known-good models. Returns the chosen model string."""
    if models is None:
        models = KNOWN_GOOD_MODELS
    print("\n  Known-good models — select for this run:")
    print(f"  {'#':<4} {'Model':<47} {'VRAM':<9} Role")
    print(f"  {'─' * 80}")
    for i, (name, vram, role, is_default) in enumerate(models, 1):
        marker = "  ◀" if is_default else ""
        print(f"  {i:<4} {name:<47} {vram:<9} {role}{marker}")
    print()
    default_idx = next(i for i, (_, _, _, d) in enumerate(models, 1) if d)
    while True:
        try:
            raw = input(f"  Enter number [{default_idx}]: ").strip()
            idx = int(raw) if raw else default_idx
            if 1 <= idx <= len(models):
                chosen = models[idx - 1][0]
                print(f"  → {chosen}\n")
                return chosen
        except (ValueError, EOFError):
            pass
        print(f"  Please enter 1–{len(models)}")


def map_reduce_chunks(
    chunks: list[str],
    backend: Backend,
    model: str,
) -> str:
    """Delegate map-reduce chunking to paper_core with graceful shutdown hook."""
    return _core_map_reduce(
        chunks,
        backend,
        model,
        should_stop=_shutdown.is_set,
        on_stop_exc=_ShutdownRequested,
    )


# ══════════════════════════════════════════════════════════════════════════════
# PAPER  PROCESSOR
# ══════════════════════════════════════════════════════════════════════════════
class PaperProcessor:
    def __init__(
        self,
        papers_dir: Path,
        backend: Backend,
        db_path: Path,
        forced_model: str | None = None,
        forced_code_model: str | None = None,
        reprocess: str | None = None,
        verbose: bool = False,
        ocr_mode: str = "auto",
        ocr_min_chars: int = DEFAULT_MIN_CHARS,
        ocr_dpi: int = DEFAULT_DPI,
        ocr_lang: str = DEFAULT_LANG,
        ocr_max_pages: int | None = None,
    ):
        self.papers_dir = papers_dir
        # Opened per-process() call, not stored/shared — sqlite3.Connection
        # objects aren't safe to use across threads, and --workers > 1 runs
        # process() from a ThreadPoolExecutor. WAL mode makes many short-lived
        # connections against the same file cheap and safe.
        self.db_path = db_path
        self.backend = backend
        self.forced_model = forced_model
        self.forced_code_model = forced_code_model
        self.reprocess = reprocess  # section name or "all"
        self.verbose = verbose
        self.ocr_mode = ocr_mode
        self.ocr_min_chars = ocr_min_chars
        self.ocr_dpi = ocr_dpi
        self.ocr_lang = ocr_lang
        self.ocr_max_pages = ocr_max_pages

    # ── Utilities ─────────────────────────────────────────────────────────
    def _format_md(self, heading: str, body: str) -> str:
        return f"# {heading}\n\n{body}\n"

    def _tag_prompt(self, task_prompt: str, context: str) -> str:
        """Wrap paper context in XML tags for cleaner prompt structure."""
        return f"{task_prompt}\n\n<paper>\n{context}\n</paper>"

    # ── Main entry ────────────────────────────────────────────────────────
    def process(self, pdf_path: Path) -> None:
        conn = paper_store.connect(self.db_path)
        try:
            # Cheap skip-check keyed by pdf_path (no hashing / file read
            # needed) — same "trust the path, not the content" semantics the
            # old slug-based _processed/<slug>/metadata.json lookup already had.
            record = paper_store.load_paper_by_pdf_path(conn, str(pdf_path))

            if (
                record is not None
                and ALL_SECTIONS.issubset(set(record.sections_completed))
                and self.reprocess is None
            ):
                print(f"  ⏭   {pdf_path.name}  (all sections complete)")
                return

            print(f"\n{'─' * 64}")
            print(f"  📄  {pdf_path.name}")

            # ── Extract & chunk ───────────────────────────────────────────
            # Hash first so the OCR cache key is stable across re-runs.
            paper_hash = hashlib.sha256(pdf_path.read_bytes()).hexdigest()[:16]

            if self.reprocess:
                paper_store.clear_section(conn, paper_hash, self.reprocess)

            pages, ocr_stats = extract_pages_with_ocr(
                pdf_path,
                mode=self.ocr_mode,
                min_chars=self.ocr_min_chars,
                dpi=self.ocr_dpi,
                lang=self.ocr_lang,
                max_ocr_pages=self.ocr_max_pages,
                paper_hash=paper_hash,
                cache_reader=functools.partial(
                    paper_store.get_cached_ocr_page, conn, paper_hash
                ),
                cache_writer=functools.partial(
                    paper_store.put_cached_ocr_page, conn, paper_hash
                ),
            )
            page_count = len(pages)
            model = select_model(page_count, self.forced_model)
            code_model = self.forced_code_model or self.forced_model or CODE_MODEL

            chunks = build_chunks(pages)
            strategy = (
                f"single-pass ({page_count} pages)"
                if len(chunks) == 1
                else f"sliding-window ({len(chunks)} chunks, {page_count} pages)"
            )

            print(f"     pages={page_count}  chunks={len(chunks)}")
            if ocr_stats.ocr_used or ocr_stats.cached_pages:
                print(f"     ocr={ocr_stats.summary()}")
            print(f"     model={model}")
            print(f"     code_model={code_model}")
            print(f"     strategy={strategy}")

            # Re-check by content hash, not just by pdf_path: this exact PDF
            # may already have a row from a different corpus/papers_dir
            # (paper_hash is a global identity — that's the point of the
            # consolidated DB). Every write below persists immediately, so
            # there's no in-memory checkpoint to lose on interrupt.
            by_hash = paper_store.load_paper(conn, paper_hash)
            if by_hash is not None:
                completed: list[str] = list(by_hash.sections_completed)
            else:
                completed = list(record.sections_completed) if record else []

            paper_store.upsert_paper_meta(
                conn,
                paper_hash,
                pdf_path.name,
                str(pdf_path),
                page_count,
                strategy,
                model,
                code_model,
            )

            def _should_run(section: str) -> bool:
                if self.reprocess in (section, "all"):
                    return True
                return section not in completed

            def _shutting_down() -> bool:
                if _shutdown.is_set():
                    print(f"     ⚡  Stopped — {len(completed)} section(s) saved")
                    return True
                return False

            # Condense multi-chunk papers to a manageable context string
            try:
                context = map_reduce_chunks(chunks, self.backend, model)
            except _ShutdownRequested:
                print(
                    f"     ⚡  Stopped during map-reduce — {len(completed)} section(s) saved"
                )
                return

            # Cap to ~45k chars (~11k tokens) — fits inside the 16k-ctx window with
            # room for the prompt + output, so the KV cache stays small and on-GPU.
            # (Was 90k/~22k tokens, which overflowed 16k ctx → oversized KV → OOM.)
            capped = context[:45_000]

            # ── 1. Summary ────────────────────────────────────────────────
            if _should_run("summary"):
                if _shutting_down():
                    return
                print("     📝  Summary …")
                try:
                    out = self.backend.call(
                        self._tag_prompt(PROMPTS["summary"], capped), model
                    )
                except _ShutdownRequested:
                    print(
                        f"     ⚡  Interrupted mid-section — {len(completed)} section(s) saved"
                    )
                    return
                paper_store.write_section(
                    conn, paper_hash, "summary", self._format_md("Summary", out)
                )
                if "summary" not in completed:
                    completed.append("summary")
                print("         ✓")

            # ── 2. Symbolic Logic ─────────────────────────────────────────
            if _should_run("logic"):
                if _shutting_down():
                    return
                print("     🔣  Symbolic logic …")
                try:
                    out = self.backend.call(
                        self._tag_prompt(PROMPTS["logic"], capped), model
                    )
                except _ShutdownRequested:
                    print(
                        f"     ⚡  Interrupted mid-section — {len(completed)} section(s) saved"
                    )
                    return
                paper_store.write_section(
                    conn,
                    paper_hash,
                    "logic",
                    self._format_md("Symbolic Logic Formulation", out),
                )
                if "logic" not in completed:
                    completed.append("logic")
                print("         ✓")

            # ── 3. C++ Examples ───────────────────────────────────────────
            if _should_run("cpp"):
                if _shutting_down():
                    return
                print(f"     💻  C++ examples  (model: {code_model}) …")
                try:
                    out = self.backend.call(
                        self._tag_prompt(PROMPTS["cpp"], capped), code_model
                    )
                except _ShutdownRequested:
                    print(
                        f"     ⚡  Interrupted mid-section — {len(completed)} section(s) saved"
                    )
                    return
                paper_store.write_section(
                    conn,
                    paper_hash,
                    "cpp",
                    self._format_md("C++ Implementation Examples", out),
                )
                if "cpp" not in completed:
                    completed.append("cpp")
                print("         ✓")

            # ── 4. Graphviz Diagrams ──────────────────────────────────────
            if _should_run("diagrams"):
                if _shutting_down():
                    return
                print("     📊  Graphviz diagrams …")
                try:
                    raw = self.backend.call(
                        self._tag_prompt(DIAGRAM_PROMPT, capped[:30_000]),
                        model,
                        ctx_tokens=32768,
                    )
                except _ShutdownRequested:
                    print(
                        f"     ⚡  Interrupted mid-section — {len(completed)} section(s) saved"
                    )
                    return
                diagrams = parse_diagrams(raw)

                if not diagrams:
                    # Save raw output so the user can inspect / manually
                    # extract DOT. Existing diagrams (if any, from a prior
                    # successful run) are left untouched — only a real
                    # reparse purges them.
                    paper_store.write_diagrams_raw_output(conn, paper_hash, raw)
                    print(
                        f"     ⚠️   No diagrams parsed from LLM output.\n"
                        f"          Raw output saved to the database (paper_hash={paper_hash}).\n"
                        f"          Tip: re-run with --reprocess diagrams after inspecting output."
                    )
                else:
                    diagram_rows: list[tuple[str, str, str | None]] = []
                    for idx, (title, dot_src) in enumerate(diagrams, 1):
                        dot_src = ensure_neon_black(dot_src)
                        svg_content = render_dot(dot_src)
                        status = (
                            "✓"
                            if svg_content is not None
                            else "✗ (dot saved, SVG render failed)"
                        )
                        print(f"       {idx}. {title:<45} {status}")
                        diagram_rows.append((title, dot_src, svg_content))
                    paper_store.replace_diagrams(conn, paper_hash, diagram_rows)

                if "diagrams" not in completed:
                    completed.append("diagrams")
                paper_store.mark_section_complete(conn, paper_hash, "diagrams")

            # ── 5. Extras ─────────────────────────────────────────────────
            if _should_run("extras"):
                if _shutting_down():
                    return
                print("     💡  Extras / critical analysis …")
                try:
                    out = self.backend.call(
                        self._tag_prompt(PROMPTS["extras"], capped), model
                    )
                except _ShutdownRequested:
                    print(
                        f"     ⚡  Interrupted mid-section — {len(completed)} section(s) saved"
                    )
                    return
                paper_store.write_section(
                    conn,
                    paper_hash,
                    "extras",
                    self._format_md("Additional Insights", out),
                )
                if "extras" not in completed:
                    completed.append("extras")
                print("         ✓")

            print(f"     ✅  Stored — paper_hash={paper_hash}")
        finally:
            conn.close()


# ══════════════════════════════════════════════════════════════════════════════
# CLI
# ══════════════════════════════════════════════════════════════════════════════
def list_status(papers_dir: Path, conn: sqlite3.Connection):
    pdfs = sorted(p for p in papers_dir.rglob("*.pdf") if "_processed" not in p.parts)
    if not pdfs:
        print(f"  No PDFs found in {papers_dir}")
        return

    print(f"\n  {'Paper':<60}  {'Status'}")
    print(f"  {'─' * 60}  {'─' * 30}")
    for pdf in pdfs:
        record = paper_store.load_paper_by_pdf_path(conn, str(pdf))

        if record is None:
            status = "⬜  not started"
        elif ALL_SECTIONS.issubset(set(record.sections_completed)):
            status = f"✅  complete  [{record.model_used}]"
        else:
            missing = ALL_SECTIONS - set(record.sections_completed)
            status = f"⚠️   partial — missing: {', '.join(sorted(missing))}"

        rel = pdf.relative_to(papers_dir).as_posix()
        name = rel[:58] + "…" if len(rel) > 58 else rel
        print(f"  {name:<60}  {status}")
    print()


def health_check_ollama():
    try:
        r = requests.get(f"{OLLAMA_URL}/api/tags", timeout=5)
        r.raise_for_status()
        models = [m["name"] for m in r.json().get("models", [])]
        print(f"  🟢  Ollama reachable at {OLLAMA_URL}")
        print(f"       {len(models)} models available")
        return True
    except Exception as exc:
        print(f"  ❌  Cannot reach Ollama at {OLLAMA_URL}: {exc}")
        return False


def check_required_models(models: list[str]) -> None:
    """Exit with pull instructions if any model is absent from Ollama's local library.

    Prevents auto-download hangs: missing models trigger a silent pull on first
    generate request, which can exceed the 1200s timeout and cascade to all
    subsequent papers (OLLAMA_NUM_PARALLEL=1 queues them behind the stuck request).
    """
    try:
        r = requests.get(f"{OLLAMA_URL}/api/tags", timeout=10)
        r.raise_for_status()
        available = {m["name"] for m in r.json().get("models", [])}
    except Exception:
        return  # health_check_ollama already reported unreachable Ollama
    missing = [m for m in models if m not in available]
    if missing:
        sys.exit(
            "❌  Required models not found locally — pull them first to avoid "
            "auto-download timeouts:\n"
            + "\n".join(f"    ollama pull {m}" for m in missing)
        )


def health_check_openclaw():
    try:
        r = subprocess.run(
            ["openclaw", "health"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if r.returncode == 0:
            print("  🟢  OpenClaw gateway healthy")
            return True
        print(f"  ⚠️   openclaw health returned {r.returncode}: {r.stderr.strip()}")
        return False
    except FileNotFoundError:
        print("  ❌  `openclaw` not found in PATH")
        return False


def _sync_to_neo4j(db_path: str | None = None):
    """Checks if Neo4j is listening on Port 7687 and runs the importer script to auto-sync."""
    if not _sync_lock.acquire(blocking=False):
        return
    try:
        import socket
        import subprocess

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.5)
            if s.connect_ex(("localhost", 7687)) == 0:
                print("\n  🔄 Syncing processed results to Neo4j graph database...")
                cmd = [sys.executable, "neo4j_viz/neo4j_importer.py"]
                if db_path:
                    cmd.append(db_path)
                subprocess.run(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
                print("  ✅ Neo4j database sync complete!")
    except Exception:
        pass
    finally:
        _sync_lock.release()


def _periodic_sync_worker(db_path: str | None = None, interval: int = 300):
    """Background thread worker to periodically trigger database synchronization."""
    # Sleep 15 seconds initially to let the first paper get some processing headstart
    for _ in range(15):
        if _shutdown.is_set():
            return
        time.sleep(1)

    while not _shutdown.is_set():
        _sync_to_neo4j(db_path)

        # Non-blocking sleep responsive to shutdown event
        for _ in range(interval):
            if _shutdown.is_set():
                break
            time.sleep(1)


def main():
    ap = argparse.ArgumentParser(
        prog="paper_processor",
        description="🦞  OpenClaw / Ollama  AI-ML Paper Processing Pipeline",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=textwrap.dedent("""\
            Output is stored per paper in a shared SQLite database (not a
            per-paper folder tree) — metadata, the 4 markdown sections, and
            diagram DOT+SVG content all live as rows keyed by paper_hash.
            Default location: /mnt/nvme_staging/paper_processor_data/papers.db
            (override via --db-path or the PAPER_PROCESSOR_DB env var).

            Model auto-selection by page count (use -s to pick interactively):
              ≤ 8  pages  →  deepseek-r1:8b      (~5 GB)
              ≤ 18 pages  →  deepseek-r1:14b     (~9 GB)
              > 18 pages  →  gemma4:26b-a4b-it-q4_K_M (~17 GB, dual-GPU)
              C++ section →  same as prose model  (gemma4 for ≥35-page papers)
              -s / --select-model  →  scrollable curses list of ALL local Ollama
                                      models (↑/↓ + Enter; falls back to a
                                      numbered known-good menu without a TTY)
        """),
    )
    ap.add_argument(
        "papers_dir",
        nargs="?",
        default=os.path.join(os.path.expanduser("~"), "Documents", "AI-ML_Papers"),
        help="Directory containing PDF papers (default: ~/Documents/AI-ML_Papers)",
    )
    ap.add_argument(
        "--backend",
        choices=["ollama", "openclaw"],
        default="ollama",
        help="LLM backend: 'ollama' (direct API) or 'openclaw' (agent CLI) [default: ollama]",
    )
    ap.add_argument(
        "--model",
        default=None,
        metavar="MODEL",
        help="Force a specific model for all sections (overrides auto-selection)",
    )
    ap.add_argument(
        "--paper",
        default=None,
        metavar="FILENAME",
        help="Process a single paper by filename (e.g. 'attention.pdf')",
    )
    ap.add_argument(
        "--workers",
        type=int,
        default=1,
        metavar="N",
        help="Parallel paper workers — keep at 1 unless papers are small (VRAM limit)",
    )
    ap.add_argument(
        "--list",
        action="store_true",
        help="Show processing status for all papers and exit",
    )
    ap.add_argument(
        "--reprocess",
        default=None,
        choices=["summary", "logic", "cpp", "diagrams", "extras", "all"],
        metavar="SECTION",
        help="Re-run a specific section: summary|logic|cpp|diagrams|extras|all",
    )
    ap.add_argument(
        "--override",
        action="store_true",
        help=(
            "Aggressively provision GPU before processing: evict all loaded "
            "Ollama models (keep_alive=0), and restart the ollama service if "
            "any model is still resident after eviction."
        ),
    )
    ap.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="Extra debug output",
    )
    ap.add_argument(
        "--select-model",
        "-s",
        action="store_true",
        help="Interactively choose the model (scrollable TUI over all local Ollama models) before processing (overrides auto-selection by page count)",
    )
    ap.add_argument(
        "--code-model",
        default=None,
        metavar="MODEL",
        help="Force a specific model for C++ sections only (overrides CODE_MODEL default)",
    )
    ap.add_argument(
        "--select-code-model",
        "-c",
        action="store_true",
        help="Interactively choose the C++ section model before processing",
    )
    ap.add_argument(
        "--ocr",
        choices=["auto", "always", "never"],
        default="auto",
        metavar="MODE",
        help="OCR fallback for scanned PDFs: auto (OCR low-text pages), "
        "always (OCR every page), never (disable) [default: auto]",
    )
    ap.add_argument(
        "--ocr-min-chars",
        type=int,
        default=DEFAULT_MIN_CHARS,
        metavar="N",
        help=f"Pages with fewer than N native chars are OCR'd in auto mode "
        f"[default: {DEFAULT_MIN_CHARS}]",
    )
    ap.add_argument(
        "--ocr-dpi",
        type=int,
        default=DEFAULT_DPI,
        metavar="DPI",
        help=f"Rasterisation DPI passed to Tesseract [default: {DEFAULT_DPI}]",
    )
    ap.add_argument(
        "--ocr-lang",
        default=DEFAULT_LANG,
        metavar="LANG",
        help=f"Tesseract language pack(s), e.g. 'eng' or 'eng+deu' [default: {DEFAULT_LANG}]",
    )
    ap.add_argument(
        "--ocr-max-pages",
        type=int,
        default=DEFAULT_OCR_MAX_PAGES,
        metavar="N",
        help="Cap fresh OCR rasterisations per document; further low-text pages "
        "fall back to native text (cached pages are free). 0 = unlimited "
        f"[default: {DEFAULT_OCR_MAX_PAGES}]",
    )
    ap.add_argument(
        "--db-path",
        default=None,
        metavar="PATH",
        help="Path to the shared SQLite database. Overrides the PAPER_PROCESSOR_DB "
        f"env var and the default ({paper_store.DEFAULT_DB_PATH}).",
    )
    args = ap.parse_args()

    if args.workers < 1:
        ap.error("--workers must be >= 1")

    papers_dir = Path(args.papers_dir)
    if not papers_dir.exists():
        sys.exit(f"❌  Directory not found: {papers_dir}")

    db_path = paper_store.resolve_db_path(args.db_path)

    # ── List mode ──────────────────────────────────────────────────────────
    if args.list:
        list_status(papers_dir, paper_store.connect(db_path))
        return

    _install_signal_handlers()

    # ── Health check ───────────────────────────────────────────────────────
    print("\n  🦞  OpenClaw Paper Processor")
    print(f"  {'─' * 40}")
    ok = health_check_ollama() if args.backend == "ollama" else health_check_openclaw()
    if not ok:
        sys.exit(1)

    if args.backend == "ollama":
        models_to_check = (
            [args.model]
            if args.model
            else list(
                dict.fromkeys([MODEL_TIERS[k] for _, k in TIER_BY_PAGES] + [CODE_MODEL])
            )
        )
        check_required_models(models_to_check)

    if args.override and args.backend == "ollama":
        provision_ollama(verbose=args.verbose)

    def _choose_model(default_name, curated):
        """Prefer the curses TUI over ALL local models; fall back to numbered menu."""
        try:
            all_models = list_ollama_models()
        except Exception:
            all_models = []
        if all_models:
            picked = prompt_model_selection_tui(
                all_models, "Select model", default_name
            )
            if picked:
                return picked
        return prompt_model_selection(curated)  # fallback: numbered curated menu

    if args.select_model and not args.model:
        if sys.stdin.isatty():
            args.model = _choose_model(MODEL_TIERS["xl_quality"], KNOWN_GOOD_MODELS)
        else:
            print("[warn] --select-model ignored (stdin is not a TTY)", file=sys.stderr)

    if args.select_code_model and not args.code_model:
        if sys.stdin.isatty():
            print("  C++ / code section model:")
            args.code_model = _choose_model(CODE_MODEL, KNOWN_GOOD_CODE_MODELS)
        else:
            print(
                "[warn] --select-code-model ignored (stdin is not a TTY)",
                file=sys.stderr,
            )

    default_model = args.model or MODEL_TIERS["xl_quality"]
    backend = Backend(args.backend, default_model)

    print(f"  Backend   : {args.backend}")
    print(f"  Database  : {db_path}")
    print(f"  Default   : {default_model}")
    if args.reprocess:
        print(f"  Reprocess : {args.reprocess}")

    # ── Build file list ────────────────────────────────────────────────────
    if args.paper:
        target = papers_dir / args.paper
        if not target.exists():
            # Fallback: search recursively by basename
            matches = [p for p in papers_dir.rglob(args.paper) if p.is_file()]
            if len(matches) == 1:
                target = matches[0]
            elif len(matches) > 1:
                sys.exit(
                    f"❌  Ambiguous --paper '{args.paper}' — {len(matches)} matches:\n    "
                    + "\n    ".join(
                        str(m.relative_to(papers_dir)) for m in matches[:10]
                    )
                )
            else:
                sys.exit(f"❌  File not found: {target}")
        pdfs = [target]
    else:
        pdfs = sorted(
            p for p in papers_dir.rglob("*.pdf") if "_processed" not in p.parts
        )
        if not pdfs:
            sys.exit(f"❌  No PDF files found in {papers_dir}")

    print(f"  Papers    : {len(pdfs)}")
    print()

    processor = PaperProcessor(
        papers_dir=papers_dir,
        backend=backend,
        db_path=db_path,
        forced_model=args.model,
        forced_code_model=args.code_model,
        reprocess=args.reprocess,
        verbose=args.verbose,
        ocr_mode=args.ocr,
        ocr_min_chars=args.ocr_min_chars,
        ocr_dpi=args.ocr_dpi,
        ocr_lang=args.ocr_lang,
        ocr_max_pages=args.ocr_max_pages or None,  # 0 → unlimited
    )

    # ── Spawn periodic database sync background thread ───────────────────────
    sync_thread = threading.Thread(
        target=_periodic_sync_worker,
        args=(str(db_path), 300),  # sync every 5 minutes / 300 seconds
        daemon=True,
    )
    sync_thread.start()

    # ── Process ────────────────────────────────────────────────────────────
    errors: list[str] = []

    if args.workers > 1:
        print(f"  ⚡ Parallel mode: {args.workers} workers")
        print("  ⚠️   Ensure models fit in VRAM when running concurrently!\n")
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = {pool.submit(processor.process, pdf): pdf for pdf in pdfs}
            remaining = set(futures)
            while remaining:
                done, remaining = wait(
                    remaining, timeout=2.0, return_when=FIRST_COMPLETED
                )
                for fut in done:
                    pdf = futures[fut]
                    try:
                        fut.result()
                    except _ShutdownRequested:
                        pass
                    except Exception as exc:
                        msg = f"{pdf.name}: {exc}"
                        errors.append(msg)
                        print(f"  ❌  {msg}")
                        if "timed out" in str(exc).lower():
                            print(
                                "  🔄  Timeout detected — restarting Ollama to unblock next paper …"
                            )
                            _ollama_restart_service()
                if _shutdown.is_set():
                    print(f"  ⚡  Cancelling {len(remaining)} pending paper(s) …")
                    for f in remaining:
                        f.cancel()
                    break
    else:
        for pdf in pdfs:
            if _shutdown.is_set():
                print(
                    f"  ⚡  Shutdown — skipping remaining {len(pdfs) - pdfs.index(pdf)} paper(s)"
                )
                break
            try:
                processor.process(pdf)
            except _ShutdownRequested:
                break
            except Exception as exc:
                msg = f"{pdf.name}: {exc}"
                errors.append(msg)
                print(f"  ❌  {msg}")
                if "timed out" in str(exc).lower():
                    print(
                        "  🔄  Timeout detected — restarting Ollama to unblock next paper …"
                    )
                    _ollama_restart_service()

    # Auto-sync results to Neo4j Graph DB if it is running
    _sync_to_neo4j(str(db_path))

    # ── Summary ────────────────────────────────────────────────────────────
    print(f"\n{'═' * 64}")
    succeeded = len(pdfs) - len(errors)
    print(f"  ✅  {succeeded}/{len(pdfs)} papers processed successfully")
    if errors:
        print(f"  ❌  {len(errors)} error(s):")
        for e in errors:
            print(f"       • {e}")
    print(f"{'═' * 64}\n")


if __name__ == "__main__":
    main()
