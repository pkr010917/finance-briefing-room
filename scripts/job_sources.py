"""공개 채용 게시판에서 접수 중인 공고와 근거 URL을 함께 읽는다."""
from __future__ import annotations

import re
from datetime import date, datetime

import requests
from bs4 import BeautifulSoup

import linkareer
from jobs import MAX_FUTURE_DAYS, is_local

WOORI = "https://jrs.jobkorea.co.kr/wooribank"
NH = "https://with.nonghyup.com/jbnf/"
ALIO = "https://job.alio.go.kr"
KOFIA = "https://www.kofia.or.kr/brd/m_96/"
ENTRY = re.compile(r"신입|인턴|채용연계|공채|신규직원")
FINANCE = re.compile(r"은행|금융|보험|보증|자산관리공사|한국투자공사|주택도시기금|한국예탁결제원")
SOURCE_ERRORS = (requests.RequestException, ValueError)


def _read(url):
    headers = {"User-Agent": linkareer.USER_AGENT}
    try:
        response = requests.get(url, timeout=(5, 12), headers=headers)
    except requests.Timeout:
        # GitHub에서 목록 연결이 지연된 적이 있다. 상세 8건까지 반복하면 발송이 늦어진다.
        if not url.startswith(KOFIA + "list.do"):
            raise
        print("채용 출처 금융투자협회 목록 응답 지연, 한 번 재시도")
        response = requests.get(url, timeout=(12, 15), headers=headers)
    response.raise_for_status()
    if url.endswith("/robots.txt"):
        if "text/plain" not in response.headers.get("Content-Type", ""):
            raise ValueError("접근 지침 확인 불가")
    return BeautifulSoup(response.content.decode("utf-8"), "html.parser")


def _text(tag):
    if tag is None:
        raise ValueError("필수 항목 누락")
    return " ".join(tag.stripped_strings).strip()


def _date(value, fmt):
    return datetime.strptime(value, fmt).date()


def _woori(read):
    page = read(WOORI)
    title = _text(page.title)
    period = _text(page.select_one(".info-period"))
    m = re.fullmatch(
        r"(\d{4}\.\d{2}\.\d{2})\([월화수목금토일]\)\s*[-~]\s*"
        r"((?:\d{4}\.)?\d{2}\.\d{2})\([월화수목금토일]\)(?:\s*\d{1,2}:\d{2})?\s*까지", period
    )
    if not m or "우리은행" not in title or not ENTRY.search(title):
        raise ValueError("우리은행 모집요강 형식 변경")
    start, end = m.groups()
    if len(end) == 5:
        end = start[:5] + end  # 연말에 연도가 모호하면 아래 기간 검사에서 제외
    yield "우리은행", title, "은행", _date(start, "%Y.%m.%d"), _date(end, "%Y.%m.%d"), WOORI


def _nh(read, keyword):
    page = read(NH + "jbnfLst.do?srcAuthDsc=1&srcJbnfTinm=" + keyword)
    links = page.select('a[onclick*="fn_jbnfDtl"]')
    if not links and "진행중인 채용공고가 없습니다" not in page.get_text():
        raise ValueError("농협은행 목록 인식 실패")
    for link in links:
        row = link.find_parent("tr")
        cells = row.find_all("td") if row else []
        match = re.search(r"fn_jbnfDtl\('(\d+)'\)", link["onclick"])
        if len(cells) != 6 or not match:
            raise ValueError("농협은행 공고 형식 변경")
        company, title = _text(cells[2]), _text(link)
        if "농협은행" not in company or keyword not in title:
            continue
        if "파트타임" in _text(cells[0]) and not linkareer.ACTIVITY.search(linkareer.compact(title)):
            continue
        start, end = _text(cells[5]).split("~")
        url = NH + "jbnfDtl.do?jbnfSqno=" + match[1]
        yield company, title, "은행", date.fromisoformat(start.strip()), date.fromisoformat(end.strip()), url, _text(cells[3])


def _alio(read):
    page = read(ALIO + "/recruit.do?detail_code=R600003&ing=2&pageSet=50")
    links = page.select('a[href^="/recruitview.do?idx="]')
    if not links:
        raise ValueError("잡알리오 목록 확인 불가")
    for link in links:
        row = link.find_parent("tr")
        cells = row.find_all("td") if row else []
        if len(cells) != 9 or not re.fullmatch(r"/recruitview\.do\?idx=\d+", link["href"]):
            raise ValueError("잡알리오 목록 형식 변경")
        title, company, region, kind, posted, deadline, status = map(_text, cells[2:])
        if status != "진행중" or not FINANCE.search(company) or not ENTRY.search(title + " " + kind):
            continue
        # 날짜 옆 사이트 자체 D-day는 사용하지 않는다.
        end = re.fullmatch(r"(\d{2}\.\d{2}\.\d{2})(?:\s*D[+\-]\d+|\s*D-DAY)?", deadline)
        if not end:
            raise ValueError("잡알리오 마감일 형식 변경")
        yield (company, title, "금융공기업", _date(posted, "%Y.%m.%d"),
               _date("20" + end[1], "%Y.%m.%d"), ALIO + link["href"], region)


def _kofia(read, page_number):
    page = read(KOFIA + ("list.do" if page_number == 1 else f"list.do?page={page_number}"))
    links = page.select('a[href*="view.do?seq="]')
    if not links:
        raise ValueError("금융투자협회 목록 인식 실패")
    for link in links:
        row = link.find_parent("tr")
        cells = row.find_all("td") if row else []
        match = re.search(r"view\.do\?seq=(\d+)(?:&|$)", link["href"])
        if len(cells) < 3 or not match:
            raise ValueError("금융투자협회 목록 형식 변경")
        company, title = _text(cells[1]), _text(cells[2])
        if ENTRY.search(title) and ("경력" not in title or re.search("신입|인턴", title)):
            yield company, title, KOFIA + "view.do?seq=" + match[1]


def _detail(read, company, title, url):
    page = read(url)
    fields = {_text(th): _text(th.find_next_sibling("td")) for th in page.select("th")
              if _text(th) in {"제목", "회원사명", "접수기간"}}
    if fields.get("제목") != title or fields.get("회원사명") != company or "접수기간" not in fields:
        raise ValueError("목록과 상세 공고 불일치")
    period = re.fullmatch(r"(\d{8})\s*~\s*(\d{8})", fields["접수기간"])
    if not period:
        raise ValueError("접수 기간 미확인")
    group = "증권" if re.search("증권|선물", company) else "은행" if "은행" in company else "기타"
    yield company, title, group, _date(period[1], "%Y%m%d"), _date(period[2], "%Y%m%d"), url


def collect(today: date, read=_read, *, known_urls=()):
    """게시판별 실패를 격리하고, 상세 조회 한도나 일부 장애도 사용자에게 알린다."""
    found, failed, details = [], set(), {}
    sources = [
        ("우리은행", _woori, ()), ("농협은행 신입", _nh, ("신입",)),
        ("농협은행 인턴", _nh, ("인턴",)), ("농협은행 활동", _nh, ("홍보대사",)),
        ("농협은행 서포터즈", _nh, ("서포터즈",)), ("잡알리오", _alio, ()),
        ("금융투자협회 1쪽", _kofia, (1,)), ("금융투자협회 2쪽", _kofia, (2,)),
    ]

    def check(name, fetch, args):
        count = 0
        try:
            for item in fetch(read, *args):
                if fetch is _kofia:
                    details[item[-1]] = item
                    continue
                company, title, group, start, end, url, *region = item
                if not company or not title or start > end or (end - today).days > MAX_FUTURE_DAYS:
                    raise ValueError("공고 정보 이상")
                if today <= end:
                    activity = bool(linkareer.ACTIVITY.search(linkareer.compact(title)))
                    source = {_woori: "우리은행", _nh: "농협은행", _alio: "잡알리오", _detail: "금융투자협회"}[fetch]
                    found.append(dict(company=company, title=title, group=group,
                                      start=None if fetch is _alio else start.isoformat(),
                                      posted=start.isoformat() if fetch is _alio else None,
                                      deadline=end.isoformat(), url=url, source=source, activity=activity,
                                      local=is_local(" ".join(region) or title),
                                      note="학년·재학 요건 확인" if activity else ""))
                    count += 1
        except SOURCE_ERRORS as exc:
            failed.add(name)
            print(f"채용 출처 {name} 확인 실패 ({type(exc).__name__})")
        else:
            if fetch is not _detail:
                print(f"채용 출처 {name} 조회 완료" + ("" if fetch is _kofia else f" 마감 전 {count}건"))

    for source in sources:
        check(*source)
    if len(details) > 8:
        failed.add("금융투자협회 상세 조회 한도")
    for args in list(details.values())[:8]:
        check("금융투자협회 상세", _detail, args)
    secondary, missing = linkareer.collect(today, read, known_urls)
    found.extend(secondary)
    failed.update(missing)
    print(f"채용 수집 금융투자협회 상세 조회 시도 {min(len(details), 8)}건, "
          f"중복 제거 전 {len(found)}건, 미확인 항목 {len(failed)}개")
    return found, sorted(failed)
