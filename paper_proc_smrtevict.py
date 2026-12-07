#!/usr/bin/env -S ./.venv/bin/python
"""
paper_processor.py — OpenClaw / Ollama AI-ML Paper Processing Pipeline
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
For each PDF in the target directory, produces:
  01_summary.md          — Comprehensive paper summary
  02_symbolic_logic.md   — Core insights in formal symbolic logic
  03_cpp_examples.md     — C++20/23 implementations of key algorithms
  diagrams/              — 6+ Graphviz DOT + rendered SVG (neon/black)
  04_extras.md            — Open questions, connections, critical assessment
  metadata.json          — Audit trail (model, hash, timestamps, strategy)

Usage:
  python paper_processor.py                               # prompt/reuse saved target dir, ollama backend
  python paper_processor.py --backend openclaw            # use OpenClaw agent CLI
  python paper_processor.py --model qwen3.6:35b           # force a model
  python paper_processor.py --paper "attention.pdf"      # single paper
  python paper_processor.py --list                        # show status table
  python paper_processor.py --reprocess diagrams         # redo one section
  python paper_processor.py --workers 2                  # parallel (VRAM permitting)
  python paper_processor.py --override                   # evict loaded models, restart if stuck
"""

import argparse
import hashlib
import json
import os
import re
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
    import pymupdf as fitz  # also used directly by _quick_page_count() below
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
import functools

import paper_store
from ocr_fallback import (
    DEFAULT_DPI,
    DEFAULT_LANG,
    DEFAULT_MIN_CHARS,
    extract_pages_with_ocr,
)

# Per-document OCR rasterisation budget (caps blast radius on huge scanned
# books). Pages beyond this fall back to native text; 0 disables the cap.
DEFAULT_OCR_MAX_PAGES = 40

# Batch tier-sort pre-scan: on very large directories (thousands of PDFs),
# probing every file's page count via _quick_page_count() before sorting can
# itself take real wall-clock time (slow disks, network mounts, huge scanned
# books). SORT_PROBE_SAMPLE_SIZE files are timed up front and extrapolated
# to estimate total scan cost; if that estimate exceeds
# SORT_PROBE_BUDGET_SECONDS, --sort-batch=auto (the default) skips or prompts
# instead of silently stalling startup. See _estimate_sort_cost().
SORT_PROBE_SAMPLE_SIZE = 50
SORT_PROBE_BUDGET_SECONDS = 5.0


# ══════════════════════════════════════════════════════════════════════════════
# GRACEFUL SHUTDOWN
# ══════════════════════════════════════════════════════════════════════════════
_shutdown = threading.Event()
# Separate locks so the fast node-sync and slow relationship-sync never block
# each other — a 900s relationship pass holding one shared lock would silently
# starve node syncing (and thus new-paper visibility in the graph) for its
# entire duration.
_node_sync_lock = threading.Lock()
_relationship_sync_lock = threading.Lock()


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
# RTX 5080  → 16 303 MiB VRAM   (CUDA0, confirmed via nvidia-smi 2026-08-15)
# RTX 3080  → 10 240 MiB VRAM   (CUDA1, unchanged from original pre-swap spec)
# Total     →  26 543 MiB (~25.9 GB) raw nameplate; Ollama's own internal
#              fit accounting runs ~450-1000 MiB lower per device (expected
#              driver/OS reservation, not an error — see load-log figures
#              elsewhere in this file, which reflect Ollama's view).
# Desktop overhead → ~469 MiB permanently unavailable to Ollama regardless
#              of card totals: 53 MiB Xorg on CUDA0, ~416 MiB Xorg + misc
#              desktop processes on CUDA1 (confirmed via nvidia-smi
#              Processes table, 2026-08-15). Realistic usable pool is closer
#              to ~25.4 GB than the raw 25.9 GB nameplate sum.
# RAM       → 128 GB   (no OOM concern for CPU offload)
#
# 2026-08-15: CUDA1 confirmed via nvidia-smi as an RTX 3080 (10 240 MiB,
# exactly matching this block's original pre-swap figure) — that card never
# moved. CUDA0 is now an RTX 5080 (16 303 MiB), replacing the prior RTX 3060
# (12 288 MiB) entirely. Confirmed real via nvidia-smi output, not a driver
# enumeration artifact.
# ══════════════════════════════════════════════════════════════════════════════

# Models restricted to just two for now (2026-08-06): gemma4 as the default
# lighter/faster prose model, xl_reason as the heavier strong-reasoning model
# for long/complex papers. All other tiers retired until re-enabled.
#
# 2026-08-15: xl_reason swapped nemotron3:33b → qwen3.6:35b. Benchmark
# comparison (MMLU-Pro, GPQA Diamond, LiveCodeBench v6, AIME) showed plain
# nemotron3-nano actually underperforming gemma4:26b-a4b-it on the exact
# axes that matter for this pipeline's tasks — the tier wasn't earning its
# "reasoning" position. qwen3.6:35b-a3b beats BOTH gemma4 and nemotron3 on
# those same benchmarks (85.2% MMLU-Pro / 86.0% GPQA / 92.7% AIME vs.
# gemma4's 82.6% / 82.3% / 88.3%), is Apache-2.0 licensed, and is also MoE
# (~3B active of 36B total — comparable inference speed class to gemma4's
# ~3.8B active, not a dense-model slowdown). See KNOWN_GOOD_MODELS /
# MODEL_GPU_LAYERS below for what still needs re-measuring on this specific
# hardware post-swap.
MODEL_TIERS = {
    "xl_quality": "gemma4:26b-a4b-it-q4_K_M",  # MoE a4b (~17 GB) — default, fast
    "xl_reason": "qwen3.6:35b",  # MoE a3b (~22 GB) — stronger reasoning, replaces nemotron3
}

# Page-count → primary model mapping (2-way split across the two active models)
TIER_BY_PAGES: list[tuple[int, str]] = [
    (35, "xl_quality"),  # short-to-standard paper — fast, lighter model
    (200, "xl_reason"),  # long paper — chunked context benefits from stronger reasoning
    # >200 pages (books/theses): route back to the lighter model. This
    # threshold and the fallback rationale were originally tuned around
    # nemotron3:33b's specific VRAM/context overflow behavior (near-max
    # context spilling to CPU, ~12-core grind, 25+ min/section) and have NOT
    # yet been re-measured for qwen3.6:35b. The general principle — route
    # huge books back to the always-GPU-resident lighter model rather than
    # risk CPU-offload thrash on the heavier tier — is sound regardless of
    # which model sits in xl_reason, but the exact 200-page cutoff is
    # inherited, not re-validated. Re-check with a real >200-page PDF and
    # `curl -s localhost:11434/api/ps` before trusting this boundary at scale.
    (999, "xl_quality"),  # very large book → lighter model, stays GPU-resident
]

# Fallback/suggested code model, used only as the interactive -c picker's
# default cursor position and pre-flight-check target when --code-model is
# explicitly passed. It is NOT used as a silent per-paper default any more —
# see PaperProcessor.process(): each paper's C++ section now reuses whichever
# model that paper already selected (by page-count tier or --model), so a
# paper never switches models mid-run. Confirmed 2026-08-12 (see claude_creations
# var-crash-investigation session): silently defaulting code_model to a fixed
# constant caused two extra evict/reload cycles per paper whenever the paper's
# tier model differed from this constant (e.g. every 36-200 page paper routed
# to the xl_reason model still switched to gemma4 for cpp, then back to
# xl_reason for diagrams). gemma4:26b handles code well enough when it IS the
# selected model. (Was qwen3:14b; before that qwen2.5-coder:14b — the
# separate-coder approach forced a 2nd model into ~26 GB total VRAM, OOM-ing
# the runner until capped via num_gpu — now moot.) xl_reason itself was
# nemotron3:33b through 2026-08-14, swapped to qwen3.6:35b on 2026-08-15
# after benchmark comparison showed nemotron3-nano underperforming gemma4
# on MMLU-Pro/GPQA/LiveCodeBench — qwen3.6:35b beats both models on those axes.
CODE_MODEL = MODEL_TIERS["xl_quality"]

# Per-model GPU layer caps (Ollama options.num_gpu) for any model that should be
# bounded when co-resident with a larger one, or just to relieve VRAM pressure.
# Add an entry {"<model>": <n_layers>} to force a smaller GPU footprint
# (0 = pure CPU). With unset num_gpu, Ollama auto-fills VRAM before spilling
# to CPU. Verify with `curl -s localhost:11434/api/ps` (size vs size_vram)
# and `nvidia-smi` after a real load before assuming this stays empty forever.
#
# 2026-08-15: measured via Ollama's own load log — qwen3.6:35b (Q4_K_M,
# 21.45 GiB file) offloaded 42/42 layers to GPU with ZERO CPU spillover
# (272.81 MiB on CUDA_Host is rounding noise, not a real offload). Confirmed
# fit: 22,108 MiB projected device usage against 24,615 MiB free on the
# current RTX 5080 + RTX 3080 pool, ~2.4 GB headroom, fit computed in 0.52s.
# No cap needed — better GPU residency than nemotron3:33b ever achieved
# (which needed a manual 32-layer cap to reach only ~82%). Leave empty
# unless a future quant or context-length change pushes it past the pool.
#
# 2026-08-19, dellt3600 dev box (Quadro P4000 8GB + GTX 1060 6GB, ~13.7GB
# free combined — NOT the RTX 5080/3080 box above): tried forcing
# gpt-oss:20b (24 layers, ~13.2GB file) fully onto GPU here via num_gpu=24
# since neither production tier model fits this box and gpt-oss:20b was
# picked as the --model override. Do NOT add an entry for it — tested and
# reverted:
#   - Ollama's own auto-fit at this pipeline's real num_ctx=32768 put only
#     68.6% of weights on GPU (size_vram 9.15GB / size 13.34GB) and left it
#     catastrophically slow — a single "hi" prompt didn't finish inside a
#     300s timeout (gpt-oss is MoE; CPU-offloaded expert routing is far
#     worse than a dense model's CPU spillover).
#   - Forcing num_gpu=24 at Ollama's default num_ctx=4096 (NOT this
#     pipeline's real context) did reach 88% residency and ran fast
#     (~31 tok/s), but at the pipeline's actual num_ctx=32768 the same
#     num_gpu=24 hard-crashes: cudaMalloc failed: out of memory allocating
#     the KV-cache buffer. The ~13.2GB weight file leaves under 500MB of
#     headroom in the ~13.7GB pool — not enough for a 32K-context KV cache
#     on top of full weight residency, so num_gpu=24 is unsafe as a
#     standing config for real runs on this box.
#   - This is a hardware VRAM ceiling, not a config problem: at this
#     pipeline's real context length, gpt-oss:20b cannot be made both fully
#     GPU-resident and fast on this specific 14GB two-card pool. A smaller
#     num_ctx (would need pipeline-level per-model context support, not
#     just this dict) or a smaller model are the only ways out, not a
#     bigger num_gpu.
MODEL_GPU_LAYERS = {}

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")

# Curated list of known-good models for the interactive selector (-s flag).
# Restricted to just the two active models for now (2026-08-06; xl_reason
# swapped nemotron3:33b → qwen3.6:35b on 2026-08-15 — see MODEL_TIERS comment).
# VRAM figures: gemma4 estimated, qwen3.6 confirmed via load log (21.45 GiB
# file, ~21.6 GB / 22,108 MiB actual device usage, 2026-08-15).
# (model_name, vram_label, role_label, is_default)
KNOWN_GOOD_MODELS: list[tuple] = [
    ("gemma4:26b-a4b-it-q4_K_M", "~17 GB", "xl_quality — current default", True),
    ("qwen3.6:35b", "~21.6 GB", "xl_reason — chain-of-thought", False),
]

# Curated code-specialist models for the C++ section selector (-c flag).
# Restricted to just the two active models for now (2026-08-06); gemma4
# remains the default per CODE_MODEL below.
KNOWN_GOOD_CODE_MODELS: list[tuple] = [
    (
        "gemma4:26b-a4b-it-q4_K_M",
        "~17 GB",
        "xl_quality — current default, reused prose model",
        True,
    ),
    ("qwen3.6:35b", "~21.6 GB", "xl_reason — chain-of-thought alt", False),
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


# gemma4 (~17 GB, uncapped, 100% GPU) and qwen3.6:35b (confirmed 2026-08-15
# via Ollama's own load log: 21.45 GiB file, ~21.6 GB / 22,108 MiB projected
# device usage, 42/42 layers on GPU, zero real CPU spillover) together need
# ~38.6 GB — still well past the current ~25.7 GB combined pool (RTX 5080 +
# RTX 3080, ~24.6 GB observed free), even after the GPU upgrade from the
# prior RTX 3080/RTX 3060 pair. The two models structurally cannot coexist
# in VRAM at the same time regardless of which specific hardware pair is
# installed — only the margin changed, not the conclusion.
# Confirmed 2026-08-12 (see claude_creations var-crash-investigation
# session): every tier switch was previously left to Ollama's own
# fail-then-evict-all-and-retry fallback, which works but does so via a
# noisy burst of failed cudaMalloc allocations (and, historically, a
# multi-GB core dump) on every single switch. Evict the outgoing tier's
# model proactively instead, so the incoming model's first load attempt
# actually has room and never needs to fail first.
INCOMPATIBLE_MODELS = set(MODEL_TIERS.values())


def _ensure_model_exclusive(model: str) -> None:
    """Evict any other large-tier model before switching to `model`."""
    for loaded in _ollama_get_loaded():
        if loaded != model and loaded in INCOMPATIBLE_MODELS:
            print(f"     🔁  Evicting {loaded} to make room for {model} …")
            _ollama_evict(loaded)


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
# PROMPTS
# ══════════════════════════════════════════════════════════════════════════════
PROMPTS = {
    "summary": textwrap.dedent("""\
        Write a comprehensive, well-structured scientific summary of this document.
        Start with a brief Bibliographic Identity header (only fields present in the source; mark missing fields as 'not_present_in_source'):
          - Canonical Title, Authors, Publication Date, DOI / arXiv ID, Venue, Document Type (research_paper | survey_or_review | technical_specification | supplementary_or_slides | news_or_digest | unknown).
        Your summary must cover ALL of the following (mark any category genuinely absent from the source as 'Not present in source' rather than fabricating):
          1. Motivation & Problem Statement — what scientific gap does this address?
          2. Core Methodology & Formal Mechanisms — how does the approach work, including governing assumptions and constraints?
          3. Key Contributions — what is genuinely novel?
          4. Experimental Setup, Baselines & Quantitative Results — benchmarks, datasets, metrics, numbers, and any negative findings.
          5. Limitations & Failure Modes — where does the approach break down or fail?
          6. Significance — how does this advance the field?
        Be thorough and precise. Use section headers."""),
    "logic": textwrap.dedent("""\
        Refactor the document's core scientific content using rigorous symbolic logic and formal notation.
        Preserve strict epistemic accuracy: do NOT label programming conventions, empirical trends, or speculative claims as proven theorems.
        Structure your response as:

        ## 1. Core Definitions & Notation
        Define all entities, sets, variables, domains/codomains, units/dimensions, and functions with formal notation (∈, ⊂, →, ℝⁿ, etc.)

        ## 2. Key Theorems, Propositions & Assumptions
        State the paper's central claims as formal propositions with ∀, ∃, →, ↔ quantifiers, explicitly tagging whether each is a proven_theorem (with proof in source), extracted_proposition, mathematical_assumption, mathematical_conjecture, empirical_observation, or author_hypothesis.

        ## 3. Algorithm Formalisation
        Express each major algorithm using pseudocode with mathematical notation,
        preconditions, postconditions, loop invariants, and complexity bounds (O, Ω, Θ).

        ## 4. Optimality, Constraints & Convergence Conditions
        State any convergence theorems, constraints, loss landscape properties, or PAC-learning bounds.

        ## 5. Information-Theoretic View
        Express the core learning objective using entropy H(·), KL divergence, mutual information I(·;·) where applicable (or mark 'Not applicable' if absent).

        At the very end of your response, output a fenced JSON block containing all parsed concepts, theorems, and algorithms.
        Use this backward-compatible schema (extra fields are optional and safe):
        ```json
        {
          "bibliographic": {"canonical_title": "", "doi": "", "arxiv_id": "", "document_type": "research_paper"},
          "concepts": [{"name": "Concept Name", "description": "Concept Description", "epistemic_class": "scientific_definition"}],
          "theorems": [{"name": "Proposition Name", "statement": "Formal Statement", "epistemic_class": "extracted_proposition", "proof_in_source": false}],
          "algorithms": [{"name": "Algorithm Name", "pseudocode": "Brief pseudocode text", "invariant": "Invariant condition", "complexity": ""}],
          "assumptions": ["Explicit governing assumption or constraint"],
          "completeness": {"definitions": "present_and_extracted", "mathematical_formulations": "present_and_extracted", "algorithms": "present_and_extracted"}
        }
        ```"""),
    "cpp": textwrap.dedent("""\
        Refactor the paper's core insights using well-crafted C++ code examples.
        Requirements:
          - Use modern C++20 / C++23 (concepts, ranges, coroutines, std::expected, etc.)
          - Implement the key algorithms and data structures described in the paper
          - Each code block must open with a comment block citing the relevant paper section/equation
          - Provide at least 3 self-contained, compilable examples
          - Include a main() that exercises each implementation with sample data
          - Prefer STL containers and algorithms; avoid raw owning pointers
          - Show template metaprogramming or concept constraints where they model the paper's abstractions
          - Add inline comments explaining the mapping from math → code
          
        At the very end of your response, output a fenced JSON block containing all C++ examples.
        Use this exact schema:
        ```json
        {
          "examples": [{"name": "Example Name", "code": "The full C++ code string", "complexity": "Big O string if applicable"}]
        }
        ```"""),
    "extras": textwrap.dedent("""\
        Provide deep additional analysis beyond what the paper itself claims:

        ## 1. Open Questions
        What does this paper leave unresolved? What follow-up experiments are obviously needed?

        ## 2. Related Work & Connections
        How does this relate to other landmark AI/ML papers? What does it supersede?
        What does it complement? Are there surprising connections to other subfields?

        ## 3. Practical Deployment Considerations
        Real-world tradeoffs: latency, memory, data requirements, failure modes in production.

        ## 4. Critical Assessment
        Evaluate the paper's claims critically:
          - Is the experimental setup fair and reproducible?
          - Are there cherry-picked baselines?
          - Do the ablations actually support the claimed conclusions?

        ## 5. Surprising or Underappreciated Insights
        What does the paper imply but not say explicitly? What would a careful reader notice
        that a casual reader would miss?

        ## 6. One-Paragraph Pitch & One-Paragraph Critique
        Steelman the paper in one paragraph. Then write the strongest possible critique in one paragraph."""),
}

# Diagram generation prompt — model must return delimited DOT blocks
DIAGRAM_PROMPT = textwrap.dedent("""\
    Generate exactly 6 Graphviz DOT diagrams that illuminate this AI/ML paper from 6 different angles:

      Diagram 1 — High-Level Architecture / System Overview
      Diagram 2 — Data Flow & Processing Pipeline
      Diagram 3 — Core Algorithm as a Flowchart
      Diagram 4 — Concept Taxonomy / Knowledge Hierarchy
      Diagram 5 — Training Loop / Optimisation Dynamics
      Diagram 6 — Comparison vs Prior Art (or Ablation Structure)

    ══ MANDATORY VISUAL STYLE (apply to EVERY diagram) ══
    Include these exact two statements, verbatim, as the first two lines inside
    every "digraph G {" body (this is real DOT syntax — copy it exactly,
    do not paraphrase or restructure it):
      bgcolor="black";
      node [style=filled, fillcolor="#0a0a0a", fontname="Courier New", fontsize=11];

      Use NEON accent colours for borders, labels, and edges. Pick from:
        Electric Green  #00FF41    Hot Magenta  #FF00FF    Cyan      #00FFFF
        Neon Orange     #FF6600    Volt Yellow  #FFFF00    Hot Pink  #FF0055
        Chartreuse      #7FFF00    Electric Blue #0080FF   Lavender  #DA70FF
      Edges: penwidth=2.0, use neon colours (vary per diagram)
      Graph titles: set label="..." and labelloc=t and a bright fontcolor="..."
        as attributes of the digraph itself (not inside a subgraph/cluster).
      Mix rankdir=LR and rankdir=TB between diagrams for variety.
      Every line must be valid, renderable Graphviz DOT syntax — no
      pseudo-syntax, no descriptive labels standing in for real statements.

    ══ OUTPUT FORMAT — strictly follow this delimiter pattern ══
    ===DIAGRAM_START: <Descriptive Title for Diagram N>===
    digraph G {
      // ... full valid DOT source ...
    }
    ===DIAGRAM_END===

    Output ONLY the 6 delimited DOT blocks. No prose before, between, or after.""")


# ══════════════════════════════════════════════════════════════════════════════
# STORAGE — per-paper metadata/sections/diagrams live in the shared SQLite
# database (paper_store.py), not in per-paper output folders. ALL_SECTIONS
# and STALE_LOCK_SECONDS are canonical there; re-exported here for callers
# in this module that still reference them by their old bare names.
# ══════════════════════════════════════════════════════════════════════════════
ALL_SECTIONS = paper_store.ALL_SECTIONS
STALE_LOCK_SECONDS = paper_store.STALE_LOCK_SECONDS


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

    def __init__(self, name: str, default_model: str, default_ctx_tokens: int = 32768):
        self.name = name
        self.default_model = default_model
        self.default_ctx_tokens = default_ctx_tokens

    def call(
        self,
        prompt: str,
        model: str | None = None,
        ctx_tokens: int | None = None,
    ) -> str:
        m = model or self.default_model
        ctx = ctx_tokens if ctx_tokens is not None else self.default_ctx_tokens
        if self.name == "ollama":
            return self._call_ollama(prompt, m, ctx)
        return self._call_openclaw(prompt, m)

    # ── Ollama ────────────────────────────────────────────────────────────
    def _call_ollama(self, prompt: str, model: str, ctx: int) -> str:
        _ensure_model_exclusive(model)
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


def _quick_page_count(pdf: Path) -> int:
    """Cheap page count via PyMuPDF metadata — no text extraction, no OCR.
    Used only for batch tier-sorting; extract_pages_with_ocr() remains the
    source of truth for the actual page_count used in processing/model
    selection. Returns 0 on any failure (unreadable/corrupt PDF), which
    sorts it into the largest-page tier bucket — harmless, since the real
    extraction pass will raise/handle the error properly when it runs.
    """
    try:
        with fitz.open(pdf) as doc:
            return doc.page_count
    except Exception:
        return 0


def _estimate_sort_cost(
    pdfs: list[Path], sample_size: int = SORT_PROBE_SAMPLE_SIZE
) -> tuple[float, dict]:
    """Time a sample of _quick_page_count() calls and extrapolate total cost.

    Used by --sort-batch=auto to decide whether tier-sorting a large batch is
    worth its own pre-scan time. Returns (estimated_total_seconds, cache),
    where cache maps the sampled Path objects to their already-probed page
    counts so the caller can reuse them instead of reopening those files
    during the actual sort.
    """
    if not pdfs:
        return 0.0, {}
    sample = pdfs[: min(sample_size, len(pdfs))]
    cache: dict = {}
    start = time.monotonic()
    for p in sample:
        cache[p] = _quick_page_count(p)
    elapsed = time.monotonic() - start
    per_file = elapsed / len(sample) if sample else 0.0
    return per_file * len(pdfs), cache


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


def build_chunks(pages: list[str], window: int = 12, overlap: int = 2) -> list[str]:
    """Sliding-window chunking with overlap to preserve cross-page context."""
    if len(pages) <= window:
        return ["\n\n".join(pages)]
    chunks, i = [], 0
    while i < len(pages):
        end = min(i + window, len(pages))
        chunks.append("\n\n".join(pages[i:end]))
        if end == len(pages):
            break
        i += window - overlap
    return chunks


def map_reduce_chunks(
    chunks: list[str],
    backend: Backend,
    model: str,
) -> str:
    """Summarise each chunk, then return joined summaries as condensed context."""
    if len(chunks) == 1:
        return chunks[0]

    print(f"      ↳ Map-reduce: {len(chunks)} chunks …")
    partial: list[str] = []
    for idx, chunk in enumerate(chunks, 1):
        if _shutdown.is_set():
            raise _ShutdownRequested()
        prompt = (
            f"You are reading chunk {idx} of {len(chunks)} of an AI/ML research paper. "
            "Summarise this chunk concisely, preserving all technical details, "
            "equations, and experimental results:\n\n" + chunk[:18000]
        )
        summary = backend.call(prompt, model, ctx_tokens=16384)
        partial.append(f"### Chunk {idx}/{len(chunks)}\n{summary}")
        print(f"        chunk {idx}/{len(chunks)} ✓")

    return "\n\n---\n\n".join(partial)


# ══════════════════════════════════════════════════════════════════════════════
# DIAGRAM  PARSING  +  RENDERING
# ══════════════════════════════════════════════════════════════════════════════
_DELIM_RE = re.compile(
    r"===DIAGRAM_START:\s*(.+?)===\s*(.*?)===DIAGRAM_END===",
    re.DOTALL | re.IGNORECASE,
)
# Fallback: bare ``` or ```dot fences
_FENCE_RE = re.compile(
    r"```(?:dot|graphviz)?\s*\n?((?:digraph|graph)\b.*?)```",
    re.DOTALL | re.IGNORECASE,
)


def parse_diagrams(raw: str) -> list[tuple[str, str]]:
    results: list[tuple[str, str]] = []

    for m in _DELIM_RE.finditer(raw):
        title = m.group(1).strip()
        dot = m.group(2).strip()
        if dot and ("digraph" in dot.lower() or "graph" in dot.lower()):
            results.append((title, dot))

    if not results:  # fallback — try fenced blocks
        for idx, m in enumerate(_FENCE_RE.finditer(raw), 1):
            results.append((f"diagram_{idx:02d}", m.group(1).strip()))

    return results


def ensure_neon_black(dot_src: str) -> str:
    """
    Inject bgcolor=black and a default neon node style if the LLM forgot.
    Non-destructive: skips injection if already present.
    """
    if "bgcolor" not in dot_src:
        dot_src = re.sub(
            r"((?:di)?graph\s+\w*\s*\{)",
            r'\1\n  graph [bgcolor="black" fontcolor="#00FF41" fontname="Courier New"];'
            r'\n  node  [style=filled fillcolor="#0a0a0a" color="#00FF41" fontcolor="#00FF41" fontname="Courier New"];'
            r'\n  edge  [color="#FF00FF" penwidth=2.0];',
            dot_src,
            count=1,
        )
    return dot_src


def render_dot(dot_src: str) -> str | None:
    """Render DOT source to SVG text (in-memory — no filesystem output)."""
    try:
        r = subprocess.run(
            ["dot", "-Tsvg"],
            input=dot_src,
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
        return r.stdout if r.returncode == 0 else None
    except FileNotFoundError:
        print("      ⚠️  graphviz `dot` not found — SVGs will not be rendered")
        print("          Fix: sudo apt install graphviz")
        return None
    except Exception:
        return None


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

            # Cross-process claim so two concurrent workers (e.g. one per GPU,
            # both scanning the same papers_dir) never both pick up this paper.
            # Keyed by pdf_path, not paper_hash — the hash isn't known until
            # after the file is read+hashed inside _process_locked.
            claim = paper_store.try_claim(conn, str(pdf_path))
            if not claim.claimed:
                print(
                    f"  🔒  {pdf_path.name}  (claimed by another worker {claim.age_seconds:.0f}s ago — skipping)"
                )
                return
            if claim.reclaimed:
                print(
                    f"  ⚠️   {pdf_path.name}  (stale lock {claim.age_seconds / 3600:.1f}h old — reclaiming)"
                )

            try:
                self._process_locked(pdf_path, record, conn)
            finally:
                paper_store.release_claim(conn, str(pdf_path))
        finally:
            conn.close()

    def _process_locked(self, pdf_path: Path, record, conn: sqlite3.Connection) -> None:
        print(f"\n{'─' * 64}")
        print(f"  📄  {pdf_path.name}")

        # ── Extract & chunk ───────────────────────────────────────────────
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
        # Default to the model already selected for this paper — no mid-paper
        # switching — unless the user explicitly asked for a different code model.
        code_model = self.forced_code_model or model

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

        # Re-check by content hash, not just by pdf_path: this exact PDF may
        # already have a row from a different corpus/papers_dir (paper_hash
        # is a global identity — that's the point of the consolidated DB).
        # Every write below persists immediately, so there's no in-memory
        # checkpoint to lose on interrupt — `completed` just mirrors DB state
        # as we go, for the should_run()/print bookkeeping.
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

        # ── 1. Summary ────────────────────────────────────────────────────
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

        # ── 2. Symbolic Logic ─────────────────────────────────────────────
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

        # ── 3. C++ Examples ───────────────────────────────────────────────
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

        # ── 4. Graphviz Diagrams ──────────────────────────────────────────
        if _should_run("diagrams"):
            if _shutting_down():
                return
            print("     📊  Graphviz diagrams …")
            try:
                raw = self.backend.call(
                    self._tag_prompt(DIAGRAM_PROMPT, capped[:30_000]),
                    model,
                )
            except _ShutdownRequested:
                print(
                    f"     ⚡  Interrupted mid-section — {len(completed)} section(s) saved"
                )
                return
            diagrams = parse_diagrams(raw)

            if not diagrams:
                # Save raw output so the user can inspect / manually extract DOT.
                # Existing diagrams (if any, from a prior successful run) are
                # left untouched — only a real reparse purges them.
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

        # ── 5. Extras ─────────────────────────────────────────────────────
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


def _print_dashboard_status():
    """Best-effort, non-blocking heads-up that the Neo4j graph dashboards exist.
    Purely informational — never raises, never blocks a run if a port probe hangs."""
    import socket
    import subprocess as _sp

    def port_open(port):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(0.3)
                return s.connect_ex(("localhost", port)) == 0
        except Exception:
            return False

    try:
        cosmos_active = (
            _sp.run(
                ["systemctl", "is-active", "cosmos-dashboard"],
                capture_output=True,
                text=True,
                timeout=1,
                check=False,
            ).stdout.strip()
            == "active"
        )
    except Exception:
        cosmos_active = port_open(8686)

    webgl_state = (
        "up (:8585)" if port_open(8585) else "not running — see vram_wizard.py"
    )
    cosmos_state = (
        "up (:8686, systemd)"
        if cosmos_active
        else "not running — sudo systemctl start cosmos-dashboard"
    )
    print(f"  Dashboards: webgl.html {webgl_state}  |  CosmosGL {cosmos_state}")


def _run_neo4j_importer(
    mode: str, lock: threading.Lock, timeout: int, db_path: str | None = None
) -> None:
    """Checks if Neo4j is listening on port 7687 and runs neo4j_importer.py in the given mode.

    `mode="nodes"` merges Paper/Concept/Theorem/Algorithm/CodeSnippet/Diagram nodes only — fast,
    index-backed, safe on a tight budget. `mode="relationships"` runs only the cross-link
    inference pass, scoped to whatever Neo4j has flagged `relationships_synced=false`.

    These two modes are decoupled onto separate locks/cadences/timeouts (see
    _periodic_node_sync_worker / _periodic_relationship_sync_worker) because the relationship
    pass does an unindexed CONTAINS scan that, at this corpus's size (tens of thousands of
    papers/concepts), reliably takes well past a minute on its own — sharing one 120s budget
    between both meant every sync attempt timed out before the relationship pass ever got a
    chance to run. See docs/ARCHITECTURE.md -> "Neo4j Sync" for the full incident.
    """
    if not lock.acquire(blocking=False):
        return
    try:
        import socket
        import subprocess

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.5)
            if s.connect_ex(("localhost", 7687)) == 0:
                label = "node" if mode == "nodes" else "relationship"
                print(f"\n  🔄 Syncing {label} data to Neo4j graph database...")
                cmd = [sys.executable, "neo4j_viz/neo4j_importer.py", "--mode", mode]
                if db_path:
                    cmd.append(db_path)
                try:
                    subprocess.run(
                        cmd,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=timeout,
                        check=False,
                    )
                    print(f"  ✅ Neo4j {label} sync complete!")
                except subprocess.TimeoutExpired:
                    # A pooled bolt connection Neo4j closed server-side (idle timeout)
                    # can leave the importer blocked on a dead socket read with no
                    # bound — subprocess.run has no default timeout, so this used to
                    # hang the whole pipeline forever. Kill it and let the next
                    # periodic sync cycle pick up the backlog instead.
                    print(
                        f"  ⚠️  Neo4j {label} sync timed out after {timeout}s — skipped, will retry next cycle"
                    )
    except Exception:
        pass
    finally:
        lock.release()


def _periodic_node_sync_worker(db_path: str | None = None, interval: int = 300):
    """Background thread: fast Paper/Concept/etc. node MERGE, every 5 minutes."""
    # Sleep 15 seconds initially to let the first paper get some processing headstart
    for _ in range(15):
        if _shutdown.is_set():
            return
        time.sleep(1)

    while not _shutdown.is_set():
        _run_neo4j_importer("nodes", _node_sync_lock, timeout=90, db_path=db_path)

        # Non-blocking sleep responsive to shutdown event
        for _ in range(interval):
            if _shutdown.is_set():
                break
            time.sleep(1)


def _periodic_relationship_sync_worker(
    db_path: str | None = None, interval: int = 1800
):
    """Background thread: the expensive cross-link inference pass, decoupled onto its own
    30-minute cadence with a much longer timeout. See _run_neo4j_importer's docstring."""
    # Sleep a minute initially so the first node-sync cycle has something to hand off.
    for _ in range(60):
        if _shutdown.is_set():
            return
        time.sleep(1)

    while not _shutdown.is_set():
        _run_neo4j_importer(
            "relationships", _relationship_sync_lock, timeout=900, db_path=db_path
        )

        for _ in range(interval):
            if _shutdown.is_set():
                break
            time.sleep(1)


# ══════════════════════════════════════════════════════════════════════════════
# PERSISTED TARGET DIRECTORY DEFAULT
# ══════════════════════════════════════════════════════════════════════════════
DEFAULT_PAPERS_DIR = Path.home() / "Documents" / "AI-ML_Papers"
CONFIG_ENV_VAR = "PAPER_PROCESSOR_CONFIG"


def _config_path() -> Path:
    """Return the per-user config path used to remember CLI defaults."""
    override = os.environ.get(CONFIG_ENV_VAR)
    if override:
        return Path(os.path.expandvars(override)).expanduser()

    xdg_config = os.environ.get("XDG_CONFIG_HOME")
    base = (
        Path(os.path.expandvars(xdg_config)).expanduser()
        if xdg_config
        else Path.home() / ".config"
    )
    return base / "openclaw-paper-processor" / "config.json"


def _load_config() -> dict:
    path = _config_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        print(f"  ⚠️   Could not read config {path}: {exc}", file=sys.stderr)
        return {}


def _save_config(data: dict) -> None:
    path = _config_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(
            json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        tmp.replace(path)
    except Exception as exc:
        print(f"  ⚠️   Could not save config {path}: {exc}", file=sys.stderr)


def _normalise_dir(raw: str) -> Path:
    """Expand ~ and environment variables but preserve the user's chosen path."""
    return Path(os.path.expandvars(raw)).expanduser()


def _load_default_papers_dir() -> Path:
    raw = _load_config().get("papers_dir")
    if isinstance(raw, str) and raw.strip():
        return _normalise_dir(raw)
    return DEFAULT_PAPERS_DIR


def _save_default_papers_dir(path: Path) -> None:
    data = _load_config()
    data["papers_dir"] = str(path)
    data["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    _save_config(data)


def resolve_papers_dir(cli_value: str | None) -> Path:
    """
    Resolve the target PDF directory.

    Priority:
      1. Explicit positional CLI argument — no prompt, no config mutation.
      2. Interactive terminal — prompt with saved default; persist a newly typed value.
      3. Non-interactive run — use saved default, falling back to ~/Documents/AI-ML_Papers.
    """
    if cli_value:
        return _normalise_dir(cli_value)

    default_dir = _load_default_papers_dir()

    if not sys.stdin.isatty():
        return default_dir

    print("\n  Target PDF directory")
    print(f"  Saved default: {default_dir}")

    while True:
        try:
            raw = input("  Directory to process [Enter = saved default]: ").strip()
        except EOFError:
            return default_dir

        selected = default_dir if not raw else _normalise_dir(raw)
        if selected.exists() and selected.is_dir():
            if raw:
                _save_default_papers_dir(selected)
                print(f"  💾  Saved default target directory → {selected}")
            return selected

        print(f"  ❌  Directory not found: {selected}")
        try:
            again = input("  Enter another directory? [Y/n]: ").strip().lower()
        except EOFError:
            sys.exit(f"❌  Directory not found: {selected}")
        if again in {"n", "no"}:
            sys.exit(f"❌  Directory not found: {selected}")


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

            Model auto-selection by page count (use -s to pick interactively).
            Restricted to two active models for now (2026-08-06; xl_reason
            swapped nemotron3:33b → qwen3.6:35b on 2026-08-15):
              ≤ 35  pages  →  gemma4:26b-a4b-it-q4_K_M (~17 GB, fast/lighter)
              36–200 pages →  qwen3.6:35b              (~22 GB, strong reasoning)
              > 200 pages  →  gemma4:26b-a4b-it-q4_K_M (falls back, stays GPU-resident)
              C++ section  →  same model as the rest of that paper (no mid-paper
                              switch); override with --code-model / -c
              -s / --select-model  →  scrollable curses list of ALL local Ollama
                                      models (↑/↓ + Enter; falls back to a
                                      numbered known-good menu without a TTY)
        """),
    )
    ap.add_argument(
        "papers_dir",
        nargs="?",
        default=None,
        help=(
            "Directory containing PDF papers. If omitted, an interactive terminal "
            "prompts for it and remembers newly entered values as the next default "
            "(fallback: ~/Documents/AI-ML_Papers)."
        ),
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
        "--ctx-tokens",
        type=int,
        default=32768,
        metavar="N",
        help="Ollama num_ctx for prose/logic/cpp/diagrams/extras calls "
        "(the map-reduce chunk-summary step keeps its own smaller 16384 "
        "regardless). Lower this to fit small-VRAM boxes: prompts are "
        "capped at 45k chars (~11-12k tokens) so 16384 is comfortable "
        "for most papers; the 6-diagram section is the biggest consumer "
        "and may need more. [default: 32768]",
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
        help="Force a specific model for C++ sections only (overrides the default of "
        "reusing that paper's already-selected model)",
    )
    ap.add_argument(
        "--select-code-model",
        "-c",
        action="store_true",
        help="Interactively choose the C++ section model before processing",
    )
    ap.add_argument(
        "--sort-batch",
        choices=["auto", "always", "never"],
        default="auto",
        metavar="MODE",
        help="Tier-sort the batch before processing to cut GPU model swaps: "
        "'auto' (default) estimates scan cost from a sample and skips/prompts "
        "if it exceeds --sort-budget-seconds; 'always' forces a full scan "
        "regardless of size; 'never' disables sorting entirely.",
    )
    ap.add_argument(
        "--sort-budget-seconds",
        type=float,
        default=SORT_PROBE_BUDGET_SECONDS,
        metavar="SEC",
        help=f"In --sort-batch=auto mode, the estimated scan-time threshold above "
        f"which sorting is skipped (or the user is prompted at a TTY) "
        f"[default: {SORT_PROBE_BUDGET_SECONDS}]",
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

    papers_dir = resolve_papers_dir(args.papers_dir)
    if not papers_dir.exists() or not papers_dir.is_dir():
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
            else list(dict.fromkeys([MODEL_TIERS[k] for _, k in TIER_BY_PAGES]))
        )
        if args.code_model:
            models_to_check = list(dict.fromkeys(models_to_check + [args.code_model]))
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
    backend = Backend(args.backend, default_model, default_ctx_tokens=args.ctx_tokens)

    print(f"  Backend   : {args.backend}")
    print(f"  Directory : {papers_dir}")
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

        # Group papers by tier so we don't ping-pong-evict nemotron/gemma
        # between adjacent papers that happen to straddle a page-count
        # threshold. Only meaningful for serial processing with auto
        # model-selection — a forced --model has nothing to sort by, and
        # --workers > 1 processes tiers concurrently anyway (VRAM permitting),
        # so submission order there doesn't drive eviction the same way.
        #
        # The sort itself requires probing every PDF's page count first
        # (_quick_page_count), which is normally milliseconds per file but
        # can add up to real wall-clock time on very large batches (thousands
        # of PDFs) or slow storage (network mounts, huge scanned books).
        # --sort-batch=auto (default) times a small sample and extrapolates;
        # if the estimate exceeds --sort-budget-seconds it skips (or prompts,
        # at a TTY) rather than silently stalling startup.
        do_sort = False
        page_count_cache: dict = {}
        if (
            not args.model
            and args.workers == 1
            and len(pdfs) > 1
            and args.sort_batch != "never"
        ):
            if args.sort_batch == "always":
                do_sort = True
            else:  # auto
                est_seconds, page_count_cache = _estimate_sort_cost(pdfs)
                if est_seconds <= args.sort_budget_seconds:
                    do_sort = True
                elif sys.stdin.isatty():
                    print(
                        f"  ⏱   Tier-sorting {len(pdfs)} papers is estimated at "
                        f"~{est_seconds:.1f}s (budget: {args.sort_budget_seconds:.1f}s)."
                    )
                    ans = input("      Sort anyway? [y/N]: ").strip().lower()
                    do_sort = ans in ("y", "yes")
                else:
                    print(
                        f"  ⚠️   Skipping tier-sort — estimated {est_seconds:.1f}s "
                        f"exceeds {args.sort_budget_seconds:.1f}s budget for "
                        f"{len(pdfs)} papers (non-interactive; use "
                        f"--sort-batch always to force, or raise --sort-budget-seconds)."
                    )

        if do_sort:
            print("  🔀  Sorting batch by model tier to minimise GPU swaps …")

            def _tier_key(p: Path) -> str:
                pc = page_count_cache.get(p)
                if pc is None:
                    pc = _quick_page_count(p)
                return select_model(pc, None)

            pdfs.sort(key=_tier_key)

    print(f"  Papers    : {len(pdfs)}")
    _print_dashboard_status()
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

    # ── Spawn periodic database sync background threads ──────────────────────
    node_sync_thread = threading.Thread(
        target=_periodic_node_sync_worker,
        args=(str(db_path), 300),  # fast node MERGE every 5 minutes / 300 seconds
        daemon=True,
    )
    node_sync_thread.start()

    relationship_sync_thread = threading.Thread(
        target=_periodic_relationship_sync_worker,
        args=(str(db_path), 1800),  # slow relationship inference every 30 minutes
        daemon=True,
    )
    relationship_sync_thread.start()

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

    # Auto-sync results to Neo4j Graph DB if it is running — final node sync
    # followed by a final relationship pass so the graph is fully consistent
    # when the whole corpus run ends, even though the two run on different
    # cadences while the pipeline is active.
    _run_neo4j_importer("nodes", _node_sync_lock, timeout=120, db_path=str(db_path))
    _run_neo4j_importer(
        "relationships", _relationship_sync_lock, timeout=900, db_path=str(db_path)
    )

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
