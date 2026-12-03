# AI Daily Digest

A scheduled pipeline that sends the 25 most important AI developments of the
last 24 hours to a private Telegram chat at 8:30 am IST every day, and
publishes the same digest as a web page with an archive. A weekly rollup goes
out every Sunday.

It covers seven focus areas: models, research papers, developer tools, MCP,
agents, India, and AI in fintech.

It runs entirely on GitHub Actions. No personal machine needs to be on.

## How it works

```
sources.yaml ─▶ collectors (parallel, timeout + 1 retry)
                   │
                   ▼
           normalise URLs ─▶ drop items older than 24 h ─▶ drop anything already sent
                   │                                            ▲
                   ▼                                            │
           merge the same story from several outlets       data/history.sqlite
                   │                                            │
                   ▼                                            │
           Gemini: score, top 25, why-it-matters, worth trying  │
                   │                                            │
                   ▼                                            │
           docs/YYYY-MM-DD.html + archive ─▶ Telegram ─▶ write sent items
```

| Step | Code |
| --- | --- |
| Source list | [sources.yaml](sources.yaml): one entry per source, no code change to add one |
| Settings | [config.yaml](config.yaml): top N, minimum score, Gemini model, timeouts |
| Collectors | [digest/collectors/](digest/collectors/) |
| Filtering and merging | [digest/filtering.py](digest/filtering.py) |
| Ranking | [digest/rank.py](digest/rank.py) |
| History store | [digest/history.py](digest/history.py) |
| Telegram and page rendering | [digest/render.py](digest/render.py), [digest/publish.py](digest/publish.py) |
| Delivery | [digest/delivery/](digest/delivery/) |
| Weekly rollup | [digest/weekly.py](digest/weekly.py) |
| Schedule | [.github/workflows/digest.yml](.github/workflows/digest.yml) |

## Setup

### 1. Telegram bot

1. In Telegram, message **@BotFather**, send `/newbot` and follow the prompts.
   Copy the bot token.
2. Open your new bot and send it any message (this lets it message you back).
3. Find your chat ID and send a test message:

   ```sh
   export TELEGRAM_BOT_TOKEN=...      # from BotFather
   python -m digest telegram-setup --test
   ```

### 2. Gemini API key

Create a key in [Google AI Studio](https://aistudio.google.com/apikey).
The model name is set in `config.yaml` (`ranking.gemini_model`). Override it
without a code change by setting the repository variable `GEMINI_MODEL`.

### 3. GitHub repository

1. Push this folder to a **public** repository on your personal account.
2. **Settings → Secrets and variables → Actions → Secrets**: add
   `GEMINI_API_KEY`, `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`.
   Optional **Variables**: `GEMINI_MODEL`.
3. **Settings → Pages**: Source "Deploy from a branch", branch `main`,
   folder `/docs`.
4. **Settings → Actions → General → Workflow permissions**: "Read and write
   permissions" (the run commits the history file and pages back).
5. **Actions → AI Daily Digest → Run workflow** for a first run. After that it
   runs every day at 02:30 UTC (8:00 am IST).

GitHub disables scheduled workflows in a repository with no activity for 60
days. The daily commit of the history file counts as activity.

## Running locally

```sh
python -m venv .venv && .venv/bin/pip install -r requirements.txt

python -m digest check-sources              # run every collector once, report counts
python -m digest daily --dry-run            # build today's digest, print it, store nothing
python -m digest daily --channel console    # full run, messages printed instead of sent
python -m digest weekly --dry-run           # this week's rollup, printed
python -m digest status --days 7            # on-time delivery, coverage, repeats, failing sources
python -m pytest -q tests                   # tests on recorded sample responses
```

Without `GEMINI_API_KEY`, ranking falls back to a heuristic (source tier,
number of outlets, recency) and the digest footer says so. The same fallback
is used if the Gemini call fails, so a digest still goes out.

`DIGEST_HISTORY` and `DIGEST_SITE_DIR` point a run at another history file and
site folder, which is useful for experiments.

## Sources

`sources.yaml` holds 140 sources (139 enabled), each checked live with
`check-sources`:

| Tier | Count | Used |
| --- | --- | --- |
| 1: labs, registries, arXiv, regulators, news queries | 43 | every day; enter ranking directly |
| 2: press, newsletters, community, framework releases | 88 | every day; mostly confirm and boost |
| 3: benchmarks and research trackers, podcasts | 8 | weekly, for the Sunday rollup |

Some sources from the PRD's catalogue are read differently from planned:

| Source | How it is read | Why |
| --- | --- | --- |
| arXiv | RSS, not the search API | RSS dates papers by announcement, so the 24-hour window takes one daily batch; API dates are submission times, often days earlier |
| Anthropic, xAI, Mistral | Sitemaps | No feeds; xAI's sitemap lists its news on spacexsi.com |
| Meta AI, Cursor | Page scrape | No feeds |
| PIB, Business Standard, Finextra, VentureBeat | Google News `site:` queries | Their feeds return 403 to bot user agents |
| Fintech Futures | Google News `site:` query | No working feed |
| Yahoo News | The general `news.yahoo.com/rss/` feed, filtered to AI | Yahoo's per-query RSS now returns an HTML page |
| Reddit | Disabled | Unauthenticated readers are rate-limited (429) and cloud IPs are often blocked |
| OpenAI, Gemini API changelogs | Not collected | Pages need JavaScript, and no feed was found; the labs' news pages and SDK releases cover most changes |

## Weekly rollup

Every Sunday, after the daily digest, the workflow sends the rollup: the
week's top 10 stories from the history grouped by focus area, the week's best
"worth trying" picks, the tier 3 highlights and links to each day's page. It
is published at `docs/weekly/YYYY-Www.html`. Run it on another day with
**Run workflow → weekly**.

## Tuning the ranking

1. Each week, read one digest and record the check in
   [spotchecks.yaml](spotchecks.yaml): how many of 25 items were useful, and
   any major story missed (compare with the Techmeme and Hacker News front
   pages).
2. Turn what you notice into plain-English guidance in
   `ranking.editor_notes` in [config.yaml](config.yaml). It is added to the
   ranking prompt on the next run.
3. Adjust `min_score`, source `weight` or `tier` for sources that are too
   loud or too quiet.
4. `python -m digest status --days 14` shows on-time delivery, focus-area
   coverage, repeats and the spot-check results against the target of 20 of 25.

## Adding a source

Add one entry to `sources.yaml` and check it:

```yaml
- {name: Example Blog, type: rss, url: "https://example.com/feed.xml", focus_area: devtools, tier: 2}
```

```sh
python -m digest check-sources --only "Example"
```

## Notes on behaviour

- **No repeats.** Every URL that has been sent, including other outlets'
  links for the same story, is stored and never sent again. A similar
  headline from the past week is passed to the ranker, which keeps it only as
  a labelled "Update" when there is a real new development.
- **Items without a publish time** use the time they were first seen. The
  first successful run of such a source only records what is there, so a new
  source does not flood the digest with old entries.
- **Quiet days.** Stories below the minimum score are left out. The digest is
  never padded to 25.
- **Source health.** Failed collectors are counted in the footer. A source
  that fails three runs in a row is named in the page footer.
- **Privacy.** The repository, history file and pages are public. Secrets live
  only in GitHub Actions secrets. The bot token is never logged.
- **History size.** Only undated items get a first-seen record, and the
  extra outlets of a merged story are stored as hashes, so the committed
  SQLite file stays in the low megabytes at 180 days' retention.
- **Sitemap dates** are page modification times, so an old article that is
  edited can show up as new once; after it is sent it never repeats.
