"""CLI entrypoint for `python -m paper_consolidator`."""

from __future__ import annotations

import argparse
import json
import logging

from paper_consolidator.config import ConsolidatorConfig
from paper_consolidator.service import PaperConsolidator
from paper_consolidator.store import ConsolidationStore


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    parser = argparse.ArgumentParser(
        prog="python -m paper_consolidator",
        description="Continuous Scientific Knowledge Consolidation Service for Paper Processor.",
    )
    sub = parser.add_subparsers(dest="cmd")

    p_serve = sub.add_parser(
        "serve", help="Run continuous incremental consolidation daemon."
    )
    p_serve.add_argument("--batch-size", type=int, default=None)
    p_serve.add_argument("--rate-per-min", type=float, default=None)
    p_serve.add_argument("--no-neo4j-sync", action="store_true")
    p_serve.add_argument("--llm-enabled", action="store_true")

    p_once = sub.add_parser(
        "run-once", help="Consolidate one incremental batch and exit."
    )
    p_once.add_argument("--batch-size", type=int, default=25)
    p_once.add_argument("--no-neo4j-sync", action="store_true")

    p_seed = sub.add_parser(
        "seed-representative",
        help="Seed primitives, disambiguation senses, representative mechanisms, and ground live corpus cases.",
    )
    p_seed.add_argument("--no-neo4j-sync", action="store_true")

    p_prov = sub.add_parser(
        "reconcile-provenance", help="Run bounded source provenance reconciliation."
    )
    p_prov.add_argument("--limit", type=int, default=250)
    p_prov.add_argument("--no-hash-verify", action="store_true")

    p_idx = sub.add_parser(
        "index-pdfs",
        help="Incrementally build persistent SHA-256 PDF inventory for O(1) provenance repair.",
    )
    p_idx.add_argument("--max-new", type=int, default=5000)

    p_mine = sub.add_parser(
        "mine-mechanisms",
        help="Mine candidate FormalMechanisms from high-support consolidated concepts.",
    )
    p_mine.add_argument("--min-papers", type=int, default=3)
    p_mine.add_argument("--limit", type=int, default=50)

    sub.add_parser(
        "status", help="Show consolidation coverage and service status JSON."
    )
    sub.add_parser("pause", help="Pause running consolidation loop.")
    sub.add_parser("resume", help="Resume paused consolidation loop.")

    p_cfg = sub.add_parser(
        "configure", help="Update live consolidation rate/batch/LLM settings."
    )
    p_cfg.add_argument("--rate-per-min", type=float, default=None)
    p_cfg.add_argument("--batch-size", type=int, default=None)
    p_cfg.add_argument("--llm-enabled", choices=["true", "false"], default=None)

    args = parser.parse_args()
    cfg = ConsolidatorConfig.from_env(
        batch_size=getattr(args, "batch_size", None),
        rate_per_min=getattr(args, "rate_per_min", None),
        sync_to_neo4j=not getattr(args, "no_neo4j_sync", False),
        llm_enabled=True if getattr(args, "llm_enabled", False) is True else None,
    )

    if args.cmd in (None, "serve"):
        PaperConsolidator(cfg).serve_forever()
        return 0

    if args.cmd == "run-once":
        svc = PaperConsolidator(cfg)
        svc.bootstrap_foundations()
        res = svc.run_batch(batch_size=args.batch_size, sync_neo4j=cfg.sync_to_neo4j)
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "seed-representative":
        svc = PaperConsolidator(cfg)
        res = svc.seed_representative_corpus_cases()
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "reconcile-provenance":
        svc = PaperConsolidator(cfg)
        res = svc.provenance.reconcile_batch(
            limit=args.limit,
            repair_neo4j_only=True,
            verify_hashes=not args.no_hash_verify,
        )
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "index-pdfs":
        svc = PaperConsolidator(cfg)
        res = svc.provenance.index_pdf_roots(max_new_files=args.max_new)
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "mine-mechanisms":
        svc = PaperConsolidator(cfg)
        res = svc.miner.mine_candidate_mechanisms(
            min_supporting_papers=args.min_papers,
            limit=args.limit,
        )
        print(json.dumps(res, indent=2))
        return 0

    store = ConsolidationStore(cfg.consolidation_db_path, read_only=False)
    if args.cmd == "status":
        print(json.dumps(store.get_coverage_stats(), indent=2))
        return 0

    if args.cmd == "pause":
        ctrl = store.update_control(paused=True, service_state="paused")
        store.log_activity("control", "Consolidation paused via CLI.")
        print(json.dumps(ctrl, indent=2))
        return 0

    if args.cmd == "resume":
        ctrl = store.update_control(paused=False)
        store.log_activity("control", "Consolidation resumed via CLI.")
        print(json.dumps(ctrl, indent=2))
        return 0

    if args.cmd == "configure":
        upd = {}
        if args.rate_per_min is not None:
            upd["rate_limit_per_min"] = max(1.0, args.rate_per_min)
        if args.batch_size is not None:
            upd["backfill_batch_size"] = max(1, min(500, args.batch_size))
        if args.llm_enabled is not None:
            upd["llm_enabled"] = args.llm_enabled == "true"
        ctrl = store.update_control(**upd)
        print(json.dumps(ctrl, indent=2))
        return 0

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
