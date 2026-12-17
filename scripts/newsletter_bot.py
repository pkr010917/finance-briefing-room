"""
금융 데일리 뉴스레터 → 텔레그램 자동 발송 봇
- Gemini API로 RSS 브리핑 작성, 공개 게시판에서 채용 공고 직접 조회
- 텔레그램 봇 API로 발송
- data/history.json에 과거 주제를 저장해 중복 주제 방지
- 리서치한 기사를 거시 트렌드별로 분류해 data/trends.json에 축적
  (분류 결과는 웹사이트의 '관련 기사' 목록에 표시됨)

필요 환경변수:
  GEMINI_API_KEY  : Gemini API 키
  TELEGRAM_BOT_TOKEN : 텔레그램 봇 토큰 (BotFather에서 발급)
  TELEGRAM_CHAT_ID   : 뉴스레터를 받을 채팅 ID
"""

# 타입 표기를 실행 시점에 해석하지 않게 한다 (로컬 파이썬 3.9에서도 검증을 돌리기 위해)
from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from google import genai
from google.genai import types
import requests

import briefing
import storage
import job_sources
import jobs as jobs_registry
import rss_feeds
from gemini_response import GenerationStopped, generate_checked

# ────────────────────────── 설정 ──────────────────────────
MODEL = os.environ.get("GEMINI_MODEL") or "gemini-3.8-flash"
MAX_TOKENS = 8000                # 뉴스레터가 길기 때문에 넉넉하게
MAX_RSS_IN_PROMPT = 70           # 프롬프트에 넣을 RSS 기사 수 (입력 토큰 통제)
MIN_RSS_ARTICLES = 10            # 이보다 적게 수집되면 피드 이상으로 보고 중단
DATA_DIR = Path(__file__).parent.parent / "data"
MAX_OPINIONS_IN_PROMPT = 15      # 모델에게 보여줄 칼럼 후보 수
COLUMN_MEMORY = 40               # 최근 소개한 칼럼 URL 기억 수 (같은 글 재등장 방지)
HISTORY_DAYS = 14                # 최근 14일 주제를 중복 방지에 사용
MAX_ARTICLES_PER_TREND = 20      # 트렌드당 축적할 기사 수 (오래된 것부터 삭제)
# 새 트렌드 발굴은 미분류가 25건 이상 쌓여야 시도하고 근거 기사 8건을 요구하므로,
# 보관량이 부족하면 판단할 재료 자체가 모이지 않는다.
MAX_UNCLASSIFIED = 80            # 미분류 기사 보관 수

# 발송 전 점검 기준 (아래를 못 채우면 실패 처리하고 발송하지 않음)
MIN_BODY_LENGTH = 500            # 정상 뉴스레터는 보통 2000자 이상
REQUIRED_SECTIONS = ["1️⃣", "2️⃣", "3️⃣", "4️⃣"]
NEWSLETTER_START = "📬 금융 데일리 브리핑"
KST = timezone(timedelta(hours=9))

# ── 표준 서식 ──
# 아래 값들은 상세 본문 조립의 '서식 규칙'과 짝을 이룹니다.
# 한쪽만 고치면 매일 헛경고가 뜨므로 반드시 양쪽을 같이 고치세요.
SUMMARY_MARKER = "오늘의 요약"    # 제목 다음에 오는 고정 문구 (인사말 방지)
BULLET = "▪️"                    # 기사 한 건의 시작
SOWHAT = "💡"                    # 기사의 '의미' 줄
ALLOWED_EMOJI = {"📬", "💡", "❓", "🗂", "🔁", "📖"}
# 숫자 이모지(1️⃣)와 ▪️·구분선(━)은 아래 범위에 걸리지 않으므로 따로 허용할 필요가 없습니다.
EMOJI_PATTERN = re.compile("[\U0001f300-\U0001faff☀-➿]")

TELEGRAM_MSG_LIMIT = 4096        # 텔레그램 메시지 글자수 제한

# 뉴스레터 맨 끝에 붙는 브리핑 룸 웹사이트 링크
SITE_URL = "https://pkr010917.github.io/finance-briefing-room/"
SITE_FOOTER = f"\n\n해설과 원문 · 채용 일정 보기\n{SITE_URL}"


def detail_text(brief, job_section):
    """상세 해설의 기존 발송 검사를 유지한다. 짧은 알림은 검사를 통과한 뒤에만 만든다."""
    lines = [f"{NEWSLETTER_START} — {brief['date']}", SUMMARY_MARKER, brief["summary"],
             brief["question"], brief["background"], brief["analysis"], brief["watch"]]
    for section, header in (("은행", "1️⃣ 주요 시중은행 동향"), ("정책", "2️⃣ 금융 정책·규제")):
        lines.append(header)
        for item in brief["items"]:
            if item["section"] == section:
                lines += [BULLET + " " + item["fact"], item["before"], SOWHAT + " " + item["meaning"]]
    lines += [job_section, "4️⃣ 오늘의 면접포인트", brief["reflection"], brief["answer"]]
    return "\n".join(lines)


def generate_newsletter(client, prompt):
    # 3.8 Flash의 8,000토큰 한도는 추론과 본문이 공유한다. 다른 모델의 기본 설정은 유지한다.
    thinking = None
    if MODEL.removeprefix("models/") == "gemini-3.8-flash":
        thinking = types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW)
    return generate_checked(
        client, task="newsletter",
        model=MODEL, prompt=prompt,
        config=types.GenerateContentConfig(
            max_output_tokens=MAX_TOKENS, thinking_config=thinking,
            response_mime_type="application/json", response_json_schema=briefing.SCHEMA,
        ),
    )


def generate_briefing(client, prompt_args, *, dry_run):
    """중단된 본문은 폐기한다. 운영 중 한도·도구 오류에만 분량을 줄여 한 번 다시 쓴다."""
    try:
        raw, _ = generate_newsletter(client, briefing.prompt(*prompt_args))
    except GenerationStopped as exc:
        if dry_run or exc.block != "-" or exc.finish not in {
            "MAX_TOKENS", "TOO_MANY_TOOL_CALLS", "MALFORMED_FUNCTION_CALL", "UNEXPECTED_TOOL_CALL"
        }:
            raise
        print(f"   {exc.finish} — 기사 수를 줄여 한 번만 재작성합니다.")
        raw, _ = generate_newsletter(client, briefing.prompt(*prompt_args, compact=True))
    return raw


def validate_newsletter(body: str, topics: list[str]) -> None:
    """발송 전 최종 점검. 두 종류로 나눠 다르게 처리합니다.

    problems — 뉴스레터가 망가졌다는 신호. 발송하지 않고 워크플로를 빨간 X로 끝냅니다.
        2026-08-16에 모델이 '다시 시도하겠습니다'만 반복한 응답이 그대로 발송된 적이
        있어서 추가했습니다. 정상 뉴스레터라면 항상 만족하는 조건들입니다.

    warnings — 표준 서식과 어긋났지만 읽는 데는 지장이 없는 것. 로그만 남기고 발송합니다.
        이모지 하나 때문에 그날 브리핑을 통째로 못 받는 손해가 더 크다고 보았습니다.
        Python이 조립한 상세 본문의 서식 경고를 로그에 남깁니다.
    """
    problems = []
    if len(body) < MIN_BODY_LENGTH:
        problems.append(f"본문이 너무 짧습니다 ({len(body)}자 < {MIN_BODY_LENGTH}자)")
    if not topics:
        problems.append("핵심 주제 목록이 비었습니다")
    found = [s for s in REQUIRED_SECTIONS if s in body]
    if len(found) < 2:
        problems.append(f"본문에 섹션 번호가 {len(found)}개뿐입니다 (최소 2개 필요)")

    if problems:
        raise RuntimeError(
            "뉴스레터 점검 실패 — 발송하지 않았습니다:\n  - "
            + "\n  - ".join(problems)
        )

    for warning in check_format(body):
        print(f"   ⚠️  서식: {warning}")


def check_format(body: str) -> list[str]:
    """표준 서식과 어긋난 부분을 찾아 사람이 읽을 수 있는 문장으로 돌려줍니다."""
    warnings = []
    lines = body.strip().splitlines() or [""]

    if not lines[0].strip().startswith(NEWSLETTER_START):
        warnings.append(f"첫 줄이 제목이 아닙니다 → {lines[0].strip()[:40]!r}")

    # 제목 바로 다음은 '오늘의 요약'이어야 합니다. 인사말이 끼면 여기서 걸립니다.
    if SUMMARY_MARKER not in "\n".join(lines[:4]):
        warnings.append(f"제목 다음에 '{SUMMARY_MARKER}'가 없습니다 (인사말이 끼었을 수 있음)")

    missing = [s for s in REQUIRED_SECTIONS if s not in body]
    positions = [body.index(s) for s in REQUIRED_SECTIONS if s in body]
    if missing:
        warnings.append("섹션이 빠졌습니다 → " + " ".join(missing))
    elif positions != sorted(positions):
        warnings.append("섹션이 1️⃣2️⃣3️⃣4️⃣ 순서가 아닙니다")

    # 1️⃣2️⃣ 구간만 셉니다. 3️⃣ 채용 섹션은 jobs.py가 조립한 것이라 💡가 없는 게 정상입니다.
    start, end = body.find("1️⃣"), body.find("3️⃣")
    news = body[start:end] if 0 <= start < end else body
    bullets = news.count(BULLET)
    sowhats = news.count(SOWHAT)
    if sowhats < bullets:
        warnings.append(f"'{SOWHAT} 의미' 줄이 부족합니다 (기사 {bullets}건 / 의미 {sowhats}건)")

    stray = sorted(set(EMOJI_PATTERN.findall(body)) - ALLOWED_EMOJI)
    if stray:
        warnings.append("허용되지 않은 이모지 → " + " ".join(stray))

    if SITE_URL in body:
        warnings.append("본문에 사이트 주소가 있습니다 — 발송 시 자동으로 붙으므로 중복됩니다")

    for mark in ("**", "##"):
        if mark in body:
            warnings.append(f"마크다운 기호 '{mark}'가 남아 있습니다")

    return warnings


def merge_articles_into_trends(data, brief):
    buckets = {t["id"]: t["articles"] for t in data["trends"]}
    for item in brief["items"]:
        bucket = buckets.get(item["trendId"], data["unclassified"])
        seen = {rss_feeds.dedupe_key(a["url"]) for a in bucket}
        for article in item["sources"]:
            key = rss_feeds.dedupe_key(article["url"])
            if key not in seen:
                bucket.insert(0, dict(article, date=brief["date"]))
                seen.add(key)
    for bucket in buckets.values():
        del bucket[MAX_ARTICLES_PER_TREND:]
    del data["unclassified"][MAX_UNCLASSIFIED:]
    data["lastUpdated"] = brief["date"].replace("-", ".")


# ────────────────────────── 텔레그램 발송 ──────────────────────────
def split_message(text: str, limit: int = TELEGRAM_MSG_LIMIT) -> list[str]:
    """4096자 제한에 맞춰 단락(빈 줄) 기준으로 분할."""
    if len(text) <= limit:
        return [text]
    chunks, current = [], ""
    for paragraph in text.split("\n\n"):
        candidate = f"{current}\n\n{paragraph}" if current else paragraph
        if len(candidate) <= limit:
            current = candidate
        else:
            if current:
                chunks.append(current)
            # 단락 하나가 제한보다 길면 강제 분할
            while len(paragraph) > limit:
                chunks.append(paragraph[:limit])
                paragraph = paragraph[limit:]
            current = paragraph
    if current:
        chunks.append(current)
    return chunks


def send_to_telegram(bot_token: str, chat_id: str, text: str) -> None:
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    for i, chunk in enumerate(split_message(text), start=1):
        try:
            resp = requests.post(
                url,
                json={
                    "chat_id": chat_id,
                    "text": chunk,
                    "disable_web_page_preview": True,
                },
                timeout=30,
            )
        except requests.RequestException as exc:
            # 요청 URL에는 봇 토큰이 들어 있다. 전송 결과가 불확실할 때 자동 재전송하지 않는다.
            raise RuntimeError(f"텔레그램 발송 오류 (메시지 {i}): {type(exc).__name__}") from None
        if not resp.ok:
            raise RuntimeError(
                f"텔레그램 발송 실패 (메시지 {i}): HTTP {resp.status_code}"
            )
        try:
            accepted = resp.json().get("ok") is True
        except (ValueError, AttributeError):
            accepted = False
        if not accepted:
            raise RuntimeError("텔레그램 전송 확인 불가. 재전송 전에 수신 여부를 확인하세요.")
        print(f"텔레그램 발송 완료 ({i}번째 메시지, {len(chunk)}자)")


# ────────────────────────── 메인 ──────────────────────────
def main(*, dry_run: bool = False) -> None:
    api_key = os.environ.get("GEMINI_API_KEY")
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")

    required = {"GEMINI_API_KEY": api_key}
    if not dry_run:
        required.update(TELEGRAM_BOT_TOKEN=bot_token, TELEGRAM_CHAT_ID=chat_id)
    missing = [name for name, value in required.items() if not value]
    if missing:
        sys.exit(f"환경변수가 설정되지 않았습니다: {', '.join(missing)}")

    now = datetime.now(KST)
    today = now.date()
    history, columns, trends, archive, previous = storage.load_records(DATA_DIR)
    jobs, _ = jobs_registry.prune(jobs_registry.load(DATA_DIR / "jobs.json"), today)
    if not dry_run and previous.get("date") == today.isoformat():
        raise RuntimeError("오늘 브리핑이 이미 저장돼 재발송을 중단합니다.")

    # 뉴스 수집이나 모델 생성이 실패해도 공고 조회 자체를 건너뛰지 않는다.
    try:
        found, missing_jobs = job_sources.collect(today, known_urls={j.get("url") for j in jobs})
    except Exception as exc:
        print(f"채용 수집 실패 ({type(exc).__name__})")
        found, missing_jobs = [], ["채용 수집 전체"]
    jobs, added, warnings = jobs_registry.merge(jobs, found, today)
    if warnings:
        missing_jobs = [*missing_jobs, "일부 접수 기간"]
    print(f"공고 {len(jobs)}건, 신규 {len(added)}건, 조회 미완료 {len(missing_jobs)}개")
    highlights = jobs_registry.highlights(jobs, added, today, missing_jobs)

    dates = [datetime.fromisoformat(h["date"]) for h in history]
    dates = [d if d.tzinfo else d.replace(tzinfo=KST) for d in dates]
    recent = [topic for d, h in zip(dates, history)
              if d >= now - timedelta(days=HISTORY_DAYS) for topic in h["topics"]]
    window = rss_feeds.lookback_hours(max(dates, default=None), now)
    articles, failures = rss_feeds.fetch_all(window)
    for problem in failures:
        print(f"미확인 RSS · {problem}")
    print(f"RSS {window}시간 · {len(articles)}건 · 미확인 피드 {len(failures)}개")
    if len(articles) < MIN_RSS_ARTICLES:
        raise RuntimeError(f"RSS 수집 부족 (최소 {MIN_RSS_ARTICLES}건). 발송하지 않습니다.")
    articles = articles[:MAX_RSS_IN_PROMPT]
    opinions, op_failures = rss_feeds.fetch_opinions()
    already = {rss_feeds.dedupe_key(url) for url in columns}
    opinions = [c for c in opinions if rss_feeds.dedupe_key(c["url"]) not in already][:MAX_OPINIONS_IN_PROMPT]
    print(f"칼럼 후보 {len(opinions)}건 · 미확인 피드 {len(op_failures)}개")

    tracked = briefing.context(trends, archive["events"])
    followup = {k: previous[k] for k in ("question", "watch") if k in previous}
    raw = generate_briefing(genai.Client(api_key=api_key), (recent, tracked, articles, opinions, followup),
                            dry_run=dry_run)
    brief, topics = briefing.prepare(raw, articles, opinions, trends, archive, today, failures, missing_jobs)
    # 긴 공고 목록이 불완전한 뉴스 해설을 가리는 것을 방지한다.
    body = detail_text(brief, "3️⃣ 채용·취준활동")
    validate_newsletter(body, topics)
    text = briefing.telegram(brief, highlights) + SITE_FOOTER
    if not text.strip() or len(text) > TELEGRAM_MSG_LIMIT:
        raise RuntimeError("짧은 브리핑 분량 오류")
    merge_articles_into_trends(trends, brief)
    print(f"검사 통과 · 해설 {len(body)}자 · 텔레그램 {len(text)}자 · 사건 {len(brief['items'])}건")
    if dry_run:
        print("진단 완료 — 텔레그램 발송과 데이터 저장을 건너뜁니다.")
        return

    files = {
        DATA_DIR / "history.json": (history + [{"date": now.isoformat(), "topics": topics}])[-60:],
        DATA_DIR / "columns.json": ([c["url"] for c in brief["columns"]] + columns)[:COLUMN_MEMORY],
        DATA_DIR / "trends.json": trends,
        DATA_DIR / "jobs.json": {"lastUpdated": today.strftime("%Y.%m.%d"),
                                  "failedSources": missing_jobs, "jobs": jobs},
        DATA_DIR / "events.json": archive,
        DATA_DIR / "briefing.json": brief,
    }
    send_to_telegram(bot_token, chat_id, text)
    storage.publish(files)
    print("브리핑과 근거 저장 완료")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="Gemini 생성과 검증만 수행")
    main(dry_run=parser.parse_args().dry_run)
