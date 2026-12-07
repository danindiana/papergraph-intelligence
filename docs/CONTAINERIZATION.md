# Containerizing the PaperGraph CPU Intelligence Stack

While GPU-bound PDF ingestion (`paper_proc_smrtevict.py` + Ollama) remains native on the host, the entire CPU intelligence layer (**PGIS MCP**, **Paper Consolidator**, and optional **WebGL/Cosmos dashboards**) can run in lightweight, cgroup-bounded Docker containers using [Dockerfile.intel](../Dockerfile.intel) and [docker-compose.intel.yml](../docker-compose.intel.yml).

## Quick Start

```bash
# 1. Stop bare-metal PGIS / consolidator if switching to containers
./scripts/pgis.sh stop
./scripts/consolidator.sh stop

# 2. Build and launch PGIS + Paper Consolidator (connects to existing Neo4j on localhost:7687)
docker compose -f docker-compose.intel.yml up -d --build

# Optional: also launch the visualization dashboards in containers
docker compose -f docker-compose.intel.yml --profile dashboards up -d

# 3. Inspect status & health
docker compose -f docker-compose.intel.yml ps
curl -s http://127.0.0.1:8787/health
```

## Security & Resource Isolation
- Runs as non-root user `papergraph` (UID 1000).
- `pgis` mounts `/mnt/nvme_staging/paper_processor_data` and `/mnt/raid0/pdf_corpus` **read-only** (`:ro`).
- `paper-consolidator` caps CPU (`2.0`) and RAM (`1536M`), runs with `CONSOLIDATOR_LLM_ENABLED=false` by default, and rotates container logs (`10m x 3`).
- External Neo4j data and host `paper_proc_smrtevict.py` are completely unaffected.
