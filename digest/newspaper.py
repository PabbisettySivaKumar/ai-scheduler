"""The PDF edition: the day's digest laid out like a printed newspaper.

Front page: masthead, the lead story, the next stories in two columns and a
"Worth trying" box. Then "In brief": the rest of the stories by focus area.
Built with WeasyPrint (HTML + CSS to PDF) and the bundled Noto fonts (OFL).
"""
from __future__ import annotations

import re
from datetime import date as Date
from pathlib import Path

from .models import FOCUS_AREAS, FOCUS_LABELS, Digest, Story
from .render import esc, esc_attr

FONT_DIR = Path(__file__).parent / "fonts"


def _words(text: str, limit: int) -> str:
    words = text.split()
    return text if len(words) <= limit else " ".join(words[:limit]).rstrip(",;:") + "…"


def _body(s: Story, limit: int) -> str:
    """The paragraph under a headline: Gemini's summary, else the snippet."""
    text = (s.summary or "").strip()
    if not text:
        snippet = re.sub(r"\s+", " ", s.primary.snippet or "").strip()
        # A snippet that only repeats the headline adds nothing.
        if snippet and snippet.lower()[:40] != s.primary.title.lower()[:40]:
            text = snippet
    return _words(text, limit) if text else ""


def _kicker(s: Story) -> str:
    area = FOCUS_LABELS.get(s.focus_area, s.focus_area or "AI")
    label = "Update" if s.is_update else area
    return f"{label} · {s.primary.source}"


def _sources_line(s: Story) -> str:
    others = [x for x in s.sources if x != s.primary.source]
    if not others:
        return ""
    more = f" and {len(others) - 2} more" if len(others) > 2 else ""
    return f"Also reported by {', '.join(others[:2])}{more}."


def _article(s: Story, *, words: int, cls: str = "") -> str:
    p = s.primary
    body = _body(s, words)
    why = s.why_it_matters.strip()
    parts = [f'<article class="{cls}">',
             f'<p class="kicker">{esc(_kicker(s))}</p>',
             f'<h2><a href="{esc_attr(p.url)}">{esc(p.title)}</a></h2>']
    if body:
        parts.append(f"<p>{esc(body)}</p>")
    if why:
        parts.append(f'<p class="why"><b>Why it matters:</b> {esc(why)}</p>')
    also = _sources_line(s)
    if also:
        parts.append(f'<p class="also">{esc(also)}</p>')
    parts.append("</article>")
    return "".join(parts)


def _lead(s: Story) -> str:
    p = s.primary
    body = _body(s, 90)
    why = s.why_it_matters.strip()
    return (
        '<section class="lead">'
        f'<p class="kicker center">The lead · {esc(FOCUS_LABELS.get(s.focus_area, "AI"))}'
        f' · {esc(p.source)}</p>'
        f'<h1><a href="{esc_attr(p.url)}">{esc(p.title)}</a></h1>'
        + (f"<p>{esc(body)}</p>" if body else "")
        + (f'<p class="why"><b>Why it matters:</b> {esc(why)}</p>' if why else "")
        + (f'<p class="also center">{esc(_sources_line(s))}</p>' if _sources_line(s) else "")
        + "</section>"
    )


def _worth_box(d: Digest) -> str:
    if not d.worth_trying:
        return ""
    rows = "".join(
        f'<li><a href="{esc_attr(w.item.url)}">{esc(w.item.title)}</a>'
        f"<span>{esc(w.what_to_try)}</span></li>" for w in d.worth_trying)
    return ('<aside class="box"><p class="kicker">Worth trying today</p>'
            f"<ul>{rows}</ul></aside>")


def _in_brief(stories: list[Story]) -> str:
    if not stories:
        return ""
    groups = []
    order = list(FOCUS_AREAS) + sorted({s.focus_area for s in stories} - set(FOCUS_AREAS))
    for area in order:
        members = [s for s in stories if s.focus_area == area]
        if not members:
            continue
        items = "".join(
            f'<li><a href="{esc_attr(s.primary.url)}">{esc(s.primary.title)}</a>'
            f'<span class="src"> · {esc(s.primary.source)}</span>'
            + (f"<span>{esc(s.why_it_matters)}</span>" if s.why_it_matters else "")
            + "</li>" for s in members)
        groups.append(f'<div class="group"><h3>{esc(FOCUS_LABELS.get(area, area))}</h3><ul>{items}</ul></div>')
    return ('<section class="brief"><div class="rule-title"><span>In brief</span></div>'
            f'<div class="cols">{"".join(groups)}</div></section>')


def _css() -> str:
    font = FONT_DIR.as_uri()
    return f"""
@font-face {{ font-family: Serif; src: url({font}/NotoSerif-Regular.ttf); }}
@font-face {{ font-family: Serif; font-weight: bold; src: url({font}/NotoSerif-Bold.ttf); }}
@font-face {{ font-family: Serif; font-style: italic; src: url({font}/NotoSerif-Italic.ttf); }}
@font-face {{ font-family: Sans; src: url({font}/NotoSans-Regular.ttf); }}
@font-face {{ font-family: Sans; font-weight: bold; src: url({font}/NotoSans-Bold.ttf); }}
@page {{
  size: 8.5in 11in; margin: 0.45in 0.5in 0.55in;
  background: #f7f1e3;
  @bottom-left {{ content: string(footer); font: 7.5pt Sans; color: #555; }}
  @bottom-right {{ content: "Page " counter(page) " of " counter(pages); font: 7.5pt Sans; color: #555; }}
}}
html {{ font-family: Serif; font-size: 10pt; color: #1d1b17; line-height: 1.38; }}
body {{ margin: 0; }}
a {{ color: inherit; text-decoration: none; }}
.footer {{ string-set: footer content(); height: 0; overflow: hidden; margin: 0; }}
.masthead {{ border-top: 3pt solid #1d1b17; border-bottom: 3pt solid #1d1b17; padding: 0; }}
.mast-row, .dateline {{ width: 100%; border-collapse: collapse; }}
.mast-row {{ border-bottom: 0.75pt solid #1d1b17; }}
.mast-row td {{ vertical-align: middle; padding: 6pt 0 5pt; }}
.ear {{ font: 7.5pt Sans; letter-spacing: 0.06em; text-transform: uppercase; width: 1.6in; line-height: 1.35; }}
.ear.right {{ text-align: right; }}
.title {{ font: bold 40pt/1 Serif; letter-spacing: -0.01em; text-align: center; }}
.dateline td {{ font: 7.5pt Sans; letter-spacing: 0.06em; text-transform: uppercase; padding: 3pt 0; }}
.dateline td + td {{ text-align: right; }}
.kicker {{ font: bold 7pt Sans; letter-spacing: 0.12em; text-transform: uppercase; margin: 0 0 2pt; color: #3a352c; }}
.center {{ text-align: center; }}
.lead {{ padding: 9pt 0.45in 8pt; border-bottom: 0.75pt solid #8a7f6a; }}
.lead h1 {{ font: bold 25pt/1.12 Serif; text-align: center; margin: 2pt 0 7pt; }}
.lead p {{ font-size: 10.5pt; margin: 0 0 4pt; }}
.brief .cols {{ break-before: avoid; }}
.cols {{ columns: 2; column-gap: 0.3in; column-rule: 0.75pt solid #8a7f6a; margin-top: 8pt; }}
article {{ break-inside: avoid; border-bottom: 0.6pt solid #b9ae98; padding-bottom: 6pt; margin-bottom: 7pt; }}
article h2 {{ font: bold 13pt/1.18 Serif; margin: 0 0 3pt; }}
article p {{ margin: 0 0 3pt; text-align: justify; hyphens: auto; }}
.why {{ font-style: italic; }}
.also {{ font: 7.5pt Sans; color: #5a5348; margin: 2pt 0 0; }}
.box {{ break-inside: avoid; background: #ebdfc6; border-top: 2.5pt solid #1d1b17; padding: 6pt 8pt 4pt; margin-bottom: 7pt; }}
.box ul, .brief ul {{ list-style: none; margin: 0; padding: 0; }}
.box li {{ margin: 0 0 5pt; }}
.box li a {{ font-weight: bold; display: block; }}
.box li span {{ font-size: 9pt; }}
.brief {{ margin-top: 4pt; }}
.rule-title {{ break-after: avoid; border-top: 3pt solid #1d1b17; border-bottom: 0.75pt solid #1d1b17; text-align: center;
  font: bold 16pt Serif; padding: 3pt 0; }}
.group {{ margin-bottom: 8pt; }}
.group h3 {{ font: bold 7.5pt Sans; letter-spacing: 0.12em; text-transform: uppercase;
  border-bottom: 0.75pt solid #1d1b17; padding-bottom: 2pt; margin: 0 0 4pt; break-after: avoid; }}
.brief li {{ break-inside: avoid; margin: 0 0 5pt; font-size: 9pt; }}
.brief li a {{ font-weight: bold; font-size: 9.5pt; }}
.brief li .src {{ font: 7pt Sans; color: #5a5348; }}
.brief li span:not(.src) {{ display: block; }}
"""


def _document(*, title: str, doc_title: str, footer: str, ear_left: str, ear_right: str,
              date_left: str, date_right: str, body: str, extra_css: str = "") -> str:
    """The page shell shared by the daily and Sunday editions. Ears are HTML."""
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>{esc(doc_title)}</title>
<style>{_css()}{extra_css}</style></head><body>
<p class="footer">{esc(footer)}</p>
<header class="masthead">
  <table class="mast-row"><tr>
    <td class="ear">{ear_left}</td>
    <td class="title">{esc(title)}</td>
    <td class="ear right">{ear_right}</td>
  </tr></table>
  <table class="dateline"><tr><td>{esc(date_left)}</td><td>{esc(date_right)}</td></tr></table>
</header>
{body}
</body></html>"""


def _slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "digest"


def _write_pdf(html: str, path: Path) -> Path:
    from weasyprint import HTML  # imported here: only this step needs Pango

    path.parent.mkdir(parents=True, exist_ok=True)
    HTML(string=html, base_url=str(FONT_DIR)).write_pdf(path)
    return path


def render_newspaper_html(d: Digest, *, title: str = "The AI Daily", edition: int | None = None,
                          front_stories: int = 4) -> str:
    day = Date.fromisoformat(d.date)
    weekday = day.strftime("%A")
    dateline = f"{weekday}, {day.day} {day.strftime('%B %Y')}"
    stories = d.stories
    lead, front, rest = (stories[:1], stories[1:1 + front_stories], stories[1 + front_stories:])
    n = len(stories)
    ear_right = f"{n} {'story' if n == 1 else 'stories'}<br>{len(d.worth_trying)} to try"
    no = f"No. {edition} · " if edition else ""
    footer = f"{title} · {d.date} · ranked by {d.ranker.split(' (')[0]}"
    if d.page_url:
        footer += f" · {d.page_url}"
    if not stories:
        body = '<p class="center" style="margin-top:1in">No important AI news in the last 24 hours.</p>'
    else:
        body = (_lead(lead[0])
                + '<div class="cols">'
                + "".join(_article(s, words=55) for s in front)
                + _worth_box(d)
                + "</div>"
                + _in_brief(rest))
    return _document(title=title, doc_title=f"{title} — {d.date}", footer=footer,
                     ear_left=f"{esc(weekday)}<br>edition", ear_right=ear_right,
                     date_left=dateline, date_right=f"{no}AI news, ranked for you", body=body)


def build_newspaper(d: Digest, out_dir: Path | str, *, title: str = "The AI Daily",
                    edition: int | None = None, front_stories: int = 4) -> Path:
    """Write the PDF edition and return its path."""
    path = Path(out_dir) / f"{_slug(title)}-{d.date}.pdf"
    html = render_newspaper_html(d, title=title, edition=edition, front_stories=front_stories)
    return _write_pdf(html, path)


# ------------------------------------------------------------ Sunday edition
SUNDAY_CSS = """
.ribbon { text-align: center; font: bold 8pt Sans; letter-spacing: 0.3em; text-transform: uppercase;
  background: #1d1b17; color: #f7f1e3; padding: 3pt 0; margin: 0; }
.rank { font: bold 22pt/1 Serif; color: #8a7f6a; float: left; width: 30pt; margin: 1pt 4pt 0 0; }
.ranked h2, .ranked .kicker { margin-left: 34pt; }
.ranked p { margin-left: 34pt; }
.days { font: 8pt Sans; color: #3a352c; }
.days a { text-decoration: underline; }
"""


def _when(date: str) -> str:
    return Date.fromisoformat(date).strftime("%A")


def _weekly_body_text(e) -> str:
    return _words((getattr(e, "summary", "") or "").strip(), 55)


def _weekly_lead(e) -> str:
    body = _weekly_body_text(e)
    return (
        '<section class="lead">'
        f'<p class="kicker center">Story of the week · {esc(FOCUS_LABELS.get(e.focus_area, "AI"))}'
        f' · {esc(e.source)} · {esc(_when(e.date))}</p>'
        f'<h1><a href="{esc_attr(e.url)}">{esc(e.title)}</a></h1>'
        + (f"<p>{esc(body)}</p>" if body else "")
        + (f'<p class="why"><b>Why it matters:</b> {esc(e.why)}</p>' if e.why else "")
        + "</section>")


def _weekly_article(n: int, e) -> str:
    body = _weekly_body_text(e)
    return (
        '<article class="ranked">'
        f'<span class="rank">{n}</span>'
        f'<p class="kicker">{esc(FOCUS_LABELS.get(e.focus_area, "AI"))} · {esc(e.source)} · {esc(_when(e.date))}</p>'
        f'<h2><a href="{esc_attr(e.url)}">{esc(e.title)}</a></h2>'
        + (f"<p>{esc(body)}</p>" if body else "")
        + (f'<p class="why">{esc(e.why)}</p>' if e.why else "")
        + "</article>")


def _list_box(label: str, rows: list[tuple[str, str, str]]) -> str:
    """A shaded box of (title, url, line) rows."""
    if not rows:
        return ""
    items = "".join(f'<li><a href="{esc_attr(u)}">{esc(t)}</a>' + (f"<span>{esc(x)}</span>" if x else "")
                    + "</li>" for t, u, x in rows)
    return f'<aside class="box"><p class="kicker">{esc(label)}</p><ul>{items}</ul></aside>'


def render_sunday_html(w, *, title: str = "The AI Daily", edition: int | None = None,
                       base_url: str = "") -> str:
    """The weekly rollup as a Sunday edition: story of the week, the rest of
    the top 10 numbered in two columns, the week's picks, the long reads
    (tier 3) and links to the week's daily editions."""
    end, start = Date.fromisoformat(w.end), Date.fromisoformat(w.start)
    span = (f"{start.day} {start.strftime('%B')} – {end.day} {end.strftime('%B %Y')}"
            if start.month != end.month else f"{start.day}–{end.day} {end.strftime('%B %Y')}")
    week_no = w.week.split("-W")[-1].lstrip("0")
    no = f"No. {edition} · " if edition else ""
    footer = f"{title} · Sunday edition · {w.week}" + (f" · {w.page_url}" if w.page_url else "")
    if not w.top:
        body = '<p class="center" style="margin-top:1in">No stories were delivered this week.</p>'
    else:
        day_links = " · ".join(
            f'<a href="{esc_attr(f"{base_url}/{d}.html")}">{esc(_when(d))}</a>' if base_url else esc(_when(d))
            for d in w.days)
        body = (
            '<p class="ribbon">The week in AI</p>'
            + _weekly_lead(w.top[0])
            + '<div class="cols">'
            + "".join(_weekly_article(n, e) for n, e in enumerate(w.top[1:], 2))
            + _list_box("Worth trying this week", [(e.title, e.url, line) for e, line in w.picks])
            + _list_box("Long reads & benchmarks", [(e.title, e.url, e.why) for e in w.tier3])
            + (f'<aside class="box"><p class="kicker">This week\'s daily editions</p>'
               f'<p class="days">{day_links}</p></aside>' if w.days else "")
            + "</div>")
    return _document(title=title, doc_title=f"{title} — Sunday edition {w.week}", footer=footer,
                     ear_left="Sunday<br>edition", ear_right=f"Week {esc(week_no)}<br>top {len(w.top)}",
                     date_left=f"Sunday, {end.day} {end.strftime('%B %Y')}",
                     date_right=f"{no}{span}", body=body, extra_css=SUNDAY_CSS)


def build_sunday(w, out_dir: Path | str, *, title: str = "The AI Daily", edition: int | None = None,
                 base_url: str = "") -> Path:
    """Write the Sunday edition PDF and return its path."""
    path = Path(out_dir) / f"{_slug(title)}-sunday-{w.end}.pdf"
    return _write_pdf(render_sunday_html(w, title=title, edition=edition, base_url=base_url), path)
