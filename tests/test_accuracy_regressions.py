"""Offline checks only: do not read secrets, write reports or deliver a card."""
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ai_news_agent as a
import realtime_model_releases as rt


class AccuracyRegressionTests(unittest.TestCase):
    def setUp(self):
        self.start = datetime(2026, 12, 11, tzinfo=a.REPORT_TZ)
        self.url = "https://openai.com/index/introducing-gpt-6-3-astra"
        self.source = {"platform": "OpenAI", "category": "全球大模型",
                       "url": "https://example.org/rss", "source_type": "official_feed"}

    def item(self, title, desc="Our new flagship model for complex work."):
        return a.NewsItem("OpenAI", "全球大模型", "official_feed", title, self.url,
                          self.start.isoformat(), desc)

    def test_launch_punctuation_and_version(self):
        for hyphen in "-‑‐–":
            with self.subTest(hyphen=hyphen):
                item = self.item(f"Introducing GPT{hyphen}6.3 Astra")
                [row] = a.fallback_analysis([item])
                self.assertEqual(row["importance"], "S")
                self.assertEqual(row["model_or_product"], "GPT-6.3 Astra")
                self.assertEqual(row["version"], "")

    def test_only_unreported_launch_is_reconsidered(self):
        item = self.item("Introducing GPT‑6.3 Astra")
        history = rt.empty_history()
        history["seen"].append({"rule_version": 3, "url": self.url})
        self.assertEqual(rt.new_candidates([item], history), [item])
        history["notifications"].append({"url": self.url})
        self.assertFalse(rt.new_candidates([item], history))

    def test_feed_updated_is_not_release_date(self):
        for published in ("", "<published>2026-07-08T00:00:00Z</published>"):
            feed = ("<feed><entry><title>Introducing GPT-Live</title>"
                    "<updated>2026-12-11T01:00:00Z</updated>" + published +
                    "<link href='https://example.org/live'/></entry></feed>")
            with patch.object(a, "fetch_bytes", return_value=feed.encode()):
                self.assertFalse(a.parse_feed(self.source, self.start, self.start + timedelta(days=1)))

    def test_older_page_explicit_update_is_not_a_relaunch(self):
        html = b"""<title>Introducing GPT-Live</title>
        <meta property="article:published_time" content="2026-07-08T08:00:00Z">
        <p>Update on July 31, 2026: New audio watermarking for supported content.</p>"""
        with patch.object(a, "fetch_bytes", return_value=html):
            title, description, published = a.page_metadata("https://example.org/live")
        self.assertEqual(published.astimezone(a.REPORT_TZ).date().isoformat(), "2026-07-31")
        item = self.item(title, description)
        self.assertFalse(a.is_major_model_release(item))
        self.assertNotIn("正式发布", a.localize_fallback_copy(item)[1])

    def test_preview_not_release(self):
        item = self.item("Previewing GPT-5.6 Sol", "A new flagship model in preview.")
        self.assertFalse(a.is_major_model_release(item))
        self.assertIn("预览", a.localize_fallback_copy(item)[1])

    def test_unknown_webhook_status_is_not_success(self):
        with patch.dict(a.os.environ, {"FEISHU_WEBHOOK": "https://open.feishu.cn/open-apis/bot/v2/hook/test"}), \
             patch.object(a.urllib.request, "urlopen") as mock:
            mock.return_value.__enter__.return_value.read.return_value = b"{}"
            with self.assertRaises(RuntimeError):
                a.send_feishu({})

    def test_related_story_time_is_not_a_publication_date(self):
        page = b'<title>Introducing GPT-5.2</title><div data-article-hero-copy-region="meta"><p>December 11, 2025</p></div><time datetime="2026-12-14">December 14, 2026</time>'
        with patch.object(a, "fetch_bytes", return_value=page):
            date = a.page_metadata("https://openai.com/index/introducing-gpt-5-2/")[2]
        self.assertEqual(date.astimezone(a.REPORT_TZ).date().isoformat(), "2025-12-11")
        with patch.object(a, "fetch_bytes", return_value=page[page.index(b"<time"):]):
            self.assertIsNone(a.page_metadata(self.url)[2])

    def test_midjourney_dated_version_and_link(self):
        page = b'<h2>V9</h2><p>V9 released as the default version on December 9, 2026.</p><a href="https://www.midjourney.com/updates/version-9/">post</a><h2>V8.2</h2><p>V8.2 released on July 24, 2026.</p>'
        source = next(s for s in a.load_sources() if s["platform"] == "Midjourney")
        with patch.object(a, "fetch_bytes", return_value=page):
            [item] = a.collect_source(source, self.start - timedelta(days=3), self.start)
            self.assertFalse(a.collect_source(source, self.start, self.start + timedelta(days=1)))
        self.assertEqual(item.url, "https://www.midjourney.com/updates/version-9")
        [row] = a.analyze([item], self.start.date())
        self.assertIn("Midjourney V9", row["title"])
        self.assertIn("2026-12-09", str(rt.build_feishu_payload([row], self.start)))

    def test_existing_notifications_without_title_key(self):
        history = rt.empty_history()
        history["notifications"].append({"url": self.url + "-other", "original_title": "Introducing GPT-6.3 Astra"})
        self.assertFalse(rt.new_candidates([self.item("Introducing GPT‑6.3 Astra")], history))

    def test_reviewed_notes_never_override_another_date(self):
        [row] = a.analyze([self.item("Introducing GPT‑6.3 Astra")], self.start.date())
        self.assertNotIn("音视频联合理解", row["title"])

    def test_feishu_accepts_explicit_success_only(self):
        with patch.dict(a.os.environ, {"FEISHU_WEBHOOK": "https://open.feishu.cn/open-apis/bot/v2/hook/test"}), \
             patch.object(a.urllib.request, "urlopen") as mock:
            response = mock.return_value.__enter__.return_value
            for result in (b'{"code":0}', b'{"StatusCode":"0"}'):
                response.read.return_value = result
                a.send_feishu({})
            for result in (b'{"code":false}', b'{"code":null}', b'{"code":1}', b'{"code":0.0}'):
                response.read.return_value = result
                with self.assertRaises(RuntimeError):
                    a.send_feishu({})

    def test_pixverse_news_skips_campaigns_and_includes_benchmarks(self):
        page = b"""
        <a href="/en/blog/pixverse-unveils-v7"><p>Dec. 15, 2026</p><h3>PixVerse Unveils V7: Frontier AI Video Model</h3></a>
        <a href="/en/blog/awards"><p>Dec. 15, 2026</p><h3>PixVerse Names Video Winners</h3></a>"""
        source = next(s for s in a.load_sources() if s["kind"] == "pixverse_news")
        day = self.start + timedelta(days=4)
        with patch.object(a, "fetch_bytes", return_value=page):
            [item] = a.collect_source(source, day, day + timedelta(days=1))
            self.assertFalse(a.collect_source(source, self.start, day))
        [row] = a.analyze([item], day.date())
        self.assertEqual(row["model_or_product"], "PixVerse V7")
        for card in (rt.build_feishu_payload([row], day), a.build_feishu_payload(day.date(), [row])):
            self.assertIn("artificialanalysis.ai", str(card))
            self.assertIn("V6 Max", str(card))

    def test_daily_card_excludes_only_confirmed_realtime_alerts(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory, patch.object(a, "ROOT", Path(directory)):
            folder = a.ROOT / "data"
            folder.mkdir()
            (folder / "realtime_model_history.json").write_text(
                '{"notifications":[{"url":"https://example.org/a"}],"seen":[{"url":"https://example.org/b"}]}'
            )
            rows = [{"original_title": key, "url": "https://example.org/" + key} for key in "ab"]
            self.assertEqual(a.unreported_daily_items(rows), rows[1:])
            self.assertEqual(len(rows), 2)

    def test_midjourney_api_and_reviewed_fallback_use_same_identity(self):
        import json
        source = next(s for s in a.load_sources() if s["kind"] == "midjourney_versions")
        day = self.start - timedelta(days=2)
        article = {"html_url": source["url"], "body": (
            '<h2>V9</h2><p>V9 released as the default version on December 9, 2026.</p>'
            '<a href="https://www.midjourney.com/updates/version-9/">Version 9</a>')}
        with patch.object(a, "fetch_bytes", return_value=json.dumps({"article": article}).encode()) as read:
            [live] = a.collect_source(source, day, self.start)
            read.assert_called_once_with(source["article_api"])
        with patch.object(a, "fetch_bytes", side_effect=OSError("unavailable")):
            [cached] = a.collect_source(source, day, self.start)
            with self.assertRaises(OSError):
                a.collect_source(source, self.start, self.start + timedelta(days=1))
        self.assertEqual((live.url, live.published_at), (cached.url, cached.published_at))
        self.assertEqual(a.analyze([cached], day.date())[0]["model_or_product"], "Midjourney V9")
        history = rt.empty_history()
        history["notifications"].append({"url": cached.url})
        self.assertFalse(rt.new_candidates([live], history))
