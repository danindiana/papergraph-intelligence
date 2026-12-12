#!/usr/bin/env python3
"""Reproduce the §7 silent exact-identifier fallback in get_provenance.

Runs the real RetrievalService in-process against the live stores (read-only),
so no HTTP token is required and the exercised code path is the deployed one.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent))

ENV_FILE = Path.home() / ".config" / "paper_processor" / "pgis.env"
if ENV_FILE.exists() and not os.environ.get("NEO4J_PASSWORD"):
    for line in ENV_FILE.read_text().splitlines():
        line = line.strip()
        if line.startswith("NEO4J_PASSWORD="):
            os.environ["NEO4J_PASSWORD"] = line.split("=", 1)[1].strip().strip("'\"")

os.environ.setdefault(
    "PAPER_PROCESSOR_DB", "/mnt/nvme_staging/paper_processor_data/papers.db"
)
os.environ.setdefault(
    "PAPER_CONSOLIDATOR_DB", "/mnt/nvme_staging/paper_processor_data/consolidation.db"
)

from pgis.config import PGISConfig  # noqa: E402
from pgis.retrieval import RetrievalService  # noqa: E402

# (identifier, entity_type, what a correct implementation must do)
CASES: list[tuple[str, str, str]] = [
    ("cc_3b75cb9520e3d5e8", "auto", "exact canonical concept — must return THIS id"),
    ("cc_9332fa54fd678325", "auto", "exact canonical concept — must return THIS id"),
    ("cc_0000000000000000", "auto", "well-formed but absent cc id — must be NOT_FOUND"),
    ("clm_00ed14715fcf797b", "auto", "exact scientific claim id — must resolve or NOT_FOUND"),
    ("mech_mined_41cd957247d1dcec", "auto", "exact mechanism id — must resolve"),
    ("subj:latent optimization", "auto", "synthetic relationship target — must NOT masquerade as a concept"),
    ("!!!not-an-id!!!", "auto", "malformed identifier — must be INVALID_ARGUMENT/NOT_FOUND"),
    ("spiking neural networks for energy efficiency", "auto", "natural-language query — discovery is fine"),
]


def summarize(ident: str, res: dict) -> dict:
    out = {
        "requested": ident,
        "found": res.get("found"),
        "entity_type": res.get("entity_type"),
    }
    if res.get("entity_type") == "concept":
        resolution = res.get("resolution") or {}
        matches = resolution.get("canonical_matches") or []
        out["returned_canonical_ids"] = [
            m.get("canonical_id") for m in matches[:5]
        ]
        out["returned_names"] = [m.get("preferred_name") for m in matches[:5]]
        out["n_matches"] = len(matches)
        out["resolution_status"] = resolution.get("resolution_status")
        out["exact_id_echoed_back"] = ident in (out["returned_canonical_ids"] or [])
    for k in ("paper_hash", "mechanism_id", "name", "note"):
        if k in res:
            out[k] = res[k]
    out["resolution_mode_declared"] = res.get("resolution_mode", "<<ABSENT>>")
    out["fallback_used_declared"] = res.get("fallback_used", "<<ABSENT>>")
    out["status_declared"] = res.get("status", "<<ABSENT>>")
    return out


def main() -> int:
    cfg = PGISConfig.from_env()
    svc = RetrievalService(cfg)
    svc.startup()
    results = []
    try:
        for ident, et, expectation in CASES:
            try:
                res, _cache = svc.get_provenance(ident, entity_type=et)
                row = summarize(ident, res)
            except Exception as exc:  # noqa: BLE001
                row = {"requested": ident, "exception": f"{type(exc).__name__}: {exc}"}
            row["expectation"] = expectation
            results.append(row)
            print(json.dumps(row, indent=2, default=str), flush=True)
            print("-" * 70, flush=True)
    finally:
        svc.shutdown()

    dest = ROOT / "data" / "repro_exact_id_before.json"
    dest.write_text(json.dumps(results, indent=2, default=str))
    print(f"wrote {dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
