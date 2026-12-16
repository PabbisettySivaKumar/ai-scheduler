"""Static digest pages for GitHub Pages: one page per day plus an archive (D4)."""
from __future__ import annotations

import re
import shutil
from datetime import date as Date
from pathlib import Path

from .models import Digest
from .render import PAGE_CSS, render_index, render_page

DAY_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.html$")
WEEK_RE = re.compile(r"^(\d{4}-W\d{2})\.html$")
COUNT_RE = re.compile(r"· (\d+) stories</p>")


def page_url(base_url: str, date: str) -> str:
    return f"{base_url}/{date}.html" if base_url else ""


def write_assets(site: Path):
    site.mkdir(parents=True, exist_ok=True)
    (site / "style.css").write_text(PAGE_CSS.strip() + "\n")
    (site / ".nojekyll").write_text("")


def rebuild_index(site: Path):
    daily = []
    for f in site.iterdir():
        m = DAY_RE.match(f.name)
        if m:
            c = COUNT_RE.search(f.read_text())
            daily.append((m.group(1), int(c.group(1)) if c else 0))
    daily.sort(reverse=True)
    weekly = []
    wdir = site / "weekly"
    if wdir.exists():
        for f in wdir.iterdir():
            m = WEEK_RE.match(f.name)
            if m:
                year, week = m.group(1).split("-W")
                weekly.append((m.group(1), f"Week {int(week)}, {year}"))
    weekly.sort(reverse=True)
    (site / "index.html").write_text(render_index(daily, weekly))


def publish_daily(d: Digest, site: Path) -> Path:
    write_assets(site)
    path = site / f"{d.date}.html"
    path.write_text(render_page(d))
    rebuild_index(site)
    return path


def latest_text(d: Digest, top: int = 5, title: str = "The AI Daily") -> str:
    """A short plain-text summary for phone automations (latest.txt)."""
    day = Date.fromisoformat(d.date)
    lines = [f"📰 {title} · {day.strftime('%a')} {day.day} {day.strftime('%b %Y')}", ""]
    for n, s in enumerate(d.stories[:top], 1):
        lines.append(f"{n}. {s.primary.title}")
        if s.why_it_matters:
            lines.append(f"   {s.why_it_matters}")
    more = len(d.stories) - top
    if more > 0:
        lines += ["", f"+{more} more stories in the PDF."]
    if d.page_url:
        lines += ["", d.page_url]
    return "\n".join(lines) + "\n"


EDITIONS_KEPT = 7


def publish_latest(d: Digest, site: Path, pdf: Path | None, title: str = "The AI Daily",
                   base_url: str = "") -> None:
    """Fixed URLs for the newest edition: latest.txt, latest.pdf and
    latest.json. The PDF is also published as editions/<name>-<date>.pdf, so
    a download is named by its date; latest.json gives that URL (pdf_url).
    Only the last EDITIONS_KEPT dated PDFs stay on the site."""
    import json

    site.mkdir(parents=True, exist_ok=True)
    (site / "latest.txt").write_text(latest_text(d, title=title))
    dated = ""
    if pdf is not None and pdf.exists():
        shutil.copyfile(pdf, site / "latest.pdf")
        editions = site / "editions"
        editions.mkdir(exist_ok=True)
        shutil.copyfile(pdf, editions / pdf.name)
        for old in sorted(editions.glob("*.pdf"), key=lambda f: f.name[-14:-4])[:-EDITIONS_KEPT]:
            old.unlink()
        dated = f"{base_url}/editions/{pdf.name}" if base_url else f"editions/{pdf.name}"
    (site / "latest.json").write_text(json.dumps(
        {"date": d.date, "stories": len(d.stories), "page": d.page_url,
         "pdf": bool(dated), "pdf_url": dated,
         "sunday_pdf_url": ""}) + "\n")  # filled in by the weekly run on Sundays


def publish_sunday_latest(site: Path, pdf: Path, base_url: str = "") -> str:
    """Add the Sunday edition to latest.json (sunday_pdf_url) and editions/.
    The next daily run empties it again, so it is set only on Sundays."""
    import json

    editions = site / "editions"
    editions.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(pdf, editions / pdf.name)
    url = f"{base_url}/editions/{pdf.name}" if base_url else f"editions/{pdf.name}"
    path = site / "latest.json"
    try:
        meta = json.loads(path.read_text())
    except (OSError, ValueError):
        meta = {}
    meta["sunday_pdf_url"] = url
    path.write_text(json.dumps(meta) + "\n")
    return url
