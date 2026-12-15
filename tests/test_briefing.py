import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ai_news_agent as daily
import briefing
import realtime_model_releases as rt


class BriefingTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 15, 10, tzinfo=daily.REPORT_TZ)
        self.event = {
            "id": "test-model-v1-release", "kind": "release", "level": "A",
            "category": "text", "vendor": "OpenAI", "model": "Model V1",
            "title": "小说续写", "original_title": "Introducing Model V1",
            "date": "2026-12-15", "verified": True,
            "official": "https://openai.com/index/example", "change": "示例",
            "evidence": "暂无可比数据", "vs_baseline": "保留 Gemini 基线",
            "action": "测试伏笔回收", "links": {"公众号原帖": "https://mp.weixin.qq.com/s/example"},
        }
        self.snapshot = {key: {"date": "2026-12-15", "scores": "暂无可比数据",
                               "application": "待评估", "links": {"来源": "https://arena.ai/leaderboard"}}
                         for key in briefing.BASELINES}
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for obj, key, value in [
            (briefing, "INBOX", self.root / "trigger.txt"),
            (rt, "ROOT", self.root), (daily, "ROOT", self.root),
            (rt, "HISTORY_FILE", self.root / "data/realtime_model_history.json"),
            (rt, "REPORTS_DIR", self.root / "reports"),
        ]:
            stub = patch.object(obj, key, value)
            stub.start()
            self.addCleanup(stub.stop)
        self.save([self.event])

    def save(self, events):
        briefing.INBOX.write_text(json.dumps({"schema": 1, "events": events, "comparison": self.snapshot}))

    def pending(self, sent=None, digest=None):
        return briefing.pending_events({"notifications": sent or []}, {"items": digest or []},
                                      self.now, 14, daily.normalize_url, daily.title_key, lambda _: None)

    def test_verified_leads_and_invalid_input(self):
        for domain in ["www.douyin.com", "www.xiaohongshu.com", "mp.weixin.qq.com"]:
            url = f"https://{domain}/example"
            self.save([{**self.event, "links": {"原帖": url}}])
            [row] = self.pending()
            self.assertIn(url, str(rt.build_feishu_payload([row], self.now)))
            self.save([{**self.event, "official": url}])
            self.assertFalse(self.pending())
        for invalid in ({"verified": False}, {"date": "2026-12-16"}, {"date": "2025-12-14"},
                        {"official": "https://openai.com.invalid/post"}, {"level": "B"},
                        {"official": "https://github.com/unconfirmed/release"},
                        {"links": {"恶意": "javascript:example"}}, {"title": "<at id=all>"}):
            self.save([{**self.event, **invalid}, self.event])
            self.assertEqual(len(self.pending()), 1)
            self.save([{**self.event, **invalid}])
            self.assertFalse(self.pending())

    def test_dedup_across_publishers_and_daily(self):
        self.save([self.event, {**self.event, "id": "another-event", "official": "https://openai.com/index/other"}])
        [row] = self.pending()
        self.assertFalse(self.pending([row]))
        self.assertFalse(self.pending(digest=[{"title_key": daily.title_key(row["original_title"])}]))
        self.save([self.event])
        self.assertFalse(self.pending(digest=[{"url": row["url"] + "/?utm_source=test"}]))

    def test_distinct_test_of_existing_model(self):
        [row] = self.pending()
        event = {**self.event, "kind": "evaluation", "id": "model-v1-eval",
                 "links": {"评测原文": "https://www.xiaohongshu.com/explore/example"}}
        self.save([event])
        [test] = self.pending([row])
        self.save([{**event, "id": "evaluation-repost"}])
        self.assertFalse(self.pending([test]))

    def test_legacy_marker_and_bad_json_keep_native_scan_available(self):
        for contents in ["manual scan", "{bad data"]:
            briefing.INBOX.write_text(contents)
            self.assertFalse(self.pending())
            self.assertFalse(briefing.load_comparison(lambda _: None))

    def test_checkpoints_only_after_delivery_and_no_repeat(self):
        with patch.object(rt, "datetime", wraps=datetime) as clock, \
             patch.object(rt, "load_sources", return_value=[{"platform": "example"}]), \
             patch.object(rt, "collect_source", return_value=[]), \
             patch.object(rt, "load_history", return_value={"items": []}), \
             patch.object(rt, "send_feishu") as send:
            clock.now.return_value = self.now
            send.side_effect = RuntimeError("receipt missing")
            with self.assertRaises(RuntimeError):
                rt.main()
            self.assertFalse(rt.HISTORY_FILE.exists())
            send.reset_mock()
            send.side_effect = None
            rt.main()
            rt.main()
            send.assert_called_once()
            [saved] = rt.load_realtime_history()["notifications"]
            self.assertEqual(saved["event_id"], self.event["id"])
            self.assertFalse(daily.unreported_daily_items([saved]))
            archive = (rt.REPORTS_DIR / "2026-12-15.md").read_text()
            self.assertIn("reports/realtime-models/2026-12-15.md", str(send.call_args.args[0]))
            for name in briefing.BASELINES.values():
                self.assertIn(name, archive)
                self.assertNotIn(name, str(daily.build_feishu_payload(self.now.date(), [])))

    def test_card_summarizes_and_archive_keeps_numbers(self):
        self.snapshot["text"].update(scores="Claude +7 / −32", application="长篇继续用 Gemini。")
        self.save([self.event])
        [item] = self.pending()
        day = self.now.date()
        for card, path in [(rt.build_feishu_payload([item], self.now), "reports/realtime-models/"),
                           (daily.build_feishu_payload(day, [item]), "reports/")]:
            message = str(card)
            self.assertIn("长篇继续用 Gemini。", message)
            self.assertIn(path + "2026-12-15.md", message)
            self.assertNotIn("Claude +7", message)
            self.assertNotIn("相对固定基线的分差", message)
        self.assertIn("Claude +7", daily.build_markdown(day, [item]))
