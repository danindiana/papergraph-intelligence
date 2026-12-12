"""Pipeline liveness assessment (§5).

A live HTTP endpoint is not evidence of a healthy consolidation pipeline, and a
`service_state` column is not evidence that the worker writing it is still
alive. Between 2026-12-08 20:21 and 2026-12-11 20:28 the consolidator was
absent while ingestion advanced by ~300 papers; `/health` returned
`{"status":"ok"}` throughout.

This module derives pipeline health from timestamps rather than trusting any
self-reported state, so a worker that dies without updating its row is reported
as stale rather than running.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

#: A heartbeat older than this means the recorded `service_state` is no longer
#: trustworthy. The consolidator's loop writes a heartbeat each batch, which at
#: the shipped default rate (60 papers/min, batch 25) is well under a minute,
#: so five minutes is slack rather than a tight bound.
HEARTBEAT_STALE_AFTER_S = 300.0

#: Beyond this, the pipeline has not committed progress for long enough that a
#: human should look even if the process is alive — it may be wedged on a
#: long-running task or starved.
CHECKPOINT_STALE_AFTER_S = 3600.0

LIVENESS_LIVE = "live"
LIVENESS_STALE = "stale_heartbeat"
LIVENESS_STOPPED = "stopped"
LIVENESS_PAUSED = "paused"
LIVENESS_UNKNOWN = "unknown"


def _parse_ts(raw: Any) -> datetime | None:
    """Parse the naive local-time ISO strings the control table stores."""
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt


def _age_s(raw: Any, *, now: datetime | None = None) -> float | None:
    dt = _parse_ts(raw)
    if dt is None:
        return None
    ref = now or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.astimezone()
    return max(0.0, (ref - dt).total_seconds())


def assess_pipeline_health(
    control: dict[str, Any],
    *,
    queue_depth: int | None = None,
    failed: int = 0,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Derive pipeline liveness from timestamps, not from self-reported state.

    `queue_depth` is the count of ingested papers with no consolidation
    checkpoint — the only representation of the eligible-but-unconsolidated
    population, since `paper_checkpoints` only ever receives a row on success.
    """
    state = str(control.get("service_state") or "").strip().lower()
    paused = bool(control.get("paused"))
    heartbeat_age = _age_s(control.get("last_heartbeat_at"), now=now)
    checkpoint_age = _age_s(control.get("last_checkpoint_at"), now=now)

    warnings: list[str] = []
    heartbeat_fresh = heartbeat_age is not None and heartbeat_age <= HEARTBEAT_STALE_AFTER_S

    if state in ("", "unknown"):
        liveness = LIVENESS_UNKNOWN
    elif state == "stopped":
        liveness = LIVENESS_STOPPED
    elif paused:
        liveness = LIVENESS_PAUSED
    elif heartbeat_age is None:
        liveness = LIVENESS_UNKNOWN
        warnings.append(
            "service_state reports 'running' but no heartbeat timestamp has ever been "
            "written; liveness cannot be established."
        )
    elif heartbeat_fresh:
        liveness = LIVENESS_LIVE
    else:
        liveness = LIVENESS_STALE
        warnings.append(
            f"service_state reports '{state}' but the last heartbeat is "
            f"{heartbeat_age / 60.0:.1f} minutes old (threshold "
            f"{HEARTBEAT_STALE_AFTER_S / 60.0:.0f} min). The worker has most likely died "
            "without updating its state; treat 'running' as unreliable."
        )

    if liveness == LIVENESS_STOPPED:
        age_note = (
            f" Last committed checkpoint was {checkpoint_age / 3600.0:.1f} hours ago."
            if checkpoint_age is not None
            else ""
        )
        warnings.append(
            "The consolidation worker is not running. Ingestion may still be advancing, "
            "so the backlog grows while consolidated counts stay frozen." + age_note
        )

    if (
        liveness in (LIVENESS_LIVE, LIVENESS_STALE)
        and checkpoint_age is not None
        and checkpoint_age > CHECKPOINT_STALE_AFTER_S
    ):
        warnings.append(
            f"No consolidation checkpoint has been committed for "
            f"{checkpoint_age / 3600.0:.1f} hours despite the worker reporting '{state}'. "
            "The pipeline may be progressing on non-consolidation tasks only."
        )

    if queue_depth is not None and queue_depth > 0 and liveness != LIVENESS_LIVE:
        warnings.append(
            f"{queue_depth} ingested paper(s) are awaiting consolidation and no live worker "
            "is draining the queue."
        )

    if failed:
        warnings.append(
            f"{failed} paper(s) are in a failed consolidation state and are not being retried."
        )

    # Progress and process health are separate questions; report both verdicts.
    pipeline_progressing = bool(
        liveness == LIVENESS_LIVE
        and checkpoint_age is not None
        and checkpoint_age <= CHECKPOINT_STALE_AFTER_S
    )

    return {
        "semantics_note": (
            "Derived from stored timestamps, not from the worker's self-reported "
            "service_state. 'process_healthy' and 'pipeline_progressing' are independent: a "
            "live process that commits nothing is healthy but not progressing, and a stale "
            "heartbeat means service_state cannot be trusted at all."
        ),
        "worker_liveness": liveness,
        "process_healthy": liveness == LIVENESS_LIVE,
        "pipeline_progressing": pipeline_progressing,
        "reported_service_state": state,
        "reported_state_trustworthy": liveness != LIVENESS_STALE,
        "paused": paused,
        "current_task": str(control.get("current_task") or ""),
        "last_heartbeat_at": str(control.get("last_heartbeat_at") or ""),
        "heartbeat_age_seconds": round(heartbeat_age, 1) if heartbeat_age is not None else None,
        "heartbeat_stale_after_seconds": HEARTBEAT_STALE_AFTER_S,
        "last_checkpoint_at": str(control.get("last_checkpoint_at") or ""),
        "checkpoint_age_seconds": round(checkpoint_age, 1) if checkpoint_age is not None else None,
        "checkpoint_stale_after_seconds": CHECKPOINT_STALE_AFTER_S,
        "queue_depth": queue_depth,
        "failed_papers": failed,
        "observed_papers_per_min": control.get("papers_per_min"),
        "throughput_note": (
            "papers_per_min is the rate recorded at the last batch, not a current rate. It "
            "retains its final value after the worker stops and must not be read as live "
            "throughput."
        ),
        "warnings": warnings,
    }
