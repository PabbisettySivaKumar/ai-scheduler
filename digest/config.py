"""Loading settings (config.yaml) and the source list (sources.yaml)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import yaml

from .models import FOCUS_AREAS, Source

ROOT = Path(__file__).resolve().parent.parent

SOURCE_TYPES = {
    "rss",
    "arxiv",
    "hf_models",
    "hf_papers",
    "github_search",
    "github_releases",
    "hackernews",
    "mcp_registry",
    "openrouter",
    "google_news",
    "yahoo_news",
    "reddit",
    "sitemap",
    "scrape",
    "npm_search",
}


@dataclass
class Settings:
    raw: dict
    root: Path

    def get(self, dotted: str, default=None):
        node = self.raw
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    @property
    def gemini_model(self) -> str:
        return os.environ.get("GEMINI_MODEL") or self.get("ranking.gemini_model")

    @property
    def history_path(self) -> Path:
        override = os.environ.get("DIGEST_HISTORY")
        return Path(override) if override else self.root / self.get("history.path", "data/history.sqlite")

    @property
    def site_dir(self) -> Path:
        override = os.environ.get("DIGEST_SITE_DIR")
        return Path(override) if override else self.root / self.get("publish.site_dir", "docs")

    @property
    def base_url(self) -> str:
        url = os.environ.get("PAGES_BASE_URL") or self.get("publish.base_url") or ""
        return url.rstrip("/")


def load_settings(path: Path | None = None, root: Path | None = None) -> Settings:
    root = root or ROOT
    path = path or root / "config.yaml"
    with open(path) as f:
        raw = yaml.safe_load(f) or {}
    return Settings(raw=raw, root=root)


class ConfigError(ValueError):
    pass


def load_sources(path: Path | None = None) -> list[Source]:
    """Read sources.yaml. Every source is one entry; no code change needed (C1)."""
    path = path or ROOT / "sources.yaml"
    with open(path) as f:
        data = yaml.safe_load(f) or {}
    sources: list[Source] = []
    names: set[str] = set()
    for entry in data.get("sources", []):
        known = {"name", "type", "url", "focus_area", "tier", "weight", "enabled"}
        missing = {"name", "type", "url", "focus_area"} - entry.keys()
        if missing:
            raise ConfigError(f"source {entry.get('name', entry)} is missing {sorted(missing)}")
        if entry["type"] not in SOURCE_TYPES:
            raise ConfigError(f"source {entry['name']}: unknown type {entry['type']!r}")
        if entry["focus_area"] not in FOCUS_AREAS + ("general",):
            raise ConfigError(f"source {entry['name']}: unknown focus_area {entry['focus_area']!r}")
        if entry["name"] in names:
            raise ConfigError(f"duplicate source name {entry['name']!r}")
        names.add(entry["name"])
        sources.append(
            Source(
                name=entry["name"],
                type=entry["type"],
                url=entry["url"],
                focus_area=entry["focus_area"],
                tier=int(entry.get("tier", 1)),
                weight=float(entry.get("weight", 1.0)),
                enabled=bool(entry.get("enabled", True)),
                options={k: v for k, v in entry.items() if k not in known},
            )
        )
    return sources
