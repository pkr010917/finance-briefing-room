"""공개 검색 모양의 최소 HTML로 수집, 대장, 표시를 검증한다."""
import io
import sys
import unittest
from contextlib import redirect_stdout
from datetime import date, timedelta
from urllib.parse import parse_qs, urlsplit
from pathlib import Path
from unittest.mock import Mock, patch

from bs4 import BeautifulSoup
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import jobs
import linkareer as lk

TODAY = date(2026, 12, 16)
TITLE = "제46기 신한은행 대학생 홍보대사 모집"
URL = lk.BASE + "/activity/123"


def html(source):
    return BeautifulSoup(source, "html.parser")


def listing(title=TITLE, period="2026.12.23 ~ 2027.01.07", org="(주)신한은행", region="대전"):
    return html(f"""<h1>{title}</h1><h2 class="organization-name">{org}</h2>
        <dl><dt class="field-label">접수기간</dt><dd>{period}</dd></dl>
        <dl><dt class="field-label">활동지역</dt><dd>{region}</dd></dl>
        <h2 class="detail-title">상세내용</h2><div class="responsive-element">4 학년 2 학기 제외</div>""")


def reader(url):
    if url.endswith("robots.txt"):
        return html("User-agent: *\nAllow: /")
    if "/search?" in url:
        return html(f"""진행중공고 0 진행중공고 3건
          <a href="/activity/123">{TITLE}</a><a href="/activity/98">학점은행제 신입</a>
          <a href="/activity/99">은행 경력직 채용</a><a href="/activity/../bad">{TITLE}</a>""")
    if url == URL:
        return listing()
    raise AssertionError(url)


class LinkareerTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))

    def test_duplicate_search_links_once_and_opening_day(self):
        read = Mock(side_effect=reader)
        found, failed = lk.collect(TODAY, read, pause=Mock())
        self.assertFalse(failed)
        self.assertEqual(len(found), 1)
        self.assertEqual(sum(c.args[0] == URL for c in read.call_args_list), 1)
        saved, added, warnings = jobs.merge([], found, TODAY)
        self.assertFalse(warnings)
        section = jobs.render_section(saved, added, TODAY)
        self.assertIn("접수 예정", section)
        self.assertIn("[취준활동 · 충청권]", section)
        self.assertIn("4학년 2학기 제외", section)
        self.assertNotIn("접수 중인 공고", section)
        opening = date(2026, 12, 23)
        saved, added, _ = jobs.merge(saved, found, opening)
        self.assertFalse(added)
        self.assertIn(URL, jobs.render_section(saved, added, opening))
        self.assertNotIn("접수 예정", jobs.render_section(saved, added, opening))
        self.assertFalse(jobs.prune(saved, date(2027, 1, 8))[0])

    def test_empty_and_broken_results_differ(self):
        self.assertEqual(lk.candidates(html("진행중공고 신용보증기금 에 대한 검색 결과가 없습니다.")), {})
        for text in ("진행중공고 0", "서버 오류", "진행중공고 7건"):
            with self.assertRaises(ValueError):
                lk.candidates(html(text))

    def test_malformed_expired_ambiguous_or_unrelated(self):
        for period in ["2026.02.30 ~ 2027.01.01", "2027.01.01 ~ 2026.12.17", "2026.12.01 ~ 2028.03.01", "미정"]:
            with self.assertRaises(ValueError):
                lk.parse_notice(listing(period=period), URL, lk.compact(TITLE), TODAY)
        for page in [listing(period="2026.01.01 ~ 2026.01.02"), listing(period="채용 시 마감"),
                     listing(org="일반 출판사")]:
            self.assertIsNone(lk.parse_notice(page, URL, lk.compact(TITLE), TODAY))
        with self.assertRaises(ValueError):
            lk.parse_notice(listing(), URL, "다른공고", TODAY)

    def test_category_and_location(self):
        for title in ("KB국민은행 청년 디지털 서포터즈", "DB증권 채용연계형 인턴", "충남신용보증재단 신입"):
            self.assertTrue(lk.relevant(lk.compact(title)))
        self.assertEqual(lk.group_for("기업은행"), "금융공기업")
        self.assertEqual(lk.group_for("IBK투자증권"), "증권")
        self.assertFalse(lk.relevant("학점은행제신입"))
        self.assertFalse(lk.relevant("패션서포터즈"))
        self.assertIn("확인", lk.eligibility("졸업유예자 제외", False))
        self.assertFalse(jobs.is_local("전국"))
        self.assertTrue(jobs.is_local("청주시"))

    def test_partner_program_without_accepting_generic_training_ads(self):
        title = "[KB국민은행] IT's Your Life 8기 모집"
        item = lk.parse_notice(listing(title=title, org="(주)멀티캠퍼스"), URL, lk.compact(title), TODAY)
        self.assertEqual(item["group"], "은행")
        self.assertTrue(item["activity"])
        generic = "은행 취업 공모전"
        self.assertIsNone(lk.parse_notice(listing(title=generic, org="(주)멀티캠퍼스"),
                                          URL, lk.compact(generic), TODAY))

    def test_all_rotating_queries_are_seen_on_weekdays(self):
        seen = set()
        def read(url):
            if "/search?" in url:
                seen.add(parse_qs(urlsplit(url).query)["q"][0])
                return html("진행중공고 은행 에 대한 검색 결과가 없습니다.")
            return reader(url)
        for i in range(10):
            day = TODAY + timedelta(days=i)
            if day.weekday() < 5:
                lk.collect(day, read, pause=Mock())
        self.assertEqual(seen, set(lk.QUERIES + lk.EXTRA))

    def test_region_priority_keeps_nonlocal_and_old_ledger(self):
        old = dict(company="서울증권", title="신입 공채", group="증권", deadline="2026-12-22",
                   url="https://example.org/1", note="", found="2026-12-15")
        item = lk.parse_notice(listing(period="2026.12.10 ~ 2026.12.22"), URL, lk.compact(TITLE), TODAY)
        other = dict(item, company="전국은행", title="인턴 모집", local=False, url=URL+"9")
        active, added, _ = jobs.merge([old], [other, item], TODAY)
        section = jobs.render_section(active, added, TODAY)
        self.assertLess(section.index("충청권"), section.index("전국은행"))
        self.assertIn("서울증권", section)
        self.assertEqual(len(added), 2)

    def test_prefer_official_even_when_linkareer_seen_first(self):
        alt = dict(company="농협은행 주식회사", title="NH농협은행 대학생 봉사단 N돌핀 15기 모집",
                   group="은행", source="링커리어", url=URL, deadline="2027-01-03", activity=True)
        official = dict(alt, company="NH농협은행", title="[NH농협은행] 대학생홍보대사 N돌핀 15기 모집",
                        source="농협은행", url="https://with.nonghyup.com/", deadline="2027-01-04")
        for order in ([alt, official], [official, alt]):
            active, added, _ = jobs.merge([], order, TODAY)
            self.assertEqual(len(active), 1)
            self.assertEqual(len(added), 1)
            self.assertEqual(active[0]["url"], official["url"])
            self.assertEqual(active[0]["deadline"], "2027-01-04")
            self.assertFalse(jobs.merge(active, order, TODAY)[1])

    def test_rate_limit_or_robots_stops_requests(self):
        for denied in (False, True):
            response = requests.Response()
            response.status_code = 429
            rule = "Disallow: /search" if denied else "Allow: /"
            read = Mock(side_effect=[html("User-agent: *\n" + rule), requests.HTTPError(response=response)])
            found, failed = lk.collect(TODAY, read, pause=Mock())
            self.assertFalse(found)
            self.assertIn("링커리어 조회 중단", failed)
            self.assertEqual(read.call_count, 1 if denied else 2)

    def test_request_budget_and_existing_priority(self):
        def read(url):
            if "/search?" in url:
                return html(f'진행중공고 2건<a href="/activity/1">{TITLE}</a><a href="/activity/123">{TITLE}</a>')
            return reader(url)
        with patch.object(lk, "MAX_DETAILS", 1):
            found, failed = lk.collect(TODAY, read, {lk.BASE + "/activity/1"}, pause=Mock())
        self.assertEqual(found[0]["url"], URL)
        self.assertIn("링커리어 상세 조회 한도", failed)


if __name__ == "__main__":
    unittest.main()
