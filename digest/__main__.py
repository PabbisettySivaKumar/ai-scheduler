"""Command line: python -m digest <command>."""
from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import load_settings, load_sources
from .delivery import get_sender
from .history import History
from .pipeline import build_digest
from .publish import page_url, publish_daily, rebuild_index, write_assets
from .render import esc, render_console, render_telegram

log = logging.getLogger("digest")


FAILURE_MARKER = Path("out/failure_notified")


def notify_failure(settings, text: str) -> None:
    """D5: a short failure notice on the same channel. Never raises."""
    try:
        get_sender(settings).send_notice(text)
        FAILURE_MARKER.parent.mkdir(exist_ok=True)
        FAILURE_MARKER.write_text(text)
    except Exception as e:
        log.error("could not send failure notice: %s", e)


def _run_url() -> str:
    server, repo, run = (os.environ.get(k) for k in ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID"))
    return f"{server}/{repo}/actions/runs/{run}" if server and repo and run else ""


def cmd_daily(args, settings) -> int:
    history = History(settings.history_path)
    now = datetime.now(timezone.utc)
    sender = get_sender(settings, "console" if args.dry_run else args.channel)
    digest = None
    try:
        tz = ZoneInfo(settings.get("timezone", "Asia/Kolkata"))
        today = now.astimezone(tz).date().isoformat()
        if not args.dry_run and not args.force and history.already_delivered(today):
            print(f"Digest for {today} was already delivered; use --force to send again.")
            return 0
        # Steps 1-4
        digest = build_digest(settings, history, now=now)
        digest.page_url = page_url(settings.base_url, digest.date)
        if args.dry_run:
            print(render_console(digest))
            return 0
        # Step 5: publish the page
        path = publish_daily(digest, settings.site_dir)
        log.info("published %s", path)
        # Step 6: send, then write the sent items to the history
        messages = render_telegram(digest, int(settings.get("delivery.stories_per_message", 5)))
        sender.send_digest(messages)
        history.record_sent(digest)
        history.record_run(run_at=now, kind="daily", digest_date=digest.date,
                           items_collected=digest.items_collected,
                           items_after_filter=digest.items_after_filter,
                           collectors_failed=digest.collectors_failed, delivered=True,
                           ranker=digest.ranker)
        history.prune(int(settings.get("history.retention_days", 180)), now)
        print(f"Delivered {len(digest.stories)} stories in {len(messages)} messages via {sender.name}.")
        return 0
    except Exception as e:
        log.exception("daily run failed")
        history.record_run(run_at=now, kind="daily", digest_date=digest.date if digest else "",
                           items_collected=digest.items_collected if digest else 0,
                           items_after_filter=digest.items_after_filter if digest else 0,
                           collectors_failed=digest.collectors_failed if digest else 0,
                           delivered=False, error=f"{type(e).__name__}: {e}"[:500])
        if not args.dry_run:
            url = _run_url()
            notify_failure(settings, "⚠️ <b>AI Daily Digest failed today.</b>\n"
                           f"{esc(type(e).__name__)}: {esc(str(e)[:200])}" + (f"\n{url}" if url else ""))
        return 1
    finally:
        history.close()


def cmd_notify_failure(args, settings) -> int:
    """Called by the workflow when a step outside Python fails."""
    if FAILURE_MARKER.exists():
        return 0
    url = _run_url()
    notify_failure(settings, f"⚠️ <b>AI Daily Digest failed.</b>\n{esc(args.message)}" + (f"\n{url}" if url else ""))
    return 0


def cmd_rebuild_site(args, settings) -> int:
    write_assets(settings.site_dir)
    rebuild_index(settings.site_dir)
    print(f"Rebuilt {settings.site_dir / 'index.html'}")
    return 0


def cmd_status(args, settings) -> int:
    """On-time delivery and source health from the run log (success metrics)."""
    from datetime import timedelta

    tz = ZoneInfo(settings.get("timezone", "Asia/Kolkata"))
    history = History(settings.history_path)
    try:
        today = datetime.now(tz).date()
        start = (today - timedelta(days=args.days - 1)).isoformat()
        runs = history.runs_since(start)
        by_date: dict[str, dict] = {}
        for r in runs:
            if r["delivered"] or r["digest_date"] not in by_date:
                by_date[r["digest_date"]] = dict(r)
        on_time = streak = 0
        print(f"{'date':<11} {'delivered':<10} {'at (IST)':<9} {'on time':<8} {'kept':>5} {'failed':>6}  ranker / error")
        for k in range(args.days):
            day = (today - timedelta(days=args.days - 1 - k)).isoformat()
            r = by_date.get(day)
            if not r:
                print(f"{day:<11} {'no run':<10}")
                streak = 0
                continue
            at = datetime.fromisoformat(r["delivered_at"]).astimezone(tz) if r.get("delivered_at") else None
            ok = bool(r["delivered"] and at and (at.hour, at.minute) <= (8, 30))
            on_time += ok
            streak = streak + 1 if ok else 0
            print(f"{day:<11} {'yes' if r['delivered'] else 'NO':<10} {at.strftime('%H:%M') if at else '-':<9} "
                  f"{'yes' if ok else 'NO':<8} {r['items_after_filter'] or 0:>5} {r['collectors_failed'] or 0:>6}  "
                  f"{r['error'] or r['ranker'] or ''}")
        print(f"\nOn time: {on_time}/{args.days} days ({on_time / args.days:.0%}); current on-time streak: {streak} days")
        bad = [r for r in history.source_health() if r["consecutive_failures"]]
        if bad:
            print("\nSources currently failing:")
            for r in bad:
                print(f"  {r['source']}: {r['consecutive_failures']} runs in a row ({r['last_error']})")
    finally:
        history.close()
    return 0


def cmd_telegram_setup(args, settings) -> int:
    """Find the chat ID after you send your bot a message, then send a test."""
    import httpx

    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        print("Set TELEGRAM_BOT_TOKEN first (from @BotFather).")
        return 1
    data = httpx.get(f"https://api.telegram.org/bot{token}/getUpdates", timeout=20).json()
    if not data.get("ok"):
        print(f"Telegram said: {data.get('description')}")
        return 1
    chats = {}
    for u in data.get("result", []):
        chat = (u.get("message") or {}).get("chat") or {}
        if chat.get("type") == "private":
            chats[chat["id"]] = chat.get("username") or chat.get("first_name", "")
    if not chats:
        print("No private messages found. Open your bot in Telegram, send it any message, then rerun.")
        return 1
    for cid, who in chats.items():
        print(f"TELEGRAM_CHAT_ID={cid}   ({who})")
    if args.test:
        from .delivery.telegram import TelegramSender
        cid = os.environ.get("TELEGRAM_CHAT_ID") or str(next(iter(chats)))
        TelegramSender(token, cid).send_notice("✅ AI Daily Digest is connected to this chat.")
        print(f"Test message sent to {cid}.")
    return 0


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
    p.add_argument("--channel", choices=["telegram", "console"], help="override delivery.channel")
    p = sub.add_parser("check-sources", help="run each collector once and report")
    p.add_argument("--only", help="only sources whose name contains this text")
    p = sub.add_parser("notify-failure", help="send a failure notice (used by the workflow)")
    p.add_argument("--message", default="A workflow step failed.")
    sub.add_parser("rebuild-site", help="rewrite the archive index and stylesheet")
    p = sub.add_parser("telegram-setup", help="print your chat ID; --test sends a test message")
    p.add_argument("--test", action="store_true")
    p = sub.add_parser("status", help="on-time delivery and source health from the run log")
    p.add_argument("--days", type=int, default=7)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    # httpx logs full request URLs at INFO; Telegram URLs carry the bot token.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    settings = load_settings()
    commands = {"daily": cmd_daily, "check-sources": cmd_check_sources,
                "notify-failure": cmd_notify_failure, "rebuild-site": cmd_rebuild_site,
                "status": cmd_status, "telegram-setup": cmd_telegram_setup}
    return commands[args.command](args, settings)


if __name__ == "__main__":
    sys.exit(main())
