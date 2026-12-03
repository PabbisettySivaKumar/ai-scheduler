"""Each collector type runs against a recorded sample response (maintainability NFR)."""
import re
from datetime import timedelta

from conftest import NOW, make_source

from digest.collectors import REGISTRY
from digest.collectors.base import run_collectors
from digest.models import Item


def _check_shape(items):
    assert items, "collector returned nothing"
    for i in items:
        assert isinstance(i, Item)
        assert i.title and i.url.startswith("http")
        assert i.published_at is None or i.published_at.tzinfo is not None
        assert len(i.snippet) <= 300


def run(type_, ctx, **kw):
    from digest.collectors import apis, feeds, scrape  # noqa: F401  (register)
    return REGISTRY[type_](make_source(type=type_, **kw), ctx)


def test_rss(ctx):
    items = run("rss", ctx, url="https://openai.com/news/rss.xml")
    _check_shape(items)
    assert all(i.published_at for i in items)


def test_rss_keyword_filter(ctx):
    items = run("rss", ctx, url="https://openai.com/news/rss.xml", keywords=["zzzz-no-match"])
    assert items == []


def test_arxiv_rss(ctx):
    items = run("arxiv", ctx, url="cs.AI", focus_area="research")
    _check_shape(items)
    assert all("arxiv.org/abs/" in i.url for i in items)
    assert not any(i.snippet.startswith("arXiv:") for i in items)


def test_github_releases(ctx):
    items = run("github_releases", ctx, url="ollama/ollama", skip_prereleases=False)
    _check_shape(items)
    assert all(i.source == "GitHub: ollama/ollama" for i in items)
    stable = run("github_releases", ctx, url="ollama/ollama")
    assert all("rc" not in i.url.rsplit("/", 1)[-1] for i in stable)


def test_google_news_splits_publisher(ctx):
    items = run("google_news", ctx, url="artificial intelligence India", focus_area="india")
    _check_shape(items)
    assert all(not i.title.endswith(f" - {i.source}") for i in items)
    assert any(i.source != "Test" for i in items)


def test_hf_papers_link_to_arxiv(ctx):
    ctx.now = NOW + timedelta(days=365)  # fixture age does not matter with max_age_days large
    items = run("hf_papers", ctx, max_age_days=10000)
    _check_shape(items)
    assert all(i.url.startswith("https://arxiv.org/abs/") and i.published_at is None for i in items)


def test_hf_models(ctx):
    items = run("hf_models", ctx, max_age_days=10000)
    _check_shape(items)
    assert all("huggingface.co/" in i.url for i in items)


def test_openrouter(ctx):
    _check_shape(run("openrouter", ctx))


def test_mcp_registry(ctx):
    items = run("mcp_registry", ctx, url="https://registry.modelcontextprotocol.io", focus_area="mcp")
    _check_shape(items)
    assert all(i.title.startswith("MCP server") for i in items)


def test_hackernews_filters_to_ai(ctx):
    items = run("hackernews", ctx, min_points=1)
    for i in items:
        assert i.snippet.startswith("Hacker News:")


def test_github_search(ctx):
    items = run("github_search", ctx, url="topic:llm")
    _check_shape(items)
    assert all(i.published_at is None for i in items)


def test_failing_collector_does_not_stop_run(client, settings):
    sources = [
        make_source(name="good", url="https://openai.com/news/rss.xml"),
        make_source(name="bad", url="https://broken.example/feed"),
        make_source(name="unknown", type="nope"),
    ]
    settings.raw["collection"]["retries"] = 0
    results = {r.source.name: r for r in run_collectors(
        sources, now=NOW, since=NOW - timedelta(hours=24), settings=settings, client=client)}
    assert results["good"].ok and results["good"].items
    assert not results["bad"].ok and "500" in results["bad"].error
    assert not results["unknown"].ok
    assert all(i.collector == "good" for i in results["good"].items)


def test_sources_yaml_is_valid():
    from digest.config import load_sources
    sources = load_sources()
    assert len(sources) >= 20
    assert {s.focus_area for s in sources} >= {"models", "research", "devtools", "mcp", "agents", "india", "fintech"}


# ------------------------------------------------- C5 scrape and sitemaps
def test_sitemap_index_followed_and_filtered(ctx):
    from datetime import datetime, timezone
    ctx.now = datetime(2026, 11, 13, tzinfo=timezone.utc)
    ctx.since = ctx.now - timedelta(hours=24)
    items = run("sitemap", ctx, url="https://mistral.example/sitemap.xml", include=r"/news/[^/]+/?$")
    _check_shape(items)
    assert all("/news/" in i.url for i in items)
    fresh = [i for i in items if i.published_at and i.published_at >= ctx.since]
    assert len(fresh) == 1 and fresh[0].title  # slug title when the page fetch fails


def test_scrape_respects_robots(ctx):
    import pytest
    with pytest.raises(PermissionError):
        run("scrape", ctx, url="https://blocked.example/blog")


def test_scrape_cursor_changelog(ctx):
    from datetime import datetime, timezone
    opts = dict(url="https://cursor.com/changelog", item_selector="article",
                link_selector="a[href^='/changelog/']", title_selector="h1", min_title_len=4)
    ctx.now = datetime(2026, 11, 7, tzinfo=timezone.utc)
    items = run("scrape", ctx, **opts)
    assert items and all(i.url.startswith("https://cursor.com/changelog/") for i in items)
    assert all(i.published_at is None for i in items)       # midnight dates -> first seen
    assert not any(re.match(r"^[A-Z][a-z]{2} \d", i.title) for i in items)  # titles, not dates
    ctx.now = datetime(2027, 1, 1, tzinfo=timezone.utc)
    assert run("scrape", ctx, **opts) == []                 # old entries skipped, no error


def test_scrape_layout_change_is_an_error(ctx):
    import pytest
    with pytest.raises(ValueError):
        run("scrape", ctx, url="https://cursor.com/changelog", item_selector="div.nothing-here")


def test_html_error_page_is_not_a_feed(ctx):
    import pytest
    from digest.collectors.feeds import parse_feed
    with pytest.raises(ValueError):
        parse_feed(make_source(), ctx, "<!DOCTYPE html><html><body>Not found</body></html>")


def test_yahoo_news_keeps_only_ai(ctx):
    import feedparser
    from conftest import fixture
    from digest.collectors.feeds import _AI_RE
    from digest.normalize import clean_text
    entries = feedparser.parse(fixture("yahoo.xml")).entries
    expected = {clean_text(e.title) for e in entries
                if _AI_RE.search(f"{clean_text(e.title)} {clean_text(e.get('summary', ''))}")}
    items = run("yahoo_news", ctx, url="https://news.yahoo.com/rss/", focus_area="general")
    assert {i.title for i in items} == expected and len(items) < len(entries)


def test_npm_search(ctx):
    items = run("npm_search", ctx, url="keywords:mcp", focus_area="mcp")
    _check_shape(items)
    assert all(i.title.startswith("npm package") and "npmjs.com" in i.url for i in items)


def test_reddit_multi_subreddit(ctx):
    items = run("reddit", ctx, url="LocalLLaMA+mcp", focus_area="general")
    _check_shape(items)
    assert {i.source for i in items} == {"r/LocalLLaMA", "r/mcp"}


def test_every_source_type_has_a_collector():
    from digest.collectors import apis, feeds, scrape  # noqa: F401
    from digest.config import SOURCE_TYPES
    assert SOURCE_TYPES <= set(REGISTRY)


def test_sitemap_skips_undated_structural_pages(ctx):
    from digest.models import Source
    from digest.collectors.scrape import collect_sitemap
    xml = """<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://lab.example/news/policy</loc></url>
      <url><loc>https://lab.example/news/new-model</loc><lastmod>2026-12-04T01:00:00Z</lastmod></url>
    </urlset>"""
    import httpx
    from digest.collectors.base import Context
    client = httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, text=xml) if r.url.path == "/sitemap.xml" else httpx.Response(404)))
    c = Context(client=client, now=ctx.now, since=ctx.since, user_agent="t")
    items = collect_sitemap(Source(name="Lab", type="sitemap", url="https://lab.example/sitemap.xml",
                                   focus_area="models", options={"include": "/news/"}), c)
    assert [i.url for i in items] == ["https://lab.example/news/new-model"]
