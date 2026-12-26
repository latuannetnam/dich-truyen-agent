"""Offset-based balanced chunk planning. All offsets index the original string."""

from __future__ import annotations

from dataclasses import dataclass, replace

from .hybrid_quality import SOURCE_QUOTE_PAIRS, is_scene_divider_line
from .session_budget import count_cjk_chars


@dataclass(frozen=True)
class SceneMarker:
    start: int
    end: int
    line_count: int

    @property
    def id(self) -> str:
        return f"scene:{self.start}:{self.end}"


@dataclass(frozen=True)
class ChunkPlan:
    chapter_id: int | None
    start: int
    end: int
    order: tuple[int, ...]
    cjk_count: int
    continuation: bool
    reason: str
    markers: tuple[SceneMarker, ...]
    boundary_after: SceneMarker | None = None
    parent_id: str | None = None
    depth: int = 0
    scene_class: str | None = None
    prompt_tokens: int | None = None
    output_tokens: int | None = None

    @property
    def id(self) -> str:
        return f"{self.chapter_id}:{self.start}:{self.end}"


@dataclass(frozen=True)
class _Cut:
    left: int
    right: int
    kind: str
    marker: SceneMarker | None = None


_OPEN = dict(
    SOURCE_QUOTE_PAIRS
    + (("‘", "’"), ("（", "）"), ("(", ")"), ("【", "】"), ("《", "》"))
)
_END = frozenset("。！？.!?…")


def _scan(raw: str, start: int, end: int) -> tuple[list[_Cut], list[SceneMarker]]:
    # The flag marks an opener that could repeat a continued quotation.
    stack: list[tuple[str, bool]] = []
    source = raw[start:end]
    final_closer = {
        closing: start + source.rfind(closing) for _, closing in SOURCE_QUOTE_PAIRS
    }
    cuts: list[_Cut] = []
    markers: list[SceneMarker] = []
    offset = start
    for line in source.splitlines(keepends=True):
        stop = offset + len(line)
        if is_scene_divider_line(line.rstrip("\r\n")):
            if markers and markers[-1].end == offset:
                previous = markers.pop()
                marker = SceneMarker(previous.start, stop, previous.line_count + 1)
            else:
                marker = SceneMarker(offset, stop, 1)
            markers.append(marker)
            if not stack:
                if cuts and cuts[-1].right == offset:
                    cuts.pop()
                cuts.append(_Cut(marker.start, stop, "scene", marker))
        else:
            sentence_end = False
            first_visible = offset + len(line) - len(line.lstrip())
            for index, character in enumerate(line, offset):
                if (
                    sentence_end
                    and not stack
                    and (character.isalnum() or character in _OPEN or character == '"')
                ):
                    cuts.append(_Cut(index, index, "sentence"))
                    sentence_end = False
                if character in _OPEN:
                    closing = _OPEN[character]
                    ambiguous = (
                        index == first_visible
                        and bool(stack)
                        and stack[-1][0] == closing
                        and closing in final_closer
                    )
                    stack.append((closing, ambiguous))
                elif stack and character == stack[-1][0]:
                    # Prefer nesting while a later closer could belong to the
                    # outer quotation. At the final closer, repeated openers
                    # on this stack can only be continuations in balanced text.
                    if index == final_closer.get(character):
                        while stack[-1] == (character, True):
                            stack.pop()
                    stack.pop()
                    continue
                elif character == '"':
                    stack.append(('"', False))
                elif character in _END:
                    if (
                        character == "."
                        and start < index < end - 1
                        and raw[index - 1].isdecimal()
                        and raw[index + 1].isdecimal()
                    ):
                        sentence_end = False
                        continue
                    sentence_end = True
                    continue
                elif character.isspace():
                    continue
                sentence_end = False
            if not stack and line.strip():
                cuts.append(_Cut(stop, stop, "paragraph"))
        offset = stop
    return cuts, markers


def _choose(
    raw: str,
    start: int,
    end: int,
    cuts: list[_Cut],
    goal: int,
    *,
    midpoint: bool = False,
) -> _Cut | None:
    text = raw[start:end]
    first = next((i for i, c in enumerate(text, start) if c.isalnum()), end)
    last = next(
        (end - i - 1 for i, c in enumerate(reversed(text)) if c.isalnum()), start - 1
    )
    total = count_cjk_chars(text)
    length = total or len(text)
    aim = length / 2 if midpoint else goal
    best = None
    best_key = None
    measured = 0
    cursor = start
    for cut in cuts:
        if cut.left <= first or cut.right > last:
            continue
        measured += (
            count_cjk_chars(raw[cursor : cut.left]) if total else cut.left - cursor
        )
        cursor = cut.left
        distance = abs(measured - aim)
        if midpoint:
            key = (distance, cut.kind != "scene", cut.kind == "sentence", cut.left)
        else:
            rank = 0 if cut.kind == "scene" and distance <= aim / 4 else 1
            # Use sentence boundaries when the surrounding paragraph is oversized.
            tiny_tail = length - measured < aim / 4
            key = (
                tiny_tail,
                rank,
                distance > aim / 4,
                distance <= aim / 4 and cut.kind == "sentence",
                distance,
                cut.left,
            )
        if best_key is None or key < best_key:
            best, best_key = cut, key
    return best


def plan_ranges(
    raw: str, target: int, *, chapter_id: int | None = None
) -> list[ChunkPlan]:
    if target <= 0 or not any(c.isalnum() for c in raw):
        raise ValueError("positive target and source prose required")
    cuts, markers = _scan(raw, 0, len(raw))
    plans = []
    start = 0
    while start < len(raw):
        size = count_cjk_chars(raw[start:]) or len(raw) - start
        cut = None
        if size > target * 1.25:
            cut = _choose(raw, start, len(raw), cuts, target)
        end = cut.left if cut else len(raw)
        plans.append(
            ChunkPlan(
                chapter_id,
                start,
                end,
                (len(plans),),
                count_cjk_chars(raw[start:end]),
                bool(plans),
                cut.kind if cut else "end",
                tuple(m for m in markers if start <= m.start and m.end <= end),
                cut.marker if cut else None,
            )
        )
        start = cut.right if cut else end
    rebuild_source(raw, plans)
    return plans


def rebuild_source(raw: str, chunks: list[ChunkPlan]) -> str:
    cursor = 0
    pieces = []
    for part in chunks:
        if part.start != cursor or not cursor < part.end <= len(raw):
            raise ValueError("invalid source span")
        pieces.append(raw[cursor : part.end])
        cursor = part.end
        if marker := part.boundary_after:
            if marker.start != cursor or not cursor < marker.end <= len(raw):
                raise ValueError("invalid scene boundary")
            lines = raw[cursor : marker.end].splitlines()
            if len(lines) != marker.line_count or not all(
                map(is_scene_divider_line, lines)
            ):
                raise ValueError("invalid scene marker lines")
            pieces.append(raw[cursor : marker.end])
            cursor = marker.end
    if cursor != len(raw):
        raise ValueError("incomplete source coverage")
    return "".join(pieces)


def _split(
    raw: str, part: ChunkPlan, retry: bool
) -> tuple[ChunkPlan, ChunkPlan] | None:
    cuts, markers = _scan(raw, part.start, part.end)
    cut = _choose(raw, part.start, part.end, cuts, 0, midpoint=True)
    if cut is None:
        return None

    def child(index, start, end, boundary):
        return replace(
            part,
            start=start,
            end=end,
            parent_id=part.id,
            order=(*part.order, index),
            depth=part.depth + int(retry),
            continuation=part.continuation or bool(index),
            reason=f"{'retry' if retry else 'budget'}_{cut.kind}",
            markers=tuple(m for m in markers if start <= m.start and m.end <= end),
            cjk_count=count_cjk_chars(raw[start:end]),
            boundary_after=boundary,
            prompt_tokens=None,
            output_tokens=None,
        )

    return child(0, part.start, cut.left, cut.marker), child(
        1, cut.right, part.end, part.boundary_after
    )


def split_for_budget(raw: str, part: ChunkPlan) -> tuple[ChunkPlan, ChunkPlan] | None:
    """Split before generation without consuming a truncation retry."""
    return _split(raw, part, False)


def split_for_retry(raw: str, part: ChunkPlan) -> tuple[ChunkPlan, ChunkPlan] | None:
    """Split each planned range at most once after a failed generation."""
    return None if part.depth else _split(raw, part, True)
