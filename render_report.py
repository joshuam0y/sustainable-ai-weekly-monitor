import html as html_lib
import os
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

from db import get_conn
from scraper import strip_source_suffix

EASTERN = ZoneInfo("America/New_York")

CATEGORY_LABELS = {
    "conversation": "General Conversation",
    "scope3_ai_audit": "Scope 3 AI Audits",
    "scope3_cloud": "Scope 3 Cloud Emissions",
    "northeastern": "Northeastern Mentions",
}
CATEGORY_ORDER = ["northeastern", "scope3_ai_audit", "scope3_cloud", "conversation"]

# A second row of AI-assigned buckets, layered on top of the 4 categories
# above rather than replacing them -- two articles in the same category
# (say, scope3_cloud) can be about entirely different things, one a
# water-cooling retrofit, another a formal emissions audit. Same slugs as
# ai_summary.py's VALID_TOPIC_TAGS.
TOPIC_TAG_LABELS = {
    "grid_energy": "Grid & Energy Demand",
    "water_cooling": "Water & Cooling",
    "renewable_policy": "Renewable Sourcing & Policy",
    "emissions_disclosure": "Emissions Disclosure & Audit",
    "hardware_efficiency": "Hardware & Efficiency",
    "community_political": "Community & Political Response",
    "corporate_strategy": "Corporate Strategy & Reporting",
}
TOPIC_TAG_ORDER = [
    "grid_energy", "emissions_disclosure", "renewable_policy", "water_cooling",
    "hardware_efficiency", "community_political", "corporate_strategy",
]

# Who to watch for in headlines. Every name here was checked against the
# real corpus with the same word-boundary match the counter uses, rather
# than assumed: the previous list carried five names that had never once
# matched anything (MIT, Stanford, Harvard, IBM, Salesforce) while missing
# the single most-mentioned organization in the whole feed -- Google, 23
# mentions. Also added are the data-center/grid players this beat actually
# turns on (utilities, grid operators, colo and chip firms), which a
# generic big-tech list leaves out entirely.
WATCHLIST = [
    # universities / the home institution
    "Northeastern",
    # hyperscalers and AI labs
    "Google", "Microsoft", "Amazon", "AWS", "Meta", "OpenAI", "Anthropic",
    "xAI", "Oracle", "Apple", "Alibaba", "Tencent", "ByteDance", "DeepSeek", "Mistral",
    # silicon
    "Nvidia", "AMD", "Intel", "TSMC", "Samsung",
    # colo / data-center operators and builders
    "Equinix", "Digital Realty", "CoreWeave", "Vantage", "Crusoe", "Vertiv",
    "Schneider Electric", "Siemens",
    # grid operators and utilities -- the other half of this story
    "ERCOT", "PJM", "Dominion", "Duke Energy", "NextEra", "Constellation",
    "Exelon", "Entergy", "Talen", "Vistra", "AEP", "Xcel",
]

OUT_DIR = "docs"
# GitHub Pages project site. The embed iframe in EMBED.md uses this origin.
PAGES_BASE = "https://joshuam0y.github.io/sustainable-ai-weekly-monitor/"
EMBED_MESSAGE_SOURCE = "sustainable-ai-weekly-monitor"
EMBED_VISIBLE = 8
EMBED_PER_CATEGORY = 8
DISPLAY_WINDOW_DAYS = 30
NEW_WINDOW_HOURS = 26

SPIKE_CURRENT_DAYS = 7
SPIKE_BASELINE_DAYS = 23  # the 23 days before the current window
SPIKE_MIN_MENTIONS = 2
SPIKE_RATIO_THRESHOLD = 1.75


def parse_dt(value, fallback):
    if not value:
        return fallback
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        pass
    try:
        return parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return fallback


def resolve_dt(row):
    """The article's real publish date when available, else when we first saw it."""
    dt = None
    if row["published"]:
        try:
            dt = parsedate_to_datetime(row["published"])
        except (TypeError, ValueError):
            dt = None
    if dt is None and row["first_seen"]:
        try:
            dt = datetime.fromisoformat(row["first_seen"])
        except ValueError:
            dt = None
    if dt is not None and dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def load_articles(conn, since):
    rows = conn.execute(
        "SELECT * FROM articles WHERE first_seen >= ? ORDER BY first_seen DESC", (since.isoformat(),)
    ).fetchall()
    return rows


def last_run_at(conn):
    row = conn.execute("SELECT run_at FROM runs ORDER BY run_at DESC LIMIT 1").fetchone()
    return row["run_at"] if row else None


# Whole-word matching, not substring. Confirmed live: the substring test
# this replaces scored "MIT" 24 times without a single real MIT article --
# every hit came from inside an ordinary word ("Limiting", "permitting",
# "Summit", "Commits", "committee", "admits"), which then fed straight
# into the "Unusual this week" panel as if it were news about MIT.
WATCHLIST_PATTERNS = [(org, re.compile(r"\b" + re.escape(org) + r"\b", re.IGNORECASE)) for org in WATCHLIST]


def _mention_counts(titles):
    counts = Counter()
    for title in titles:
        for org, pattern in WATCHLIST_PATTERNS:
            if pattern.search(title):
                counts[org] += 1
    return counts


def spike_orgs(conn, now):
    """
    Flags organizations mentioned meaningfully more this week than their own
    recent baseline rate. A flat all-time mention count (the old "Trending"
    box) just rewards whichever org is talked about most overall -- it can't
    tell you what actually *changed*, which is specifically what this
    project's brief asks for ("recognizing anything new or unusual").
    """
    current_start = now - timedelta(days=SPIKE_CURRENT_DAYS)
    baseline_start = current_start - timedelta(days=SPIKE_BASELINE_DAYS)

    # Off-topic rows are excluded here for the same reason they're excluded
    # from the tab counts: a burst of investor-sentiment stories naming a
    # chipmaker shouldn't register as this beat's news "spiking".
    current_titles = [
        r["title"] for r in conn.execute(
            "SELECT title FROM articles WHERE first_seen >= ? AND IFNULL(is_core_topic, 1) != 0",
            (current_start.isoformat(),),
        ).fetchall()
    ]
    baseline_titles = [
        r["title"] for r in conn.execute(
            "SELECT title FROM articles WHERE first_seen >= ? AND first_seen < ? "
            "AND IFNULL(is_core_topic, 1) != 0",
            (baseline_start.isoformat(), current_start.isoformat()),
        ).fetchall()
    ]

    current_counts = _mention_counts(current_titles)
    baseline_counts = _mention_counts(baseline_titles)

    results = []
    for org, current in current_counts.items():
        if current < SPIKE_MIN_MENTIONS:
            continue
        baseline = baseline_counts.get(org, 0)
        if baseline == 0:
            results.append({"org": org, "count": current, "ratio": None})  # brand new this week
            continue
        ratio = (current / SPIKE_CURRENT_DAYS) / (baseline / SPIKE_BASELINE_DAYS)
        if ratio >= SPIKE_RATIO_THRESHOLD:
            results.append({"org": org, "count": current, "ratio": ratio})

    results.sort(key=lambda r: r["ratio"] if r["ratio"] is not None else float("inf"), reverse=True)
    return results[:6]


def spike_data_is_immature(conn, now):
    """
    True until this project has scraped for a full baseline+current window.
    Before that, every org looks "NEW" simply because there's no older
    first_seen data to compare against yet -- not because it's actually
    novel. Worth flagging explicitly rather than silently overclaiming.
    """
    row = conn.execute("SELECT MIN(first_seen) m FROM articles").fetchone()
    if not row or not row["m"]:
        return True
    earliest = parse_dt(row["m"], now)
    return (now - earliest).days < (SPIKE_CURRENT_DAYS + SPIKE_BASELINE_DAYS)


def readable_date(dt, now):
    """Calendar date in Eastern time. Today and Yesterday when the story is
    that fresh; otherwise 'Dec 9, 2026' (no zero-padded day). Returns
    (short_label, iso_date, full_label)."""
    local = dt.astimezone(EASTERN)
    full = f"{local.strftime('%B')} {local.day}, {local.year}"
    iso = local.date().isoformat()
    age_days = (now.astimezone(EASTERN).date() - local.date()).days
    if age_days == 0:
        short = "Today"
    elif age_days == 1:
        short = "Yesterday"
    else:
        short = f"{local.strftime('%b')} {local.day}, {local.year}"
    return short, iso, full


def date_markup(dt, now):
    """Visible date plus an ISO datetime for filtering and screen readers."""
    if not dt:
        return "Unknown date", ""
    short, iso, full = readable_date(dt, now)
    hidden = ""
    if short in ("Today", "Yesterday"):
        hidden = f'<span class="visually-hidden">, {html_lib.escape(full)}</span>'
    markup = f'<time datetime="{iso}">{html_lib.escape(short)}{hidden}</time>'
    return markup, iso


def load_feed_problems(conn):
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='feed_status'"
    ).fetchone()
    if not exists:
        return []
    labels = []
    for row in conn.execute(
        "SELECT source, detail FROM feed_status WHERE ok = 0 ORDER BY source, detail"
    ):
        label = f"{row['source']}: {row['detail']}"
        if label not in labels:
            labels.append(label)
    return labels


def summary_stats(rows, now):
    sources = {r["source"] for r in rows if r["source"]}
    # "Days covered" means scan history, not article age -- deliberately
    # first_seen (when WE found it), not resolve_dt()'s real published
    # date. Confirmed live: Northeastern's tag feeds return evergreen/
    # all-time content, not just recent items (one real article from
    # 2013), which made this stat read "Days covered: 4942" when it used
    # the article's actual publish date instead.
    first_seen_dates = [parse_dt(r["first_seen"], None) for r in rows]
    first_seen_dates = [d for d in first_seen_dates if d]
    return {
        "total": len(rows),
        "sources": len(sources),
        "oldest": min(first_seen_dates) if first_seen_dates else now,
        "off_topic": sum(1 for r in rows if r["is_core_topic"] == 0),
    }


def top_picks(dated_rows, per_category=5):
    """The top N by relevance_score in each bucket -- on-topic isn't the
    same as a *strong, central* example of a bucket's specific theme, and
    the boss wants an easy way to skip straight to the best of each rather
    than reading everything on-topic with equal weight.

    Takes render()'s already newest-first-sorted dated_rows and does a
    stable sort by score only, so ties keep that recency order instead of
    being shuffled arbitrarily.
    """
    by_category = {}
    for _dt, row, _is_new in dated_rows:
        if row["is_core_topic"] == 0 or row["relevance_score"] is None:
            continue
        by_category.setdefault(row["category"], []).append(row)

    picks = set()
    for cat_rows in by_category.values():
        ranked = sorted(cat_rows, key=lambda r: -r["relevance_score"])
        for r in ranked[:per_category]:
            picks.add(r["link"])
    return picks


def _article_row_html(row, is_new, dt, is_top_pick, now):
    cat = row["category"]
    cat_label = CATEGORY_LABELS.get(cat, cat)
    topic_tag = row["topic_tag"]
    topic_label = TOPIC_TAG_LABELS.get(topic_tag)
    title = strip_source_suffix(row["title"], row["source"] or "")
    src = html_lib.escape(row["source"] or "Unknown source")
    date_markup_html, date_attr = date_markup(dt, now)
    ai_summary = row["ai_summary"]
    summary_html = f'<span class="row-summary">{html_lib.escape(ai_summary)}</span>' if ai_summary else ""
    new_tag = '<span class="tag tag-new">New</span>' if is_new else ""
    is_off_topic = row["is_core_topic"] == 0
    off_topic_tag = '<span class="tag tag-offtopic">Off-topic?</span>' if is_off_topic else ""
    top_pick_tag = '<span class="tag tag-toppick">Top pick</span>' if is_top_pick else ""
    topic_chip = f'<span class="topic-chip">{html_lib.escape(topic_label)}</span>' if topic_label else ""
    search_blob = html_lib.escape(
        (title + " " + (row["source"] or "") + " " + (ai_summary or "") + " " + (topic_label or "")).lower()
    )

    return f"""
    <a class="article-row" href="{html_lib.escape(row['link'])}" target="_blank" rel="noopener"
       data-category="{cat}" data-topictag="{topic_tag or ''}" data-date="{date_attr}"
       data-new="{'1' if is_new else '0'}" data-offtopic="{'1' if is_off_topic else '0'}"
       data-toppick="{'1' if is_top_pick else '0'}" data-search="{search_blob}">
      <span class="article-row-body">
        <span class="article-row-title">{top_pick_tag}{new_tag}{off_topic_tag} {html_lib.escape(title)}</span>
        <span class="article-row-meta">{src} &middot; {date_markup_html} &middot; {html_lib.escape(cat_label)}{topic_chip}</span>
        {summary_html}
      </span>
    </a>
    """


STYLE = """
<style>
  @import url('https://fonts.googleapis.com/css2?family=Manrope:wght@700;800&family=Source+Sans+3:wght@400;500;600;700&display=swap');

  :root {
    color-scheme: light;
    --bg: #EEF1F6; --surface: #ffffff; --surface-2: #E3E8F1;
    --ink: #10182B; --ink-dim: #4B5670; --ink-muted: #3E4760;
    --border: rgba(16,24,43,0.09); --shadow: 0 1px 2px rgba(16,24,43,.05), 0 10px 26px rgba(16,24,43,.07);
    --accent: #2A4FDE; --accent-bg: rgba(42,79,222,0.10);
    --up: #95470B; --up-bg: rgba(149,71,11,0.12);
    --pick: #7A5F00; --pick-bg: rgba(122,95,0,0.14);
  }
  @media (prefers-color-scheme: dark) {
    :root:not([data-theme="light"]) {
      color-scheme: dark;
      --bg: #0A0F1C; --surface: #171F35; --surface-2: #212B45;
      --ink: #E9EDF7; --ink-dim: #AEB7CC; --ink-muted: #C5CCDC;
      --border: rgba(255,255,255,0.08); --shadow: 0 1px 2px rgba(0,0,0,.35), 0 12px 30px rgba(0,0,0,.4);
      --accent: #7C97FF; --accent-bg: rgba(124,151,255,0.16);
      --up: #EF9758; --up-bg: rgba(239,151,88,0.16);
      --pick: #E8C34A; --pick-bg: rgba(232,195,74,0.18);
    }
  }
  :root[data-theme="dark"] {
    color-scheme: dark;
    --bg: #0A0F1C; --surface: #171F35; --surface-2: #212B45;
    --ink: #E9EDF7; --ink-dim: #AEB7CC; --ink-muted: #C5CCDC;
    --border: rgba(255,255,255,0.08); --shadow: 0 1px 2px rgba(0,0,0,.35), 0 12px 30px rgba(0,0,0,.4);
    --accent: #7C97FF; --accent-bg: rgba(124,151,255,0.16);
    --up: #EF9758; --up-bg: rgba(239,151,88,0.16);
    --pick: #E8C34A; --pick-bg: rgba(232,195,74,0.18);
  }
  * { box-sizing: border-box; }
  html { font-size: 17px; }
  html, body { margin: 0; padding: 0; }
  body {
    background: var(--bg); color: var(--ink); line-height: 1.55;
    font-family: 'Source Sans 3', -apple-system, "Segoe UI", system-ui, sans-serif;
    -webkit-font-smoothing: antialiased;
  }
  h1, h2, .brand { font-family: 'Manrope', 'Source Sans 3', sans-serif; }
  a:focus-visible, button:focus-visible, input:focus-visible, select:focus-visible {
    outline: 2px solid var(--accent); outline-offset: 2px; border-radius: 4px;
  }
  .visually-hidden {
    position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px;
    overflow: hidden; clip: rect(0, 0, 0, 0); white-space: nowrap; border: 0;
  }

  header.site {
    display: flex; justify-content: space-between; align-items: flex-end; gap: 16px; flex-wrap: wrap;
    max-width: 1220px; margin: 0 auto; padding: 26px 24px 20px; border-bottom: 1px solid var(--border);
    flex: none; width: 100%;
  }
  .brand { font-size: 27px; font-weight: 800; letter-spacing: -0.02em; margin: 0; }
  .tagline { margin: 8px 0 0; color: var(--ink-dim); font-size: 15px; max-width: 58ch; line-height: 1.6; }
  .header-meta { font-size: 13px; color: var(--ink-muted); margin-top: 9px; font-weight: 600; }
  .theme-toggle {
    background: var(--surface); color: var(--ink); border: 1px solid var(--border);
    border-radius: 8px; padding: 9px 15px; font-size: 14px; font-weight: 600; cursor: pointer; font-family: inherit;
    box-shadow: var(--shadow);
  }
  .theme-toggle:hover { border-color: var(--accent); color: var(--accent); }

  .layout {
    max-width: 1220px; margin: 0 auto; padding: 22px 24px 40px; display: flex; gap: 28px; align-items: flex-start;
    width: 100%;
  }

  .sidebar { width: 280px; flex: none; position: sticky; top: 20px; }
  .sidebar h2 { font-size: 13px; font-weight: 700; letter-spacing: 0.04em; text-transform: uppercase; margin: 21px 0 10px; color: var(--ink-muted); }
  .sidebar h2:first-child { margin-top: 0; }
  .side-search {
    width: 100%; padding: 10px 13px; border: 1px solid var(--border); border-radius: 9px;
    background: var(--surface); color: var(--ink); font-size: 15px; font-family: inherit;
  }
  .side-search:focus { outline: none; border-color: var(--accent); box-shadow: 0 0 0 3px var(--accent-bg); }
  .side-select {
    width: 100%; padding: 9px 11px; border-radius: 9px; border: 1px solid var(--border);
    background: var(--surface); color: var(--ink); font-size: 14.5px; font-family: inherit;
  }
  .side-toggle { display: flex; align-items: center; gap: 9px; font-size: 14.5px; color: var(--ink-dim); margin-top: 12px; font-weight: 500; }
  .side-toggle input { accent-color: var(--accent); width: 17px; height: 17px; }

  .spike-box { font-size: 14px; }
  .spike-chip { display: inline-flex; align-items: center; gap: 5px; margin: 3px 4px 3px 0; }
  .spike-badge { font-size: 11px; font-weight: 700; border-radius: 5px; padding: 2px 7px; color: #fff; background: var(--up); }
  .spike-badge.spike-new { background: var(--ink-muted); }
  .spike-hint { font-size: 12.5px; color: var(--ink-muted); margin-top: 8px; line-height: 1.55; }

  .stat-line { font-size: 14px; color: var(--ink-dim); display: flex; justify-content: space-between; padding: 4px 0; font-weight: 500; }
  .stat-line b { color: var(--ink); font-weight: 700; }

  .sidebar-footer { font-size: 12.5px; color: var(--ink-muted); margin-top: 21px; padding-top: 16px; border-top: 1px solid var(--border); line-height: 1.6; }

  .main { flex: 1; min-width: 0; }

  .how-to {
    display: flex; flex-wrap: wrap; gap: 9px 22px; align-items: center; flex-shrink: 0;
    background: var(--accent-bg); border-radius: 10px; padding: 12px 17px; margin-bottom: 18px;
  }
  .how-to-item { display: flex; align-items: center; gap: 8px; font-size: 14px; color: var(--ink-dim); font-weight: 500; }
  .how-to-num {
    display: inline-flex; align-items: center; justify-content: center; width: 19px; height: 19px;
    border-radius: 50%; background: var(--accent); color: #fff; font-size: 11px; font-weight: 800; flex: none;
  }

  .type-tabs {
    display: flex; gap: 4px; margin-bottom: 15px; border-bottom: 1px solid var(--border);
    overflow-x: auto; -webkit-overflow-scrolling: touch; min-width: 0; max-width: 100%; flex-shrink: 0;
  }
  .type-tab {
    background: none; border: none; border-bottom: 2px solid transparent; padding: 10px 4px; margin-right: 18px;
    font-size: 15px; font-weight: 600; color: var(--ink-dim); cursor: pointer; font-family: inherit;
    white-space: nowrap; flex: none;
  }
  .type-tab:hover { color: var(--ink); }
  .type-tab.on { color: var(--accent); border-bottom-color: var(--accent); }
  .type-tab .count { color: var(--ink-muted); font-weight: 700; margin-left: 4px; }

  .topic-pills { display: flex; gap: 7px; flex-wrap: wrap; margin-bottom: 15px; flex-shrink: 0; }
  .topic-pill {
    background: var(--surface); border: 1px solid var(--border); border-radius: 20px;
    padding: 6px 13px; font-size: 13px; font-weight: 600; color: var(--ink-dim); cursor: pointer;
    font-family: inherit; white-space: nowrap;
  }
  .topic-pill:hover { border-color: var(--accent); color: var(--ink); }
  .topic-pill.on { background: var(--accent); border-color: var(--accent); color: #fff; }
  .topic-pill .count { opacity: 0.8; margin-left: 3px; }
  .topic-pill.empty { opacity: 0.4; cursor: default; }
  .topic-pill.empty:hover { border-color: var(--border); color: var(--ink-dim); }

  #resultCount { font-size: 13.5px; color: var(--ink-muted); margin-bottom: 13px; font-weight: 600; flex-shrink: 0; }

  .article-list { display: flex; flex-direction: column; gap: 9px; }
  .article-row {
    display: flex; align-items: flex-start; gap: 12px; padding: 16px 18px; border-radius: 12px;
    border: 1px solid var(--border); background: var(--surface);
    text-decoration: none; color: inherit; transition: transform .12s ease, box-shadow .12s ease, border-color .12s ease;
  }
  .article-row:hover { box-shadow: var(--shadow); border-color: var(--accent); transform: translateY(-1px); }
  .article-row-body { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 5px; }
  .article-row-title { font-size: 17.5px; font-weight: 700; color: var(--ink); min-width: 0; overflow-wrap: break-word; line-height: 1.4; }
  .article-row-meta { font-size: 13.5px; color: var(--ink-dim); min-width: 0; font-weight: 600; }
  .row-summary { font-size: 14.5px; color: var(--ink-dim); line-height: 1.6; min-width: 0; overflow-wrap: break-word; }
  .tag { font-size: 11px; font-weight: 700; border-radius: 5px; padding: 2px 8px; margin-right: 7px; vertical-align: middle; }
  .tag-new { background: var(--accent-bg); color: var(--accent); }
  .tag-offtopic { background: var(--up-bg); color: var(--up); }
  .tag-toppick { background: var(--pick-bg); color: var(--pick); }
  .topic-chip {
    display: inline-block; margin-left: 8px; padding: 1px 9px; border-radius: 20px;
    background: var(--surface-2); color: var(--ink-dim); font-size: 12px; font-weight: 600;
    vertical-align: middle;
  }

  .empty-state { text-align: center; padding: 60px 20px; color: var(--ink-dim); font-size: 15px; flex-shrink: 0; }
  .empty-state p { margin: 0; }
  .empty-state button {
    margin-top: 14px; background: var(--surface); color: var(--accent); border: 1px solid var(--accent);
    border-radius: 8px; padding: 8px 14px; font: inherit; font-weight: 700; cursor: pointer;
  }
  .empty-state button:hover { background: var(--accent-bg); }
  .feed-problems { margin: 6px 0 0; padding-left: 18px; font-size: 13.5px; color: var(--ink-dim); }
  footer.site-footer {
    margin: 18px 0 4px; padding-top: 16px; border-top: 1px solid var(--border);
    font-size: 13px; color: var(--ink-muted); line-height: 1.6; flex-shrink: 0;
  }
  footer.site-footer a { color: var(--accent); }

  /* Contain scrolling to the sidebar/article-list panes on desktop, instead of
     the whole page growing to fit hundreds of cards -- the header and search/
     filters stay put while only the list underneath scrolls. */
  @media (min-width: 761px) {
    html, body { height: 100%; }
    body { display: flex; flex-direction: column; overflow: hidden; }
    .layout { flex: 1 1 auto; min-height: 0; align-items: stretch; }
    .sidebar { order: 2; position: static; overflow-y: auto; padding-right: 6px; }
    .main { order: 1; overflow-y: auto; padding-right: 6px; display: flex; flex-direction: column; min-height: 0; }
    .article-list { flex: 1 1 auto; }
  }

  @media (max-width: 760px) {
    .layout { flex-direction: column; align-items: stretch; }
    .main { min-width: 0; }
    .sidebar { width: 100%; position: static; }
    .article-row-title { font-size: 16px; }
  }
</style>
"""

HOW_TO_HTML = """
<div class="how-to">
  <span class="how-to-item"><span class="how-to-num">1</span>Newest first, updated hourly</span>
  <span class="how-to-item"><span class="how-to-num">2</span>Tabs = category, pills below = AI-tagged theme</span>
  <span class="how-to-item"><span class="how-to-num">3</span>Sidebar: search, date, top picks, off-topic reveal</span>
</div>
"""

SCRIPT = """
<script>
function initTheme() {
  const saved = localStorage.getItem('theme');
  if (saved) document.documentElement.setAttribute('data-theme', saved);
  const btn = document.getElementById('themeToggle');
  function label() {
    const cur = document.documentElement.getAttribute('data-theme');
    const dark = cur ? cur === 'dark' : window.matchMedia('(prefers-color-scheme: dark)').matches;
    btn.textContent = dark ? 'Switch to light' : 'Switch to dark';
  }
  btn.addEventListener('click', function () {
    const cur = document.documentElement.getAttribute('data-theme');
    const dark = cur ? cur === 'dark' : window.matchMedia('(prefers-color-scheme: dark)').matches;
    const next = dark ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', next);
    localStorage.setItem('theme', next);
    label();
  });
  label();
}

let activeCategory = 'all';
let activeTopicTag = 'all';
function applyFilters() {
  const search = document.getElementById('searchBox').value.trim().toLowerCase();
  const cutoff = document.getElementById('dateFilter').value;
  const onlyNew = document.getElementById('onlyNew').checked;
  const showOffTopic = document.getElementById('showOffTopic').checked;
  const onlyTopPicks = document.getElementById('onlyTopPicks').checked;
  let visible = 0;
  // Counts are faceted: a tab/pill shows what you'd get if you clicked it
  // GIVEN everything else already selected, so it never advertises a
  // number the click can't deliver. Each dimension is therefore counted
  // while ignoring only its own filter.
  const catCounts = {};
  const tagCounts = {};
  let allTabCount = 0;
  document.querySelectorAll('.article-row').forEach(function (row) {
    const okCategory = activeCategory === 'all' || row.dataset.category === activeCategory;
    const okTag = activeTopicTag === 'all' || row.dataset.topictag === activeTopicTag;
    const okRest = (!onlyNew || row.dataset.new === '1')
      && (!onlyTopPicks || row.dataset.toppick === '1')
      && (showOffTopic || row.dataset.offtopic !== '1')
      && (!cutoff || (row.dataset.date && row.dataset.date >= cutoff))
      && (!search || row.dataset.search.indexOf(search) !== -1);

    if (okRest && okTag) {
      allTabCount++;
      const c = row.dataset.category;
      catCounts[c] = (catCounts[c] || 0) + 1;
    }
    if (okRest && okCategory) {
      const t = row.dataset.topictag;
      if (t) tagCounts[t] = (tagCounts[t] || 0) + 1;
    }

    const show = okCategory && okTag && okRest;
    row.style.display = show ? '' : 'none';
    if (show) visible++;
  });

  document.querySelectorAll('.type-tab').forEach(function (tab) {
    const span = tab.querySelector('.count');
    if (!span) return;
    const cat = tab.dataset.category;
    span.textContent = cat === 'all' ? allTabCount : (catCounts[cat] || 0);
  });
  document.querySelectorAll('.topic-pill').forEach(function (pill) {
    const span = pill.querySelector('.count');
    if (!span) return;
    const n = tagCounts[pill.dataset.topictag] || 0;
    span.textContent = n;
    // A pill that can only return nothing shouldn't look clickable --
    // but the active one stays usable so you can always clear it.
    const dead = n === 0 && pill.dataset.topictag !== activeTopicTag;
    pill.classList.toggle('empty', dead);
  });

  var message = visible + ' shown';
  if (visible === 0 && document.querySelector('.article-row')) {
    message = '0 shown. Nothing matches these filters.';
  }
  document.getElementById('resultCount').textContent = message;
  const empty = document.getElementById('emptyState');
  if (empty) empty.style.display = visible === 0 ? 'block' : 'none';
}

document.addEventListener('DOMContentLoaded', function () {
  initTheme();
  function markPressed(selector, attr, value) {
    document.querySelectorAll(selector).forEach(function (el) {
      var on = el.dataset[attr] === value;
      el.classList.toggle('on', on);
      el.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
  }
  document.querySelectorAll('.type-tab').forEach(function (tab) {
    tab.addEventListener('click', function () {
      activeCategory = tab.dataset.category;
      markPressed('.type-tab', 'category', activeCategory);
      applyFilters();
    });
  });
  document.querySelectorAll('.topic-pill').forEach(function (pill) {
    pill.addEventListener('click', function () {
      if (pill.classList.contains('empty')) return;  // would return nothing
      activeTopicTag = pill.dataset.topictag;
      markPressed('.topic-pill', 'topictag', activeTopicTag);
      applyFilters();
    });
  });
  document.getElementById('searchBox').addEventListener('input', applyFilters);
  document.getElementById('dateFilter').addEventListener('change', applyFilters);
  document.getElementById('onlyNew').addEventListener('change', applyFilters);
  document.getElementById('onlyTopPicks').addEventListener('change', applyFilters);
  document.getElementById('showOffTopic').addEventListener('change', applyFilters);
  var clearBtn = document.getElementById('clearFilters');
  if (clearBtn) clearBtn.addEventListener('click', function () {
    document.getElementById('searchBox').value = '';
    document.getElementById('dateFilter').value = '';
    document.getElementById('onlyNew').checked = false;
    document.getElementById('onlyTopPicks').checked = false;
    document.getElementById('showOffTopic').checked = false;
    activeCategory = 'all';
    activeTopicTag = 'all';
    markPressed('.type-tab', 'category', 'all');
    markPressed('.topic-pill', 'topictag', 'all');
    applyFilters();
  });
  applyFilters();
});
</script>
"""


def select_embed_rows(dated_rows, per_category=EMBED_PER_CATEGORY):
    """Newest on-topic stories, capped per category so each chip has items
    and the default All view is still the latest news overall."""
    chosen = []
    counts = {cat: 0 for cat in CATEGORY_ORDER}
    for dt, row, is_new in dated_rows:
        if row["is_core_topic"] == 0:
            continue
        cat = row["category"]
        if cat not in counts or counts[cat] >= per_category:
            continue
        counts[cat] += 1
        chosen.append((dt, row, is_new))
    return chosen


def _embed_item_html(row, is_new, dt, now, hidden):
    title = strip_source_suffix(row["title"], row["source"] or "")
    date_html, _iso = date_markup(dt, now)
    summary = row["ai_summary"] or ""
    if summary.startswith("Pre-filtered:"):
        summary = ""
    summary_html = f'<span class="embed-summary">{html_lib.escape(summary)}</span>' if summary else ""
    # The widget is already "the latest", so a New badge on every row is noise.
    hidden_attr = " hidden" if hidden else ""
    src = html_lib.escape(row["source"] or "Unknown source")
    cat = row["category"]
    cat_label = CATEGORY_LABELS.get(cat, cat)
    return f"""
    <li class="embed-item" data-category="{html_lib.escape(cat)}"{hidden_attr}>
      <a href="{html_lib.escape(row['link'], quote=True)}" target="_blank" rel="noopener">
        <span class="embed-title">{html_lib.escape(title)}</span>
        <span class="embed-meta">{src} &middot; {date_html} &middot; {html_lib.escape(cat_label)}</span>
        {summary_html}
      </a>
    </li>"""


def format_scan_time(run_at):
    parsed = parse_dt(run_at, None) if run_at else None
    if parsed is None:
        return "Not scanned yet", ""
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    local = parsed.astimezone(EASTERN)
    hour = int(local.strftime("%I"))
    label = (
        f"{local.strftime('%B')} {local.day}, {local.year}, "
        f"{hour}:{local.strftime('%M')} {local.strftime('%p')} ET"
    )
    return label, local.isoformat()


EMBED_STYLE = """
<style>
  :root { color-scheme: light; }
  * { box-sizing: border-box; }
  [hidden] { display: none !important; }
  html, body { margin: 0; padding: 0; background: #fff; color: #1b1b1b; }
  body {
    font-family: "Open Sans", "Segoe UI", Helvetica, Arial, sans-serif;
    font-size: 16px; line-height: 1.45; padding: 2px 2px 8px;
    -webkit-font-smoothing: antialiased;
  }
  .embed { border-top: 3px solid #C8102E; padding-top: 12px; }
  .embed-header { margin: 0 0 12px; }
  .embed h1 { font-size: 20px; line-height: 1.25; font-weight: 700; margin: 0; color: #111; }
  .embed-updated { margin: 4px 0 0; font-size: 13px; color: #3E4760; }
  .embed-chips { display: flex; flex-wrap: wrap; gap: 8px; margin: 0 0 12px; }
  .embed-chip {
    appearance: none; border: 1px solid #d0d0d0; background: #fff; color: #1b1b1b;
    border-radius: 999px; padding: 6px 12px; min-height: 40px; font: inherit;
    font-size: 14px; font-weight: 700; cursor: pointer; line-height: 1.2;
  }
  .embed-chip:hover { border-color: #C8102E; color: #C8102E; }
  .embed-chip.on { background: #C8102E; border-color: #C8102E; color: #fff; }
  .embed-chip.on:hover { color: #fff; }
  .embed-chip:focus-visible, .embed-item a:focus-visible, .embed-all:focus-visible {
    outline: 2px solid #C8102E; outline-offset: 2px;
  }
  .embed-list { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 8px; }
  .embed-item a {
    display: block; text-decoration: none; color: inherit; background: #fff;
    border: 1px solid #e4e4e4; border-radius: 8px; padding: 10px 12px;
  }
  .embed-item a:hover { border-color: #C8102E; }
  .embed-title { display: block; font-weight: 700; font-size: 16px; line-height: 1.35; color: #111; overflow-wrap: anywhere; }
  .embed-meta { display: block; margin-top: 4px; font-size: 13px; color: #3E4760; font-weight: 600; }
  .embed-summary {
    display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical;
    overflow: hidden; margin-top: 4px; font-size: 14px; line-height: 1.45; color: #333; font-weight: 400;
  }
  .embed-empty { margin: 8px 0 4px; color: #3E4760; font-size: 15px; }
  .embed-more { margin: 14px 0 0; }
  .embed-all { color: #C8102E; font-weight: 700; text-underline-offset: 3px; }
  .embed-all:hover { color: #8a1022; }
  .visually-hidden {
    position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px;
    overflow: hidden; clip: rect(0, 0, 0, 0); white-space: nowrap; border: 0;
  }
  @media (max-width: 480px) {
    body { padding: 0 0 8px; }
    .embed-title { font-size: 16px; }
  }
</style>
"""

EMBED_SCRIPT = """
<script>
(function () {
  var SOURCE = "__SOURCE__";
  var DEFAULT_LIMIT = __LIMIT__;
  var params = new URLSearchParams(window.location.search);
  var limit = parseInt(params.get("n"), 10);
  if (!isFinite(limit) || limit < 1) limit = DEFAULT_LIMIT;
  if (limit > 20) limit = 20;
  var allowed = { all: 1, northeastern: 1, scope3_ai_audit: 1, scope3_cloud: 1, conversation: 1 };
  var active = params.get("category");
  if (!allowed[active]) active = "all";

  var items = Array.prototype.slice.call(document.querySelectorAll(".embed-item"));
  var empty = document.getElementById("embedEmpty");
  var chips = Array.prototype.slice.call(document.querySelectorAll(".embed-chip"));
  var lastHeight = 0;

  function measure() {
    // The list's own height, not the document. documentElement.scrollHeight
    // grows to fill the iframe, so posting it makes the parent add a couple
    // of pixels, which makes the next measurement taller, forever.
    var main = document.querySelector("main");
    if (!main) return Math.ceil(document.body.scrollHeight);
    var box = main.getBoundingClientRect().height;
    var cs = window.getComputedStyle(document.body);
    var extra = (parseFloat(cs.paddingTop) || 0) + (parseFloat(cs.paddingBottom) || 0)
      + (parseFloat(cs.marginTop) || 0) + (parseFloat(cs.marginBottom) || 0);
    return Math.ceil(box + extra);
  }

  function publish() {
    if (!window.parent || window.parent === window) return;
    var height = measure();
    if (height === lastHeight) return;
    lastHeight = height;
    window.parent.postMessage({ source: SOURCE, kind: "height", height: height }, "*");
  }

  function apply() {
    var shown = 0;
    for (var i = 0; i < items.length; i++) {
      var item = items[i];
      var ok = active === "all" || item.getAttribute("data-category") === active;
      var show = ok && shown < limit;
      item.hidden = !show;
      if (show) shown++;
    }
    if (empty) empty.hidden = shown !== 0;
    for (var j = 0; j < chips.length; j++) {
      var on = chips[j].getAttribute("data-category") === active;
      chips[j].classList.toggle("on", on);
      chips[j].setAttribute("aria-pressed", on ? "true" : "false");
    }
    lastHeight = 0;
    publish();
  }

  for (var k = 0; k < chips.length; k++) {
    chips[k].addEventListener("click", function () {
      active = this.getAttribute("data-category");
      apply();
    });
  }

  apply();
  window.addEventListener("resize", function () { lastHeight = 0; publish(); });
  window.addEventListener("load", function () { lastHeight = 0; publish(); });
  if (window.ResizeObserver) {
    new ResizeObserver(function () { publish(); }).observe(document.documentElement);
  }
})();
</script>
"""


def render_embed(dated_rows, now, run_at):
    chosen = select_embed_rows(dated_rows)
    items = []
    for index, (dt, row, is_new) in enumerate(chosen):
        items.append(_embed_item_html(row, is_new, dt, now, hidden=index >= EMBED_VISIBLE))

    chips = []
    chip_defs = [("all", "All")] + [(cat, CATEGORY_LABELS[cat]) for cat in CATEGORY_ORDER]
    # Shorter chip labels so they fit a narrow column on a phone.
    chip_labels = {
        "all": "All",
        "northeastern": "Northeastern",
        "scope3_ai_audit": "Scope 3 AI audits",
        "scope3_cloud": "Scope 3 cloud",
        "conversation": "Conversation",
    }
    for key, _label in chip_defs:
        pressed = "true" if key == "all" else "false"
        on = " on" if key == "all" else ""
        chips.append(
            f'<button type="button" class="embed-chip{on}" data-category="{key}" '
            f'aria-pressed="{pressed}">{html_lib.escape(chip_labels[key])}</button>'
        )

    if chosen:
        empty_attr = " hidden"
        empty_text = "No recent stories in this category."
    else:
        empty_attr = ""
        empty_text = "No stories yet. Check back after the next hourly scan."

    updated_label, updated_iso = format_scan_time(run_at)
    if updated_iso:
        updated_html = f'<time datetime="{html_lib.escape(updated_iso)}">{html_lib.escape(updated_label)}</time>'
    else:
        updated_html = html_lib.escape(updated_label)

    script = EMBED_SCRIPT.replace("__SOURCE__", EMBED_MESSAGE_SOURCE).replace("__LIMIT__", str(EMBED_VISIBLE))

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>Sustainable AI news</title>
{EMBED_STYLE}
</head>
<body>
  <main class="embed">
    <header class="embed-header">
      <h1>Sustainable AI news</h1>
      <p class="embed-updated">Updated {updated_html}</p>
    </header>
    <p class="visually-hidden">Article links open in a new tab. Choose a category to filter this list.</p>
    <div class="embed-chips" role="group" aria-label="Category">{"".join(chips)}</div>
    <ul class="embed-list">{"".join(items)}</ul>
    <p class="embed-empty" id="embedEmpty"{empty_attr}>{empty_text}</p>
    <p class="embed-more"><a class="embed-all" href="index.html" target="_blank" rel="noopener">See all news</a></p>
  </main>
{script}
</body>
</html>
"""


def render(out_dir=None, db_path=None):
    if out_dir is None:
        out_dir = OUT_DIR
    conn = get_conn(db_path)
    now = datetime.now(timezone.utc)
    since = now - timedelta(days=DISPLAY_WINDOW_DAYS)
    rows = load_articles(conn, since)
    run_at = last_run_at(conn)

    new_cutoff = now - timedelta(hours=NEW_WINDOW_HOURS)

    # Counts below only include is_core_topic != 0 (on-topic or not yet
    # evaluated) -- real feedback: "relevancy over quantity," and a tab
    # count that includes rows hidden by default as off-topic overstates
    # what's actually there. Confirmed live: "Northeastern Mentions" showed
    # 31 while only 12 were actually visible without the off-topic toggle.
    # The true total is still fully visible via the sidebar's own "Flagged
    # off-topic" stat, so nothing is hidden, just not double-counted here.
    counts = {cat: 0 for cat in CATEGORY_ORDER}
    topic_counts = {tag: 0 for tag in TOPIC_TAG_ORDER}
    dated_rows = []
    new_count = 0
    visible_total = 0
    for row in rows:
        is_relevant_row = row["is_core_topic"] != 0
        if is_relevant_row:
            counts[row["category"]] = counts.get(row["category"], 0) + 1
            visible_total += 1
        # Match the JS default state (off-topic hidden) so the first paint
        # shows the same numbers applyFilters() computes a moment later.
        if is_relevant_row and row["topic_tag"] in topic_counts:
            topic_counts[row["topic_tag"]] += 1
        dt = resolve_dt(row)
        is_new = parse_dt(row["first_seen"], since) >= new_cutoff
        if is_new and is_relevant_row:
            new_count += 1
        dated_rows.append((dt, row, is_new))
    dated_rows.sort(key=lambda triple: triple[0] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    top_pick_links = top_picks(dated_rows)

    spikes = spike_orgs(conn, now)
    stats = summary_stats(rows, now)

    type_tabs = (
        f'<button type="button" class="type-tab on" data-category="all" aria-pressed="true">'
        f'All<span class="count">{visible_total}</span></button>'
    )
    for cat in CATEGORY_ORDER:
        label = CATEGORY_LABELS.get(cat, cat)
        type_tabs += (
            f'<button type="button" class="type-tab" data-category="{cat}" aria-pressed="false">'
            f'{html_lib.escape(label)}<span class="count">{counts.get(cat, 0)}</span></button>'
        )

    active_topic_tags = [tag for tag in TOPIC_TAG_ORDER if topic_counts.get(tag)]
    topic_pills_html = ""
    if active_topic_tags:
        pills = [
            '<button type="button" class="topic-pill on" data-topictag="all" aria-pressed="true">All topics</button>'
        ]
        for tag in active_topic_tags:
            label = TOPIC_TAG_LABELS[tag]
            pills.append(
                f'<button type="button" class="topic-pill" data-topictag="{tag}" aria-pressed="false">'
                f'{html_lib.escape(label)}<span class="count">{topic_counts[tag]}</span></button>'
            )
        topic_pills_html = (
            f'<div class="topic-pills" role="group" aria-label="Topic">{"".join(pills)}</div>'
        )

    rows_html = "".join(
        _article_row_html(row, is_new, dt, row["link"] in top_pick_links, now)
        for dt, row, is_new in dated_rows
    )
    empty_state = (
        '<div class="empty-state" id="emptyState" style="display:none">'
        "<p>Nothing matches these filters.</p>"
        '<button type="button" id="clearFilters">Clear filters</button>'
        "</div>"
    )
    if not rows:
        empty_state = (
            '<div class="empty-state" id="emptyState">'
            "<p>No stories yet. The monitor checks Google News and the Northeastern feeds every hour. "
            "The first articles show up after the next scan.</p>"
            "</div>"
        )

    spike_html = ""
    if spikes:
        chips = []
        for s in spikes:
            if s["ratio"] is None:
                badge = '<span class="spike-badge spike-new">NEW</span>'
            else:
                badge = f'<span class="spike-badge">{s["ratio"]:.1f}x</span>'
            chips.append(f'<span class="spike-chip">{badge} {html_lib.escape(s["org"])} &middot; {s["count"]}</span>')
        if spike_data_is_immature(conn, now):
            hint = "Still building up baseline history &mdash; \"NEW\" just means no older data to compare against yet."
        else:
            hint = "Mentioned meaningfully more than each org's own recent baseline, not just whoever's talked about most."
        spike_html = f"""
        <h2>Unusual this week</h2>
        <div class="spike-box">{"".join(chips)}<div class="spike-hint">{hint}</div></div>
        """

    stats_html = ""
    if stats["total"]:
        span_days = (now - stats["oldest"]).days if stats["oldest"] else DISPLAY_WINDOW_DAYS
        stats_html = f"""
        <h2>At a glance</h2>
        <div class="stat-line"><span>Articles tracked</span><b>{stats['total']}</b></div>
        <div class="stat-line"><span>Sources</span><b>{stats['sources']}</b></div>
        <div class="stat-line"><span>Days covered</span><b>{span_days}</b></div>
        <div class="stat-line"><span>New since last check</span><b>{new_count}</b></div>
        """
        if stats["off_topic"]:
            stats_html += (
                f'<div class="stat-line"><span>Flagged off-topic</span><b>{stats["off_topic"]}</b></div>'
            )

    now_eastern = now.astimezone(EASTERN)
    today_str = now_eastern.strftime("%Y-%m-%d")
    d3_str = (now_eastern - timedelta(days=3)).strftime("%Y-%m-%d")
    d7_str = (now_eastern - timedelta(days=7)).strftime("%Y-%m-%d")

    generated_at = "never"
    if run_at:
        parsed = parse_dt(run_at, None)
        generated_at = parsed.strftime("%B %-d, %Y at %-I:%M %p UTC") if parsed else run_at
    generated_at = html_lib.escape(generated_at)

    feed_labels = load_feed_problems(conn)
    feed_html = ""
    if feed_labels:
        items = "".join(f"<li>{html_lib.escape(label)}</li>" for label in feed_labels)
        feed_html = f"""
        <h2>Feed check</h2>
        <p class="spike-hint">A source did not respond on the last scan. Stories already collected are still listed.</p>
        <ul class="feed-problems">{items}</ul>
        """

    out_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Cache-Control" content="no-cache, no-store, must-revalidate">
<title>Sustainable AI Weekly Monitor</title>
{STYLE}
</head>
<body>
  <header class="site">
    <div>
      <h1 class="brand">Sustainable AI Weekly Monitor</h1>
      <p class="tagline">AI &amp; sustainability news, Scope 3 audits, and cloud carbon reporting &mdash; updated hourly.</p>
      <div class="header-meta">Last updated {generated_at}</div>
    </div>
    <button type="button" class="theme-toggle" id="themeToggle">Switch to dark</button>
  </header>
  <div class="layout">
    <aside class="sidebar">
      <h2>Search</h2>
      <label class="visually-hidden" for="searchBox">Search title, source, or summary</label>
      <input type="text" id="searchBox" class="side-search" placeholder="Title, source, summary..."
        aria-label="Search title, source, or summary">
      <label class="side-toggle"><input type="checkbox" id="onlyNew"> Only new since last check</label>
      <label class="side-toggle"><input type="checkbox" id="onlyTopPicks"> Top 5 picks per category only</label>
      <label class="side-toggle"><input type="checkbox" id="showOffTopic"> Show off-topic mentions too</label>
      <h2>Filter by date</h2>
      <select id="dateFilter" class="side-select" aria-label="Filter by date">
        <option value="">All time</option>
        <option value="{today_str}">Today</option>
        <option value="{d3_str}">Last 3 days</option>
        <option value="{d7_str}">Last 7 days</option>
      </select>
      {spike_html}
      {stats_html}
      {feed_html}
      <div class="sidebar-footer">
        Sources: Google News, Data Center Dynamics, Northeastern Global News. Gemini re-checks each
        article's actual content to place it in the right category and score its relevance, not just
        whichever search term found it &mdash; see the
        <a href="https://github.com/joshuam0y/sustainable-ai-weekly-monitor" target="_blank" rel="noopener">README</a>
        for details.
      </div>
    </aside>
    <main class="main">
      {HOW_TO_HTML}
      <div class="type-tabs" role="group" aria-label="Category">{type_tabs}</div>
      {topic_pills_html}
      <div id="resultCount" aria-live="polite"></div>
      <div class="article-list">{rows_html}</div>
      {empty_state}
      <footer class="site-footer">Automatically refreshed on a schedule via GitHub Actions. Made by <a href="https://joshuamoy.com/" target="_blank" rel="noopener">Joshua Moy</a>.</footer>
    </main>
  </div>
{SCRIPT}
</body></html>
"""

    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "index.html"), "w") as f:
        f.write(out_html)
    embed_html = render_embed(dated_rows, now, run_at)
    with open(os.path.join(out_dir, "embed.html"), "w") as f:
        f.write(embed_html)

    conn.close()
    print(f"Rendered report with {len(rows)} articles ({new_count} new)")


if __name__ == "__main__":
    render()
