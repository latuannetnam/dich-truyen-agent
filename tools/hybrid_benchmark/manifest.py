"""Chapter selection and access checks for the v2.11.3 benchmark."""

from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from hashlib import sha256
import json
import re

from tools.phase3_sft.holdout import EVAL_SLICES, HOLDOUT_RANGES

_KIEM_LAI = "kiem-lai"
_GOU_ZAI = "gou-zai-chu-sheng-mo-men-dang-ren-cai"
_GROUP_BOOKS = {"kl_dev": _KIEM_LAI, "kl_eval": _KIEM_LAI, "gz_eval": _GOU_ZAI}
_GROUP_LENGTHS = {
    "kl_dev": (2, 5, 10),
    "kl_eval": (4, 4, 4),
    "gz_eval": (5, 5),
}
_HOLDOUT_BRANCHES = frozenset({"L0", "A", "selected"})


@dataclass(frozen=True, slots=True)
class SliceSpec:
    key: str
    book: str
    start: int
    end: int
    snapshot: str
    group: str

    @property
    def predecessor(self) -> int:
        """Chapter supplying the initial translated tail."""
        return self.start - 1


def _phase3_slice(key: str, group: str) -> SliceSpec:
    row = next(row for row in EVAL_SLICES if row["name"] == key)
    chapters = row["chapters"]
    if chapters != tuple(range(chapters[0], chapters[-1] + 1)):
        raise ValueError(f"Phase 3 slice {key} must be contiguous")
    return SliceSpec(
        key, row["book"], chapters[0], chapters[-1], row["snapshot"], group
    )


def default_slices() -> tuple[SliceSpec, ...]:
    return (
        SliceSpec("kiem_lai_seed", _KIEM_LAI, 4, 8, "seed-0003.yaml", "kl_dev"),
        _phase3_slice("kiem_lai_mid", "kl_dev"),
        _phase3_slice("kiem_lai_long", "kl_dev"),
        SliceSpec(
            "kiem_lai_eval_early", _KIEM_LAI, 74, 77, "chapter-0050.yaml", "kl_eval"
        ),
        SliceSpec(
            "kiem_lai_eval_mid", _KIEM_LAI, 90, 93, "chapter-0050.yaml", "kl_eval"
        ),
        SliceSpec(
            "kiem_lai_eval_long", _KIEM_LAI, 1092, 1095, "chapter-1050.yaml", "kl_eval"
        ),
        _phase3_slice("gou_zai_tail", "gz_eval"),
        SliceSpec("gou_zai_edge", _GOU_ZAI, 1515, 1519, "chapter-1485.yaml", "gz_eval"),
    )


def chapter_keys(slices: tuple[SliceSpec, ...]) -> tuple[tuple[str, int], ...]:
    """Expand inclusive slices and reject repeated book/chapter pairs."""
    keys = tuple(
        (row.book, chapter)
        for row in slices
        for chapter in range(row.start, row.end + 1)
    )
    for key, count in Counter(keys).items():
        if count > 1:
            raise ValueError(
                f"duplicate chapter {key[0]} {key[1]} in benchmark manifest"
            )
    return keys


def validate_manifest(slices: tuple[SliceSpec, ...]) -> None:
    """Check manifest structure. Workspace inputs are checked when preparing a slice."""
    keys = set()
    lengths = {group: [] for group in _GROUP_LENGTHS}
    for row in slices:
        if re.fullmatch(r"[a-z0-9][a-z0-9_-]*", row.key) is None:
            raise ValueError(f"invalid slice key {row.key!r}")
        if row.key in keys:
            raise ValueError(f"duplicate slice key {row.key}")
        keys.add(row.key)
        if row.group not in _GROUP_BOOKS or row.book != _GROUP_BOOKS[row.group]:
            raise ValueError(f"invalid book/group pairing for slice {row.key}")
        if type(row.start) is not int or row.predecessor < 1:
            raise ValueError(f"slice {row.key} requires a positive predecessor")
        if type(row.end) is not int or row.end < row.start:
            raise ValueError(f"invalid inclusive range for slice {row.key}")
        snapshot = re.fullmatch(r"chapter-([0-9]{4,})\.yaml", row.snapshot)
        seed_snapshot = (
            row.key == "kiem_lai_seed"
            and row.start == 4
            and row.snapshot == "seed-0003.yaml"
        )
        if not seed_snapshot and (
            snapshot is None or not 1 <= int(snapshot[1]) < row.start
        ):
            raise ValueError(f"invalid snapshot for slice {row.key}")
        if not any(
            lo <= row.start <= row.end <= hi for lo, hi in HOLDOUT_RANGES[row.book]
        ):
            raise ValueError(
                f"slice {row.key} falls outside the Phase 3 holdout exclusions"
            )
        lengths[row.group].append(row.end - row.start + 1)

    chapter_keys(slices)
    for group, expected in _GROUP_LENGTHS.items():
        if tuple(sorted(lengths[group])) != expected:
            raise ValueError(f"invalid slice lengths for {group}")


def manifest_digest(slices: tuple[SliceSpec, ...]) -> str:
    """Hash the ordered slice list independently of benchmark runtime configuration."""
    validate_manifest(slices)
    payload = json.dumps(
        [asdict(row) for row in slices], sort_keys=True, separators=(",", ":")
    )
    return sha256(payload.encode("utf-8")).hexdigest()


def require_open(group: str, frozen_digest: str | None, actual_digest: str) -> None:
    """Require a matching configuration lock before opening independent groups."""
    if group not in _GROUP_BOOKS:
        raise ValueError(f"unknown benchmark group {group!r}")
    if group == "kl_dev" and frozen_digest is None:
        return
    if not frozen_digest or frozen_digest != actual_digest:
        raise ValueError(f"configuration digest must match the freeze for {group}")


def guard_open(
    spec: SliceSpec,
    branch: str,
    *,
    frozen_digest: str | None,
    actual_digest: str,
    frozen_manifest_digest: str | None,
    actual_manifest_digest: str,
    record_event: Callable[[dict[str, str]], None],
) -> None:
    """Check both locks and record access before any independent-slice run.

    The caller verifies slice membership in the validated manifest and supplies a
    recorder that persists the event in the private benchmark history.
    """
    require_open(spec.group, frozen_digest, actual_digest)
    if spec.group == "kl_dev":
        return
    if branch not in _HOLDOUT_BRANCHES:
        raise ValueError(f"branch {branch!r} is not approved for {spec.group}")
    if not frozen_manifest_digest or frozen_manifest_digest != actual_manifest_digest:
        raise ValueError(f"manifest digest must match the freeze for {spec.group}")
    record_event(
        {
            "opened_at": datetime.now(UTC).isoformat(),
            "slice_key": spec.key,
            "book": spec.book,
            "group": spec.group,
            "branch": branch,
            "manifest_digest": actual_manifest_digest,
            "config_digest": actual_digest,
        }
    )
