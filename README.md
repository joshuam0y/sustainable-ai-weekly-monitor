# Sustainable AI Weekly Monitor

Part II of the Sustainable AI project: an automated program that performs the
same kind of research done manually in Part I, on a recurring basis, so the
findings stay current without anyone re-running the research by hand.

**Live report:** [https://joshuam0y.github.io/sustainable-ai-weekly-monitor/](https://joshuam0y.github.io/sustainable-ai-weekly-monitor/)

**Embed on another site:** a compact version of the same feed is at
[embed.html](https://joshuam0y.github.io/sustainable-ai-weekly-monitor/embed.html).
The paste-ready Divi snippet is in [EMBED.md](EMBED.md).

## What it does

Every hour, a GitHub Actions workflow:

1. Searches Google News RSS for a set of keyword queries across four topics:
   - **Northeastern Mentions** — AI sustainability coverage involving NU specifically
   - **Scope 3 AI Audits** — companies/universities auditing Scope 3 emissions of their AI usage
   - **Scope 3 Cloud Emissions** — broader Scope 3 disclosures for cloud computing
   - **General Conversation** — the wider AI-and-sustainability discourse
2. Also pulls five sites' own real RSS feeds directly (not searched) —
   [Data Center Dynamics](https://www.datacenterdynamics.com/) (Scope 3
   Cloud Emissions) and four from
   [Northeastern Global News](https://news.northeastern.edu/) (Northeastern
   Mentions): the main feed plus its sustainability, climate, and
   artificial-intelligence tag feeds specifically. Going straight to
   Northeastern's own newsroom instead of searching for "Northeastern" fixed
   a real, confirmed bug: Google News search for that category had a 100%
   false-positive rate (mostly matching "northeastern India" as a compass
   direction, not the university). The Northeastern feeds use an OR gate
   (environmental keyword OR AI keyword, not both) since they're already
   about the university by construction — confirmed live, requiring both
   left this category sitting at exactly 0 articles in production despite
   the feeds working fine, because a general campus newsroom rarely
   publishes one headline matching both keyword classes at once. Adding the
   three tag-specific feeds on top of the main one turned that into 42 real
   candidates in a single fetch.
3. Stores every article it finds in a local SQLite database (`monitor.db`),
   deduplicated on a normalized title prefix (not just an exact match or
   URL), so the same story reprinted with a different trailing subtitle by
   a different outlet doesn't show up twice.
4. Sends each new article's headline to the free Gemini API for **five**
   things in one call: which of the four buckets it actually belongs in,
   an on-topic judgment, a 1-10 relevance score, a finer-grained topic tag,
   and a one-sentence summary.
   - *On-topic* catches articles that only pass the keyword gate in passing —
     the keyword gate above only proves an environmental term and an AI term
     both show up in the title; it can't tell "Scope 3 emissions audit of AI
     data centers" (on topic) from "ERCOT Hits Pause on Texas Data Center
     Queue. How Worried Should AI Infrastructure Investors Be?" (investor
     sentiment that happens to mention "data center" and "AI"). A cheap, free
     keyword pre-filter (`scraper.py`'s `precheck_core_topic`) also catches
     the most obvious investor/market-framing cases before spending a Gemini
     call.
   - *Category* is re-decided from the headline's actual content instead of
     trusting whichever search query originally surfaced it — real feedback
     flagged articles sitting in a bucket that didn't actually fit.
   - *Relevance* (1-10) ranks how strongly a headline exemplifies its
     bucket's specific theme, not just whether it's on-topic at all. The
     report surfaces each bucket's top 5 by this score as a "Top 5 picks per
     category only" filter.
   - *Topic tag* is a second dimension layered on top of the 4 categories,
     not replacing them: grid & energy demand, water & cooling, renewable
     sourcing & policy, emissions disclosure & audit, hardware & efficiency,
     community & political response, or corporate strategy & reporting.
     Two articles in the same category can be about entirely different
     things — this is what shows up as the row of pills below the category
     tabs, and as a small chip on each article card.

   Articles judged off-topic are never deleted, and category/relevance/topic
   tag never overwrite anything silently unreviewable — off-topic ones are
   hidden from the default view but visible via a "Show off-topic mentions
   too" toggle, same principle as job listings in the companion
   `conservation-climate-jobs` project never being hard-deleted by a new
   filter rule.
5. Renders a static report (`docs/index.html`) — a sidebar (search, date
   filter, spike-detection, at-a-glance stats, toggles) plus a single
   filterable article list with category tabs and a second row of AI-tagged
   topic pills above it, not a boxed panel per topic — everything filters
   together instead of needing to leave one tab to search across all of them.
6. Commits the updated database and report, and republishes the page via
   GitHub Pages.

## Running it locally

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python scraper.py         # pulls new articles into monitor.db
.venv/bin/python render_report.py   # rebuilds docs/index.html and docs/embed.html
```

Set `GEMINI_API_KEY` in the environment to enable AI summaries; without it,
the scraper still runs, it just skips the summary step.

```bash
python3 tests/test_sample_pipeline.py
```

That test uses a temporary database and sample headlines. It does not call
Gemini and it does not write to `monitor.db`.

## One-time setup

- Get a free Gemini API key at https://aistudio.google.com/apikey (no credit
  card required) and add it as a repo secret named `GEMINI_API_KEY`
  (Settings → Secrets and variables → Actions).
- Enable GitHub Pages (Settings → Pages → Source: GitHub Actions).

## Handover

For whoever looks after this next. The hourly job is the whole product: it
checks out this repo, scrapes, renders, commits `monitor.db` plus the two
HTML files, and deploys the `docs/` folder to GitHub Pages. Do not edit
`docs/index.html`, `docs/embed.html`, or `monitor.db` by hand. The next scan
overwrites them.

### How a scan works

1. `scraper.py` reads Google News RSS queries (`QUERIES`) and the direct
   site feeds (`GENERAL_FEEDS`). A feed that times out, returns an HTTP
   error, or is unreadable is skipped. The run still publishes, and the
   report sidebar lists the failed source under "Feed check".
2. New headlines are keyword-gated, then deduped against stories already
   stored (same opening, or a high overlap of the meaningful words).
3. Obvious stock-roundup headlines are marked off-topic without an API call.
   Everything else is left for Gemini.
4. `ai_summary.py` asks Gemini to pick the category, say whether it is
   really on topic, score it, tag a theme, and write one sentence. Off-topic
   rows stay in the database and stay hidden unless someone turns on
   "Show off-topic mentions too" on the full report.
5. `render_report.py` writes the full report and the embed widget.

### Add a keyword or a feed

Both lists are at the top of `scraper.py`.

- **Google News search.** Add a string to the right list in `QUERIES`.
  The keys are the four buckets: `northeastern`, `scope3_ai_audit`,
  `scope3_cloud`, `conversation`. Keep the query specific. A vague query
  mostly adds headlines the keyword gate or Gemini then has to throw out.
- **A publisher's own feed.** Append a tuple to `GENERAL_FEEDS`:
  `(rss_url, category, "Source label")`. Use a category key from the list
  above. Northeastern's own feeds use an OR keyword rule (environment or
  AI). Every other feed requires both.
- **What counts as on-topic before Gemini.** `ENVIRONMENTAL_KEYWORDS` and
  `AI_KEYWORDS` in the same file. A direct-site headline has to match these
  or it is not stored.

Save the file on `main` (or merge a pull request). The next hourly run picks
it up. To run sooner: Actions → Hourly sustainability scan → Run workflow.

### Secret

The workflow reads one repository secret, by name: `GEMINI_API_KEY`.

Add it under Settings → Secrets and variables → Actions. It is a free key
from [Google AI Studio](https://aistudio.google.com/apikey). No credit card.
If the secret is missing, the scrape and the report still run; new articles
just wait without a summary, category correction, or relevance score.

Do not put the key in a file, a commit, or the workflow YAML. The workflow
already passes it as `secrets.GEMINI_API_KEY`.

### Embed it on the Incubator site

The Student Pathway page already embeds the Courses & Programs finder with
an iframe inside a Divi Code module. This feed works the same way. The widget
shows the latest stories, category chips, and a "See all news" link to the
full report. Paste the snippet from [EMBED.md](EMBED.md) into a Code module
(not a Text module). That file has the Divi 4 and Divi 5 notes.

Widget address, once this is merged and the hourly job has run once:

`https://joshuam0y.github.io/sustainable-ai-weekly-monitor/embed.html`

### When something looks wrong

| What you see | What to do |
|---|---|
| Sidebar says a feed failed | Open `GENERAL_FEEDS` or the Google News query and fix the URL. Older stories stay listed. |
| The same story appears twice | Titles are compared on the first 50 characters and on overlapping words. A genuinely different headline is kept. |
| A stock-tip headline is in the list | It should be rare. The off-topic toggle shows what was hidden. Do not delete rows from `monitor.db`. |
| The embed is blank on the WordPress page | Confirm the Code module saved the iframe. View the published page, not only the builder preview. |
| Scheduled runs stop | GitHub pauses scheduled workflows after 60 days without a commit. Open Actions and run the workflow once. |

## Files

| File | Purpose |
|---|---|
| `db.py` | SQLite schema + connection helper |
| `scraper.py` | Pulls Google News RSS results, dedupes, categorizes |
| `ai_summary.py` | Headline-based AI summaries + on-topic classification via Gemini |
| `render_report.py` | Builds `docs/index.html` and the embeddable `docs/embed.html` |
| `EMBED.md` | The Divi Code module snippet for the Incubator site |
| `tests/test_sample_pipeline.py` | Sample-data checks for dedupe, feeds, dates, and the embed page |
| `.github/workflows/hourly.yml` | Scheduled scrape + render + publish |
