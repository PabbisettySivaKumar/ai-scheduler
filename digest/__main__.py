"""Command line: python -m digest <command>."""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, timezone

from .config import load_settings, load_sources
from .history import History
from .pipeline import build_digest
from .render import render_console


def cmd_daily(args, settings) -> int:
    history = History(settings.history_path)
    now = datetime.now(timezone.utc)
    try:
        digest = build_digest(settings, history, now=now)
        if not args.dry_run and not args.force and history.already_delivered(digest.date):
            print(f"Digest for {digest.date} was already delivered; use --force to send again.")
            return 0
        print(render_console(digest))
        if not args.dry_run:
            history.record_sent(digest)
            history.record_run(run_at=now, kind="daily", digest_date=digest.date,
                               items_collected=digest.items_collected,
                               items_after_filter=digest.items_after_filter,
                               collectors_failed=digest.collectors_failed, delivered=True,
                               ranker=digest.ranker)
            history.prune(int(settings.get("history.retention_days", 180)), now)
        return 0
    finally:
        history.close()


def cmd_check_sources(args, settings) -> int:
    """Run every collector once and report item counts; nothing is stored."""
    from datetime import timedelta

    from .collectors import run_collectors

    sources = [s for s in load_sources() if s.enabled]
    if args.only:
        sources = [s for s in sources if args.only.lower() in s.name.lower()]
    now = datetime.now(timezone.utc)
    results = run_collectors(sources, now=now, since=now - timedelta(hours=24), settings=settings)
    bad = 0
    for r in results:
        fresh = sum(1 for i in r.items if i.published_at and i.published_at >= now - timedelta(hours=24))
        undated = sum(1 for i in r.items if i.published_at is None)
        status = "OK  " if r.ok else "FAIL"
        bad += not r.ok
        detail = r.error if not r.ok else f"{len(r.items)} items, {fresh} in last 24h, {undated} undated"
        print(f"{status} t{r.source.tier} {r.source.type:<15} {r.source.name:<40} {detail}")
    print(f"\n{len(results) - bad}/{len(results)} sources OK")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="digest", description="AI Daily Digest")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("daily", help="build and deliver today's digest")
    p.add_argument("--dry-run", action="store_true", help="print only; write nothing")
    p.add_argument("--force", action="store_true", help="run even if today's digest was delivered")
    p = sub.add_parser("check-sources", help="run each collector once and report")
    p.add_argument("--only", help="only sources whose name contains this text")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    settings = load_settings()
    return {"daily": cmd_daily, "check-sources": cmd_check_sources}[args.command](args, settings)


if __name__ == "__main__":
    sys.exit(main())
