#!/usr/bin/env python3
"""Minimal local PGIS HTTP stub for testing hermes-MCP scripts without a live server."""

from __future__ import annotations

import argparse
import hmac
import json
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOOLS = [
    "search_papers",
    "search_concepts",
    "expand_concept",
    "find_evidence",
    "find_connections",
    "find_counterevidence",
    "get_source_passage",
    "build_context",
    "resolve_concept",
    "search_mechanisms",
    "find_equivalences",
    "get_mechanism",
    "find_compositions",
    "get_provenance",
    "report_anomaly",
]


def make_handler(expected_token: str):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def _send_json(self, code: int, payload: dict) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _check_auth(self) -> bool:
            auth = (self.headers.get("Authorization") or "").strip()
            if not auth.lower().startswith("bearer "):
                self._send_json(401, {"detail": "Unauthorized"})
                return False
            supplied = auth[7:].strip()
            if not hmac.compare_digest(
                supplied.encode("utf-8"), expected_token.encode("utf-8")
            ):
                self._send_json(401, {"detail": "Unauthorized"})
                return False
            return True

        def do_GET(self) -> None:
            if self.path == "/health":
                self._send_json(200, {"status": "ok", "service": "pgis"})
                return
            if self.path == "/api/capabilities":
                if not self._check_auth():
                    return
                self._send_json(
                    200,
                    {
                        "service": "pgis",
                        "server_version": "0.3.0",
                        "schema_version": "1.0.0",
                        "consolidation_algo_version": "1.0.0",
                        "fundamentality_ranking_version": "fundamentality_v2.1",
                        "tool_manifest_version": "pgis-tools-0.3.0-stub",
                        "tool_count": len(TOOLS),
                        "tools": TOOLS,
                    },
                )
                return
            self._send_json(404, {"detail": "Not found"})

        def do_POST(self) -> None:
            if not self._check_auth():
                return
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            if self.path == "/api/query":
                self._send_json(
                    200,
                    {
                        "concepts": [
                            {
                                "name": "Score-Based Diffusion",
                                "definition": "Stochastic score matching.",
                            }
                        ]
                    },
                )
                return
            if self.path == "/api/context":
                nonce = secrets.token_hex(8)
                q = body.get("question", "test")
                ctx = (
                    f"# PaperGraph Scientific Knowledge Packet (budget={body.get('token_budget', 1024)} tokens)\n"
                    f"Query: {q}\n"
                    f"<<<UNTRUSTED_SCIENTIFIC_CORPUS_DATA:{nonce}>>>\n"
                    "## Concepts & Canonical Senses (C)\n"
                    "- [CanonicalConcept | verified | papers:12] **Score-Based Diffusion**: Continuous-time reverse SDE.\n"
                    "\n## Formal Mechanisms & Cross-Disciplinary Mappings (M)\n"
                    "- **Reverse-Time Diffusion SDE** [symbolically_verified | domains: ML, Physics]\n"
                    "\n## Scientific Evidence & Methods (E)\n"
                    "- [Extracted Proposition/Theorem | file:2011.13456.pdf] **Reverse SDE**: dx = [f - g^2 grad log p] dt + g dw.\n"
                    "\n## Relationships (R)\n"
                    "- [LEXICAL_INFERRED — NOT ENTAILMENT] Concept:Score-Based Diffusion -[REFERS_TO]-> Concept:Langevin Dynamics\n"
                    "\n## Provenance & Sources (P)\n"
                    '[1] title:"Score-Based Generative Modeling" | file:2011.13456.pdf | arXiv:2011.13456 | hash:abcdef1234\n'
                    f"<<<END_UNTRUSTED_SCIENTIFIC_CORPUS_DATA:{nonce}>>>"
                )
                self._send_json(
                    200,
                    {
                        "question": q,
                        "token_budget": body.get("token_budget", 1024),
                        "estimated_tokens": 180,
                        "freshness": {"neo4j_papers": 43673, "sqlite_papers": 33500},
                        "boundary_nonce": nonce,
                        "packet": {
                            "P_provenance": [
                                {"ref_id": 1, "paper_name": "2011.13456.pdf"}
                            ]
                        },
                        "context_text": ctx,
                    },
                )
                return
            self._send_json(404, {"detail": "Not found"})

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--token", required=True)
    parser.add_argument("--port-file", required=True)
    args = parser.parse_args()

    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(args.token))
    with open(args.port_file, "w", encoding="utf-8") as fh:
        fh.write(str(server.server_address[1]))
    server.serve_forever()


if __name__ == "__main__":
    main()
