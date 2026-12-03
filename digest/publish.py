"""Static digest pages for GitHub Pages: one page per day plus an archive (D4)."""
from __future__ import annotations

import re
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
