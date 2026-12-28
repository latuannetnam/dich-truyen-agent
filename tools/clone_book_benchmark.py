from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import shutil
import sys
import yaml

_SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from dich_truyen_agent.checkpoints import approve_full_crawl  # noqa: E402
from dich_truyen_agent.crawl_profiles import load_active_crawl_profile  # noqa: E402
from dich_truyen_agent.crawl_reports import build_crawl_report  # noqa: E402
from dich_truyen_agent.models import (  # noqa: E402
    CrawlChapterProfile,
    CrawlIndexProfile,
    CrawlProfile,
    CrawlSettings,
    OperationStatus,
)
from dich_truyen_agent.paths import find_project_root  # noqa: E402
from dich_truyen_agent.storage import atomic_write_yaml, sha256_file  # noqa: E402

_PROPOSAL_SOURCE_RE = re.compile(r"^chapter_(\d+)_proposal$")
_BOOKS_ROOT = Path(__file__).resolve().parents[1] / "books"


def _reject_redirected_path(path: Path) -> Path:
    raw = Path(path).absolute()
    if raw.is_symlink() or (hasattr(raw, "is_junction") and raw.is_junction()):
        raise ValueError(f"Refusing symlink/junction target path: {raw}")
    for candidate in (raw, *raw.parents):
        if candidate.exists() or candidate.is_symlink():
            if candidate.is_symlink() or (
                hasattr(candidate, "is_junction") and candidate.is_junction()
            ):
                raise ValueError(f"Refusing redirected ancestor: {candidate}")
    resolved = raw.resolve()
    if os.path.normcase(str(resolved)) != os.path.normcase(str(raw)):
        raise ValueError(f"Refusing redirected path: {raw}")
    return resolved


def _paths_overlap(a: Path, b: Path) -> bool:
    a_res, b_res = a.resolve(), b.resolve()
    return a_res == b_res or a_res.is_relative_to(b_res) or b_res.is_relative_to(a_res)


def _pending_translation_record() -> dict[str, object]:
    return {
        "status": "pending",
        "canonical_path": None,
        "sha256": None,
        "updated_at": None,
        "error": None,
    }


def _filter_glossary_for_start_chapter(
    glossary_data: dict,
    start_chapter: int,
) -> dict:
    terms = glossary_data.get("terms")
    if start_chapter <= 1 or not isinstance(terms, dict):
        return glossary_data

    filtered_terms: dict = {}
    for term_key, term_val in terms.items():
        if isinstance(term_val, dict):
            source_val = str(term_val.get("source") or "")
            match = _PROPOSAL_SOURCE_RE.fullmatch(source_val.strip())
            if match and int(match.group(1)) >= start_chapter:
                continue
        filtered_terms[term_key] = term_val

    return {
        "schema_version": glossary_data.get("schema_version", 1),
        "terms": filtered_terms,
    }


def _resolve_crawl_profile(target_dir: Path, source_url: str) -> CrawlProfile:
    if source_url:
        try:
            project_root = find_project_root(target_dir)
            return load_active_crawl_profile(
                project_root, target_dir, source_url
            ).profile
        except Exception:
            pass
    return CrawlProfile(
        domain="example.com",
        index=CrawlIndexProfile(chapter_link_selector="a"),
        chapter=CrawlChapterProfile(title_selector="h1", content_selector="#content"),
    )


def clone_book_for_benchmark(
    source_dir: Path,
    target_dir: Path,
    new_slug: str,
    reset_glossary: bool = True,
    *,
    start_chapter: int = 1,
    end_chapter: int | None = None,
    glossary_snapshot: Path | None = None,
    require_new: bool = False,
) -> None:
    """Clone an existing novel workspace into a new target workspace for benchmarking."""
    if start_chapter < 1:
        raise ValueError(f"start_chapter must be >= 1, got {start_chapter}")
    if end_chapter is not None and end_chapter < start_chapter:
        raise ValueError(
            f"end_chapter ({end_chapter}) must be >= start_chapter ({start_chapter})"
        )

    source_dir = Path(source_dir).resolve()
    target_dir = _reject_redirected_path(Path(target_dir))
    books_root = _BOOKS_ROOT.resolve()
    if _paths_overlap(target_dir, source_dir):
        raise ValueError("target_dir must not overlap source_dir")
    if _paths_overlap(target_dir, books_root):
        raise ValueError("target_dir must not overlap protected books directory")
    is_sliced = start_chapter > 1 or end_chapter is not None

    if require_new:
        target_dir.mkdir(parents=True, exist_ok=False)
    else:
        if target_dir.exists():
            shutil.rmtree(target_dir)
        target_dir.mkdir(parents=True, exist_ok=True)

    # Load chapters.yaml if present to support slicing
    src_chapters_path = source_dir / "chapters.yaml"
    chapters_data: dict | None = None
    if src_chapters_path.exists():
        with open(src_chapters_path, encoding="utf-8") as f:
            chapters_data = yaml.safe_load(f) or {}

    # 1. Copy raw chapters & write sliced chapters.yaml if applicable
    if not is_sliced:
        if (source_dir / "raw").exists():
            shutil.copytree(source_dir / "raw", target_dir / "raw")
        if src_chapters_path.exists():
            shutil.copy2(src_chapters_path, target_dir / "chapters.yaml")
    else:
        (target_dir / "raw").mkdir(parents=True, exist_ok=True)
        if chapters_data is not None:
            all_chapters = chapters_data.get("chapters", [])
            sliced_chapters = [
                ch
                for ch in all_chapters
                if 1 <= int(ch["chapter_id"])
                and (end_chapter is None or int(ch["chapter_id"]) <= end_chapter)
            ]
            chapters_data["chapters"] = sliced_chapters
            with open(target_dir / "chapters.yaml", "w", encoding="utf-8") as f:
                yaml.safe_dump(chapters_data, f, allow_unicode=True, sort_keys=False)

            for ch in sliced_chapters:
                raw_fname = ch.get("raw_filename")
                if raw_fname:
                    src_raw = source_dir / "raw" / raw_fname
                    if src_raw.is_file():
                        shutil.copy2(src_raw, target_dir / "raw" / raw_fname)

    # 2. Prepare translations directory
    (target_dir / "translations").mkdir(parents=True, exist_ok=True)

    # 3. Copy metadata and config files
    for fname in ["style.yaml", "crawl-profile.yaml"]:
        src_file = source_dir / fname
        if src_file.exists():
            shutil.copy2(src_file, target_dir / fname)

    # 4. Copy reports (or skip stale scope/crawl reports when sliced)
    if (source_dir / "reports").exists():
        target_reports = target_dir / "reports"
        target_reports.mkdir(parents=True, exist_ok=True)
        report_names = (
            ["catalog_intro.txt"]
            if is_sliced
            else ["crawl.yaml", "source-scope.yaml", "catalog_intro.txt"]
        )
        for rname in report_names:
            src_rep = source_dir / "reports" / rname
            if src_rep.exists():
                shutil.copy2(src_rep, target_reports / rname)

    # 4b. Copy crawl-approved checkpoint when unsliced (sliced rebuilds fresh approval)
    if not is_sliced:
        src_crawl_approved = source_dir / "checkpoints" / "crawl-approved.yaml"
        if src_crawl_approved.exists():
            (target_dir / "checkpoints").mkdir(parents=True, exist_ok=True)
            shutil.copy2(
                src_crawl_approved, target_dir / "checkpoints" / "crawl-approved.yaml"
            )

    # 5. Process book.yaml
    source_url = ""
    src_book_path = source_dir / "book.yaml"
    if src_book_path.exists():
        with open(src_book_path, encoding="utf-8") as f:
            book_data = yaml.safe_load(f) or {}
        book_data["book_slug"] = new_slug
        if is_sliced:
            book_data["scope_managed"] = False
        source_url = str(book_data.get("source_url") or "")
        with open(target_dir / "book.yaml", "w", encoding="utf-8") as f:
            yaml.safe_dump(book_data, f, allow_unicode=True, sort_keys=False)

    # 6. Process glossary.yaml (supports snapshot & start_chapter filtering)
    glossary_src = (
        Path(glossary_snapshot).resolve()
        if glossary_snapshot is not None
        else source_dir / "glossary.yaml"
    )
    if require_new and reset_glossary and glossary_snapshot is None:
        g_data = {"schema_version": 1, "terms": {}}
    elif not glossary_src.exists():
        if glossary_snapshot is not None:
            raise FileNotFoundError(f"glossary snapshot not found: {glossary_src}")
        g_data: dict = {"schema_version": 1, "terms": {}}
    else:
        with open(glossary_src, encoding="utf-8") as f:
            g_data = yaml.safe_load(f) or {"schema_version": 1, "terms": {}}

    glossary_schema = g_data.get("schema_version", 1)
    if reset_glossary:
        out_glossary = {"schema_version": glossary_schema, "terms": {}}
    else:
        out_glossary = _filter_glossary_for_start_chapter(g_data, start_chapter)

    with open(target_dir / "glossary.yaml", "w", encoding="utf-8") as f:
        yaml.safe_dump(out_glossary, f, allow_unicode=True, sort_keys=False)

    # 7. Process state.yaml (keep raw completed; preserve completed 1..start_chapter-1 translations when sliced)
    src_state_path = source_dir / "state.yaml"
    if src_state_path.exists():
        with open(src_state_path, encoding="utf-8") as f:
            state_data = yaml.safe_load(f) or {}

        new_chapters = []
        for ch in state_data.get("chapters", []):
            cid = ch.get("chapter_id")
            if is_sliced and cid is not None:
                cid_int = int(cid)
                if end_chapter is not None and cid_int > end_chapter:
                    continue
                if chapters_data is None:
                    raw_rel = (ch.get("raw") or {}).get("canonical_path")
                    if raw_rel:
                        src_raw = (source_dir / raw_rel).resolve()
                        if src_raw.is_file():
                            dst_raw = target_dir / raw_rel
                            dst_raw.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(src_raw, dst_raw)

            translation_record = _pending_translation_record()
            if is_sliced and cid is not None and int(cid) < start_chapter:
                src_trans_state = dict(ch.get("translation") or {})
                rel_trans = src_trans_state.get("canonical_path")
                if src_trans_state.get("status") != "completed" or not rel_trans:
                    raise ValueError(
                        f"predecessor chapter {cid} translation must be completed for start_chapter={start_chapter}"
                    )
                src_trans = (source_dir / rel_trans).resolve()
                if not src_trans.is_file():
                    raise FileNotFoundError(
                        f"predecessor chapter {cid} translation file missing: {src_trans}"
                    )
                dst_trans = target_dir / rel_trans
                dst_trans.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_trans, dst_trans)
                actual_sha = sha256_file(dst_trans)
                expected_sha = src_trans_state.get("sha256")
                if expected_sha and expected_sha != actual_sha:
                    raise ValueError(
                        f"predecessor chapter {cid} translation SHA256 mismatch"
                    )
                src_trans_state["sha256"] = actual_sha
                translation_record = src_trans_state

            new_chapters.append(
                {
                    "chapter_id": cid,
                    "raw": ch.get("raw"),
                    "translation": translation_record,
                }
            )

        state_data["chapters"] = new_chapters
        with open(target_dir / "state.yaml", "w", encoding="utf-8") as f:
            yaml.safe_dump(state_data, f, allow_unicode=True, sort_keys=False)

    # 8. Rebuild crawl report and fresh crawl-approved checkpoint when sliced
    if is_sliced:
        profile = (
            load_active_crawl_profile(
                find_project_root(target_dir), target_dir, source_url
            ).profile
            if require_new
            else _resolve_crawl_profile(target_dir, source_url)
        )
        report = build_crawl_report(target_dir, profile, CrawlSettings(max_chapters=0))
        if require_new and report.warnings:
            atomic_write_yaml(target_dir / "reports" / "crawl.yaml", report)
            raise ValueError("sliced crawl report requires review before approval")
        result = approve_full_crawl(target_dir, report=report)
        if result.status != OperationStatus.OK:
            raise RuntimeError(
                f"failed to approve crawl for sliced benchmark clone: {result.reason}"
            )


def main() -> None:
    parser = argparse.ArgumentParser(description="Clone book workspace for benchmark")
    parser.add_argument(
        "--source", type=str, required=True, help="Source workspace path"
    )
    parser.add_argument(
        "--target", type=str, required=True, help="Target workspace path"
    )
    parser.add_argument("--slug", type=str, required=True, help="New book slug")
    parser.add_argument(
        "--keep-glossary", action="store_true", help="Keep glossary terms"
    )
    parser.add_argument(
        "--start-chapter",
        type=int,
        default=1,
        help="First chapter to reset for translation (preserves 1..N-1)",
    )
    parser.add_argument(
        "--end-chapter",
        type=int,
        default=None,
        help="Last chapter to include in sliced workspace",
    )
    parser.add_argument(
        "--glossary-snapshot",
        type=str,
        default=None,
        help="Path to glossary snapshot YAML to load instead of source glossary.yaml",
    )
    args = parser.parse_args()

    clone_book_for_benchmark(
        source_dir=Path(args.source),
        target_dir=Path(args.target),
        new_slug=args.slug,
        reset_glossary=not args.keep_glossary,
        start_chapter=args.start_chapter,
        end_chapter=args.end_chapter,
        glossary_snapshot=(
            Path(args.glossary_snapshot) if args.glossary_snapshot else None
        ),
    )
    print(f"Successfully cloned {args.source} -> {args.target} with slug '{args.slug}'")


if __name__ == "__main__":
    main()
