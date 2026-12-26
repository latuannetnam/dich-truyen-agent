"""Hash-bound balanced warnings. Only REVIEW codes and numeric locations/counts
are persisted. Lines are 1-based in the evaluated body or source, respectively.
"""

from hashlib import sha256
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, PositiveInt, Field, field_validator

from .models import PromotionTargetWrite
from .paths import validate_workspace_relative_path

QUALITY = "reports/hybrid-quality-warnings.yaml"
LEGACY = "reports/glossary-adherence-warnings.yaml"


class _Finding(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    code: Literal[
        "name_frequency",
        "folded_alias_collision",
        "suspected_alias",
        "ambiguous_term",
        "glossary_adherence_missing",
        "low_length_ratio",
        "suspected_gender",
        "modern_pronoun",
        "source_unbalanced_quotes",
        "unbalanced_quotes",
        "missing_terminal_punctuation",
    ]
    severity: Literal["warning", "error"] = "warning"
    count: PositiveInt = 1
    target_line: PositiveInt | None = None
    source_line: PositiveInt | None = None


class QualityRecord(BaseModel):
    model_config = ConfigDict(
        strict=True, extra="forbid", revalidate_instances="always"
    )
    chapter_id: PositiveInt
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    revision: Literal["balanced-v1"]
    findings: list[dict]

    @field_validator("findings")
    @classmethod
    def validate_findings(cls, findings):
        return [
            _Finding.model_validate(f).model_dump(exclude_none=True) for f in findings
        ]


class _UniqueLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        result = super().construct_mapping(node, deep)
        if len(result) != len(node.value):
            raise ValueError("duplicate warning key")
        return result


def promotion_path(root: Path, relative: str) -> Path:
    path = validate_workspace_relative_path(root, relative)
    if relative in (QUALITY, LEGACY) and (
        path.is_symlink()
        or (path.exists() and path.stat().st_nlink > 1)
        or path.parent.is_symlink()
        or path.parent.is_junction()
        or path.resolve() != root.resolve() / relative
    ):
        raise ValueError("redirected warning sidecar")
    return path


def _read(root: Path, relative: str):
    path = promotion_path(root, relative)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return {"chapters": {}}, None
    try:
        data = yaml.load(raw, Loader=_UniqueLoader)
    except Exception as exc:
        # Explicit YAML tags can raise constructor-specific exceptions outside
        # YAMLError (e.g. KeyError for !!bool, AttributeError for !!timestamp).
        raise ValueError(f"invalid warning sidecar: {relative}") from exc
    try:
        if not isinstance(data, dict) or not isinstance(data.get("chapters"), dict):
            raise ValueError
        if relative == QUALITY and set(data) != {"chapters"}:
            raise ValueError
        ids = set()
        for key, value in data["chapters"].items():
            if (
                type(key) not in (str, int)
                or str(int(key)) != str(key)
                or int(key) <= 0
                or int(key) in ids
            ):
                raise ValueError
            ids.add(int(key))
            if relative == QUALITY:
                record = QualityRecord.model_validate(value)
                if record.chapter_id != int(key):
                    raise ValueError
            elif not isinstance(value, list) or not all(
                isinstance(row, dict)
                and all(isinstance(row.get(k), str) for k in ("term", "expected"))
                for row in value
            ):
                raise ValueError
    except (
        ValueError,
        TypeError,
        RecursionError,
        OverflowError,
    ) as exc:
        raise ValueError(f"invalid warning sidecar: {relative}") from exc
    return data, sha256(raw).hexdigest()


def load_quality(root: Path) -> dict[int, QualityRecord]:
    data, _ = _read(root, QUALITY)
    return {
        int(k): QualityRecord.model_validate(v) for k, v in data["chapters"].items()
    }


def load_legacy(root: Path) -> dict[int, list[dict]]:
    data, _ = _read(root, LEGACY)
    return {int(k): v for k, v in data["chapters"].items() if v}


def quality_targets(
    root: Path, chapter_id: int, dest_after_sha: str, record: QualityRecord | None
) -> list[PromotionTargetWrite]:
    if record is not None:
        try:
            record = QualityRecord.model_validate(record)
        except ValueError as exc:
            raise ValueError("invalid quality record") from exc
        if record.chapter_id != chapter_id or record.sha256 != dest_after_sha:
            raise ValueError("quality record does not match canonical chapter")
    targets = []
    for relative in (QUALITY, LEGACY):
        data, before = _read(root, relative)
        entries = data["chapters"]
        key = chapter_id if chapter_id in entries else str(chapter_id)
        if relative == QUALITY and record is not None:
            entries[key] = record.model_dump()
        elif key in entries and (relative == QUALITY or record is not None):
            del entries[key]
        else:
            continue
        content = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
        targets.append(
            PromotionTargetWrite(
                path=relative,
                before_sha256=before,
                after_sha256=sha256(content.encode()).hexdigest(),
                content=content,
            )
        )
    return targets
