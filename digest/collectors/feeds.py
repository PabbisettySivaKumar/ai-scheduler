"""Feed-based collectors: RSS/Atom, Google News, Yahoo News, Reddit, arXiv,
GitHub release feeds (C3)."""
from __future__ import annotations

import calendar
import re
from datetime import datetime, timezone
from urllib.parse import quote_plus

import feedparser

from ..models import Item, Source
from ..normalize import clean_text
from .base import Context, collector, make_item

# Used by `ai_filter: true` on general feeds (press, Yahoo, regulators) so
# only AI-related entries enter the pipeline.
AI_KEYWORDS = [
    r"\bAI\b", r"artificial intelligence", r"\bLLMs?\b", r"\bGenAI\b", r"generative",
    r"machine learning", r"\bML\b", r"deep learning", r"neural", r"\bGPT", r"ChatGPT",
    r"OpenAI", r"Anthropic", r"Claude", r"Gemini", r"DeepMind", r"Llama", r"Mistral",
    r"Copilot", r"chatbot", r"\bagents?\b", r"agentic", r"\bMCP\b", r"model context protocol",
    r"large language", r"foundation model", r"\bRAG\b", r"transformer", r"Hugging ?Face",
    r"Nvidia", r"Sarvam", r"Krutrim", r"IndiaAI", r"Bhashini", r"automation", r"algorithm",
    r"computer vision", r"speech recognition", r"inference", r"\bGPUs?\b", r"DeepSeek", r"Qwen",
]
_AI_RE = re.compile("|".join(AI_KEYWORDS), re.IGNORECASE)


def _entry_time(entry) -> datetime | None:
    for key in ("published_parsed", "updated_parsed", "created_parsed"):
        st = entry.get(key)
        if st:
            return datetime.fromtimestamp(calendar.timegm(st), tz=timezone.utc)
    return None


def _keyword_filter(source: Source, default_ai_filter: bool = False):
    kws = source.options.get("keywords")
    if kws:
        rx = re.compile("|".join(kws), re.IGNORECASE)
    elif source.options.get("ai_filter", default_ai_filter):
        rx = _AI_RE
    else:
        return None
    return rx


def parse_feed(source: Source, ctx: Context, text: str, *, publisher_in_title: bool = False,
               source_name: str | None = None, default_ai_filter: bool = False) -> list[Item]:
    feed = feedparser.parse(text)
    if not feed.entries and (feed.bozo or not feed.version):
        # e.g. an HTML error page served with status 200
        raise ValueError(f"not a valid feed: {feed.get('bozo_exception') or 'no feed found'}")
    rx = _keyword_filter(source, default_ai_filter)
    items: list[Item] = []
    for e in feed.entries:
        title = e.get("title", "")
        link = e.get("link", "")
        snippet = e.get("summary", "") or e.get("description", "")
        name = source_name
        if publisher_in_title:
            # Google News titles look like "Headline - Publisher".
            src = e.get("source", {}) or {}
            publisher = src.get("title") if isinstance(src, dict) else None
            if " - " in title:
                head, tail = title.rsplit(" - ", 1)
                publisher = publisher or tail
                title = head
            name = publisher or source.name
            snippet = ""  # Google News descriptions only repeat the title
        # Match visible text only: words inside HTML attributes (link URLs) do not count.
        if rx and not rx.search(f"{clean_text(title)} {clean_text(snippet)}"):
            continue
        items.append(make_item(source, title=title, url=link, published_at=_entry_time(e),
                               snippet=snippet, ctx=ctx, source_name=name))
    return items


@collector("rss")
def collect_rss(source: Source, ctx: Context) -> list[Item]:
    resp = ctx.get(source.url)
    return parse_feed(source, ctx, resp.text)


@collector("reddit")
def collect_reddit(source: Source, ctx: Context) -> list[Item]:
    """Top posts of the day. url is one subreddit or several joined with "+",
    e.g. "LocalLLaMA+mcp": one request for all, which Reddit's strict rate
    limits for unauthenticated readers require."""
    subs = source.url.strip("/").removeprefix("r/")
    limit = int(source.options.get("limit", 50))
    resp = ctx.get(f"https://www.reddit.com/r/{subs}/top/.rss?t=day&limit={limit}")
    items = parse_feed(source, ctx, resp.text, source_name="Reddit")
    feed = feedparser.parse(resp.text)
    by_link = {e.get("link"): e for e in feed.entries}
    for i in items:
        e = by_link.get(i.url)
        tags = (e or {}).get("tags") or []
        if tags and tags[0].get("term"):
            i.source = f"r/{tags[0]['term']}"
    return items


@collector("google_news")
def collect_google_news(source: Source, ctx: Context) -> list[Item]:
    # url holds the search query. India edition by default.
    region = source.options.get("region", "IN")
    lang = source.options.get("lang", "en")
    q = quote_plus(f"{source.url} when:1d")
    url = f"https://news.google.com/rss/search?q={q}&hl={lang}-{region}&gl={region}&ceid={region}:{lang}"
    resp = ctx.get(url)
    return parse_feed(source, ctx, resp.text, publisher_in_title=True)


@collector("yahoo_news")
def collect_yahoo_news(source: Source, ctx: Context) -> list[Item]:
    # Yahoo retired its per-query RSS (it now returns an HTML page), so this
    # reads a Yahoo section feed and keeps entries matching the keywords.
    resp = ctx.get(source.url)
    return parse_feed(source, ctx, resp.text, default_ai_filter=True)


@collector("arxiv")
def collect_arxiv(source: Source, ctx: Context) -> list[Item]:
    """url holds space-separated categories, e.g. "cs.AI cs.CL".

    Reads the arXiv RSS feed, which dates each paper by its announcement
    (midnight US Eastern), so the 24-hour window takes exactly one daily batch.
    The search API's dates are submission times, often days before a paper is
    announced, so they would miss most papers.
    """
    cats = "+".join(source.url.split())
    resp = ctx.get(f"https://rss.arxiv.org/rss/{cats}", timeout=60)
    feed = feedparser.parse(resp.text)
    if feed.bozo and not feed.entries:
        raise ValueError(f"not a valid feed: {feed.get('bozo_exception')}")
    keep = set(source.options.get("announce_types", ["new", "cross"]))
    items = []
    for e in feed.entries:
        if e.get("arxiv_announce_type", "new") not in keep:
            continue
        summary = e.get("summary", "")
        summary = re.sub(r"^arXiv:\S+\s+Announce Type:\s*\S+\s*Abstract:\s*", "", summary)
        authors = e.get("author", "")
        if len(authors) > 80:
            authors = authors[:80].rsplit(",", 1)[0] + " et al."
        cat = (e.get("tags") or [{}])[0].get("term", "")
        items.append(make_item(
            source, title=e.get("title", ""), url=e.get("link", ""),
            published_at=_entry_time(e), ctx=ctx,
            snippet=f"[{cat}] {authors}. {summary}",
        ))
    return items


_SKIP_RELEASE = re.compile(r"nightly|\bdev\d*\b|-dev\b|canary", re.IGNORECASE)


@collector("github_releases")
def collect_github_releases(source: Source, ctx: Context) -> list[Item]:
    """url is one "owner/repo", or use a `repos:` list in the entry for a group."""
    repos = source.options.get("repos") or [source.url]
    skip_pre = source.options.get("skip_prereleases", True)
    pre_rx = re.compile(r"\b(rc|alpha|beta|preview|pre)[.\-]?\d*\b", re.IGNORECASE)
    items: list[Item] = []
    errors = []
    for repo in repos:
        try:
            resp = ctx.get(f"https://github.com/{repo}/releases.atom")
        except Exception as e:
            errors.append(f"{repo}: {e}")
            continue
        feed = feedparser.parse(resp.text)
        for e in feed.entries:
            tag = e.get("title", "")
            check = f"{tag} {e.get('link', '').rsplit('/', 1)[-1]}"
            if _SKIP_RELEASE.search(check) or (skip_pre and pre_rx.search(check)):
                continue
            title = tag if repo.split("/")[-1].lower() in tag.lower() else f"{repo} {tag}"
            content = ""
            if e.get("content"):
                content = e["content"][0].get("value", "")
            items.append(make_item(source, title=title, url=e.get("link", ""),
                                   published_at=_entry_time(e), snippet=content, ctx=ctx,
                                   source_name=f"GitHub: {repo}"))
    if errors and len(errors) == len(repos):
        raise RuntimeError("; ".join(errors)[:300])
    return items
