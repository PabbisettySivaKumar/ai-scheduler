"""Shared data shapes for the pipeline."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

FOCUS_AREAS = (
    "models",
    "research",
    "devtools",
    "mcp",
    "agents",
    "india",
    "fintech",
)

FOCUS_LABELS = {
    "models": "Models",
    "research": "Research",
    "devtools": "Dev tools",
    "mcp": "MCP",
    "agents": "Agents",
    "india": "India",
    "fintech": "AI in fintech",
    "general": "General",
}


@dataclass
class Source:
    """One entry of sources.yaml (C1)."""

    name: str
    type: str
    url: str
    focus_area: str
    tier: int = 1
    weight: float = 1.0
    enabled: bool = True
    options: dict = field(default_factory=dict)


@dataclass
class Item:
    """The one shape every collector returns (C2)."""

    title: str
    url: str
    source: str
    published_at: datetime | None  # UTC, or None when the source gives no time
    snippet: str
    focus_area: str
    tier: int = 1
    weight: float = 1.0
    # Filled in by the pipeline:
    url_hash: str = ""
    norm_url: str = ""
    first_seen_at: datetime | None = None
    collector: str = ""  # name of the sources.yaml entry that produced it
    boost: float = 0.0   # set when the item matches its source's boost_keywords

    @property
    def effective_time(self) -> datetime | None:
        return self.published_at or self.first_seen_at


@dataclass
class Story:
    """One or more items covering the same development (F3)."""

    id: int
    primary: Item
    items: list[Item]
    # Filled in by ranking:
    score: float = 0.0
    why_it_matters: str = ""
    summary: str = ""  # 1-3 sentences from the title and snippet, for the PDF edition
    focus_area: str = ""
    is_update: bool = False
    possible_repeat_of: str | None = None  # title of a similar story already sent

    @property
    def source_count(self) -> int:
        return len({i.source for i in self.items})

    @property
    def sources(self) -> list[str]:
        seen: list[str] = []
        for i in self.items:
            if i.source not in seen:
                seen.append(i.source)
        return seen


@dataclass
class WorthTrying:
    story_id: int
    item: Item
    what_to_try: str


@dataclass
class CollectorResult:
    source: Source
    items: list[Item]
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


@dataclass
class Digest:
    date: str  # YYYY-MM-DD in the digest timezone
    run_at: datetime
    stories: list[Story]
    worth_trying: list[WorthTrying]
    items_collected: int
    items_after_filter: int
    collectors_total: int
    collectors_failed: int
    failed_sources: list[str] = field(default_factory=list)
    unhealthy_sources: list[str] = field(default_factory=list)
    ranker: str = "gemini"
    page_url: str = ""
