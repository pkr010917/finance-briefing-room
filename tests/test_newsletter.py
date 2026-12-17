"""실제 API 호출, 발송, 파일 쓰기 없이 SDK 응답과 발송 경계를 검증한다."""
import io
import json
import os
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from google.genai import errors, types

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import newsletter_bot as bot


def response(reason="STOP", text="본문", *, sources=False):
    grounding = types.GroundingMetadata(
        web_search_queries=["private-query"], grounding_chunks=[types.GroundingChunk()]
    ) if sources else None
    return types.GenerateContentResponse(
        candidates=[types.Candidate(
            finish_reason=reason, grounding_metadata=grounding,
            content=types.Content(parts=[types.Part(text=text)]),
        )],
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=101, candidates_token_count=10, thoughts_token_count=42,
            tool_use_prompt_token_count=0, total_token_count=153,
        ),
    )


def draft(**overrides):
    record = dict(question="금융 흐름을 이해하려면 무엇을 볼까?", summary="변화의 배경을 살펴봅니다.",
                  background="정책 발표와 실제 집행의 차이를 확인합니다. " * 6,
                  analysis="은행의 대응은 여건에 따라 달라질 수 있습니다. " * 6,
                  watch="다음 통계를 확인합니다.", reflection="은행은 어떻게 대응할까요?",
                  answer="사건과 해석을 나눠 설명합니다. " * 9,
                  topics=["기준금리"], items=[], columns=[], readingRefs=[1])
    return json.dumps({**record, **overrides}, ensure_ascii=False)


class NewsletterTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.generate = self.client.models.generate_content
        self.args = ([], [], [], [])
        self.log = io.StringIO()
        self.enterContext(redirect_stdout(self.log))

    def test_blocked_response_never_prints_content_or_queries(self):
        self.generate.return_value = response("SAFETY", "private-body", sources=True)
        with self.assertRaisesRegex(RuntimeError, "finish_reason=SAFETY"):
            bot.generate_briefing(self.client, self.args, dry_run=False)
        log = self.log.getvalue()
        self.assertIn("input=101 output=10 thoughts=42 tool_input=0 total=153", log)
        self.assertIn("reported_queries=1 sources=1", log)
        self.assertNotIn("private-", log)
        self.generate.assert_called_once()

    def test_no_candidate_or_usage(self):
        self.generate.return_value = types.GenerateContentResponse(
            prompt_feedback=types.GenerateContentResponsePromptFeedback(block_reason="SAFETY")
        )
        with self.assertRaisesRegex(RuntimeError, "NO_CANDIDATE.*SAFETY"):
            bot.generate_briefing(self.client, self.args, dry_run=False)
        self.assertIn("total=-", self.log.getvalue())
        self.generate.assert_called_once()

    def test_api_error_does_not_include_raw_message(self):
        self.generate.side_effect = errors.ClientError(
            429, {"error": {"status": "RESOURCE_EXHAUSTED", "message": "private-error"}}
        )
        with self.assertRaisesRegex(RuntimeError, "429.*RESOURCE_EXHAUSTED") as caught:
            bot.generate_briefing(self.client, self.args, dry_run=False)
        self.assertNotIn("private-error", str(caught.exception) + self.log.getvalue())
        self.generate.assert_called_once()

    def test_model_jobs_are_ignored_even_with_search_metadata(self):
        self.setup_pipeline(live=True)
        for has_sources in (False, True):
            self.generate.return_value = response(text=draft(jobs=[{"company": "허위채용"}]), sources=has_sources)
            bot.main()
            self.assertNotIn("허위채용", self.send.call_args.args[2])
            self.assertNotIn("허위채용", str(self.write.call_args))
            self.assertNotIn("<jobs>", self.generate.call_args.kwargs["contents"])

    def test_only_recoverable_failures_get_one_search_free_retry(self):
        for reason in ("MAX_TOKENS", "TOO_MANY_TOOL_CALLS", "MALFORMED_FUNCTION_CALL", "UNEXPECTED_TOOL_CALL"):
            with self.subTest(reason=reason), patch.object(bot, "MODEL", "gemini-3.8-flash"):
                self.generate.reset_mock()
                self.generate.side_effect = [
                    response(reason, "중단된 본문"),
                    response(text=draft(), sources=True),
                ]
                result = bot.generate_briefing(self.client, self.args, dry_run=False)
                self.assertEqual(result, draft())
                first, second = self.generate.call_args_list
                self.assertIsNone(first.kwargs["config"].tools)
                self.assertEqual(first.kwargs["config"].thinking_config.thinking_level, "LOW")
                self.assertIsNone(second.kwargs["config"].tools)
                self.assertNotIn("Google 검색", second.kwargs["contents"])
                self.assertIn("최대 3개 사건", second.kwargs["contents"])

    def test_dry_run_never_retries_and_live_stops_after_two_failures(self):
        for dry_run, attempts in ((True, 1), (False, 2)):
            self.generate.reset_mock()
            self.generate.return_value = response("MAX_TOKENS")
            with self.assertRaisesRegex(RuntimeError, "MAX_TOKENS"):
                bot.generate_briefing(self.client, self.args, dry_run=dry_run)
            self.assertEqual(self.generate.call_count, attempts)

    def test_empty_or_unclassified_failure_stops(self):
        for item in (response(text=" "), response("OTHER"), response("RECITATION")):
            self.generate.reset_mock()
            self.generate.return_value = item
            with self.assertRaises(RuntimeError):
                bot.generate_briefing(self.client, self.args, dry_run=False)
            self.generate.assert_called_once()

    def test_other_models_keep_default_thinking(self):
        self.generate.return_value = response()
        with patch.object(bot, "MODEL", "another-model"):
            bot.generate_newsletter(self.client, "test")
        self.assertIsNone(self.generate.call_args.kwargs["config"].thinking_config)

    def setup_pipeline(self, live=False):
        env = {"GEMINI_API_KEY": "test"}
        if live:
            env.update(TELEGRAM_BOT_TOKEN="test", TELEGRAM_CHAT_ID="test")
        self.enterContext(patch.dict(os.environ, env, clear=True))
        # 운영 파일이 오늘 이미 발행된 상태여도 테스트는 최초 발행을 재현한다.
        records = bot.storage.load_records(bot.DATA_DIR)
        self.enterContext(patch.object(bot.storage, "load_records", return_value=(
            *records[:3], {"version": 1, "events": []}, {"version": 1, "status": "pending"})))
        self.enterContext(patch.object(bot.jobs_registry, "load", return_value=[]))
        self.enterContext(patch.object(bot.genai, "Client", return_value=self.client))
        article = dict(date="2026-12-16", time="09:00", title="기사", press="신문", summary="요약", url="https://example.org")
        self.enterContext(patch.object(bot.rss_feeds, "fetch_all", return_value=([article] * 10, [])))
        self.enterContext(patch.object(bot.rss_feeds, "fetch_opinions", return_value=([], [])))
        self.collect = self.enterContext(patch.object(bot.job_sources, "collect", return_value=([], ["잡알리오"])))
        self.send = self.enterContext(patch.object(bot, "send_to_telegram"))
        self.write = self.enterContext(patch.object(bot.storage, "publish"))
        return draft()

    def test_dry_run_validates_without_telegram_or_files(self):
        body = self.setup_pipeline()
        self.generate.return_value = response(text=body)
        bot.main(dry_run=True)
        self.assertIn("진단 완료", self.log.getvalue())
        self.generate.return_value = response(text=draft(topics=[]))
        with self.assertRaisesRegex(RuntimeError, "응답 형식"):
            bot.main(dry_run=True)
        self.send.assert_not_called()
        self.write.assert_not_called()

    def test_live_retry_delivers_only_the_validated_replacement(self):
        body = self.setup_pipeline(live=True)
        self.generate.side_effect = [
            response("MAX_TOKENS", "미완성 뉴스"), response(text=body)
        ]
        bot.main()
        self.send.assert_called_once()
        delivered = self.send.call_args.args[2]
        self.assertNotIn("미완성 뉴스", delivered)
        self.assertIn("확인하지 못한 항목 · 잡알리오", delivered)
        self.collect.assert_called_once()
        self.assertIn(bot.SITE_FOOTER, delivered)
        self.assertTrue(self.write.called)
        self.assertLess(len(delivered), 500)
        self.assertNotIn("답변 방향", delivered)
        self.assertEqual(len(self.write.call_args.args[0]), 6)

    def test_send_failure_never_retries_or_saves(self):
        body = self.setup_pipeline(live=True)
        self.generate.return_value = response(text=body)
        self.send.side_effect = RuntimeError("전송 오류")
        with self.assertRaisesRegex(RuntimeError, "전송 오류"):
            bot.main()
        self.generate.assert_called_once()
        self.send.assert_called_once()
        self.write.assert_not_called()


    def test_rss_shortage_still_checks_jobs_and_never_publishes(self):
        self.setup_pipeline(live=True)
        with patch.object(bot.rss_feeds, "fetch_all", return_value=([], ["피드"])):
            with self.assertRaisesRegex(RuntimeError, "RSS 수집 부족"):
                bot.main()
        self.collect.assert_called_once()
        self.generate.assert_not_called()
        self.send.assert_not_called()
        self.write.assert_not_called()

    def test_invalid_body_or_references_never_delivered(self):
        self.setup_pipeline(live=True)
        for text in ("{}", draft(background="한 줄", analysis="한 줄", answer="한 줄"),
                     draft(readingRefs=[11]), draft(summary="검색하겠습니다"), draft(summary="https://fake.test")):
            self.generate.return_value = response(text=text)
            with self.assertRaises(RuntimeError):
                bot.main()
        self.send.assert_not_called()
        self.write.assert_not_called()

    def test_failure_of_job_collector_does_not_abort_news(self):
        self.setup_pipeline(live=True)
        self.collect.side_effect = RuntimeError("private-error")
        self.generate.return_value = response(text=draft())
        bot.main()
        self.send.assert_called_once()
        self.assertIn("채용 수집 전체", self.send.call_args.args[2])
        self.assertNotIn("private-error", self.log.getvalue())

    def test_telegram_http_success_still_requires_ok(self):
        with patch.object(bot.requests, "post") as post:
            post.return_value.json.return_value = {"ok": False}
            with self.assertRaisesRegex(RuntimeError, "전송 확인 불가"):
                bot.send_to_telegram("test", "test", "본문")
            post.assert_called_once()


if __name__ == "__main__":
    unittest.main()
