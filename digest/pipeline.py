"""The daily run, in the order the PRD sets out."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .collectors import run_collectors
from .config import Settings, load_sources
from .filtering import cluster, filter_items, flag_possible_repeats, prepare
from .history import History
from .models import Digest
from .rank import rank

log = logging.getLogger(__name__)


def collection_since(settings: Settings, history: History, now: datetime) -> datetime:
    """F1 window: the last 24 hours, stretched back to the previous digest's
    run when runs were more than 24 hours apart, so no news falls in a gap.
    Never more than max_window_hours back (a long outage is not replayed)."""
    window = now - timedelta(hours=int(settings.get("collection.window_hours", 24)))
    last = history.last_delivered_run("daily")
    if last is None or last >= window:
        return window
    floor = now - timedelta(hours=int(settings.get("collection.max_window_hours", 48)))
    return max(last, floor)


def build_digest(settings: Settings, history: History, *, now: datetime | None = None,
                 sources=None, client=None, llm_client=None) -> Digest:
    """Steps 1-4: collect, filter, merge, rank. Returns the digest (not yet sent)."""
    now = now or datetime.now(timezone.utc)
    tz = ZoneInfo(settings.get("timezone", "Asia/Kolkata"))
    digest_date = now.astimezone(tz).date().isoformat()
    since = collection_since(settings, history, now)
    sources = sources if sources is not None else load_sources()
    daily_sources = [s for s in sources if s.tier < 3]  # tier 3 is weekly only
    history.forget_sources({s.name for s in sources})

    # Sources that had never succeeded before this run seed the seen-table only.
    baseline = {s.name for s in daily_sources if history.first_success(s.name) is None}

    # 1. Collect
    results = run_collectors(daily_sources, now=now, since=since, settings=settings, client=client)
    items = [i for r in results for i in r.items]
    failed = [r for r in results if not r.ok]
    for r in failed:
        log.warning("source failed: %s: %s", r.source.name, r.error)
    unhealthy = history.update_source_status(
        results, now, int(settings.get("health.failure_streak_alert", 3)))
    baseline = {name for name in baseline if any(r.ok and r.source.name == name for r in results)}

    # 2. Normalise, freshness, no repeats
    prepared = prepare(items, history, now)
    fresh = filter_items(prepared, history, now=now, since=since, baseline_sources=baseline)

    # 3. Merge duplicate coverage
    stories = cluster(fresh)
    flag_possible_repeats(stories, history, digest_date)
    log.info("collected %d items, %d fresh, %d stories", len(items), len(fresh), len(stories))

    # 4. Rank, pick top N and worth-trying
    ranked = rank(stories, settings, now, client=llm_client)

    return Digest(
        date=digest_date,
        run_at=now,
        stories=ranked.stories,
        worth_trying=ranked.worth_trying,
        items_collected=len(items),
        items_after_filter=len(fresh),
        collectors_total=len(results),
        collectors_failed=len(failed),
        failed_sources=[r.source.name for r in failed],
        unhealthy_sources=unhealthy,
        ranker=ranked.ranker,
    )
