"""저장소의 실제 운영 파일과 외부 서비스를 건드리지 않고 두 형식의 경계를 확인한다."""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import briefing
import jobs
import newsletter_bot as bot
import rss_feeds
import storage
from test_newsletter import draft, response

TODAY = date(2026, 12, 17)
NEWS = dict(date="2026-12-16", time="08:00", title="은행권 시범 사업의 첫 집행 자료 공개",
            press="예시", summary="2026년 12월 15일 집행 자료를 공개했다.",
            url="https://example.org/news?idxno=1")
ITEM = dict(section="은행", level=3, trend="금리 사이클 전환", refs=[1],
            evidence="시범 사업의 첫 집행 자료", fact="시범 사업의 집행 자료가 공개됐습니다.",
            before="기존에는 계획만 알려졌습니다.", meaning="실제 집행 상황을 비교할 수 있습니다.",
            next="집행의 지속 여부", eventDate="2026-12-15", effectiveDate="2026-12-31")


class BriefingTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for file in bot.DATA_DIR.glob("*.json"):
            shutil.copyfile(file, self.folder / file.name)
        self.trends = storage.read(self.folder / "trends.json", dict)
        self.archive = {"version": 1, "events": []}

    def prepare(self, event=ITEM, failures=(), **kw):
        data = draft(items=[event] if event else [], **kw)
        return briefing.prepare(data, [NEWS], [NEWS], self.trends, self.archive, TODAY, failures, [])[0]

    def test_source_binding_dates_and_dedup(self):
        brief = self.prepare(columns=[8, 1, 1])
        event = brief["items"][0]
        self.assertEqual(event["eventDate"], "2026-12-15")
        self.assertIsNone(event["effectiveDate"])
        self.assertEqual(event["recordedOn"], "2026-12-17")
        self.assertEqual(event["sources"][0]["publishedOn"], "2026-12-16")
        self.assertEqual(event["sources"][0]["title"], NEWS["title"])
        self.assertEqual(brief["columns"], event["sources"])
        self.assertEqual(event["status"], "reported")
        self.assertEqual(self.prepare()["items"][0]["status"], "context")
        self.assertEqual(len(self.archive["events"]), 1)
        self.assertIn("lastReport", briefing.context(self.trends, self.archive["events"])[0])

    def test_evidence_and_turning_points_remain_candidates(self):
        for item in (dict(ITEM, level=4), dict(ITEM, evidence="없는 근거")):
            self.archive["events"].clear()
            brief = self.prepare(item)
            self.assertEqual(brief["items"][0]["status"], "candidate")
            self.assertNotIn("lastReport", briefing.context(self.trends, self.archive["events"])[0])
            self.assertIn("배경 읽기", briefing.telegram(brief, []))

    def test_quiet_and_partial_days_are_distinct(self):
        self.assertIn("배경 읽기", briefing.telegram(self.prepare(None), []))
        brief = self.prepare(None, ["예시: Timeout"])
        self.assertEqual(brief["status"], "partial")
        self.assertIn("피드 미확인", briefing.telegram(brief, []))
        self.assertFalse(self.archive["events"])

    def test_ref_outside_pool_cannot_inject_link(self):
        for refs in ([0], [2], [True], [], [1, 1]):
            with self.assertRaises(RuntimeError):
                self.prepare(dict(ITEM, refs=refs))

    def test_recent_rollover_does_not_erase_event(self):
        brief = self.prepare()
        original = self.trends["trends"][0]["desc"]
        for n in range(1, 24):
            item = dict(brief["items"][0], sources=[dict(NEWS, url=f"https://example.org/news?idxno={n}")])
            bot.merge_articles_into_trends(self.trends, dict(brief, items=[item]))
        rows = self.trends["trends"][0]["articles"]
        self.assertEqual(len(rows), 20)
        self.assertNotIn(NEWS["url"], [r["url"] for r in rows])
        self.assertEqual(self.archive["events"][0]["sources"][0]["url"], NEWS["url"])
        self.assertEqual(self.trends["trends"][0]["desc"], original)

    def test_weekend_and_missing_date(self):
        now = datetime(2026, 12, 21, 7, tzinfo=bot.KST)
        self.assertEqual(rss_feeds.lookback_hours(now-timedelta(days=3), now), 84)
        self.assertEqual(rss_feeds.lookback_hours(now-timedelta(days=20), now), 96)
        xml = b"<rss><item><title>News</title><link>https://example.org</link></item></rss>"
        with patch("urllib.request.urlopen", return_value=io.BytesIO(xml)):
            self.assertEqual(rss_feeds.fetch_feed({"url": NEWS["url"], "focused": True}), [])

    def test_unverified_jobs_not_in_telegram(self):
        job = dict(company="기관", title="인턴", url=NEWS["url"], source="잡알리오",
                   posted="2026-12-10", deadline="2026-12-24", start=None)
        rows, added, _ = jobs.merge([], [job], TODAY)
        self.assertFalse(rows[0]["start"])
        self.assertFalse(jobs.highlights(rows, added, TODAY, []))
        rows, added, _ = jobs.merge([], [dict(job, source="농협은행", start="2026-12-17")], TODAY)
        self.assertIn("D-7", jobs.highlights(rows, added, TODAY, [])[0])
        self.assertFalse(jobs.highlights(rows, added, TODAY + timedelta(days=1), []))

    def test_corrupt_files_block_before_network(self):
        with patch.object(bot, "DATA_DIR", self.folder), patch.dict(os.environ, {"GEMINI_API_KEY": "test"}), \
                patch.object(bot.job_sources, "collect") as collect:
            for path in self.folder.glob("*.json"):
                original = path.read_bytes()
                path.write_text("{")
                with self.assertRaises(RuntimeError):
                    bot.main(dry_run=True)
                self.assertEqual(path.read_text(), "{")
                path.write_bytes(original)
            collect.assert_not_called()

    def test_staging_failure_keeps_original(self):
        path = self.folder / "history.json"
        original = path.read_bytes()
        with self.assertRaises(TypeError):
            storage.publish({path: [], self.folder / "bad.json": object()})
        self.assertEqual(path.read_bytes(), original)

    def test_interrupted_replacement_rolls_back(self):
        first = self.folder / "history.json"
        second = self.folder / "trends.json"
        original = first.read_bytes()
        replace = os.replace

        def fail_second(temp, target):
            if target == second:
                raise OSError
            replace(temp, target)

        with patch.object(storage.os, "replace", side_effect=fail_second), self.assertRaises(OSError):
            storage.publish({first: [], second: {}})
        self.assertEqual(first.read_bytes(), original)

    def test_no_duplicate_event_for_different_links_with_same_fact(self):
        self.prepare()
        another = dict(NEWS, url="https://example.org/news?idxno=2")
        result, _ = briefing.prepare(draft(items=[ITEM]), [another], [], self.trends, self.archive,
                                     TODAY, [], [])
        self.assertEqual(result["items"][0]["status"], "context")
        self.assertEqual(len(self.archive["events"]), 1)

    def test_mock_delivery_round_trip_and_same_day_guard(self):
        storage.publish({self.folder / "briefing.json": {"version": 1, "status": "pending"},
                         self.folder / "events.json": {"version": 1, "events": []}})
        run_mock(self.folder)
        history, _, _, archive, brief = storage.load_records(self.folder)
        self.assertTrue(history)
        self.assertEqual(archive["events"][-1], brief["items"][0])
        with patch.object(bot, "DATA_DIR", self.folder), patch.dict(os.environ, ENV), \
                patch.object(bot.job_sources, "collect") as collect:
            with self.assertRaisesRegex(RuntimeError, "이미 저장"):
                bot.main()
            collect.assert_not_called()


ENV = dict(GEMINI_API_KEY="test", TELEGRAM_BOT_TOKEN="test", TELEGRAM_CHAT_ID="test")


def run_mock(folder):
    client = Mock()
    client.models.generate_content.return_value = response(text=draft(items=[ITEM]))
    article_list = [dict(NEWS, url=NEWS["url"] + str(i)) for i in range(10)]
    job = dict(company="예시은행", title="대학생 서포터즈", activity=True, source="예시",
               start="2026-12-10", deadline="2026-12-23", url=NEWS["url"])
    with patch.object(bot, "DATA_DIR", folder), patch.dict(os.environ, ENV, clear=True), \
            patch.object(bot.genai, "Client", return_value=client), \
            patch.object(bot.job_sources, "collect", return_value=([job], [])), \
            patch.object(bot.rss_feeds, "fetch_all", return_value=(article_list, [])), \
            patch.object(bot.rss_feeds, "fetch_opinions", return_value=([], [])), \
            patch.object(bot, "send_to_telegram") as send:
        bot.main()
        send.assert_called_once()
