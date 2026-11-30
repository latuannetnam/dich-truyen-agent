from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
import json
import math
import re
import subprocess
import threading
import time
from typing import Any, Literal

from pydantic import BaseModel, Field

_QUOTA_ERR_RE = re.compile(
    r"(quota|rate\s*limit|resource_exhausted|429|credit|usage\s*limit)",
    re.IGNORECASE,
)

_RECITATION_ERR_RE = re.compile(
    r"(recitation|resembles\s+existing\s+copyrighted|copyright(?:ed)?\s+(?:works?|novel|chapter|material|content\s+polic))",
    re.IGNORECASE,
)


def is_third_party_model(model: str | None) -> bool:
    """Return True when the model slug belongs to the 3p (Claude / GPT) quota group."""
    if not model:
        return False
    lowered = model.strip().lower()
    return lowered.startswith(("claude-", "gpt-"))


def is_recitation_or_copyright_block(detail: str | None) -> bool:
    """Return True when diagnostic text indicates a recitation or copyright content filter block."""
    if not detail:
        return False
    return bool(_RECITATION_ERR_RE.search(detail))


class QuotaBucketStatus(BaseModel):
    bucket_id: str
    window: str
    remaining_fraction: float = Field(ge=0.0, le=1.0)
    reset_time: datetime | None = None


class QuotaSnapshot(BaseModel):
    captured_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    five_hour: QuotaBucketStatus | None = None
    weekly: QuotaBucketStatus | None = None
    third_party_five_hour: QuotaBucketStatus | None = None
    third_party_weekly: QuotaBucketStatus | None = None
    raw_available: bool = False


class QuotaDecision(BaseModel):
    action: Literal["proceed", "wait_5h", "pause_5h", "pause_weekly"]
    reason: str
    error_code: str | None = None
    reset_time: datetime | None = None
    wait_seconds: int = 0
    snapshot: QuotaSnapshot | None = None


def _parse_iso_dt(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        dt = dt if dt.tzinfo else dt.replace(tzinfo=UTC)
        return None if dt.year < 2000 else dt
    except ValueError:
        return None


def _extract_group_buckets(
    group: dict[str, Any] | None, *, prefix: str
) -> tuple[QuotaBucketStatus | None, QuotaBucketStatus | None]:
    if not isinstance(group, dict):
        return None, None
    buckets = group.get("buckets")
    if not isinstance(buckets, list):
        return None, None
    five_h = None
    weekly = None
    for b in buckets:
        if not isinstance(b, dict):
            continue
        bid = str(b.get("id", ""))
        raw_frac = b.get("remaining_fraction", 1.0)
        if isinstance(raw_frac, bool):
            continue
        try:
            frac = float(raw_frac)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(frac):
            continue
        frac = max(0.0, min(1.0, frac))
        status = QuotaBucketStatus(
            bucket_id=bid,
            window=str(b.get("window", "")),
            remaining_fraction=frac,
            reset_time=_parse_iso_dt(b.get("reset_time")),
        )
        if bid == f"{prefix}-5h" or status.window == "5h":
            five_h = status
        elif bid == f"{prefix}-weekly" or status.window == "weekly":
            weekly = status
    return five_h, weekly


def parse_usage_payload(raw_stdout: str) -> QuotaSnapshot:
    now = datetime.now(UTC)
    text = (raw_stdout or "").strip()
    if not text:
        return QuotaSnapshot(captured_at=now, raw_available=False)
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end < start:
        return QuotaSnapshot(captured_at=now, raw_available=False)
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return QuotaSnapshot(captured_at=now, raw_available=False)

    if not isinstance(data, dict):
        return QuotaSnapshot(captured_at=now, raw_available=False)

    cmd = data.get("command")
    cmd_data = cmd.get("data") if isinstance(cmd, dict) else None
    groups = cmd_data.get("groups") if isinstance(cmd_data, dict) else None
    if not isinstance(groups, list):
        return QuotaSnapshot(captured_at=now, raw_available=False)

    gemini_group = next(
        (g for g in groups if isinstance(g, dict) and g.get("name") == "Gemini Models"),
        None,
    )
    tp_group = next(
        (
            g
            for g in groups
            if isinstance(g, dict) and g.get("name") == "Claude and GPT models"
        ),
        None,
    )
    five_h, weekly = _extract_group_buckets(gemini_group, prefix="gemini")
    tp_five_h, tp_weekly = _extract_group_buckets(tp_group, prefix="3p")

    return QuotaSnapshot(
        captured_at=now,
        five_hour=five_h,
        weekly=weekly,
        third_party_five_hour=tp_five_h,
        third_party_weekly=tp_weekly,
        raw_available=bool(five_h or weekly or tp_five_h or tp_weekly),
    )


def is_quota_exhaustion_error(detail: str | None) -> bool:
    if not detail:
        return False
    return bool(_QUOTA_ERR_RE.search(detail))


def interruptible_wait(
    wait_seconds: int,
    *,
    cancel_event: threading.Event | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    tick_seconds: float = 2.0,
) -> bool:
    """Sleep in short interruptible ticks. Returns True if completed, False if cancelled."""
    remaining = float(max(0, wait_seconds))
    while remaining > 0:
        if cancel_event and cancel_event.is_set():
            return False
        step = min(tick_seconds, remaining)
        try:
            sleep_fn(step)
        except KeyboardInterrupt:
            return False
        remaining -= step
    return True


class UltraQuotaGuard:
    """Zero-token Ultra quota inspector and floor policy evaluator."""

    def __init__(
        self,
        *,
        executable: str = "agy",
        floor_5h: float = 0.10,
        floor_weekly: float = 0.10,
        auto_wait_5h: bool = True,
        subprocess_runner: Callable[..., Any] | None = None,
    ) -> None:
        self.executable = executable
        self.floor_5h = floor_5h
        self.floor_weekly = floor_weekly
        self.auto_wait_5h = auto_wait_5h
        self._subprocess_runner = subprocess_runner or subprocess.run

    def probe(self, timeout_seconds: int = 15) -> QuotaSnapshot:
        """Execute `agy -p "/usage" --output-format json` without --disable-slash-commands."""
        argv = [self.executable, "-p", "/usage", "--output-format", "json"]
        try:
            res = self._subprocess_runner(
                argv,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_seconds,
                check=False,
            )
            return parse_usage_payload(getattr(res, "stdout", "") or "")
        except Exception:
            return QuotaSnapshot(raw_available=False)

    def evaluate(
        self,
        snapshot: QuotaSnapshot,
        *,
        now: datetime | None = None,
        model: str | None = None,
    ) -> QuotaDecision:
        if not snapshot.raw_available:
            return QuotaDecision(
                action="proceed",
                reason="quota buckets unavailable; proceeding with useG1Credits=false protection",
                snapshot=snapshot,
            )

        use_3p = is_third_party_model(model)
        label = "Ultra 3p" if use_3p else "Ultra"
        five_h_bucket = snapshot.third_party_five_hour if use_3p else snapshot.five_hour
        weekly_bucket = snapshot.third_party_weekly if use_3p else snapshot.weekly

        ref_now = now or datetime.now(UTC)
        if weekly_bucket and weekly_bucket.remaining_fraction <= self.floor_weekly:
            reset_iso = (
                weekly_bucket.reset_time.isoformat()
                if weekly_bucket.reset_time
                else "unknown"
            )
            return QuotaDecision(
                action="pause_weekly",
                error_code="quota_weekly_floor",
                reason=(
                    f"{label} weekly quota at {weekly_bucket.remaining_fraction:.1%} "
                    f"(<= floor {self.floor_weekly:.0%}); resets at {reset_iso}"
                ),
                reset_time=weekly_bucket.reset_time,
                snapshot=snapshot,
            )

        if five_h_bucket and five_h_bucket.remaining_fraction <= self.floor_5h:
            rt = five_h_bucket.reset_time
            if not self.auto_wait_5h:
                reset_iso = rt.isoformat() if rt else "unknown"
                return QuotaDecision(
                    action="pause_5h",
                    error_code="quota_5h_floor",
                    reason=(
                        f"{label} 5h quota at {five_h_bucket.remaining_fraction:.1%} "
                        f"(<= floor {self.floor_5h:.0%}); auto-wait disabled (resets at {reset_iso})"
                    ),
                    reset_time=rt,
                    snapshot=snapshot,
                )
            raw_delta = int((rt - ref_now).total_seconds()) + 30 if rt else 300
            wait_s = max(30, min(18_600, raw_delta))
            return QuotaDecision(
                action="wait_5h",
                error_code="quota_5h_floor",
                reason=(
                    f"{label} 5h quota at {five_h_bucket.remaining_fraction:.1%} "
                    f"(<= floor {self.floor_5h:.0%}); waiting {wait_s}s for reset"
                ),
                reset_time=rt,
                wait_seconds=wait_s,
                snapshot=snapshot,
            )

        return QuotaDecision(
            action="proceed",
            reason=f"{label} quota within safe headroom",
            snapshot=snapshot,
        )
