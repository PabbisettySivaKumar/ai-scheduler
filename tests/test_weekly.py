"""Weekly rollup (W1), Update labelling (F4) and ranking tuning."""
import json
from datetime import timedelta

import httpx
from conftest import NOW, gemini_response, make_item

from digest.models import Digest, Story, WorthTrying
from digest.normalize import normalize_url, url_hash
from digest.render import render_page, render_telegram
from digest.weekly import (build_weekly, record_weekly, render_weekly_page,
                           render_weekly_telegram, select_week, week_label)

AREAS = ["models", "research", "devtools", "mcp", "agents", "india", "fintech"]


def _story(sid, title, url, area, score, is_update=False):
    it = make_item(title, url, focus=area)
    it.url_hash, it.norm_url = url_hash(url), normalize_url(url)
    return Story(id=sid, primary=it, items=[it], focus_area=area, score=score,
                 why_it_matters=f"why {title}", is_update=is_update)


def fill_week(history):
    """Seven daily digests with three stories each and one pick a day."""
    sid = 0
    for d in range(7):
        date = (NOW - timedelta(days=6 - d)).date().isoformat()
        stories = []
        for k in range(3):
            area = AREAS[(d + k) % 7]
            stories.append(_story(sid, f"{area} news zeta{sid} omega{sid} kappa{sid}", f"https://s.com/{sid}",
                                  area, score=50 + d * 3 + k * 10))
            sid += 1
        picks = [WorthTrying(stories[0].id, stories[0].primary, f"try {d}")]
        history.record_sent(Digest(date=date, run_at=NOW, stories=stories, worth_trying=picks,
                                   items_collected=0, items_after_filter=0, collectors_total=0,
                                   collectors_failed=0))
    return sid


def test_week_label():
    assert week_label("2026-12-06") == "2026-W49"


def test_select_week_top10_grouped(history):
    fill_week(history)
    end = NOW.date()
    top, picks, days = select_week(history, (end - timedelta(days=6)).isoformat(), end.isoformat(), 10, 5)
    assert len(top) == 10
    assert [e.score for e in top] == sorted([e.score for e in top], reverse=True)
    assert len(picks) == 5 and len(days) == 7


def test_update_and_original_not_both_in_week(history):
    a = _story(1, "OpenAI releases GPT-9 model for developers", "https://a.com/1", "models", 95)
    b = _story(2, "OpenAI releases GPT-9 model for developers worldwide", "https://b.com/2", "models", 90, True)
    for date, s in (("2026-12-01", a), ("2026-12-02", b)):
        history.record_sent(Digest(date=date, run_at=NOW, stories=[s], worth_trying=[], items_collected=0,
                                   items_after_filter=0, collectors_total=0, collectors_failed=0))
    top, _, _ = select_week(history, "2026-11-28", "2026-12-04", 10, 5)
    assert len(top) == 1 and top[0].url == "https://a.com/1"


def test_build_and_render_weekly(history, settings):
    fill_week(history)
    w = build_weekly(settings, history, now=NOW, include_tier3=False)
    w.page_url = "https://me.github.io/d/weekly/2026-W49.html"
    groups = w.grouped()
    assert [a for a, _ in groups] == [a for a in AREAS if a in {e.focus_area for e in w.top}]
    msgs = render_weekly_telegram(w, "https://me.github.io/d")
    joined = "\n".join(msgs)
    assert "AI Weekly Rollup" in msgs[0]
    assert joined.count('<a href="https://s.com/') >= 10
    assert "Best worth trying" in joined and "Daily digests" in joined and "Weekly page" in joined
    assert all(len(m) < 4096 for m in msgs)
    html = render_weekly_page(w)
    assert 'href="../style.css"' in html and html.count('class="title"') == 10
    assert '../2026-12-04.html' in html


def test_tier3_section_and_no_repeat(history, settings, client, monkeypatch):
    """Tier 3 sources are collected for the rollup and recorded as sent."""
    from digest.models import Source
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    src = Source(name="Podcast", type="rss", url="https://openai.com/news/rss.xml", focus_area="general", tier=3)
    monkeypatch.setattr("digest.weekly.load_sources", lambda: [src])
    import feedparser
    from conftest import fixture
    newest = max(feedparser.parse(fixture("openai_rss.xml")).entries, key=lambda e: e.published_parsed)
    from calendar import timegm
    from datetime import datetime, timezone
    now = datetime.fromtimestamp(timegm(newest.published_parsed), tz=timezone.utc) + timedelta(hours=1)
    w = build_weekly(settings, history, now=now, client=client)
    assert w.tier3 and all(e.source == "Podcast" for e in w.tier3)
    record_weekly(history, w)
    again = build_weekly(settings, history, now=now, client=client)
    assert {e.url for e in again.tier3}.isdisjoint({e.url for e in w.tier3})


def test_update_label_rendered():
    s = _story(1, "Model X gets a new version", "https://u.com/1", "models", 80, is_update=True)
    d = Digest(date="2026-12-04", run_at=NOW, stories=[s], worth_trying=[], items_collected=1,
               items_after_filter=1, collectors_total=1, collectors_failed=0)
    assert "Update:" in render_telegram(d)[0]
    assert 'class="chip upd">Update' in render_page(d)


def test_update_kept_when_llm_says_so(settings, monkeypatch):
    from digest.rank import rank
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    s = _story(7, "Model X 2.0 released", "https://u.com/7", "models", 0)
    s.possible_repeat_of = "Model X released"
    reply = {"stories": [{"id": 7, "score": 80, "focus_area": "models", "why_it_matters": "new version",
                          "is_update": True}], "worth_trying": []}
    with httpx.Client(transport=httpx.MockTransport(lambda r: gemini_response(reply))) as c:
        out = rank([s], settings, NOW, client=c)
    assert out.stories and out.stories[0].is_update


def test_editor_notes_reach_the_prompt(settings, monkeypatch):
    from digest.rank import rank
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    settings.raw["ranking"]["editor_notes"] = "- Fewer arXiv papers, please."
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return gemini_response({"stories": [], "worth_trying": []})

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        rank([_story(1, "A story about things", "https://x.com/1", "models", 0)], settings, NOW, client=c)
    system = bodies[0]["systemInstruction"]["parts"][0]["text"]
    assert "Fewer arXiv papers, please." in system
    assert "Add nothing from your own" in system  # R5 rule present


# ------------------------------------------------------- Sunday edition
def test_sunday_edition_html(history, settings):
    from digest.newspaper import render_sunday_html
    from digest.weekly import WeeklyEntry
    fill_week(history)
    w = build_weekly(settings, history, now=NOW, include_tier3=False)
    w.tier3 = [WeeklyEntry(title="A benchmark <report>", url="https://b.org/1", source="Bench",
                           focus_area="research", score=70, why="Long read.", date=w.end)]
    html = render_sunday_html(w, title="The AI Daily", edition=3, base_url="https://me.github.io/d")
    assert "Sunday<br>edition" in html and "No. 3" in html and "The week in AI" in html
    assert "Story of the week" in html and w.top[0].title in html
    assert html.count('class="rank"') == len(w.top) - 1                # numbered 2..10
    assert "Worth trying this week" in html and "try 6" in html
    assert "A benchmark &lt;report&gt;" in html
    assert 'href="https://me.github.io/d/2026-12-04.html"' in html      # daily editions


def test_sunday_edition_resent_from_history(history, settings):
    from digest.weekly import tier3_from_history, WeeklyEntry
    fill_week(history)
    w = build_weekly(settings, history, now=NOW, include_tier3=False)
    w.tier3 = [WeeklyEntry(title="Long read", url="https://b.org/2", source="Bench", focus_area="research",
                           score=60, why="w", date=w.end, url_hash="t3hash")]
    record_weekly(history, w)
    assert [e.title for e in tier3_from_history(history, w.end)] == ["Long read"]


def test_sunday_edition_pdf_builds(history, settings, tmp_path):
    import pytest
    try:
        import weasyprint  # noqa: F401
    except (ImportError, OSError):
        pytest.skip("WeasyPrint or Pango not installed")
    from digest.newspaper import build_sunday
    fill_week(history)
    w = build_weekly(settings, history, now=NOW, include_tier3=False)
    path = build_sunday(w, tmp_path, edition=1)
    assert path.name == f"the-ai-daily-sunday-{w.end}.pdf" and path.read_bytes().startswith(b"%PDF")
