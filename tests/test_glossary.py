import pytest
from pathlib import Path
from pydantic import ValidationError

from dich_truyen_agent.models import (
    GlossaryTerm,
    BookGlossary,
    GlossaryConflict,
    GlossaryConflictReport,
    OperationStatus,
)
from dich_truyen_agent.paths import workspace_paths
from dich_truyen_agent.workspace import initialize_workspace, inspect_workspace


def test_glossary_models():
    # Valid term
    term = GlossaryTerm(
        translation="Lâm Phong",
        category="character",
        source="initial_generation",
        is_canonical=False,
        note="Main character",
    )
    assert term.translation == "Lâm Phong"
    assert term.category == "character"
    assert term.is_canonical is False

    # Invalid category is allowed (since it's a string), but empty/missing required is rejected
    with pytest.raises(ValidationError):
        GlossaryTerm(category="character", source="manual")  # missing translation

    # Book glossary
    glossary = BookGlossary(terms={"林枫": term})
    assert glossary.terms["林枫"].translation == "Lâm Phong"

    # Invalid extra field
    with pytest.raises(ValidationError):
        BookGlossary(terms={"林枫": term}, extra_field="forbidden")

    # Valid conflict
    conflict = GlossaryConflict(
        term="林枫",
        existing_translation="Lâm Phong",
        existing_source="manual",
        proposed_translation="Lâm Phong 2",
        proposed_source="chapter_1_proposal",
        chapter_id=1,
    )
    assert conflict.term == "林枫"
    assert conflict.chapter_id == 1

    # Invalid conflict (negative/zero chapter_id)
    with pytest.raises(ValidationError):
        GlossaryConflict(
            term="林枫",
            existing_translation="Lâm Phong",
            existing_source="manual",
            proposed_translation="Lâm Phong 2",
            proposed_source="chapter_1_proposal",
            chapter_id=0,
        )


def test_glossary_paths(books_root):
    paths = workspace_paths(books_root, "demo-book")
    assert paths.glossary == paths.root / "glossary.yaml"
    assert paths.glossary_snapshots == paths.root / "checkpoints" / "glossary-snapshots"
    assert (
        paths.glossary_conflicts == paths.root / "reports" / "glossary-conflicts.yaml"
    )


def test_initialize_workspace_creates_glossary_snapshots_dir(
    books_root, metadata, catalog, style
):
    result = initialize_workspace(books_root, metadata, catalog, style)
    assert result.status == OperationStatus.OK

    paths = workspace_paths(books_root, metadata.book_slug)
    assert paths.glossary_snapshots.is_dir()

    inspect_result = inspect_workspace(paths.root)
    assert inspect_result.status == OperationStatus.OK


def test_initial_glossary_generation(books_root, metadata, catalog, style):
    from dich_truyen_agent.glossary import initialize_glossary_file
    from dich_truyen_agent.storage import load_yaml_model

    initialize_workspace(books_root, metadata, catalog, style)
    paths = workspace_paths(books_root, metadata.book_slug)

    terms_extracted = {
        "林枫": {
            "translation": "Lâm Phong",
            "category": "character",
            "note": "Main character",
        },
        "青云宗": {"translation": "Thanh Vân Tông", "category": "sect"},
    }

    result = initialize_glossary_file(paths.root, terms_extracted)
    assert result.status == OperationStatus.OK
    assert paths.glossary.is_file()

    glossary = load_yaml_model(paths.glossary, BookGlossary)
    assert "林枫" in glossary.terms
    assert glossary.terms["林枫"].translation == "Lâm Phong"
    assert glossary.terms["林枫"].category == "character"
    assert glossary.terms["林枫"].source == "initial_generation"
    assert glossary.terms["林枫"].is_canonical is False

    assert "青云宗" in glossary.terms
    assert glossary.terms["青云宗"].translation == "Thanh Vân Tông"
    assert glossary.terms["青云宗"].category == "sect"
    assert glossary.terms["青云宗"].is_canonical is False


def test_glossary_cli_generate_glossary(books_root, metadata, catalog, style, tmp_path):
    from dich_truyen_agent.cli import build_parser, run_command
    from dich_truyen_agent.storage import load_yaml_model
    import yaml

    initialize_workspace(books_root, metadata, catalog, style)
    paths = workspace_paths(books_root, metadata.book_slug)

    # Create a terms input file
    input_file = tmp_path / "terms.yaml"
    terms_data = {
        "林枫": {
            "translation": "Lâm Phong",
            "category": "character",
            "note": "Main character",
        }
    }
    with input_file.open("w", encoding="utf-8") as stream:
        yaml.safe_dump(terms_data, stream)

    parser = build_parser()
    args = parser.parse_args(
        [
            "generate-glossary",
            "--books-root",
            str(books_root),
            "--slug",
            metadata.book_slug,
            "--terms-input",
            str(input_file),
        ]
    )

    result = run_command(args)
    assert result.status == OperationStatus.OK
    assert paths.glossary.is_file()

    glossary = load_yaml_model(paths.glossary, BookGlossary)
    assert "林枫" in glossary.terms
    assert glossary.terms["林枫"].translation == "Lâm Phong"


def test_merge_proposals_and_snapshots(books_root, metadata, catalog, style):
    from dich_truyen_agent.glossary import (
        initialize_glossary_file,
        merge_glossary_proposals,
    )
    from dich_truyen_agent.storage import load_yaml_model

    initialize_workspace(books_root, metadata, catalog, style)
    paths = workspace_paths(books_root, metadata.book_slug)

    # Initialize with 1 term
    initialize_glossary_file(
        paths.root, {"林枫": {"translation": "Lâm Phong", "category": "character"}}
    )

    # Proposals for chapter 1
    proposals_ch1 = {
        "林枫": GlossaryTerm(
            translation="Lâm Phong",
            category="character",
            source="ch1",
            note="Updated note",
        ),
        "苏颜": GlossaryTerm(translation="Tô Nhan", category="character", source="ch1"),
    }

    result = merge_glossary_proposals(paths.root, 1, proposals_ch1)
    assert result.status == OperationStatus.OK

    # Verify snapshot
    snapshot_path = paths.glossary_snapshots / "chapter-0001.yaml"
    assert snapshot_path.is_file()
    snapshot_glossary = load_yaml_model(snapshot_path, BookGlossary)
    assert "苏颜" not in snapshot_glossary.terms  # Snapshot taken BEFORE merge
    assert "林枫" in snapshot_glossary.terms

    # Verify merged glossary
    glossary = load_yaml_model(paths.glossary, BookGlossary)
    assert "苏颜" in glossary.terms
    assert glossary.terms["苏颜"].translation == "Tô Nhan"
    assert glossary.terms["苏颜"].source == "chapter_1_proposal"
    assert glossary.terms["林枫"].note == "Updated note"  # Note updated


def test_conflict_reporting_and_locks(books_root, metadata, catalog, style):
    from dich_truyen_agent.glossary import (
        initialize_glossary_file,
        merge_glossary_proposals,
    )
    from dich_truyen_agent.storage import load_yaml_model, atomic_write_yaml

    initialize_workspace(books_root, metadata, catalog, style)
    paths = workspace_paths(books_root, metadata.book_slug)

    # Initialize glossary
    initialize_glossary_file(
        paths.root, {"林枫": {"translation": "Lâm Phong", "category": "character"}}
    )

    # Manually lock the term (simulate by direct edit)
    glossary = load_yaml_model(paths.glossary, BookGlossary)
    glossary.terms["林枫"].is_canonical = True
    glossary.terms["林枫"].translation = "Lâm Phong Locked"
    atomic_write_yaml(paths.glossary, glossary)

    # Proposals containing mismatching term
    proposals = {
        "林枫": GlossaryTerm(
            translation="Lâm Phong New", category="character", source="ch2"
        )
    }

    result = merge_glossary_proposals(paths.root, 2, proposals)
    assert result.status == OperationStatus.OK
    assert paths.glossary_conflicts.is_file()

    # Assert existing canonical term is PRESERVED
    glossary = load_yaml_model(paths.glossary, BookGlossary)
    assert glossary.terms["林枫"].translation == "Lâm Phong Locked"

    # Assert conflict report populated
    conflict_report = load_yaml_model(paths.glossary_conflicts, GlossaryConflictReport)
    assert len(conflict_report.conflicts) == 1
    assert conflict_report.conflicts[0].term == "林枫"
    assert conflict_report.conflicts[0].existing_translation == "Lâm Phong Locked"
    assert conflict_report.conflicts[0].proposed_translation == "Lâm Phong New"
    assert conflict_report.conflicts[0].chapter_id == 2


def test_glossary_cli_merge_and_lock(books_root, metadata, catalog, style, tmp_path):
    from dich_truyen_agent.cli import build_parser, run_command
    from dich_truyen_agent.glossary import initialize_glossary_file
    from dich_truyen_agent.storage import load_yaml_model
    import yaml

    initialize_workspace(books_root, metadata, catalog, style)
    paths = workspace_paths(books_root, metadata.book_slug)

    # Initialize glossary with 1 term
    initialize_glossary_file(
        paths.root, {"林枫": {"translation": "Lâm Phong", "category": "character"}}
    )

    # proposals file
    prop_file = tmp_path / "proposals.yaml"
    with prop_file.open("w", encoding="utf-8") as stream:
        yaml.safe_dump(
            {
                "林枫": {"translation": "Lâm Phong", "category": "character"},
                "青云宗": {"translation": "Thanh Vân Tông", "category": "sect"},
            },
            stream,
        )

    parser = build_parser()

    # Run merge proposals
    args_merge = parser.parse_args(
        [
            "merge-proposals",
            "--workspace",
            str(paths.root),
            "--chapter-id",
            "1",
            "--proposals",
            str(prop_file),
        ]
    )
    result_merge = run_command(args_merge)
    assert result_merge.status == OperationStatus.OK

    # Assert merged successfully
    glossary = load_yaml_model(paths.glossary, BookGlossary)
    assert "青云宗" in glossary.terms
    assert glossary.terms["青云宗"].translation == "Thanh Vân Tông"
    assert glossary.terms["青云宗"].is_canonical is False

    # Run lock term
    args_lock = parser.parse_args(
        ["lock-term", "--workspace", str(paths.root), "--term", "青云宗"]
    )
    result_lock = run_command(args_lock)
    assert result_lock.status == OperationStatus.OK

    # Assert locked successfully
    glossary = load_yaml_model(paths.glossary, BookGlossary)
    assert glossary.terms["青云宗"].is_canonical is True
    assert glossary.terms["青云宗"].source == "manual"


def test_real_book_glossary_lifecycle():
    from dich_truyen_agent.glossary import (
        initialize_glossary_file,
        merge_glossary_proposals,
        lock_glossary_term,
    )
    from dich_truyen_agent.storage import load_yaml_model
    import shutil

    real_book_root = Path("books/jian-lai-phase2-check")
    if not real_book_root.is_dir():
        pytest.skip("books/jian-lai-phase2-check not found on disk")
    paths = workspace_paths(Path("books"), "jian-lai-phase2-check")

    # 1. Verify inspect_workspace succeeds initially on real book
    inspect_result = inspect_workspace(real_book_root)
    assert inspect_result.status == OperationStatus.OK

    # Setup cleanup block
    created_files = []

    try:
        # Create glossary-snapshots dir explicitly
        paths.glossary_snapshots.mkdir(parents=True, exist_ok=True)

        # 2. Write initial glossary file
        terms_extracted = {
            "陈平安": {
                "translation": "Trần Bình An",
                "category": "character",
                "note": "Main character",
            },
            "落魄山": {"translation": "Lạc Phách Sơn", "category": "location"},
        }

        result_init = initialize_glossary_file(real_book_root, terms_extracted)
        assert result_init.status == OperationStatus.OK
        assert paths.glossary.is_file()
        created_files.append(paths.glossary)

        # 3. Simulate progressive merges
        proposals_ch1 = {
            "陈平安": GlossaryTerm(
                translation="Trần Bình An", category="character", source="ch1"
            ),
            "宁姚": GlossaryTerm(
                translation="Ninh Dao", category="character", source="ch1"
            ),
        }

        result_merge = merge_glossary_proposals(real_book_root, 1, proposals_ch1)
        assert result_merge.status == OperationStatus.OK
        assert (paths.glossary_snapshots / "chapter-0001.yaml").is_file()

        # Verify merged glossary
        glossary = load_yaml_model(paths.glossary, BookGlossary)
        assert "宁姚" in glossary.terms
        assert glossary.terms["宁姚"].translation == "Ninh Dao"

        # 4. Lock term
        result_lock = lock_glossary_term(real_book_root, "宁姚")
        assert result_lock.status == OperationStatus.OK

        glossary = load_yaml_model(paths.glossary, BookGlossary)
        assert glossary.terms["宁姚"].is_canonical is True

        # 5. Mismatching merge (trigger conflict)
        proposals_ch2 = {
            "宁姚": GlossaryTerm(
                translation="Ninh Dao New", category="character", source="ch2"
            )
        }
        result_conflict = merge_glossary_proposals(real_book_root, 2, proposals_ch2)
        assert result_conflict.status == OperationStatus.OK
        assert paths.glossary_conflicts.is_file()
        created_files.append(paths.glossary_conflicts)

        # Check canonical preserved
        glossary = load_yaml_model(paths.glossary, BookGlossary)
        assert glossary.terms["宁姚"].translation == "Ninh Dao"

        conflict_report = load_yaml_model(
            paths.glossary_conflicts, GlossaryConflictReport
        )
        assert len(conflict_report.conflicts) == 1
        assert conflict_report.conflicts[0].term == "宁姚"

    finally:
        # Strict Cleanup to preserve git state of books/jian-lai-phase2-check
        for file_path in created_files:
            if file_path.is_file():
                file_path.unlink()
        if paths.glossary_snapshots.is_dir():
            shutil.rmtree(paths.glossary_snapshots)


def test_case_insensitive_glossary_proposal_does_not_conflict(
    books_root: Path,
    metadata,
    catalog,
    style,
) -> None:
    from datetime import UTC, datetime

    import yaml

    from dich_truyen_agent.glossary import (
        find_proposal_conflicts,
        initialize_glossary_file,
    )
    from dich_truyen_agent.models import BookState, StageRecord, StageStatus
    from dich_truyen_agent.storage import (
        atomic_write_yaml,
        load_yaml_model,
        sha256_file,
    )
    from dich_truyen_agent.workspace import promote_chapter_translation

    initialize_workspace(books_root, metadata, catalog, style)
    paths = workspace_paths(books_root, metadata.book_slug)

    raw_file = paths.raw / "0001-opening.txt"
    raw_file.write_text("听幽祖师", encoding="utf-8")
    state = load_yaml_model(paths.state, BookState)
    state.chapters[0].raw = StageRecord(
        status=StageStatus.COMPLETED,
        canonical_path="raw/0001-opening.txt",
        sha256=sha256_file(raw_file),
        updated_at=datetime.now(UTC),
    )
    atomic_write_yaml(paths.state, state)

    initialize_glossary_file(
        paths.root,
        {"听幽祖师": {"translation": "Thính U Tổ sư", "category": "character"}},
    )

    proposals = {
        "听幽祖师": GlossaryTerm(
            translation="Thính U tổ sư",
            category="character",
            source="chapter_1_proposal",
        )
    }
    conflicts = find_proposal_conflicts(paths.root, 1, proposals)
    assert conflicts == []

    staged_txt = paths.staging / "chuong-0001-staged.txt"
    staged_yaml = paths.staging / "chuong-0001-proposals.yaml"
    staged_txt.write_text("# Chương 1\n\nThính U Tổ sư xuất hiện.", encoding="utf-8")
    staged_yaml.write_text(
        yaml.safe_dump(
            {"听幽祖师": {"translation": "Thính U tổ sư", "category": "character"}},
            allow_unicode=True,
        ),
        encoding="utf-8",
    )

    res = promote_chapter_translation(paths.root, 1)
    assert res.status is OperationStatus.OK

    glossary = load_yaml_model(paths.glossary, BookGlossary)
    assert glossary.terms["听幽祖师"].translation == "Thính U Tổ sư"


def test_glossary_pronoun_fields_validation_context_and_backfill(
    tmp_path: Path,
) -> None:
    from dich_truyen_agent.glossary import (
        build_chapter_glossary_context,
        initialize_glossary_file,
        merge_glossary_proposals,
        prepare_glossary_merge,
    )

    workspace = tmp_path / "books" / "pronoun-demo"
    paths = workspace_paths(workspace.parent, workspace.name)
    paths.staging.mkdir(parents=True, exist_ok=True)
    paths.glossary_snapshots.mkdir(parents=True, exist_ok=True)

    # Validation normalizes whitespace and safely truncates long text
    long_term = GlossaryTerm(
        translation="Lý Viêm Phong",
        category="character",
        source="ch1",
        narrator_pronoun="  ông   ta  " + ("x" * 100),
        dialogue_pronouns="   " + ("a " * 200),
    )
    assert long_term.narrator_pronoun is not None
    assert len(long_term.narrator_pronoun) == 80
    assert long_term.narrator_pronoun.startswith("ông ta ")
    assert long_term.dialogue_pronouns is not None
    assert len(long_term.dialogue_pronouns) == 240

    blank_term = GlossaryTerm(
        translation="Lý Thiên Mệnh",
        category="character",
        source="ch1",
        narrator_pronoun="   ",
        dialogue_pronouns="",
    )
    assert blank_term.narrator_pronoun is None
    assert blank_term.dialogue_pronouns is None

    # Initial glossary stores Lý Viêm Phong without pronouns
    initialize_glossary_file(
        workspace,
        {
            "李炎枫": {
                "translation": "Lý Viêm Phong",
                "category": "character",
                "note": "Thành chủ",
            }
        },
    )

    # Chapter 3 backfills pronouns without overwriting existing note
    backfill = {
        "李炎枫": GlossaryTerm(
            translation="Lý Viêm Phong",
            category="character",
            source="chapter_3_proposal",
            note="Ghi chú mới không được ghi đè",
            narrator_pronoun="ông ta",
            dialogue_pronouns="với Lý Thiên Mệnh: ta - con",
        )
    }
    prepared, _ = prepare_glossary_merge(workspace, 3, backfill)
    assert prepared.terms["李炎枫"].note == "Thành chủ"
    assert prepared.terms["李炎枫"].narrator_pronoun == "ông ta"
    assert prepared.terms["李炎枫"].dialogue_pronouns == "với Lý Thiên Mệnh: ta - con"

    merge_res = merge_glossary_proposals(workspace, 3, backfill)
    assert merge_res.status is OperationStatus.OK

    # Later chapter tries overwriting existing narrator_pronoun -> preserved!
    later = {
        "李炎枫": GlossaryTerm(
            translation="Lý Viêm Phong",
            category="character",
            source="chapter_11_proposal",
            narrator_pronoun="hắn ta",
            dialogue_pronouns="khác",
        )
    }
    merge_glossary_proposals(workspace, 11, later)

    ctx = build_chapter_glossary_context(workspace, 11, "李炎枫 bước ra.")
    assert ctx.terms["李炎枫"].narrator_pronoun == "ông ta"
    assert ctx.terms["李炎枫"].dialogue_pronouns == "với Lý Thiên Mệnh: ta - con"


def test_tiered_session_glossary_and_delta_evolution(tmp_path: Path) -> None:
    from dich_truyen_agent.glossary import (
        MAX_SESSION_GLOSSARY_TERMS,
        initialize_glossary_file,
        merge_glossary_proposals,
        write_delta_glossary_context,
        write_session_glossary_context,
    )
    from dich_truyen_agent.models import (
        GlossaryConflict,
        GlossaryConflictReport,
        GlossaryContext,
    )
    from dich_truyen_agent.storage import atomic_write_yaml, load_yaml_model

    assert MAX_SESSION_GLOSSARY_TERMS == 120

    workspace = tmp_path / "books" / "tiered-book"
    paths = workspace_paths(workspace.parent, workspace.name)
    paths.raw.mkdir(parents=True, exist_ok=True)
    paths.staging.mkdir(parents=True, exist_ok=True)
    paths.glossary_snapshots.mkdir(parents=True, exist_ok=True)

    # Seed opening chapter terms (2 in r1), canonical term (1), character term (1),
    # 1-off minor items beyond cap -> 133 terms total to verify max_terms=120 cap!
    init_terms: dict[str, dict] = {
        "主角甲": {"translation": "Chính Giáp", "category": "character"},
        "古剑": {"translation": "Cổ Kiếm", "category": "item"},
        "长老乙": {"translation": "Trưởng Lão Ất", "category": "character"},
    }
    for i in range(130):
        init_terms[f"灵草{i:03d}"] = {
            "translation": f"Linh Thảo {i:03d}",
            "category": "item",
        }
    initialize_glossary_file(workspace, init_terms)
    # Mark 古剑 canonical via raw load
    gl = load_yaml_model(paths.glossary, BookGlossary)
    gl.terms["古剑"].is_canonical = True
    atomic_write_yaml(paths.glossary, gl)

    r1 = paths.raw / "0001.txt"
    r2 = paths.raw / "0002.txt"
    r3 = paths.raw / "0003.txt"
    r1.write_text("主角甲 cầm 灵草000", encoding="utf-8")
    r2.write_text("古剑 và 长老乙", encoding="utf-8")
    minor_text = " ".join(f"灵草{i:03d}" for i in range(1, 130))
    r3.write_text(minor_text, encoding="utf-8")

    sess_path, baseline, char_len = write_session_glossary_context(
        workspace, 1, [r1, r2, r3], max_terms=120
    )
    assert sess_path.is_file()
    assert char_len > 0
    sess_ctx = load_yaml_model(sess_path, GlossaryContext)
    assert len(sess_ctx.terms) == 120
    # Opening chapter + canonical + character are guaranteed included
    assert "主角甲" in sess_ctx.terms
    assert "灵草000" in sess_ctx.terms
    assert "古剑" in sess_ctx.terms
    assert "长老乙" in sess_ctx.terms

    # Warm Ch.2 uses only already-loaded terms (古剑, 长老乙) -> delta MUST be None!
    delta_2_path, baseline = write_delta_glossary_context(workspace, 2, r2, baseline)
    assert delta_2_path is None

    # Suppose Ch.2 backfills 长老乙 narrator_pronoun and adds new term 新兽 -> Ch.3 sees delta!
    merge_glossary_proposals(
        workspace,
        2,
        {
            "长老乙": GlossaryTerm(
                translation="Trưởng Lão Ất",
                category="character",
                source="chapter_2_proposal",
                narrator_pronoun="ông ta",
            ),
            "新兽": GlossaryTerm(
                translation="Tân Thú",
                category="other",
                source="chapter_2_proposal",
            ),
        },
    )
    r3.write_text(minor_text + " 长老乙 新兽 古剑", encoding="utf-8")
    delta_3_path, baseline = write_delta_glossary_context(workspace, 3, r3, baseline)
    assert delta_3_path is not None
    delta_3_ctx = load_yaml_model(delta_3_path, GlossaryContext)
    # Includes newly added 新兽, updated 长老乙, plus deferred 1-off items that missed top-120
    assert "新兽" in delta_3_ctx.terms
    assert "长老乙" in delta_3_ctx.terms
    assert delta_3_ctx.terms["长老乙"].narrator_pronoun == "ông ta"
    assert "古剑" not in delta_3_ctx.terms

    # Subsequent turn with no new modifications to r3 -> delta MUST be None
    delta_3_repeat, baseline = write_delta_glossary_context(workspace, 4, r3, baseline)
    assert delta_3_repeat is None

    # Mutating is_canonical, category, or rejected_aliases triggers delta emit
    gl = load_yaml_model(paths.glossary, BookGlossary)
    gl.terms["古剑"].category = "weapon"
    gl.terms["新兽"].is_canonical = True
    atomic_write_yaml(paths.glossary, gl)
    atomic_write_yaml(
        paths.glossary_conflicts,
        GlossaryConflictReport(
            conflicts=[
                GlossaryConflict(
                    term="长老乙",
                    existing_translation="Trưởng Lão Ất",
                    existing_source="initial_generation",
                    proposed_translation="Trưởng Lão Hai",
                    proposed_source="chapter_3_proposal",
                    chapter_id=3,
                )
            ]
        ),
    )
    delta_5_path, baseline = write_delta_glossary_context(workspace, 5, r3, baseline)
    assert delta_5_path is not None
    delta_5_ctx = load_yaml_model(delta_5_path, GlossaryContext)
    assert set(delta_5_ctx.terms) == {"古剑", "新兽", "长老乙"}
    assert delta_5_ctx.terms["古剑"].category == "weapon"
    assert delta_5_ctx.terms["新兽"].is_canonical is True
    assert delta_5_ctx.terms["长老乙"].rejected_aliases == ["Trưởng Lão Hai"]


def test_session_glossary_keeps_all_opening_terms_even_above_cap_and_ranks_tiers(
    tmp_path: Path,
) -> None:
    from dich_truyen_agent.glossary import (
        initialize_glossary_file,
        write_session_glossary_context,
    )
    from dich_truyen_agent.models import GlossaryContext
    from dich_truyen_agent.storage import atomic_write_yaml, load_yaml_model

    workspace = tmp_path / "books" / "cap-override-book"
    paths = workspace_paths(workspace.parent, workspace.name)
    paths.raw.mkdir(parents=True, exist_ok=True)
    paths.staging.mkdir(parents=True, exist_ok=True)

    init_terms: dict[str, dict] = {}
    for i in range(6):
        init_terms[f"开章词{i}"] = {"translation": f"Khai {i}", "category": "other"}
    init_terms["圣物"] = {"translation": "Thánh Vật", "category": "item"}
    init_terms["配角丙"] = {"translation": "Phối Bính", "category": "character"}
    init_terms["高频词"] = {"translation": "Cao Tần", "category": "location"}
    init_terms["低频词"] = {"translation": "Đê Tần", "category": "location"}
    initialize_glossary_file(workspace, init_terms)

    gl = load_yaml_model(paths.glossary, BookGlossary)
    gl.terms["圣物"].is_canonical = True
    atomic_write_yaml(paths.glossary, gl)

    # Case 1: c_1 alone has 6 terms while max_terms=4 -> ALL 6 c_1 terms must still be included
    r1 = paths.raw / "0001.txt"
    r2 = paths.raw / "0002.txt"
    r3 = paths.raw / "0003.txt"
    r1.write_text(" ".join(f"开章词{i}" for i in range(6)), encoding="utf-8")
    r2.write_text("圣物 配角丙 高频词 低频词", encoding="utf-8")
    r3.write_text("高频词", encoding="utf-8")

    sess_path, _, _ = write_session_glossary_context(
        workspace, 1, [r1, r2, r3], max_terms=4
    )
    sess_ctx = load_yaml_model(sess_path, GlossaryContext)
    assert set(sess_ctx.terms) == {f"开章词{i}" for i in range(6)}

    # Case 2: c_1 has 1 term and max_terms=4 -> 3 remaining slots filled in tier order:
    # 圣物 (canonical) > 配角丙 (character) > 高频词 (freq=2) > 低频词 (freq=1, excluded)
    r1.write_text("开章词0", encoding="utf-8")
    sess_path_2, _, _ = write_session_glossary_context(
        workspace, 1, [r1, r2, r3], max_terms=4
    )
    sess_ctx_2 = load_yaml_model(sess_path_2, GlossaryContext)
    assert set(sess_ctx_2.terms) == {"开章词0", "圣物", "配角丙", "高频词"}


def test_session_glossary_compacts_yaml_and_caps_giant_opening_chapter(
    tmp_path: Path,
) -> None:
    from dich_truyen_agent.glossary import (
        MAX_OPENING_CHAPTER_GLOSSARY_TERMS,
        initialize_glossary_file,
        write_session_glossary_context,
    )
    from dich_truyen_agent.models import GlossaryContext
    from dich_truyen_agent.storage import atomic_write_yaml, load_yaml_model

    assert MAX_OPENING_CHAPTER_GLOSSARY_TERMS == 160
    workspace = tmp_path / "books" / "giant-ch-book"
    paths = workspace_paths(workspace.parent, workspace.name)
    paths.raw.mkdir(parents=True, exist_ok=True)
    paths.staging.mkdir(parents=True, exist_ok=True)

    init_terms: dict[str, dict] = {}
    # 5 canonical terms, 100 character terms, 115 non-character terms (including 5 high-freq)
    for i in range(5):
        init_terms[f"圣器{i}"] = {"translation": f"Thánh Khí {i}", "category": "item"}
    for i in range(100):
        init_terms[f"人物{i:03d}"] = {
            "translation": f"Nhân Vật {i:03d}",
            "category": "character",
            "narrator_pronoun": "hắn",
        }
    for i in range(5):
        init_terms[f"高频地{i}"] = {
            "translation": f"Cao Tần Địa {i}",
            "category": "location",
        }
    for i in range(110):
        init_terms[f"普通地{i:03d}"] = {
            "translation": f"Phổ Thông {i:03d}",
            "category": "location",
        }
    initialize_glossary_file(workspace, init_terms)

    gl = load_yaml_model(paths.glossary, BookGlossary)
    for i in range(5):
        gl.terms[f"圣器{i}"].is_canonical = True
    atomic_write_yaml(paths.glossary, gl)
    atomic_write_yaml(
        paths.glossary_conflicts,
        GlossaryConflictReport(
            conflicts=[
                GlossaryConflict(
                    term="普通地000",
                    existing_translation="Phổ Thông 000",
                    existing_source="initial_generation",
                    proposed_translation="Bí Cảnh 000",
                    proposed_source="chapter_1_proposal",
                    chapter_id=1,
                )
            ]
        ),
    )

    # All 220 terms match r1; high-freq location appears 5x vs 1x for others
    parts = list(init_terms.keys()) + [f"高频地{i}" for i in range(5)] * 4
    r1 = paths.raw / "0786.txt"
    r1.write_text(" ".join(parts), encoding="utf-8")

    sess_path, baseline, _ = write_session_glossary_context(
        workspace,
        786,
        [r1],
        max_terms=120,
        max_opening_terms=MAX_OPENING_CHAPTER_GLOSSARY_TERMS,
    )
    sess_ctx = load_yaml_model(sess_path, GlossaryContext)
    assert len(sess_ctx.terms) == 160
    assert len(baseline) == 160
    for i in range(5):
        assert f"圣器{i}" in sess_ctx.terms
        assert f"高频地{i}" in sess_ctx.terms
    for i in range(100):
        assert f"人物{i:03d}" in sess_ctx.terms
    assert "普通地000" in sess_ctx.terms  # has rejected_alias

    raw_yaml = sess_path.read_text(encoding="utf-8")
    assert len(raw_yaml.splitlines()) < 800
    assert "note: null" not in raw_yaml
    assert "rejected_aliases: []" not in raw_yaml
    assert "is_canonical: false" not in raw_yaml
    assert "dialogue_pronouns: null" not in raw_yaml
    assert "source:" not in raw_yaml

    # Uncapped mode (max_opening_terms=0) preserves 100% of all 220 opening matches
    uncapped_path, uncapped_baseline, _ = write_session_glossary_context(
        workspace, 787, [r1], max_terms=120, max_opening_terms=0
    )
    uncapped_ctx = load_yaml_model(uncapped_path, GlossaryContext)
    assert len(uncapped_ctx.terms) == 220
    assert len(uncapped_baseline) == 220


def test_write_session_glossary_context_keeps_all_active_chapter_terms(
    tmp_path: Path,
) -> None:
    from dich_truyen_agent.glossary import (
        initialize_glossary_file,
        write_session_glossary_context,
    )
    from dich_truyen_agent.models import GlossaryContext
    from dich_truyen_agent.storage import load_yaml_model

    workspace = tmp_path / "books" / "uncapped-default-book"
    paths = workspace_paths(workspace.parent, workspace.name)
    paths.raw.mkdir(parents=True, exist_ok=True)
    paths.staging.mkdir(parents=True, exist_ok=True)

    init_terms: dict[str, dict] = {}
    for i in range(220):
        init_terms[f"现章词{i:03d}"] = {
            "translation": f"Hiện Chương {i:03d}",
            "category": "location",
        }
    for i in range(20):
        init_terms[f"后章词{i:03d}"] = {
            "translation": f"Hậu Chương {i:03d}",
            "category": "character",
        }
    initialize_glossary_file(workspace, init_terms)

    raw1 = paths.raw / "0001.txt"
    raw2 = paths.raw / "0002.txt"
    raw1.write_text(" ".join(f"现章词{i:03d}" for i in range(220)), encoding="utf-8")
    raw2.write_text(" ".join(f"后章词{i:03d}" for i in range(20)), encoding="utf-8")

    sess_path, baseline, _ = write_session_glossary_context(workspace, 1, [raw1, raw2])
    sess_ctx = load_yaml_model(sess_path, GlossaryContext)

    assert len(sess_ctx.terms) == 220
    assert len(baseline) == 220
    for i in range(220):
        assert f"现章词{i:03d}" in sess_ctx.terms
    for i in range(20):
        assert f"后章词{i:03d}" not in sess_ctx.terms


def test_validate_staged_glossary_side_effect_free_and_collects_all_lines(
    tmp_path: Path,
) -> None:
    from dich_truyen_agent.glossary import (
        initialize_glossary_file,
        validate_staged_glossary_consistency,
    )

    workspace = tmp_path / "books" / "side-effect-free-book"
    paths = workspace_paths(workspace.parent, workspace.name)
    paths.raw.mkdir(parents=True, exist_ok=True)
    paths.staging.mkdir(parents=True, exist_ok=True)
    paths.reports.mkdir(parents=True, exist_ok=True)

    initialize_glossary_file(
        workspace,
        {
            "修炼": {"translation": "tu luyện", "category": "cultivation"},
            "青云宗": {"translation": "Thanh Vân Tông", "category": "location"},
            "仙人": {"translation": "Tiên Nhân", "category": "character"},
        },
    )

    raw_path = paths.raw / "0001.txt"
    raw_path.write_text("修炼 青云宗 仙人", encoding="utf-8")

    staged_text = "\n".join(
        [
            "# Chương 1",
            "Hắn bắt đầu tu hành ngay.",
            "Tiên Ông bước tới.",
            "Rồi đi về Thanh Vân Phái.",
            "Lại gặp Tiên Ông lần nữa.",
        ]
    )
    proposals = {
        "修炼": GlossaryTerm(
            translation="tu hành",
            category="cultivation",
            source="chapter_1_proposal",
        ),
        "青云宗": GlossaryTerm(
            translation="Thanh Vân Phái",
            category="location",
            source="chapter_1_proposal",
        ),
    }

    assert not paths.glossary_conflicts.exists()
    res = validate_staged_glossary_consistency(
        workspace,
        1,
        proposals,
        staged_text,
        raw_path,
        rejected_aliases={"仙人": ["Tiên Ông"]},
    )

    assert res.status is OperationStatus.BLOCKED
    assert not paths.glossary_conflicts.exists()
    assert res.data["error_kind"] == "glossary_and_alias"
    assert len(res.data["proposal_conflicts"]) == 2
    by_term = {entry["term"]: entry for entry in res.data["proposal_conflicts"]}
    assert by_term["修炼"]["lines"] == [2]
    assert by_term["青云宗"]["lines"] == [4]
    assert len(res.data["rejected_alias_usages"]) == 1
    assert res.data["rejected_alias_usages"][0]["term"] == "仙人"
    assert res.data["rejected_alias_usages"][0]["rejected_alias"] == "Tiên Ông"
    assert res.data["rejected_alias_usages"][0]["lines"] == [3, 5]


def test_reconcile_staged_proposals_yaml_preserves_backfills_and_drops_conflicts(
    tmp_path: Path,
) -> None:
    import yaml

    from dich_truyen_agent.glossary import (
        initialize_glossary_file,
        reconcile_staged_proposals_yaml,
    )

    workspace = tmp_path / "books" / "reconcile-book"
    paths = workspace_paths(workspace.parent, workspace.name)
    paths.staging.mkdir(parents=True, exist_ok=True)

    initialize_glossary_file(
        workspace,
        {
            "林枫": {
                "translation": "Lâm Phong",
                "category": "character",
            },
            "青云宗": {
                "translation": "Thanh Vân Tông",
                "category": "location",
                "note": "Tông môn lớn",
            },
        },
    )

    staged_yaml = paths.staging / "chuong-0001-proposals.yaml"
    staged_yaml.write_text(
        yaml.safe_dump(
            {
                "林枫": {
                    "translation": "Lâm Phong Khác",
                    "category": "character",
                    "narrator_pronoun": "hắn",
                },
                "青云宗": {
                    "translation": "Thanh Vân Phái",
                    "category": "location",
                },
                "苏颜": {
                    "translation": "Tô Nhan",
                    "category": "character",
                },
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    assert reconcile_staged_proposals_yaml(staged_yaml, workspace) is True
    assert staged_yaml.is_file()
    cleaned = yaml.safe_load(staged_yaml.read_text(encoding="utf-8"))
    assert set(cleaned) == {"林枫", "苏颜"}
    assert cleaned["林枫"]["translation"] == "Lâm Phong"
    assert cleaned["林枫"]["narrator_pronoun"] == "hắn"
    assert cleaned["苏颜"]["translation"] == "Tô Nhan"

    only_conflicts_yaml = paths.staging / "chuong-0002-proposals.yaml"
    only_conflicts_yaml.write_text(
        yaml.safe_dump(
            {
                "青云宗": {
                    "translation": "Thanh Vân Tông",
                    "category": "location",
                },
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    assert reconcile_staged_proposals_yaml(only_conflicts_yaml, workspace) is True
    assert not only_conflicts_yaml.exists()


def test_glossary_stat_cache_hits_and_invalidates_without_mutating_cached_model(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import dich_truyen_agent.glossary as glossary_mod
    from dich_truyen_agent.storage import atomic_write_yaml

    workspace = tmp_path / "books" / "stat-cache-book"
    paths = workspace_paths(workspace.parent, workspace.name)
    paths.staging.mkdir(parents=True, exist_ok=True)
    paths.glossary_snapshots.mkdir(parents=True, exist_ok=True)

    glossary_mod.initialize_glossary_file(
        workspace,
        {"林枫": {"translation": "Lâm Phong", "category": "character"}},
    )
    glossary_mod.clear_glossary_caches()

    parse_calls = 0
    original_load = glossary_mod.load_yaml_model

    def spied_load(path: Path, model_type):
        nonlocal parse_calls
        parse_calls += 1
        return original_load(path, model_type)

    monkeypatch.setattr(glossary_mod, "load_yaml_model", spied_load)

    first = glossary_mod._load_glossary(paths)
    second = glossary_mod._load_glossary(paths)
    assert parse_calls == 1
    assert first is second
    assert set(second.terms) == {"林枫"}

    prepared, _ = glossary_mod.prepare_glossary_merge(
        workspace,
        1,
        {
            "苏颜": GlossaryTerm(
                translation="Tô Nhan",
                category="character",
                source="chapter_1_proposal",
            )
        },
    )
    assert "苏颜" in prepared.terms
    assert parse_calls == 1
    assert "苏颜" not in glossary_mod._load_glossary(paths).terms

    updated = original_load(paths.glossary, BookGlossary)
    updated.terms["青云宗"] = GlossaryTerm(
        translation="Thanh Vân Tông",
        category="location",
        source="manual",
    )
    atomic_write_yaml(paths.glossary, updated)

    reloaded = glossary_mod._load_glossary(paths)
    assert "青云宗" in reloaded.terms
    assert parse_calls == 2

    glossary_mod.clear_glossary_caches()
    glossary_mod._load_glossary(paths)
    assert parse_calls == 3


def test_find_rejected_alias_usages_uses_unicode_word_boundaries() -> None:
    from dich_truyen_agent.glossary import find_rejected_alias_usages
    from dich_truyen_agent.models import GlossaryContext, GlossaryContextTerm

    ctx = GlossaryContext(
        chapter_id=10,
        terms={
            "安": GlossaryContextTerm(
                translation="An",
                category="character",
                rejected_aliases=["an"],
            ),
            "李希圣": GlossaryContextTerm(
                translation="Lý Hi Thánh",
                category="character",
                rejected_aliases=["Lý Hý Thánh"],
            ),
        },
    )
    # "an" inside "bình an" matches as a whole word; inside "can" or "lanh" must NOT
    assert find_rejected_alias_usages(ctx, "Người can đảm lanh lợi.") == []
    hits = find_rejected_alias_usages(ctx, "Ông ta nhìn an và Lý Hý Thánh.")
    assert [h["rejected_alias"] for h in hits] == ["an", "Lý Hý Thánh"]
