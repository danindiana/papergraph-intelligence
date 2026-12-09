"""CLI entrypoint for PaperGraph Intelligence Service (`python -m pgis`)."""

from __future__ import annotations

import argparse
import json

import httpx

from pgis.config import PGISConfig, render_hermes_config_yaml
from pgis.server import run_server


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="python -m pgis",
        description="PaperGraph Intelligence Service (PGIS) — LAN-accessible scientific MCP server.",
    )
    sub = parser.add_subparsers(dest="cmd")

    p_serve = sub.add_parser("serve", help="Run the PGIS MCP + REST server.")
    p_serve.add_argument(
        "--host", default=None, help="Listen address (default: 0.0.0.0)."
    )
    p_serve.add_argument(
        "--port", type=int, default=None, help="Listen port (default: 8787)."
    )
    p_serve.add_argument("--token", default=None, help="Bearer token override.")
    p_serve.add_argument("--db-path", default=None, help="Path to papers.db.")
    p_serve.add_argument("--neo4j-uri", default=None, help="Neo4j Bolt URI.")
    p_serve.add_argument(
        "--ssl-certfile", default=None, help="Optional TLS cert PEM file."
    )
    p_serve.add_argument(
        "--ssl-keyfile", default=None, help="Optional TLS key PEM file."
    )
    p_serve.add_argument(
        "--no-ensure-indexes",
        action="store_true",
        help="Skip Neo4j fulltext index existence check on startup.",
    )
    p_serve.add_argument(
        "--readonly",
        action="store_true",
        help="Disable write tools (report_anomaly / POST /api/anomalies); equivalent to PGIS_READONLY=1.",
    )

    p_status = sub.add_parser(
        "status", help="Query a running PGIS server's /api/status."
    )
    p_status.add_argument(
        "--url", default=None, help="PGIS base URL (default: http://127.0.0.1:8787)."
    )
    p_status.add_argument("--token", default=None, help="Bearer token.")

    p_query = sub.add_parser(
        "query", help="Run a diagnostic retrieval query against a running PGIS server."
    )
    p_query.add_argument("query", help="Scientific query.")
    p_query.add_argument(
        "--tool",
        default="build_context",
        help="Tool: build_context, search_papers, search_concepts, find_evidence, find_counterevidence.",
    )
    p_query.add_argument(
        "--budget", type=int, default=2048, help="Token budget for build_context."
    )
    p_query.add_argument("--url", default=None, help="PGIS base URL.")
    p_query.add_argument("--token", default=None, help="Bearer token.")

    p_cfg = sub.add_parser(
        "hermes-config", help="Print Hermes Agent client setup instructions."
    )
    p_cfg.add_argument("--port", type=int, default=None)

    p_tok = sub.add_parser(
        "token", help="Show the PGIS token file path (or print token with --show)."
    )
    p_tok.add_argument(
        "--show", action="store_true", help="Print the raw token to stdout."
    )

    args = parser.parse_args()

    if args.cmd in (None, "serve"):
        cfg = PGISConfig.from_env(
            host=getattr(args, "host", None),
            port=getattr(args, "port", None),
            token=getattr(args, "token", None),
            db_path=getattr(args, "db_path", None),
            neo4j_uri=getattr(args, "neo4j_uri", None),
            ssl_certfile=getattr(args, "ssl_certfile", None),
            ssl_keyfile=getattr(args, "ssl_keyfile", None),
            ensure_fulltext_indexes=not getattr(args, "no_ensure_indexes", False),
            readonly=True if getattr(args, "readonly", False) else None,
        )
        run_server(cfg)
        return 0

    cfg = PGISConfig.from_env(
        port=getattr(args, "port", None),
        token=getattr(args, "token", None),
        require_neo4j_password=False,
    )
    base_url = (getattr(args, "url", None) or cfg.endpoint_urls()["local_base"]).rstrip(
        "/"
    )

    if args.cmd == "token":
        if args.show:
            print(cfg.api_token)
        else:
            print(f"Token file: {cfg.token_path} (use --show to print value)")
        return 0

    if args.cmd == "hermes-config":
        urls = cfg.endpoint_urls()
        print("# PaperGraph Intelligence Service — Hermes Agent Client Config")
        print(f"# Server LAN MCP endpoint: {urls['lan_mcp']}")
        print(f"# Server token file:       {cfg.token_path}\n")
        print("1. Copy the PGIS token to the Hermes client environment:")
        print('   export PGIS_API_TOKEN="<token from server pgis.token>"\n')
        print("2. Add to ~/.hermes/config.yaml on each LAN Hermes client:")
        print(render_hermes_config_yaml(urls["lan_mcp"]))
        print("3. Or register via CLI:")
        print(f"   hermes mcp add papergraph --url {urls['lan_mcp']} --auth header")
        print("   hermes mcp test papergraph")
        return 0

    if args.cmd == "status":
        r = httpx.get(
            f"{base_url}/api/status",
            headers={"Authorization": f"Bearer {cfg.api_token}"},
            timeout=10.0,
        )
        r.raise_for_status()
        print(json.dumps(r.json(), indent=2))
        return 0

    if args.cmd == "query":
        r = httpx.post(
            f"{base_url}/api/query",
            headers={"Authorization": f"Bearer {cfg.api_token}"},
            json={"query": args.query, "tool": args.tool, "token_budget": args.budget},
            timeout=25.0,
        )
        r.raise_for_status()
        data = r.json()
        if args.tool == "build_context" and "context_text" in data:
            print(data["context_text"])
        else:
            print(json.dumps(data, indent=2))
        return 0

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
