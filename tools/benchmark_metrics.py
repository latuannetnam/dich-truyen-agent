from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
from typing import Any
import yaml

CHINESE_CHAR_PATTERN = re.compile(r"[\u4e00-\u9fff]")


def calculate_chapter_metrics(
    raw_path: Path, trans_path: Path
) -> dict[str, int | float]:
    """Calculate character counts, word counts, residue, and expansion ratios."""
    raw_text = raw_path.read_text(encoding="utf-8", errors="replace")
    trans_text = trans_path.read_text(encoding="utf-8", errors="replace")

    raw_chars = len(raw_text.replace("\r", "").replace("\n", "").replace(" ", ""))
    trans_chars = len(trans_text.replace("\r", "").replace("\n", ""))
    trans_words = len(trans_text.split())
    residue = len(CHINESE_CHAR_PATTERN.findall(trans_text))
    expansion_ratio = round(trans_chars / max(raw_chars, 1), 2)

    return {
        "raw_chars": raw_chars,
        "trans_chars": trans_chars,
        "trans_words": trans_words,
        "chinese_residue_count": residue,
        "expansion_ratio": expansion_ratio,
    }


def extract_glossary_terms(glossary_path: Path) -> dict[str, str]:
    """Extract terms mapping (source -> target) from either dict or list glossary format."""
    terms: dict[str, str] = {}
    if not glossary_path.exists():
        return terms

    with open(glossary_path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}

    raw_terms = data.get("terms", {})
    if isinstance(raw_terms, dict):
        for k, v in raw_terms.items():
            if isinstance(v, dict):
                terms[k] = v.get("translation", "")
            else:
                terms[k] = str(v)
    elif isinstance(raw_terms, list):
        for item in raw_terms:
            if isinstance(item, dict):
                src = item.get("source") or item.get("term")
                tgt = item.get("target") or item.get("translation")
                if src and tgt:
                    terms[src] = tgt

    return terms


def compare_glossaries(g1_path: Path, g2_path: Path) -> dict[str, Any]:
    """Compare two glossary files and extract shared and unique terms."""
    terms_a = extract_glossary_terms(g1_path)
    terms_b = extract_glossary_terms(g2_path)

    sources_a = set(terms_a.keys())
    sources_b = set(terms_b.keys())

    shared = sources_a & sources_b
    unique_a = sources_a - sources_b
    unique_b = sources_b - sources_a

    return {
        "count_a": len(terms_a),
        "count_b": len(terms_b),
        "shared_count": len(shared),
        "unique_to_a": {k: terms_a[k] for k in sorted(unique_a)},
        "unique_to_b": {k: terms_b[k] for k in sorted(unique_b)},
        "shared_terms": {k: {"a": terms_a[k], "b": terms_b[k]} for k in sorted(shared)},
    }


def generate_benchmark_summary(source_a: Path, source_b: Path) -> dict[str, Any]:
    """Generate overall quantitative benchmark summary between two novel workspaces."""
    results: dict[str, Any] = {"chapters": [], "glossary": {}}
    raw_files = sorted((source_a / "raw").glob("*.txt"))

    for rf in raw_files:
        ch_name = rf.name
        tf_a = source_a / "translations" / ch_name
        tf_b = source_b / "translations" / ch_name
        if tf_a.exists() and tf_b.exists():
            ma = calculate_chapter_metrics(rf, tf_a)
            mb = calculate_chapter_metrics(rf, tf_b)
            results["chapters"].append(
                {
                    "chapter": ch_name,
                    "model_a": ma,
                    "model_b": mb,
                }
            )

    results["glossary"] = compare_glossaries(
        source_a / "glossary.yaml", source_b / "glossary.yaml"
    )
    return results


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate quantitative translation metrics"
    )
    parser.add_argument("--book-a", required=True, help="Baseline book path (High)")
    parser.add_argument("--book-b", required=True, help="Challenger book path (Medium)")
    parser.add_argument("--json", action="store_true", help="Output JSON format")
    args = parser.parse_args()

    summary = generate_benchmark_summary(Path(args.book_a), Path(args.book_b))
    if args.json:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    else:
        print(yaml.safe_dump(summary, allow_unicode=True, sort_keys=False))


if __name__ == "__main__":
    main()
