from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from digest.collectors.base import Context  # noqa: E402
from digest.config import load_settings  # noqa: E402
from digest.history import History  # noqa: E402
from digest.models import Item, Source  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 4, 2, 30, tzinfo=timezone.utc)


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


# URL substring -> fixture file. The first match wins.
ROUTES = [
    ("rss.arxiv.org", "arxiv_rss.xml"),
    ("releases.atom", "github_releases.atom"),
    ("news.google.com", "google_news.xml"),
    ("huggingface.co/api/daily_papers", "hf_papers.json"),
    ("huggingface.co/api/models", "hf_models.json"),
    ("openrouter.ai", "openrouter.json"),
    ("registry.modelcontextprotocol.io", "mcp_registry.json"),
    ("hn.algolia.com", "hn.json"),
    ("api.github.com/search", "github_search.json"),
    ("openai.com/news/rss.xml", "openai_rss.xml"),
    ("mistral.example/sitemap-0.xml", "sitemap_child.xml"),
    ("mistral.example/sitemap.xml", "sitemap_index.xml"),
    ("cursor.com/changelog", "cursor_changelog.html"),
    ("registry.npmjs.org", "npm_search.json"),
    ("news.yahoo.com", "yahoo.xml"),
    ("reddit.com/r/", "reddit.atom"),
]


def recorded_handler(request: httpx.Request) -> httpx.Response:
    url = str(request.url)
    for needle, name in ROUTES:
        if needle in url:
            return httpx.Response(200, text=fixture(name))
    if "broken.example" in url:
        return httpx.Response(500, text="boom")
    if url.endswith("/robots.txt"):
        if "blocked.example" in url:
            return httpx.Response(200, text="User-agent: *\nDisallow: /")
        return httpx.Response(404)
    return httpx.Response(404, text="not recorded: " + url)


@pytest.fixture
def client():
    with httpx.Client(transport=httpx.MockTransport(recorded_handler)) as c:
        yield c


@pytest.fixture
def ctx(client):
    from datetime import timedelta
    return Context(client=client, now=NOW, since=NOW - timedelta(hours=24), user_agent="test")


@pytest.fixture
def settings():
    return load_settings()


@pytest.fixture
def history():
    h = History(":memory:")
    yield h
    h.close()


def make_source(**kw) -> Source:
    base = dict(name="Test", type="rss", url="https://example.com/feed", focus_area="models", tier=1)
    base.update(kw)
    opts = {k: base.pop(k) for k in list(base) if k not in Source.__dataclass_fields__}
    return Source(**base, options=opts)


def make_item(title, url, source="Src", hours_ago=1.0, focus="models", tier=1, collector="c", **kw) -> Item:
    from datetime import timedelta
    pub = None if hours_ago is None else NOW - timedelta(hours=hours_ago)
    return Item(title=title, url=url, source=source, published_at=pub, snippet=kw.get("snippet", ""),
                focus_area=focus, tier=tier, collector=collector)


def gemini_response(payload: dict) -> httpx.Response:
    return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}}]})
