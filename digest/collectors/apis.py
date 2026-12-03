"""API collectors: Hugging Face, GitHub search, Hacker News, MCP registry,
OpenRouter, npm (C3)."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from ..models import Item, Source
from .base import Context, collector, make_item
from .feeds import _AI_RE


def _iso(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


@collector("hf_models")
def collect_hf_models(source: Source, ctx: Context) -> list[Item]:
    """Trending models (default) or the newest models of some organisations.

    Trending models carry no "trending since" time, so they use the time they
    were first seen (published_at=None) and are limited to recently created
    ones. With `authors:` (or `author:`), each organisation's models are
    listed by creation time instead.
    """
    authors = source.options.get("authors") or ([source.options["author"]] if source.options.get("author") else [])
    limit = int(source.options.get("limit", 40))
    max_age = timedelta(days=int(source.options.get("max_age_days", 14)))
    if authors:
        batches = []
        errors = []
        for a in authors:
            try:
                batches.append(ctx.get(f"https://huggingface.co/api/models?author={a}&sort=createdAt"
                                       f"&direction=-1&limit={min(limit, 20)}").json())
            except Exception as e:
                errors.append(f"{a}: {e}")
        if errors and len(errors) == len(authors):
            raise RuntimeError("; ".join(errors)[:300])
        data = [m for b in batches for m in b]
    else:
        data = ctx.get(f"https://huggingface.co/api/models?sort=trendingScore&limit={limit}").json()
    items = []
    for m in data:
        created = _iso(m.get("createdAt"))
        if created and ctx.now - created > max_age:
            continue
        mid = m.get("id") or m.get("modelId")
        tags = [t for t in m.get("tags", []) if ":" not in t][:6]
        snippet = (f"Hugging Face model. Task: {m.get('pipeline_tag') or 'n/a'}. "
                   f"Likes: {m.get('likes', 0)}, downloads: {m.get('downloads', 0)}. "
                   f"Tags: {', '.join(tags)}")
        items.append(make_item(
            source, title=f"{mid} ({m.get('pipeline_tag') or 'model'}) on Hugging Face",
            url=f"https://huggingface.co/{mid}",
            published_at=created if authors else None, snippet=snippet, ctx=ctx,
            source_name=f"Hugging Face: {mid.split('/')[0]}" if authors else None,
        ))
    return items


@collector("hf_papers")
def collect_hf_papers(source: Source, ctx: Context) -> list[Item]:
    """Curated papers. The list is dated by day only, so each paper uses the
    time it was first seen and is reported once."""
    data = ctx.get("https://huggingface.co/api/daily_papers?limit=100").json()
    max_age = timedelta(days=int(source.options.get("max_age_days", 3)))
    items = []
    for entry in data:
        p = entry.get("paper", {})
        pid = p.get("id")
        day = _iso(entry.get("submittedOnDailyAt") or p.get("submittedOnDailyAt"))
        if not pid or (day and ctx.now - day > max_age):
            continue
        upvotes = p.get("upvotes", 0)
        # Link the arXiv abstract so it merges with the arXiv collector's item.
        items.append(make_item(
            source, title=p.get("title") or entry.get("title", ""),
            url=f"https://arxiv.org/abs/{pid}",
            published_at=None,
            snippet=f"HF Daily Papers, {upvotes} upvotes. {p.get('summary', '')}", ctx=ctx,
        ))
    return items


@collector("github_search")
def collect_github_search(source: Source, ctx: Context) -> list[Item]:
    """Fast-rising new repos. url holds the search qualifiers, e.g. "topic:llm".

    Repos are found by creation date and stars, then use their first-seen time
    so each repo is reported once, on the day it first qualifies.
    """
    days = int(source.options.get("created_days", 7))
    min_stars = int(source.options.get("min_stars", 100))
    since = (ctx.now - timedelta(days=days)).date().isoformat()
    q = f"{source.url} created:>={since} stars:>={min_stars}"
    data = ctx.get("https://api.github.com/search/repositories",
                   params={"q": q, "sort": "stars", "order": "desc", "per_page": 30},
                   headers=ctx.github_headers()).json()
    items = []
    for r in data.get("items", []):
        items.append(make_item(
            source, title=f"{r['full_name']}: new repo with {r['stargazers_count']} stars",
            url=r["html_url"], published_at=None, ctx=ctx,
            snippet=(f"{r.get('description') or ''} Language: {r.get('language') or 'n/a'}. "
                     f"Stars: {r['stargazers_count']}, created {r['created_at'][:10]}."),
            source_name="GitHub search",
        ))
    return items


@collector("hackernews")
def collect_hackernews(source: Source, ctx: Context) -> list[Item]:
    """Stories from the window with enough points, filtered to AI topics."""
    min_points = int(source.options.get("min_points", 50))
    since = int(ctx.since.timestamp())
    data = ctx.get("https://hn.algolia.com/api/v1/search_by_date", params={
        "tags": "story",
        "numericFilters": f"created_at_i>{since},points>={min_points}",
        "hitsPerPage": 500,
    }).json()
    items = []
    for h in data.get("hits", []):
        title = h.get("title") or ""
        if not _AI_RE.search(title):
            continue
        hn_url = f"https://news.ycombinator.com/item?id={h['objectID']}"
        items.append(make_item(
            source, title=title, url=h.get("url") or hn_url,
            published_at=datetime.fromtimestamp(h["created_at_i"], tz=timezone.utc), ctx=ctx,
            snippet=f"Hacker News: {h.get('points', 0)} points, {h.get('num_comments', 0)} comments. {hn_url}",
        ))
    return items


@collector("mcp_registry")
def collect_mcp_registry(source: Source, ctx: Context) -> list[Item]:
    """Servers published or updated on the official MCP registry in the window."""
    base = source.url.rstrip("/")
    since = ctx.since.strftime("%Y-%m-%dT%H:%M:%SZ")
    max_pages = int(source.options.get("max_pages", 5))
    cursor = None
    latest: dict[str, dict] = {}
    for _ in range(max_pages):
        params = {"limit": 100, "updated_since": since}
        if cursor:
            params["cursor"] = cursor
        data = ctx.get(f"{base}/v0/servers", params=params).json()
        for s in data.get("servers", []):
            meta = (s.get("_meta") or {}).get("io.modelcontextprotocol.registry/official", {})
            if meta.get("isLatest") is False or meta.get("status") not in (None, "active"):
                continue
            latest[s["server"]["name"]] = {**s["server"], "_meta": meta}
        cursor = (data.get("metadata") or {}).get("nextCursor")
        if not cursor:
            break
    items = []
    for name, srv in latest.items():
        meta = srv["_meta"]
        repo = (srv.get("repository") or {}).get("url")
        link = repo or srv.get("websiteUrl") or f"{base}/v0/servers?search={name}"
        new = meta.get("publishedAt") == meta.get("updatedAt") and srv.get("version", "").startswith(("0.1", "1.0.0", "0.0"))
        items.append(make_item(
            source, title=f"MCP server {srv.get('title') or name} {srv.get('version', '')}".strip(),
            url=link, published_at=_iso(meta.get("updatedAt") or meta.get("publishedAt")), ctx=ctx,
            snippet=f"{'New' if new else 'Updated'} on the MCP registry ({name}). {srv.get('description', '')}",
            source_name="MCP registry",
        ))
    return items


@collector("openrouter")
def collect_openrouter(source: Source, ctx: Context) -> list[Item]:
    data = ctx.get("https://openrouter.ai/api/v1/models").json().get("data", [])
    items = []
    for m in data:
        created = m.get("created")
        if not created:
            continue
        pricing = m.get("pricing") or {}
        items.append(make_item(
            source, title=f"{m.get('name') or m['id']} available on OpenRouter",
            url=f"https://openrouter.ai/{m['id']}",
            published_at=datetime.fromtimestamp(created, tz=timezone.utc), ctx=ctx,
            snippet=(f"Context {m.get('context_length')} tokens; prompt ${pricing.get('prompt')}/token. "
                     f"{m.get('description', '')}"),
        ))
    return items


@collector("npm_search")
def collect_npm_search(source: Source, ctx: Context) -> list[Item]:
    """New npm packages matching a search, e.g. url "keywords:mcp".

    npm reports the last publish date, so a package is reported once, the
    first time it shows up within the window.
    """
    data = ctx.get("https://registry.npmjs.org/-/v1/search",
                   params={"text": source.url, "size": 100}).json()
    name_rx = re.compile(source.options.get("name_pattern", "."), re.IGNORECASE)
    items = []
    for obj in data.get("objects", []):
        p = obj.get("package", {})
        if not name_rx.search(p.get("name", "")):
            continue
        items.append(make_item(
            source, title=f"npm package {p['name']} {p.get('version', '')}",
            url=(p.get("links") or {}).get("npm") or f"https://www.npmjs.com/package/{p['name']}",
            published_at=_iso(p.get("date")), snippet=p.get("description", ""), ctx=ctx,
            source_name="npm",
        ))
    return items
