from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path
import sys

from tools.local_benchmark.config import (
    DEFAULT_CONFIG_PATH,
    DEFAULT_RUNS_ROOT,
    load_benchmark_config,
)
from tools.local_benchmark.lmstudio import (
    list_local_models,
    match_local_model,
    server_is_running,
)
from tools.local_benchmark.report import (
    extract_parallel_excerpts,
    generate_markdown_report,
    prepare_blind_judge_bundle,
    run_blind_judge,
)
from tools.local_benchmark.runner import run_benchmark_suite


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.local_benchmark",
        description="Local LLM shortlist benchmark harness for dich-truyen-agent (LM Studio loopback only).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_pre = sub.add_parser(
        "preflight", help="Check LM Studio server and shortlist model availability."
    )
    p_pre.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))

    p_run = sub.add_parser(
        "run", help="Run sequential benchmark on configured chapter slice."
    )
    p_run.add_argument("--run-id", required=True)
    p_run.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    p_run.add_argument("--runs-root", default=str(DEFAULT_RUNS_ROOT))
    p_run.add_argument(
        "--models", default=None, help="Comma-separated model keys to run."
    )
    p_run.add_argument("--no-auto-load", action="store_true")
    p_run.add_argument("--resume", action="store_true")

    p_rep = sub.add_parser(
        "report",
        help="Generate Tier 1 report, excerpts, and optional blind-judge bundle.",
    )
    p_rep.add_argument("--run-id", required=True)
    p_rep.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    p_rep.add_argument("--runs-root", default=str(DEFAULT_RUNS_ROOT))
    p_rep.add_argument("--prepare-blind-judge", action="store_true")
    p_rep.add_argument("--seed", type=int, default=20261224)
    p_rep.add_argument("--output", default=None)

    p_judge = sub.add_parser(
        "judge", help="Opt-in agy blind judging over prepared bundle."
    )
    p_judge.add_argument("--run-id", required=True)
    p_judge.add_argument("--runs-root", default=str(DEFAULT_RUNS_ROOT))
    p_judge.add_argument("--judge-model", default="gemini-4-neon-medium")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)

    if args.command == "preflight":
        cfg = load_benchmark_config(args.config)
        srv_ok = server_is_running()
        print(
            f"LM Studio server ({cfg.lm_studio_base_url}): {'ON' if srv_ok else 'OFF'}"
        )
        installed = list_local_models()
        print(f"{'KEY':<18} {'ADAPTER':<20} {'STATUS':<10} MATCHED ID")
        print("-" * 72)
        for spec in cfg.models:
            matched = match_local_model(spec.lms_model_id, installed)
            status = "READY" if matched else "MISSING"
            print(f"{spec.key:<18} {spec.adapter:<20} {status:<10} {matched or '-'}")
        return 0 if srv_ok else 2

    if args.command == "run":
        cfg = load_benchmark_config(args.config)
        model_filter = (
            [item.strip() for item in args.models.split(",") if item.strip()]
            if args.models
            else None
        )
        try:
            results = run_benchmark_suite(
                config=cfg,
                run_id=args.run_id,
                runs_root=Path(args.runs_root),
                model_filter=model_filter,
                auto_load=not args.no_auto_load,
                resume=args.resume,
            )
        except Exception as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        for res in results:
            print(
                f"{res.model_key}: status={res.status} "
                f"pass={res.attempt_1_pass_count}/{res.total_chapters} "
                f"avg_s={res.avg_wall_seconds}"
            )
        return 0

    if args.command == "report":
        cfg = load_benchmark_config(args.config)
        runs_root = Path(args.runs_root)
        excerpts_path = extract_parallel_excerpts(
            config=cfg, run_id=args.run_id, runs_root=runs_root
        )
        print(f"Excerpts written: {excerpts_path}")
        if args.prepare_blind_judge:
            blind_dir = prepare_blind_judge_bundle(
                config=cfg,
                run_id=args.run_id,
                runs_root=runs_root,
                seed=args.seed,
            )
            print(f"Blind judge bundle ready: {blind_dir}")
        out_path = Path(args.output) if args.output else None
        report_path = generate_markdown_report(
            config=cfg,
            run_id=args.run_id,
            runs_root=runs_root,
            output_path=out_path,
        )
        print(f"Report written: {report_path}")
        return 0

    if args.command == "judge":
        scores_path = run_blind_judge(
            run_id=args.run_id,
            runs_root=Path(args.runs_root),
            judge_model=args.judge_model,
        )
        print(f"Blind scores written: {scores_path}")
        return 0

    return 1
