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
python -m digest status --days 7            # on-time delivery and failing sources
python -m pytest -q tests                   # tests on recorded sample responses
```

Without `GEMINI_API_KEY`, ranking falls back to a heuristic (source tier,
number of outlets, recency) and the digest footer says so. The same fallback
is used if the Gemini call fails, so a digest still goes out.

`DIGEST_HISTORY` and `DIGEST_SITE_DIR` point a run at another history file and
site folder, which is useful for experiments.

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
