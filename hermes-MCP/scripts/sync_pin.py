#!/usr/bin/env python3
"""Synchronize or verify the pinned papergraph-research SKILL.md metadata across hermes-MCP.

Reads `skills/papergraph-research/SKILL.md` to compute version, line count, and SHA-256,
and checks or updates:
  - hermes-MCP/scripts/update_skill.sh
  - hermes-MCP/scripts/install_hermes_client.sh
  - hermes-MCP/scripts/verify_hermes_mcp.sh
  - hermes-MCP/README.md (between BEGIN/END SKILL PIN markers)
"""

from __future__ import annotations

import argparse
import hashlib
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILL_PATH = REPO_ROOT / "skills" / "papergraph-research" / "SKILL.md"
UPDATE_SH = REPO_ROOT / "hermes-MCP" / "scripts" / "update_skill.sh"
INSTALL_SH = REPO_ROOT / "hermes-MCP" / "scripts" / "install_hermes_client.sh"
VERIFY_SH = REPO_ROOT / "hermes-MCP" / "scripts" / "verify_hermes_mcp.sh"
README_MD = REPO_ROOT / "hermes-MCP" / "README.md"


def read_skill_metadata() -> dict[str, str]:
    raw = SKILL_PATH.read_bytes()
    text = raw.decode("utf-8")
    m = re.search(r"(?m)^version:\s*([^\s]+)\s*$", text)
    if not m:
        raise SystemExit(f"ERROR: Could not parse version from {SKILL_PATH}")
    version = m.group(1).strip()
    lines = str(len(text.splitlines()))
    digest = hashlib.sha256(raw).hexdigest()
    return {"version": version, "lines": lines, "sha256": digest}


def detect_skill_ref() -> str:
    try:
        out = subprocess.check_output(
            [
                "git",
                "-C",
                str(REPO_ROOT),
                "log",
                "-n",
                "1",
                "--format=%h",
                "--",
                "skills/papergraph-research/SKILL.md",
            ],
            text=True,
        ).strip()
        if out:
            return out
    except Exception:
        pass
    return "0643b2d"


def replace_block(
    path: Path, begin_marker: str, end_marker: str, body: str
) -> tuple[bool, str]:
    text = path.read_text(encoding="utf-8")
    pattern = re.compile(
        re.escape(begin_marker) + r".*?" + re.escape(end_marker),
        re.DOTALL,
    )
    if not pattern.search(text):
        raise SystemExit(
            f"ERROR: Pin markers ({begin_marker} .. {end_marker}) not found in {path}"
        )
    replacement = f"{begin_marker}\n{body}\n{end_marker}"
    new_text = pattern.sub(replacement, text, count=1)
    return new_text != text, new_text


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Check or synchronize SKILL.md pin metadata."
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--check",
        action="store_true",
        help="Fail non-zero if any pinned file is out of sync.",
    )
    mode.add_argument(
        "--write", action="store_true", help="Rewrite pinned metadata blocks in place."
    )
    parser.add_argument(
        "--ref",
        default=None,
        help="Git ref/short SHA to pin (default: last commit touching SKILL.md).",
    )
    args = parser.parse_args()

    meta = read_skill_metadata()
    ref = args.ref or detect_skill_ref()

    targets = [
        (
            UPDATE_SH,
            "# BEGIN SKILL PIN (managed by `make -C hermes-MCP pin`)",
            "# END SKILL PIN",
            "\n".join(
                [
                    f'DEFAULT_REF="{ref}"',
                    f'DEFAULT_VERSION="{meta["version"]}"',
                    f'DEFAULT_SHA256="{meta["sha256"]}"',
                    f'DEFAULT_LINES="{meta["lines"]}"',
                ]
            ),
        ),
        (
            INSTALL_SH,
            "# BEGIN SKILL PIN (managed by `make -C hermes-MCP pin`)",
            "# END SKILL PIN",
            "\n".join(
                [
                    f'DEFAULT_SKILL_REF="{ref}"',
                    f'DEFAULT_SKILL_SHA256="{meta["sha256"]}"',
                ]
            ),
        ),
        (
            VERIFY_SH,
            "# BEGIN SKILL PIN (managed by `make -C hermes-MCP pin`)",
            "# END SKILL PIN",
            f'MIN_SKILL_VER="{meta["version"]}"',
        ),
        (
            README_MD,
            "<!-- BEGIN SKILL PIN -->",
            "<!-- END SKILL PIN -->",
            "\n".join(
                [
                    f"- Pinned ref: `{ref}`",
                    f"- Version: `{meta['version']}` ({meta['lines']} lines)",
                    f"- SHA-256: `{meta['sha256']}`",
                ]
            ),
        ),
    ]

    drifted: list[Path] = []
    for path, begin_m, end_m, body in targets:
        if args.check:
            # In --check mode, verify version, lines, and sha256 match (ref may be pinned to a commit)
            text = path.read_text(encoding="utf-8")
            m = re.search(
                re.escape(begin_m) + r"(.*?)" + re.escape(end_m), text, re.DOTALL
            )
            if not m:
                print(f"DRIFT: missing pin markers in {path}", file=sys.stderr)
                drifted.append(path)
                continue
            block = m.group(1)
            expected_tokens = []
            if path == UPDATE_SH:
                expected_tokens = [
                    f'DEFAULT_VERSION="{meta["version"]}"',
                    f'DEFAULT_SHA256="{meta["sha256"]}"',
                    f'DEFAULT_LINES="{meta["lines"]}"',
                ]
            elif path == INSTALL_SH:
                expected_tokens = [f'DEFAULT_SKILL_SHA256="{meta["sha256"]}"']
            elif path == VERIFY_SH:
                expected_tokens = [f'MIN_SKILL_VER="{meta["version"]}"']
            elif path == README_MD:
                expected_tokens = [
                    f"Version: `{meta['version']}` ({meta['lines']} lines)",
                    f"SHA-256: `{meta['sha256']}`",
                ]
            missing = [tok for tok in expected_tokens if tok not in block]
            if missing:
                print(
                    f"DRIFT: {path} out of sync with {SKILL_PATH}: missing {missing}",
                    file=sys.stderr,
                )
                drifted.append(path)
        else:
            changed, new_text = replace_block(path, begin_m, end_m, body)
            if changed:
                path.write_text(new_text, encoding="utf-8")
                print(f"[updated] {path}")
            else:
                print(f"[ok] {path} already current")

    if args.check:
        if drifted:
            print(
                "Run `make -C hermes-MCP pin` to synchronize pinned SKILL.md metadata.",
                file=sys.stderr,
            )
            return 1
        print(
            f"[ok] All skill pins match {SKILL_PATH} (v{meta['version']}, {meta['lines']} lines, sha256={meta['sha256'][:12]}...)"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
