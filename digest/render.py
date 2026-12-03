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


# ------------------------------------------------------------------ Telegram
TELEGRAM_LIMIT = 4096
SAFE_LIMIT = 3900  # measured on the raw HTML, which is longer than the parsed text


def esc(text: str) -> str:
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def esc_attr(text: str) -> str:
    return esc(text).replace('"', "&quot;")


def telegram_story(n: int, s: Story) -> str:
    p = s.primary
    upd = "🔄 <b>Update:</b> " if s.is_update else ""
    more = f" +{s.source_count - 1} more" if s.source_count > 1 else ""
    why = f" · {esc(s.why_it_matters)}" if s.why_it_matters else ""
    return (f"<b>{n}. {upd}{esc(p.title)}</b>\n"
            f"<i>{esc(tag(s))}</i>{why}\n"
            f'<a href="{esc_attr(p.url)}">{esc(p.source)}</a>{esc(more)}')


def _pack(blocks: list[str], per_message: int, header: str = "") -> list[str]:
    """Group blocks into messages of at most `per_message` blocks, each under
    the Telegram cap. A message that would be too long is split further."""
    messages: list[str] = []
    current: list[str] = [header] if header else []
    count = 0
    for b in blocks:
        b = b if len(b) <= SAFE_LIMIT else b[:SAFE_LIMIT - 1] + "…"
        candidate = "\n\n".join(current + [b])
        if current and (count >= per_message or len(candidate) > SAFE_LIMIT):
            messages.append("\n\n".join(current))
            current, count = [], 0
        current.append(b)
        count += 1
    if current:
        messages.append("\n\n".join(current))
    return messages


def render_telegram(d: Digest, per_message: int = 5) -> list[str]:
    """D3: all stories in rank order, about five per message; the last message
    holds the worth-trying picks and the link to the full page."""
    if not d.stories:
        text = f"<b>AI Daily Digest · {pretty_date(d.date)}</b>\n\nA quiet day: nothing met the bar."
        if d.page_url:
            text += f'\n\n<a href="{esc_attr(d.page_url)}">Digest page</a>'
        return [text]
    header = f"<b>🗞 AI Daily Digest · {pretty_date(d.date)}</b>\n{len(d.stories)} stories"
    blocks = [telegram_story(n, s) for n, s in enumerate(d.stories, 1)]
    messages = _pack(blocks, per_message, header)
    tail = []
    if d.worth_trying:
        lines = ["<b>🧪 Worth trying</b>"]
        for w in d.worth_trying:
            lines.append(f'• <a href="{esc_attr(w.item.url)}">{esc(w.item.title)}</a>\n  {esc(w.what_to_try)}')
        tail.append("\n".join(lines))
    links = []
    if d.page_url:
        links.append(f'<a href="{esc_attr(d.page_url)}">Full digest page and archive</a>')
    note = []
    if d.collectors_failed:
        note.append(f"{d.collectors_failed} of {d.collectors_total} sources failed")
    if d.ranker and not d.ranker.startswith("gemini"):
        note.append(f"ranked by {d.ranker}")
    if links or note:
        tail.append("\n".join(links + ([f"<i>{esc(' · '.join(note))}</i>"] if note else [])))
    if tail:
        messages += _pack(tail, 10)
    return messages


# ---------------------------------------------------------------------- HTML
PAGE_CSS = """
:root{--bg:#fbfaf7;--fg:#1d1d1b;--muted:#6b6a65;--line:#e6e3dc;--accent:#2f5d50;--chip:#eef1ec}
@media (prefers-color-scheme:dark){:root{--bg:#161615;--fg:#ecebe6;--muted:#9c9a92;--line:#2c2b29;--accent:#8cc5b2;--chip:#232a26}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
main{max-width:760px;margin:0 auto;padding:32px 20px 64px}
header h1{font-size:1.6rem;margin:0 0 4px;letter-spacing:-.01em}
header p{margin:0;color:var(--muted)}
nav{margin:14px 0 8px;font-size:.92rem}
a{color:var(--accent)}
h2{font-size:1.05rem;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);margin:36px 0 8px;border-bottom:1px solid var(--line);padding-bottom:6px}
ol.stories{list-style:none;padding:0;margin:0;counter-reset:s}
ol.stories li{counter-increment:s;padding:16px 0 16px 44px;border-bottom:1px solid var(--line);position:relative}
ol.stories li::before{content:counter(s);position:absolute;left:0;top:16px;width:30px;text-align:right;color:var(--muted);font-variant-numeric:tabular-nums;font-weight:600}
.title{font-weight:600;font-size:1.05rem;text-decoration:none;color:var(--fg)}
.title:hover{text-decoration:underline}
.why{margin:4px 0}
.meta{color:var(--muted);font-size:.86rem}
.chip{display:inline-block;background:var(--chip);color:var(--accent);border-radius:999px;padding:1px 9px;font-size:.78rem;font-weight:600;margin-right:6px}
.upd{background:#f6e7c8;color:#7a5200}
ul.try{padding-left:20px}ul.try li{margin:10px 0}
footer{margin-top:40px;color:var(--muted);font-size:.85rem;border-top:1px solid var(--line);padding-top:12px}
ul.archive{list-style:none;padding:0}ul.archive li{padding:6px 0;border-bottom:1px solid var(--line)}
.count{color:var(--muted);font-size:.86rem;margin-left:8px}
"""


def page(title: str, body: str, description: str = "", css_prefix: str = "") -> str:
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title>
<meta name="description" content="{esc_attr(description)}">
<meta name="robots" content="noindex">
<link rel="stylesheet" href="{css_prefix}style.css">
</head><body><main>
{body}
</main></body></html>
"""


def html_story(s: Story) -> str:
    p = s.primary
    upd = '<span class="chip upd">Update</span>' if s.is_update else ""
    count = f" · covered by {s.source_count} sources" if s.source_count > 1 else ""
    why = f'<p class="why">{esc(s.why_it_matters)}</p>' if s.why_it_matters else ""
    return (f'<li>{upd}<a class="title" href="{esc_attr(p.url)}" rel="noopener">{esc(p.title)}</a>'
            f'{why}'
            f'<div class="meta"><span class="chip">{esc(tag(s))}</span>{esc(p.source)}'
            f'{esc(count)} · {esc(local_time(p.effective_time))}</div></li>')


def render_page(d: Digest) -> str:
    stories = "\n".join(html_story(s) for s in d.stories) or "<li>A quiet day: nothing met the bar.</li>"
    picks = ""
    if d.worth_trying:
        picks = "<h2>Worth trying</h2><ul class=\"try\">" + "".join(
            f'<li><a href="{esc_attr(w.item.url)}" rel="noopener">{esc(w.item.title)}</a>'
            f'<div>{esc(w.what_to_try)}</div></li>' for w in d.worth_trying) + "</ul>"
    notes = []
    if d.failed_sources:
        notes.append("Failed this run: " + ", ".join(d.failed_sources))
    if d.unhealthy_sources:
        notes.append("Failing three or more runs in a row: " + ", ".join(d.unhealthy_sources))
    body = f"""<header><h1>AI Daily Digest</h1><p>{esc(pretty_date(d.date))} · {len(d.stories)} stories</p></header>
<nav><a href="index.html">← Archive</a></nav>
<h2>Top stories</h2>
<ol class="stories">
{stories}
</ol>
{picks}
<footer><p>{esc(footer_text(d))}</p>{''.join(f'<p>{esc(n)}</p>' for n in notes)}
<p>Each item links to its original source. Summaries are generated from collected headlines and snippets.</p></footer>"""
    return page(f"AI Daily Digest · {d.date}", body, f"AI Daily Digest for {d.date}")


def render_index(daily: list[tuple[str, int]], weekly: list[tuple[str, str]]) -> str:
    days = "".join(f'<li><a href="{dt}.html">{esc(pretty_date(dt))}</a><span class="count">{n} stories</span></li>'
                   for dt, n in daily) or "<li>No digests yet.</li>"
    weeks = ""
    if weekly:
        weeks = "<h2>Weekly rollups</h2><ul class=\"archive\">" + "".join(
            f'<li><a href="weekly/{wk}.html">{esc(label)}</a></li>' for wk, label in weekly) + "</ul>"
    body = f"""<header><h1>AI Daily Digest</h1><p>The day's most important AI developments, every morning at 8:30 IST.</p></header>
{weeks}
<h2>Daily digests</h2><ul class="archive">{days}</ul>"""
    return page("AI Daily Digest · Archive", body, "AI Daily Digest archive")
