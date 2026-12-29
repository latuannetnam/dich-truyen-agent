from pathlib import Path

import pytest

from dich_truyen_agent.crawl_reports import approval_blockers, build_crawl_report
from dich_truyen_agent.crawler import CrawlProfile
from dich_truyen_agent.models import (
    BookMetadata,
    BookState,
    ChapterCatalog,
    ChapterCatalogEntry,
    ChapterState,
    CrawlChapterProfile,
    CrawlEncodingProfile,
    CrawlIndexProfile,
    CrawlSettings,
    CrawlValidationProfile,
    StageRecord,
    StageStatus,
)
from dich_truyen_agent.paths import workspace_paths
from dich_truyen_agent.storage import atomic_write_yaml
from dich_truyen_agent.workspace import initialize_workspace


@pytest.fixture
def workspace_with_raw(books_root: Path, style) -> Path:
    metadata = BookMetadata(
        book_slug="report-book",
        source_url="https://www.piaotia.com/html/8/8717/index.html",
        title="Report Book",
    )
    catalog = ChapterCatalog(
        chapters=[
            ChapterCatalogEntry(
                chapter_id=1,
                slug="c1",
                source_url="https://www.piaotia.com/c1.html",
                original_title="第一章 Title 1",
                raw_filename="0001-c1.txt",
                translation_filename="0001-c1.txt",
            )
        ]
    )
    initialize_workspace(books_root, metadata, catalog, style)
    paths = workspace_paths(books_root, metadata.book_slug)

    # Write a dummy raw file for chapter 1
    raw_file = paths.root / "raw" / "0001-c1.txt"
    raw_file.write_text(
        "Title 1\n\nContent of chapter 1. This contains more than one hundred characters of dummy text. "
        "Just trying to fill space to satisfy the minimum character validation threshold constraint in the profile. "
        "Adding even more characters to make sure it's long enough! Extra character check passed.",
        encoding="utf-8",
    )

    # Mark state as complete
    state = BookState(
        chapters=[
            ChapterState(
                chapter_id=1,
                raw=StageRecord(
                    status=StageStatus.COMPLETED,
                    canonical_path="raw/0001-c1.txt",
                    sha256="dummyhash",
                ),
            )
        ]
    )
    atomic_write_yaml(paths.state, state)

    return paths.root


def test_build_crawl_report_success(workspace_with_raw: Path) -> None:
    profile = CrawlProfile(
        domain="www.piaotia.com",
        index=CrawlIndexProfile(chapter_link_selector=".chapters a"),
        chapter=CrawlChapterProfile(title_selector="h1", content_selector="#content"),
        encoding=CrawlEncodingProfile(index="gbk", chapter="gbk"),
        validation=CrawlValidationProfile(min_chapter_characters=50),
    )
    settings = CrawlSettings(max_chapters=0)

    report = build_crawl_report(workspace_with_raw, profile, settings)

    assert report.discovered_count == 1
    assert report.completed_count == 1
    assert report.failed_count == 0
    assert not approval_blockers(report)
    assert "1" in report.chapter_lengths
    assert report.chapter_lengths["1"] > 200

    # Check excerpt extraction
    assert "1" in report.excerpts
    assert "Title 1" in report.excerpts["1"]["beginning"]


def test_build_crawl_report_with_residue(workspace_with_raw: Path) -> None:
    # Inject script residue in the file
    paths = workspace_paths(workspace_with_raw.parent, workspace_with_raw.name)
    raw_file = paths.root / "raw" / "0001-c1.txt"
    raw_file.write_text(
        "Title 1\n\nSome text with <script>console.log('garbage')</script> and cloudflare blockers.",
        encoding="utf-8",
    )

    profile = CrawlProfile(
        domain="www.piaotia.com",
        index=CrawlIndexProfile(chapter_link_selector=".chapters a"),
        chapter=CrawlChapterProfile(title_selector="h1", content_selector="#content"),
        encoding=CrawlEncodingProfile(index="gbk", chapter="gbk"),
        validation=CrawlValidationProfile(min_chapter_characters=10),
    )
    settings = CrawlSettings(max_chapters=0)

    report = build_crawl_report(workspace_with_raw, profile, settings)
    assert "1" in report.suspicious_residue_findings
    assert "html_tags" in report.suspicious_residue_findings["1"]
    assert "script_residue" in report.suspicious_residue_findings["1"]
    assert "cloudflare_markers" in report.suspicious_residue_findings["1"]
    assert len(report.warnings) > 0


def test_build_crawl_report_empty_catalog(books_root: Path, style) -> None:
    metadata = BookMetadata(
        book_slug="empty-book",
        source_url="https://www.piaotia.com/html/8/8717/index.html",
        title="Empty Book",
    )
    catalog = ChapterCatalog(chapters=[])
    initialize_workspace(books_root, metadata, catalog, style)
    paths = workspace_paths(books_root, metadata.book_slug)
    profile = CrawlProfile(
        domain="www.piaotia.com",
        index=CrawlIndexProfile(chapter_link_selector=".chapters a"),
        chapter=CrawlChapterProfile(title_selector="h1", content_selector="#content"),
        encoding=CrawlEncodingProfile(index="gbk", chapter="gbk"),
        validation=CrawlValidationProfile(min_chapter_characters=50),
    )
    report = build_crawl_report(paths.root, profile, CrawlSettings(max_chapters=0))
    assert report.discovered_count == 0
    assert len(report.blockers) > 0
    assert any("no discovered chapters" in b for b in report.blockers)


def test_build_crawl_report_routes_ordinal_quirks_and_valid_short_chapters_to_catalog_notes(
    tmp_path: Path, style
) -> None:
    from dich_truyen_agent.models import (
        BookMetadata,
        DiscoveredChapter,
        SourceScopeRecord,
    )
    from dich_truyen_agent.scope import compute_source_digest, save_source_scope

    books_root = tmp_path / "books"
    slug = "short-clean-book"
    entries = [
        DiscoveredChapter(
            position=1,
            source_id="c1",
            source_url="https://www.piaotia.com/book/c1.html",
            original_title="第1章 Khởi",
            parsed_ordinal=1,
        ),
        DiscoveredChapter(
            position=2,
            source_id="c2",
            source_url="https://www.piaotia.com/book/c2.html",
            original_title="番外 Lời tác giả",
            parsed_ordinal=None,
        ),
        DiscoveredChapter(
            position=3,
            source_id="c3",
            source_url="https://www.piaotia.com/book/c3.html",
            original_title="第200章 Dupe",
            parsed_ordinal=200,
        ),
    ]
    catalog = ChapterCatalog(
        chapters=[
            ChapterCatalogEntry(
                chapter_id=1,
                slug="c1",
                source_url="https://www.piaotia.com/book/c1.html",
                original_title="第1章 Khởi",
                raw_filename="0001-c1.txt",
                translation_filename="0001-c1.txt",
            ),
            ChapterCatalogEntry(
                chapter_id=2,
                slug="c2",
                source_url="https://www.piaotia.com/book/c2.html",
                original_title="番外 Lời tác giả",
                raw_filename="0002-c2.txt",
                translation_filename="0002-c2.txt",
            ),
        ]
    )
    meta = BookMetadata(
        book_slug=slug,
        source_url="https://www.piaotia.com/book/index.html",
        title="Demo",
        scope_managed=True,
    )
    initialize_workspace(books_root, meta, catalog, style)
    paths = workspace_paths(books_root, slug)
    scope_rec = SourceScopeRecord(
        source_url="https://www.piaotia.com/book/index.html",
        mode="prefix",
        requested_limit=2,
        source_count=3,
        source_digest=compute_source_digest(entries),
        selected_count=2,
        selected_chapter_ids=[1, 2],
        selected_urls=[entries[0].source_url, entries[1].source_url],
        entries=entries,
    )
    save_source_scope(paths.source_scope, scope_rec)

    (paths.raw / "0001-c1.txt").write_text("Nội dung đủ dài " * 30, encoding="utf-8")
    # 162 chars >= profile min_chapter_characters=50 and clean -> catalog_notes, NOT warnings
    (paths.raw / "0002-c2.txt").write_text(
        "Lời tác giả xin nghỉ phép. " * 6, encoding="utf-8"
    )
    bstate = BookState(
        chapters=[
            ChapterState(
                chapter_id=1,
                raw=StageRecord(
                    status=StageStatus.COMPLETED,
                    canonical_path="raw/0001-c1.txt",
                    sha256="x",
                ),
            ),
            ChapterState(
                chapter_id=2,
                raw=StageRecord(
                    status=StageStatus.COMPLETED,
                    canonical_path="raw/0002-c2.txt",
                    sha256="y",
                ),
            ),
        ]
    )
    atomic_write_yaml(paths.state, bstate)

    profile = CrawlProfile(
        domain="www.piaotia.com",
        index=CrawlIndexProfile(chapter_link_selector=".chapters a"),
        chapter=CrawlChapterProfile(title_selector="h1", content_selector="#content"),
        encoding=CrawlEncodingProfile(index="gbk", chapter="gbk"),
        validation=CrawlValidationProfile(min_chapter_characters=50),
    )
    report = build_crawl_report(paths.root, profile, CrawlSettings(max_chapters=0))
    assert report.warnings == []
    assert any("unparsed" in n or "parsed ordinals" in n for n in report.catalog_notes)
    assert any("short author note" in n for n in report.catalog_notes)


def test_build_crawl_report_keeps_real_short_residue_and_non_dup_gap_warnings_or_blockers(
    books_root: Path, style
) -> None:
    meta = BookMetadata(
        book_slug="ordinal-and-real-issues",
        source_url="https://www.piaotia.com/book/index.html",
        title="Issues Demo",
    )
    # Duplicate ordinal 2 + gap (4) + out-of-order (3 before 1) + unparsed ordinal
    catalog = ChapterCatalog(
        chapters=[
            ChapterCatalogEntry(
                chapter_id=1,
                slug="c1",
                source_url="https://www.piaotia.com/book/c1.html",
                original_title="第2章 A",
                raw_filename="0001-c1.txt",
                translation_filename="0001-c1.txt",
            ),
            ChapterCatalogEntry(
                chapter_id=2,
                slug="c2",
                source_url="https://www.piaotia.com/book/c2.html",
                original_title="第2章 B",
                raw_filename="0002-c2.txt",
                translation_filename="0002-c2.txt",
            ),
            ChapterCatalogEntry(
                chapter_id=3,
                slug="c3",
                source_url="https://www.piaotia.com/book/c3.html",
                original_title="第1章 C",
                raw_filename="0003-c3.txt",
                translation_filename="0003-c3.txt",
            ),
            ChapterCatalogEntry(
                chapter_id=4,
                slug="c4",
                source_url="https://www.piaotia.com/book/c4.html",
                original_title="第5章 D",
                raw_filename="0004-c4.txt",
                translation_filename="0004-c4.txt",
            ),
            ChapterCatalogEntry(
                chapter_id=5,
                slug="c5",
                source_url="https://www.piaotia.com/book/c5.html",
                original_title="番外 E",
                raw_filename="0005-c5.txt",
                translation_filename="0005-c5.txt",
            ),
        ]
    )
    initialize_workspace(books_root, meta, catalog, style)
    paths = workspace_paths(books_root, meta.book_slug)

    # Ch.1: below min_chapter_characters (50) -> MUST stay in warnings
    (paths.raw / "0001-c1.txt").write_text("Too short.", encoding="utf-8")
    # Ch.2: >= 50 and < 300, BUT has HTML residue -> MUST stay in warnings
    (paths.raw / "0002-c2.txt").write_text(
        "<div>Short chapter with residue</div> " * 3, encoding="utf-8"
    )
    # Ch.3-5: clean, >= 50 (< 300 for Ch.3, >= 300 for Ch.4-5)
    (paths.raw / "0003-c3.txt").write_text(
        "Lời tác giả ngắn sạch. " * 4, encoding="utf-8"
    )
    (paths.raw / "0004-c4.txt").write_text("Nội dung đủ dài. " * 30, encoding="utf-8")
    (paths.raw / "0005-c5.txt").write_text("Nội dung đủ dài. " * 30, encoding="utf-8")

    bstate = BookState(
        chapters=[
            ChapterState(
                chapter_id=i,
                raw=StageRecord(
                    status=StageStatus.COMPLETED,
                    canonical_path=f"raw/000{i}-c{i}.txt",
                    sha256=f"h{i}",
                ),
            )
            for i in range(1, 6)
        ]
    )
    atomic_write_yaml(paths.state, bstate)

    profile = CrawlProfile(
        domain="www.piaotia.com",
        index=CrawlIndexProfile(chapter_link_selector=".chapters a"),
        chapter=CrawlChapterProfile(title_selector="h1", content_selector="#content"),
        encoding=CrawlEncodingProfile(index="gbk", chapter="gbk"),
        validation=CrawlValidationProfile(min_chapter_characters=50),
    )
    report = build_crawl_report(paths.root, profile, CrawlSettings(max_chapters=0))

    assert report.blockers == []
    assert any("duplicate chapter ordinal" in n for n in report.catalog_notes)
    assert any("clear numeric chapter gaps" in n for n in report.catalog_notes)
    assert any("not strictly increasing" in n for n in report.catalog_notes)
    assert any("parsed ordinals" in n for n in report.catalog_notes)
    assert any("Chapter 3 short author note" in n for n in report.catalog_notes)

    # Real warnings stay in warnings, NOT catalog_notes
    assert any("Chapter 1 raw body is unusually short" in w for w in report.warnings)
    assert any("Chapter 2 contains potential residue" in w for w in report.warnings)
    assert any("Chapter 2 raw body is unusually short" in w for w in report.warnings)
    assert not any("Chapter 3" in w for w in report.warnings)
    assert not any("ordinal" in w for w in report.warnings)


def test_build_crawl_report_blocks_garbled_encoding(workspace_with_raw: Path) -> None:
    paths = workspace_paths(workspace_with_raw.parent, workspace_with_raw.name)
    raw_file = paths.root / "raw" / "0001-c1.txt"
    raw_file.write_text(("文字" * 200) + ("\ufffd" * 25), encoding="utf-8")

    profile = CrawlProfile(
        domain="www.piaotia.com",
        index=CrawlIndexProfile(chapter_link_selector=".chapters a"),
        chapter=CrawlChapterProfile(title_selector="h1", content_selector="#content"),
        encoding=CrawlEncodingProfile(index="gbk", chapter="gbk"),
        validation=CrawlValidationProfile(min_chapter_characters=50),
    )
    report = build_crawl_report(
        workspace_with_raw, profile, CrawlSettings(max_chapters=0)
    )

    assert any("garbled encoding" in b for b in approval_blockers(report))


def test_build_crawl_report_allows_minor_replacement_chars(
    workspace_with_raw: Path,
) -> None:
    paths = workspace_paths(workspace_with_raw.parent, workspace_with_raw.name)
    raw_file = paths.root / "raw" / "0001-c1.txt"
    raw_file.write_text(("文字" * 200) + ("\ufffd" * 2), encoding="utf-8")

    profile = CrawlProfile(
        domain="www.piaotia.com",
        index=CrawlIndexProfile(chapter_link_selector=".chapters a"),
        chapter=CrawlChapterProfile(title_selector="h1", content_selector="#content"),
        encoding=CrawlEncodingProfile(index="gbk", chapter="gbk"),
        validation=CrawlValidationProfile(min_chapter_characters=50),
    )
    report = build_crawl_report(
        workspace_with_raw, profile, CrawlSettings(max_chapters=0)
    )

    assert not approval_blockers(report)


def test_build_crawl_report_ignores_cjk_angle_bracket_titles(
    workspace_with_raw: Path,
) -> None:
    paths = workspace_paths(workspace_with_raw.parent, workspace_with_raw.name)
    raw_file = paths.root / "raw" / "0001-c1.txt"
    raw_file.write_text(
        "第十四章 有所悟\n\n他忽然想起前世读过的一本书《天地狂徒》，又写下<天地狂徒>四字。"
        + ("文字" * 200),
        encoding="utf-8",
    )
    profile = CrawlProfile(
        domain="www.piaotia.com",
        index=CrawlIndexProfile(chapter_link_selector=".chapters a"),
        chapter=CrawlChapterProfile(title_selector="h1", content_selector="#content"),
        encoding=CrawlEncodingProfile(index="gbk", chapter="gbk"),
        validation=CrawlValidationProfile(min_chapter_characters=50),
    )
    report = build_crawl_report(
        workspace_with_raw, profile, CrawlSettings(max_chapters=0)
    )
    assert "1" not in report.suspicious_residue_findings
    assert not any("html_tags" in w for w in report.warnings)

    # Real HTML tags must still trigger html_tags
    raw_file.write_text(
        '第十四章\n\n<div class="ad">garbage</div>' + ("文字" * 200),
        encoding="utf-8",
    )
    report_html = build_crawl_report(
        workspace_with_raw, profile, CrawlSettings(max_chapters=0)
    )
    assert "html_tags" in report_html.suspicious_residue_findings.get("1", [])
