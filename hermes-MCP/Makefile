SHELL := /usr/bin/env bash
PYTHON ?= python3
DOT_FILES := $(wildcard diagrams/*.dot)
SVG_FILES := $(DOT_FILES:.dot=.svg)
PNG_FILES := $(DOT_FILES:.dot=.png)

.PHONY: pin check-pin check-deployed-units diagrams lint test all

## Synchronize SKILL.md version, line count, and SHA-256 across scripts and README
pin:
	$(PYTHON) scripts/sync_pin.py --write $(if $(REF),--ref $(REF),)

## Verify scripts and README match skills/papergraph-research/SKILL.md
check-pin:
	$(PYTHON) scripts/sync_pin.py --check

## Verify any deployed systemd unit on this host matches configs/ (R4)
check-deployed-units:
	@drift=0; \
	if [ -f /etc/systemd/system/pgis.service ]; then \
	  if ! diff -u ../configs/pgis-system.service /etc/systemd/system/pgis.service; then \
	    echo "DRIFT: /etc/systemd/system/pgis.service differs from configs/pgis-system.service" >&2; \
	    drift=1; \
	  else \
	    echo "[ok] /etc/systemd/system/pgis.service matches configs/pgis-system.service"; \
	  fi; \
	fi; \
	if [ -f "$$HOME/.config/systemd/user/pgis.service" ]; then \
	  if ! diff -u ../configs/pgis.service "$$HOME/.config/systemd/user/pgis.service"; then \
	    echo "DRIFT: $$HOME/.config/systemd/user/pgis.service differs from configs/pgis.service" >&2; \
	    drift=1; \
	  else \
	    echo "[ok] $$HOME/.config/systemd/user/pgis.service matches configs/pgis.service"; \
	  fi; \
	fi; \
	exit $$drift

## Regenerate SVG and PNG diagrams from Graphviz DOT sources
diagrams: $(SVG_FILES) $(PNG_FILES)

diagrams/%.svg: diagrams/%.dot
	dot -Tsvg $< -o $@

diagrams/%.png: diagrams/%.dot
	dot -Tpng -Gdpi=180 $< -o $@

## Run shellcheck, YAML validation, sample-YAML drift check, DOT round-trip, and pin-sync verification
lint: check-pin
	shellcheck -S style scripts/*.sh tests/*.sh
	$(PYTHON) -c "import glob, yaml; [yaml.safe_load(open(p, encoding='utf-8')) for p in glob.glob('config/*.yaml')]"
	PYTHONPATH=.. $(PYTHON) -c "import yaml; from pgis.config import render_hermes_config_yaml; sample = yaml.safe_load(open('config/hermes_mcp_papergraph.yaml', encoding='utf-8')); expected = yaml.safe_load(render_hermes_config_yaml('http://worlock.local:8787/mcp')); assert sample == expected, f'config/hermes_mcp_papergraph.yaml drifted from render_hermes_config_yaml(): {sample} != {expected}'"
	for f in diagrams/*.dot; do dot -Tsvg "$$f" > /dev/null; done

## Run automated hermes-MCP provisioning and verification tests
test:
	bash tests/test_hermes_scripts.sh

all: lint check-deployed-units test
