"""FastAPI LAN server exposing authenticated MCP Streamable HTTP + REST endpoints."""

from __future__ import annotations

import asyncio
import hmac
import logging
from contextlib import asynccontextmanager
from typing import Any

import anyio
import uvicorn
from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from pgis import __version__
from pgis.config import PGISConfig
from pgis.mcp_server import (
    MCPHandler,
    get_version_manifest,
)
from pgis.retrieval import RetrievalService
from pgis.telemetry import TelemetryStore

logger = logging.getLogger("pgis.server")


class QueryRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=1000)
    tool: str = Field(default="build_context")
    token_budget: int = Field(default=2048, ge=256, le=32768)
    limit: int = Field(default=8, ge=1, le=50)
    focus: str = Field(default="balanced")


class ContextRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=2000)
    token_budget: int = Field(default=2048, ge=256, le=32768)
    focus: str = Field(default="balanced")
    include_passages: bool = Field(default=True)
    include_code: bool = Field(default=False)


class ConsolidationControlRequest(BaseModel):
    paused: bool | None = None
    rate_limit_per_min: float | None = Field(default=None, ge=1.0, le=600.0)
    backfill_batch_size: int | None = Field(default=None, ge=1, le=500)
    llm_enabled: bool | None = None


class AnomalyReportRequest(BaseModel):
    query_text: str = Field(..., min_length=1, max_length=500)
    tool_used: str = Field(..., min_length=1, max_length=64)
    anomaly_type: str = Field(..., min_length=1, max_length=64)
    explanation: str = Field(..., min_length=10, max_length=1500)
    entity_ids: list[str] = Field(default_factory=list)
    supporting_evidence: str = Field(default="", max_length=1500)


def _extract_token(request: Request) -> str:
    auth = request.headers.get("authorization", "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    api_key = request.headers.get("x-api-key", "").strip()
    if api_key:
        return api_key
    return ""


_LOCALHOST_IPS = ("127.0.0.1", "::1", "localhost")
_PROXY_HDRS = (
    "x-forwarded-for",
    "x-real-ip",
    "forwarded",
    "x-forwarded-host",
    "cf-connecting-ip",
)


def _client_ip(request: Request) -> str:
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def _is_proxied(request: Request) -> bool:
    return any(h in request.headers for h in _PROXY_HDRS)


def _constant_time_token_eq(supplied: str, expected: str) -> bool:
    """Timing-safe UTF-8 byte comparison that never raises TypeError on non-ASCII input."""
    if not supplied or not expected:
        return False
    try:
        return hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))
    except Exception:
        return False


def _verify_auth(request: Request, config: PGISConfig) -> None:
    # Never honor a localhost bypass when proxy headers are present (G2).
    if (
        config.allow_unauthenticated_localhost
        and not _is_proxied(request)
        and _client_ip(request) in _LOCALHOST_IPS
    ):
        return
    supplied = _extract_token(request)
    if not _constant_time_token_eq(supplied, config.api_token):
        raise HTTPException(
            status_code=401,
            detail="Unauthorized: valid Bearer token or X-API-Key header required.",
            headers={"WWW-Authenticate": 'Bearer realm="pgis"'},
        )


def _verify_control_auth(request: Request, config: PGISConfig) -> None:
    """Strict authorization for the write control plane (never unauthenticated, never proxied)."""
    if _is_proxied(request) or _client_ip(request) not in _LOCALHOST_IPS:
        raise HTTPException(
            status_code=403,
            detail="Consolidation control is restricted to direct (non-proxied) localhost clients.",
        )
    if config.control_token:
        supplied_ctrl = request.headers.get(
            "x-pgis-control-token", ""
        ).strip() or _extract_token(request)
        if not _constant_time_token_eq(supplied_ctrl, config.control_token):
            raise HTTPException(
                status_code=401,
                detail="Unauthorized: valid PGIS_CONTROL_TOKEN required for control plane.",
                headers={"WWW-Authenticate": 'Bearer realm="pgis-control"'},
            )
        return
    supplied = _extract_token(request)
    if not _constant_time_token_eq(supplied, config.api_token):
        raise HTTPException(
            status_code=401,
            detail="Unauthorized: valid Bearer token required for control plane.",
            headers={"WWW-Authenticate": 'Bearer realm="pgis"'},
        )


def create_app(config: PGISConfig) -> FastAPI:
    retrieval = RetrievalService(config)
    telemetry = TelemetryStore(max_recent=30)
    mcp = MCPHandler(retrieval, telemetry, readonly=config.readonly)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await anyio.to_thread.run_sync(retrieval.startup)
        try:
            yield
        finally:
            await anyio.to_thread.run_sync(retrieval.shutdown)

    app = FastAPI(
        title="PaperGraph Intelligence Service (PGIS)",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
    )
    app.state.config = config
    app.state.retrieval = retrieval
    app.state.telemetry = telemetry
    app.state.mcp = mcp

    # ── Minimal unauthenticated liveness probe ───────────────────────────────

    @app.get("/health")
    async def health() -> dict[str, Any]:
        # Intentionally minimal (G5): capability/tool manifest lives on authenticated /api/capabilities.
        return {
            "status": "ok",
            "service": "pgis",
        }

    @app.get("/api/capabilities")
    async def api_capabilities(request: Request) -> dict[str, Any]:
        """Expose server, schema, algorithm, ranking, and tool-manifest versions plus refresh instructions."""
        _verify_auth(request, config)
        manifest = get_version_manifest(readonly=config.readonly)
        return {
            "service": "pgis",
            **manifest,
            "mcp_capability_refresh_procedure": [
                "1. Verify server manifest via GET /api/capabilities or MCP initialize.",
                f"2. In Hermes Agent or remote MCP clients, reconnect the `papergraph` MCP server (e.g., restart Hermes session or run `hermes mcp reconnect papergraph` / re-invoke `tools/list`) so cached pre-upgrade 8-tool manifests are replaced by all {manifest['tool_count']} active tools.",
                "3. Verify no client-side tool allowlist filters out `resolve_concept`, `search_mechanisms`, `find_equivalences`, `get_mechanism`, `find_compositions`, `get_provenance`, or `report_anomaly`.",
                "4. Update Hermes skill `papergraph-research` to v0.3.2+.",
            ],
        }

    # ── MCP Streamable HTTP Endpoint (/mcp) ──────────────────────────────────

    @app.head("/mcp")
    async def mcp_head(request: Request) -> Response:
        _verify_auth(request, config)
        return Response(status_code=200, media_type="application/json")

    @app.get("/mcp")
    async def mcp_get(request: Request) -> Response:
        _verify_auth(request, config)
        accept = (request.headers.get("accept") or "").lower()
        if "text/event-stream" in accept:
            # Streamable HTTP optional server-initiated event stream (idle keepalive)
            async def _sse_keepalive():
                yield ": pgis-mcp-stream-ready\n\n"
                try:
                    while True:
                        await asyncio.sleep(25)
                        if await request.is_disconnected():
                            break
                        yield ": keepalive\n\n"
                except asyncio.CancelledError:
                    return

            return StreamingResponse(
                _sse_keepalive(),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )
        return Response(status_code=405, headers={"Allow": "POST, GET, HEAD, DELETE"})

    @app.delete("/mcp")
    async def mcp_delete(
        request: Request,
        mcp_session_id: str | None = Header(default=None, alias="Mcp-Session-Id"),
    ) -> Response:
        _verify_auth(request, config)
        if mcp_session_id:
            telemetry.remove_session(mcp_session_id)
        return Response(status_code=204)

    @app.post("/mcp")
    async def mcp_post(
        request: Request,
        mcp_session_id: str | None = Header(default=None, alias="Mcp-Session-Id"),
    ) -> Response:
        _verify_auth(request, config)
        try:
            body = await request.json()
        except Exception:
            return JSONResponse(
                status_code=400,
                content={
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "Parse error: invalid JSON."},
                },
            )

        ip = _client_ip(request)
        raw_ct = (request.headers.get("x-pgis-client-tools") or "").strip()
        declared_tools = (
            {t.strip() for t in raw_ct.split(",") if t.strip()} if raw_ct else None
        )
        if isinstance(body, list):
            responses = []
            sid = mcp_session_id
            for msg in body:
                if not isinstance(msg, dict):
                    continue
                resp, sid = await anyio.to_thread.run_sync(
                    lambda m=msg, s=sid: mcp.handle_jsonrpc(
                        m,
                        session_id=s,
                        client_ip=ip,
                        declared_client_tools=declared_tools,
                    )
                )
                if resp is not None:
                    responses.append(resp)
            headers = {"X-PGIS-Tool-Manifest-Version": mcp.active_manifest_version}
            if sid:
                headers["Mcp-Session-Id"] = sid
            if not responses:
                return Response(status_code=202, headers=headers)
            return JSONResponse(content=responses, headers=headers)

        if not isinstance(body, dict):
            return JSONResponse(
                status_code=400,
                content={
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": "Invalid Request."},
                },
            )

        # MCP Streamable HTTP Session Management spec:
        # When a client sends an unknown/pre-restart Mcp-Session-Id on a non-initialize
        # request (e.g. a stale remote Hermes session retaining an old 8-tool manifest),
        # return HTTP 404 so the MCP client automatically re-initializes and runs tools/list.
        req_method = str(body.get("method") or "")
        if (
            mcp_session_id
            and req_method != "initialize"
            and not telemetry.has_session(mcp_session_id)
        ):
            return JSONResponse(
                status_code=404,
                headers={"X-PGIS-Tool-Manifest-Version": mcp.active_manifest_version},
                content={
                    "jsonrpc": "2.0",
                    "id": body.get("id"),
                    "error": {
                        "code": -32001,
                        "message": (
                            f"Unknown or expired Mcp-Session-Id (server manifest {mcp.active_manifest_version}). "
                            f"Re-initialize MCP session and invoke tools/list to discover all {len(mcp.active_tool_definitions)} tools."
                        ),
                    },
                },
            )

        resp, sid = await anyio.to_thread.run_sync(
            lambda: mcp.handle_jsonrpc(
                body,
                session_id=mcp_session_id,
                client_ip=ip,
                declared_client_tools=declared_tools,
            )
        )
        headers = {"X-PGIS-Tool-Manifest-Version": mcp.active_manifest_version}
        if sid:
            headers["Mcp-Session-Id"] = sid
        if resp is None:
            return Response(status_code=202, headers=headers)
        return JSONResponse(content=resp, headers=headers)

    # ── Authenticated REST Endpoints (TUI, Diagnostics, Non-Tool Models) ─────

    @app.get("/api/status")
    async def api_status(request: Request, refresh: bool = False) -> dict[str, Any]:
        _verify_auth(request, config)
        snap = await anyio.to_thread.run_sync(
            lambda: retrieval.get_status_snapshot(force=refresh)
        )
        endpoints = config.endpoint_urls()
        return {
            "service": "pgis",
            "version": __version__,
            "versions": get_version_manifest(readonly=config.readonly),
            "status": "running",
            "listening": {
                "host": config.host,
                "port": config.port,
                "tls_enabled": bool(config.ssl_certfile and config.ssl_keyfile),
                "auth_required": not config.allow_unauthenticated_localhost,
                "readonly_mode": config.readonly,
                "token_file": str(config.token_path),
                **endpoints,
            },
            "tools": list(mcp.active_tool_names),
            **snap,
            "telemetry": telemetry.snapshot(),
        }

    @app.post("/api/query")
    async def api_query(req: QueryRequest, request: Request) -> dict[str, Any]:
        _verify_auth(request, config)
        if config.readonly:
            raise HTTPException(
                status_code=403,
                detail="Anomaly submission is disabled because PGIS is running in read-only mode (PGIS_READONLY=1).",
            )
        ip = _client_ip(request)
        tool = req.tool
        if tool == "search_papers":
            args = {"query": req.query, "limit": req.limit}
        elif tool == "search_concepts":
            args = {"query": req.query, "limit": req.limit}
        elif tool == "expand_concept":
            args = {"concept": req.query, "limit": req.limit}
        elif tool == "find_evidence":
            args = {"question": req.query, "limit": req.limit}
        elif tool == "find_counterevidence":
            args = {"claim_or_topic": req.query, "limit": req.limit}
        elif tool == "resolve_concept":
            args = {"term": req.query}
        elif tool == "search_mechanisms":
            args = {"query": req.query, "limit": req.limit}
        elif tool == "find_equivalences":
            args = {"query": req.query, "limit": req.limit}
        elif tool == "get_mechanism":
            args = {"mechanism": req.query}
        elif tool == "find_compositions":
            args = {"goal": req.query, "limit": req.limit}
        elif tool == "get_provenance":
            args = {"identifier": req.query}
        else:
            tool = "build_context"
            args = {
                "question": req.query,
                "token_budget": req.token_budget,
                "focus": req.focus,
            }
        try:
            return await anyio.to_thread.run_sync(
                lambda: mcp.dispatch_tool(tool, args, client_ip=ip)
            )
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc))

    @app.post("/api/context")
    async def api_context(req: ContextRequest, request: Request) -> dict[str, Any]:
        """Retrieval-first context injection endpoint for non-tool-calling local LLMs."""
        _verify_auth(request, config)
        if config.readonly:
            raise HTTPException(
                status_code=403,
                detail="Anomaly submission is disabled because PGIS is running in read-only mode (PGIS_READONLY=1).",
            )
        ip = _client_ip(request)
        args = {
            "question": req.question,
            "token_budget": req.token_budget,
            "focus": req.focus,
            "include_passages": req.include_passages,
            "include_code": req.include_code,
        }
        try:
            return await anyio.to_thread.run_sync(
                lambda: mcp.dispatch_tool("build_context", args, client_ip=ip)
            )
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc))

    @app.get("/api/consolidation/status")
    async def api_consolidation_status(request: Request) -> dict[str, Any]:
        """Return live consolidation coverage, provenance audit, and service status."""
        _verify_auth(request, config)
        snap = await anyio.to_thread.run_sync(
            lambda: retrieval.get_status_snapshot(force=True)
        )
        return {
            "freshness": snap.get("freshness", {}),
            "consolidation": snap.get("consolidation", {}),
        }

    @app.get("/api/consolidation/inspect")
    async def api_consolidation_inspect(
        request: Request, limit: int = 20
    ) -> dict[str, Any]:
        """Inspect unresolved concept candidates, ambiguous senses, and candidate/verified equivalences."""
        _verify_auth(request, config)
        lim = max(1, min(100, int(limit)))
        return await anyio.to_thread.run_sync(
            lambda: retrieval.consolidation.inspect_unresolved(limit=lim)
        )

    @app.post("/api/consolidation/control")
    async def api_consolidation_control(
        req: ConsolidationControlRequest, request: Request
    ) -> dict[str, Any]:
        """Direct localhost-only, token-gated control plane for Paper Wizard TUI."""
        _verify_control_auth(request, config)
        from paper_consolidator.store import ConsolidationStore

        def _apply() -> dict[str, Any]:
            wstore = ConsolidationStore(config.consolidation_db_path, read_only=False)
            upd: dict[str, Any] = {}
            if req.paused is not None:
                upd["paused"] = req.paused
                upd["service_state"] = "paused" if req.paused else "running"
            if req.rate_limit_per_min is not None:
                upd["rate_limit_per_min"] = req.rate_limit_per_min
            if req.backfill_batch_size is not None:
                upd["backfill_batch_size"] = req.backfill_batch_size
            if req.llm_enabled is not None:
                upd["llm_enabled"] = req.llm_enabled
            ctrl = wstore.update_control(**upd)
            if upd:
                wstore.log_activity(
                    "tui_control", f"Updated consolidation control: {upd}"
                )
            return ctrl

        return await anyio.to_thread.run_sync(_apply)

    @app.post("/api/anomalies")
    async def api_submit_anomaly(
        req: AnomalyReportRequest, request: Request
    ) -> dict[str, Any]:
        """Controlled, validated, deduplicated, rate-limited anomaly feedback intake.

        Treats submissions strictly as untrusted audit leads; never directly mutates
        canonical concepts, mechanisms, or graph relationships.
        """
        _verify_auth(request, config)
        if config.readonly:
            raise HTTPException(
                status_code=403,
                detail="Anomaly submission is disabled because PGIS is running in read-only mode (PGIS_READONLY=1).",
            )
        ip = _client_ip(request)
        return await anyio.to_thread.run_sync(
            lambda: retrieval.report_anomaly(
                query_text=req.query_text,
                tool_used=req.tool_used,
                anomaly_type=req.anomaly_type,
                explanation=req.explanation,
                entity_ids=req.entity_ids,
                supporting_evidence=req.supporting_evidence,
                reporter_id=f"rest:{ip}",
            )
        )

    @app.get("/api/anomalies")
    async def api_list_anomalies(
        request: Request, disposition: str | None = None, limit: int = 30
    ) -> dict[str, Any]:
        """Inspect recorded anomaly audit leads and their investigation dispositions."""
        _verify_auth(request, config)
        lim = max(1, min(100, int(limit)))
        reports = await anyio.to_thread.run_sync(
            lambda: retrieval.consolidation.list_anomaly_reports(
                status=disposition, limit=lim
            )
        )
        return {"count": len(reports), "anomalies": reports}

    @app.get("/api/hermes-config")
    async def api_hermes_config(request: Request) -> dict[str, Any]:
        """Return safe Hermes client configuration templates using ${PGIS_API_TOKEN}."""
        _verify_auth(request, config)
        urls = config.endpoint_urls()
        lan_mcp = urls["lan_mcp"]
        return {
            "lan_mcp_url": lan_mcp,
            "local_mcp_url": urls["local_mcp"],
            "token_file": str(config.token_path),
            "hermes_cli_command": (
                f"hermes mcp add papergraph --url {lan_mcp} --auth header"
            ),
            "config_yaml_snippet": (
                "mcp_servers:\n"
                "  papergraph:\n"
                f"    url: {lan_mcp}\n"
                "    headers:\n"
                '      Authorization: "Bearer ${PGIS_API_TOKEN}"\n'
                "    connect_timeout: 15\n"
                "    timeout: 120\n"
            ),
        }

    return app


def run_server(config: PGISConfig) -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    urls = config.endpoint_urls()
    logger.info(
        "Starting PGIS v%s on %s:%d (LAN MCP: %s, token file: %s)",
        __version__,
        config.host,
        config.port,
        urls["lan_mcp"],
        config.token_path,
    )
    app = create_app(config)
    uv_kwargs: dict[str, Any] = {
        "host": config.host,
        "port": config.port,
        "log_level": "info",
    }
    if config.ssl_certfile and config.ssl_keyfile:
        uv_kwargs["ssl_certfile"] = config.ssl_certfile
        uv_kwargs["ssl_keyfile"] = config.ssl_keyfile
    uvicorn.run(app, **uv_kwargs)
