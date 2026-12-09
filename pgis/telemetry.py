"""Lightweight in-memory telemetry for PGIS status and Paper Wizard TUI."""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass


@dataclass
class RequestEvent:
    timestamp: str
    tool: str
    query_preview: str
    latency_ms: float
    client_ip: str
    ok: bool
    result_count: int = 0
    cache_hit: bool = False
    error: str = ""

    def to_dict(self) -> dict:
        return {
            "timestamp": self.timestamp,
            "tool": self.tool,
            "query_preview": self.query_preview,
            "latency_ms": round(self.latency_ms, 1),
            "client_ip": self.client_ip,
            "ok": self.ok,
            "result_count": self.result_count,
            "cache_hit": self.cache_hit,
            "error": self.error,
        }


@dataclass
class ClientSessionInfo:
    session_id: str
    client_name: str
    client_ip: str
    created_at: float
    last_seen: float
    requests: int = 0
    tools_manifest_version: str = ""
    discovered_tools: tuple[str, ...] = ()


class TelemetryStore:
    """Thread-safe ring buffer of recent PGIS requests and MCP client sessions."""

    def __init__(self, max_recent: int = 30) -> None:
        self._lock = threading.Lock()
        self.started_at = time.time()
        self.started_iso = time.strftime("%Y-%m-%dT%H:%M:%S")
        self.queries_served = 0
        self.errors_count = 0
        self.cache_hits = 0
        self.forged_sentinels_detected = 0
        self._forged_events: deque[dict] = deque(maxlen=25)
        self._latencies: deque[float] = deque(maxlen=200)
        self._recent: deque[RequestEvent] = deque(maxlen=max_recent)
        self._sessions: dict[str, ClientSessionInfo] = {}

    def record_request(
        self,
        *,
        tool: str,
        query_preview: str,
        latency_ms: float,
        client_ip: str,
        ok: bool,
        result_count: int = 0,
        cache_hit: bool = False,
        error: str = "",
    ) -> None:
        evt = RequestEvent(
            timestamp=time.strftime("%Y-%m-%dT%H:%M:%S"),
            tool=tool,
            query_preview=(query_preview or "")[:90],
            latency_ms=latency_ms,
            client_ip=client_ip,
            ok=ok,
            result_count=result_count,
            cache_hit=cache_hit,
            error=(error or "")[:160],
        )
        with self._lock:
            self.queries_served += 1
            if not ok:
                self.errors_count += 1
            if cache_hit:
                self.cache_hits += 1
            self._latencies.append(latency_ms)
            self._recent.appendleft(evt)

    def record_forged_sentinels(
        self,
        count: int,
        *,
        tool: str = "build_context",
        query_preview: str = "",
        client_ip: str = "unknown",
    ) -> None:
        if count <= 0:
            return
        with self._lock:
            self.forged_sentinels_detected += int(count)
            self._forged_events.appendleft(
                {
                    "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "count": int(count),
                    "tool": tool,
                    "query_preview": (query_preview or "")[:90],
                    "client_ip": client_ip,
                }
            )

    def touch_session(
        self, session_id: str, client_ip: str, client_name: str = ""
    ) -> None:
        now = time.time()
        with self._lock:
            existing = self._sessions.get(session_id)
            if existing is None:
                # Prune stale sessions (> 2 hours idle) to keep memory bounded
                stale = [
                    sid
                    for sid, info in self._sessions.items()
                    if now - info.last_seen > 7200
                ]
                for sid in stale:
                    self._sessions.pop(sid, None)
                self._sessions[session_id] = ClientSessionInfo(
                    session_id=session_id,
                    client_name=client_name or "unknown",
                    client_ip=client_ip,
                    created_at=now,
                    last_seen=now,
                    requests=1,
                )
            else:
                if client_name and existing.client_name == "unknown":
                    existing.client_name = client_name
                existing.last_seen = now
                existing.requests += 1

    def has_session(self, session_id: str | None) -> bool:
        if not session_id:
            return False
        with self._lock:
            return session_id in self._sessions

    def remove_session(self, session_id: str) -> None:
        with self._lock:
            self._sessions.pop(session_id, None)

    def record_tools_listed(
        self, session_id: str, manifest_version: str, tool_names: list[str]
    ) -> None:
        if not session_id:
            return
        with self._lock:
            info = self._sessions.get(session_id)
            if info is not None:
                info.tools_manifest_version = manifest_version
                info.discovered_tools = tuple(tool_names)
                info.last_seen = time.time()

    def get_session_capability(
        self, session_id: str | None
    ) -> tuple[str, set[str] | None]:
        """Return (manifest_version, discovered_tool_set_or_None) for a session."""
        if not session_id:
            return "", None
        with self._lock:
            info = self._sessions.get(session_id)
            if info is None:
                return "", None
            tools = set(info.discovered_tools) if info.discovered_tools else None
            return info.tools_manifest_version, tools

    def snapshot(self) -> dict:
        now = time.time()
        with self._lock:
            lats = sorted(self._latencies)
            avg_ms = (sum(lats) / len(lats)) if lats else 0.0
            p95_ms = lats[int(0.95 * (len(lats) - 1))] if lats else 0.0
            last_ms = self._recent[0].latency_ms if self._recent else 0.0
            active_sessions = [
                {
                    "session_id": info.session_id[:12],
                    "client_name": info.client_name,
                    "client_ip": info.client_ip,
                    "requests": info.requests,
                    "idle_seconds": round(now - info.last_seen, 1),
                    "tools_manifest_version": info.tools_manifest_version or "unlisted",
                    "discovered_tools_count": len(info.discovered_tools),
                }
                for info in self._sessions.values()
                if now - info.last_seen <= 3600
            ]
            return {
                "started_at": self.started_iso,
                "uptime_seconds": round(now - self.started_at, 1),
                "queries_served": self.queries_served,
                "errors_count": self.errors_count,
                "cache_hits": self.cache_hits,
                "forged_sentinels_detected": self.forged_sentinels_detected,
                "recent_forged_sentinel_events": list(self._forged_events)[:10],
                "latency_ms": {
                    "last": round(last_ms, 1),
                    "avg": round(avg_ms, 1),
                    "p95": round(p95_ms, 1),
                },
                "active_clients": len(active_sessions),
                "clients": active_sessions[:15],
                "recent_requests": [e.to_dict() for e in list(self._recent)[:15]],
            }
