from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Any

from dich_truyen_agent.checkpoints import (
    approve_checkpoint,
    approve_current_qa,
    approve_full_crawl,
    check_gate,
)
from dich_truyen_agent.models import (
    BookMetadata,
    ChapterCatalog,
    CheckpointType,
    OperationResult,
    OperationStatus,
    GlossaryTerm,
    TranslationSettings,
)
from dich_truyen_agent.orchestrator.models import OrchestratorConfig, RunOutcome
from dich_truyen_agent.orchestrator.orchestrator import BookOrchestrator
from dich_truyen_agent.orchestrator.runners.llama_server import validate_loopback_url
from dich_truyen_agent.paths import workspace_paths
from dich_truyen_agent.storage import atomic_write_yaml, load_yaml_model
from dich_truyen_agent.styles import load_selected_style, load_style, resolve_style_path
from dich_truyen_agent.workspace import (
    initialize_workspace,
    inspect_workspace,
    resume_workspace,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
_UNSET = object()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Dich Truyen Agent deterministic helpers"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    def add_json_flag(command_parser: argparse.ArgumentParser) -> None:
        command_parser.add_argument("--json", action="store_true")

    init = subparsers.add_parser("init-book")
    init.add_argument("--books-root", type=Path, default=Path("books"))
    init.add_argument("--slug", required=True)
    init.add_argument("--source-url", required=True)
    init.add_argument("--title", required=True)
    init.add_argument("--author")
    init.add_argument("--style", type=Path)
    init.add_argument("--resume", action="store_true")

    inspect = subparsers.add_parser("inspect-workspace")
    inspect.add_argument("--workspace", type=Path, required=True)

    approve = subparsers.add_parser("approve-checkpoint")
    approve.add_argument("--workspace", type=Path, required=True)
    approve.add_argument(
        "--type",
        dest="checkpoint_type",
        choices=[item.value for item in CheckpointType],
        required=True,
    )
    approve.add_argument("--report", required=True)
    approve.add_argument("--evidence", nargs="+", required=True)

    gate = subparsers.add_parser("check-gate")
    gate.add_argument("--workspace", type=Path, required=True)
    gate.add_argument(
        "--type",
        dest="checkpoint_type",
        choices=[item.value for item in CheckpointType],
        required=True,
    )
    add_json_flag(gate)

    validate = subparsers.add_parser("validate-style")
    validate.add_argument("--style", type=Path, required=True)
    validate.add_argument("--workspace", type=Path)

    # Phase 2 Crawl Commands
    crawl = subparsers.add_parser("crawl-book")
    crawl.add_argument("--books-root", type=Path, default=Path("books"))
    crawl.add_argument("--slug", required=True)
    crawl.add_argument("--source-url", required=True)
    crawl.add_argument("--style")
    crawl.add_argument("--max-chapters", type=int, default=0)
    crawl.add_argument("--scope-limit", type=int, default=None)
    crawl.add_argument("--chapter-delay-seconds", type=float, default=3.0)
    add_json_flag(crawl)

    val_prof = subparsers.add_parser("validate-crawl-profile")
    val_prof.add_argument("--workspace", type=Path, required=True)
    val_prof.add_argument("--profile", type=Path, required=True)

    prom_prof = subparsers.add_parser("promote-crawl-profile")
    prom_prof.add_argument("--workspace", type=Path, required=True)

    app_crawl = subparsers.add_parser("approve-crawl")
    app_crawl.add_argument("--workspace", type=Path, required=True)
    app_crawl.add_argument("--max-chapters", type=int, default=0)

    # Phase 3 Glossary Commands
    gen_glos = subparsers.add_parser("generate-glossary")
    gen_glos.add_argument("--books-root", type=Path, default=Path("books"))
    gen_glos.add_argument("--slug", required=True)
    gen_glos.add_argument("--chapters", default="1,2,3")
    gen_glos.add_argument("--terms-input", type=Path)

    merge_prop = subparsers.add_parser("merge-proposals")
    merge_prop.add_argument("--workspace", type=Path, required=True)
    merge_prop.add_argument("--chapter-id", type=int, required=True)
    merge_prop.add_argument("--proposals", type=Path, required=True)

    lock_t = subparsers.add_parser("lock-term")
    lock_t.add_argument("--workspace", type=Path, required=True)
    lock_t.add_argument("--term", required=True)

    # Phase 4 Translation Commands
    prep_trans = subparsers.add_parser("prepare-translation-context")
    prep_trans.add_argument("--workspace", type=Path, required=True)
    prep_trans.add_argument("--chapter-id", type=int, required=True)
    add_json_flag(prep_trans)

    prom_ch = subparsers.add_parser("promote-chapter")
    prom_ch.add_argument("--workspace", type=Path, required=True)
    prom_ch.add_argument("--chapter-id", type=int, required=True)
    prom_ch.add_argument("--run-id")
    prom_ch.add_argument("--attempt", type=int)
    prom_ch.add_argument("--staged-txt-path", type=Path)
    prom_ch.add_argument("--staged-yaml-path", type=Path)
    add_json_flag(prom_ch)

    show_prog = subparsers.add_parser("show-translation-progress")
    show_prog.add_argument("--workspace", type=Path, required=True)
    add_json_flag(show_prog)

    next_work = subparsers.add_parser("next-translation-work-item")
    next_work.add_argument("--workspace", type=Path, required=True)
    next_work.add_argument("--run-id")
    next_work.add_argument("--attempt", type=int)
    add_json_flag(next_work)

    verify_staged = subparsers.add_parser("verify-staged-chapter")
    verify_staged.add_argument("--workspace", type=Path, required=True)
    verify_staged.add_argument("--chapter-id", type=int, required=True)
    verify_staged.add_argument("--run-id")
    verify_staged.add_argument("--attempt", type=int)
    verify_staged.add_argument("--staged-txt-path", type=Path)
    add_json_flag(verify_staged)

    show_trans_settings = subparsers.add_parser("show-translation-settings")
    add_json_flag(show_trans_settings)

    # Phase 5 Quality Assurance Commands
    check_trans = subparsers.add_parser("check-translation")
    check_trans.add_argument("--workspace", type=Path, required=True)

    app_qa = subparsers.add_parser("approve-qa")
    app_qa.add_argument("--workspace", type=Path, required=True)
    app_qa.add_argument(
        "--allow-warnings",
        action="store_true",
        help="Allow QA approval with warnings (partial scope)",
    )

    # Phase 6 Export Commands
    export_cmd = subparsers.add_parser("export-book")
    export_cmd.add_argument("--workspace", type=Path, required=True)
    export_cmd.add_argument("--formats", default="epub,azw3")

    update_meta = subparsers.add_parser("update-book-metadata")
    update_meta.add_argument("--workspace", type=Path, required=True)
    update_meta.add_argument("--translated-title", required=True)
    update_meta.add_argument("--translated-author")

    # Orchestrator Command
    orch = subparsers.add_parser("orchestrate")
    orch.add_argument("--workspace", type=Path, required=False, default=None)
    orch.add_argument("--url", type=str, default=None)
    orch.add_argument("--slug", type=str, default=None)
    orch.add_argument("--title", type=str, default=None)
    orch.add_argument("--author", type=str, default=None)
    orch.add_argument("--style", type=str, default=None)
    orch.add_argument("--limit", type=int, default=None)
    orch.add_argument(
        "--start-at",
        default=_UNSET,
        choices=["auto", "crawl", "translate", "qa", "export"],
    )
    orch.add_argument(
        "--stop-after",
        default=_UNSET,
        choices=["crawl", "translate", "qa", "export"],
    )
    orch.add_argument("--resume", action="store_true")
    orch.add_argument("--decision", choices=["approve", "reject"])
    orch.add_argument("--batch-size", type=int, default=_UNSET)
    orch.add_argument("--timeout", type=int, default=_UNSET)
    orch.add_argument("--chapter-timeout", type=int, default=_UNSET)
    orch.add_argument("--agent-timeout", type=int, default=_UNSET)
    orch.add_argument("--crawl-timeout", type=int, default=_UNSET)
    orch.add_argument("--qa-timeout", type=int, default=_UNSET)
    orch.add_argument("--export-timeout", type=int, default=_UNSET)
    orch.add_argument("--profile-repair-attempts", type=int, default=_UNSET)
    orch.add_argument("--max-chapter-attempts", type=int, default=_UNSET)
    orch.add_argument("--formats", default=_UNSET)
    orch.add_argument(
        "-y",
        "--yes",
        "--auto-approve",
        dest="auto_approve",
        action="store_true",
        default=False,
    )
    orch.add_argument("--allow-warnings", action="store_true", default=False)
    orch.add_argument(
        "--allow-harness-permission-bypass", action="store_true", default=False
    )
    orch.add_argument("--agy-model", type=str, default=None)
    orch.add_argument("--agy-translation-model", type=str, default=None)
    orch.add_argument(
        "--agy-escalation-model",
        "--escalation-model",
        dest="agy_escalation_model",
        type=str,
        default=None,
    )
    orch.add_argument(
        "--agy-fallback-model",
        "--fallback-model",
        dest="agy_fallback_model",
        type=str,
        default=None,
    )
    orch.add_argument("--seed-chapters", type=int, default=None)
    orch.add_argument("--quota-floor-5h", type=float, default=None)
    orch.add_argument("--quota-floor-weekly", type=float, default=None)
    orch.add_argument(
        "--no-quota-wait",
        "--no-quota-auto-wait-5h",
        dest="no_quota_wait",
        action="store_true",
        default=False,
    )
    orch.add_argument(
        "--quota-auto-wait-5h",
        dest="quota_auto_wait_5h_explicit",
        action="store_true",
        default=False,
    )
    orch.add_argument("--engine", choices=["agy", "hybrid", "auto"], default=None)
    orch.add_argument("--llama-url", type=str, default=None)
    orch.add_argument("--llama-bin", type=str, default=None)
    orch.add_argument("--llama-model", type=str, default=None)
    orch.add_argument("--llama-mtp-model", type=str, default=None)
    orch.add_argument("--llama-lora", type=str, default=None)
    orch.add_argument("--llama-n-cpu-moe", type=int, default=None)
    orch.add_argument(
        "--llama-no-autostart",
        dest="llama_no_autostart",
        action="store_true",
        default=False,
    )
    orch.add_argument(
        "--hybrid-quality-profile",
        choices=("legacy", "balanced", "easy"),
        default=None,
    )
    orch.add_argument("--hybrid-qa-mode", choices=("selective", "full"), default=None)
    orch.add_argument("--qa-repair", choices=("report", "auto"), default=None)
    orch.add_argument("--qa-repair-manifest", type=str, default=None)
    orch.add_argument("--hybrid-chunk-threshold", type=int, default=None)
    orch.add_argument("--hybrid-chunk-target", type=int, default=None)
    orch.add_argument("--hybrid-max-local-cjk", type=int, default=None)
    orch.add_argument(
        "--hybrid-glossary-mode",
        choices=["agy", "local", "off"],
        default=None,
    )
    orch.add_argument("--hybrid-glossary-window-chapters", type=int, default=None)
    orch.add_argument("--hybrid-glossary-batch-candidates", type=int, default=None)
    add_json_flag(orch)

    return parser


def _persist_result(
    workspace_root: Path | None, command: str, result: OperationResult
) -> None:
    if workspace_root is None or not workspace_root.is_dir():
        return
    atomic_write_yaml(
        workspace_root / "reports" / "results" / f"{command}.yaml", result
    )


def run_command(args: argparse.Namespace) -> OperationResult:
    workspace_root: Path | None = getattr(args, "workspace", None)
    if args.command == "init-book":
        if args.resume:
            result = resume_workspace(args.books_root, args.slug)
        else:
            style = load_selected_style(PROJECT_ROOT, args.style)
            metadata = BookMetadata(
                book_slug=args.slug,
                source_url=args.source_url,
                title=args.title,
                author=args.author,
            )
            result = initialize_workspace(
                args.books_root,
                metadata,
                ChapterCatalog(),
                style,
            )
        workspace_root = workspace_paths(args.books_root, args.slug).root
    elif args.command == "inspect-workspace":
        result = inspect_workspace(args.workspace)
    elif args.command == "approve-checkpoint":
        result = approve_checkpoint(
            args.workspace,
            CheckpointType(args.checkpoint_type),
            args.report,
            args.evidence,
        )
    elif args.command == "check-gate":
        result = check_gate(args.workspace, CheckpointType(args.checkpoint_type))
    elif args.command == "validate-style":
        style = load_style(args.style)
        result = OperationResult(
            status=OperationStatus.OK,
            reason=f"style is valid: {style.name}",
            report_paths=[str(args.style)],
        )
    elif args.command == "crawl-book":
        import asyncio
        from dich_truyen_agent.crawl_batch import crawl_book

        if args.scope_limit is not None and args.scope_limit <= 0:
            return OperationResult(
                status=OperationStatus.BLOCKED,
                reason="--scope-limit must be a positive integer",
            )
        if args.scope_limit is not None and args.max_chapters > 0:
            return OperationResult(
                status=OperationStatus.BLOCKED,
                reason="cannot specify both --scope-limit and --max-chapters",
            )

        result = asyncio.run(
            crawl_book(
                books_root=args.books_root,
                book_slug=args.slug,
                source_url=args.source_url,
                project_root=PROJECT_ROOT,
                style_name=args.style,
                max_chapters=args.max_chapters,
                scope_limit=args.scope_limit,
                chapter_delay_seconds=args.chapter_delay_seconds,
            )
        )
        workspace_root = workspace_paths(args.books_root, args.slug).root
    elif args.command == "validate-crawl-profile":
        from dich_truyen_agent.crawl_profiles import (
            load_crawl_profile,
            _source_host,
            _require_matching_domain,
        )
        from dich_truyen_agent.storage import load_yaml_model

        try:
            profile = load_crawl_profile(args.profile)
            paths = workspace_paths(args.workspace.parent, args.workspace.name)
            metadata = load_yaml_model(paths.book, BookMetadata)
            domain = _source_host(metadata.source_url)
            _require_matching_domain(profile, domain)
            result = OperationResult(
                status=OperationStatus.OK,
                reason="crawl profile is valid and domain matches book source domain",
                report_paths=[str(args.profile)],
            )
        except Exception as e:
            result = OperationResult(
                status=OperationStatus.ERROR,
                reason=f"crawl profile validation failed: {e}",
            )
    elif args.command == "promote-crawl-profile":
        from dich_truyen_agent.crawl_profiles import promote_local_crawl_profile

        try:
            shared_path = promote_local_crawl_profile(PROJECT_ROOT, args.workspace)
            result = OperationResult(
                status=OperationStatus.OK,
                reason=f"local override crawl profile promoted to shared domain profile: {shared_path.name}",
                report_paths=[str(shared_path)],
            )
        except Exception as e:
            result = OperationResult(
                status=OperationStatus.ERROR,
                reason=f"crawl profile promotion failed: {e}",
            )
    elif args.command == "approve-crawl":
        result = approve_full_crawl(args.workspace)
    elif args.command == "generate-glossary":
        from dich_truyen_agent.glossary import initialize_glossary_file
        import yaml

        try:
            workspace_root = workspace_paths(args.books_root, args.slug).root

            # Load from input file if provided
            if args.terms_input:
                if not args.terms_input.is_file():
                    result = OperationResult(
                        status=OperationStatus.ERROR,
                        reason=f"Terms input file does not exist: {args.terms_input}",
                    )
                else:
                    with args.terms_input.open(encoding="utf-8") as stream:
                        terms_data = yaml.safe_load(stream)
                    result = initialize_glossary_file(workspace_root, terms_data)
            else:
                result = initialize_glossary_file(workspace_root, {})
        except Exception as e:
            result = OperationResult(
                status=OperationStatus.ERROR,
                reason=f"Glossary generation failed: {e}",
            )
    elif args.command == "merge-proposals":
        from dich_truyen_agent.glossary import merge_glossary_proposals
        from dich_truyen_agent.storage import load_yaml_model
        import yaml

        try:
            if not args.proposals.is_file():
                result = OperationResult(
                    status=OperationStatus.ERROR,
                    reason=f"Proposals file does not exist: {args.proposals}",
                )
            else:
                with args.proposals.open(encoding="utf-8") as stream:
                    proposals_raw = yaml.safe_load(stream)

                proposals = {}
                for term, data in proposals_raw.items():
                    proposals[term] = GlossaryTerm(
                        translation=data.get("translation", ""),
                        category=data.get("category", "other"),
                        source=f"chapter_{args.chapter_id}_proposal",
                        is_canonical=False,
                        note=data.get("note"),
                        narrator_pronoun=(
                            data.get("narrator_pronoun") or data.get("pronoun")
                        ),
                        dialogue_pronouns=(
                            data.get("dialogue_pronouns") or data.get("address")
                        ),
                    )
                result = merge_glossary_proposals(
                    args.workspace, args.chapter_id, proposals
                )
        except Exception as e:
            result = OperationResult(
                status=OperationStatus.ERROR,
                reason=f"Merge proposals failed: {e}",
            )
    elif args.command == "lock-term":
        from dich_truyen_agent.glossary import lock_glossary_term

        try:
            result = lock_glossary_term(args.workspace, args.term)
        except Exception as e:
            result = OperationResult(
                status=OperationStatus.ERROR,
                reason=f"Lock term failed: {e}",
            )
    elif args.command == "prepare-translation-context":
        from dich_truyen_agent.workspace import prepare_translation_context

        try:
            result = prepare_translation_context(args.workspace, args.chapter_id)
        except Exception as e:
            result = OperationResult(
                status=OperationStatus.ERROR,
                reason=f"Prepare translation context failed: {e}",
            )
    elif args.command == "promote-chapter":
        from dich_truyen_agent.workspace import promote_chapter_translation

        try:
            snapshot_interval = TranslationSettings(
                _env_file=PROJECT_ROOT / ".env"
            ).glossary_snapshot_interval
        except Exception:
            snapshot_interval = 50
        try:
            result = promote_chapter_translation(
                args.workspace,
                args.chapter_id,
                run_id=getattr(args, "run_id", None),
                attempt=getattr(args, "attempt", None),
                staged_txt_path=getattr(args, "staged_txt_path", None),
                staged_yaml_path=getattr(args, "staged_yaml_path", None),
                snapshot_interval=snapshot_interval,
            )
        except Exception as e:
            result = OperationResult(
                status=OperationStatus.ERROR,
                reason=f"Promote chapter failed: {e}",
            )
    elif args.command == "show-translation-progress":
        from dich_truyen_agent.workspace import get_next_pending_translation

        try:
            result = get_next_pending_translation(args.workspace)
        except Exception as e:
            result = OperationResult(
                status=OperationStatus.ERROR,
                reason=f"Show translation progress failed: {e}",
            )
    elif args.command == "next-translation-work-item":
        from dich_truyen_agent.workspace import next_translation_work_item

        try:
            result = next_translation_work_item(
                args.workspace,
                run_id=getattr(args, "run_id", None),
                attempt=getattr(args, "attempt", None),
            )
        except Exception as e:
            result = OperationResult(
                status=OperationStatus.ERROR,
                reason=f"Next translation work item failed: {e}",
            )
    elif args.command == "verify-staged-chapter":
        from dich_truyen_agent.workspace import verify_staged_chapter

        try:
            result = verify_staged_chapter(
                args.workspace,
                args.chapter_id,
                run_id=getattr(args, "run_id", None),
                attempt=getattr(args, "attempt", None),
                staged_txt_path=getattr(args, "staged_txt_path", None),
            )
        except Exception as e:
            result = OperationResult(
                status=OperationStatus.ERROR,
                reason=f"Verify staged chapter failed: {e}",
            )
    elif args.command == "show-translation-settings":
        try:
            settings = TranslationSettings(_env_file=PROJECT_ROOT / ".env")
            result = OperationResult(
                status=OperationStatus.OK,
                reason="translation settings loaded",
                data={
                    "batch_size": settings.batch_size,
                    "batch_mode": "adaptive"
                    if settings.batch_size is None
                    else "fixed",
                    "glossary_snapshot_interval": settings.glossary_snapshot_interval,
                },
            )
        except Exception as e:
            result = OperationResult(
                status=OperationStatus.ERROR,
                reason=f"Show translation settings failed: {e}",
                data={"failure_reason": str(e)},
            )
    elif args.command == "check-translation":
        from dich_truyen_agent.qa import run_qa_check

        try:
            # 1. Run check
            report = run_qa_check(args.workspace)

            # 2. Persist report.yaml atomically
            paths = workspace_paths(args.workspace.parent, args.workspace.name)
            qa_report_path = paths.reports / "qa-report.yaml"
            atomic_write_yaml(qa_report_path, report)

            # 3. Print beautiful Markdown table to console stdout
            print("\n### Translation QA Findings Summary")
            print(f"**Passed Checks:** {report.summary['passed']}")
            print(
                f"**Total Findings:** {report.summary['findings_count']} (Errors: {report.summary['error_count']}, Warnings: {report.summary['warning_count']})\n"
            )

            if report.findings:
                print("| Chapter | Type | Severity | Finding Details |")
                print("| :--- | :--- | :--- | :--- |")
                for f in report.findings:
                    msg = f.message
                    if f.details and "snippet" in f.details:
                        msg += f" Context: `{f.details['snippet']}`"
                    print(
                        f"| {f.chapter_id} | {f.finding_type.value} | {f.severity} | {msg} |"
                    )
                print()
            else:
                print("✨ No issues found! Workspace is ready for approval.\n")

            result = OperationResult(
                status=OperationStatus.OK
                if report.summary["passed"]
                else OperationStatus.BLOCKED,
                reason=f"QA check completed with {report.summary['findings_count']} findings",
                report_paths=[
                    str(
                        qa_report_path.resolve()
                        .relative_to(args.workspace.resolve())
                        .as_posix()
                    )
                ],
            )
        except Exception as e:
            result = OperationResult(
                status=OperationStatus.ERROR,
                reason=f"Check translation failed: {e}",
            )
    elif args.command == "approve-qa":
        allow_warnings = getattr(args, "allow_warnings", False)
        result = approve_current_qa(args.workspace, allow_warnings=allow_warnings)
    elif args.command == "export-book":
        from dich_truyen_agent.export import export_book

        try:
            formats_list = [f.strip() for f in args.formats.split(",") if f.strip()]
            result = export_book(args.workspace, formats_list)
        except Exception as e:
            result = OperationResult(
                status=OperationStatus.ERROR,
                reason=f"Export failed: {e}",
            )
    elif args.command == "update-book-metadata":
        from dich_truyen_agent.workspace import update_book_metadata

        try:
            result = update_book_metadata(
                args.workspace,
                args.translated_title,
                args.translated_author,
            )
        except Exception as e:
            result = OperationResult(
                status=OperationStatus.ERROR,
                reason=f"Update metadata failed: {e}",
            )
    else:
        raise ValueError(f"unsupported command: {args.command}")

    _persist_result(workspace_root, args.command, result)
    return result


def _print_result(result: OperationResult) -> None:
    print(f"status: {result.status.value}")
    print(f"reason: {result.reason}")
    if result.progress is not None:
        print(f"progress: {result.progress.completed}/{result.progress.total}")
    for report_path in result.report_paths:
        print(f"report: {report_path}")
    if result.approval_path:
        print(f"approval: {result.approval_path}")


def _print_json_result(result: OperationResult) -> None:
    print(result.model_dump_json(indent=2))


def _print_paused_approval_summary(workspace_root: Path, outcome: RunOutcome) -> None:
    print(f"\n--- Gate Approval Required: {outcome.pending_approval or 'Approval'} ---")
    print(f"Run ID: {outcome.run_id}")
    if outcome.approval_report_path:
        print(f"Report: {outcome.approval_report_path}")
    if outcome.approval_report_hash:
        print(f"Report Hash: {outcome.approval_report_hash[:16]}...")

    rep_path = outcome.approval_report_path
    if rep_path:
        report_file = workspace_root / rep_path
        if report_file.is_file():
            try:
                from dich_truyen_agent.models import CrawlReport

                if outcome.pending_approval == "crawl_approval":
                    rep = load_yaml_model(report_file, CrawlReport)
                    scope_display = rep.scope_summary or rep.scope.value
                    print(f"Scope: {scope_display}")
                    print(
                        f"Selected chapters: {rep.completed_count}/{rep.selected_count} (Source total: {rep.source_discovered_count or rep.discovered_count})"
                    )
                    if rep.warnings:
                        print(f"Warnings ({len(rep.warnings)}):")
                        for w in rep.warnings[:5]:
                            print(f"  - {w}")
                elif outcome.pending_approval == "qa_approval":
                    from dich_truyen_agent.models import QAReport

                    qrep = load_yaml_model(report_file, QAReport)
                    print(
                        f"Total chapters: {qrep.summary.get('total_chapters', 'unknown')}"
                    )
                    print(
                        f"Findings: {qrep.summary.get('findings_count', len(qrep.findings))} "
                        f"(Errors: {qrep.summary.get('error_count', 0)}, "
                        f"Warnings: {qrep.summary.get('warning_count', 0)})"
                    )
                    if qrep.findings:
                        print(f"Findings ({len(qrep.findings)}):")
                        for f in qrep.findings[:5]:
                            print(
                                f"  - Ch.{f.chapter_id} [{f.severity}/{f.finding_type.value}]: {f.message}"
                            )
            except Exception:
                pass


def _print_orchestrate_outcome(
    outcome: Any, workspace_root: Path | None = None
) -> None:
    print(f"status: {outcome.status}")
    print(f"run_id: {outcome.run_id}")
    print(f"span: {outcome.selected_span[0]} -> {outcome.selected_span[1]}")
    print(f"current_phase: {outcome.current_phase}")
    if outcome.pending_approval:
        print(f"pending_approval: {outcome.pending_approval}")
    if outcome.approval_report_path:
        print(f"report: {outcome.approval_report_path}")
    if outcome.error_code:
        print(f"error_code: {outcome.error_code}")
    if outcome.error_message:
        print(f"error_message: {outcome.error_message}")
    if outcome.data and outcome.data.get("quota_reset_at"):
        print(f"quota_reset_at: {outcome.data['quota_reset_at']}")
    if outcome.next_command:
        print(f"next_command: {outcome.next_command}")
    ws_str = workspace_root or (
        outcome.data.get("workspace_root") if outcome.data else None
    )
    if outcome.status == "completed" and ws_str:
        ws_path = Path(ws_str)
        scope_file = ws_path / "reports" / "source-scope.yaml"
        if scope_file.is_file():
            try:
                from dich_truyen_agent.scope import load_source_scope

                rec = load_source_scope(scope_file)
                if rec.mode == "prefix":
                    print(f"scope: prefix {rec.selected_count} of {rec.source_count}")
            except Exception:
                pass
        exports_dir = ws_path / "exports"
        if exports_dir.is_dir():
            for p in sorted(exports_dir.iterdir()):
                if p.is_file():
                    print(f"export: {p}")


def run_orchestrate(args: argparse.Namespace) -> Any:
    orchestrator = BookOrchestrator()

    if args.decision and not args.resume:
        return RunOutcome(
            status="blocked",
            run_id="none",
            selected_span=(
                args.start_at if args.start_at is not _UNSET else "auto",
                args.stop_after if args.stop_after is not _UNSET else "export",
            ),
            current_phase="cli_validation",
            error_code="invalid_arguments",
            error_message="--decision requires --resume",
            exit_code=3,
        )

    # 1. Resolve workspace root
    workspace_arg = getattr(args, "workspace", None)
    slug_arg = getattr(args, "slug", None)
    url_arg = getattr(args, "url", None)
    style_arg = getattr(args, "style", None)
    title_arg = getattr(args, "title", None)
    author_arg = getattr(args, "author", None)
    limit_arg = getattr(args, "limit", None)

    if limit_arg is not None and limit_arg <= 0:
        return RunOutcome(
            status="blocked",
            run_id="none",
            selected_span=("auto", "export"),
            current_phase="cli_validation",
            error_code="invalid_limit",
            error_message=f"--limit must be a positive integer, got {limit_arg}",
            exit_code=3,
        )

    hybrid_overrides: dict[str, Any] = {}
    if getattr(args, "hybrid_quality_profile", None) is not None:
        hybrid_overrides["hybrid_quality_profile"] = args.hybrid_quality_profile
    if getattr(args, "hybrid_qa_mode", None) is not None:
        hybrid_overrides["qa_mode"] = args.hybrid_qa_mode
    if getattr(args, "qa_repair", None) is not None:
        hybrid_overrides["qa_repair"] = args.qa_repair
    if getattr(args, "qa_repair_manifest", None) is not None:
        hybrid_overrides["qa_repair_manifest"] = args.qa_repair_manifest
    if getattr(args, "llama_url", None) is not None:
        hybrid_overrides["llama_url"] = args.llama_url
    if getattr(args, "llama_bin", None) is not None:
        hybrid_overrides["llama_bin"] = args.llama_bin
    if getattr(args, "llama_model", None) is not None:
        hybrid_overrides["llama_model"] = args.llama_model
    if getattr(args, "llama_mtp_model", None) is not None:
        raw_mtp = str(args.llama_mtp_model).strip()
        low_mtp = raw_mtp.lower()
        if low_mtp in {"none", "off", "false", "0"}:
            hybrid_overrides["llama_mtp_model"] = None
            hybrid_overrides["llama_mtp_disabled"] = True
        elif low_mtp in {"builtin", "auto"}:
            hybrid_overrides["llama_mtp_model"] = None
            hybrid_overrides["llama_mtp_disabled"] = False
        else:
            hybrid_overrides["llama_mtp_model"] = raw_mtp
            hybrid_overrides["llama_mtp_disabled"] = False
        hybrid_overrides["llama_mtp_model_explicit"] = True
    if getattr(args, "llama_lora", None) is not None:
        raw_lora = str(args.llama_lora).strip()
        if raw_lora.lower() in {"none", "off", "false", "0"}:
            hybrid_overrides["llama_lora"] = None
            hybrid_overrides["llama_lora_disabled"] = True
        else:
            hybrid_overrides["llama_lora"] = raw_lora
            hybrid_overrides["llama_lora_disabled"] = False
    if getattr(args, "llama_n_cpu_moe", None) is not None:
        hybrid_overrides["llama_n_cpu_moe"] = args.llama_n_cpu_moe
    if getattr(args, "llama_no_autostart", False):
        hybrid_overrides["llama_autostart"] = False
    if getattr(args, "hybrid_chunk_threshold", None) is not None:
        hybrid_overrides["hybrid_chunk_threshold_cjk"] = args.hybrid_chunk_threshold
    if getattr(args, "hybrid_chunk_target", None) is not None:
        hybrid_overrides["hybrid_chunk_target_cjk"] = args.hybrid_chunk_target
    if getattr(args, "hybrid_max_local_cjk", None) is not None:
        hybrid_overrides["hybrid_max_local_cjk"] = args.hybrid_max_local_cjk
    if getattr(args, "hybrid_glossary_mode", None) is not None:
        hybrid_overrides["hybrid_glossary_mode"] = args.hybrid_glossary_mode
    if getattr(args, "hybrid_glossary_window_chapters", None) is not None:
        hybrid_overrides["hybrid_glossary_window_chapters"] = (
            args.hybrid_glossary_window_chapters
        )
    if getattr(args, "hybrid_glossary_batch_candidates", None) is not None:
        hybrid_overrides["hybrid_glossary_batch_candidates"] = (
            args.hybrid_glossary_batch_candidates
        )

    if args.resume:
        # Check creation options
        if any(
            x is not None
            for x in (url_arg, slug_arg, title_arg, author_arg, style_arg, limit_arg)
        ):
            return RunOutcome(
                status="blocked",
                run_id="none",
                selected_span=("auto", "export"),
                current_phase="cli_validation",
                error_code="invalid_arguments",
                error_message="--resume cannot be combined with creation options (--url, --slug, --title, --author, --style, --limit)",
                exit_code=3,
            )

        # Check policy overrides
        explicit_overrides = []
        if args.start_at is not _UNSET:
            explicit_overrides.append("--start-at")
        if args.stop_after is not _UNSET:
            explicit_overrides.append("--stop-after")
        if args.batch_size is not _UNSET:
            explicit_overrides.append("--batch-size")
        if args.timeout is not _UNSET:
            explicit_overrides.append("--timeout")
        if args.chapter_timeout is not _UNSET:
            explicit_overrides.append("--chapter-timeout")
        if args.agent_timeout is not _UNSET:
            explicit_overrides.append("--agent-timeout")
        if args.crawl_timeout is not _UNSET:
            explicit_overrides.append("--crawl-timeout")
        if args.qa_timeout is not _UNSET:
            explicit_overrides.append("--qa-timeout")
        if args.export_timeout is not _UNSET:
            explicit_overrides.append("--export-timeout")
        if args.profile_repair_attempts is not _UNSET:
            explicit_overrides.append("--profile-repair-attempts")
        if args.max_chapter_attempts is not _UNSET:
            explicit_overrides.append("--max-chapter-attempts")
        if args.formats is not _UNSET:
            explicit_overrides.append("--formats")
        if getattr(args, "auto_approve", False):
            explicit_overrides.append("--auto-approve")
        if getattr(args, "allow_warnings", False):
            explicit_overrides.append("--allow-warnings")
        if getattr(args, "allow_harness_permission_bypass", False):
            explicit_overrides.append("--allow-harness-permission-bypass")
        if args.agy_model is not None:
            explicit_overrides.append("--agy-model")
        if args.agy_translation_model is not None:
            explicit_overrides.append("--agy-translation-model")
        if getattr(args, "agy_escalation_model", None) is not None:
            explicit_overrides.append("--agy-escalation-model")
        if getattr(args, "agy_fallback_model", None) is not None:
            explicit_overrides.append("--agy-fallback-model")
        if getattr(args, "seed_chapters", None) is not None:
            explicit_overrides.append("--seed-chapters")
        if getattr(args, "quota_floor_5h", None) is not None:
            explicit_overrides.append("--quota-floor-5h")
        if getattr(args, "quota_floor_weekly", None) is not None:
            explicit_overrides.append("--quota-floor-weekly")
        if getattr(args, "no_quota_wait", False):
            explicit_overrides.append("--no-quota-wait")
        if getattr(args, "quota_auto_wait_5h_explicit", False):
            explicit_overrides.append("--quota-auto-wait-5h")

        if explicit_overrides:
            return RunOutcome(
                status="blocked",
                run_id="none",
                selected_span=("auto", "export"),
                current_phase="cli_validation",
                error_code="invalid_arguments",
                error_message=f"--resume cannot be combined with phase selectors, model options, or policy overrides ({', '.join(explicit_overrides)})",
                exit_code=3,
            )

        if workspace_arg is None:
            return RunOutcome(
                status="blocked",
                run_id="none",
                selected_span=("auto", "export"),
                current_phase="cli_validation",
                error_code="missing_workspace",
                error_message="--workspace is required when using --resume",
                exit_code=3,
            )

        try:
            ws_path = Path(workspace_arg)
            paths = workspace_paths(ws_path.parent, ws_path.name)
            workspace_root = paths.root.resolve()
        except Exception as e:
            return RunOutcome(
                status="blocked",
                run_id="none",
                selected_span=("auto", "export"),
                current_phase="cli_validation",
                error_code="invalid_workspace",
                error_message=f"Invalid workspace path {workspace_arg!r}: {e}",
                exit_code=3,
            )

        outcome = orchestrator.resume(
            workspace_root,
            decision=args.decision,
            engine_override=getattr(args, "engine", None),
            hybrid_overrides=hybrid_overrides or None,
        )
    else:
        # Normal (start) execution
        start_at = args.start_at if args.start_at is not _UNSET else "auto"
        stop_after = args.stop_after if args.stop_after is not _UNSET else "export"
        formats_str = args.formats if args.formats is not _UNSET else "epub,azw3"
        formats_list = [f.strip() for f in formats_str.split(",") if f.strip()]
        batch_size_arg = args.batch_size if args.batch_size is not _UNSET else None
        chapter_timeout_arg = (
            args.chapter_timeout if args.chapter_timeout is not _UNSET else 1800
        )
        crawl_timeout_arg = (
            args.crawl_timeout if args.crawl_timeout is not _UNSET else 21600
        )
        qa_timeout_arg = args.qa_timeout if args.qa_timeout is not _UNSET else 600
        export_timeout_arg = (
            args.export_timeout if args.export_timeout is not _UNSET else 600
        )
        profile_repair_attempts_arg = (
            args.profile_repair_attempts
            if args.profile_repair_attempts is not _UNSET
            else 2
        )
        max_chapter_attempts_arg = (
            args.max_chapter_attempts if args.max_chapter_attempts is not _UNSET else 3
        )

        phases = ("crawl", "translate", "qa", "export")
        if start_at != "auto":
            start_idx = phases.index(start_at)
            stop_idx = phases.index(stop_after)
            if start_idx > stop_idx:
                return RunOutcome(
                    status="blocked",
                    run_id="none",
                    selected_span=(start_at, stop_after),
                    current_phase="cli_validation",
                    error_code="invalid_phase_span",
                    error_message=f"stop_after ({stop_after!r}) cannot precede start_at ({start_at!r})",
                    exit_code=3,
                )

        if workspace_arg is None:
            if not url_arg or not slug_arg:
                return RunOutcome(
                    status="blocked",
                    run_id="none",
                    selected_span=(start_at, stop_after),
                    current_phase="cli_validation",
                    error_code="missing_arguments",
                    error_message="Both --url and --slug are required when --workspace is omitted",
                    exit_code=3,
                )
            books_root = PROJECT_ROOT / "books"
            try:
                paths = workspace_paths(books_root, slug_arg)
                workspace_root = paths.root
            except Exception as e:
                return RunOutcome(
                    status="blocked",
                    run_id="none",
                    selected_span=(start_at, stop_after),
                    current_phase="cli_validation",
                    error_code="invalid_slug",
                    error_message=f"Invalid book slug {slug_arg!r}: {e}",
                    exit_code=3,
                )
        else:
            try:
                ws_path = Path(workspace_arg)
                paths = workspace_paths(ws_path.parent, ws_path.name)
                workspace_root = paths.root.resolve()
            except Exception as e:
                return RunOutcome(
                    status="blocked",
                    run_id="none",
                    selected_span=(start_at, stop_after),
                    current_phase="cli_validation",
                    error_code="invalid_workspace",
                    error_message=f"Invalid workspace path {workspace_arg!r}: {e}",
                    exit_code=3,
                )
            if slug_arg is not None and workspace_root.name != slug_arg:
                return RunOutcome(
                    status="blocked",
                    run_id="none",
                    selected_span=(start_at, stop_after),
                    current_phase="cli_validation",
                    error_code="slug_mismatch",
                    error_message=f"Workspace path slug {workspace_root.name!r} does not match --slug {slug_arg!r}",
                    exit_code=3,
                )

        paths = workspace_paths(workspace_root.parent, workspace_root.name)
        is_existing = paths.book.is_file()

        if not is_existing:
            if not url_arg:
                return RunOutcome(
                    status="blocked",
                    run_id="none",
                    selected_span=(start_at, stop_after),
                    current_phase="cli_validation",
                    error_code="missing_url",
                    error_message="--url is required to initialize a new workspace",
                    exit_code=3,
                )
            if not style_arg:
                return RunOutcome(
                    status="blocked",
                    run_id="none",
                    selected_span=(start_at, stop_after),
                    current_phase="cli_validation",
                    error_code="missing_style",
                    error_message="--style is required to initialize a new workspace",
                    exit_code=3,
                )
        else:
            meta = load_yaml_model(paths.book, BookMetadata)
            if url_arg is not None and meta.source_url and meta.source_url != url_arg:
                return RunOutcome(
                    status="blocked",
                    run_id="none",
                    selected_span=(start_at, stop_after),
                    current_phase="cli_validation",
                    error_code="source_url_mismatch",
                    error_message=f"Workspace source URL {meta.source_url!r} does not match --url {url_arg!r}",
                    exit_code=3,
                )
            if title_arg is not None or author_arg is not None:
                return RunOutcome(
                    status="blocked",
                    run_id="none",
                    selected_span=(start_at, stop_after),
                    current_phase="cli_validation",
                    error_code="creation_only_option",
                    error_message="--title and --author are creation-only options and cannot be used on an existing workspace",
                    exit_code=3,
                )
            if style_arg is not None and paths.style.is_file():
                try:
                    style_path = resolve_style_path(PROJECT_ROOT, Path(style_arg))
                    existing_style = load_style(paths.style)
                    proposed_style = load_style(style_path)
                    if getattr(proposed_style, "genre_profile", None) != getattr(
                        existing_style, "genre_profile", None
                    ):
                        return RunOutcome(
                            status="blocked",
                            run_id="none",
                            selected_span=(start_at, stop_after),
                            current_phase="cli_validation",
                            error_code="style_mismatch",
                            error_message=f"Workspace style does not match --style {style_arg!r}",
                            exit_code=3,
                        )
                except Exception as e:
                    return RunOutcome(
                        status="blocked",
                        run_id="none",
                        selected_span=(start_at, stop_after),
                        current_phase="cli_validation",
                        error_code="style_mismatch",
                        error_message=f"Invalid or mismatching style: {e}",
                        exit_code=3,
                    )
            if limit_arg is not None and paths.source_scope.is_file():
                from dich_truyen_agent.scope import load_source_scope

                try:
                    scope_rec = load_source_scope(paths.source_scope)
                    if limit_arg != scope_rec.requested_limit:
                        return RunOutcome(
                            status="blocked",
                            run_id="none",
                            selected_span=(start_at, stop_after),
                            current_phase="cli_validation",
                            error_code="scope_conflict",
                            error_message=f"Cannot change scope limit of existing scoped workspace from {scope_rec.requested_limit} to {limit_arg}",
                            exit_code=3,
                        )
                except Exception:
                    pass

        if getattr(args, "no_quota_wait", False) and getattr(
            args, "quota_auto_wait_5h_explicit", False
        ):
            return RunOutcome(
                status="blocked",
                run_id="none",
                selected_span=(start_at, stop_after),
                current_phase="cli_validation",
                error_code="invalid_arguments",
                error_message="Cannot combine --no-quota-wait and --quota-auto-wait-5h",
                exit_code=3,
            )

        effective_global_model, effective_translation_model = (
            OrchestratorConfig.resolve_models(
                explicit_global=args.agy_model,
                explicit_translation=args.agy_translation_model,
                env_file=PROJECT_ROOT / ".env",
            )
        )
        effective_escalation_model = OrchestratorConfig.resolve_escalation_model(
            explicit_escalation=getattr(args, "agy_escalation_model", None),
            env_file=PROJECT_ROOT / ".env",
        )
        effective_fallback_model, fallback_explicit = (
            OrchestratorConfig.resolve_fallback_model(
                explicit_fallback=getattr(args, "agy_fallback_model", None),
                env_file=PROJECT_ROOT / ".env",
            )
        )
        try:
            effective_batch_size = OrchestratorConfig.resolve_batch_size(
                explicit_batch_size=batch_size_arg,
                env_file=PROJECT_ROOT / ".env",
            )
            effective_seed_chapters = OrchestratorConfig.resolve_seed_chapters(
                explicit_seed_chapters=getattr(args, "seed_chapters", None),
                env_file=PROJECT_ROOT / ".env",
            )
            explicit_auto_wait: bool | None = (
                False
                if getattr(args, "no_quota_wait", False)
                else (
                    True
                    if getattr(args, "quota_auto_wait_5h_explicit", False)
                    else None
                )
            )
            (
                effective_floor_5h,
                effective_floor_weekly,
                effective_auto_wait_5h,
            ) = OrchestratorConfig.resolve_quota_settings(
                explicit_floor_5h=getattr(args, "quota_floor_5h", None),
                explicit_floor_weekly=getattr(args, "quota_floor_weekly", None),
                explicit_auto_wait_5h=explicit_auto_wait,
                env_file=PROJECT_ROOT / ".env",
            )
            qa_manifest_arg = getattr(args, "qa_repair_manifest", None)
            if qa_manifest_arg is not None and (start_at != "qa" or stop_after != "qa"):
                raise ValueError(
                    "--qa-repair-manifest is only allowed with --start-at qa --stop-after qa"
                )
            hybrid_cfg = OrchestratorConfig.resolve_hybrid_settings(
                explicit_engine=getattr(args, "engine", None),
                explicit_llama_url=getattr(args, "llama_url", None),
                explicit_llama_bin=getattr(args, "llama_bin", None),
                explicit_llama_model=getattr(args, "llama_model", None),
                explicit_llama_mtp_model=getattr(args, "llama_mtp_model", None),
                explicit_llama_lora=getattr(args, "llama_lora", None),
                explicit_llama_n_cpu_moe=getattr(args, "llama_n_cpu_moe", None),
                explicit_llama_autostart=(
                    False if getattr(args, "llama_no_autostart", False) else None
                ),
                explicit_quality_profile=getattr(args, "hybrid_quality_profile", None),
                explicit_chunk_threshold=getattr(args, "hybrid_chunk_threshold", None),
                explicit_chunk_target=getattr(args, "hybrid_chunk_target", None),
                explicit_max_local_cjk=getattr(args, "hybrid_max_local_cjk", None),
                explicit_glossary_mode=getattr(args, "hybrid_glossary_mode", None),
                explicit_glossary_window_chapters=getattr(
                    args, "hybrid_glossary_window_chapters", None
                ),
                explicit_glossary_batch_candidates=getattr(
                    args, "hybrid_glossary_batch_candidates", None
                ),
                env_file=PROJECT_ROOT / ".env",
            )
            easy_overrides: dict[str, Any] = {}
            if getattr(args, "engine", None) is not None:
                easy_overrides["engine"] = args.engine
            elif hybrid_cfg.get("engine") == "auto":
                easy_overrides["engine"] = "auto"
            if getattr(args, "hybrid_quality_profile", None) is not None:
                easy_overrides["hybrid_quality_profile"] = args.hybrid_quality_profile
            elif hybrid_cfg.get("hybrid_quality_profile") == "easy" and (
                hybrid_cfg.get("engine") != "agy"
                or hybrid_cfg.get("hybrid_quality_profile_explicit")
            ):
                easy_overrides["hybrid_quality_profile"] = "easy"
            if getattr(args, "hybrid_qa_mode", None) is not None:
                easy_overrides["qa_mode"] = args.hybrid_qa_mode
            if getattr(args, "qa_repair", None) is not None:
                easy_overrides["qa_repair"] = args.qa_repair
            if getattr(args, "hybrid_glossary_mode", None) is not None:
                easy_overrides["hybrid_glossary_mode"] = args.hybrid_glossary_mode
            easy_overrides["start_at"] = start_at
            easy_overrides["stop_after"] = stop_after
            resolved_easy: dict[str, Any] | None = None
            if (
                easy_overrides.get("engine") == "auto"
                or easy_overrides.get("hybrid_quality_profile") == "easy"
                or easy_overrides.get("qa_mode") is not None
                or easy_overrides.get("qa_repair") is not None
            ):
                from dich_truyen_agent.orchestrator.models import resolve_easy_policy

                resolved_easy = resolve_easy_policy(
                    {}, easy_overrides, resume=False, env_file=PROJECT_ROOT / ".env"
                )
            from dich_truyen_agent.orchestrator.calibration import (
                resolve_calibration_from_env,
            )

            cal_path, cal_digest = resolve_calibration_from_env(
                resume=False, env_file=PROJECT_ROOT / ".env"
            )
            if cal_path:
                hybrid_cfg["difficulty_calibration_path"] = cal_path
            if cal_digest:
                hybrid_cfg["difficulty_calibration_digest"] = cal_digest
        except Exception as e:
            return RunOutcome(
                status="blocked",
                run_id="none",
                selected_span=(start_at, stop_after),
                current_phase="cli_validation",
                error_code="config_validation_error",
                error_message=str(e),
                exit_code=3,
            )

        try:
            easy_fields: dict[str, Any] = (
                {
                    "engine": resolved_easy["requested_engine"],
                    "requested_engine": resolved_easy["requested_engine"],
                    "effective_engine": resolved_easy["effective_engine"],
                    "hybrid_quality_profile": resolved_easy["hybrid_quality_profile"],
                    "hybrid_quality_revision": resolved_easy["hybrid_quality_revision"],
                    "qa_mode": resolved_easy["qa_mode"],
                    "qa_mode_explicit": resolved_easy["qa_mode_explicit"],
                    "qa_repair": resolved_easy["qa_repair"],
                    "qa_repair_explicit": resolved_easy["qa_repair_explicit"],
                    "policy_digest": resolved_easy["policy_digest"],
                }
                if resolved_easy is not None
                else {
                    **(
                        {
                            "qa_mode": getattr(args, "hybrid_qa_mode", None),
                            "qa_mode_explicit": getattr(args, "hybrid_qa_mode", None)
                            is not None,
                        }
                        if getattr(args, "hybrid_qa_mode", None) is not None
                        else {}
                    ),
                    **(
                        {
                            "qa_repair": getattr(args, "qa_repair", None),
                            "qa_repair_explicit": getattr(args, "qa_repair", None)
                            is not None,
                        }
                        if getattr(args, "qa_repair", None) is not None
                        else {}
                    ),
                }
            )
            merged_hybrid_cfg = {**hybrid_cfg, **easy_fields}
            config = OrchestratorConfig(
                workspace_root=workspace_root,
                source_url=url_arg,
                book_slug=slug_arg or workspace_root.name,
                title=title_arg,
                author=author_arg,
                style=style_arg,
                scope_limit=limit_arg,
                start_at=start_at,
                stop_after=stop_after,
                formats=formats_list,
                batch_size=effective_batch_size,
                timeout_seconds=chapter_timeout_arg,
                crawl_timeout_seconds=crawl_timeout_arg,
                translation_timeout_seconds=chapter_timeout_arg,
                qa_timeout_seconds=qa_timeout_arg,
                export_timeout_seconds=export_timeout_arg,
                max_repair_attempts=profile_repair_attempts_arg,
                max_chapter_attempts=max_chapter_attempts_arg,
                auto_approve=getattr(args, "auto_approve", False),
                allow_warnings=getattr(args, "allow_warnings", False),
                allow_harness_permission_bypass=getattr(
                    args, "allow_harness_permission_bypass", False
                ),
                global_model=effective_global_model,
                translation_model=effective_translation_model,
                escalation_model=effective_escalation_model,
                fallback_model=effective_fallback_model,
                fallback_model_explicit=fallback_explicit,
                seed_chapters=effective_seed_chapters,
                quota_floor_5h=effective_floor_5h,
                quota_floor_weekly=effective_floor_weekly,
                quota_auto_wait_5h=effective_auto_wait_5h,
                **merged_hybrid_cfg,
                qa_repair_manifest=getattr(args, "qa_repair_manifest", None),
            )
            if config.engine in ("hybrid", "auto"):
                validate_loopback_url(config.llama_url)
        except Exception as e:
            return RunOutcome(
                status="blocked",
                run_id="none",
                selected_span=(start_at, stop_after),
                current_phase="cli_validation",
                error_code="config_validation_error",
                error_message=str(e),
                exit_code=3,
            )

        outcome = orchestrator.start(config)

    # Interactive prompt loop
    seen_gates: set[tuple[str, str | None, str | None]] = set()

    is_interactive = (
        sys.stdin.isatty()
        and sys.stdout.isatty()
        and not getattr(args, "json", False)
        and not getattr(args, "auto_approve", False)
    )

    while (
        outcome.status == "paused" and bool(outcome.pending_approval) and is_interactive
    ):
        gate_key = (
            outcome.run_id,
            outcome.pending_approval,
            outcome.approval_report_hash,
        )
        if gate_key in seen_gates:
            print(
                "Repeated approval interrupt for identical gate and report hash. Halting."
            )
            break
        seen_gates.add(gate_key)

        _print_paused_approval_summary(workspace_root, outcome)

        try:
            choice = input("Approve and proceed? [y/N]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            choice = ""

        if choice in ("y", "yes"):
            outcome = orchestrator.resume(workspace_root, decision="approve")
        elif choice in ("n", "no"):
            outcome = orchestrator.resume(workspace_root, decision="reject")
            break
        else:
            break

    outcome.data["workspace_root"] = str(workspace_root)
    return outcome


def main() -> None:
    args = build_parser().parse_args()
    if args.command == "orchestrate":
        outcome = run_orchestrate(args)
        if getattr(args, "json", False):
            print(outcome.model_dump_json(indent=2))
        else:
            _print_orchestrate_outcome(outcome)
        sys.exit(outcome.exit_code)

    result = run_command(args)
    if getattr(args, "json", False):
        _print_json_result(result)
    else:
        _print_result(result)


if __name__ == "__main__":
    main()
