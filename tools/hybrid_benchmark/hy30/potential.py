"""One bounded Hy-MT3 dev experiment with no path to production gates."""

import argparse
import json
import re
import sys
from pathlib import Path
from statistics import mean
from time import monotonic

PARENT = "win-hy30-02"
POLICY = {
    "screen": {"count": 3, "seed": 20261231, "calls": 9, "tokens": 850_000},
    "confirm": {"count": 5, "seed": 20261232, "calls": 15, "tokens": 850_000},
}


def validate_output_ids(outputs, files):
    """Validate IDs both in memory and after integer keys become JSON strings."""
    ids = [str(cid) for cid in outputs]
    if len(set(ids)) != len(ids) or not set(ids) <= {str(cid) for cid in files}:
        raise PermissionError("unexpected generated chapter")


def verdict(*, valid, complete, clean, score, gemma, errors, gemma_errors):
    if not valid:
        return "inconclusive"
    if complete != 5 or not clean:
        return "stop_structure"
    if score < 7 or gemma - score > 1.5:
        return "stop_quality"
    if score < 8 or errors > gemma_errors:
        return "limited_potential"
    return "promising" if score < 8.5 else "strong_dev_signal"


def run(run_id, step, resume=False):
    import yaml

    from dich_truyen_agent.storage import sha256_file

    from .access import check_trusted_root, safe_file
    from .driver import read_hy30_gguf
    from .freeze import digest, load_and_verify_receipt, read_json, write_immutable_json
    from .ledger import Ledger
    from .prompt import R_MODES
    from .suite import BLOCKS
    from .t20 import (
        Grader,
        QuotaPaused,
        _artifact,
        _rate,
        _ratings_summary,
        _runtime,
        _sources,
        choose_h3,
        first_chapter_clone,
        run_arm,
        verified_smoke,
    )
    from .workspace import DEFAULT_BENCH_BASE, PROJECT_ROOT, clone_block

    if not re.fullmatch(r"win-hy30-r1-[0-9]{2}", run_id):
        raise PermissionError("invalid research run ID")
    root = check_trusted_root(DEFAULT_BENCH_BASE, DEFAULT_BENCH_BASE / run_id)
    parent = check_trusted_root(DEFAULT_BENCH_BASE, DEFAULT_BENCH_BASE / PARENT)
    inputs, smoke, configs = verified_smoke(parent, PARENT)
    historic = read_json(safe_file(parent, "dev-evidence.json"))
    receipt = load_and_verify_receipt(
        parent,
        "dev",
        expected_run_id=PARENT,
        expected_machine="windows",
        expected_freeze=smoke["freeze"],
        expected_prev_digest=smoke["receipt_digest"],
        evidence=historic,
        require_pass=False,
    )
    if (
        receipt["status"] != "fail"
        or historic["status"] != "fail"
        or historic["candidate"] is not None
    ):
        raise PermissionError("unexpected parent decision")

    block = BLOCKS[0]
    source_root = PROJECT_ROOT / "books" / block.book
    parent_book = parent / "dev/G/book"
    base_arm = read_json(safe_file(parent, "dev/G/arm.json"))
    base_profile = read_json(safe_file(parent, "dev/G/profile.json"))
    old_ratings = read_json(safe_file(parent, "dev/ratings.json"))
    appendix = read_json(safe_file(parent, "appendices/dev.json"))
    unsigned = {k: v for k, v in appendix.items() if k != "appendix_digest"}
    ids = {str(cid) for cid in block.ids}
    if (
        appendix["appendix_digest"] != digest(unsigned)
        or unsigned["phase"] != "dev"
        or set(unsigned["labels"]) != ids
        or set(unsigned["labels"].values()) != {"prose"}
        or set(unsigned["source_hashes"]) != ids
        or base_arm["status"] != "completed"
        or set(base_arm["outputs"]) != ids
        or base_profile
        != {
            "branch": "G",
            "mode": "H3",
            "slot": 16384,
            "cap": 1000,
            "seed": 20261231,
            "freeze": smoke["freeze"],
        }
        or any(
            old_ratings[cid]["G"]["identity"]["content_hash"] != h
            for cid, h in base_arm["outputs"].items()
        )
    ):
        raise PermissionError("invalid dev baseline")
    g_texts = {cid: _artifact(parent, h) for cid, h in base_arm["outputs"].items()}
    parent_style = sha256_file(safe_file(parent, "dev/G/book/style.yaml"))
    parent_glossary = sha256_file(safe_file(parent, "dev/G/book/glossary.yaml"))
    snapshots = read_json(safe_file(parent, "snapshot-digests.json"))
    protocol = {
        "parent": receipt["receipt_digest"],
        "appendix": appendix["appendix_digest"],
        "baseline": digest(base_arm),
        "style": parent_style,
        "glossary": parent_glossary,
        "snapshots": digest(snapshots),
        "modes": list(R_MODES),
        "policy": POLICY,
        "slot": 8192,
        "cap": 1000,
        "sampler": inputs["sampler"]["T"],
        "code": {
            str(file.relative_to(PROJECT_ROOT).as_posix()): sha256_file(file)
            for directory in (Path(__file__).resolve().parent, PROJECT_ROOT / "src")
            for file in sorted(directory.rglob("*.py"))
        },
    }

    def load_stage(name, recorded_protocol=protocol):
        recorded = read_json(safe_file(root, f"{name}/result.json"))
        unsigned_result = {k: v for k, v in recorded.items() if k != "digest"}
        if recorded["protocol"] != digest(recorded_protocol) or recorded[
            "digest"
        ] != digest(unsigned_result):
            raise PermissionError("research evidence drift")
        return recorded

    if step == "report":
        recorded_protocol = read_json(safe_file(root, "protocol.json"))
        for field in (
            "parent",
            "appendix",
            "baseline",
            "style",
            "glossary",
            "snapshots",
        ):
            if recorded_protocol[field] != protocol[field]:
                raise PermissionError("report inputs drifted")
        screen = load_stage("screen", recorded_protocol)
        final = (
            load_stage("confirm", recorded_protocol)
            if screen["decision"] == "selected"
            else screen
        )
        report = {
            "scope": block.key,
            "decision": final["decision"],
            "screen": screen,
            "confirm": final if final is not screen else None,
            "historical": {"G": historic["rows"]["G"], "H2": historic["rows"]["H2-8k"]},
        }
        write_immutable_json(root / "report.json", report)
        return 0, report

    preflight = step == "preflight"
    if preflight:
        step = "screen"
    policy = POLICY[step]
    root.mkdir(exist_ok=True)
    with Ledger(root / "ledger.sqlite") as ledger:
        write_immutable_json(root / "protocol.json", protocol)
        if (root / step / "result.json").is_file():
            return 0, load_stage(step)
        if step == "confirm":
            screen = load_stage("screen")
            if screen["decision"] != "selected" or screen["winner"] not in R_MODES[1:]:
                raise PermissionError("confirm requires an eligible screen selection")
        modes = R_MODES if step == "screen" else (screen["winner"],)
        staging = clone_block(
            source_root,
            root,
            block,
            block,
            {},
            snapshot_appendix_path=root / "snapshot-digests.json",
        )
        if digest(read_json(root / "snapshot-digests.json")) != digest(snapshots):
            raise PermissionError("glossary snapshot drift")
        files = _sources(staging, block)
        if {str(cid): sha256_file(file) for cid, file in files.items()} != unsigned[
            "source_hashes"
        ]:
            raise PermissionError("chapter source drift")
        for name, expected in (
            ("style.yaml", parent_style),
            ("glossary.yaml", parent_glossary),
        ):
            if sha256_file(safe_file(staging, name)) != expected:
                raise PermissionError("style or glossary drift")
        catalog = yaml.safe_load(
            safe_file(staging, "chapters.yaml").read_text(encoding="utf-8")
        )
        pred = next(
            row for row in catalog["chapters"] if row["chapter_id"] == block.predecessor
        )
        relative = "translations/" + pred["translation_filename"]
        if sha256_file(safe_file(staging, relative)) != sha256_file(
            safe_file(parent_book, relative)
        ):
            raise PermissionError("predecessor drift")
        if step == "screen":
            staging = first_chapter_clone(
                staging, staging / "research-prefix", block, count=3
            )
            files = _sources(staging, block)
        if list(sorted(files)) != list(
            range(block.start, block.start + policy["count"])
        ):
            raise PermissionError("research scope drift")

        if preflight:
            return 0, {"decision": "preflight_ok", "gpu_started": False, "agy_calls": 0}
        grader = Grader(
            root, step, block, ledger, budget=(policy["calls"], policy["tokens"])
        )
        runs = {}
        ratings = {}
        settings = None
        try:
            for mode in modes:
                arm = root / step / mode
                if (arm / "arm.json").is_file():
                    result = read_json(safe_file(root, f"{step}/{mode}/arm.json"))
                    diagnostics = read_json(
                        safe_file(root, f"{step}/{mode}/processes.json")
                    )
                    records = json.loads(
                        safe_file(root, f"{step}/{mode}/diagnostics.json").read_text(
                            encoding="utf-8"
                        )
                    )
                    if (
                        not diagnostics["children"]
                        or not all(p["stopped"] for p in diagnostics["children"])
                        or digest(records) != result["diagnostics"]
                    ):
                        raise PermissionError("saved arm evidence drift")
                    if not resume:
                        raise PermissionError("use --resume for an existing arm")
                else:
                    if arm.exists():
                        return 2, {
                            "decision": "inconclusive",
                            "reason": "interrupted_arm_needs_reconciliation",
                            "arm": mode,
                        }
                    if settings is None:
                        settings = _runtime(inputs, read_hy30_gguf())
                    result = run_arm(
                        root,
                        mode,
                        staging,
                        source_root,
                        block,
                        "T",
                        mode,
                        8192,
                        1000,
                        settings,
                        configs["T", 8192],
                        inputs["sampler"]["T"],
                        policy["seed"],
                        files,
                        stage=step,
                    )
                runs[mode] = result
                validate_output_ids(result["outputs"], files)

            eligible = {
                mode
                for mode in modes
                if mode != "R1"
                and len(runs[mode]["outputs"]) == policy["count"]
                and runs[mode]["status"] == "completed"
            }
            unexpected = any(
                result["status"] != "completed"
                and result["error_code"] != "missing_local"
                for result in runs.values()
            )
            winner = None
            if unexpected or not eligible:
                decision = "inconclusive" if unexpected else "stop_structure"
                rows = {
                    mode: _ratings_summary({}, mode, result, 8192)
                    for mode, result in runs.items()
                }
            else:
                style = yaml.safe_load(
                    safe_file(staging, "style.yaml").read_text(encoding="utf-8")
                )
                glossary = yaml.safe_load(
                    safe_file(staging, "glossary.yaml").read_text(encoding="utf-8")
                )
                for cid, file in sorted(files.items()):
                    source = file.read_text(encoding="utf-8")
                    candidates = {"G": g_texts[str(cid)]}
                    for mode in modes:
                        item = runs[mode]["outputs"].get(cid) or runs[mode][
                            "outputs"
                        ].get(str(cid))
                        if item and len(runs[mode]["outputs"]) == policy["count"]:
                            candidates[mode] = _artifact(root, item)
                    ratings[str(cid)] = _rate(
                        grader,
                        step,
                        cid,
                        source,
                        "prose",
                        {
                            "style": style,
                            "glossary": {
                                k: v
                                for k, v in glossary["terms"].items()
                                if k in source
                            },
                        },
                        candidates,
                        research=True,
                    )
                write_immutable_json(root / step / "ratings.json", ratings)
                rows = {
                    mode: _ratings_summary(ratings, mode, result, 8192)
                    for mode, result in runs.items()
                }
                rows["G"] = _ratings_summary(
                    ratings,
                    "G",
                    {
                        **base_arm,
                        "outputs": {str(cid): g_texts[str(cid)] for cid in files},
                    },
                    16384,
                )
                if any(
                    ratings[str(cid)][mode]["score"] is None
                    for cid in files
                    for mode in {"G", *eligible}
                ):
                    raise ValueError("incomplete research ballots")
                clean = {
                    mode
                    for mode in eligible
                    if all(ratings[str(cid)][mode]["brackets_ok"] for cid in files)
                }
                if step == "screen":
                    selected = choose_h3(
                        [
                            {**rows[mode], "name": mode}
                            for mode in sorted(clean)
                            if rows[mode]["mean"] >= 7
                            and rows["G"]["mean"] - rows[mode]["mean"] <= 1.5
                        ],
                        policy["count"],
                    )
                    winner = selected["name"] if selected else None
                    decision = (
                        "selected"
                        if winner
                        else "stop_quality"
                        if clean
                        else "stop_structure"
                    )
                else:
                    mode = modes[0]
                    decision = verdict(
                        valid=True,
                        complete=rows[mode]["complete"],
                        clean=mode in clean,
                        score=rows[mode]["mean"],
                        gemma=rows["G"]["mean"],
                        errors=rows[mode]["errors"],
                        gemma_errors=rows["G"]["errors"],
                    )
            for mode, result in runs.items():
                rows[mode].update(
                    {
                        "reason": result["reason"],
                        "echo_attempts": result["echo_attempts"],
                        "generation_seconds": result["generation_seconds"],
                        "completed_cjk": result["completed_cjk"],
                    }
                )
            pairs = {
                mode: {
                    cid: {
                        "delta": votes[mode]["score"] - votes["G"]["score"],
                        "vector": [
                            a - b
                            for a, b in zip(
                                votes[mode]["vector"], votes["G"]["vector"], strict=True
                            )
                        ],
                        "codes": votes[mode]["finding_codes"],
                        "gemma_codes": votes["G"]["finding_codes"],
                    }
                    for cid, votes in ratings.items()
                    if mode in votes
                }
                for mode in modes
            }
            data = {
                "decision": decision,
                "winner": winner,
                "rows": rows,
                "pairs": pairs,
                "deltas": {
                    mode: mean(r["delta"] for r in values.values())
                    for mode, values in pairs.items()
                    if values
                },
                "calls": grader.calls,
                "tokens": grader.tokens,
                "protocol": digest(protocol),
            }
            recorded = {**data, "digest": digest(data)}
            write_immutable_json(root / step / "result.json", recorded)
            return 0, recorded
        except QuotaPaused as pause:
            return 2, {
                "decision": "paused",
                "reason": pause.reason,
                "reset_time": pause.reset_time,
                "calls": grader.calls,
                "tokens": grader.tokens,
            }
        finally:
            ledger.export_events_jsonl(root / "events.jsonl")


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--run", required=True)
    parser.add_argument(
        "--step", choices=("preflight", "screen", "confirm", "report"), required=True
    )
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    started = monotonic()
    try:
        code, result = run(args.run, args.step, args.resume)
    except (PermissionError, ValueError, FileNotFoundError, KeyError) as exc:
        code, result = 3, {"decision": "inconclusive", "reason": type(exc).__name__}
    except Exception as exc:
        code, result = 1, {"decision": "inconclusive", "reason": type(exc).__name__}
    print(
        json.dumps(
            {**result, "invocation_seconds": round(monotonic() - started, 1)},
            allow_nan=False,
        )
    )
    return code


if __name__ == "__main__":
    raise SystemExit(main())
