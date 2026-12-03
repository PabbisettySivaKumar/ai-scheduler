"""Turning a Digest into text: console output, Telegram messages, HTML pages."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from .models import FOCUS_LABELS, Digest, Story

IST = ZoneInfo("Asia/Kolkata")


def local_time(dt: datetime | None, tz=IST) -> str:
    if not dt:
        return ""
    return dt.astimezone(tz).strftime("%d %b, %H:%M IST")


def pretty_date(date: str) -> str:
    return datetime.fromisoformat(date).strftime("%a %d %b %Y")


def tag(s: Story) -> str:
    return FOCUS_LABELS.get(s.focus_area, s.focus_area)


def footer_text(d: Digest) -> str:
    parts = [
        f"Run at {local_time(d.run_at)}",
        f"{d.items_collected} items collected, {d.items_after_filter} after filtering",
        f"{d.collectors_failed} of {d.collectors_total} collectors failed",
    ]
    if d.ranker and not d.ranker.startswith("gemini"):
        parts.append(f"ranked by {d.ranker}")
    return " · ".join(parts)


def render_console(d: Digest) -> str:
    lines = [f"AI Daily Digest · {pretty_date(d.date)} · {len(d.stories)} stories", "=" * 72]
    for n, s in enumerate(d.stories, 1):
        p = s.primary
        upd = "[Update] " if s.is_update else ""
        more = f" (+{s.source_count - 1} sources)" if s.source_count > 1 else ""
        lines += [
            f"{n:>2}. {upd}{p.title}  [{tag(s)}]  score {s.score:.0f}",
            f"    {s.why_it_matters}",
            f"    {p.source}{more} · {local_time(p.effective_time)} · {p.url}",
        ]
    if d.worth_trying:
        lines += ["", "Worth trying", "-" * 72]
        for w in d.worth_trying:
            lines += [f" - {w.item.title}", f"   {w.what_to_try}", f"   {w.item.url}"]
    lines += ["", footer_text(d)]
    if d.failed_sources:
        lines.append("Failed: " + ", ".join(d.failed_sources))
    if d.unhealthy_sources:
        lines.append("Failing 3+ runs in a row: " + ", ".join(d.unhealthy_sources))
    if d.page_url:
        lines.append(f"Full digest: {d.page_url}")
    return "\n".join(lines)
