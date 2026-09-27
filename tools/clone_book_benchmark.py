from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import yaml


def clone_book_for_benchmark(
    source_dir: Path,
    target_dir: Path,
    new_slug: str,
    reset_glossary: bool = True,
) -> None:
    """Clone an existing novel workspace into a new target workspace for benchmarking."""
    source_dir = Path(source_dir).resolve()
    target_dir = Path(target_dir).resolve()

    if target_dir.exists():
        shutil.rmtree(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    # 1. Copy raw chapters
    if (source_dir / "raw").exists():
        shutil.copytree(source_dir / "raw", target_dir / "raw")

    # 2. Empty translations directory
    (target_dir / "translations").mkdir(parents=True, exist_ok=True)

    # 3. Copy metadata and config files
    for fname in ["chapters.yaml", "style.yaml", "crawl-profile.yaml"]:
        src_file = source_dir / fname
        if src_file.exists():
            shutil.copy2(src_file, target_dir / fname)

    # 4. Copy reports (crawl reports for gate passing)
    if (source_dir / "reports").exists():
        target_reports = target_dir / "reports"
        target_reports.mkdir(parents=True, exist_ok=True)
        for rname in ["crawl.yaml", "source-scope.yaml", "catalog_intro.txt"]:
            src_rep = source_dir / "reports" / rname
            if src_rep.exists():
                shutil.copy2(src_rep, target_reports / rname)

    # 4b. Copy crawl-approved checkpoint
    src_crawl_approved = source_dir / "checkpoints" / "crawl-approved.yaml"
    if src_crawl_approved.exists():
        (target_dir / "checkpoints").mkdir(parents=True, exist_ok=True)
        shutil.copy2(
            src_crawl_approved, target_dir / "checkpoints" / "crawl-approved.yaml"
        )

    # 5. Process book.yaml
    src_book_path = source_dir / "book.yaml"
    if src_book_path.exists():
        with open(src_book_path, encoding="utf-8") as f:
            book_data = yaml.safe_load(f) or {}
        book_data["book_slug"] = new_slug
        with open(target_dir / "book.yaml", "w", encoding="utf-8") as f:
            yaml.safe_dump(book_data, f, allow_unicode=True, sort_keys=False)

    # 6. Process glossary.yaml
    src_glossary_path = source_dir / "glossary.yaml"
    glossary_schema = 1
    if src_glossary_path.exists():
        with open(src_glossary_path, encoding="utf-8") as f:
            g_data = yaml.safe_load(f) or {}
            glossary_schema = g_data.get("schema_version", 1)

    with open(target_dir / "glossary.yaml", "w", encoding="utf-8") as f:
        yaml.safe_dump(
            {"schema_version": glossary_schema, "terms": []}
            if reset_glossary
            else (
                yaml.safe_load(open(src_glossary_path, encoding="utf-8"))
                or {"schema_version": 1, "terms": []}
            ),
            f,
            allow_unicode=True,
            sort_keys=False,
        )

    # 7. Process state.yaml (keep raw completed, reset translation to not_started)
    src_state_path = source_dir / "state.yaml"
    if src_state_path.exists():
        with open(src_state_path, encoding="utf-8") as f:
            state_data = yaml.safe_load(f) or {}

        new_chapters = []
        for ch in state_data.get("chapters", []):
            new_ch = {
                "chapter_id": ch.get("chapter_id"),
                "raw": ch.get("raw"),
                "translation": {
                    "status": "not_started",
                    "canonical_path": None,
                    "sha256": None,
                    "updated_at": None,
                    "error": None,
                },
            }
            new_chapters.append(new_ch)

        state_data["chapters"] = new_chapters
        with open(target_dir / "state.yaml", "w", encoding="utf-8") as f:
            yaml.safe_dump(state_data, f, allow_unicode=True, sort_keys=False)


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
    args = parser.parse_args()

    clone_book_for_benchmark(
        source_dir=Path(args.source),
        target_dir=Path(args.target),
        new_slug=args.slug,
        reset_glossary=not args.keep_glossary,
    )
    print(f"Successfully cloned {args.source} -> {args.target} with slug '{args.slug}'")


if __name__ == "__main__":
    main()
