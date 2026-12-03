"""Collector registry and the parallel runner (C1-C4)."""
from __future__ import annotations

import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from ..models import CollectorResult, Item, Source
from ..normalize import clean_text, to_utc

log = logging.getLogger(__name__)


@dataclass
class Context:
    """What a collector needs besides its source entry."""

    client: httpx.Client
    now: datetime
    since: datetime
    user_agent: str
    snippet_chars: int = 300
    github_token: str | None = None

    def get(self, url: str, **kw) -> httpx.Response:
        headers = kw.pop("headers", {}) or {}
        resp = self.client.get(url, headers=headers, **kw)
        resp.raise_for_status()
        return resp

    def github_headers(self) -> dict:
        h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if self.github_token:
            h["Authorization"] = f"Bearer {self.github_token}"
        return h


CollectorFn = Callable[[Source, Context], list[Item]]
REGISTRY: dict[str, CollectorFn] = {}


def collector(*types: str):
    def wrap(fn: CollectorFn) -> CollectorFn:
        for t in types:
            REGISTRY[t] = fn
        return fn

    return wrap


def make_item(source: Source, *, title: str, url: str, published_at, snippet: str = "",
              ctx: Context, source_name: str | None = None) -> Item:
    return Item(
        title=clean_text(title, 300),
        url=url.strip(),
        source=source_name or source.name,
        published_at=to_utc(published_at),
        snippet=clean_text(snippet, ctx.snippet_chars),
        focus_area=source.focus_area,
        tier=source.tier,
        weight=source.weight,
    )


class RobotsCache:
    """robots.txt checks for scrape-style collectors (source etiquette)."""

    def __init__(self):
        self._cache: dict[str, RobotFileParser | None] = {}

    def allowed(self, ctx: Context, url: str) -> bool:
        parts = urlsplit(url)
        base = f"{parts.scheme}://{parts.netloc}"
        if base not in self._cache:
            parser = RobotFileParser()
            try:
                resp = ctx.client.get(base + "/robots.txt")
                if resp.status_code >= 400:
                    self._cache[base] = None  # no robots.txt: allowed
                else:
                    parser.parse(resp.text.splitlines())
                    self._cache[base] = parser
            except httpx.HTTPError:
                self._cache[base] = None
        parser = self._cache[base]
        return True if parser is None else parser.can_fetch(ctx.user_agent, url)


ROBOTS = RobotsCache()


def make_client(user_agent: str, timeout: float) -> httpx.Client:
    return httpx.Client(
        headers={"User-Agent": user_agent},
        timeout=httpx.Timeout(timeout),
        follow_redirects=True,
        limits=httpx.Limits(max_connections=32),
    )


def _run_one(source: Source, ctx: Context, retries: int) -> CollectorResult:
    fn = REGISTRY.get(source.type)
    if fn is None:
        return CollectorResult(source, [], f"no collector for type {source.type!r}")
    last_err = ""
    for attempt in range(retries + 1):
        try:
            items = fn(source, ctx)
            items = [i for i in items if i.title and i.url]
            boost_rx = None
            if source.options.get("boost_keywords"):
                boost_rx = re.compile("|".join(source.options["boost_keywords"]), re.IGNORECASE)
            for i in items:
                i.collector = source.name
                if boost_rx and boost_rx.search(f"{i.title} {i.snippet}"):
                    i.boost = 15.0
            limit = source.options.get("max_items")
            if limit:
                items = items[: int(limit)]
            return CollectorResult(source, items)
        except Exception as e:  # C4: a failing collector never stops the run
            last_err = f"{type(e).__name__}: {e}"[:300]
            log.warning("collector %s failed (attempt %d): %s", source.name, attempt + 1, last_err)
            if attempt < retries:
                time.sleep(1.5)
    return CollectorResult(source, [], last_err)


def run_collectors(sources: list[Source], *, now: datetime, since: datetime, settings,
                   client: httpx.Client | None = None) -> list[CollectorResult]:
    """Run all enabled collectors in parallel, each with a timeout and one retry."""
    # Import the collector modules so they register themselves.
    from . import apis, feeds, scrape  # noqa: F401

    ua = settings.get("collection.user_agent", "AIDailyDigestBot/1.0")
    own_client = client is None
    client = client or make_client(ua, float(settings.get("collection.timeout_seconds", 20)))
    ctx = Context(
        client=client,
        now=now.astimezone(timezone.utc),
        since=since.astimezone(timezone.utc),
        user_agent=ua,
        snippet_chars=int(settings.get("ranking.snippet_chars", 300)),
        github_token=os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN"),
    )
    retries = int(settings.get("collection.retries", 1))
    enabled = [s for s in sources if s.enabled]
    results: list[CollectorResult] = []
    try:
        with ThreadPoolExecutor(max_workers=int(settings.get("collection.max_workers", 16))) as pool:
            futures = {pool.submit(_run_one, s, ctx, retries): s for s in enabled}
            for fut in as_completed(futures):
                results.append(fut.result())
    finally:
        if own_client:
            client.close()
    results.sort(key=lambda r: r.source.name)
    return results
