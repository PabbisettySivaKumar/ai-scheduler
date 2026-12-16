"""Ranking and writing (R1-R6) with one Gemini call returning structured JSON.

If no API key is set, or the call fails, a heuristic ranker keeps the digest
going and the footer says so.
"""
from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime

import httpx

from .models import FOCUS_AREAS, FOCUS_LABELS, Item, Story, WorthTrying

log = logging.getLogger(__name__)

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

FOCUS_DESCRIPTIONS = {
    "models": "new or updated AI models, model releases, model availability",
    "research": "research papers and findings",
    "devtools": "developer tools, libraries, SDKs, APIs, coding assistants",
    "mcp": "Model Context Protocol: spec, SDKs, servers, registries",
    "agents": "AI agents, agent frameworks, agent protocols such as A2A",
    "india": "AI news about India: government, policy, Indian companies and startups",
    "fintech": "AI in financial services, payments, banking, regulators such as RBI and SEBI",
}

SYSTEM_PROMPT = """You are the editor of a daily AI news digest for one reader: a \
developer who follows AI closely, with a particular interest in fintech and India.

You receive candidate stories collected in the last 24 hours. Each has an id, \
title, sources (with tier: 1 = primary source such as a lab, registry or \
regulator; 2 = press or community; 3 = benchmarks or podcasts), a source \
count (how many outlets covered it), a suggested focus area and a snippet.

Your job:
1. Score each story you return from 0 to 100 for importance to this reader. \
Weigh real-world significance, novelty, relevance to the focus areas below, \
primary-source confirmation and source count. Minor patch releases, \
marketing, listicles, opinion pieces and duplicates score low.
2. Return your {max_return} best stories, best first (all of them if there \
are fewer candidates). Score honestly: weak stories get low scores and the \
digest leaves out everything under {min_score}, so do not stop early to keep \
the list short. Include the best story from each focus area when it is \
reasonably important.
3. For each, write one line (max 25 words) on why it matters to this reader. \
For your 5 best stories also write "summary": 2-3 plain sentences (max 60 \
words) saying what happened, using only the title and snippet; leave it \
empty for the others and when the snippet says too little.
4. Pick up to {worth_max} "worth trying" items: tools, models, repos or \
servers the reader can actually use today. For each, one line (max 20 words) \
on what to try.
5. Some stories have "possible_repeat_of": a similar headline already sent \
earlier this week. Set is_update to true only if the snippet shows a real new \
development (new version, new numbers, a decision taken); otherwise leave the \
story out.

Strict rules:
- Use only facts present in the title and snippet. Add nothing from your own \
knowledge: no numbers, dates, names or claims that are not in the input.
- Write in plain, neutral English. No hype.
- Refer to stories only by their id.

Focus areas:
{focus}
"""

RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "stories": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "id": {"type": "INTEGER"},
                    "score": {"type": "NUMBER"},
                    "focus_area": {"type": "STRING", "enum": list(FOCUS_AREAS)},
                    "why_it_matters": {"type": "STRING"},
                    "summary": {"type": "STRING"},
                    "is_update": {"type": "BOOLEAN"},
                },
                "required": ["id", "score", "focus_area", "why_it_matters", "is_update"],
            },
        },
        "worth_trying": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "id": {"type": "INTEGER"},
                    "what_to_try": {"type": "STRING"},
                },
                "required": ["id", "what_to_try"],
            },
        },
    },
    "required": ["stories", "worth_trying"],
}


@dataclass
class RankResult:
    stories: list[Story]
    worth_trying: list[WorthTrying]
    ranker: str


def heuristic_score(s: Story, now: datetime) -> float:
    """Pre-ranking score: source tier and weight, corroboration, recency."""
    p = s.primary
    tier_pts = {1: 30, 2: 20, 3: 10}.get(p.tier, 10)
    corroboration = min(s.source_count - 1, 4) * 8
    t = p.effective_time
    age_h = (now - t).total_seconds() / 3600 if t else 24
    recency = max(0.0, 10 - age_h / 2.4)
    return tier_pts * p.weight + corroboration + recency + max(i.boost for i in s.items)


def select_candidates(stories: list[Story], now: datetime, max_total: int,
                      max_per_source: int) -> list[Story]:
    """Cap the list sent to the LLM so one prolific source (arXiv, a registry)
    cannot crowd out the rest."""
    ranked = sorted(stories, key=lambda s: heuristic_score(s, now), reverse=True)
    per_source: dict[str, int] = {}
    out = []
    for s in ranked:
        key = s.primary.collector or s.primary.source
        if per_source.get(key, 0) >= max_per_source and s.source_count == 1:
            continue
        per_source[key] = per_source.get(key, 0) + 1
        out.append(s)
        if len(out) >= max_total:
            break
    return out


def _story_payload(s: Story, snippet_chars: int) -> dict:
    p = s.primary
    d = {
        "id": s.id,
        "title": p.title,
        "sources": [f"{i.source} (tier {i.tier})" for i in s.items[:5]],
        "source_count": s.source_count,
        "suggested_focus": p.focus_area,
        "snippet": p.snippet[:snippet_chars],
    }
    extra = [i.snippet for i in s.items[1:3] if i.snippet and i.snippet != p.snippet]
    if extra:
        d["other_snippets"] = [e[:150] for e in extra]
    if s.possible_repeat_of:
        d["possible_repeat_of"] = s.possible_repeat_of
    return d


class GeminiBusy(RuntimeError):
    """The model stayed overloaded or rate-limited through every retry."""


RETRY_STATUS = (429, 500, 502, 503, 504)


def call_gemini(payload: list[dict], *, model: str, api_key: str, top_n: int, worth_max: int,
                client: httpx.Client | None = None, retries: int = 4, editor_notes: str = "",
                backoff: float = 15.0, min_score: float = 40) -> dict:
    focus = "\n".join(f"- {k}: {v}" for k, v in FOCUS_DESCRIPTIONS.items())
    system = SYSTEM_PROMPT.format(max_return=top_n + 15, worth_max=worth_max, focus=focus,
                                  min_score=int(min_score))
    if editor_notes.strip():
        # Tuning from the reader's spot checks (config.yaml: ranking.editor_notes).
        system += "\nEditor's notes from the reader's spot checks (follow them):\n" + editor_notes.strip() + "\n"
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": "Candidate stories (JSON):\n" + json.dumps(payload, ensure_ascii=False)}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": RESPONSE_SCHEMA,
            # Gemini 3 models think before answering and the thinking counts
            # toward this limit; Google advises leaving temperature at default.
            "maxOutputTokens": 32768,
        },
    }
    own = client is None
    client = client or httpx.Client(timeout=httpx.Timeout(240))
    try:
        last = None
        for attempt in range(retries + 1):
            try:
                resp = client.post(GEMINI_URL.format(model=model), json=body,
                                   headers={"x-goog-api-key": api_key})
                if resp.status_code >= 400:
                    # Gemini explains the problem (bad key, unknown model, overload) in the body.
                    try:
                        msg = resp.json().get("error", {}).get("message", "")
                    except ValueError:
                        msg = resp.text[:200]
                    if resp.status_code in RETRY_STATUS:
                        last = f"Gemini API {resp.status_code}: {msg[:200]}"
                        if attempt < retries:
                            # Overload spikes pass: wait 15 s, 30 s, 60 s, 120 s.
                            wait = min(backoff * 2 ** attempt, 120)
                            log.warning("%s: %s; retrying in %.0f s", model, last, wait)
                            time.sleep(wait)
                            continue
                        raise GeminiBusy(last)
                    raise RuntimeError(f"Gemini API {resp.status_code}: {msg[:200]}")
                data = resp.json()
                cand = data["candidates"][0]
                if cand.get("finishReason") == "MAX_TOKENS":
                    raise RuntimeError("Gemini reply was cut off at maxOutputTokens")
                parts = cand["content"]["parts"]
                text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
                return json.loads(text)
            except RuntimeError:
                raise  # a 4xx answer will not change on retry; GeminiBusy is final
            except (httpx.HTTPError, KeyError, IndexError, json.JSONDecodeError) as e:
                last = e
                if attempt < retries:
                    time.sleep(5)
        raise RuntimeError(f"Gemini call failed: {type(last).__name__}: {last}")
    finally:
        if own:
            client.close()


def apply_coverage(chosen: list[Story], pool: list[Story], top_n: int, min_score: float) -> list[Story]:
    """R6: every focus area with a qualifying story gets at least one place."""
    chosen = list(chosen)
    present = {s.focus_area for s in chosen}
    for area in FOCUS_AREAS:
        if area in present:
            continue
        best = next((s for s in pool if s.focus_area == area and s.score >= min_score
                     and s not in chosen), None)
        if not best:
            continue
        if len(chosen) < top_n:
            chosen.append(best)
        else:
            counts: dict[str, int] = {}
            for s in chosen:
                counts[s.focus_area] = counts.get(s.focus_area, 0) + 1
            victims = [s for s in reversed(chosen) if counts[s.focus_area] > 1]
            if not victims:
                continue
            chosen.remove(victims[0])
            chosen.append(best)
        present.add(area)
    chosen.sort(key=lambda s: s.score, reverse=True)
    return chosen


def rank(stories: list[Story], settings, now: datetime, client: httpx.Client | None = None,
         top_n: int | None = None, worth_max: int | None = None) -> RankResult:
    top_n = top_n or int(settings.get("ranking.top_n", 25))
    worth_max = int(settings.get("ranking.worth_trying_max", 5)) if worth_max is None else worth_max
    min_score = float(settings.get("ranking.min_score", 40))
    snippet_chars = int(settings.get("ranking.snippet_chars", 300))
    candidates = select_candidates(
        stories, now,
        int(settings.get("ranking.max_candidates", 300)),
        int(settings.get("ranking.max_candidates_per_source", 25)),
    )
    if not candidates:
        return RankResult([], [], "none")
    by_id = {s.id: s for s in candidates}
    api_key = os.environ.get("GEMINI_API_KEY")
    result = None
    ranker = f"gemini:{settings.gemini_model}"
    fallback_reason = "GEMINI_API_KEY not set"
    if api_key:
        payload = [_story_payload(s, snippet_chars) for s in candidates]
        # The main model, then backups that are tried only when it is overloaded.
        models = [settings.gemini_model] + [m for m in (settings.get("ranking.fallback_models") or [])
                                            if m and m != settings.gemini_model]
        errors = []
        for i, model in enumerate(models):
            try:
                # Backups get one retry: the job has a time limit and the main
                # model already used most of it waiting.
                result = call_gemini(payload, model=model, api_key=api_key, top_n=top_n,
                                     worth_max=worth_max, client=client, min_score=min_score,
                                     retries=4 if i == 0 else 1,
                                     editor_notes=settings.get("ranking.editor_notes", "") or "")
                ranker = f"gemini:{model}"
                break
            except GeminiBusy as e:
                log.error("%s stayed busy: %s", model, e)
                errors.append(f"{model}: {e}")
            except Exception as e:
                log.error("LLM ranking failed with %s: %s", model, e)
                errors.append(f"{model}: {e}")
                if i == 0:
                    break  # not an overload: another model would fail the same way
                # A backup the key cannot call (retired or unknown ID): try the next.
        if result is None:
            fallback_reason = "; ".join(errors)[:200]
    if result is None:
        log.warning("using heuristic ranking: %s", fallback_reason)
        out = heuristic_rank(candidates, now, top_n, worth_max)
        out.ranker = f"heuristic, no LLM ({fallback_reason})"
        return out

    pool: list[Story] = []
    seen = set()
    for r in result.get("stories", []):
        s = by_id.get(r.get("id"))
        if s is None or s.id in seen:
            continue
        if s.possible_repeat_of and not r.get("is_update"):
            continue  # F2/F4: a repeat, not a development
        seen.add(s.id)
        s.score = float(r.get("score", 0))
        area = r.get("focus_area")
        s.focus_area = area if area in FOCUS_AREAS else s.primary.focus_area
        s.why_it_matters = (r.get("why_it_matters") or "").strip()
        s.summary = (r.get("summary") or "").strip()
        s.is_update = bool(r.get("is_update")) and bool(s.possible_repeat_of)
        pool.append(s)
    pool.sort(key=lambda s: s.score, reverse=True)
    qualifying = [s for s in pool if s.score >= min_score]
    chosen = apply_coverage(qualifying[:top_n], qualifying, top_n, min_score)

    picks: list[WorthTrying] = []
    for w in result.get("worth_trying", [])[:worth_max]:
        s = by_id.get(w.get("id"))
        if s and w.get("what_to_try") and all(p.story_id != s.id for p in picks):
            picks.append(WorthTrying(s.id, s.primary, w["what_to_try"].strip()))
    return RankResult(chosen, picks, ranker)


HEURISTIC_PER_SOURCE = 3

TRY_HINTS = ("github.com", "huggingface.co", "openrouter.ai", "npmjs.com", "pypi.org")


def heuristic_rank(candidates: list[Story], now: datetime, top_n: int, worth_max: int) -> RankResult:
    for s in candidates:
        s.score = round(heuristic_score(s, now), 1)
        s.why_it_matters = s.primary.snippet[:160]
        s.focus_area = s.primary.focus_area
    candidates = [s for s in candidates if not s.possible_repeat_of]
    candidates.sort(key=lambda s: s.score, reverse=True)
    # Without an LLM to judge, one prolific source (paper lists, repo search)
    # could fill the whole digest, so each source gets at most a few places.
    per_source: dict[str, int] = {}
    capped = []
    for s in candidates:
        key = s.primary.collector or s.primary.source
        if per_source.get(key, 0) < HEURISTIC_PER_SOURCE:
            per_source[key] = per_source.get(key, 0) + 1
            capped.append(s)
    chosen = apply_coverage(capped[:top_n], capped, top_n, 0)
    picks = [WorthTrying(s.id, s.primary, f"Try it: {FOCUS_LABELS.get(s.focus_area, '')} pick from {s.primary.source}.")
             for s in candidates if any(h in s.primary.norm_url for h in TRY_HINTS)][:worth_max]
    return RankResult(chosen, picks, "heuristic (no LLM)")
