"""Pure balanced checks. No runner, retry budget or promotion state lives here."""

from dataclasses import dataclass, field
import re
from typing import Literal

from dich_truyen_agent.glossary import find_rejected_alias_usages
from dich_truyen_agent.models import GlossaryContext
from dich_truyen_agent.qa import (
    _RAW_TERMINAL_PUNCT,
    _VI_TERMINAL_PUNCT,
    _strip_terminal_wrappers,
)
from dich_truyen_agent.text_norm import BALANCED_RESIDUE_RE, normalize_cjk_punctuation
from .hybrid_quality import (
    _cjk_count,
    _count_prose_paragraphs,
    _count_scene_dividers,
    _valid_chunk_header,
    is_scene_divider_line,
    verify_chunk_translation,
)
from .hybrid_terms import alias_collisions, review_alias_collisions, count_terms

Action = Literal["block", "resplit", "escalate", "repair", "review", "accept"]


@dataclass(frozen=True)
class Finding:
    code: str
    severity: Literal["FAIL", "REVIEW"]
    action: Action
    target_line: int | None = None
    evidence: dict[str, object] = field(default_factory=dict)
    source_spans: tuple[tuple[int, int], ...] = ()


@dataclass(frozen=True)
class QualityDecision:
    status: Literal["PASS", "REVIEW", "FAIL"]
    findings: tuple[Finding, ...]
    action: Action
    reason: str
    observations: dict[str, float | bool]

    correct_names: dict[str, int] = field(default_factory=dict, repr=False)
    line_count: int = 0
    divider_lines: tuple[int, ...] = ()

    @property
    def codes(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(f.code for f in self.findings))


def _decide(findings, observations, correct_names, lines):
    line_count = len(lines)
    dividers = tuple(
        i for i, line in enumerate(lines, 1) if is_scene_divider_line(line)
    )
    if not findings:
        return QualityDecision(
            "PASS",
            (),
            "accept",
            "clean",
            observations,
            correct_names,
            line_count,
            dividers,
        )
    priority = ("block", "resplit", "escalate", "repair", "review")
    findings.sort(key=lambda f: (f.severity == "REVIEW", priority.index(f.action)))
    top = findings[0]
    return QualityDecision(
        top.severity,
        tuple(findings),
        top.action,
        top.code,
        observations,
        correct_names,
        line_count,
        dividers,
    )


_PAIRS = {
    "“": "”",
    "‘": "’",
    "(": ")",
    "[": "]",
    "{": "}",
    "「": "」",
    "『": "』",
    "（": "）",
    "【": "】",
}
_HEADER = re.compile(r"^\s*#+\s*(?:Chương|Chuong)\b", re.I)


def _unpaired(text):
    stack = []
    for number, line in enumerate(text.splitlines(), 1):
        for i, ch in enumerate(line):
            if (
                ch in "’'"
                and i
                and line[i - 1].isalnum()
                and line[i + 1 : i + 2].isalnum()
            ):
                continue
            if stack and ch == stack[-1][0]:
                stack.pop()
            elif ch in _PAIRS or ch in "\"'":
                stack.append((_PAIRS.get(ch, ch), number))
            elif ch in _PAIRS.values():
                return number
    return stack[-1][1] if stack else None


def _observations(raw, body):
    cjk = _cjk_count(raw)
    if cjk < 200:
        return {}
    ratio = len(body.strip()) / cjk
    result = {"char_ratio": ratio, "low_char_ratio": ratio < 2.90}
    paragraphs = _count_prose_paragraphs(raw)
    if paragraphs >= 8:
        fraction = _count_prose_paragraphs(body) / paragraphs
        result.update(paragraph_ratio=fraction, low_paragraph_ratio=fraction < 0.78)
    return result


def _terms(vi, chapter_ctx, rows):
    blocked = set()
    for code, collisions, severity, action in (
        (
            "glossary_alias_collision",
            alias_collisions(chapter_ctx, vi),
            "FAIL",
            "block",
        ),
        (
            "folded_alias_collision",
            review_alias_collisions(chapter_ctx, vi),
            "REVIEW",
            "review",
        ),
    ):
        for key, owner, alias in collisions:
            evidence = {"term": key, "owner": owner, "alias": alias}
            blocked.add((key, alias))
            if action == "block":
                for number in _matching_lines(vi, alias) or [None]:
                    yield Finding(code, severity, action, number, evidence)
            else:
                yield Finding(code, severity, action, evidence=evidence)

    for usage in find_rejected_alias_usages(chapter_ctx, vi):
        if (usage["term"], usage["rejected_alias"]) in blocked:
            continue
        numbers = _matching_lines(vi, usage["rejected_alias"])
        if not numbers:
            yield Finding("rejected_alias", "FAIL", "escalate", evidence=usage)
        for number in numbers:
            yield Finding("rejected_alias", "FAIL", "repair", number, usage)

    for key, row in rows.items():
        evidence = {
            "term": key,
            "n_src": row.n_src,
            "n_expected": row.n_expected,
            "n_rejected": row.n_rejected,
            "target_lines": row.target_lines,
            "ambiguous": row.ambiguous,
        }
        if row.n_rejected:
            # Exact aliases are already localized above. Fold-only matches
            # provide evidence but never justify a broad replacement.
            if not any(
                _matching_lines(vi, a)
                for a in chapter_ctx.terms[key].rejected_aliases
                if a
            ):
                yield Finding(
                    "suspected_alias",
                    "REVIEW",
                    "review",
                    evidence=evidence,
                    source_spans=tuple(row.source_spans),
                )
        if row.n_expected == 0 or (row.n_src >= 2 and 2 * row.n_expected < row.n_src):
            yield Finding(
                "ambiguous_term" if row.ambiguous else "glossary_adherence_missing",
                "REVIEW",
                "review",
                evidence=evidence,
                source_spans=tuple(row.source_spans),
            )


def _matching_lines(vi, alias):
    pattern = re.compile(rf"(?<!\w){re.escape(alias)}(?!\w)")
    return [i for i, line in enumerate(vi.splitlines(), 1) if pattern.search(line)]


def _soft_signals(raw, body):
    # Reuse QA's short-output signal independently of the 2.90/78% experiment.
    if _cjk_count(raw) >= 100:
        ratio = len(body.strip()) / len(raw.strip())
        if 1.5 <= ratio < 1.8:
            yield Finding(
                "low_length_ratio", "REVIEW", "review", evidence={"ratio": ratio}
            )

    # A single conflicting opening subject is a suspicion only. Never persist
    # a gender assignment or infer alignment in a multi-speaker passage.
    subject = re.match(r"\s*([她他])(?!们)", raw)
    if subject and len(re.findall("[她他]", raw)) == 1:
        opposite = "hắn" if subject[1] == "她" else "nàng"
        hit = re.match(rf"\s*({opposite})\b", body, re.I)
        if hit:
            yield Finding(
                "suspected_gender",
                "REVIEW",
                "review",
                body.count("\n", 0, hit.start(1)) + 1,
                {"pronoun": hit[1]},
                (subject.span(1),),
            )


_SOURCE_HEADER = re.compile(
    # Unmarked ordinals can start prose ("第一回见他时"). Only skip them
    # when the chapter number ends at a clear title delimiter.
    r"^[ \t]*(?P<marker>#+[ \t]*)?第[ \t]*(?:\d+|[零〇一二两三四五六七八九十百千万]+)[ \t]*[章回]"
    r"(?(marker)|(?=[\s:：]))"
)


def _is_parenthesized_paratext(line: str) -> bool:
    stripped = line.strip()
    if not stripped or len(stripped) > 120:
        return False
    for open_ch, close_ch in (("（", "）"), ("(", ")")):
        if stripped.startswith(open_ch) and stripped.endswith(close_ch):
            depth = 0
            for idx, ch in enumerate(stripped):
                if ch == open_ch:
                    depth += 1
                elif ch == close_ch:
                    depth -= 1
                    if depth == 0 and idx != len(stripped) - 1:
                        return False
            if depth == 0 and not any(q in stripped for q in '“”「」『』"'):
                return True
    return False


def _count_required_scene_dividers(raw: str, *, chapter_end: bool) -> int:
    lines = raw.splitlines()
    end = len(lines)
    while end > 0 and not lines[end - 1].strip():
        end -= 1
    if end == 0:
        return 0
    idx = end - 1
    has_paratext = _is_parenthesized_paratext(lines[idx])
    if has_paratext:
        idx -= 1
        while idx >= 0 and not lines[idx].strip():
            idx -= 1
    if has_paratext or chapter_end:
        probe = idx
        stripped_dividers = 0
        while probe >= 0:
            if is_scene_divider_line(lines[probe]):
                stripped_dividers += 1
                probe -= 1
            elif not lines[probe].strip():
                probe -= 1
            else:
                break
        if stripped_dividers > 0 and probe >= 0:
            end = probe + 1
    return sum(1 for line in lines[:end] if is_scene_divider_line(line))


def assess(
    raw: str,
    vi: str,
    ctx: GlossaryContext,
    *,
    chapter_ctx: GlossaryContext,
    tone: str,
    scope: str,
    cut: bool = False,
    repaired: bool = False,
) -> QualityDecision:
    """Evaluate a candidate afresh. The caller supplies the runner's cut signal."""
    if scope not in {"first", "continuation", "chapter"}:
        raise ValueError("invalid quality scope")
    # Only whole chapters should lose orphan trailing dividers. A chunk's
    # last line may still be an interior scene boundary after assembly.
    if scope == "chapter":
        vi = normalize_cjk_punctuation(vi)
    else:
        vi = "\n".join(normalize_cjk_punctuation(line) for line in vi.splitlines())
    lines = vi.splitlines()
    continuation = scope == "continuation"
    has_header = bool(lines and not continuation and _HEADER.match(lines[0]))
    # Preserve normalized line numbers while excluding title text from body checks.
    body = "\n" + "\n".join(lines[1:]) if has_header else vi
    if not continuation and _SOURCE_HEADER.match(raw) and "\n" in raw:
        # Mask rather than delete the title so source offsets remain absolute.
        title, _, rest = raw.partition("\n")
        raw = " " * len(title) + "\n" + rest
    # Both inputs now contain prose only. The continuation mode keeps line 1.
    ver = verify_chunk_translation(
        raw,
        body,
        ctx,
        is_continuation=True,
        style_tone=tone,
        chapter_id=ctx.chapter_id,
    )
    rows = count_terms(raw, body, chapter_ctx)
    findings = list(_terms(vi, chapter_ctx, rows))
    if cut:
        findings.append(Finding("cut", "FAIL", "resplit"))
    if not body.strip():
        findings.append(Finding("empty_translation", "FAIL", "resplit"))
    for reason in ver.reasons:
        if reason.startswith("length_ratio:"):
            findings.append(
                Finding(
                    "length_ratio",
                    "FAIL",
                    "resplit",
                    evidence={"ratio": len(body.strip()) / len(raw.strip())},
                )
            )
    if ver.dropped_content:
        findings.append(Finding("dropped_content", "FAIL", "resplit"))
    if not continuation and lines and not _valid_chunk_header(lines, ctx.chapter_id):
        findings.append(Finding("bad_header", "FAIL", "repair", 1))
    for number, line in enumerate(lines, 1):
        if (number > 1 or continuation) and _HEADER.match(line):
            findings.append(Finding("duplicate_header", "FAIL", "repair", number))
        if match := BALANCED_RESIDUE_RE.search(line):
            findings.append(
                Finding(
                    "cjk_residue",
                    "FAIL",
                    "repair",
                    number,
                    {"character": match.group()},
                )
            )
    for bad in ver.bad_lines:
        for reason in bad["reason"].split(";"):
            if reason.startswith("modern_pronoun:"):
                findings.append(
                    Finding(
                        "modern_pronoun",
                        "FAIL" if repaired else "REVIEW",
                        "escalate" if repaired else "repair",
                        bad["line"],
                        {"phrase": reason.partition(":")[2]},
                    )
                )

    max_dividers = _count_scene_dividers(raw)
    required_dividers = _count_required_scene_dividers(
        raw, chapter_end=(scope == "chapter")
    )
    actual = _count_scene_dividers(body)
    if actual < required_dividers:
        findings.append(
            Finding(
                "missing_scene_dividers",
                "FAIL",
                "escalate",
                evidence={"expected": required_dividers, "actual": actual},
            )
        )
    elif actual > max_dividers:
        findings.append(
            Finding(
                "extra_scene_dividers",
                "FAIL",
                "escalate",
                evidence={"expected": max_dividers, "actual": actual},
            )
        )

    source_line = _unpaired(raw)
    if source_line:
        findings.append(
            Finding(
                "source_unbalanced_quotes",
                "REVIEW",
                "review",
                evidence={"source_line": source_line},
            )
        )
    if line := _unpaired(body):
        defer = scope != "chapter" and bool(source_line)
        findings.append(
            Finding(
                "unbalanced_quotes",
                "REVIEW" if defer else "FAIL",
                "review" if defer else "repair",
                line,
            )
        )
    findings.extend(_soft_signals(raw, body))
    end = _strip_terminal_wrappers(body)
    if (
        end
        and not end.endswith(_VI_TERMINAL_PUNCT)
        and _strip_terminal_wrappers(raw).endswith(_RAW_TERMINAL_PUNCT)
    ):
        findings.append(
            Finding(
                "missing_terminal_punctuation",
                "REVIEW",
                "review",
                len(body.rstrip().splitlines()),
            )
        )
    return _decide(
        findings,
        _observations(raw, body),
        {k: r.n_expected for k, r in rows.items() if r.n_expected},
        lines,
    )


INTERNAL_SEVERITIES = ("info", "warning", "error", "critical")


def to_public_qa_findings(findings: list[dict]) -> list[dict]:
    """Map internal QA severities to public QAReport findings (omitting info)."""
    out: list[dict] = []
    for f in findings:
        sev = str(f.get("severity") or "").lower()
        if sev == "info":
            continue
        if sev == "critical":
            public_sev = "error"
        elif sev in ("warning", "error"):
            public_sev = sev
        else:
            public_sev = "warning"
        out.append(
            {
                "severity": public_sev,
                "code": str(f.get("code") or "semantic_qa"),
                "reason_code": str(
                    f.get("reason_code") or f.get("code") or "semantic_qa"
                ),
                "internal_severity": sev,
                "source_ids": list(f.get("source_ids") or []),
                "target_ids": list(f.get("target_ids") or []),
                "confirmed": bool(f.get("confirmed", False)),
            }
        )
    return out
