"""Sample-data checks for the scrape and the embed page.

No network, no Gemini, and it never opens the real monitor.db.
Run from the repo root: python3 tests/test_sample_pipeline.py
"""

import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from db import get_conn  # noqa: E402
from render_report import (  # noqa: E402
    EMBED_MESSAGE_SOURCE,
    PAGES_BASE,
    readable_date,
    render,
)
from scraper import (  # noqa: E402
    INVESTOR_ANGLE_SUMMARY,
    _is_near_duplicate,
    _normalize_title,
    _title_tokens,
    classify_feed,
    clean_stored_titles,
    dedupe_existing,
    precheck_core_topic,
    release_false_prefilters,
    strip_source_suffix,
)


class PrefilterTests(unittest.TestCase):
    def test_stock_roundup_is_hidden(self):
        summary, core, score = precheck_core_topic(
            "12 AI Infrastructure stocks to watch in 2026: from energy to cloud computing"
        )
        self.assertEqual(summary, INVESTOR_ANGLE_SUMMARY)
        self.assertEqual(core, 0)
        self.assertEqual(score, 1)

    def test_investor_sentiment_without_substance_is_hidden(self):
        summary, _core, _score = precheck_core_topic(
            "ERCOT Hits Pause on Texas Data Center Queue. How Worried Should AI Infrastructure Investors Be?"
        )
        self.assertEqual(summary, INVESTOR_ANGLE_SUMMARY)

    def test_shares_as_a_verb_is_not_hidden(self):
        summary, _core, _score = precheck_core_topic(
            "ChatGPT's energy bill: OpenAI shares how much one query uses"
        )
        self.assertIsNone(summary)

    def test_grid_queue_report_is_not_hidden(self):
        summary, _core, _score = precheck_core_topic(
            "Ofgem: UK data center queue totals 75.8GW, with only 1.7GW under construction"
        )
        self.assertIsNone(summary)

    def test_emissions_analysis_is_not_hidden(self):
        summary, _core, _score = precheck_core_topic(
            "Anthropic's data center buildout could emit up to 38 million tons of CO2 a year by 2028, analysis finds"
        )
        self.assertIsNone(summary)

    def test_release_requeues_only_headlines_the_new_rule_allows(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = get_conn(str(Path(tmp) / "t.db"))
            conn.execute(
                "INSERT INTO articles (link, title, source, published, category, summary, first_seen, "
                "ai_summary, is_core_topic, relevance_score) VALUES (?, ?, '', '', 'conversation', '', ?, ?, 0, 1)",
                ("https://example.com/keep", "8 Nuclear Energy Stocks to Watch as AI Power Demand Soars",
                 "2026-12-01T00:00:00+00:00", INVESTOR_ANGLE_SUMMARY),
            )
            conn.execute(
                "INSERT INTO articles (link, title, source, published, category, summary, first_seen, "
                "ai_summary, is_core_topic, relevance_score) VALUES (?, ?, '', '', 'conversation', '', ?, ?, 0, 1)",
                ("https://example.com/free", "ChatGPT's energy bill: OpenAI shares how much one query uses",
                 "2026-12-01T00:00:00+00:00", INVESTOR_ANGLE_SUMMARY),
            )
            conn.commit()
            self.assertEqual(release_false_prefilters(conn), 1)
            kept = conn.execute("SELECT ai_summary FROM articles WHERE link = ?", ("https://example.com/keep",)).fetchone()
            freed = conn.execute(
                "SELECT ai_summary, is_core_topic, relevance_score FROM articles WHERE link = ?",
                ("https://example.com/free",),
            ).fetchone()
            self.assertEqual(kept["ai_summary"], INVESTOR_ANGLE_SUMMARY)
            self.assertIsNone(freed["ai_summary"])
            self.assertIsNone(freed["is_core_topic"])
            self.assertIsNone(freed["relevance_score"])
            conn.close()


class DedupeTests(unittest.TestCase):
    def test_source_suffix_strips_pipe_and_dash(self):
        self.assertEqual(
            strip_source_suffix("Rules for AI infrastructure | Policy Circle", "Policy Circle"),
            "Rules for AI infrastructure",
        )
        self.assertEqual(
            strip_source_suffix("A carbon story – Gulf Times", "Gulf Times"),
            "A carbon story",
        )
        self.assertEqual(
            strip_source_suffix("A real subtitle | John Harris", "The Guardian"),
            "A real subtitle | John Harris",
        )

    def test_near_duplicate_and_cleanup(self):
        self.assertTrue(
            _is_near_duplicate(
                _title_tokens("China's AI boom to quadruple data centre power use by 2030"),
                [_title_tokens("AI boom to quadruple China's data center power demand by 2030")],
            )
        )
        with tempfile.TemporaryDirectory() as tmp:
            conn = get_conn(str(Path(tmp) / "t.db"))
            now = "2026-12-01T00:00:00+00:00"
            rows = [
                ("https://example.com/1", "AI data centres are less thirsty now, tech giants say", "A", now),
                ("https://example.com/2", "AI data centers are less thirsty now, tech giants say", "B", "2026-12-02T00:00:00+00:00"),
                ("https://example.com/3", "Rules for AI infrastructure | Policy Circle", "Policy Circle", now),
            ]
            for link, title, source, seen in rows:
                conn.execute(
                    "INSERT INTO articles (link, title, source, published, category, summary, first_seen) "
                    "VALUES (?, ?, ?, '', 'conversation', '', ?)",
                    (link, title, source, seen),
                )
            conn.commit()
            self.assertEqual(clean_stored_titles(conn), 1)
            cleaned = conn.execute("SELECT title FROM articles WHERE link = ?", ("https://example.com/3",)).fetchone()
            self.assertEqual(cleaned["title"], "Rules for AI infrastructure")
            dedupe_existing(conn)
            links = {row["link"] for row in conn.execute("SELECT link FROM articles")}
            self.assertIn("https://example.com/1", links)
            self.assertNotIn("https://example.com/2", links)
            conn.close()

    def test_prefix_folds_punctuation(self):
        self.assertEqual(
            _normalize_title("AI boom is testing tech firms' climate pledges"),
            _normalize_title("AI boom is testing tech firms’ climate pledges"),
        )


class FeedTests(unittest.TestCase):
    def test_redirect_with_entries_is_success(self):
        parsed = SimpleNamespace(entries=[{"title": "x"}], status=301, bozo=False)
        entries, problem = classify_feed(parsed)
        self.assertIsNone(problem)
        self.assertEqual(len(entries), 1)

    def test_http_error_is_a_problem_and_does_not_raise(self):
        parsed = SimpleNamespace(entries=[], status=404, bozo=False)
        entries, problem = classify_feed(parsed)
        self.assertEqual(entries, [])
        self.assertEqual(problem, "HTTP 404")

    def test_unreadable_feed_is_a_problem(self):
        parsed = SimpleNamespace(entries=[], status=200, bozo=True, bozo_exception=ValueError("bad xml"))
        _entries, problem = classify_feed(parsed)
        self.assertEqual(problem, "unreadable feed (ValueError)")

    def test_thrown_error_is_a_problem(self):
        entries, problem = classify_feed(error=TimeoutError("timed out"))
        self.assertEqual(entries, [])
        self.assertEqual(problem, "TimeoutError")

    def test_empty_valid_feed_is_not_a_failure(self):
        parsed = SimpleNamespace(entries=[], status=200, bozo=False)
        _entries, problem = classify_feed(parsed)
        self.assertIsNone(problem)


class DateTests(unittest.TestCase):
    def test_readable_date_is_not_zero_padded(self):
        dt = datetime(2026, 12, 9, 18, 0, tzinfo=timezone.utc)
        now = datetime(2026, 12, 20, 15, 0, tzinfo=timezone.utc)
        short, iso, full = readable_date(dt, now)
        self.assertEqual(short, "Dec 9, 2026")
        self.assertNotIn("09", short)
        self.assertEqual(iso, "2026-12-09")
        self.assertEqual(full, "December 9, 2026")

    def test_today_and_yesterday(self):
        now = datetime(2026, 12, 10, 18, 0, tzinfo=timezone.utc)
        today = datetime(2026, 12, 10, 15, 0, tzinfo=timezone.utc)
        yesterday = datetime(2026, 12, 9, 15, 0, tzinfo=timezone.utc)
        self.assertEqual(readable_date(today, now)[0], "Today")
        self.assertEqual(readable_date(yesterday, now)[0], "Yesterday")


class RenderTests(unittest.TestCase):
    def _insert(self, conn, link, title, category, published, core, summary, source="Example News"):
        conn.execute(
            "INSERT INTO articles (link, title, source, published, category, summary, first_seen, "
            "ai_summary, is_core_topic, relevance_score, topic_tag) "
            "VALUES (?, ?, ?, ?, ?, '', ?, ?, ?, 8, 'grid_energy')",
            (link, title, source, published, category, published, summary, core),
        )

    def test_sample_report_and_embed(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            db_path = tmp / "sample.db"
            out = tmp / "docs"
            conn = get_conn(str(db_path))
            published = format_datetime(datetime(2026, 12, 9, 15, 0, tzinfo=timezone.utc))
            self._insert(
                conn, "https://example.com/nu",
                "Northeastern researchers cut data center water use",
                "northeastern", published, 1, "A campus team reduced cooling water.",
                "Northeastern Global News",
            )
            self._insert(
                conn, "https://example.com/cloud",
                "Cloud provider publishes Scope 3 emissions for its data centers",
                "scope3_cloud", published, 1, "The report counts purchased electricity.",
            )
            self._insert(
                conn, "https://example.com/off",
                "12 AI Infrastructure stocks to watch in 2026",
                "conversation", published, 0, INVESTOR_ANGLE_SUMMARY,
            )
            self._insert(
                conn, "https://example.com/pipe",
                "Grid strain from AI | Policy Circle",
                "conversation", published, 1, "Operators are delaying new connections.",
                "Policy Circle",
            )
            conn.execute(
                "INSERT INTO runs (run_at, new_articles) VALUES (?, ?)",
                ("2026-12-10T15:00:00+00:00", 4),
            )
            conn.execute(
                "INSERT INTO feed_status (url, source, ok, detail, checked_at) VALUES (?, ?, 0, ?, ?)",
                ("https://example.com/feed", "Latitude Media", "HTTP 404", "2026-12-10T15:00:00+00:00"),
            )
            conn.commit()
            conn.close()

            render(out_dir=str(out), db_path=str(db_path))
            index = (out / "index.html").read_text()
            embed = (out / "embed.html").read_text()

            self.assertIn("Northeastern researchers cut data center water use", index)
            self.assertIn("Grid strain from AI", index)
            self.assertNotIn("Grid strain from AI | Policy Circle", index)
            self.assertIn('aria-label="Search title, source, or summary"', index)
            self.assertIn("Clear filters", index)
            self.assertIn("Latitude Media: HTTP 404", index)
            self.assertIn("<time ", index)
            self.assertNotIn("AIza", index)
            self.assertNotIn("GEMINI_API_KEY=", index)

            self.assertIn("See all news", embed)
            self.assertIn('href="index.html"', embed)
            self.assertIn("Scope 3 AI audits", embed)
            self.assertIn("Northeastern researchers cut data center water use", embed)
            self.assertNotIn("12 AI Infrastructure stocks to watch", embed)
            self.assertIn(EMBED_MESSAGE_SOURCE, embed)
            self.assertIn('kind: "height"', embed)
            self.assertIn('data-category="northeastern"', embed)
            self.assertIn('data-category="scope3_cloud"', embed)
            self.assertIn('data-category="conversation"', embed)
            self.assertNotIn("AIza", embed)

    def test_empty_database_still_renders(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            db_path = tmp / "empty.db"
            out = tmp / "docs"
            conn = get_conn(str(db_path))
            conn.close()
            render(out_dir=str(out), db_path=str(db_path))
            embed = (out / "embed.html").read_text()
            index = (out / "index.html").read_text()
            self.assertIn("No stories yet", embed)
            self.assertIn("See all news", embed)
            self.assertIn("No stories yet", index)

    def test_embed_snippet_matches_the_widget(self):
        embed_md = (ROOT / "EMBED.md").read_text()
        readme = (ROOT / "README.md").read_text()
        src = PAGES_BASE + "embed.html"
        self.assertIn(src, embed_md)
        self.assertIn(src, readme)
        self.assertIn(EMBED_MESSAGE_SOURCE, embed_md)
        self.assertIn("https://joshuam0y.github.io", embed_md)
        workflow = (ROOT / ".github" / "workflows" / "hourly.yml").read_text()
        self.assertIn("docs/embed.html", workflow)


class RealDatabaseSmokeTest(unittest.TestCase):
    def test_current_database_renders_on_a_copy(self):
        source = ROOT / "monitor.db"
        if not source.exists():
            self.skipTest("monitor.db is not in this checkout")
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            db_path = tmp / "monitor.db"
            shutil.copy(source, db_path)
            out = tmp / "docs"
            render(out_dir=str(out), db_path=str(db_path))
            embed = (out / "embed.html").read_text()
            index = (out / "index.html").read_text()
            self.assertIn("See all news", embed)
            self.assertIn("article-row", index)
            self.assertIn("Sustainable AI news", embed)
            # The public widget must not include the off-topic prefilter boilerplate.
            self.assertNotIn("Pre-filtered:", embed)
            self.assertNotIn("GEMINI_API_KEY", embed)
            self.assertNotIn("GEMINI_API_KEY", index)


if __name__ == "__main__":
    unittest.main()
