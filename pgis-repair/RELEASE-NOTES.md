# Release Notes — PGIS repair, 2026-12-11/12

Branch `fix/pgis-repair-phase1` off `1a92089`, four commits. Tests **109 → 187
passed**, 6 xfailed, all green. Both services active and verified in production.

## Activated in production

`pgis.service` and the new `paper-consolidator.service` are running the repaired
code. Every change below was verified against the live deployment, not only in
tests.

### Operational

- **Consolidation restarted and supervised.** The pipeline had been dead for
  three days — no worker process existed, and no systemd unit was installed
  anywhere. `configs/paper-consolidator-system.service` corrects three defects
  in the repo's unit (`Restart=on-failure` does not restart a clean exit; no
  `NEO4J_PASSWORD`; no mount/Docker ordering). Verified by killing the worker
  with SIGTERM — the exact Dec 8 failure mode — and observing automatic
  recovery. Backlog drained from 305 papers.
- **Pipeline liveness is now derived, not self-reported.** `pipeline_health`
  separates `process_healthy` from `pipeline_progressing`, flags a `running`
  state with a stale heartbeat as untrustworthy, reports queue depth and
  checkpoint age, and states that `papers_per_min` is a last-batch figure rather
  than a live rate. Surfaced on every MCP response via `freshness`.
- **`/health` declares its own scope.** It returned `{"status":"ok"}` throughout
  the stall; it now says `process_liveness_only` and points at
  `pipeline_health`. Still unauthenticated, still leaks nothing — the no-leak
  test was tightened rather than relaxed.

### MCP contract

- **Exact-identifier resolution no longer degrades into lexical search.**
  Previously *every* concept-shaped input returned `found: true` — including
  `cc_0000000000000000` (does not exist) and `!!!not-an-id!!!` — because
  identifiers were handed to the fuzzy concept resolver, where `cc_` matched the
  acronym "CC". Identifier-shaped input now resolves by primary key or returns
  `NOT_FOUND` / `INVALID_ARGUMENT`; free text goes to discovery mode and says so.
- **A §8 response envelope** on `get_provenance`: `request_id`,
  `resolution_mode`, `requested_identifier`, `resolved_identifier`, `status`,
  `fallback_used`, `evidence_status`, `data_watermark`, `warnings`,
  `limitations`, `truncated`. Existing clients reading only `found` are
  unaffected except that it is now false when there is no result.
- **Faster, incidentally.** An exact canonical lookup is 1.65 ms where the
  lexical path it replaced is 111.64 ms over 86,797 concepts.

### Epistemic integrity

- **Anomaly reports are no longer auto-closed as `corrected`.** The auditor was
  marking genuine, unresolved defect reports corrected — all 7 of them, within
  three minutes of starting, every note ending "created 0 separated concept(s)"
  while the fabricated theorem nodes sat untouched in the graph. Five
  compounding bugs, including a key-name typo that made every note report zero
  splits for the last 446 real repairs, and a write-once audit queue that made
  reopening impossible. Production now reports **6 `confirmed` / 1 `corrected`**,
  and the one `corrected` names the actual fix and its test.
- **Extracted propositions carry explicit epistemic status.** Every theorem now
  declares an evidence category, proof status and `mathematically_verified`,
  including the 28.5 % with no classification row, which previously returned
  nothing at all. Theorems also report `attributed_paper_count` and warn when a
  name-keyed node spans multiple papers.
- **Conflict verification states its own reach.** `find_counterevidence` now
  declares `empirical_adjudication: not_implemented` and says plainly that an
  empty result is not evidence the proposition is correct.

## Behaviour changes a client may notice

| change | impact |
|---|---|
| `get_provenance` returns `found: false` for absent/malformed ids | **intended**; previously always true |
| `get_provenance` adds ~11 envelope fields | additive |
| theorems gain `evidence_category`, `proof_status`, `epistemic_warnings`, `attributed_paper_count` | additive; `epistemic_warning` (singular) preserved |
| `find_evidence` returns one row per theorem, not per attributed paper | **result-set shape**; a 426-way node previously amplified results |
| `find_counterevidence` adds `verification_subsystem_status` | additive |
| `/health` adds `scope`, `scope_note` | additive |
| every response's `freshness` gains 4 consolidation-liveness fields | additive |

No tool was removed or renamed; the manifest remains 15 tools.

## Not done, deliberately

- **The default-credential issue was not remediated.**
  `paper_consolidator/config.py:15` still defines a published
  `DEFAULT_NEO4J_PASSWORD` fallback, mirrored across twelve other tracked
  locations — the single highest-priority item. Removing it touches five
  services at once and needs coordinated authorization. Procedure in
  `SECURITY-AUDIT.md` S1.
- **No graph migration was executed.** Duplicate `:Paper` nodes (945 groups),
  theorem name conflation (≥11,784 wrong attributions) and the missing theorem
  identifier are diagnosed and sequenced in `MIGRATION-PLAN.md`, not applied.
- **No canonical records were merged.** The 1,042 duplicate normalized keys turn
  out to be the sense-disambiguation feature working, not corruption; merging
  would destroy it.
- **No fabrication rate was computed.** §25 forbids deriving one from LLM
  heuristics, and 23 % of any sample is a priori inaccessible because the source
  documents were deleted. The frame, strata, weights and seed are delivered.
- **PG-INTEL-01 was not prepared.** §37 gates it on the repair work being
  validated; open items remain.

Full list with reasons: `KNOWN-LIMITATIONS.md`. Undo instructions:
`ROLLBACK-PLAN.md`.
