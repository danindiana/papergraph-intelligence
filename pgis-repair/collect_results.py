#!/usr/bin/env python3
"""Collect machine-readable regression and audit artifacts (§39).

Runs the test suite with JSON-ish capture and snapshots the current live
counters alongside the baseline so before/after is machine-comparable.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parent
REPO = ROOT.parent
PY = REPO / ".venv" / "bin" / "python"
CONS = pathlib.Path("/mnt/nvme_staging/paper_processor_data/consolidation.db")
PAPERS = pathlib.Path("/mnt/nvme_staging/paper_processor_data/papers.db")


def run_tests() -> dict:
    """Run pytest per-file so a failure is attributable, and capture totals."""
    files = sorted(p.name for p in (REPO / "tests").glob("test_*.py"))
    per_file = {}
    for f in files:
        proc = subprocess.run(
            [str(PY), "-m", "pytest", f"tests/{f}", "-q", "--no-header"],
            cwd=REPO,
            capture_output=True,
            text=True,
            timeout=1800,
        )
        tail = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else ""
        m = re.findall(r"(\d+) (passed|failed|xfailed|xpassed|skipped|error)", tail)
        per_file[f] = {
            "exit_code": proc.returncode,
            "summary": tail,
            "counts": {k: int(v) for v, k in m},
        }
        print(f"  {f:<48} {tail}", flush=True)

    totals: dict[str, int] = {}
    for v in per_file.values():
        for k, n in v["counts"].items():
            totals[k] = totals.get(k, 0) + n
    return {
        "per_file": per_file,
        "totals": totals,
        "all_green": all(v["exit_code"] == 0 for v in per_file.values()),
    }


def live_counters() -> dict:
    out: dict = {}
    if PAPERS.exists():
        c = sqlite3.connect(f"file:{PAPERS}?mode=ro", uri=True, timeout=60)
        out["papers_db.papers"] = c.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
        out["papers_db.max_updated_at"] = c.execute(
            "SELECT MAX(updated_at) FROM papers"
        ).fetchone()[0]
        c.close()
    if CONS.exists():
        c = sqlite3.connect(f"file:{CONS}?mode=ro", uri=True, timeout=60)
        c.row_factory = sqlite3.Row
        q = lambda s: c.execute(s).fetchone()[0]  # noqa: E731
        out["consolidation.paper_checkpoints"] = q("SELECT COUNT(*) FROM paper_checkpoints")
        out["consolidation.canonical_concepts"] = q("SELECT COUNT(*) FROM canonical_concepts")
        out["consolidation.duplicate_key_groups"] = q(
            "SELECT COUNT(*) FROM (SELECT normalized_key FROM canonical_concepts "
            "GROUP BY normalized_key HAVING COUNT(*)>1)"
        )
        out["consolidation.scientific_claims"] = q("SELECT COUNT(*) FROM scientific_claims")
        out["consolidation.scientific_relationships"] = q(
            "SELECT COUNT(*) FROM scientific_relationships"
        )
        out["consolidation.dangling_subj_targets"] = q(
            "SELECT COUNT(*) FROM scientific_relationships WHERE target_id LIKE 'subj:%'"
        )
        out["consolidation.revision_history"] = q("SELECT COUNT(*) FROM revision_history")
        ctrl = dict(c.execute("SELECT * FROM consolidation_control").fetchone())
        out["consolidation.control"] = {
            k: ctrl[k]
            for k in (
                "service_state",
                "current_task",
                "last_checkpoint_at",
                "last_heartbeat_at",
                "papers_per_min",
            )
        }
        out["consolidation.anomaly_dispositions"] = dict(
            c.execute("SELECT disposition, COUNT(*) FROM anomaly_reports GROUP BY 1")
        )
        c.close()
    return out


def git_state() -> dict:
    def g(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=REPO, capture_output=True, text=True
        ).stdout.strip()

    return {
        "branch": g("rev-parse", "--abbrev-ref", "HEAD"),
        "head": g("rev-parse", "HEAD"),
        "commits_on_branch": g("log", "--oneline", "main..HEAD").splitlines(),
        "unstaged_preserved": g("status", "--porcelain").splitlines(),
    }


def services() -> dict:
    out = {}
    for unit in ("pgis.service", "paper-consolidator.service"):
        r = subprocess.run(
            ["systemctl", "show", "-p", "ActiveState", "-p", "NRestarts",
             "-p", "MainPID", "-p", "ExecMainStartTimestamp", unit],
            capture_output=True, text=True,
        )
        out[unit] = dict(
            line.split("=", 1) for line in r.stdout.strip().splitlines() if "=" in line
        )
    return out


def main() -> int:
    print("Running per-file regression suite ...", flush=True)
    reg = run_tests()
    now = datetime.now(timezone.utc).isoformat()

    baseline_txt = (ROOT / "data" / "baseline_pytest.txt")
    baseline_summary = ""
    if baseline_txt.exists():
        for line in reversed(baseline_txt.read_text().splitlines()):
            if "passed" in line:
                baseline_summary = line.strip()
                break

    (ROOT / "REGRESSION-RESULTS.json").write_text(
        json.dumps(
            {
                "collected_at": now,
                "baseline_summary": baseline_summary,
                "baseline_note": (
                    "Baseline captured before any change: 109 passed, 6 xfailed."
                ),
                "current_totals": reg["totals"],
                "all_green": reg["all_green"],
                "per_file": reg["per_file"],
                "new_suites_added_by_this_work": [
                    "tests/test_exact_identity_resolution.py",
                    "tests/test_pipeline_health.py",
                    "tests/test_anomaly_lifecycle.py",
                    "tests/test_epistemic_guard.py",
                    "tests/test_conflict_verification_disclosure.py",
                ],
                "git": git_state(),
            },
            indent=2,
            default=str,
        )
    )

    (ROOT / "AUDIT-RESULTS.json").write_text(
        json.dumps(
            {
                "collected_at": now,
                "live_counters": live_counters(),
                "services": services(),
                "artifacts": {
                    "baseline_counters": "data/baseline_counters.json",
                    "store_reconciliation": "data/reconciliation_summary.json",
                    "reconciliation_manifest": "data/reconciliation_manifest.jsonl",
                    "theorem_frame": "data/theorem_frame_summary.json",
                    "theorem_frame_index": "data/theorem_frame.jsonl",
                    "theorem_sample": "data/theorem_sample.jsonl",
                    "theorem_name_collisions": "data/theorem_name_collisions.json",
                    "canonical_duplicate_pattern": "data/canonical_duplicate_pattern.json",
                    "exact_id_before": "data/repro_exact_id_before.json",
                    "exact_id_after": "data/repro_exact_id_after.json",
                },
                "key_findings": {
                    "consolidation_stall_cause": "absent worker; SIGTERM 2026-12-08T20:21:28, no supervision installed",
                    "exact_id_defect": "get_provenance returned found=true for every concept-shaped input, including non-existent and malformed ids",
                    "false_corrections": "all 7 anomaly reports auto-closed as corrected with zero material change",
                    "dangling_relationship_targets": "34,862 of 46,365 relationships target a subj: pseudo-id matching no CanonicalConcept",
                    "theorem_name_conflation": "15,856 of 66,009 paper-theorem edges share a name-keyed node; >=11,784 attributions necessarily wrong",
                    "theorem_source_verifiability": "4,139 of 54,163 theorem nodes (7.6%) have a retrievable original source",
                    "neo4j_only_papers": "8,481 papers in Neo4j only, source PDFs deleted; 10,921 theorems attributed solely to them",
                    "duplicate_paper_nodes": "945 duplicate :Paper hash groups; no Neo4j constraints exist at all",
                    "canonical_duplicate_keys": "1,042 groups, all size 2, 100% from the sense-disambiguation code path (a feature, not corruption)",
                    "empirical_conflict_verification": "unimplemented; 'verified' is defined as human_reviewed",
                    "credential_exposure": "live Neo4j password equals the repository default; Bolt 7687 open to the LAN",
                },
            },
            indent=2,
            default=str,
        )
    )
    print(f"\ntotals: {reg['totals']}  all_green={reg['all_green']}")
    print("wrote REGRESSION-RESULTS.json, AUDIT-RESULTS.json")
    return 0 if reg["all_green"] else 1


if __name__ == "__main__":
    sys.exit(main())
