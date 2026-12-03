"""Each collector type runs against a recorded sample response (maintainability NFR)."""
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
