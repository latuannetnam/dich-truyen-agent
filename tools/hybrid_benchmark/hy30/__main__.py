"""Isolated CLI entry point for the Hy-MT3 vs Gemma 4 benchmark suite."""

from __future__ import annotations

import argparse
import json
import re


def parse(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse strict CLI arguments with no abbreviation or live override switches."""
    p = argparse.ArgumentParser(
        prog="python -m tools.hybrid_benchmark.hy30",
        allow_abbrev=False,
    )
    actions = p.add_subparsers(dest="command", required=True)
    for name in ("offline-check", "prepare", "status", "run", "replay", "report"):
        sub = actions.add_parser(name, allow_abbrev=False)
        sub.add_argument("--run", required=True)
        sub.add_argument("--machine", choices=("windows", "mac"), default="windows")
        if name == "run":
            sub.add_argument(
                "--stage",
                required=True,
                choices=(
                    "smoke",
                    "dev",
                    "pilot",
                    "local45",
                    "hybrid45",
                    "mac10",
                    "continuous",
                ),
            )
            sub.add_argument("--resume", action="store_true")
    args = p.parse_args(argv)
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", args.run):
        p.error("invalid run ID")
    return args


def main(argv: list[str] | None = None) -> int:
    from pathlib import Path
    import sys

    src_dir = str(Path(__file__).resolve().parents[3] / "src")
    if src_dir not in sys.path:
        sys.path.insert(0, src_dir)

    args = parse(argv)
    from .driver import dispatch

    code, summary = dispatch(args)
    print(json.dumps(summary, ensure_ascii=False, allow_nan=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
