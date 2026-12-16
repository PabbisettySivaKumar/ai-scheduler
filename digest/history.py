"""SQLite history store (H1, H2): what was seen, what was sent, each run."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .models import CollectorResult, Digest, Item, Story, WorthTrying

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    url_hash      TEXT PRIMARY KEY,
    url           TEXT NOT NULL,
    title         TEXT NOT NULL,
    source        TEXT NOT NULL,
    published_at  TEXT,
    focus_area    TEXT,
    first_seen_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sent (
    url_hash       TEXT NOT NULL,
    digest_date    TEXT NOT NULL,
    rank           INTEGER,          -- NULL for a worth-trying pick outside the top list
    score          REAL,
    why_it_matters TEXT,
    worth_trying   TEXT,             -- the "what to try" line, if picked
    title          TEXT,
    url            TEXT,
    source         TEXT,
    focus_area     TEXT,
    source_count   INTEGER DEFAULT 1,
    is_update      INTEGER DEFAULT 0,
    summary        TEXT,             -- for the PDF edition (top stories only)
    PRIMARY KEY (url_hash, digest_date)
);
CREATE INDEX IF NOT EXISTS sent_date ON sent(digest_date);
CREATE TABLE IF NOT EXISTS runs (
    run_at             TEXT PRIMARY KEY,
    kind               TEXT NOT NULL DEFAULT 'daily',
    digest_date        TEXT,
    items_collected    INTEGER,
    items_after_filter INTEGER,
    collectors_failed  INTEGER,
    delivered          INTEGER DEFAULT 0,
    ranker             TEXT,
    error              TEXT,
    delivered_at       TEXT
);
CREATE TABLE IF NOT EXISTS source_status (
    source               TEXT PRIMARY KEY,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    last_error           TEXT,
    last_ok_at           TEXT,
    first_ok_at          TEXT
);
"""


def _ts(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds") if dt else None


def _dt(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


class History:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path))
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self._migrate()

    # Columns added after the first release. CREATE TABLE IF NOT EXISTS does
    # not change an existing table, so older history files get them here.
    MIGRATIONS = {
        "runs": {"delivered_at": "TEXT"},
        "sent": {"summary": "TEXT"},
    }

    def _migrate(self):
        for table, columns in self.MIGRATIONS.items():
            have = {r["name"] for r in self.db.execute(f"PRAGMA table_info({table})")}
            for col, decl in columns.items():
                if col not in have:
                    self.db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
        # Dated items never need a first-seen record; older versions stored them.
        self.db.execute("DELETE FROM items WHERE published_at IS NOT NULL")
        self.db.commit()

    def close(self):
        self.db.commit()
        self.db.close()

    # ---- items seen -------------------------------------------------------
    def first_seen(self, hashes: list[str]) -> dict[str, datetime]:
        out: dict[str, datetime] = {}
        for i in range(0, len(hashes), 500):
            chunk = hashes[i:i + 500]
            q = f"SELECT url_hash, first_seen_at FROM items WHERE url_hash IN ({','.join('?' * len(chunk))})"
            for row in self.db.execute(q, chunk):
                out[row["url_hash"]] = _dt(row["first_seen_at"])
        return out

    def record_seen(self, items: list[Item]):
        self.db.executemany(
            "INSERT OR IGNORE INTO items (url_hash, url, title, source, published_at, focus_area, first_seen_at)"
            " VALUES (?,?,?,?,?,?,?)",
            [(i.url_hash, i.url, i.title, i.source, _ts(i.published_at), i.focus_area,
              _ts(i.first_seen_at)) for i in items],
        )
        self.db.commit()

    # ---- sent -------------------------------------------------------------
    def sent_hashes(self, hashes: list[str]) -> set[str]:
        out: set[str] = set()
        for i in range(0, len(hashes), 500):
            chunk = hashes[i:i + 500]
            q = f"SELECT DISTINCT url_hash FROM sent WHERE url_hash IN ({','.join('?' * len(chunk))})"
            out.update(r["url_hash"] for r in self.db.execute(q, chunk))
        return out

    def recent_sent_titles(self, days: int, today: str) -> list[sqlite3.Row]:
        cutoff = (datetime.fromisoformat(today) - timedelta(days=days)).date().isoformat()
        return list(self.db.execute(
            "SELECT url_hash, title, digest_date FROM sent WHERE digest_date >= ? AND digest_date < ?",
            (cutoff, today)))

    def already_delivered(self, digest_date: str, kind: str = "daily") -> bool:
        row = self.db.execute(
            "SELECT 1 FROM runs WHERE digest_date=? AND kind=? AND delivered=1 LIMIT 1",
            (digest_date, kind)).fetchone()
        return row is not None

    def record_sent(self, digest: Digest):
        rows = []
        picks = {w.item.url_hash: w.what_to_try for w in digest.worth_trying}
        for rank, s in enumerate(digest.stories, 1):
            p = s.primary
            rows.append((p.url_hash, digest.date, rank, s.score, s.why_it_matters,
                         picks.pop(p.url_hash, None), p.title, p.url, p.source,
                         s.focus_area or p.focus_area, s.source_count, int(s.is_update),
                         s.summary or None))
            # Every outlet's URL counts as sent so none of them repeats (F2).
            # Only the hash is needed for these; it keeps the file small.
            for other in s.items:
                if other.url_hash != p.url_hash:
                    rows.append((other.url_hash, digest.date, None, None, None, None,
                                 None, None, other.source, s.focus_area, None, 0, None))
        for w in digest.worth_trying:
            if w.item.url_hash in picks:
                i = w.item
                rows.append((i.url_hash, digest.date, None, None, None, w.what_to_try,
                             i.title, i.url, i.source, i.focus_area, 1, 0, None))
        self.db.executemany(
            "INSERT OR REPLACE INTO sent (url_hash, digest_date, rank, score, why_it_matters,"
            " worth_trying, title, url, source, focus_area, source_count, is_update, summary)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        self.db.commit()

    def delivered_digest(self, digest_date: str) -> Digest | None:
        """Rebuild a delivered daily digest from the sent rows (for the PDF edition)."""
        run = self.db.execute(
            "SELECT * FROM runs WHERE kind='daily' AND digest_date=? AND delivered=1"
            " ORDER BY run_at DESC LIMIT 1", (digest_date,)).fetchone()
        if run is None:
            return None
        rows = self.db.execute(
            "SELECT * FROM sent WHERE digest_date=? AND (rank IS NOT NULL OR worth_trying IS NOT NULL)"
            " ORDER BY rank IS NULL, rank", (digest_date,)).fetchall()
        stories, picks = [], []
        for n, r in enumerate(rows):
            item = Item(title=r["title"] or "", url=r["url"] or "", source=r["source"] or "",
                        published_at=None, snippet="", focus_area=r["focus_area"] or "",
                        url_hash=r["url_hash"])
            if r["rank"] is not None:
                stories.append(Story(id=n, primary=item, items=[item], score=r["score"] or 0,
                                     why_it_matters=r["why_it_matters"] or "",
                                     summary=r["summary"] or "", focus_area=r["focus_area"] or "",
                                     is_update=bool(r["is_update"])))
            if r["worth_trying"]:
                picks.append(WorthTrying(n, item, r["worth_trying"]))
        return Digest(date=digest_date, run_at=_dt(run["run_at"]), stories=stories, worth_trying=picks,
                      items_collected=run["items_collected"] or 0,
                      items_after_filter=run["items_after_filter"] or 0, collectors_total=0,
                      collectors_failed=run["collectors_failed"] or 0, failed_sources=[],
                      unhealthy_sources=[], ranker=run["ranker"] or "")

    def sent_between(self, start: str, end: str) -> list[sqlite3.Row]:
        """Sent rows with digest_date in [start, end] (inclusive)."""
        return list(self.db.execute(
            "SELECT * FROM sent WHERE digest_date BETWEEN ? AND ?", (start, end)))

    # ---- runs and source health -----------------------------------------
    def record_run(self, *, run_at: datetime, kind: str, digest_date: str, items_collected: int,
                   items_after_filter: int, collectors_failed: int, delivered: bool,
                   ranker: str = "", error: str | None = None,
                   delivered_at: datetime | None = None):
        self.db.execute(
            "INSERT OR REPLACE INTO runs (run_at, kind, digest_date, items_collected,"
            " items_after_filter, collectors_failed, delivered, ranker, error, delivered_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (_ts(run_at), kind, digest_date, items_collected, items_after_filter,
             collectors_failed, int(delivered), ranker, error,
             _ts(delivered_at or (datetime.now(timezone.utc) if delivered else None))))
        self.db.commit()

    def count_delivered(self, kind: str = "daily") -> int:
        """Number of digests of this kind delivered so far (the edition number)."""
        return self.db.execute("SELECT COUNT(DISTINCT digest_date) FROM runs WHERE kind=? AND delivered=1",
                               (kind,)).fetchone()[0]

    def last_delivered_run(self, kind: str = "daily") -> datetime | None:
        """Start time of the most recent delivered run of this kind."""
        row = self.db.execute(
            "SELECT MAX(run_at) AS t FROM runs WHERE kind=? AND delivered=1", (kind,)).fetchone()
        return _dt(row["t"]) if row and row["t"] else None

    def runs_since(self, date: str, kind: str = "daily") -> list[sqlite3.Row]:
        return list(self.db.execute(
            "SELECT * FROM runs WHERE kind=? AND digest_date >= ? ORDER BY run_at", (kind, date)))

    def forget_sources(self, keep: set[str]) -> int:
        """Drop health rows of sources no longer configured (renamed or removed)."""
        rows = [r["source"] for r in self.db.execute("SELECT source FROM source_status")]
        gone = [name for name in rows if name not in keep]
        self.db.executemany("DELETE FROM source_status WHERE source=?", [(n,) for n in gone])
        self.db.commit()
        return len(gone)

    def first_success(self, source: str) -> datetime | None:
        row = self.db.execute("SELECT first_ok_at FROM source_status WHERE source=?", (source,)).fetchone()
        return _dt(row["first_ok_at"]) if row else None

    def update_source_status(self, results: list[CollectorResult], now: datetime,
                             streak: int = 3) -> list[str]:
        """Track per-source failure streaks; return sources at or over the alert streak."""
        for r in results:
            name = r.source.name
            if r.ok:
                self.db.execute(
                    "INSERT INTO source_status (source, consecutive_failures, last_ok_at, first_ok_at)"
                    " VALUES (?, 0, ?, ?) ON CONFLICT(source) DO UPDATE SET consecutive_failures=0,"
                    " last_error=NULL, last_ok_at=excluded.last_ok_at,"
                    " first_ok_at=COALESCE(source_status.first_ok_at, excluded.first_ok_at)",
                    (name, _ts(now), _ts(now)))
            else:
                self.db.execute(
                    "INSERT INTO source_status (source, consecutive_failures, last_error) VALUES (?, 1, ?)"
                    " ON CONFLICT(source) DO UPDATE SET consecutive_failures=consecutive_failures+1,"
                    " last_error=excluded.last_error", (name, r.error))
        self.db.commit()
        return self.failing_sources(streak)

    def failing_sources(self, streak: int) -> list[str]:
        return [r["source"] for r in self.db.execute(
            "SELECT source FROM source_status WHERE consecutive_failures >= ? ORDER BY source", (streak,))]

    def source_health(self) -> list[sqlite3.Row]:
        return list(self.db.execute("SELECT * FROM source_status ORDER BY consecutive_failures DESC, source"))

    # ---- retention --------------------------------------------------------
    def prune(self, retention_days: int, now: datetime):
        cutoff = now - timedelta(days=retention_days)
        self.db.execute("DELETE FROM items WHERE first_seen_at < ?", (_ts(cutoff),))
        self.db.execute("DELETE FROM sent WHERE digest_date < ?", (cutoff.date().isoformat(),))
        self.db.execute("DELETE FROM runs WHERE run_at < ?", (_ts(cutoff),))
        self.db.commit()

    def vacuum(self):
        self.db.commit()
        self.db.execute("VACUUM")

    def stats(self) -> dict:
        return {t: self.db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ("items", "sent", "runs", "source_status")}


def dumps_row(row: sqlite3.Row) -> str:
    return json.dumps(dict(row), default=str)
