"""Collectors for sources with no feed (C5): sitemaps and page scraping.

Both respect robots.txt. Page-scraped items carry no publish time, so they use
the time they were first seen; the first run of a new source only records what
is already on the page.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree

from bs4 import BeautifulSoup

from ..models import Item, Source
from .base import ROBOTS, Context, collector, make_item

_NS = re.compile(r"^\{[^}]+\}")


def _check_robots(ctx: Context, url: str):
    if not ROBOTS.allowed(ctx, url):
        raise PermissionError(f"robots.txt disallows {url}")


def _parse_date(text: str | None) -> datetime | None:
    """ISO date or datetime, as UTC-aware. Date-only values are kept naive so
    callers can tell them apart."""
    if not text:
        return None
    text = text.strip()
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if len(text) <= 10:
        return dt  # date only: naive
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _page_title(ctx: Context, url: str) -> tuple[str, str]:
    """Title and description of a page, from Open Graph tags or <title>."""
    resp = ctx.get(url)
    soup = BeautifulSoup(resp.text, "html.parser")

    def meta(*names):
        for n in names:
            tag = soup.find("meta", attrs={"property": n}) or soup.find("meta", attrs={"name": n})
            if tag and tag.get("content"):
                return tag["content"].strip()
        return ""

    title = meta("og:title", "twitter:title") or (soup.title.string.strip() if soup.title and soup.title.string else "")
    return title, meta("og:description", "description", "twitter:description")


def _slug_title(url: str) -> str:
    slug = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
    return re.sub(r"[-_]+", " ", slug).strip().capitalize()


@collector("sitemap")
def collect_sitemap(source: Source, ctx: Context) -> list[Item]:
    """url is a sitemap; `include` is a regex the page URL must match.

    Pages with a lastmod inside the window get their title fetched (at most
    `fetch_titles` of them); others are returned with their lastmod so the
    freshness filter can drop them.
    """
    _check_robots(ctx, source.url)
    resp = ctx.get(source.url)
    root = ElementTree.fromstring(resp.content)
    if _NS.sub("", root.tag) == "sitemapindex":
        # A sitemap index: read the child sitemaps (at most `max_sitemaps`).
        children = [(el.text or "").strip() for el in root.iter() if _NS.sub("", el.tag) == "loc"]
        child_rx = re.compile(source.options.get("sitemap_include", "."))
        children = [c for c in children if child_rx.search(c)][: int(source.options.get("max_sitemaps", 5))]
        urls = ElementTree.Element("urlset")
        for child in children:
            for el in ElementTree.fromstring(ctx.get(child).content):
                urls.append(el)
        root = urls
    include = re.compile(source.options.get("include", "."))
    exclude = re.compile(source.options["exclude"]) if source.options.get("exclude") else None
    entries: list[tuple[str, datetime | None]] = []
    for url_el in root:
        if _NS.sub("", url_el.tag) != "url":
            continue
        loc = lastmod = None
        for child in url_el:
            name = _NS.sub("", child.tag)
            if name == "loc":
                loc = (child.text or "").strip()
            elif name == "lastmod":
                lastmod = _parse_date(child.text)
        if loc and include.search(loc) and not (exclude and exclude.search(loc)):
            entries.append((loc, lastmod))
    if not entries:
        raise ValueError("sitemap had no matching URLs")
    if any(lm for _, lm in entries):
        # When a sitemap dates its pages, undated entries are structural
        # (category and index pages), not articles.
        entries = [e for e in entries if e[1] is not None]
    budget = int(source.options.get("fetch_titles", 8))
    recent_days = timedelta(days=int(source.options.get("date_only_days", 3)))

    def sort_key(entry):
        lm = entry[1]
        if lm is None:
            return 0.0
        return (lm if lm.tzinfo else lm.replace(tzinfo=timezone.utc)).timestamp()

    items = []
    for loc, lastmod in sorted(entries, key=sort_key, reverse=True):
        if lastmod is not None and lastmod.tzinfo is None:
            # Date-only lastmod: too coarse for a 24-hour window, so use the
            # first-seen time, and only for recently modified pages.
            if ctx.now - lastmod.replace(tzinfo=timezone.utc) > recent_days:
                continue
            published, fresh = None, True
        else:
            published = lastmod
            fresh = lastmod is None or lastmod >= ctx.since
        title, desc = _slug_title(loc), ""
        if fresh and lastmod is not None and budget > 0:
            budget -= 1
            try:
                title, desc = _page_title(ctx, loc)
                title = title or _slug_title(loc)
            except Exception:
                pass
        items.append(make_item(source, title=title, url=loc, published_at=published,
                               snippet=desc, ctx=ctx))
    return items


@collector("scrape")
def collect_scrape(source: Source, ctx: Context) -> list[Item]:
    """Links on a listing page.

    Options:
      item_selector   CSS selector for each item (default "a")
      link_selector   CSS selector for the link inside an item (default: the item, or its first <a>)
      title_selector  CSS selector for the title inside an item (default: link text)
      include         regex an item's absolute URL must match
      min_title_len   ignore links with shorter text (default 15)
      title_strip     regex removed from titles, e.g. "^Read "
    """
    _check_robots(ctx, source.url)
    resp = ctx.get(source.url)
    soup = BeautifulSoup(resp.text, "html.parser")
    include = re.compile(source.options.get("include", "."))
    min_len = int(source.options.get("min_title_len", 15))
    strip_rx = re.compile(source.options["title_strip"]) if source.options.get("title_strip") else None
    recent_days = timedelta(days=int(source.options.get("date_only_days", 3)))
    items, seen, matched = [], set(), 0
    for el in soup.select(source.options.get("item_selector", "a")):
        link = el if el.name == "a" else (
            el.select_one(source.options["link_selector"]) if source.options.get("link_selector") else el.find("a"))
        if link is None or not link.get("href"):
            continue
        url = urljoin(str(resp.url), link["href"])
        if url in seen or not include.search(url):
            continue
        tsel = source.options.get("title_selector")
        title_el = el.select_one(tsel) if tsel else link
        title = (title_el.get_text(" ", strip=True) if title_el else "") or link.get("aria-label", "")
        if strip_rx:
            title = strip_rx.sub("", title).strip()
        if len(title) < min_len:
            continue
        seen.add(url)
        matched += 1
        time_el = el.find("time")
        published = _parse_date(time_el.get("datetime")) if time_el and time_el.get("datetime") else None
        if published is not None and (published.tzinfo is None or
                                      (published.hour, published.minute, published.second) == (0, 0, 0)):
            # A date without a time is too coarse for a 24-hour window: use
            # the first-seen time, and only for recent entries.
            if ctx.now - published.replace(tzinfo=timezone.utc) > recent_days:
                continue
            published = None
        items.append(make_item(source, title=title, url=url, published_at=published, ctx=ctx))
    if not matched:
        raise ValueError("no items matched; the page layout may have changed")
    return items
