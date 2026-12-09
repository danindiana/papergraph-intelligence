SHELL := /usr/bin/env bash
PYTHON ?= python3
DOT_FILES := $(wildcard diagrams/*.dot)
SVG_FILES := $(DOT_FILES:.dot=.svg)
PNG_FILES := $(DOT_FILES:.dot=.png)

.PHONY: pin check-pin diagrams lint test all

## Synchronize SKILL.md version, line count, and SHA-256 across scripts and README
pin:
	$(PYTHON) scripts/sync_pin.py --write $(if $(REF),--ref $(REF),)

## Verify scripts and README match skills/papergraph-research/SKILL.md
check-pin:
	$(PYTHON) scripts/sync_pin.py --check

## Regenerate SVG and PNG diagrams from Graphviz DOT sources
diagrams: $(SVG_FILES) $(PNG_FILES)

diagrams/%.svg: diagrams/%.dot
	dot -Tsvg $< -o $@

diagrams/%.png: diagrams/%.dot
	dot -Tpng -Gdpi=180 $< -o $@

## Run shellcheck, YAML validation, DOT round-trip, and pin-sync verification
lint: check-pin
	shellcheck -S style scripts/*.sh tests/*.sh
	$(PYTHON) -c "import glob, yaml; [yaml.safe_load(open(p, encoding='utf-8')) for p in glob.glob('config/*.yaml')]"
	for f in diagrams/*.dot; do dot -Tsvg "$$f" > /dev/null; done

## Run automated hermes-MCP provisioning and verification tests
test:
	bash tests/test_hermes_scripts.sh

all: lint test
