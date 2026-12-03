"""Telegram rendering and sending, digest pages, failure notice (D1-D5)."""
import json

import httpx
from conftest import NOW, make_item

from digest.delivery.telegram import TelegramError, TelegramSender
from digest.models import Digest, Story, WorthTrying
from digest.normalize import url_hash
from digest.publish import publish_daily, rebuild_index
from digest.render import TELEGRAM_LIMIT, render_page, render_telegram


def digest_with(n, long_urls=False, date="2026-12-04"):
    stories = []
    for k in range(n):
        url = f"https://news.google.com/rss/articles/{'X' * 700}{k}" if long_urls else f"https://e.com/{k}"
        it = make_item(f"Headline <{k}> & more", url, source="Outlet", focus="india")
        it.url_hash = url_hash(url)
        st = Story(id=k, primary=it, items=[it, it], focus_area="india", score=90 - k,
                   why_it_matters="Because it matters " * 3)
        stories.append(st)
    picks = [WorthTrying(0, stories[0].primary, "Try it today")] if n else []
    return Digest(date=date, run_at=NOW, stories=stories, worth_trying=picks, items_collected=100,
                  items_after_filter=40, collectors_total=26, collectors_failed=1,
                  failed_sources=["Broken feed"], page_url="https://me.github.io/digest/2026-12-04.html")


def test_telegram_messages_in_rank_order_under_cap():
    msgs = render_telegram(digest_with(25), per_message=5)
    assert len(msgs) == 6                                   # 5 x 5 stories + tail
    assert msgs[0].startswith("<b>🗞 AI Daily Digest")
    joined = "\n".join(msgs)
    positions = [joined.index(f"<b>{k}. ") for k in range(1, 26)]
    assert positions == sorted(positions)
    assert "Worth trying" in msgs[-1] and "Full digest page" in msgs[-1]
    assert all(len(m) < TELEGRAM_LIMIT for m in msgs)
    assert "&lt;3&gt; &amp; more" in joined                # HTML escaped


def test_telegram_splits_when_messages_get_long():
    msgs = render_telegram(digest_with(25, long_urls=True), per_message=5)
    assert all(len(m) < TELEGRAM_LIMIT for m in msgs)
    assert len(msgs) > 6
    assert sum(m.count("</a>") for m in msgs[:-1]) == 25


def test_quiet_day_message():
    msgs = render_telegram(digest_with(0))
    assert len(msgs) == 1 and "quiet day" in msgs[0]


def test_telegram_sender_retries_on_429(monkeypatch):
    monkeypatch.setattr("digest.delivery.telegram.time.sleep", lambda s: None)
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        if len(calls) == 1:
            return httpx.Response(429, json={"ok": False, "parameters": {"retry_after": 1}})
        return httpx.Response(200, json={"ok": True})

    sender = TelegramSender("TOKEN", "42", client=httpx.Client(transport=httpx.MockTransport(handler)), pause=0)
    sender.send_digest(["one", "two"])
    assert [c["text"] for c in calls] == ["one", "one", "two"]
    assert calls[0]["chat_id"] == "42" and calls[0]["parse_mode"] == "HTML"
    assert calls[0]["link_preview_options"] == {"is_disabled": True}


def test_telegram_error_hides_token():
    sender = TelegramSender("SECRET-TOKEN", "42", client=httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(400, json={"ok": False, "description": "Bad Request: can't parse entities"}))))
    try:
        sender.send_notice("x")
    except TelegramError as e:
        assert "SECRET-TOKEN" not in str(e) and "parse entities" in str(e)
    else:
        raise AssertionError("expected TelegramError")


def test_page_and_archive(tmp_path):
    d = digest_with(3)
    html = render_page(d)
    assert html.count('<a class="title"') == 3
    assert "covered by 2 sources" not in html  # same outlet twice counts once
    assert "Broken feed" in html and "26 collectors" in html
    publish_daily(d, tmp_path)
    publish_daily(digest_with(2, date="2026-12-05"), tmp_path)
    (tmp_path / "weekly").mkdir()
    (tmp_path / "weekly" / "2026-W49.html").write_text("x")
    rebuild_index(tmp_path)
    index = (tmp_path / "index.html").read_text()
    assert index.index("2026-12-05.html") < index.index("2026-12-04.html")
    assert "3 stories" in index and "Week 49, 2026" in index
    assert (tmp_path / "style.css").exists() and (tmp_path / ".nojekyll").exists()


def test_daily_failure_sends_notice(monkeypatch, tmp_path):
    from digest import __main__ as cli

    notices = []

    class FakeSender:
        name = "fake"
        def send_digest(self, messages): raise RuntimeError("telegram down <now>")
        def send_notice(self, text): notices.append(text)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DIGEST_HISTORY", str(tmp_path / "h.sqlite"))
    monkeypatch.setenv("DIGEST_SITE_DIR", str(tmp_path / "site"))
    monkeypatch.setattr(cli, "get_sender", lambda settings, channel=None: FakeSender())
    monkeypatch.setattr(cli, "build_digest", lambda settings, history, now: digest_with(3))
    assert cli.main(["daily"]) == 1
    assert len(notices) == 1 and "telegram down &lt;now&gt;" in notices[0]
    # The workflow-level notice is skipped because one was already sent.
    assert cli.main(["notify-failure"]) == 0 and len(notices) == 1
    from digest.history import History
    h = History(tmp_path / "h.sqlite")
    assert not h.already_delivered("2026-12-04")
    assert h.sent_hashes([s.primary.url_hash for s in digest_with(3).stories]) == set()


def test_daily_success_records_history(monkeypatch, tmp_path):
    from digest import __main__ as cli

    sent = []

    class FakeSender:
        name = "fake"
        def send_digest(self, messages): sent.extend(messages)
        def send_notice(self, text): raise AssertionError("no notice expected")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DIGEST_HISTORY", str(tmp_path / "h.sqlite"))
    monkeypatch.setenv("DIGEST_SITE_DIR", str(tmp_path / "site"))
    monkeypatch.setattr(cli, "get_sender", lambda settings, channel=None: FakeSender())
    monkeypatch.setattr(cli, "build_digest", lambda settings, history, now: digest_with(7))
    monkeypatch.setattr(cli, "datetime", type("D", (), {"now": staticmethod(lambda tz=None: NOW)}))
    assert cli.main(["daily"]) == 0
    assert sent and (tmp_path / "site" / "2026-12-04.html").exists()
    # A second run the same day does nothing without --force.
    sent.clear()
    assert cli.main(["daily"]) == 0 and sent == []
