"""Normalisation, filtering, merging, history and ranking."""
from datetime import timedelta

import httpx
from conftest import NOW, gemini_response, make_item

from digest.filtering import cluster, filter_items, flag_possible_repeats, prepare
from digest.models import Digest, Story
from digest.normalize import normalize_url, url_hash
from digest.rank import apply_coverage, rank

SINCE = NOW - timedelta(hours=24)


# ---------------------------------------------------------------- F2 URLs
def test_normalize_strips_tracking():
    a = "https://www.Example.com/post/?utm_source=x&utm_medium=y&id=3#frag"
    b = "http://example.com/post?id=3"
    assert normalize_url(a) == normalize_url(b) == "https://example.com/post?id=3"
    assert url_hash(a) == url_hash(b)


def test_normalize_arxiv_versions():
    assert normalize_url("https://arxiv.org/abs/2612.01234v2") == normalize_url("http://arxiv.org/pdf/2612.01234")


# ---------------------------------------------------------- F1 freshness
def test_freshness_and_first_seen(history):
    items = [
        make_item("Fresh", "https://a.com/1", hours_ago=2),
        make_item("Old", "https://a.com/2", hours_ago=30),
        make_item("Undated", "https://a.com/3", hours_ago=None),
    ]
    prepared = prepare(items, history, NOW)
    kept = filter_items(prepared, history, now=NOW, since=SINCE, baseline_sources=set())
    assert {i.title for i in kept} == {"Fresh", "Undated"}
    # The next day the undated item keeps its first-seen time and is stale.
    later = NOW + timedelta(hours=25)
    again = prepare([make_item("Undated", "https://a.com/3", hours_ago=None)], history, later)
    assert filter_items(again, history, now=later, since=later - timedelta(hours=24), baseline_sources=set()) == []


def test_baseline_source_drops_undated(history):
    items = [make_item("Undated", "https://a.com/9", hours_ago=None, collector="new")]
    prepared = prepare(items, history, NOW)
    assert filter_items(prepared, history, now=NOW, since=SINCE, baseline_sources={"new"}) == []


# ------------------------------------------------------------ F3 merging
def test_cluster_merges_same_story_across_outlets():
    items = [
        make_item("Anthropic to set up AI lab in India", "https://news.google.com/a", source="Times of India", tier=2),
        make_item("Anthropic to set up an AI lab in India, says CEO", "https://b.com/x", source="Mint", tier=2),
        make_item("Anthropic will set up AI lab in India", "https://anthropic.com/news/india", source="Anthropic", tier=1),
        make_item("vLLM v0.9.1 released", "https://github.com/vllm/1", source="GitHub"),
    ]
    for i in items:
        i.norm_url = normalize_url(i.url)
        i.url_hash = url_hash(i.url)
    stories = cluster(items)
    assert len(stories) == 2
    big = max(stories, key=lambda s: s.source_count)
    assert big.source_count == 3
    assert big.primary.source == "Anthropic"  # the primary source keeps the link


def test_cluster_merges_same_url_from_two_sources(history):
    items = [
        make_item("OpenAI ships X", "https://openai.com/index/x", source="OpenAI News"),
        make_item("OpenAI ships X (HN)", "https://openai.com/index/x?utm_source=hn", source="Hacker News", tier=2),
    ]
    stories = cluster(prepare(items, history, NOW))
    assert len(stories) == 1 and stories[0].source_count == 2


def test_releases_of_same_repo_not_merged():
    items = [make_item("vllm v0.9.1", "https://g.com/1", source="GitHub", collector="r"),
             make_item("vllm v0.9.2", "https://g.com/2", source="GitHub", collector="r")]
    for i in items:
        i.url_hash = url_hash(i.url)
    assert len(cluster(items)) == 2


# ---------------------------------------------------- H1 / F2 no repeats
def _digest(stories, date="2026-12-04"):
    return Digest(date=date, run_at=NOW, stories=stories, worth_trying=[], items_collected=0,
                  items_after_filter=0, collectors_total=0, collectors_failed=0)


def test_sent_items_never_repeat(history):
    items = prepare([make_item("Story A", "https://a.com/a"), make_item("Story B", "https://b.com/b")], history, NOW)
    stories = cluster(items)
    history.record_sent(_digest(stories[:1]))
    kept = filter_items(prepare([make_item("Story A", "https://a.com/a?utm_source=z")], history, NOW),
                        history, now=NOW, since=SINCE, baseline_sources=set())
    assert kept == []


def test_possible_repeat_flagged(history):
    items = prepare([make_item("OpenAI releases GPT-9 model for developers", "https://a.com/a")], history, NOW)
    history.record_sent(_digest(cluster(items), date="2026-12-03"))
    new = prepare([make_item("OpenAI releases GPT-9 model for developers worldwide", "https://c.com/c")], history, NOW)
    stories = cluster(new)
    flag_possible_repeats(stories, history, "2026-12-04")
    assert stories[0].possible_repeat_of


# --------------------------------------------------------------- Ranking
def _stories(n, area="models"):
    out = []
    for k in range(n):
        it = make_item(f"Story number {k} about thing{k}", f"https://x.com/{k}", focus=area, collector=f"c{k}")
        it.url_hash = url_hash(it.url)
        it.norm_url = normalize_url(it.url)
        out.append(Story(id=k, primary=it, items=[it], focus_area=area))
    return out


def test_rank_with_gemini(settings, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    stories = _stories(30)
    stories[29].primary.focus_area = stories[29].focus_area = "fintech"
    stories[5].possible_repeat_of = "an older headline"
    reply = {
        "stories": [{"id": k, "score": 90 - k, "focus_area": "models",
                     "why_it_matters": f"reason {k}", "is_update": False} for k in range(28)]
        + [{"id": 29, "score": 45, "focus_area": "fintech", "why_it_matters": "fin", "is_update": False},
           {"id": 999, "score": 99, "focus_area": "models", "why_it_matters": "hallucinated id", "is_update": False}],
        "worth_trying": [{"id": 3, "what_to_try": "Run it locally"}, {"id": 3, "what_to_try": "dup"}],
    }
    seen = {}

    def handler(request):
        seen["key"] = request.headers.get("x-goog-api-key")
        seen["body"] = request.read().decode()
        return gemini_response(reply)

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        result = rank(stories, settings, NOW, client=c)
    assert seen["key"] == "test-key" and "responseSchema" in seen["body"]
    assert len(result.stories) == 25                      # R2 cap
    ids = [s.id for s in result.stories]
    assert 999 not in ids                                 # unknown ids ignored
    assert 5 not in ids                                   # repeat without update dropped
    assert 29 in ids                                      # R6 coverage for fintech
    assert [s.score for s in result.stories] == sorted([s.score for s in result.stories], reverse=True)
    assert len(result.worth_trying) == 1 and result.worth_trying[0].what_to_try == "Run it locally"
    assert result.ranker.startswith("gemini")


def test_rank_never_pads(settings, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    stories = _stories(10)
    reply = {"stories": [{"id": k, "score": 80 if k < 3 else 10, "focus_area": "models",
                          "why_it_matters": "x", "is_update": False} for k in range(10)], "worth_trying": []}
    with httpx.Client(transport=httpx.MockTransport(lambda r: gemini_response(reply))) as c:
        result = rank(stories, settings, NOW, client=c)
    assert len(result.stories) == 3


def test_rank_falls_back_without_key(settings, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    result = rank(_stories(5), settings, NOW)
    assert result.ranker.startswith("heuristic") and len(result.stories) == 5


def test_rank_falls_back_on_llm_error(settings, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setattr("digest.rank.time.sleep", lambda s: None)
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500))) as c:
        result = rank(_stories(5), settings, NOW, client=c)
    assert result.ranker.startswith("heuristic")


def test_coverage_swaps_out_overrepresented_area():
    chosen = _stories(3, "models")
    for s, sc in zip(chosen, (90, 80, 70)):
        s.score = sc
    india = _stories(1, "india")[0]
    india.id, india.score = 50, 50
    out = apply_coverage(chosen, chosen + [india], top_n=3, min_score=40)
    assert [s.focus_area for s in out].count("india") == 1 and len(out) == 3


def test_old_history_file_is_migrated(tmp_path):
    """A history file from before runs.delivered_at existed must still work."""
    import sqlite3
    from digest.history import History
    path = tmp_path / "old.sqlite"
    db = sqlite3.connect(path)
    db.executescript("""CREATE TABLE runs (run_at TEXT PRIMARY KEY, kind TEXT NOT NULL DEFAULT 'daily',
        digest_date TEXT, items_collected INTEGER, items_after_filter INTEGER, collectors_failed INTEGER,
        delivered INTEGER DEFAULT 0, ranker TEXT, error TEXT);""")
    db.close()
    h = History(path)
    h.record_run(run_at=NOW, kind="daily", digest_date="2026-12-04", items_collected=1,
                 items_after_filter=1, collectors_failed=0, delivered=True)
    assert h.already_delivered("2026-12-04")
    h.close()


def test_fallback_reason_is_reported(settings, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "bad")
    reply = httpx.Response(400, json={"error": {"message": "API key not valid. Please pass a valid API key."}})
    with httpx.Client(transport=httpx.MockTransport(lambda r: reply)) as c:
        out = rank(_stories(3), settings, NOW, client=c)
    assert out.ranker.startswith("heuristic") and "API key not valid" in out.ranker


def _ok_reply(ids):
    return {"stories": [{"id": k, "score": 80, "focus_area": "models", "why_it_matters": "w",
                         "is_update": False} for k in ids], "worth_trying": []}


def test_overload_retried_until_it_clears(settings, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    waits = []
    monkeypatch.setattr("digest.rank.time.sleep", waits.append)
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) <= 3:
            return httpx.Response(503, json={"error": {"message": "high demand"}})
        return gemini_response(_ok_reply([0, 1]))

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        out = rank(_stories(2), settings, NOW, client=c)
    assert out.ranker.startswith("gemini") and waits == [15, 30, 60]


def test_busy_model_falls_back_to_backup(settings, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setattr("digest.rank.time.sleep", lambda s: None)
    settings.raw["ranking"]["fallback_models"] = ["backup-model"]

    def handler(request):
        if "backup-model" in str(request.url):
            return gemini_response(_ok_reply([0]))
        return httpx.Response(503, json={"error": {"message": "high demand"}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        out = rank(_stories(2), settings, NOW, client=c)
    assert out.ranker == "gemini:backup-model"


def test_backup_not_tried_for_non_overload_errors(settings, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    settings.raw["ranking"]["fallback_models"] = ["backup-model"]
    urls = []

    def handler(request):
        urls.append(str(request.url))
        return httpx.Response(402, json={"error": {"message": "credits depleted"}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        out = rank(_stories(2), settings, NOW, client=c)
    assert len(urls) == 1 and "credits depleted" in out.ranker


def test_heuristic_caps_each_source(settings, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    stories = _stories(12)
    for s in stories[:10]:
        s.primary.collector = "Paper list"
    out = rank(stories, settings, NOW)
    assert sum(s.primary.collector == "Paper list" for s in out.stories) == 3


def test_unknown_backup_skipped_for_next_one(settings, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setattr("digest.rank.time.sleep", lambda s: None)
    settings.raw["ranking"]["fallback_models"] = ["retired-model", "backup-model"]

    def handler(request):
        if "retired-model" in str(request.url):
            return httpx.Response(404, json={"error": {"message": "model not found"}})
        if "backup-model" in str(request.url):
            return gemini_response(_ok_reply([0]))
        return httpx.Response(503, json={"error": {"message": "high demand"}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        out = rank(_stories(2), settings, NOW, client=c)
    assert out.ranker == "gemini:backup-model"


def test_prompt_asks_for_full_list(settings, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    prompts = []

    def handler(request):
        import json
        prompts.append(json.loads(request.content)["systemInstruction"]["parts"][0]["text"])
        return gemini_response(_ok_reply([0]))

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        rank(_stories(2), settings, NOW, client=c)
    assert "Return your 40 best stories" in prompts[0] and "under 40" in prompts[0]


# ------------------------------------------------- late scheduled runs
def _delivered(history, at):
    history.record_run(run_at=at, kind="daily", digest_date=at.date().isoformat(), items_collected=1,
                       items_after_filter=1, collectors_failed=0, delivered=True)


def test_window_covers_gap_since_last_run(settings, history):
    from digest.pipeline import collection_since
    assert collection_since(settings, history, NOW) == NOW - timedelta(hours=24)  # no history
    _delivered(history, NOW - timedelta(hours=26))
    assert collection_since(settings, history, NOW) == NOW - timedelta(hours=26)


def test_window_not_shortened_or_unbounded(settings, history):
    from digest.pipeline import collection_since
    _delivered(history, NOW - timedelta(hours=20))  # runs closer than 24 h: keep 24 h
    assert collection_since(settings, history, NOW) == NOW - timedelta(hours=24)
    h2 = type(history)(":memory:")
    _delivered(h2, NOW - timedelta(days=5))  # long outage: capped at 48 h
    assert collection_since(settings, h2, NOW) == NOW - timedelta(hours=48)
    h2.close()


def test_too_early_to_send(settings):
    from datetime import datetime, timezone
    from digest.__main__ import too_early
    # 00:30 IST = 19:00 UTC the day before; 08:00 IST = 02:30 UTC.
    assert too_early(settings, datetime(2026, 12, 14, 19, 0, tzinfo=timezone.utc))
    assert not too_early(settings, datetime(2026, 12, 15, 2, 30, tzinfo=timezone.utc))
    assert not too_early(settings, datetime(2026, 12, 15, 17, 0, tzinfo=timezone.utc))


def test_stale_sources_forgotten(history):
    from conftest import make_source
    from digest.models import CollectorResult
    history.update_source_status([CollectorResult(make_source(name="Old"), [], None)], NOW)
    history.update_source_status([CollectorResult(make_source(name="New"), [], None)], NOW)
    assert history.forget_sources({"New"}) == 1
    assert [r["source"] for r in history.db.execute("SELECT source FROM source_status")] == ["New"]
