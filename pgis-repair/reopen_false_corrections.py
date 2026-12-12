#!/usr/bin/env python3
"""Reopen anomaly reports that were closed as `corrected` without being corrected.

Identifies reports whose `disposition_notes` show the repair changed nothing
("created 0 separated concept(s)") and resets them to `pending_investigation`
so the repaired auditor can reach a real verdict.

Non-destructive and idempotent: the original disposition and notes are preserved
verbatim in `revision_history` before any change, and a report already reopened
is skipped. Pass --apply to write; the default is a dry run.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from paper_consolidator.store import ConsolidationStore  # noqa: E402

DB = pathlib.Path(
    os.environ.get(
        "PAPER_CONSOLIDATOR_DB", "/mnt/nvme_staging/paper_processor_data/consolidation.db"
    )
)

#: A repair note matching this changed nothing: the cluster split produced no
#: separated concepts. Combined with the auditor's old `repaired_any` flag it
#: was nevertheless enough to close the report as corrected.
NO_OP_REPAIR = re.compile(r"created 0 separated concept\(s\)", re.I)

REOPEN_NOTE = (
    "REOPENED by pgis-repair: the previous `corrected` disposition was not a correction. "
    "The repair that closed this report changed nothing (every cluster split created 0 "
    "separated concepts), and in several cases acted on clusters found by lexically searching "
    "the report text rather than on the entity the report named. The reported defect was "
    "verified still present on 2026-12-11. Prior disposition and notes are preserved in "
    "revision_history. Re-queued for investigation under the repaired auditor logic."
)

#: Reports whose defect was genuinely repaired in code during this work. These
#: keep `corrected`, but with notes naming the fix and its regression test
#: instead of the no-op cluster-repair text they carried before.
GENUINELY_FIXED: dict[str, str] = {
    "anom_f57b4415c9f736": (
        "CORRECTED by pgis-repair (verified): get_provenance had no exact canonical_id lookup "
        "and passed identifiers to the lexical resolve_concept resolver, so 'cc_' matched the "
        "acronym 'CC'. Reproduced exactly as reported on 2026-12-11, including the stronger case "
        "that a non-existent id returned found=true. Fixed by adding pgis/identity.py and an "
        "exact-identity gate ahead of all discovery in RetrievalService.get_provenance: "
        "identifier-shaped input now resolves by primary key or returns NOT_FOUND / "
        "INVALID_ARGUMENT, and every response declares resolution_mode and fallback_used. "
        "Verified end-to-end over the live /mcp endpoint. Regression: "
        "tests/test_exact_identity_resolution.py. The previous `corrected` disposition on this "
        "report was premature -- it was closed on 2026-12-08 by a no-op cluster repair while the "
        "defect remained fully present."
    ),
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="write changes (default: dry run)")
    args = ap.parse_args()

    store = ConsolidationStore(DB)
    if not store.available():
        print(f"consolidation store unavailable at {DB}", file=sys.stderr)
        return 1

    reports = store.list_anomaly_reports(limit=500)
    to_reopen, to_restate, kept = [], [], []
    for r in reports:
        notes = str(r.get("disposition_notes") or "")
        rid = r["report_id"]
        if rid in GENUINELY_FIXED:
            if GENUINELY_FIXED[rid][:40] in notes:
                kept.append((r, "fix already recorded"))
            else:
                to_restate.append(r)
            continue
        if r.get("disposition") != "corrected":
            kept.append((r, f"disposition is '{r.get('disposition')}', not 'corrected'"))
            continue
        if REOPEN_NOTE[:40] in notes:
            kept.append((r, "already reopened"))
            continue
        if NO_OP_REPAIR.search(notes):
            to_reopen.append(r)
        else:
            kept.append((r, "notes do not show a no-op repair; left alone"))

    print(f"{'APPLY' if args.apply else 'DRY RUN'} against {DB}")
    print(f"anomaly reports examined : {len(reports)}")
    print(f"to reopen                : {len(to_reopen)}")
    print(f"to restate as fixed      : {len(to_restate)}")
    print(f"left unchanged           : {len(kept)}\n")

    for r, why in kept:
        print(f"  KEEP    {r['report_id']}  ({why})")
    for r in to_restate:
        print(f"  RESTATE {r['report_id']}  (genuinely fixed in code; notes replaced)")
    for r in to_reopen:
        print(f"  REOPEN  {r['report_id']}  [{r.get('anomaly_type')}] {str(r.get('query_text'))[:58]}")

    if not args.apply:
        print("\nNo changes written. Re-run with --apply.")
        return 0

    for r in to_restate:
        rid = r["report_id"]
        store.record_revision(
            target_type="AnomalyReport",
            target_id=rid,
            action="restate_verified_correction",
            prior_snapshot={
                "disposition": r.get("disposition"),
                "disposition_notes": r.get("disposition_notes"),
                "updated_at": r.get("updated_at"),
            },
            new_snapshot={"disposition": "corrected"},
            rationale=GENUINELY_FIXED[rid],
        )
        store.update_anomaly_disposition(rid, "corrected", GENUINELY_FIXED[rid])
        print(f"  restated {rid}")

    for r in to_reopen:
        rid = r["report_id"]
        store.record_revision(
            target_type="AnomalyReport",
            target_id=rid,
            action="reopen_false_correction",
            prior_snapshot={
                "disposition": r.get("disposition"),
                "disposition_notes": r.get("disposition_notes"),
                "updated_at": r.get("updated_at"),
                "anomaly_type": r.get("anomaly_type"),
                "entity_ids": r.get("entity_ids"),
            },
            new_snapshot={"disposition": "pending_investigation"},
            rationale=REOPEN_NOTE,
        )
        store.update_anomaly_disposition(rid, "pending_investigation", REOPEN_NOTE)
        print(f"  reopened {rid}")

    after = {
        r["report_id"]: r["disposition"] for r in store.list_anomaly_reports(limit=500)
    }
    print("\ndispositions after:")
    print(json.dumps(after, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
