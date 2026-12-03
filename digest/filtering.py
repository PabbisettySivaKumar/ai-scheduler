"""Freshness, no-repeats and merging of duplicate coverage (F1-F4)."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from difflib import SequenceMatcher

from .history import History
from .models import Item, Story
from .normalize import normalize_url, title_tokens, url_hash

log = logging.getLogger(__name__)

AGGREGATOR_HOSTS = ("news.google.com", "news.ycombinator.com", "reddit.com")


def _prefer(a: Item, b: Item) -> Item:
    """The better of two items for the same story: primary source first."""
    def key(i: Item):
        agg = any(h in i.norm_url for h in AGGREGATOR_HOSTS)
        return (i.tier, agg, i.published_at is None, -i.weight,
                i.effective_time.timestamp() if i.effective_time else 0)
    return a if key(a) <= key(b) else b


def prepare(items: list[Item], history: History, now: datetime) -> list[Item]:
    """Normalise URLs, drop in-run duplicates, attach first-seen times and
    record every item as seen."""
    # The same URL from two different sources is kept twice: clustering merges
    # them later and the second source counts as corroboration.
    by_key: dict[tuple[str, str], Item] = {}
    for i in items:
        i.norm_url = normalize_url(i.url)
        i.url_hash = url_hash(i.url)
        if not i.norm_url:
            continue
        key = (i.url_hash, i.source)
        by_key[key] = _prefer(by_key[key], i) if key in by_key else i
    unique = list(by_key.values())
    undated = [i for i in unique if i.published_at is None]
    seen = history.first_seen([i.url_hash for i in undated])
    for i in unique:
        i.first_seen_at = seen.get(i.url_hash, now)
    # Only undated items need a first-seen record (dated items use their
    # publish time); this keeps the committed history file small.
    history.record_seen(undated)
    return unique


def filter_items(items: list[Item], history: History, *, now: datetime, since: datetime,
                 baseline_sources: set[str]) -> list[Item]:
    """F1 freshness and F2 no-repeats.

    `baseline_sources` are collectors running successfully for the first time:
    their undated items only seed the first-seen table, so a new page-scrape or
    trending source does not flood the digest with old entries on day one.
    """
    sent = history.sent_hashes([i.url_hash for i in items])
    kept = []
    stale = repeat = baseline = 0
    for i in items:
        if i.published_at is None and i.collector in baseline_sources:
            baseline += 1
            continue
        t = i.effective_time
        if t is None or t < since or t > now + timedelta(hours=2):
            stale += 1
            continue
        if i.url_hash in sent:
            repeat += 1
            continue
        kept.append(i)
    log.info("filter: kept %d, stale %d, already sent %d, baseline %d",
             len(kept), stale, repeat, baseline)
    return kept


def _similar(a: Item, ta: set[str], b: Item, tb: set[str]) -> bool:
    if not ta or not tb:
        return False
    shared = len(ta & tb)
    if shared >= 3 and shared / len(ta | tb) >= 0.5:
        return True
    return SequenceMatcher(None, a.title.lower(), b.title.lower()).ratio() >= 0.85


def cluster(items: list[Item]) -> list[Story]:
    """F3: merge coverage of the same story from several outlets into one."""
    parent = list(range(len(items)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    first_by_hash: dict[str, int] = {}
    for n, item in enumerate(items):
        if item.url_hash in first_by_hash:
            parent[find(n)] = find(first_by_hash[item.url_hash])
        else:
            first_by_hash[item.url_hash] = n

    tokens = [title_tokens(i.title) for i in items]
    # Inverted index so we only compare titles that share a word.
    index: dict[str, list[int]] = {}
    for n, toks in enumerate(tokens):
        for t in toks:
            index.setdefault(t, []).append(n)
    for n, item in enumerate(items):
        candidates = set()
        for t in tokens[n]:
            bucket = index[t]
            if len(bucket) < 200:  # skip very common words
                candidates.update(bucket)
        for m in candidates:
            if m <= n or find(m) == find(n):
                continue
            other = items[m]
            if item.collector == other.collector and item.source == other.source:
                continue  # one source repeating itself is not corroboration
            if _similar(item, tokens[n], other, tokens[m]):
                parent[find(m)] = find(n)
    groups: dict[int, list[Item]] = {}
    for n, item in enumerate(items):
        groups.setdefault(find(n), []).append(item)
    stories = []
    for sid, members in enumerate(groups.values()):
        primary = members[0]
        for m in members[1:]:
            primary = _prefer(primary, m)
        ordered = [primary] + [m for m in members if m is not primary]
        stories.append(Story(id=sid, primary=primary, items=ordered, focus_area=primary.focus_area))
    return stories


def flag_possible_repeats(stories: list[Story], history: History, today: str, days: int = 7):
    """F4: mark stories that look like one already sent. The ranker then
    decides whether each is a real development (labelled "Update") or a repeat."""
    recent = history.recent_sent_titles(days, today)
    if not recent:
        return
    past = [(r["title"], title_tokens(r["title"])) for r in recent if r["title"]]
    dummy = Item(title="", url="", source="", published_at=None, snippet="", focus_area="")
    for s in stories:
        ts = title_tokens(s.primary.title)
        for title, tp in past:
            dummy.title = title
            if _similar(s.primary, ts, dummy, tp):
                s.possible_repeat_of = title
                break
