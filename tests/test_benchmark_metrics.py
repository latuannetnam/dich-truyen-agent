from pathlib import Path
import yaml
from tools.benchmark_metrics import calculate_chapter_metrics, compare_glossaries


def test_calculate_chapter_metrics(tmp_path: Path):
    raw_file = tmp_path / "raw.txt"
    trans_file = tmp_path / "trans.txt"

    raw_file.write_text("第一章 仙府长生。\n修仙之道。", encoding="utf-8")
    trans_file.write_text(
        "Chương 1: Tiên Phủ Trường Sinh.\nCon đường tu tiên.", encoding="utf-8"
    )

    metrics = calculate_chapter_metrics(raw_file, trans_file)
    assert metrics["raw_chars"] > 0
    assert metrics["trans_chars"] > 0
    assert metrics["trans_words"] == 10
    assert metrics["chinese_residue_count"] == 0
    assert metrics["expansion_ratio"] > 0


def test_compare_glossaries_dict_and_list(tmp_path: Path):
    g1_file = tmp_path / "g1.yaml"
    g2_file = tmp_path / "g2.yaml"

    # g1 with dict format (canonical)
    g1_file.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "terms": {"仙府": {"translation": "Tiên Phủ", "category": "term"}},
            }
        ),
        encoding="utf-8",
    )
    # g2 with dict format
    g2_file.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "terms": {
                    "仙府": {"translation": "Tiên Phủ", "category": "term"},
                    "练气": {"translation": "Luyện Khí", "category": "cultivation"},
                },
            }
        ),
        encoding="utf-8",
    )

    res = compare_glossaries(g1_file, g2_file)
    assert res["count_a"] == 1
    assert res["count_b"] == 2
    assert "练气" in res["unique_to_b"]
    assert "仙府" in res["shared_terms"]
