"""실제 외부 요청 없이 공개 게시판의 표 구조와 오류 처리를 검증한다."""
import io
import sys
import unittest
from unittest.mock import Mock, patch
from contextlib import redirect_stdout
from datetime import date
from pathlib import Path

import requests
from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import job_sources as sources
import jobs

TODAY = date(2026, 12, 16)


def html(value):
    return BeautifulSoup(value, "html.parser")


def board(url):
    if url == sources.WOORI:
        return html('<title>우리은행 신입행원 채용</title><p class="info-period">2026.08.27(목) - 09.08(화) 14:00까지</p>')
    if url.startswith(sources.NH):
        if "인턴" in url:
            return html("진행중인 채용공고가 없습니다.")
        return html("""<tr><td>정규직</td><td><a onclick="javascript:fn_jbnfDtl('123')">신입 공채</a></td>
                    <td>NH농협은행</td><td>지역</td><td>본점</td><td>2026-12-10 ~ 2026-12-16</td></tr>""")
    if url.startswith(sources.ALIO):
        return html("""<tr><td></td><td>1</td><td><a href="/recruitview.do?idx=778"/>공개채용</td>
                    <td>한국산업은행</td><td>서울</td><td>청년인턴</td><td>2026.12.10</td>
                    <td>26.12.24 D-7</td><td>진행중</td></tr>""")
    if "list.do" in url:
        return html("""<tr><td>1</td><td>한빛증권</td>
                    <td><a href="./view.do?seq=42&x=y">신입/경력</a></td></tr>""")
    if url == sources.KOFIA + "view.do?seq=42":
        return html("""<tr><th>제목</th><td>신입/경력</td><th>회원사명</th><td>한빛증권</td>
                    <th>접수기간</th><td>20261215~20270110</td></tr>""")
    raise AssertionError(url)


class JobSourcesTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(sources.linkareer, "collect", return_value=([], [])))
        self.log = io.StringIO()
        self.enterContext(redirect_stdout(self.log))

    def test_exact_source_dates_dedup_and_expired_campaign(self):
        found, failed = sources.collect(TODAY, board)
        self.assertEqual(failed, [])
        self.assertEqual([item["company"] for item in found], ["NH농협은행", "한국산업은행", "한빛증권"])
        self.assertEqual([item["deadline"] for item in found], ["2026-12-16", "2026-12-24", "2027-01-10"])
        active, added, warnings = jobs.merge([], found, TODAY)
        self.assertFalse(warnings)
        section = jobs.render_section(active, added, TODAY)
        for item in found:
            self.assertIn(item["url"], section)
        self.assertIn("D-DAY", section)
        self.assertIn("D-8", section)
        self.assertFalse(jobs.merge(active, found, TODAY)[1])

    def test_partial_failure_and_mismatched_detail(self):
        def read(url):
            if url.startswith(sources.ALIO):
                raise requests.Timeout("private-message")
            if "view.do?" in url:
                return html(str(board(url)).replace("한빛증권", "다른회사"))
            return board(url)
        found, failed = sources.collect(TODAY, read)
        self.assertEqual([item["company"] for item in found], ["NH농협은행"])
        self.assertEqual(set(failed), {"잡알리오", "금융투자협회 상세"})
        self.assertNotIn("private-message", self.log.getvalue())

    def test_unavailable_is_not_no_vacancies_and_keeps_existing_jobs(self):
        found, failed = sources.collect(TODAY, lambda url: html("접속 오류"))
        self.assertFalse(found)
        self.assertEqual(len(failed), 8)
        active, _, _ = jobs.merge([], sources.collect(TODAY, board)[0], TODAY)
        section = jobs.render_section(active, set(), TODAY, failed_sources=failed)
        self.assertIn("확인하지 못한 항목", section)
        self.assertIn("D-8", section)
        self.assertNotIn("조회한 게시판에서", section)
        self.assertIn("조회한 게시판에서", jobs.render_section([], set(), TODAY))

    def test_upcoming_separate_and_implausible_deadline(self):
        def read(url):
            return html(str(board(url)).replace("2026-12-10 ~ 2026-12-16", "2026-12-17 ~ 2026-12-25")
                        .replace("20270110", "20280110"))
        found, failed = sources.collect(TODAY, read)
        self.assertEqual([item["company"] for item in found], ["NH농협은행", "한국산업은행"])
        active, added, _ = jobs.merge([], found, TODAY)
        preview = jobs.render_section(active, added, TODAY)
        self.assertIn("12/17 시작", preview)
        self.assertNotIn("NH농협은행", preview.split("접수 예정")[0])
        self.assertIn("금융투자협회 상세", failed)

    @patch.object(sources.requests, "get")
    def test_list_timeout_retries_once_then_continues(self, get):
        url = sources.KOFIA + "list.do"
        get.side_effect = [requests.ConnectTimeout(), Mock(content=str(board(url)).encode())]
        self.assertEqual(len(list(sources._kofia(sources._read, 1))), 1)
        self.assertEqual(get.call_count, 2)
        self.assertGreater(get.call_args_list[1].kwargs["timeout"][0],
                           get.call_args_list[0].kwargs["timeout"][0])
        get.reset_mock()
        get.side_effect = requests.ConnectTimeout()
        with self.assertRaises(requests.ConnectTimeout):
            sources._read(url)
        self.assertEqual(get.call_count, 2)
        get.reset_mock()
        with self.assertRaises(requests.ConnectTimeout):
            sources._read(sources.KOFIA + "view.do?seq=42")
        self.assertEqual(get.call_count, 1)


if __name__ == "__main__":
    unittest.main()
