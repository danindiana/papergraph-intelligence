# Operational Diagnosis — §5, §6

## O1. The consolidation stall (CONFIRMED → REPAIRED → TESTED)

### Root cause

**The consolidation worker process did not exist.** Not deadlocked, not
throttled, not blocked on a lock — absent.

Evidence chain:

1. `ps -eo pid,lstart,etime,cmd` showed three project processes on worlock:
   `cosmos_server.py` (PID 8379), `python -m pgis serve` (PID 10665), and
   `paper_proc_smrtevict.py` (PID 11398, the **ingestion** worker, running since
   Dec 9 18:40). No `paper_consolidator` process of any kind.
2. `~/.config/paper_processor/paper_consolidator.pid` held PID 269399;
   `ps -p 269399` returned nothing.
3. `~/.config/paper_processor/paper_consolidator.log` last written
   **2026-12-08 20:21**, final line:
   `Received signal 15; shutting down paper_consolidator gracefully...`
4. `consolidation_control` recorded `service_state='stopped'`,
   `last_heartbeat_at='2026-12-08T20:21:28'`,
   `last_checkpoint_at='2026-12-08T20:17:15'`.

So the worker was sent SIGTERM at 20:21:28 on Dec 8, shut down cleanly, and
nothing ever started it again. Meanwhile `paper_proc_smrtevict.py` kept ingesting
(papers.db `max(updated_at)` = 2026-12-11T20:08:42). That is exactly the
reported signature: completed papers climbing, consolidated papers pinned at
34,027, checkpoint frozen at Dec 8 20:17:15.

### Why nothing restarted it

**`configs/paper-consolidator.service` was never installed.** Verified absent
from `/etc/systemd/system/` and from `~/.config/systemd/user/`. The consolidator
was only ever launched by hand through `scripts/consolidator.sh start`, which
`setsid`s a bare process with no supervisor.

And the repo unit would not have prevented this even if installed. It carries
three defects:

| # | Defect | Consequence |
|---|---|---|
| 1 | `Restart=on-failure` | The Dec 8 stop was a **clean** SIGTERM exit (status 0). `on-failure` does not restart a successful exit, so this exact incident would have recurred identically. |
| 2 | No `NEO4J_PASSWORD`, no `EnvironmentFile=` | The unit would fall through to `DEFAULT_NEO4J_PASSWORD` at `paper_consolidator/config.py:124`. The manual launches only worked by inheriting a shell environment. |
| 3 | No `RequiresMountsFor=/mnt/nvme_staging`, no `After=docker.service` | Both stores live on that mount behind a Docker-hosted Neo4j; a boot-time start could precede either. |

### Hypotheses ruled out

| Candidate cause (§5) | Verdict |
|---|---|
| Deadlocked / blocked transaction | **Ruled out** — no process existed to hold one; `consolidation.db-wal` was 0 bytes. |
| SQLite locking / WAL contention | **Ruled out** — same; and a `run-once` batch committed immediately on first try. |
| Exhausted retry budget | **Ruled out** — `paper_checkpoints.attempts` is 0 on every row. |
| Stale cached counter | **Ruled out** — 34,027 is a live `COUNT(*)` over `paper_checkpoints`, reproduced directly in SQLite. |
| Incorrect checkpoint implementation | **Ruled out** — checkpoints resumed correctly from the frozen watermark with no replay or gap. |
| Queue-selection defect | **Ruled out** — the first bounded batch selected 5 genuinely unconsolidated papers. |
| Schema mismatch | **Ruled out** — `schema_version`/`algo_version` both `1.0.0` in control and in every checkpoint row. |
| Deployed code ≠ repo code | **Ruled out** — `pgis.service` executes the repo working tree in place. |
| Legitimate counter-semantics difference | **Ruled out for this symptom**, though real elsewhere (see BASELINE 2.3). |
| Stale process monitor | **Partly true but not causal** — `pp-live-state.timer` fires every 60 s and tracks `paper_processor.py`, a *different* program from the running `paper_proc_smrtevict.py`. Its `NOT RUNNING` report was correct about the program it watches and says nothing about consolidation. It was a red herring, not the defect. |
| A stopped worker / disabled scheduler | **CONFIRMED — this is the cause.** |

### A historical crash, already fixed

The log also holds three `KeyError: 'incompatible_groups'` tracebacks from
Dec 7 at `paper_consolidator/auditor.py:67`, each killing the whole daemon from
inside `run_audit_cycle`. The current code at that location reads

```python
groups_cnt = len(
    c.get("distinct_expansions")
    or c.get("incompatible_groups")
    or c.get("incompatible_entities")
    or []
)
```

so the defect was repaired in commit `c4cb29f`. It is **not** the cause of the
Dec 8–11 stall and needed no further work. It is worth noting only because it
shows the daemon has historically died from an unhandled exception in an
*auxiliary* audit cycle — a second argument for `Restart=always` over
`Restart=on-failure`.

### Repair applied

1. **Validated the pipeline before changing supervision.** Backed up
   `consolidation.db` (400,973,824 B, sha256
   `6e0cb5432706f999ef6a5f3dcb0bd752d5100aac05749229d392b3961beb070b`, at
   `/mnt/nvme_staging/paper_processor_data/backups/consolidation.db.pre-repair-20261211T202716`),
   then ran the bounded, restartable `run-once --batch-size 5`:

   ```json
   {"processed": 5, "failed": 0, "papers_per_min": 74.03,
    "neo4j_projection": {"synced": true, "incremental": true,
      "counts": {"canonical_concepts": 42, "senses": 29, "assignments": 18,
                 "mechanisms": 33, "relationships": 61}}}
   ```

   Checkpoints moved 34,027 → 34,032 and the Neo4j watermark advanced.
   **No code defect blocks consolidation.**

2. **Wrote a corrected system unit**, `configs/paper-consolidator-system.service`,
   fixing all three defects above, and installed it as
   `/etc/systemd/system/paper-consolidator.service` (`enable --now`).

3. **Tested the actual failure mode.** Sent SIGTERM to the running worker — the
   precise Dec 8 signal:

   ```
   Received signal 15; shutting down paper_consolidator gracefully...
   paper-consolidator.service: Deactivated successfully.
   paper-consolidator.service: Scheduled restart job, restart counter is at 1.
   Started Paper Processor Scientific Knowledge Consolidator (G2/G3/G4).
   ```

   Recovered automatically with a new PID. Under the repo's `Restart=on-failure`
   this would have stayed down.

4. **Confirmed the backlog drains.** Checkpoints 34,027 → 34,147 and climbing;
   `service_state='running'`, `current_task='consolidating:attp4-02.pdf'`,
   heartbeat current, 62.26 papers/min.

### Rollback

```
sudo systemctl disable --now paper-consolidator.service
sudo rm /etc/systemd/system/paper-consolidator.service
sudo systemctl daemon-reload
```

Safe at any point: every batch commits independently, no lock outlives the
process, and restart resumes from `paper_checkpoints`. To restore the pre-repair
store, stop the unit and copy the backup over `consolidation.db`.

## O2. Queue and failure state are unrepresentable (CONFIRMED — schema gap)

Independent of the stall. `paper_checkpoints` contains 34,027+ rows, **all**
`status='completed'`; a row is written only on success. Therefore:

- \(Q_t\), eligible-unconsolidated, is stored nowhere. It is only derivable as
  `papers.db ∖ paper_checkpoints`.
- \(F_t\), unresolved failures, is **unrepresentable**. The `attempts`,
  `last_error` and `provenance_status` columns exist but never carry failure
  state.
- There is no dead-letter queue.

Measured by identity-based set reconciliation (not counter subtraction), at
baseline:

| Quantity | Value |
|---|---:|
| papers.db papers (`COUNT(*)` = `COUNT(DISTINCT paper_hash)`) | 34,332 |
| …with a consolidation checkpoint | 34,027 |
| …**without** one — the real \(Q_t\) | **305** |
| checkpoints with no papers.db row | **0** |
| papers.db "complete" by the DocStore five-section definition | 34,308 |
| complete **and** unconsolidated | 287 |

Referential integrity between the two stores is perfect in that direction — zero
orphaned checkpoints. The backlog was 305 papers, not thousands, so throughput
was never the issue; liveness was.

`assess_pipeline_health` now reports `queue_depth` from this reconciliation and
warns when a nonzero backlog has no live worker. A dead-letter table remains
unbuilt — recorded in `KNOWN-LIMITATIONS.md`.

## O3. Health indicators (CONFIRMED → REPAIRED → TESTED)

### What was misleading

- `/health` returned `{"status":"ok","service":"pgis"}` throughout the
  three-day stall. True of the HTTP process, and read by the audit as a
  statement about the system.
- `consolidation_control.service_state` is self-reported by the worker. Here it
  was *honest* (`stopped`) because the shutdown was graceful — but a worker
  killed with SIGKILL, OOM-reaped, or hung would leave `running` written with a
  stale heartbeat beside it, and nothing compared the two.
- `papers_per_min` retained `1557.47` for three days after the worker stopped.
  Read as a live rate it suggests a fast, healthy pipeline.

### What was added

`paper_consolidator/health.py` — `assess_pipeline_health()`, which derives
liveness from **stored timestamps rather than self-reported state** and returns
two deliberately independent verdicts:

- `process_healthy` — a worker is alive and heart-beating (≤ 300 s).
- `pipeline_progressing` — it is also committing checkpoints (≤ 3600 s).

plus `worker_liveness` ∈ {`live`, `stale_heartbeat`, `stopped`, `paused`,
`unknown`}, `reported_state_trustworthy` (false whenever `service_state` says
running but the heartbeat is stale), heartbeat/checkpoint ages and thresholds,
`queue_depth`, `failed_papers`, and a `throughput_note` stating plainly that
`papers_per_min` is a last-batch figure and not a current rate.

Wired in at three levels:

1. `ConsolidationStore.get_coverage_stats()` returns `pipeline_health`, so
   authenticated `/api/consolidation/status` carries it with no endpoint change.
2. `RetrievalService.get_status_snapshot()` lifts
   `consolidation_worker_liveness`, `consolidation_pipeline_progressing`,
   `consolidation_queue_depth` and `consolidation_warnings` into `freshness`,
   which rides on **every** MCP tool response — so an agent learns the canonical
   layer is behind ingestion without calling a status endpoint.
3. `/health` now states its own scope (`process_liveness_only`) with a note
   pointing at `pipeline_health`. It remains unauthenticated and leaks nothing:
   both added fields are fixed strings, and
   `tests/test_pgis_security_hardening.py` was updated to assert the exact key
   set plus the absence of every manifest/version/count/path key, preserving the
   original G5 intent rather than weakening it.

### Tests

`tests/test_pipeline_health.py`, 10 cases, including the Dec 8 stall replayed as
a fixture (asserting `stopped`, `not progressing`, and that the 305-paper
backlog is named in the warnings) and the harder case the real incident did not
produce — `service_state='running'` with a stale heartbeat must report
`stale_heartbeat`, `process_healthy=False`, `reported_state_trustworthy=False`.

Full suite after the change: **155 passed, 6 xfailed** (baseline was 109 passed,
6 xfailed).

## O4. Counter semantics required for §3

For each baseline counter: authoritative source, exact query, and comparability
are recorded in `data/baseline_counters.json` and summarized in `BASELINE.md §2`.
The three findings that matter most for interpreting any future audit:

1. **`:Paper` nodes carry no `hash` property.** `count(DISTINCT p.hash)` returns
   0 with a server-side `property key does not exist` warning. The 44,549 vs
   34,332 gap cannot be reconciled on the obvious key, and subtracting the two
   counters compares differently-keyed populations. (Task 1d, open.)
2. **Theorem frame size depends on the frame.** 54,163 theorem *nodes* vs 66,009
   paper→theorem *relationships*, 0 orphans — the two differ by ~18 %, so §25's
   sampling frame must state which it uses.
3. **"Completed SQLite papers" is derived, not stored.** papers.db has no
   `status` column; completion is a five-way `LIKE` over the
   `sections_completed` JSON (`pgis/doc_store.py:233`). The audit's 34,302 is
   one particular derivation of that predicate and is not a readable counter.
