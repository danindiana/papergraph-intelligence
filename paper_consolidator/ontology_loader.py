"""Declarative YAML ontology loader for primitives, senses, and custom mechanisms.

Allows domain experts and operators to extend scientific primitives,
disambiguation senses, and formal mechanism definitions in `configs/ontologies/`
without modifying Python source code. Falls back cleanly to built-in defaults
if a YAML file is absent.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

import yaml

logger = logging.getLogger("paper_consolidator.ontology_loader")

_DEFAULT_ONTOLOGY_DIR = (
    Path(__file__).resolve().parent.parent / "configs" / "ontologies"
)


def ontology_dir() -> Path:
    env_dir = os.environ.get("CONSOLIDATOR_ONTOLOGY_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
    return _DEFAULT_ONTOLOGY_DIR


def load_yaml_list(
    filename: str, key: str, fallback: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    path = ontology_dir() / filename
    if not path.is_file():
        return list(fallback)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get(key), list):
            items = [x for x in data[key] if isinstance(x, dict)]
            if items:
                return items
    except Exception as exc:
        logger.warning(
            "Failed to load ontology YAML %s (%s); using built-in fallback.", path, exc
        )
    return list(fallback)
