"""링커리어 공개 검색에서 후보를 찾고 개별 모집 페이지의 기간을 확인한다."""
from __future__ import annotations

import re
import time
from datetime import datetime
from urllib.parse import urlencode
from urllib.robotparser import RobotFileParser

import requests

from jobs import MAX_FUTURE_DAYS, is_local

BASE = "https://linkareer.com"
USER_AGENT = "finance-briefing-room/1.0 (public job notices)"
QUERIES = ("청년 디지털 서포터즈", "은행", "은행 홍보대사", "은행 인턴", "증권 인턴",
           "증권", "신용보증", "금융공기업", "금융교육")
# 검색 첫 화면이 작아 은행명과 지역 기관을 번갈아 보완한다.
EXTRA = ("KB국민은행", "신한은행", "하나은행", "우리은행", "기업은행", "농협은행",
         "기술보증기금", "한국자산관리공사", "한국주택금융공사", "예금보험공사",
         "대전신용보증재단", "세종신용보증재단", "충남신용보증재단", "충북신용보증재단")
MAX_DETAILS = 10
PUBLIC = re.compile("산업은행|기업은행|수출입은행|한국은행|보증기금|신용보증재단|예금보험공사|"
                    "주택금융공사|자산관리공사|한국투자공사|주택도시보증공사|서민금융진흥원|금융감독원|캠코")
ACTIVITY = re.compile("서포터즈|홍보대사|봉사단|기자단|디지털도우미|디지털안내|금융교육|"
                      "멘토링|공모전|N돌핀|국디서|신대홍|IT['’]?sYourLife|채용설명회|채용박람회", re.I)
ENTRY = re.compile("신입|인턴|채용연계|공채|신규직원|신규채용|신입행원|체험형|영업점지원|리서치.*RA", re.I)


def compact(text):
    return re.sub(r"\s+", "", text)


def group_for(text):
    if re.search("증권|투자선물", text):
        return "증권"
    if PUBLIC.search(text):
        return "금융공기업"
    if "은행" in text or re.search("국디서|신대홍|N돌핀", text, re.I):
        return "은행"
    if re.search("금융|자산운용|핀테크", text):
        return "기타"
    return None


def relevant(title):
    if "학점은행" in title or "경력" in title and not re.search("신입|인턴|경력무관", title):
        return False
    return bool(group_for(title) and (ACTIVITY.search(title) or ENTRY.search(title)))


def candidates(page):
    # 상단 탭의 숫자는 서버가 항상 0으로 보낸다. 실제 결과 영역의 문구로 판단한다.
    body = " ".join(page.stripped_strings)
    if re.search(r"진행중공고\s+.{0,80}에 대한 검색 결과가 없습니다", body):
        return {}
    if not re.search(r"진행중공고\s*[\d,]+건", body):
        raise ValueError("검색 결과 영역 누락")
    links = {}
    for a in page.select('a[href^="/activity/"]'):
        if re.fullmatch(r"/activity/[0-9]+", a["href"]):
            title = compact(a.get_text())
            if title:
                links[BASE + a["href"]] = title
    if not links:
        raise ValueError("검색 목록 변경")
    return {url: title for url, title in links.items() if relevant(title)}


def eligibility(text, activity):
    # 자격 요건의 존재만 표시한다. 졸업유예가 재학으로 인정되는지는 주최 측이 정한다.
    text = compact(text)
    if re.search("졸업유예|학사학위취득유예|수료생", text):
        return "졸업유예·수료 관련 조건 확인"
    if "4학년2학기제외" in text:
        return "4학년 2학기 제외 · 학적 요건 확인"
    if re.search(r"2[~∼～·,\-]3학년", text):
        return "2~3학년 조건 확인"
    if re.search(r"[1-6]학년|졸업학기|재학생|휴학생", text):
        return "학년·재학 요건 확인"
    if re.search("학력무관|학력제한없음|학력및전공에따른응시자격제한없음", text):
        return "학력 제한 없음"
    if activity or re.search("졸업|학위|대학생|초대졸|학사", text):
        return "졸업·학적 요건 확인"
    return "지원 요건 확인"


def parse_notice(page, url, expected, today):
    heading = page.select_one("h1")
    org = page.select_one("h2.organization-name")
    if not heading or not org:
        raise ValueError("상세 공고 제목·기관 누락")
    title, company = (" ".join(tag.stripped_strings) for tag in (heading, org))
    if not company or compact(title) != expected:
        raise ValueError("검색과 상세 공고 불일치")
    fields = {}
    for label in page.select("dt.field-label"):
        value = label.find_next_sibling("dd")
        if value:
            fields[label.get_text(strip=True)] = " ".join(value.stripped_strings)
    period = fields.get("접수기간", "")
    if re.fullmatch(r"(?:.*~\s*)?(?:채용\s*시\s*마감|상시\s*(?:채용|모집))", period):
        return None
    match = re.fullmatch(r"(\d{4}\.\d{2}\.\d{2})\s*~\s*(\d{4}\.\d{2}\.\d{2})", period)
    if not match:
        raise ValueError("접수기간 미확인")
    start, end = (datetime.strptime(d, "%Y.%m.%d").date() for d in match.groups())
    if start > end or (end - today).days > MAX_FUTURE_DAYS:
        raise ValueError("접수기간 이상")
    if end < today:
        return None
    group = group_for(compact(company))
    # KB 교육 과정은 운영사인 멀티캠퍼스 명의로도 등록된다. 일반 학원 광고는 제외한다.
    if "멀티캠퍼스" in company and re.match(r"\[KB국민은행\]IT['’]?sYourLife", expected, re.I):
        group = "은행"
    if not group or not relevant(expected):
        return None
    activity = bool(ACTIVITY.search(expected)) and not re.search("신입|인턴", expected)
    detail = page.select_one("h2.detail-title + .responsive-element")
    context = " ".join(fields.get(k, "") for k in ("참여대상", "학력"))
    if detail:
        context += " " + detail.get_text(" ", strip=True)
    region = fields.get("근무지역") or fields.get("활동지역", "")
    return dict(company=company, title=title, group=group, start=start.isoformat(),
                deadline=end.isoformat(), url=url, source="링커리어", activity=activity,
                local=is_local(region or title), note=eligibility(context, activity))


def collect(today, read, known_urls=(), pause=time.sleep):
    """공개 페이지만 천천히 읽는다. 접근 제한 또는 연속 연결 실패 시 이 출처를 중단한다."""
    results, failed, links = [], set(), {}
    rules = RobotFileParser()
    try:
        policy = read(BASE + "/robots.txt").get_text()
        if not re.search(r"(?im)^\s*user-agent\s*:", policy):
            raise ValueError("접근 지침 형식 확인 불가")
        rules.parse(policy.splitlines())
    except (requests.RequestException, ValueError) as exc:
        print(f"채용 출처 링커리어 접근 지침 확인 실패 ({type(exc).__name__})")
        return [], ["링커리어"]
    delay = max(1, rules.crawl_delay(USER_AGENT) or 0)
    errors = 0

    def get(url, name):
        nonlocal errors
        if not rules.can_fetch(USER_AGENT, url) or delay > 10:
            raise PermissionError
        pause(delay)
        try:
            page = read(url)
        except (requests.RequestException, ValueError) as exc:
            failed.add(name)
            errors += 1
            if getattr(getattr(exc, "response", None), "status_code", None) in {401, 403, 429} or errors >= 2:
                raise PermissionError from None
            return None
        errors = 0
        return page

    try:
        # 평일만 실행하므로 달력 날짜를 그대로 쓰면 주말에 배정된 기관이 계속 누락된다.
        workdays = (today.toordinal() - 1) // 7 * 5 + min(today.weekday(), 5)
        offset = workdays * 2 % len(EXTRA)
        for query in QUERIES + EXTRA[offset:offset + 2]:
            page = get(BASE + "/search?" + urlencode({"page": 1, "q": query}), "링커리어 검색")
            if page is None:
                continue
            try:
                links.update(candidates(page))
            except ValueError:
                failed.add("링커리어 검색")

        def priority(url):
            title = links[url]
            return (url in known_urls, "디지털서포터즈" not in title, not is_local(title),
                    not ACTIVITY.search(title))

        if len(links) > MAX_DETAILS:
            failed.add("링커리어 상세 조회 한도")
        for url in sorted(links, key=priority)[:MAX_DETAILS]:
            page = get(url, "링커리어 상세")
            if page is None:
                continue
            try:
                notice = parse_notice(page, url, links[url], today)
            except ValueError:
                failed.add("링커리어 상세")
            else:
                if notice:
                    results.append(notice)
    except PermissionError:
        failed.add("링커리어 조회 중단")
    print(f"채용 출처 링커리어 후보 {len(links)}건, 기간 확인 {len(results)}건, 미확인 항목 {len(failed)}개")
    return results, sorted(failed)
