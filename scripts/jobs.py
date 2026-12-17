"""채용 공고 대장 (data/jobs.json)

뉴스는 하루짜리 사건이지만 채용 공고는 '기간'이다. 그런데 이전에는 공고도 뉴스처럼
매일 백지에서 검색해 백지에 썼기 때문에, 어제 찾은 공고가 오늘도 '새 공고'로 나갔다.
그래서 공고는 대장에 쌓아두고, 직접 조회한 공고 중 새로운 것만 추가한다.

D-day는 반드시 여기서 마감일로부터 계산한다. 모델이 직접 쓰게 하면 검색 결과 조각을 보고
추측한 값이 그대로 발송되는데, 틀려도 아무도 알아채지 못한다.

짧은 발송은 highlights가 만들고 상세 공고는 웹에서 같은 대장을 읽는다.
render_section은 기존 긴 형식을 비교할 때만 사용한다.
"""

# 타입 표기를 실행 시점에 해석하지 않게 한다 (GitHub Actions는 3.12지만
# 맥에 기본 설치된 파이썬은 3.9라, 없으면 로컬에서 오프라인 검증을 못 돌린다)
from __future__ import annotations

import storage
import re
from datetime import date
from pathlib import Path

JOBS_FILE = Path(__file__).parent.parent / "data" / "jobs.json"

# 뉴스레터에 묶어서 보여줄 분류. 순서가 곧 출력 순서다.
# 보험·카드·핀테크는 일단 '기타'에 넣고, 쌓이는 양을 보고 나중에 분리한다.
GROUPS = ["은행", "금융공기업", "증권", "기타"]

MAX_JOBS = 60          # 대장 보관 상한 (마감일이 가까운 것부터 유지)
MAX_FUTURE_DAYS = 180  # 이보다 먼 마감일은 모델이 연도를 잘못 읽은 것으로 본다


# ────────────────────────── 저장소 ──────────────────────────
def is_local(region: str) -> bool:
    """공고에 표시된 지역으로만 분류한다. 미표시·전국 공고도 그대로 보존한다."""
    return bool(re.search(r"대전|세종|충청|충남|충북|청주|천안|아산|충주|공주시|서산|제천|홍성|논산|"
                          r"보령|계룡시|당진|금산군|부여|서천군|청양|예산군|태안|옥천|영동군|"
                          r"증평|진천|괴산|음성군|단양|보은군", region))


def _key(company: str, title: str) -> str:
    """회사 접두어와 표기 차이를 줄이되, 모집 기수와 직무는 구분한다."""
    def norm(value):
        return re.sub(r"[^가-힣a-z0-9]", "", value.lower().replace("(주)", "").replace("주식회사", ""))

    org, name = norm(company), norm(title)
    for bank in ("국민은행", "농협은행", "기업은행"):
        if org.endswith(bank):
            org = bank
    # 농협 채용 사이트는 '홍보대사', 링커리어는 '봉사단'이라는 제목을 쓴다.
    if org == "농협은행":
        cohort = re.search(r"n돌핀(\d+)기", name)
        if cohort:
            return org + cohort[0]
    name = re.sub(r"^(?:kb|nh|ibk)?" + re.escape(org), "", name)
    return org + ":" + name


def _parse_deadline(value) -> date | None:
    try:
        return date.fromisoformat(str(value).strip())
    except (TypeError, ValueError):
        return None


def load(path=None) -> list[dict]:
    data = storage.read(path or JOBS_FILE, dict)
    rows = data.get("jobs")
    if not isinstance(rows, list):
        raise RuntimeError("jobs.json 공고 목록 오류")
    for item in rows:
        if (not isinstance(item, dict) or not storage.strings([item.get("company"), item.get("title")])
                or not storage.valid_day(item.get("deadline"))
                or (item.get("start") is not None and not storage.valid_day(item["start"]))):
            raise RuntimeError("jobs.json 공고 형식 오류")
        # 구형 잡알리오 레코드는 시작일 대신 게시일을 담고 있었다.
        if item.get("source") == "잡알리오" and item.get("start") and not item.get("verifiedOn"):
            item["posted"], item["start"] = item["start"], None
    return rows


# ────────────────────────── 대장 갱신 ──────────────────────────
def prune(jobs: list[dict], today: date) -> tuple[list[dict], list[str]]:
    """마감일이 지난 공고를 걷어낸다. (남은 대장, 걷어낸 공고명)을 돌려준다."""
    kept, closed = [], []
    for job in jobs:
        deadline = _parse_deadline(job.get("deadline"))
        if (deadline is None or deadline < today or not job.get("company") or not job.get("title")):
            closed.append(f"{job.get('company', '')} {job.get('title', '')}".strip())
        else:
            kept.append(job)
    kept.sort(key=lambda j: j["deadline"])
    return kept[:MAX_JOBS], closed


def merge(
    jobs: list[dict], found: list[dict], today: date
) -> tuple[list[dict], set[str], list[str]]:
    """직접 확인한 공고를 대장에 합친다.

    돌려주는 값: (갱신된 대장, 오늘 새로 추가된 공고의 열쇠들, 경고 문구들)

    마감일 검사가 이 함수의 핵심이다. 모델이 날짜를 잘못 뽑으면 틀린 D-day가
    조용히 매일 발송되므로, 형식·과거·너무 먼 미래를 모두 걸러 낸다.
    """
    known = {_key(j["company"], j["title"]): j for j in jobs}
    by_url = {j["url"]: j for j in jobs if j.get("url") and j.get("source") == "링커리어"}
    added: set[str] = set()
    warnings: list[str] = []

    for item in found:
        if not isinstance(item, dict):
            continue
        company = str(item.get("company", "")).strip()
        title = str(item.get("title", "")).strip()
        label = f"{company} {title}".strip() or str(item)[:60]

        if not company or not title:
            warnings.append(f"회사명 또는 공고명이 비어 있어 건너뜀 — {label}")
            continue

        deadline = _parse_deadline(item.get("deadline"))
        if deadline is None:
            warnings.append(
                f"마감일을 못 읽어 건너뜀 — {label} → {item.get('deadline')!r}"
            )
            continue
        if deadline < today:
            warnings.append(f"이미 지난 마감일이라 건너뜀 — {label} → {deadline}")
            continue
        if (deadline - today).days > MAX_FUTURE_DAYS:
            warnings.append(
                f"마감일이 {MAX_FUTURE_DAYS}일보다 멀어 건너뜀 (연도 오독 의심) — {label} → {deadline}"
            )
            continue

        start = _parse_deadline(item.get("start"))
        if item.get("start") and (start is None or start > deadline):
            warnings.append("접수 시작일 이상으로 건너뜀")
            continue
        key = _key(company, title)
        group = item.get("group", "기타")
        url = str(item.get("url", "")).strip()
        source = item.get("source", "")
        record = dict(
            company=company, title=title, group=group if group in GROUPS else "기타",
            start=start.isoformat() if start else None, deadline=deadline.isoformat(),
            posted=item.get("posted"), verifiedOn=today.isoformat() if start else None,
            url=url if url.startswith("https://") else "", source=source,
            note=str(item.get("note", "")).strip(), activity=bool(item.get("activity")),
            local=bool(item.get("local")), found=today.isoformat(),
        )
        old = known.get(key) or by_url.get(url)
        if old:
            # 기관 원문과 마감일이 다르면 원문 우선. 같은 날짜일 때만 보조 정보로 보완한다.
            if old.get("source") != "링커리어" and source == "링커리어":
                if old["deadline"] == record["deadline"]:
                    old["note"] = record["note"] or old.get("note", "")
                    old["local"] = record["local"] or old.get("local", False)
                continue
            old_key = _key(old["company"], old["title"])
            record["found"] = old.get("found", record["found"])
            if old_key in added:
                added.remove(old_key)
                added.add(key)
            known.pop(old_key, None)
            old.update(record)
            known[key] = old
            continue
        known[key] = record
        if source == "링커리어":
            by_url[url] = record
        added.add(key)
        jobs.append(record)

    jobs.sort(key=lambda j: j["deadline"])
    kept = jobs[:MAX_JOBS]
    return kept, added.intersection(_key(j["company"], j["title"]) for j in kept), warnings


# ────────────────────────── 출력 ──────────────────────────
def dday(deadline: str, today: date) -> str:
    days = (date.fromisoformat(deadline) - today).days
    return "D-DAY" if days == 0 else f"D-{days}"


def _short(deadline: str) -> str:
    d = date.fromisoformat(deadline)
    return f"{d.month}/{d.day}"


def _label(job):
    company, title = job["company"], job["title"]
    if company.removeprefix("(주)").strip() in title:
        return title
    return f"{company} {title}"


def render_section(jobs: list[dict], added: set[str], today: date, *, failed_sources=()) -> str:
    """3️⃣ 섹션 전체를 만든다. 표준 서식과 어긋날 여지가 없도록 여기서 조립한다."""
    lines = ["3️⃣ 금융권 채용·취준활동", ""]
    upcoming, fresh, ongoing, uncertain = [], [], [], []
    for j in jobs:
        start = _parse_deadline(j.get("start"))
        if not start or j.get("verifiedOn") != today.isoformat():
            uncertain.append(j)
        elif start > today:
            upcoming.append(j)
        elif _key(j["company"], j["title"]) in added or start == today:
            fresh.append(j)
        else:
            ongoing.append(j)

    def order(j):
        return (not j.get("local"), j["deadline"])

    def show(j, when):
        group = "취준활동" if j.get("activity") else j["group"]
        region = " · 충청권" if j.get("local") else ""
        lines.append(f"▪️ [{group}{region}] {_label(j)} — {when}")
        if j.get("note"):
            lines.append(f"   {j['note']}")
        if j.get("url"):
            source = j.get("source") or "원문"
            lines.append(f"   {source} {j['url']}")

    if fresh:
        lines.append("새로 확인했거나 오늘 접수를 시작한 공고")
        for j in sorted(fresh, key=order):
            show(j, f"{dday(j['deadline'], today)} ({_short(j['deadline'])} 마감)")
    elif not any(_key(j["company"], j["title"]) in added for j in upcoming):
        if failed_sources:
            lines.append("조회가 완료되지 않아 신규 공고 유무를 확정할 수 없습니다.")
        else:
            lines.append("조회한 게시판에서 새로 확인한 공고는 없습니다.")
    if uncertain:
        lines += ["", "접수 기간 재확인 필요 · 원문 확인"]
        for j in uncertain:
            show(j, f"{dday(j['deadline'], today)} ({_short(j['deadline'])} 마감 예정)")
    if upcoming:
        lines += ["", "접수 예정"]
        for j in sorted(upcoming, key=lambda j: j["start"]):
            show(j, f"{_short(j['start'])} 시작 · {_short(j['deadline'])} 마감")
    if failed_sources:
        lines.append("확인하지 못한 항목 · " + ", ".join(failed_sources))
    if ongoing:
        lines += ["", "접수 중인 공고"]
        for group in GROUPS + ["취준활동"]:
            members = [j for j in ongoing if ("취준활동" if j.get("activity") else j["group"]) == group]
            if not members:
                continue
            lines.append(f"[{group}]")
            for j in sorted(members, key=order):
                region = "[충청권] " if j.get("local") else ""
                lines.append(f"  · {region}{_label(j)} — {dday(j['deadline'], today)} ({_short(j['deadline'])})")
    return "\n".join(lines)


def highlights(jobs, added, today, failures):
    """짧은 발송에는 이번 조회로 접수 기간을 확인한 공고만 포함한다."""
    day = today.isoformat()
    eligible = [j for j in jobs if j.get("verifiedOn") == day and j.get("start")
                and j["start"] <= day <= j["deadline"] and j.get("url")]
    def order(j):
        fresh = _key(j["company"], j["title"]) in added or j["start"] == day
        return (j["deadline"] != day, not fresh, j["deadline"], not j.get("local"))
    lines = []
    for j in sorted(eligible, key=order)[:3]:
        kind = "활동" if j.get("activity") else "채용"
        lines.append(f"{kind} · {dday(j['deadline'], today)}  {_label(j)[:55]}")
    if failures:
        lines.append("확인하지 못한 항목 · " + ", ".join(failures)[:80])
    return lines
