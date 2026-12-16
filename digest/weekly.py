"""Sunday rollup (W1): the week's top 10 from the history, grouped by focus
area, the week's best worth-trying picks, links to each day's digest, and a
short section from the tier 3 sources (benchmarks, proceedings, podcasts)."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .collectors import run_collectors
from .config import Settings, load_sources
from .filtering import cluster, filter_items, prepare
from .history import History
from .models import FOCUS_AREAS, FOCUS_LABELS
from .normalize import title_tokens
from .rank import rank
from .render import esc, esc_attr, local_time, page, pretty_date, _pack

log = logging.getLogger(__name__)


@dataclass
class WeeklyEntry:
    title: str
    url: str
    source: str
    focus_area: str
    score: float
    why: str
    date: str
    source_count: int = 1
    url_hash: str = ""
    summary: str = ""


@dataclass
class Weekly:
    week: str            # e.g. 2026-W49
    start: str
    end: str
    top: list[WeeklyEntry]
    picks: list[tuple[WeeklyEntry, str]]
    days: list[str]      # digest dates with a page
    tier3: list[WeeklyEntry] = field(default_factory=list)
    page_url: str = ""
    run_at: datetime | None = None

    def grouped(self) -> list[tuple[str, list[WeeklyEntry]]]:
        order = list(FOCUS_AREAS) + ["general"]
        groups = []
        for area in order:
            members = [e for e in self.top if e.focus_area == area]
            if members:
                groups.append((area, members))
        return groups


def week_label(date: str) -> str:
    y, w, _ = datetime.fromisoformat(date).isocalendar()
    return f"{y}-W{w:02d}"


def _entry(row) -> WeeklyEntry:
    return WeeklyEntry(title=row["title"] or "", url=row["url"] or "", source=row["source"] or "",
                       focus_area=row["focus_area"] or "general", score=row["score"] or 0,
                       why=row["why_it_matters"] or "", date=row["digest_date"],
                       source_count=row["source_count"] or 1, url_hash=row["url_hash"],
                       summary=(row["summary"] if "summary" in row.keys() else None) or "")


def select_week(history: History, start: str, end: str, top_n: int, picks_max: int):
    rows = history.sent_between(start, end)
    ranked = sorted((r for r in rows if r["rank"] is not None),
                    key=lambda r: (r["score"] or 0, r["source_count"] or 1, -(r["rank"] or 99)),
                    reverse=True)
    top: list[WeeklyEntry] = []
    seen_tokens: list[set[str]] = []
    for r in ranked:
        e = _entry(r)
        toks = title_tokens(e.title)
        # An "Update" and its original can both be in the week: keep one.
        if any(len(toks & t) >= 3 and len(toks & t) / max(1, len(toks | t)) >= 0.5 for t in seen_tokens):
            continue
        seen_tokens.append(toks)
        top.append(e)
        if len(top) >= top_n:
            break
    pick_rows = sorted((r for r in rows if r["worth_trying"]),
                       key=lambda r: (r["score"] is not None, r["score"] or 0), reverse=True)
    picks, seen = [], set()
    for r in pick_rows:
        if r["url_hash"] in seen:
            continue
        seen.add(r["url_hash"])
        picks.append((_entry(r), r["worth_trying"]))
        if len(picks) >= picks_max:
            break
    days = sorted({r["digest_date"] for r in rows if r["rank"] is not None})
    return top, picks, days


def tier3_section(settings: Settings, history: History, now: datetime, limit: int,
                  window_days: int, client=None, llm_client=None) -> list[WeeklyEntry]:
    """Tier 3 sources are checked once a week for the rollup."""
    sources = [s for s in load_sources() if s.tier == 3 and s.enabled]
    if not sources or limit <= 0:
        return []
    since = now - timedelta(days=window_days)
    results = run_collectors(sources, now=now, since=since, settings=settings, client=client)
    history.update_source_status(results, now, int(settings.get("health.failure_streak_alert", 3)))
    items = prepare([i for r in results for i in r.items], history, now)
    fresh = filter_items(items, history, now=now, since=since, baseline_sources=set())
    stories = cluster(fresh)
    if not stories:
        return []
    ranked = rank(stories, settings, now, client=llm_client, top_n=limit, worth_max=0)
    out = []
    for s in ranked.stories[:limit]:
        p = s.primary
        out.append(WeeklyEntry(title=p.title, url=p.url, source=p.source, focus_area=s.focus_area,
                               score=s.score, why=s.why_it_matters,
                               date=(p.effective_time or now).date().isoformat(), url_hash=p.url_hash))
    return out


def tier3_from_history(history: History, end: str) -> list[WeeklyEntry]:
    """The tier 3 items a delivered rollup recorded (see record_weekly)."""
    return [_entry(r) for r in history.db.execute(
        "SELECT * FROM sent WHERE digest_date=? AND rank IS NULL AND worth_trying IS NULL"
        " AND title IS NOT NULL ORDER BY score DESC", (end,))]


def build_weekly(settings: Settings, history: History, *, now: datetime | None = None,
                 client=None, llm_client=None, include_tier3: bool = True) -> Weekly:
    now = now or datetime.now(timezone.utc)
    tz = ZoneInfo(settings.get("timezone", "Asia/Kolkata"))
    end = now.astimezone(tz).date()
    start = end - timedelta(days=6)
    top, picks, days = select_week(history, start.isoformat(), end.isoformat(),
                                   int(settings.get("weekly.top_n", 10)),
                                   int(settings.get("weekly.worth_trying_max", 5)))
    tier3 = []
    if include_tier3:
        try:
            tier3 = tier3_section(settings, history, now, int(settings.get("weekly.tier3_max", 5)),
                                  int(settings.get("weekly.tier3_window_days", 7)), client, llm_client)
        except Exception as e:  # the rollup still goes out without this section
            log.error("tier 3 section failed: %s", e)
    return Weekly(week=week_label(end.isoformat()), start=start.isoformat(), end=end.isoformat(),
                  top=top, picks=picks, days=days, tier3=tier3, run_at=now)


def record_weekly(history: History, w: Weekly):
    """Tier 3 items count as sent so they never repeat."""
    history.db.executemany(
        "INSERT OR REPLACE INTO sent (url_hash, digest_date, rank, score, why_it_matters, worth_trying,"
        " title, url, source, focus_area, source_count, is_update) VALUES (?,?,?,?,?,?,?,?,?,?,?,0)",
        [(e.url_hash, w.end, None, e.score, e.why, None, e.title, e.url, e.source, e.focus_area, 1)
         for e in w.tier3 if e.url_hash])
    history.db.commit()


# --------------------------------------------------------------- rendering
def _range(w: Weekly) -> str:
    a, b = datetime.fromisoformat(w.start), datetime.fromisoformat(w.end)
    return f"{a.strftime('%d %b')} – {b.strftime('%d %b %Y')}"


def render_weekly_telegram(w: Weekly, base_url: str = "") -> list[str]:
    header = f"<b>📅 AI Weekly Rollup · {_range(w)}</b>\nThe week's top {len(w.top)} stories by focus area"
    blocks = []
    n = 0
    for area, entries in w.grouped():
        lines = [f"<b>{esc(FOCUS_LABELS.get(area, area))}</b>"]
        for e in entries:
            n += 1
            lines.append(f'{n}. <a href="{esc_attr(e.url)}">{esc(e.title)}</a>'
                         + (f"\n   {esc(e.why)}" if e.why else ""))
        blocks.append("\n".join(lines))
    if not blocks:
        blocks.append("No stories were sent this week.")
    msgs = _pack(blocks, 4, header)
    tail = []
    if w.picks:
        tail.append("<b>🧪 Best worth trying</b>\n" + "\n".join(
            f'• <a href="{esc_attr(e.url)}">{esc(e.title)}</a>\n  {esc(why)}' for e, why in w.picks))
    if w.tier3:
        tail.append("<b>🎧 Benchmarks, research trackers and podcasts</b>\n" + "\n".join(
            f'• <a href="{esc_attr(e.url)}">{esc(e.title)}</a> · {esc(e.source)}' for e in w.tier3))
    if w.days and base_url:
        tail.append("<b>Daily digests</b>\n" + " · ".join(
            f'<a href="{esc_attr(base_url)}/{d}.html">{datetime.fromisoformat(d).strftime("%a %d")}</a>'
            for d in w.days))
    if w.page_url:
        tail.append(f'<a href="{esc_attr(w.page_url)}">Weekly page</a>')
    return msgs + (_pack(tail, 10) if tail else [])


def render_weekly_page(w: Weekly) -> str:
    sections = []
    for area, entries in w.grouped():
        items = "".join(
            f'<li><a class="title" href="{esc_attr(e.url)}" rel="noopener">{esc(e.title)}</a>'
            + (f'<p class="why">{esc(e.why)}</p>' if e.why else "")
            + f'<div class="meta">{esc(e.source)}'
            + (f" · covered by {e.source_count} sources" if e.source_count > 1 else "")
            + f' · <a href="../{e.date}.html">{esc(pretty_date(e.date))}</a></div></li>'
            for e in entries)
        sections.append(f"<h2>{esc(FOCUS_LABELS.get(area, area))}</h2><ol class=\"stories\">{items}</ol>")
    picks = ""
    if w.picks:
        picks = "<h2>Best worth trying</h2><ul class=\"try\">" + "".join(
            f'<li><a href="{esc_attr(e.url)}" rel="noopener">{esc(e.title)}</a><div>{esc(why)}</div></li>'
            for e, why in w.picks) + "</ul>"
    tier3 = ""
    if w.tier3:
        tier3 = "<h2>Benchmarks, research trackers and podcasts</h2><ul class=\"try\">" + "".join(
            f'<li><a href="{esc_attr(e.url)}" rel="noopener">{esc(e.title)}</a>'
            f'<div class="meta">{esc(e.source)}</div>' + (f"<div>{esc(e.why)}</div>" if e.why else "") + "</li>"
            for e in w.tier3) + "</ul>"
    days = "".join(f'<li><a href="../{d}.html">{esc(pretty_date(d))}</a></li>' for d in w.days)
    body = f"""<header><h1>AI Weekly Rollup</h1><p>{esc(_range(w))} · top {len(w.top)} stories</p></header>
<nav><a href="../index.html">← Archive</a></nav>
{''.join(sections) or '<p>No stories were sent this week.</p>'}
{picks}
{tier3}
<h2>Daily digests</h2><ul class="archive">{days or '<li>None this week.</li>'}</ul>
<footer><p>Built {esc(local_time(w.run_at))} from the digest history.</p></footer>"""
    return page(f"AI Weekly Rollup · {w.week}", body, f"AI Weekly Rollup {w.week}", css_prefix="../")
