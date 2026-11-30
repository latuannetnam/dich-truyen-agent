from pathlib import Path

from dich_truyen_agent.cli import build_parser, run_command
from dich_truyen_agent.models import OperationResult, OperationStatus
from dich_truyen_agent.storage import load_yaml_model


def test_help_lists_phase_one_commands(capsys) -> None:
    parser = build_parser()
    parser.print_help()
    output = capsys.readouterr().out
    for command in (
        "init-book",
        "inspect-workspace",
        "approve-checkpoint",
        "check-gate",
        "validate-style",
    ):
        assert command in output


def test_init_book_writes_compact_result(tmp_path: Path) -> None:
    args = build_parser().parse_args(
        [
            "init-book",
            "--books-root",
            str(tmp_path / "books"),
            "--slug",
            "demo",
            "--source-url",
            "https://example.com/book",
            "--title",
            "Demo",
        ]
    )

    result = run_command(args)
    result_path = tmp_path / "books" / "demo" / "reports" / "results" / "init-book.yaml"

    assert result.status is OperationStatus.OK
    assert load_yaml_model(result_path, OperationResult) == result
    serialized = result_path.read_text(encoding="utf-8")
    assert "chapter_body" not in serialized
    assert "verbose" not in serialized


def test_validate_style_is_compact(tmp_path: Path) -> None:
    style = tmp_path / "style.yaml"
    style.write_text(
        "name: custom\ndescription: Custom\nguidelines: []\n"
        "vocabulary: {}\ntone: formal\nexamples: []\n",
        encoding="utf-8",
    )
    args = build_parser().parse_args(["validate-style", "--style", str(style)])
    result = run_command(args)
    assert result.status is OperationStatus.OK
    assert result.reason == "style is valid: custom"


def test_init_book_resume_uses_workspace_style_snapshot(tmp_path: Path) -> None:
    style = tmp_path / "style.yaml"
    style.write_text(
        "name: custom\ndescription: Custom\nguidelines: []\n"
        "vocabulary: {}\ntone: formal\nexamples: []\n",
        encoding="utf-8",
    )
    command = [
        "init-book",
        "--books-root",
        str(tmp_path / "books"),
        "--slug",
        "demo",
        "--source-url",
        "https://example.com/book",
        "--title",
        "Demo",
        "--style",
        str(style),
    ]
    assert run_command(build_parser().parse_args(command)).status is OperationStatus.OK
    style.unlink()

    result = run_command(build_parser().parse_args([*command, "--resume"]))

    assert result.status is OperationStatus.OK
    assert result.reason == "workspace is valid"


def test_skill_skeletons_are_honest_phase_one_contracts() -> None:
    skills_root = Path(".agents") / "skills"
    for skill_name in (
        "ag-translate-book",
        "ag-check-translation",
        "ag-export-book",
    ):
        text = (skills_root / skill_name / "SKILL.md").read_text(encoding="utf-8")
        assert f'name: "{skill_name}"' in text
        assert "GENERATED from .harness/source" in text
        assert "description:" in text
        assert "short-description:" in text
        assert "books/<book-slug>" in text
        assert "checkpoint" in text.lower()


def test_cli_help_lists_phase_two_commands(capsys) -> None:
    parser = build_parser()
    parser.print_help()
    output = capsys.readouterr().out
    for command in (
        "crawl-book",
        "validate-crawl-profile",
        "promote-crawl-profile",
        "approve-crawl",
    ):
        assert command in output


def test_cli_help_lists_compact_translation_orchestration_commands(capsys) -> None:
    parser = build_parser()
    parser.print_help()
    output = capsys.readouterr().out
    assert "next-translation-work-item" in output
    assert "verify-staged-chapter" in output


def test_compact_translation_commands_accept_json_flag(tmp_path: Path) -> None:
    parser = build_parser()

    next_args = parser.parse_args(
        [
            "next-translation-work-item",
            "--workspace",
            str(tmp_path / "books" / "demo"),
            "--json",
        ]
    )
    verify_args = parser.parse_args(
        [
            "verify-staged-chapter",
            "--workspace",
            str(tmp_path / "books" / "demo"),
            "--chapter-id",
            "1",
            "--json",
        ]
    )
    promote_args = parser.parse_args(
        [
            "promote-chapter",
            "--workspace",
            str(tmp_path / "books" / "demo"),
            "--chapter-id",
            "1",
            "--json",
        ]
    )

    assert next_args.json is True
    assert verify_args.json is True
    assert promote_args.json is True


def test_cli_help_lists_translation_settings_command(capsys) -> None:
    parser = build_parser()
    parser.print_help()
    output = capsys.readouterr().out
    assert "show-translation-settings" in output


def test_show_translation_settings_returns_batch_size(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr("dich_truyen_agent.cli.PROJECT_ROOT", tmp_path)
    monkeypatch.setenv("DICH_TRUYEN_TRANSLATION_BATCH_SIZE", "9")
    monkeypatch.delenv("DICH_TRUYEN_GLOSSARY_SNAPSHOT_INTERVAL", raising=False)
    monkeypatch.delenv(
        "DICH_TRUYEN_TRANSLATION_GLOSSARY_SNAPSHOT_INTERVAL", raising=False
    )
    args = build_parser().parse_args(["show-translation-settings", "--json"])

    result = run_command(args)

    assert result.status is OperationStatus.OK
    assert result.data["batch_size"] == 9
    assert result.data["batch_mode"] == "fixed"
    assert result.data["glossary_snapshot_interval"] == 50


def test_show_translation_settings_reads_glossary_snapshot_interval(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr("dich_truyen_agent.cli.PROJECT_ROOT", tmp_path)
    monkeypatch.setenv("DICH_TRUYEN_GLOSSARY_SNAPSHOT_INTERVAL", "25")
    args = build_parser().parse_args(["show-translation-settings", "--json"])

    result = run_command(args)

    assert result.status is OperationStatus.OK
    assert result.data["glossary_snapshot_interval"] == 25


def test_show_translation_settings_reports_invalid_batch_size(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr("dich_truyen_agent.cli.PROJECT_ROOT", tmp_path)
    monkeypatch.setenv("DICH_TRUYEN_TRANSLATION_BATCH_SIZE", "0")
    args = build_parser().parse_args(["show-translation-settings", "--json"])

    result = run_command(args)

    assert result.status is OperationStatus.ERROR
    assert "batch_size" in result.reason


def test_show_translation_settings_reports_invalid_snapshot_interval(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr("dich_truyen_agent.cli.PROJECT_ROOT", tmp_path)
    monkeypatch.setenv("DICH_TRUYEN_GLOSSARY_SNAPSHOT_INTERVAL", "-1")
    args = build_parser().parse_args(["show-translation-settings", "--json"])

    result = run_command(args)

    assert result.status is OperationStatus.ERROR
    assert "glossary_snapshot_interval" in result.reason


def test_show_translation_settings_reports_adaptive_mode_when_unset(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr("dich_truyen_agent.cli.PROJECT_ROOT", tmp_path)
    monkeypatch.delenv("DICH_TRUYEN_TRANSLATION_BATCH_SIZE", raising=False)
    args = build_parser().parse_args(["show-translation-settings", "--json"])

    result = run_command(args)

    assert result.status is OperationStatus.OK
    assert result.data["batch_size"] is None
    assert result.data["batch_mode"] == "adaptive"


def test_orchestrate_rejects_non_positive_batch_size(
    tmp_path: Path, monkeypatch
) -> None:
    from dich_truyen_agent.cli import run_orchestrate

    monkeypatch.setattr("dich_truyen_agent.cli.PROJECT_ROOT", tmp_path)
    ws = tmp_path / "books" / "demo-book"
    ws.mkdir(parents=True)
    args = build_parser().parse_args(
        [
            "orchestrate",
            "--workspace",
            str(ws),
            "--url",
            "https://example.com/book/",
            "--style",
            "general",
            "--batch-size",
            "0",
        ]
    )

    outcome = run_orchestrate(args)

    assert outcome.status == "blocked"
    assert outcome.exit_code == 3
    assert outcome.error_code == "config_validation_error"
    assert "batch_size must be positive" in (outcome.error_message or "")


def test_cli_validate_crawl_profile(tmp_path: Path) -> None:
    # Setup dummy workspace
    workspace = tmp_path / "books" / "demo-book"
    workspace.mkdir(parents=True)
    (workspace / "reports" / "results").mkdir(parents=True)

    # Write metadata
    from dich_truyen_agent.models import BookMetadata
    from dich_truyen_agent.storage import atomic_write_yaml

    metadata = BookMetadata(
        book_slug="demo-book",
        source_url="https://www.piaotia.com/html/8/8717/index.html",
        title="Demo Book",
    )
    atomic_write_yaml(workspace / "book.yaml", metadata)

    # Write crawl profile
    profile_path = tmp_path / "profile.yaml"
    profile_path.write_text(
        "schema_version: 1\n"
        "domain: www.piaotia.com\n"
        "index:\n"
        "  chapter_link_selector: '.chapters a'\n"
        "  pagination_selector: null\n"
        "  list_section_selectors: []\n"
        "chapter:\n"
        "  title_selector: h1\n"
        "  content_selector: '#content'\n"
        "  remove_selectors: []\n"
        "encoding:\n"
        "  index: gbk\n"
        "  chapter: gbk\n"
        "validation:\n"
        "  min_chapter_characters: 10\n",
        encoding="utf-8",
    )

    args = build_parser().parse_args(
        [
            "validate-crawl-profile",
            "--workspace",
            str(workspace),
            "--profile",
            str(profile_path),
        ]
    )
    res = run_command(args)
    assert res.status is OperationStatus.OK
    assert "is valid" in res.reason


def test_update_book_metadata_cli(tmp_path: Path) -> None:
    args = build_parser().parse_args(
        [
            "init-book",
            "--books-root",
            str(tmp_path / "books"),
            "--slug",
            "demo",
            "--source-url",
            "https://example.com/book",
            "--title",
            "Demo",
        ]
    )
    run_command(args)

    update_args = build_parser().parse_args(
        [
            "update-book-metadata",
            "--workspace",
            str(tmp_path / "books" / "demo"),
            "--translated-title",
            "Tiêu đề đã dịch",
            "--translated-author",
            "Tác giả đã dịch",
        ]
    )
    result = run_command(update_args)
    assert result.status is OperationStatus.OK

    from dich_truyen_agent.models import BookMetadata

    metadata = load_yaml_model(tmp_path / "books" / "demo" / "book.yaml", BookMetadata)
    assert metadata.translated_title == "Tiêu đề đã dịch"
    assert metadata.translated_author == "Tác giả đã dịch"


def test_orchestrate_rejects_agy_fallback_model_on_resume(tmp_path: Path) -> None:
    from dich_truyen_agent.cli import run_orchestrate

    ws = tmp_path / "books" / "demo-book"
    ws.mkdir(parents=True)
    args = build_parser().parse_args(
        [
            "orchestrate",
            "--workspace",
            str(ws),
            "--resume",
            "--agy-fallback-model",
            "claude-sonnet-5-5-medium",
        ]
    )
    outcome = run_orchestrate(args)
    assert outcome.status == "blocked"
    assert outcome.exit_code == 3
    assert "--agy-fallback-model" in (outcome.error_message or "")
