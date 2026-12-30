"""CLI entrypoint for isolated v2.12.0 benchmark stages."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import UTC, datetime
import json
from pathlib import Path
import sys
from typing import Any

import yaml

from tools.hybrid_benchmark.v2120.calibrate import calibrate
from tools.hybrid_benchmark.v2120.evidence import digest
from tools.hybrid_benchmark.v2120.lifecycle import freeze, release, require_open
from tools.hybrid_benchmark.v2120.manifest import (
    SEALED_CONTINUOUS_RANGE,
    VALID_SUITES,
    authorize_read,
    manifest_digest,
    suite,
)
from tools.hybrid_benchmark.v2120.score import passes, release_decision

PROJECT_ROOT = Path(__file__).resolve().parents[3]


def _load_locks(root: Path) -> dict[str, Any]:
    locks_path = Path(root) / "locks.json"
    freeze_path = Path(root) / "freeze.json"
    locks: dict[str, Any] = {}
    if locks_path.is_file():
        locks.update(json.loads(locks_path.read_text(encoding="utf-8")))
    if freeze_path.is_file():
        fz = json.loads(freeze_path.read_text(encoding="utf-8"))
        if fz.get("freeze_digest"):
            locks.setdefault("freeze_digest", fz["freeze_digest"])
    return locks


def _check_manifest_match(meta_path: Path, suite_name: str) -> bool:
    if not meta_path.is_file():
        return True
    data = json.loads(meta_path.read_text(encoding="utf-8"))
    recorded = data.get("manifest_digest")
    if recorded and recorded != manifest_digest(suite_name):
        return False
    return True


def _safe_root(root: Path) -> Path:
    r = Path(root).absolute()
    books_dir = (PROJECT_ROOT / "books").resolve()
    if r.resolve().is_relative_to(books_dir) or books_dir.is_relative_to(r.resolve()):
        raise ValueError("benchmark root must not overlap protected books directory")
    return r


def _stage_prepare(
    root: Path, books: Path, suite_name: str = "v2120"
) -> dict[str, Any]:
    slices = suite(suite_name)
    sizes: Counter[str] = Counter()
    snapshot_status: dict[str, bool] = {}
    sealed_meta_hashes: dict[int, str | None] = {}
    missing_items: list[str] = []

    sealed_book, sealed_lo, sealed_hi = SEALED_CONTINUOUS_RANGE

    for spec in slices:
        group = spec["group"]
        book = spec["book"]
        count = spec["end"] - spec["start"] + 1
        sizes[group] += count

        bdir = Path(books) / book
        if not bdir.is_dir():
            missing_items.append(f"book:{book}")
            continue
        cat_path = bdir / "chapters.yaml"
        st_path = bdir / "state.yaml"
        if not cat_path.is_file() or not st_path.is_file():
            missing_items.append(f"metadata:{book}")
            continue

        st_raw = yaml.safe_load(st_path.read_text(encoding="utf-8")) or {}
        st_by_id = {int(r["chapter_id"]): r for r in (st_raw.get("chapters") or [])}

        # Metadata-only check (NEVER opens raw/ or translations/ bytes!)
        for cid in range(spec["start"], spec["end"] + 1):
            row = st_by_id.get(cid)
            if row is None:
                missing_items.append(f"{spec['key']}:ch{cid}")
            elif book == sealed_book and sealed_lo <= cid <= sealed_hi:
                sealed_meta_hashes[cid] = (row.get("raw") or {}).get("sha256")

        pred_row = st_by_id.get(spec["predecessor"])
        if pred_row is None:
            missing_items.append(f"{spec['key']}:pred{spec['predecessor']}")

        snap_file = (
            bdir
            / "checkpoints"
            / "glossary-snapshots"
            / f"chapter-{spec['snapshot']:04d}.yaml"
        )
        snapshot_status[spec["key"]] = snap_file.is_file()
        if not snap_file.is_file():
            missing_items.append(f"{spec['key']}:snapshot-{spec['snapshot']:04d}")

    out = {
        "schema_version": 1,
        "prepared_at": datetime.now(UTC).isoformat(),
        "manifest_digest": manifest_digest(suite_name),
        "group_sizes": dict(sizes),
        "slice_count": len(slices),
        "sealed_continuous_meta_digest": digest(sealed_meta_hashes),
        "sealed_continuous_count": len(sealed_meta_hashes),
        "snapshot_status": snapshot_status,
        "missing_items": missing_items,
        "raw_text_read": False,
        "ok": len(missing_items) == 0
        and dict(sizes) == {"dev": 15, "eval": 15, "cross": 15, "continuous": 40},
    }
    (root / "manifest.json").write_text(
        json.dumps(out, indent=2, sort_keys=True), encoding="utf-8"
    )
    return out


def _stage_offline_check(root: Path, suite_name: str = "v2120") -> dict[str, Any]:
    slices = suite(suite_name)
    sizes: Counter[str] = Counter()
    for s in slices:
        sizes[s["group"]] += s["end"] - s["start"] + 1

    sealed_book, sealed_lo, sealed_hi = SEALED_CONTINUOUS_RANGE
    sealed_blocked = all(
        not authorize_read(sealed_book, cid, "raw", "dev", {})
        and not authorize_read(sealed_book, cid, "raw", "calibrate", {})
        and not authorize_read(
            sealed_book, cid, "raw", "eval", {"eval_open": True, "freeze_digest": "x"}
        )
        for cid in range(sealed_lo, sealed_hi + 1)
    )

    manifest_ok = dict(sizes) == {"dev": 15, "eval": 15, "cross": 15, "continuous": 40}
    calibration_present = (root / "calibration.json").is_file()
    out = {
        "schema_version": 1,
        "checked_at": datetime.now(UTC).isoformat(),
        "offline_ok": bool(manifest_ok and sealed_blocked),
        "gpu_measured": False,
        "manifest_digest": manifest_digest(suite_name),
        "group_sizes": dict(sizes),
        "sealed_reads_blocked": sealed_blocked,
        "calibration_present": calibration_present,
        "estimated_dev_runs": {
            "dev_chapters": 15,
            "branches": ["L0", "easy-selective", "easy-full", "A"],
            "estimated_chapter_generations": 60,
            "note": "No quota token estimate until measured on live runner",
        },
    }
    (root / "offline.json").write_text(
        json.dumps(out, indent=2, sort_keys=True), encoding="utf-8"
    )
    return out


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tools.hybrid_benchmark.v2120.cli",
        description="Isolated v2.12/v2.13 benchmark acceptance CLI",
    )
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument(
        "--suite",
        choices=VALID_SUITES,
        default="v2120",
        help="Benchmark slice suite",
    )
    sub = parser.add_subparsers(dest="stage", required=True)

    p_prep = sub.add_parser("prepare")
    p_prep.add_argument("--books", type=Path, required=True)

    p_cal = sub.add_parser("calibrate")
    p_cal.add_argument("--books", type=Path, required=True)

    sub.add_parser("offline-check")
    p_dev = sub.add_parser("dev")
    p_dev.add_argument("--books", type=Path, default=None)
    p_dev.add_argument("--env-file", type=Path, default=None)
    p_dev.add_argument("--confirm-gpu", action="store_true", default=False)
    p_dev.add_argument("--reuse-baselines", action="store_true", default=False)
    p_dev.add_argument("--refresh-l0", action="store_true", default=False)
    p_dev.add_argument("--reuse-baselines-from", type=Path, default=None)
    sub.add_parser("freeze")
    p_eval = sub.add_parser("eval")
    p_eval.add_argument("--books", type=Path, default=None)
    p_eval.add_argument("--env-file", type=Path, default=None)
    p_eval.add_argument("--confirm-gpu", action="store_true", default=False)
    p_cont = sub.add_parser("continuous")
    p_cont.add_argument("--books", type=Path, default=None)
    p_cont.add_argument("--env-file", type=Path, default=None)
    p_cont.add_argument("--confirm-gpu", action="store_true", default=False)
    sub.add_parser("report")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        root = _safe_root(args.root)
        root.mkdir(parents=True, exist_ok=True)
        stage = args.stage

        if stage == "prepare":
            res = _stage_prepare(root, args.books, suite_name=args.suite)
            print(json.dumps(res, ensure_ascii=False))
            return 0 if res["ok"] else 3

        if stage == "calibrate":
            art = calibrate(args.books, root)
            summary = {
                "digest": art["digest"],
                "feature_version": art["feature_version"],
                "separates_anchors": art["separates_anchors"],
                "cross_reads": art["cross_reads"],
                "excluded_counts": art["excluded_counts"],
                "duplicate_counts": art["duplicate_counts"],
                "anchor_eval": art["anchor_eval"],
                "folds": art["folds"],
                "dropped_signals": art["anchors"]["dropped_signals"],
                "dropped_groups": art["anchors"]["dropped_groups"],
            }
            print(json.dumps(summary, ensure_ascii=False))
            return 0 if art["separates_anchors"] else 3

        if stage == "offline-check":
            res = _stage_offline_check(root, suite_name=args.suite)
            print(json.dumps(res, ensure_ascii=False))
            return 0 if res["offline_ok"] else 3

        locks = _load_locks(root)

        if stage == "dev":
            if not _check_manifest_match(root / "manifest.json", args.suite):
                print(
                    json.dumps(
                        {"status": "blocked", "error_code": "suite_manifest_mismatch"}
                    )
                )
                return 3
            if not (root / "calibration.json").is_file():
                print(
                    json.dumps(
                        {"status": "blocked", "error_code": "missing_calibration"}
                    )
                )
                return 3
            if not getattr(args, "confirm_gpu", False):
                print(
                    json.dumps(
                        {
                            "status": "paused",
                            "error_code": "gpu_confirmation_required",
                            "stage": "dev",
                        }
                    )
                )
                return 2
            if getattr(args, "books", None) is None:
                print(
                    json.dumps({"status": "blocked", "error_code": "missing_books_dir"})
                )
                return 3
            from tools.hybrid_benchmark.v2120.live_runner import run_dev_15

            dev_kwargs: dict[str, Any] = {
                "env_file": args.env_file,
                "reuse_baselines": bool(getattr(args, "reuse_baselines", False)),
                "refresh_l0": bool(getattr(args, "refresh_l0", False)),
            }
            if args.suite != "v2120":
                dev_kwargs["suite_name"] = args.suite
            reuse_from = getattr(args, "reuse_baselines_from", None)
            if reuse_from is not None:
                dev_kwargs["reuse_baselines_from"] = reuse_from
            res = run_dev_15(root, args.books, **dev_kwargs)
            print(
                json.dumps(
                    {
                        "status": "ok" if res.get("passed") else "blocked",
                        "winning_mode": res.get("winning_mode"),
                        "passed": res.get("passed"),
                        "ch_1453_label": res.get("ch_1453_label"),
                        "ch_1450_brackets_ok": res.get("ch_1450_brackets_ok"),
                        "server_stopped": res.get("server_stopped"),
                    },
                    ensure_ascii=False,
                )
            )
            return 0 if res.get("passed") else 3

        if stage == "freeze":
            if not (root / "calibration.json").is_file():
                print(
                    json.dumps(
                        {"status": "blocked", "error_code": "missing_calibration"}
                    )
                )
                return 3
            dev_metrics_path = root / "dev_metrics.json"
            if not dev_metrics_path.is_file():
                print(
                    json.dumps(
                        {"status": "blocked", "error_code": "missing_dev_metrics"}
                    )
                )
                return 3
            dev_m = json.loads(dev_metrics_path.read_text(encoding="utf-8"))
            if not passes(dev_m):
                print(
                    json.dumps({"status": "blocked", "error_code": "dev_gate_failed"})
                )
                return 3
            cal_data = json.loads(
                (root / "calibration.json").read_text(encoding="utf-8")
            )
            if cal_data.get("separates_anchors") is not True:
                print(
                    json.dumps(
                        {
                            "status": "blocked",
                            "error_code": "calibration_does_not_separate_anchors",
                        }
                    )
                )
                return 3
            f_digest = freeze(
                root,
                payload={
                    "manifest_digest": manifest_digest(args.suite),
                    "calibration_digest": cal_data.get("digest"),
                    "qa_mode": dev_m.get("qa_mode", "selective"),
                    "dev_metrics_digest": digest(dev_m),
                },
            )
            locks_updated = {
                **locks,
                "eval_open": True,
                "freeze_digest": f_digest,
            }
            (root / "locks.json").write_text(
                json.dumps(locks_updated, indent=2, sort_keys=True), encoding="utf-8"
            )
            gm_path = root / "group_metrics.json"
            gm_data = (
                json.loads(gm_path.read_text(encoding="utf-8"))
                if gm_path.is_file()
                else {}
            )
            gm_data["dev"] = dev_m
            gm_path.write_text(
                json.dumps(gm_data, indent=2, sort_keys=True), encoding="utf-8"
            )
            print(json.dumps({"status": "ok", "freeze_digest": f_digest}))
            return 0

        if stage == "eval":
            try:
                require_open("eval", locks)
                require_open("cross", locks)
            except PermissionError as err:
                print(json.dumps({"status": "blocked", "error": str(err)}))
                return 3
            if not _check_manifest_match(root / "freeze.json", args.suite):
                print(
                    json.dumps(
                        {"status": "blocked", "error_code": "suite_manifest_mismatch"}
                    )
                )
                return 3
            if not getattr(args, "confirm_gpu", False):
                print(
                    json.dumps(
                        {
                            "status": "paused",
                            "error_code": "gpu_confirmation_required",
                            "stage": "eval",
                        }
                    )
                )
                return 2
            if getattr(args, "books", None) is None:
                print(
                    json.dumps({"status": "blocked", "error_code": "missing_books_dir"})
                )
                return 3
            from tools.hybrid_benchmark.v2120.live_runner import run_eval_and_cross

            eval_kwargs: dict[str, Any] = {"env_file": args.env_file}
            if args.suite != "v2120":
                eval_kwargs["suite_name"] = args.suite
            res = run_eval_and_cross(root, args.books, **eval_kwargs)
            dec = res.get("decision") or release_decision({})
            print(
                json.dumps(
                    {
                        "status": "ok" if dec.get("main_45_pass") else "blocked",
                        "main_45_pass": dec.get("main_45_pass"),
                        "can_open_continuous": dec.get("can_open_continuous"),
                        "failures": dec.get("failures"),
                        "server_stopped": res.get("server_stopped"),
                    },
                    ensure_ascii=False,
                )
            )
            return 0 if dec.get("main_45_pass") else 3

        if stage == "continuous":
            try:
                if not (
                    locks.get("continuous_open") is True and locks.get("freeze_digest")
                ):
                    require_open("continuous", locks)
            except PermissionError as err:
                print(json.dumps({"status": "blocked", "error": str(err)}))
                return 3
            if not _check_manifest_match(root / "freeze.json", args.suite):
                print(
                    json.dumps(
                        {"status": "blocked", "error_code": "suite_manifest_mismatch"}
                    )
                )
                return 3
            if not getattr(args, "confirm_gpu", False):
                print(
                    json.dumps(
                        {
                            "status": "paused",
                            "error_code": "gpu_confirmation_required",
                            "stage": "continuous",
                        }
                    )
                )
                return 2
            if getattr(args, "books", None) is None:
                print(
                    json.dumps({"status": "blocked", "error_code": "missing_books_dir"})
                )
                return 3
            from tools.hybrid_benchmark.v2120.live_runner import run_continuous_40

            cont_kwargs: dict[str, Any] = {"env_file": args.env_file}
            if args.suite != "v2120":
                cont_kwargs["suite_name"] = args.suite
            res = run_continuous_40(root, args.books, **cont_kwargs)
            ok = passes(res)
            print(
                json.dumps(
                    {
                        "status": "ok" if ok else "blocked",
                        "passed": ok,
                        "complete": res.get("complete"),
                        "server_stopped": res.get("server_stopped"),
                    },
                    ensure_ascii=False,
                )
            )
            return 0 if ok else 3

        if stage == "report":
            rel = release(root)
            print(json.dumps(rel, ensure_ascii=False))
            return 0

        return 3
    except PermissionError as err:
        print(json.dumps({"status": "blocked", "error": str(err)}))
        return 3
    except ValueError as err:
        print(json.dumps({"status": "blocked", "error": str(err)}))
        return 3
    except Exception as err:
        print(json.dumps({"status": "error", "error": str(err)}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
