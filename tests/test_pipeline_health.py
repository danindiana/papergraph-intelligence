"""Regression suite for §5 pipeline liveness vs process health.

The December 8–11 stall is used directly as a fixture: a worker that recorded a
clean shutdown and then never came back, while ingestion kept advancing. The
assertions below are what would have surfaced that condition instead of leaving
it to be noticed three days later.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from paper_consolidator.health import (
    CHECKPOINT_STALE_AFTER_S,
    HEARTBEAT_STALE_AFTER_S,
    LIVENESS_LIVE,
    LIVENESS_PAUSED,
    LIVENESS_STALE,
    LIVENESS_STOPPED,
    LIVENESS_UNKNOWN,
    assess_pipeline_health,
)

NOW = datetime(2026, 12, 11, 20, 0, 0).astimezone()


def _ts(**delta) -> str:
    return (NOW - timedelta(**delta)).replace(tzinfo=None).isoformat(timespec="seconds")


def _control(**over) -> dict:
    base = {
        "service_state": "running",
        "paused": 0,
        "current_task": "consolidating",
        "last_heartbeat_at": _ts(seconds=5),
        "last_checkpoint_at": _ts(seconds=20),
        "papers_per_min": 60.0,
    }
    base.update(over)
    return base


def test_live_worker_is_healthy_and_progressing() -> None:
    h = assess_pipeline_health(_control(), queue_depth=0, now=NOW)
    assert h["worker_liveness"] == LIVENESS_LIVE
    assert h["process_healthy"] is True
    assert h["pipeline_progressing"] is True
    assert h["reported_state_trustworthy"] is True
    assert h["warnings"] == []


def test_the_december_8_stall_is_reported_as_stopped_with_a_warning() -> None:
    """The real frozen state: clean shutdown, three days idle, backlog growing."""
    h = assess_pipeline_health(
        _control(
            service_state="stopped",
            current_task="stopped",
            last_heartbeat_at="2026-12-08T20:21:28",
            last_checkpoint_at="2026-12-08T20:17:15",
            papers_per_min=1557.47,
        ),
        queue_depth=305,
        now=NOW,
    )
    assert h["worker_liveness"] == LIVENESS_STOPPED
    assert h["process_healthy"] is False
    assert h["pipeline_progressing"] is False
    joined = " ".join(h["warnings"])
    assert "not running" in joined
    assert "305" in joined, "the growing backlog must be named, not just the state"
    # The stale rate must not be presentable as live throughput.
    assert "not a current rate" in h["throughput_note"]


def test_stale_heartbeat_discredits_a_running_state() -> None:
    """A worker killed without updating its row must not read as healthy."""
    h = assess_pipeline_health(
        _control(
            service_state="running",
            last_heartbeat_at=_ts(seconds=HEARTBEAT_STALE_AFTER_S + 120),
            last_checkpoint_at=_ts(seconds=HEARTBEAT_STALE_AFTER_S + 200),
        ),
        queue_depth=42,
        now=NOW,
    )
    assert h["worker_liveness"] == LIVENESS_STALE
    assert h["process_healthy"] is False
    assert h["reported_service_state"] == "running"
    assert h["reported_state_trustworthy"] is False
    assert any("unreliable" in w for w in h["warnings"])


def test_live_process_committing_nothing_is_healthy_but_not_progressing() -> None:
    """§5: process health and pipeline progress are independent verdicts."""
    h = assess_pipeline_health(
        _control(
            last_heartbeat_at=_ts(seconds=5),
            last_checkpoint_at=_ts(seconds=CHECKPOINT_STALE_AFTER_S + 600),
        ),
        queue_depth=100,
        now=NOW,
    )
    assert h["process_healthy"] is True
    assert h["pipeline_progressing"] is False
    assert any("checkpoint" in w.lower() for w in h["warnings"])


def test_paused_is_distinguished_from_stopped_and_from_stale() -> None:
    h = assess_pipeline_health(_control(paused=1), queue_depth=10, now=NOW)
    assert h["worker_liveness"] == LIVENESS_PAUSED
    assert h["paused"] is True


def test_missing_heartbeat_is_unknown_not_healthy() -> None:
    h = assess_pipeline_health(
        _control(last_heartbeat_at="", last_checkpoint_at=""), queue_depth=0, now=NOW
    )
    assert h["worker_liveness"] == LIVENESS_UNKNOWN
    assert h["process_healthy"] is False


def test_unparseable_timestamp_does_not_crash_or_claim_health() -> None:
    h = assess_pipeline_health(
        _control(last_heartbeat_at="not-a-timestamp"), queue_depth=0, now=NOW
    )
    assert h["worker_liveness"] == LIVENESS_UNKNOWN
    assert h["heartbeat_age_seconds"] is None


def test_failed_papers_are_surfaced() -> None:
    h = assess_pipeline_health(_control(), queue_depth=0, failed=7, now=NOW)
    assert h["failed_papers"] == 7
    assert any("failed" in w for w in h["warnings"])


def test_backlog_without_a_live_worker_is_always_warned() -> None:
    for state in ("stopped", "running"):
        hb = _ts(seconds=5) if state == "running" else "2026-12-08T20:21:28"
        h = assess_pipeline_health(
            _control(service_state=state, last_heartbeat_at=hb, paused=1),
            queue_depth=500,
            now=NOW,
        )
        assert any("awaiting consolidation" in w for w in h["warnings"]), state


def test_health_block_is_exposed_through_coverage_stats(tmp_path) -> None:
    """The derived block must reach callers, not just exist in isolation."""
    from paper_consolidator.store import ConsolidationStore

    store = ConsolidationStore(tmp_path / "c.db")
    stats = store.get_coverage_stats(total_source_papers=10)
    assert "pipeline_health" in stats
    ph = stats["pipeline_health"]
    assert ph["queue_depth"] == 10, "10 source papers, none consolidated"
    assert ph["process_healthy"] is False
    assert "semantics_note" in ph
