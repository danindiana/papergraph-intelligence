# Rollback Plan

Everything changed in this work, and how to undo it. Ordered most-recent first,
so a full revert is a top-to-bottom read.

## State before this work

| item | value |
|---|---|
| Repo HEAD | `1a920897b7145372bab02a63821ab0e1cdf7c3bf` on `main` |
| Branch created | `fix/pgis-repair-phase1` (main is untouched) |
| Preserved unstaged | `paper_proc_smrtevict.py`, `tests/test_smrtevict_helpers.py` — unrelated user edits, never staged |
| `pgis.service` | active since 2026-12-09 18:33:47, running the repo in place |
| `paper-consolidator.service` | **did not exist** |
| consolidation.db backup | `/mnt/nvme_staging/paper_processor_data/backups/consolidation.db.pre-repair-20261211T202716`<br>400,973,824 B, sha256 `6e0cb5432706f999ef6a5f3dcb0bd752d5100aac05749229d392b3961beb070b` |
| Test baseline | 109 passed, 6 xfailed |

## R1. Revert the code (safest first step)

All changes live on a branch; `main` was never committed to.

```bash
cd ~/programs/python_programs/paper_processor
git checkout main
sudo systemctl restart pgis.service
```

That returns the running service to pre-repair behaviour in seconds, because
`pgis.service` executes the working tree in place. The branch is retained, so
nothing is lost.

To revert one change only:

```bash
git log --oneline main..fix/pgis-repair-phase1
git revert <sha>          # then restart pgis.service
```

| commit | reverting it restores |
|---|---|
| `7b43a96` | conflict-verification disclosure removed from `find_counterevidence` |
| `8ac45ad` | theorems return unannotated again; theorem Cypher returns one row per attributed paper |
| `aef56ec` | the auditor resumes closing reports as `corrected` on no-op repairs |
| `bf770b8` | `get_provenance` resumes lexical fallback; `/health` loses its scope note; `pipeline_health` disappears |

**`main` does not include the consolidator unit**, so reverting code does *not*
stop the worker. Do R2 separately if that is wanted.

## R2. Remove consolidator supervision

```bash
sudo systemctl disable --now paper-consolidator.service
sudo rm /etc/systemd/system/paper-consolidator.service
sudo systemctl daemon-reload
```

Safe at any moment: each batch commits independently, the worker holds no lock
that outlives its process, and `paper_checkpoints` is the resume point. Stopping
mid-batch loses at most the in-flight paper, which is re-selected next start.

This restores the pre-repair situation exactly — an unsupervised pipeline that
stops permanently on any exit. **That is the defect, not a safe state**; prefer
R1 alone unless the worker is causing a problem.

To pause without uninstalling:

```bash
sudo systemctl stop paper-consolidator.service       # supervision intact, worker idle
./.venv/bin/python -m paper_consolidator pause       # worker alive, loop paused
```

## R3. Restore the anomaly dispositions

`reopen_false_corrections.py` reopened 6 reports to `pending_investigation` and
restated 1. Every change wrote a `revision_history` row carrying the full prior
state **before** the update:

```sql
SELECT target_id, action, prior_snapshot_json, created_at
FROM revision_history
WHERE target_type = 'AnomalyReport'
  AND action IN ('reopen_false_correction', 'restate_verified_correction')
ORDER BY created_at;
```

Replay to restore:

```python
import json, sqlite3
from paper_consolidator.store import ConsolidationStore
store = ConsolidationStore("/mnt/nvme_staging/paper_processor_data/consolidation.db")
c = sqlite3.connect("/mnt/nvme_staging/paper_processor_data/consolidation.db")
c.row_factory = sqlite3.Row
rows = c.execute(
    "SELECT target_id, prior_snapshot_json FROM revision_history "
    "WHERE target_type='AnomalyReport' AND action IN "
    "('reopen_false_correction','restate_verified_correction') ORDER BY created_at"
).fetchall()
for r in rows:
    prior = json.loads(r["prior_snapshot_json"])
    store.update_anomaly_disposition(
        r["target_id"], prior["disposition"], prior.get("disposition_notes", "")
    )
```

No anomaly report was deleted and no `explanation` text was altered — only
`disposition` and `disposition_notes`.

Note: after R3 the *running* consolidator will re-investigate anything left at
`pending_investigation`. Stop it first (R2) if you want the restored state to
persist.

## R4. Restore the consolidation store wholesale

Only needed if consolidation data is itself suspect. **This discards all
consolidation progress since 20:27 on 2026-12-11** — roughly 300 newly
consolidated papers plus the anomaly revisions.

```bash
sudo systemctl stop paper-consolidator.service pgis.service
cd /mnt/nvme_staging/paper_processor_data
sha256sum backups/consolidation.db.pre-repair-20261211T202716
# must equal 6e0cb5432706f999ef6a5f3dcb0bd752d5100aac05749229d392b3961beb070b
mv consolidation.db consolidation.db.rollback-aside-$(date +%s)
rm -f consolidation.db-wal consolidation.db-shm
cp backups/consolidation.db.pre-repair-20261211T202716 consolidation.db
chown jeb:jeb consolidation.db
sudo systemctl start pgis.service
```

The current file is moved aside, not deleted, so the decision is reversible.
Restart the consolidator afterwards only if you want it to re-consolidate the
backlog from the restored checkpoint — it will, correctly and idempotently.

`papers.db` was **never written** by this work (opened `mode=ro` throughout), so
it needs no rollback.

## R5. What cannot be rolled back, and why that is fine

- **Consolidation progress** (checkpoints 34,027 → 34,300+). Undoing it means
  R4. The work is idempotent and re-derivable from `papers.db`, so losing it
  costs time, not data.
- **Neo4j incremental sync** performed by the consolidator while running
  (canonical concepts, senses, mechanisms, relationships projected from SQLite).
  These are derived from `consolidation.db` and regenerate on the next sync. No
  Neo4j snapshot was taken because **no migration touched the graph** — all graph
  access in this work was read-only. If R4 is used, the graph will briefly hold
  projections newer than the restored SQLite state; the next consolidator pass
  reconciles it.

## R6. Verifying a rollback

```bash
# code
git rev-parse --abbrev-ref HEAD              # expect: main
./.venv/bin/python -m pytest tests/ -q       # expect: 109 passed, 6 xfailed

# services
systemctl is-active pgis.service
systemctl is-enabled paper-consolidator.service 2>&1   # expect failure if R2 applied

# behaviour: the pre-repair defect should be back
curl -s localhost:8787/health                # expect no "scope" key
```

If the suite reports 187 passed, the code revert did not take effect — check you
are on `main` and that `pgis.service` was restarted.
