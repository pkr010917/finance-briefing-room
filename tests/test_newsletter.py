"""실제 API 호출, 발송, 파일 쓰기 없이 SDK 응답과 발송 경계를 검증한다."""
import io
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
        text = '본문<jobs>[{"company":"은행"}]</jobs>'
        for has_sources in (False, True):
            self.generate.return_value = response(text=text, sources=has_sources)
            result = bot.generate_briefing(self.client, self.args, dry_run=False)
            self.assertEqual(result, ("본문", [], [], []))
            self.assertNotIn("<jobs>", self.generate.call_args.kwargs["contents"])

    def test_only_recoverable_failures_get_one_search_free_retry(self):
        for reason in ("MAX_TOKENS", "TOO_MANY_TOOL_CALLS", "MALFORMED_FUNCTION_CALL", "UNEXPECTED_TOOL_CALL"):
            with self.subTest(reason=reason), patch.object(bot, "MODEL", "gemini-3.8-flash"):
                self.generate.reset_mock()
                self.generate.side_effect = [
                    response(reason, "중단된 본문"),
                    response(text='완성된 본문<jobs>[{"company":"은행"}]</jobs>', sources=True),
                ]
                result = bot.generate_briefing(self.client, self.args, dry_run=False)
                self.assertEqual(result[0], "완성된 본문")
                self.assertEqual(result[3], [])
                first, second = self.generate.call_args_list
                self.assertIsNone(first.kwargs["config"].tools)
                self.assertEqual(first.kwargs["config"].thinking_config.thinking_level, "LOW")
                self.assertIsNone(second.kwargs["config"].tools)
                self.assertNotIn("Google 검색", second.kwargs["contents"])
                self.assertIn("1️⃣ 2건, 2️⃣ 2건", second.kwargs["contents"])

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
        self.enterContext(patch.object(bot.genai, "Client", return_value=self.client))
        article = dict(time="09:00", title="기사", press="신문", summary="요약", url="https://example.org")
        self.enterContext(patch.object(bot.rss_feeds, "fetch_all", return_value=([article] * 10, [])))
        self.enterContext(patch.object(bot.rss_feeds, "fetch_opinions", return_value=([], [])))
        self.collect = self.enterContext(patch.object(bot.job_sources, "collect", return_value=([], ["잡알리오"])))
        self.send = self.enterContext(patch.object(bot, "send_to_telegram"))
        self.write = self.enterContext(patch.object(Path, "write_text"))
        return bot.NEWSLETTER_START + "\n오늘의 요약\n1️⃣\n" + "기사 " * 200 + "\n2️⃣\n4️⃣"

    def test_dry_run_validates_without_telegram_or_files(self):
        body = self.setup_pipeline()
        self.generate.return_value = response(text=body + "\n<topics>기준금리</topics>")
        bot.main(dry_run=True)
        self.assertIn("진단 완료", self.log.getvalue())
        self.generate.return_value = response(text=body)
        with self.assertRaisesRegex(RuntimeError, "topics"):
            bot.main(dry_run=True)
        self.send.assert_not_called()
        self.write.assert_not_called()

    def test_live_retry_delivers_only_the_validated_replacement(self):
        body = self.setup_pipeline(live=True)
        self.generate.side_effect = [
            response("MAX_TOKENS", "미완성 뉴스"), response(text=body + "\n<topics>금리</topics>")
        ]
        bot.main()
        self.send.assert_called_once()
        delivered = self.send.call_args.args[2]
        self.assertNotIn("미완성 뉴스", delivered)
        self.assertIn("확인하지 못한 항목 · 잡알리오", delivered)
        self.collect.assert_called_once()
        self.assertIn(bot.SITE_FOOTER, delivered)
        self.assertTrue(self.write.called)

    def test_send_failure_never_retries_or_saves(self):
        body = self.setup_pipeline(live=True)
        self.generate.return_value = response(text=body + "\n<topics>금리</topics>")
        self.send.side_effect = RuntimeError("전송 오류")
        with self.assertRaisesRegex(RuntimeError, "전송 오류"):
            bot.main()
        self.generate.assert_called_once()
        self.send.assert_called_once()
        self.write.assert_not_called()


if __name__ == "__main__":
    unittest.main()
