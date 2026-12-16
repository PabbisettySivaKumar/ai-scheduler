"""Telegram rendering and sending, digest pages, failure notice (D1-D5)."""
import json

import httpx
import pytest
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
    assert cli.main(["daily", "--force"]) == 1  # --force: independent of the time of day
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


# ------------------------------------------------------- PDF edition
def _paper_digest():
    from digest.models import Digest, Story, WorthTrying
    stories = []
    for k in range(9):
        it = make_item(title=f"Story number {k} <with> & symbols", url=f"https://example.com/{k}",
                       snippet="Something happened today. " * 30)
        s = Story(id=k, primary=it, items=[it], score=90 - k, why_it_matters=f"Why {k}.",
                  focus_area=["models", "india", "fintech"][k % 3])
        if k == 0:
            s.summary = "The lead summary in two sentences. It says what happened."
        stories.append(s)
    picks = [WorthTrying(0, stories[0].primary, "Try it out.")]
    return Digest(date="2026-12-16", run_at=NOW, stories=stories, worth_trying=picks, items_collected=10,
                  items_after_filter=9, collectors_total=1, collectors_failed=0, failed_sources=[],
                  unhealthy_sources=[], ranker="gemini:test (x)")


def test_newspaper_html_layout():
    from digest.newspaper import render_newspaper_html
    html = render_newspaper_html(_paper_digest(), title="The AI Daily", edition=12, front_stories=4)
    assert "Wednesday, 16 December 2026" in html and "No. 12" in html
    assert "The lead summary in two sentences." in html            # summary preferred
    assert "&lt;with&gt; &amp; symbols" in html                    # escaped
    assert html.count("<article") == 4                              # front page
    assert "In brief" in html and "Story number 8" in html          # the rest
    assert "Worth trying today" in html and "Try it out." in html
    assert "ranked by gemini:test</p>" in html                       # reason trimmed


def test_newspaper_pdf_builds(tmp_path):
    try:
        import weasyprint  # noqa: F401
    except (ImportError, OSError):
        pytest.skip("WeasyPrint or Pango not installed")
    from digest.newspaper import build_newspaper
    path = build_newspaper(_paper_digest(), tmp_path, edition=1)
    assert path.name == "the-ai-daily-2026-12-16.pdf" and path.read_bytes().startswith(b"%PDF")


def test_telegram_sends_document(tmp_path):
    from digest.delivery.telegram import TelegramSender
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.7 test")
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"ok": True, "result": {}})

    sender = TelegramSender("TOKEN", "42", client=httpx.Client(transport=httpx.MockTransport(handler)))
    sender.send_document(pdf, caption="<b>The AI Daily</b>")
    assert seen[0].url.path.endswith("/sendDocument")
    body = seen[0].content
    assert b'name="document"; filename="paper.pdf"' in body and b"%PDF-1.7 test" in body


def test_delivered_digest_rebuilt_from_history():
    from digest.history import History
    h = History(":memory:")
    d = _paper_digest()
    for s in d.stories:
        s.primary.url_hash = url_hash(s.primary.url)
    h.record_sent(d)
    h.record_run(run_at=NOW, kind="daily", digest_date=d.date, items_collected=10, items_after_filter=9,
                 collectors_failed=0, delivered=True, ranker="gemini:test")
    back = h.delivered_digest(d.date)
    assert [s.primary.title for s in back.stories] == [s.primary.title for s in d.stories]
    assert back.stories[0].summary.startswith("The lead summary")
    assert back.worth_trying[0].what_to_try == "Try it out."
    assert h.delivered_digest("2026-01-01") is None and h.count_delivered() == 1
    h.close()


def test_latest_files(tmp_path):
    import json as _json
    from digest.publish import publish_latest
    d = _paper_digest()
    d.page_url = "https://me.github.io/d/2026-12-16.html"
    site = tmp_path / "site"
    for day in range(8, 17):  # nine editions: only the last seven stay
        pdf = tmp_path / f"the-ai-daily-2026-12-{day:02d}.pdf"
        pdf.write_bytes(b"%PDF-1.7")
        publish_latest(d, site, pdf, base_url="https://me.github.io/d")
    kept = sorted(f.name for f in (site / "editions").iterdir())
    assert kept[0] == "the-ai-daily-2026-12-10.pdf" and len(kept) == 7
    text = (site / "latest.txt").read_text()
    assert text.startswith("📰 The AI Daily · Wed 16 Dec 2026")
    assert "1. Story number 0 <with> & symbols" in text and "+4 more stories in the PDF." in text
    assert text.rstrip().endswith("https://me.github.io/d/2026-12-16.html")
    assert (site / "latest.pdf").read_bytes() == b"%PDF-1.7"
    meta = _json.loads((site / "latest.json").read_text())
    assert meta["date"] == "2026-12-16"
    assert meta["pdf_url"] == "https://me.github.io/d/editions/the-ai-daily-2026-12-16.pdf"


def test_sunday_link_set_then_cleared(tmp_path):
    import json as _json
    from digest.publish import publish_latest, publish_sunday_latest
    site = tmp_path / "site"
    daily = tmp_path / "the-ai-daily-2026-12-20.pdf"
    daily.write_bytes(b"%PDF")
    sunday = tmp_path / "the-ai-daily-sunday-2026-12-20.pdf"
    sunday.write_bytes(b"%PDF")
    d = _paper_digest()
    publish_latest(d, site, daily, base_url="https://me.github.io/d")
    assert _json.loads((site / "latest.json").read_text())["sunday_pdf_url"] == ""
    publish_sunday_latest(site, sunday, "https://me.github.io/d")
    meta = _json.loads((site / "latest.json").read_text())
    assert meta["sunday_pdf_url"] == "https://me.github.io/d/editions/the-ai-daily-sunday-2026-12-20.pdf"
    assert meta["pdf_url"].endswith("the-ai-daily-2026-12-20.pdf")      # daily link kept
    assert (site / "editions" / sunday.name).exists()
    publish_latest(d, site, daily, base_url="https://me.github.io/d")  # Monday's run
    assert _json.loads((site / "latest.json").read_text())["sunday_pdf_url"] == ""
