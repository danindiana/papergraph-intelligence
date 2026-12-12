#!/usr/bin/env python3
"""Latency and resource measurement for the repaired retrieval paths (§35).

Drives the live RetrievalService in-process against the production stores.
Reports per-tool latency distributions plus process RSS, so the cost of the
added exact-identity gate, epistemic annotation and conflict disclosure is
visible rather than assumed.

Caching is a confound: the TTL cache is keyed on a freshness watermark that
moves as ingestion advances, so each case is measured cold (first call) and
warm (subsequent) separately.
"""

from __future__ import annotations

import json
import os
import pathlib
import resource
import statistics
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent))

ENV = pathlib.Path.home() / ".config" / "paper_processor" / "pgis.env"
for line in ENV.read_text().splitlines():
    if line.strip().startswith("NEO4J_PASSWORD="):
        os.environ.setdefault("NEO4J_PASSWORD", line.split("=", 1)[1].strip().strip("'\""))
os.environ.setdefault("PAPER_PROCESSOR_DB", "/mnt/nvme_staging/paper_processor_data/papers.db")
os.environ.setdefault(
    "PAPER_CONSOLIDATOR_DB", "/mnt/nvme_staging/paper_processor_data/consolidation.db"
)

import logging  # noqa: E402

logging.disable(logging.WARNING)

from pgis.config import PGISConfig  # noqa: E402
from pgis.retrieval import RetrievalService  # noqa: E402

REPEATS = 5

CASES: list[tuple[str, str, dict]] = [
    # Exact-identity gate: the path that previously ran a lexical FTS query over
    # 86k concepts and now does a single primary-key lookup.
    ("get_provenance exact canonical id", "get_provenance", {"identifier": "cc_3b75cb9520e3d5e8"}),
    ("get_provenance absent id (NOT_FOUND)", "get_provenance", {"identifier": "cc_0000000000000000"}),
    ("get_provenance malformed id", "get_provenance", {"identifier": "!!!not-an-id!!!"}),
    ("get_provenance exact paper hash", "get_provenance", {"identifier": "a339ec501bbff932"}),
    ("get_provenance discovery query", "get_provenance", {"identifier": "spiking neural network energy"}),
    # Epistemic annotation adds one batched SQLite lookup plus per-record dict work.
    ("find_evidence (epistemic annotated)", "find_evidence", {"question": "surrogate gradient convergence", "limit": 8}),
    ("find_evidence (conflated theorem)", "find_evidence", {"question": "MLA reduces KV cache memory", "limit": 8}),
    ("search_concepts", "search_concepts", {"query": "spiking neural network", "limit": 8}),
    ("expand_concept", "expand_concept", {"concept": "spiking neural network", "depth": 1}),
    # Conflict disclosure is a pure dict build over already-fetched coverage stats.
    ("find_counterevidence (disclosure)", "find_counterevidence", {"claim_or_topic": "spiking networks are more energy efficient", "limit": 8}),
    ("build_context", "build_context", {"question": "energy efficiency of spiking neural networks", "token_budget": 4096}),
    ("search_papers", "search_papers", {"query": "neuromorphic energy efficiency", "limit": 8}),
]


def rss_mb() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


def main() -> int:
    cfg = PGISConfig.from_env()
    svc = RetrievalService(cfg)
    t0 = time.perf_counter()
    svc.startup()
    startup_s = time.perf_counter() - t0
    rss_after_startup = rss_mb()

    results = []
    try:
        for label, tool, kwargs in CASES:
            fn = getattr(svc, tool, None)
            if fn is None:
                results.append({"case": label, "tool": tool, "error": "tool not found"})
                continue
            samples: list[float] = []
            cache_hits: list[bool] = []
            err = ""
            for _ in range(REPEATS):
                s = time.perf_counter()
                try:
                    out = fn(**kwargs)
                except Exception as exc:  # noqa: BLE001
                    err = f"{type(exc).__name__}: {exc}"
                    break
                samples.append((time.perf_counter() - s) * 1000.0)
                cache_hits.append(bool(out[1]) if isinstance(out, tuple) and len(out) > 1 else False)
            row = {
                "case": label,
                "tool": tool,
                "repeats": len(samples),
                "cold_ms": round(samples[0], 2) if samples else None,
                "warm_median_ms": round(statistics.median(samples[1:]), 2)
                if len(samples) > 2
                else None,
                "min_ms": round(min(samples), 2) if samples else None,
                "max_ms": round(max(samples), 2) if samples else None,
                "cache_hits_after_first": sum(cache_hits[1:]) if len(cache_hits) > 1 else 0,
            }
            if err:
                row["error"] = err
            results.append(row)
            print(
                f"  {label:<42} cold={row['cold_ms']}ms warm_median={row['warm_median_ms']}ms"
                f"{' ERR ' + err if err else ''}",
                flush=True,
            )
    finally:
        svc.shutdown()

    out = {
        "measured_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "note": (
            "In-process against the live production stores while ingestion and consolidation "
            "were running, so absolute numbers include real contention. Cold vs warm separated "
            "because the TTL cache is keyed on a freshness watermark that advances with "
            "ingestion."
        ),
        "repeats_per_case": REPEATS,
        "startup_seconds": round(startup_s, 3),
        "rss_mb_after_startup": round(rss_after_startup, 1),
        "rss_mb_peak": round(rss_mb(), 1),
        "cases": results,
    }
    (ROOT / "BENCHMARK-RESULTS.json").write_text(json.dumps(out, indent=2))
    print(f"\nstartup {startup_s:.2f}s  RSS peak {rss_mb():.0f} MB")
    print(f"wrote {ROOT / 'BENCHMARK-RESULTS.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
