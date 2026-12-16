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
from .delivery import ConsoleSender, get_sender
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


def too_early(settings, now: datetime) -> bool:
    """True before delivery.earliest_send (local time, "HH:MM")."""
    earliest = str(settings.get("delivery.earliest_send", "07:30") or "")
    if not earliest:
        return False
    hh, mm = (int(x) for x in earliest.split(":"))
    local = now.astimezone(ZoneInfo(settings.get("timezone", "Asia/Kolkata")))
    return (local.hour, local.minute) < (hh, mm)


def make_newspaper(settings, digest, history) -> Path | None:
    """Build the PDF edition if enabled; None if disabled or it failed."""
    if not settings.get("newspaper.enabled", False) or not digest.stories:
        return None
    try:
        from .newspaper import build_newspaper
        return build_newspaper(
            digest, settings.get("newspaper.out_dir", "out"),
            title=settings.get("newspaper.title", "The AI Daily"),
            # Counting this one, whether or not it is recorded yet (dry runs).
            edition=history.count_delivered("daily") + (not history.already_delivered(digest.date)),
            front_stories=int(settings.get("newspaper.front_stories", 4)))
    except Exception as e:
        log.error("could not build the PDF edition: %s: %s", type(e).__name__, e)
        return None


def make_sunday(settings, w, history) -> Path | None:
    """Build the Sunday edition of the weekly rollup if enabled; None otherwise."""
    if not settings.get("newspaper.enabled", False) or not settings.get("newspaper.sunday", True) or not w.top:
        return None
    try:
        from .newspaper import build_sunday
        return build_sunday(
            w, settings.get("newspaper.out_dir", "out"),
            title=settings.get("newspaper.title", "The AI Daily"),
            edition=history.count_delivered("weekly") + (not history.already_delivered(w.end, kind="weekly")),
            base_url=settings.base_url)
    except Exception as e:
        log.error("could not build the Sunday edition: %s: %s", type(e).__name__, e)
        return None


def send_pdf(sender, pdf: Path | None, settings, label: str) -> bool:
    """Send a PDF edition; log, never raise, on failure."""
    if pdf is None:
        return False
    try:
        sender.send_document(pdf, caption=f"📰 <b>{esc(settings.get('newspaper.title', 'The AI Daily'))}</b>"
                                          f" · {esc(label)}")
        print(f"Sent the PDF edition {pdf.name}.")
        return True
    except Exception as e:
        log.error("could not send the PDF edition: %s", e)
        return False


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
        if not args.dry_run and not args.force and too_early(settings, now):
            # A scheduled run that GitHub started after midnight would otherwise
            # send tomorrow's digest in the night.
            print(f"Too early to send ({now.astimezone(tz):%H:%M} local, earliest "
                  f"{settings.get('delivery.earliest_send', '07:30')}); use --force to send now.")
            return 0
        # Steps 1-4
        digest = build_digest(settings, history, now=now)
        digest.page_url = page_url(settings.base_url, digest.date)
        if args.dry_run:
            print(render_console(digest))
            pdf = make_newspaper(settings, digest, history)
            if pdf:
                print(f"PDF edition: {pdf}")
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
        # The PDF edition goes after the messages, and its failure never
        # undoes or fails a delivered digest.
        pdf = make_newspaper(settings, digest, history)
        send_pdf(sender, pdf, settings, digest.date)
        try:  # fixed "latest" URLs for phone automations (README: iMessage)
            from .publish import publish_latest
            publish_latest(digest, settings.site_dir, pdf, settings.get("newspaper.title", "The AI Daily"),
                           settings.base_url)
        except Exception as e:
            log.error("could not write the latest files: %s", e)
        return 0
    except Exception as e:
        log.exception("daily run failed")
        try:
            history.record_run(run_at=now, kind="daily", digest_date=digest.date if digest else "",
                               items_collected=digest.items_collected if digest else 0,
                               items_after_filter=digest.items_after_filter if digest else 0,
                               collectors_failed=digest.collectors_failed if digest else 0,
                               delivered=False, error=f"{type(e).__name__}: {e}"[:500])
        except Exception:
            log.exception("could not record the failed run")  # never hide the original error
        if not args.dry_run:
            url = _run_url()
            notify_failure(settings, "⚠️ <b>AI Daily Digest failed today.</b>\n"
                           f"{esc(type(e).__name__)}: {esc(str(e)[:200])}" + (f"\n{url}" if url else ""))
        return 1
    finally:
        history.close()


def cmd_weekly(args, settings) -> int:
    from .publish import write_assets
    from .weekly import build_weekly, record_weekly, render_weekly_page, render_weekly_telegram

    history = History(settings.history_path)
    now = datetime.now(timezone.utc)
    sender = get_sender(settings, "console" if args.dry_run else args.channel)
    try:
        tz = ZoneInfo(settings.get("timezone", "Asia/Kolkata"))
        today = now.astimezone(tz).date().isoformat()
        if not args.dry_run and not args.force and history.already_delivered(today, kind="weekly"):
            print(f"Weekly rollup for {today} was already delivered; use --force to send again.")
            return 0
        w = build_weekly(settings, history, now=now)
        base = settings.base_url
        w.page_url = f"{base}/weekly/{w.week}.html" if base else ""
        messages = render_weekly_telegram(w, base)
        if args.dry_run:
            ConsoleSender().send_digest(messages)
            pdf = make_sunday(settings, w, history)
            if pdf:
                print(f"Sunday edition: {pdf}")
            return 0
        site = settings.site_dir
        write_assets(site)
        (site / "weekly").mkdir(exist_ok=True)
        (site / "weekly" / f"{w.week}.html").write_text(render_weekly_page(w))
        rebuild_index(site)
        sender.send_digest(messages)
        record_weekly(history, w)
        history.record_run(run_at=now, kind="weekly", digest_date=today, items_collected=len(w.top),
                           items_after_filter=len(w.tier3), collectors_failed=0, delivered=True)
        print(f"Weekly rollup delivered: {len(w.top)} stories, {len(w.picks)} picks, "
              f"{len(w.tier3)} tier 3 items, {len(messages)} messages.")
        sunday_pdf = make_sunday(settings, w, history)
        send_pdf(sender, sunday_pdf, settings, f"Sunday edition · {w.week}")
        if sunday_pdf:
            try:  # for the iPhone shortcut (latest.json: sunday_pdf_url)
                from .publish import publish_sunday_latest
                publish_sunday_latest(site, sunday_pdf, settings.base_url)
            except Exception as e:
                log.error("could not publish the Sunday edition link: %s", e)
        return 0
    except Exception as e:
        log.exception("weekly run failed")
        try:
            history.record_run(run_at=now, kind="weekly", digest_date="", items_collected=0,
                               items_after_filter=0, collectors_failed=0, delivered=False,
                               error=f"{type(e).__name__}: {e}"[:500])
        except Exception:
            log.exception("could not record the failed run")
        if not args.dry_run:
            notify_failure(settings, "⚠️ <b>AI Weekly Rollup failed.</b>\n"
                           f"{esc(type(e).__name__)}: {esc(str(e)[:200])}")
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

        sent = history.sent_between(start, today.isoformat())
        ranked = [r for r in sent if r["rank"] is not None]
        areas = {r["focus_area"] for r in ranked}
        from .models import FOCUS_AREAS
        missing = [a for a in FOCUS_AREAS if a not in areas]
        print(f"Focus areas covered: {len(FOCUS_AREAS) - len(missing)}/7"
              + (f" (missing: {', '.join(missing)})" if missing else " (all seven)"))
        dup = history.db.execute(
            "SELECT COUNT(*) FROM (SELECT url_hash FROM sent WHERE digest_date >= ? AND rank IS NOT NULL"
            " GROUP BY url_hash HAVING COUNT(DISTINCT digest_date) > 1)", (start,)).fetchone()[0]
        print(f"Repeated stories: {dup}")
        updates = sum(1 for r in ranked if r["is_update"])
        if updates:
            print(f"Stories labelled Update: {updates}")
        _print_spot_checks(start)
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


def _print_spot_checks(start: str):
    """Relevance metric: at least 20 of 25 judged useful (spotchecks.yaml)."""
    import yaml

    path = Path(__file__).resolve().parent.parent / "spotchecks.yaml"
    if not path.exists():
        return
    checks = [c for c in (yaml.safe_load(path.read_text()) or {}).get("spot_checks", []) or []
              if c and str(c.get("date", "")) >= start]
    if not checks:
        print("Spot checks: none recorded in this period (spotchecks.yaml)")
        return
    for c in checks:
        useful, total = c.get("useful"), c.get("total", 25)
        flag = "meets target" if useful is not None and useful >= 20 else "below target"
        print(f"Spot check {c['date']}: {useful}/{total} useful ({flag}); missed: {len(c.get('missed') or [])}")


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


def cmd_check_models(args, settings) -> int:
    """Send each configured Gemini model a tiny request with GEMINI_API_KEY."""
    import httpx
    from .rank import GEMINI_URL
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        print("GEMINI_API_KEY is not set.")
        return 1
    models = [settings.gemini_model] + list(settings.get("ranking.fallback_models") or [])
    body = {"contents": [{"role": "user", "parts": [{"text": "Reply with the word OK."}]}]}
    bad = 0
    with httpx.Client(timeout=60) as client:
        for i, model in enumerate(models):
            role = "main  " if i == 0 else "backup"
            try:
                r = client.post(GEMINI_URL.format(model=model), json=body,
                                headers={"x-goog-api-key": key})
                if r.status_code == 200:
                    verdict = "OK"
                else:
                    try:
                        msg = r.json().get("error", {}).get("message", "")
                    except ValueError:
                        msg = r.text
                    busy = r.status_code in (429, 500, 503)
                    verdict = (f"{'BUSY (usable, try later)' if busy else 'NOT USABLE'}"
                               f" {r.status_code}: {msg[:160]}")
                    bad += not busy
            except httpx.HTTPError as e:
                verdict, bad = f"ERROR {type(e).__name__}", bad + 1
            print(f"{role} {model:32} {verdict}")
    return 1 if bad else 0


def cmd_newspaper(args, settings) -> int:
    """Rebuild a delivered day's PDF edition from the history; --send sends it."""
    history = History(settings.history_path)
    try:
        tz = ZoneInfo(settings.get("timezone", "Asia/Kolkata"))
        day = args.date or datetime.now(timezone.utc).astimezone(tz).date().isoformat()
        settings.raw.setdefault("newspaper", {})["enabled"] = True
        if args.weekly:
            from .weekly import build_weekly, tier3_from_history
            when = datetime.fromisoformat(day + "T12:00:00").replace(tzinfo=tz)
            if not history.already_delivered(day, kind="weekly"):
                print(f"No weekly rollup was delivered on {day}.")
                return 1
            w = build_weekly(settings, history, now=when, include_tier3=False)
            w.tier3 = tier3_from_history(history, w.end)
            w.page_url = f"{settings.base_url}/weekly/{w.week}.html" if settings.base_url else ""
            pdf = make_sunday(settings, w, history)
            if pdf is None:
                return 1
            print(f"Sunday edition: {pdf}")
            return 0 if not args.send or send_pdf(get_sender(settings), pdf, settings,
                                                  f"Sunday edition · {w.week}") else 1
        digest = history.delivered_digest(day)
        if digest is None:
            print(f"No delivered digest for {day}.")
            return 1
        digest.page_url = page_url(settings.base_url, day)
        pdf = make_newspaper(settings, digest, history)
        if pdf is None:
            return 1
        print(f"PDF edition: {pdf}")
        if args.send:
            get_sender(settings).send_document(
                pdf, caption=f"📰 <b>{esc(settings.get('newspaper.title', 'The AI Daily'))}</b> · {esc(day)}")
            print("Sent.")
        return 0
    finally:
        history.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="digest", description="AI Daily Digest")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("daily", help="build and deliver today's digest")
    p.add_argument("--dry-run", action="store_true", help="print only; write nothing")
    p.add_argument("--force", action="store_true", help="run even if today's digest was delivered")
    p.add_argument("--channel", choices=["telegram", "console"], help="override delivery.channel")
    p = sub.add_parser("weekly", help="build and deliver the Sunday rollup")
    p.add_argument("--dry-run", action="store_true", help="print only; write nothing")
    p.add_argument("--force", action="store_true", help="run even if this week's rollup was delivered")
    p.add_argument("--channel", choices=["telegram", "console"], help="override delivery.channel")
    p = sub.add_parser("check-sources", help="run each collector once and report")
    p.add_argument("--only", help="only sources whose name contains this text")
    p = sub.add_parser("notify-failure", help="send a failure notice (used by the workflow)")
    p.add_argument("--message", default="A workflow step failed.")
    sub.add_parser("rebuild-site", help="rewrite the archive index and stylesheet")
    p = sub.add_parser("telegram-setup", help="print your chat ID; --test sends a test message")
    p.add_argument("--test", action="store_true")
    p = sub.add_parser("newspaper", help="rebuild a delivered day's PDF edition from the history")
    p.add_argument("--date", help="YYYY-MM-DD (default: today)")
    p.add_argument("--send", action="store_true", help="also send it on the delivery channel")
    p.add_argument("--weekly", action="store_true", help="the Sunday edition of that day's weekly rollup")
    sub.add_parser("check-models", help="check the key can call the main and backup Gemini models")
    p = sub.add_parser("status", help="on-time delivery and source health from the run log")
    p.add_argument("--days", type=int, default=7)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    # httpx logs full request URLs at INFO; Telegram URLs carry the bot token.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    for noisy in ("fontTools", "weasyprint"):  # PDF edition internals
        logging.getLogger(noisy).setLevel(logging.ERROR)
    settings = load_settings()
    commands = {"daily": cmd_daily, "weekly": cmd_weekly, "check-sources": cmd_check_sources,
                "notify-failure": cmd_notify_failure, "rebuild-site": cmd_rebuild_site,
                "status": cmd_status, "check-models": cmd_check_models, "newspaper": cmd_newspaper, "telegram-setup": cmd_telegram_setup}
    return commands[args.command](args, settings)


if __name__ == "__main__":
    sys.exit(main())
