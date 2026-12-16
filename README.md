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
5. **Actions → AI Daily Digest → Run workflow** for a first run (tick
   "force" before 07:30 IST). After that it runs every day at 02:30 UTC
   (8:00 am IST); see step 4 to make that time reliable.

GitHub disables scheduled workflows in a repository with no activity for 60
days. The daily commit of the history file counts as activity.

### 4. On-time delivery (external trigger)

GitHub starts scheduled workflows "best effort". In December 2026 this
repository's 02:30 UTC run started 8 to 16 hours late every day, so the
digest arrived in the evening. The fix the PRD allows is another scheduler:
an outside cron service starts the workflow at 8:00 am IST through GitHub's
API, and the GitHub schedule stays as a backup. A digest is never sent twice
in a day, and none is sent before `delivery.earliest_send` (07:30 IST), so
a backup run that GitHub starts after midnight does nothing.

1. Create a token: GitHub → Settings → Developer settings → Personal access
   tokens → **Fine-grained tokens** → Generate. Repository access: **Only
   select repositories** → this repository. Permissions → Repository →
   **Actions: Read and write** (nothing else). Pick the longest expiry you
   are comfortable with and note the date: the trigger stops working when
   the token expires.
2. Create a free account at [cron-job.org](https://cron-job.org) and add a
   cron job:
   - URL: `https://api.github.com/repos/<owner>/<repo>/actions/workflows/digest.yml/dispatches`
   - Schedule: every day at **08:00**, time zone **Asia/Kolkata**
   - Advanced → Request method: **POST**
   - Headers: `Authorization: Bearer <token>`,
     `Accept: application/vnd.github+json`,
     `X-GitHub-Api-Version: 2022-11-28`
   - Request body: `{"ref":"main"}`
3. Use "Test run": GitHub answers **204** and a run appears under Actions
   within a minute. (Today's digest is not sent again if it already was.)

The token can only start this repository's workflows; it is stored at the
cron service, never in the repository. Any other scheduler that can send
that POST (Google Cloud Scheduler, a Cloudflare Worker cron) works the same.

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
is used if the Gemini call fails, so a digest still goes out. When the main
model stays overloaded, the backups in `ranking.fallback_models` are tried
first; a backup the key cannot call is skipped.

Each run collects the last 24 hours, or back to the previous digest's run if
that was longer ago (at most `collection.max_window_hours`), so a late run
leaves no gap.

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

## PDF edition

After the messages, the bot sends **The AI Daily**: the same digest laid out
like a printed newspaper (masthead, the lead story, front-page stories in two
columns, a "Worth trying today" box, then "In brief" by focus area). Gemini
writes a 2-3 sentence summary for the top stories from their snippets; every
headline links to its source.

- Settings: `newspaper` in `config.yaml` (`enabled`, `title`, `front_stories`,
  `sunday`).
- **Sunday edition:** the weekly rollup gets its own PDF after its messages:
  the story of the week, the rest of the top 10 numbered in two columns,
  "Worth trying this week", long reads and benchmarks (tier 3) and links to
  the week's daily editions.
- If the PDF cannot be built or sent, the run logs it and the digest is
  unaffected.
- Resend today's edition without the digest: **Actions → AI Daily Digest →
  Run workflow → "Only send today's PDF edition again"** (an optional date
  picks another day; tick "weekly" too for that Sunday's edition). Locally:
  `python -m digest newspaper --date 2026-12-16` (add `--weekly` for a
  Sunday edition) writes it to `out/`.
- It is made with [WeasyPrint](https://weasyprint.org), which needs Pango
  (`brew install pango` on macOS; on Linux `libpango-1.0-0 libpangoft2-1.0-0`,
  installed by the workflow when missing). Fonts: Noto Serif and Noto Sans,
  bundled in `digest/fonts/` under the SIL Open Font License.

## Receiving it in iMessage (iPhone Shortcut)

Apple has no API for bots, so the iPhone itself sends the digest to you.
Each daily run publishes fixed links on the digest site:

- `<site>/latest.txt` — the top 5 stories as plain text, with the page link
- `<site>/latest.pdf` — the newspaper PDF
- `<site>/latest.json` — `{"date": ..., "pdf_url": ...}`; `pdf_url` is the
  same PDF under a dated name (`editions/the-ai-daily-<date>.pdf`, last 7
  kept), so a download is named by its date; on Sundays `sunday_pdf_url` links
  the Sunday edition too (empty on other days)

In the Shortcuts app: a shortcut that gets `latest.txt` and `latest.pdf`
with "Get Contents of URL" and sends each with "Send Message" to yourself
(Show When Run off), plus a personal automation, Time of Day 8:15 am daily,
Run Immediately. The digest is committed about 2-3 minutes after 8:00 and
GitHub Pages serves it a minute or two later.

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
