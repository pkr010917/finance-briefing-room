"""
금융 데일리 뉴스레터 → 텔레그램 자동 발송 봇
- Gemini API(Google 검색 도구 포함)로 뉴스레터 생성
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
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from google import genai
from google.genai import types
import requests

import jobs as jobs_registry
import rss_feeds
from gemini_response import GenerationStopped, generate_checked

# ────────────────────────── 설정 ──────────────────────────
MODEL = os.environ.get("GEMINI_MODEL") or "gemini-3.8-flash"
MAX_TOKENS = 8000                # 뉴스레터가 길기 때문에 넉넉하게
MAX_WEB_SEARCHES = 2             # 프롬프트에서 요청하는 횟수. 실제 검색 횟수는 모델이 결정한다.
MAX_RSS_IN_PROMPT = 70           # 프롬프트에 넣을 RSS 기사 수 (입력 토큰 통제)
MIN_RSS_ARTICLES = 10            # 이보다 적게 수집되면 피드 이상으로 보고 중단
DATA_DIR = Path(__file__).parent.parent / "data"
HISTORY_FILE = DATA_DIR / "history.json"
TRENDS_FILE = DATA_DIR / "trends.json"
COLUMNS_FILE = DATA_DIR / "columns.json"
MAX_COLUMNS = 2                  # 뉴스레터 끝에 붙일 칼럼 수 (링크만)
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
NEWSLETTER_START = "📬 금융 데일리 브리핑"  # 이 앞의 진행 멘트는 잘라냄
KST = timezone(timedelta(hours=9))

# ── 표준 서식 ──
# 아래 값들은 build_prompt()의 '서식 규칙'과 짝을 이룹니다.
# 한쪽만 고치면 매일 헛경고가 뜨므로 반드시 양쪽을 같이 고치세요.
SUMMARY_MARKER = "오늘의 요약"    # 제목 다음에 오는 고정 문구 (인사말 방지)
BULLET = "▪️"                    # 기사 한 건의 시작
SOWHAT = "💡"                    # 기사의 '의미' 줄
COLUMN_MARKER = "📖"             # 맨 끝 '읽어볼 만한 칼럼' 머리
ALLOWED_EMOJI = {"📬", "💡", "❓", "🗂", "🔁", "📖"}
# 숫자 이모지(1️⃣)와 ▪️·구분선(━)은 아래 범위에 걸리지 않으므로 따로 허용할 필요가 없습니다.
EMOJI_PATTERN = re.compile("[\U0001f300-\U0001faff☀-➿]")

TELEGRAM_MSG_LIMIT = 4096        # 텔레그램 메시지 글자수 제한

# 뉴스레터 맨 끝에 붙는 브리핑 룸 웹사이트 링크
SITE_URL = "https://pkr010917.github.io/finance-briefing-room/"
SITE_FOOTER = f"\n\n🖥 브리핑 룸에서 트렌드별로 모아보기\n{SITE_URL}"


# ────────────────────────── 과거 주제 관리 ──────────────────────────
def load_recent_topics() -> list[str]:
    """최근 HISTORY_DAYS일 동안 다룬 주제 목록을 반환."""
    if not HISTORY_FILE.exists():
        return []
    try:
        history = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return []

    cutoff = datetime.now(KST) - timedelta(days=HISTORY_DAYS)
    topics: list[str] = []
    for entry in history:
        try:
            entry_date = datetime.fromisoformat(entry["date"])
        except (KeyError, ValueError):
            continue
        if entry_date.tzinfo is None:
            entry_date = entry_date.replace(tzinfo=KST)
        if entry_date >= cutoff:
            topics.extend(entry.get("topics", []))
    return topics


def save_topics(topics: list[str]) -> None:
    """오늘 다룬 주제를 history.json에 추가 저장."""
    history = []
    if HISTORY_FILE.exists():
        try:
            history = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            history = []
    history.append({
        "date": datetime.now(KST).isoformat(),
        "topics": topics,
    })
    # 파일이 무한정 커지지 않도록 최근 60개 항목만 유지
    history = history[-60:]
    HISTORY_FILE.write_text(
        json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8"
    )


# ────────────────────────── 읽어볼 만한 칼럼 ──────────────────────────
def load_recent_columns() -> list[str]:
    """최근 소개한 칼럼 URL. 같은 글이 며칠 연속 나가지 않게 후보에서 뺀다."""
    try:
        saved = json.loads(COLUMNS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return [u for u in saved if isinstance(u, str)]


def save_columns(previous: list[str], chosen: list[dict]) -> None:
    urls = [c["url"] for c in chosen] + previous
    COLUMNS_FILE.write_text(
        json.dumps(urls[:COLUMN_MEMORY], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def pick_columns(pool: list[dict], urls: list) -> tuple[list[dict], list[str]]:
    """모델이 고른 URL을 후보 목록에서 찾아온다.

    목록에 없는 URL은 버린다. 모델이 링크를 지어내면 독자가 죽은 링크를 받게 되는데,
    제목·언론사도 후보에서 그대로 가져오므로 오타나 각색이 끼어들 여지가 없다.
    """
    by_key = {rss_feeds.dedupe_key(a["url"]): a for a in pool}
    chosen: list[dict] = []
    warnings: list[str] = []
    for url in urls:
        if not isinstance(url, str):
            continue
        found = by_key.get(rss_feeds.dedupe_key(url))
        if not found:
            warnings.append(f"후보 목록에 없는 칼럼 링크라 제외 — {url[:70]}")
            continue
        if any(c["url"] == found["url"] for c in chosen):
            continue
        chosen.append(found)
        if len(chosen) >= MAX_COLUMNS:
            break
    return chosen, warnings


def render_columns(chosen: list[dict]) -> str:
    """링크만 거는 블록. 본문 요약은 넣지 않는다.

    언론사는 도메인(view.asiae.co.kr) 대신 피드 이름(아시아경제)을 쓴다 — 읽는 사람에게
    도메인은 아무 의미가 없다.
    """
    blocks = [
        f"· {c['title']} ({c.get('source', '').replace(' 오피니언', '') or c['press']})"
        f"\n  {c['url']}"
        for c in chosen
    ]
    return f"{COLUMN_MARKER} 읽어볼 만한 칼럼\n\n" + "\n\n".join(blocks)


# ────────────────────────── 뉴스레터 생성 ──────────────────────────
def job_search_instructions(known_jobs: str) -> str:
    return f"""## 2단계: 아직 모르는 채용 공고만 웹 검색
위 피드에는 채용 공고가 잘 잡히지 않습니다. 채용에만 Google 검색을 사용하세요. 검색은 {MAX_WEB_SEARCHES}회 이내로 제한하세요.
공식 채용 페이지에서 접수 기간을 확인한 신규 공고만 보고하세요.
(예: "은행 신입행원 채용 공고", "금융공기업 채용 마감") 은행·정책 뉴스는 검색하지 마세요 — 이미 위에 있습니다.

### 이미 대장에 있는 공고 (다시 보고하지 마세요)
{known_jobs}

이 목록에 있는 공고는 접수 마감일까지 자동으로 뉴스레터에 계속 표시되고 D-day도 자동 계산됩니다.
**목록에 없는 공고만** 찾아서 아래 형식으로 보고하세요. 없으면 빈 배열을 쓰면 됩니다.
뉴스레터 본문에 3️⃣ 섹션을 직접 쓰지 마세요 — 이 목록으로 자동 생성됩니다.

뉴스레터 맨 끝(<articles> 블록 다음)에 붙이세요:
<jobs>
[
  {{"company": "하나은행", "title": "2026 신입행원 공채", "group": "은행",
    "deadline": "2026-09-16", "url": "https://...",
    "note": "서류 → 필기(NCS) → 면접. 학력·전공 무관."}}
]
</jobs>

- group은 반드시 다음 넷 중 하나: 은행 / 금융공기업 / 증권 / 기타
  (보험·카드·핀테크·자산운용은 '기타', 산업은행·기업은행·예금보험공사 등은 '금융공기업')
- deadline은 서류접수 **마감일**을 YYYY-MM-DD로. **연도를 반드시 확인하세요.**
  마감일을 확실히 알 수 없는 공고는 아예 보고하지 마세요 (추측한 날짜는 틀린 D-day가 되어 계속 발송됩니다).
- note는 전형 절차·자격요건을 한 줄로. D-day나 마감일은 note에 쓰지 마세요 (자동 계산됩니다)."""


def build_prompt(
    recent_topics: list[str],
    trend_titles: list[str],
    rss_articles: list[dict],
    known_jobs: str,
    opinions: list[dict],
    *,
    search_jobs: bool = True,
) -> str:
    article_count = "2~3" if search_jobs else "2"
    job_instructions = job_search_instructions(known_jobs) if search_jobs else (
        "## 2단계: 채용 검색 생략\n외부 검색을 하지 마세요. 3️⃣은 프로그램이 기존 대장으로 작성합니다. "
        "<articles> 뒤에 <jobs>[]</jobs>만 넣으세요. 1️⃣과 2️⃣은 각각 핵심 기사 2건씩만 쓰세요."
    )
    today = datetime.now(KST).strftime("%Y년 %m월 %d일 (%a)")
    opinion_block = (
        "\n".join(f"- {o['title']} ({o['press']})\n  {o['url']}" for o in opinions)
        if opinions
        else "(오늘은 후보가 없습니다 — 빈 배열을 쓰세요)"
    )
    topics_block = (
        "\n".join(f"- {t}" for t in recent_topics)
        if recent_topics
        else "(없음 — 오늘이 첫 호)"
    )
    trends_block = "\n".join(f"- {t}" for t in trend_titles)
    feed_block = "\n".join(
        f"- [{a['time']}] {a['title']} ({a['press']})\n  {a['summary']}\n  {a['url']}"
        for a in rss_articles
    )
    return f"""오늘은 {today}입니다. 한국 금융권 데일리 뉴스레터를 작성해주세요.

## 1단계: 오늘 수집된 기사 (한경·연합뉴스·연합인포맥스·머니투데이 실시간 피드)
아래는 방금 수집한 최신 기사 {len(rss_articles)}건입니다. 1️⃣2️⃣ 섹션은 **이 목록에서만** 고르세요.
목록에 없는 내용을 기억으로 채워 넣지 마세요. url은 아래에 적힌 것을 그대로 쓰세요.
같은 사안을 여러 언론사가 쓴 경우 하나로 합치세요.

### 무엇이 '중요한' 뉴스인가 (선정 우선순위)
이 뉴스레터의 독자는 **금융권 취업을 준비하며 면접을 대비하는 사람**입니다.
"오늘 가장 많이 보도된 것"이 아니라 "이 독자에게 가장 값진 것"을 기준으로 아래 순서로 고르세요.

1순위. 한국 은행·금융지주·금융당국의 **구조적 변화** — 규제 신설·개정, 감독 방향 전환,
   수익구조·사업모델 변화, 대형 M&A·조직개편. 몇 달 뒤 면접장에서도 회자될 뉴스.
2순위. 아래 '거시 트렌드 목록'과 **직접 연결되는** 뉴스 — 그 흐름의 새로운 진전을 보여주는 것.
3순위. 한국은행·금융위·금감원의 결정과 그 파급 — 금리, 가계부채, 자본규제.
4순위. 개별 금융사의 실적·전략 발표 중 **업계 전체에 시사점**이 있는 것.

후순위로 미루거나 아예 빼세요:
- 개별 종목의 주가 등락, 일일 시황, 환율 수치 그 자체 (정책적 함의가 있으면 예외)
- 한국 금융권과 연결고리가 없는 해외 기업·산업 뉴스
- 보도자료를 그대로 옮긴 홍보성 기사, 단순 행사 개최·시상 소식
- 부동산 시황 (단, 가계대출·DSR 규제와 연결되면 다룰 것)

애매하면 이렇게 자문하세요: **"면접관이 이걸 물어볼까? 이 뉴스를 알면 답이 달라지나?"**

{feed_block}

{job_instructions}

## 중복 방지 규칙 (중요)
아래는 최근 {HISTORY_DAYS}일간 이미 다룬 주제입니다. 동일한 주제는 다시 다루지 마세요.
{topics_block}

단, 지속적인 팔로업이 필요한 중요 주제(예: 진행 중인 입법, 금리 사이클)는 [팔로업] 태그를 달아 "새로운 진전이 있을 때만" 포함할 수 있습니다.
과거 맥락(인과관계)이 이해에 필요한 기사는 위 자료에 있는 배경만 사용해 [배경·과거] 태그로 표시하고, 최신 뉴스에는 [최신] 태그를 다세요.
오늘 또는 어제 발행된 기사만 최신 뉴스로 다루고, 과거 내용은 배경으로만 표시하세요. 기사마다 발행일과 원문 URL을 표시하세요.

## 3단계: 뉴스레터 작성
각 기사마다 핵심 수치와 배경, 의미(So What)를 담아 알차게 쓰세요.
RSS 요약으로 확인 가능한 사실만 쓰고 부족한 내용은 추측하지 마세요.

### 서식 — 아래 틀을 그대로 따르세요
독자는 매일 아침 같은 모양의 브리핑을 받아야 합니다. 줄 순서, 기호, 빈 줄까지 아래와 똑같이 맞추세요.
아래 내용은 서식을 보여주는 예시일 뿐이니, N 같은 자리표시는 실제 수치로 채우고 기사도 오늘 것으로 바꾸세요.

📬 금융 데일리 브리핑 — {today}

오늘의 요약
금융위가 가계대출 관리방안을 예고했고, 시중은행은 한도 축소로 선제 대응하고 있다.
하반기 규제 강도가 상반기보다 높아지는 흐름이다.

━━━━━━━━━━━━━━━━━━
1️⃣ 주요 시중은행 동향

▪️ KB금융, 주택담보대출 한도 축소 [가계부채 관리 강화]
   9월부터 주담대 한도를 연소득의 N배로 조정한다. 상반기 가계대출 잔액이 N조원 늘어
   당국 권고치를 넘어선 데 따른 조치다.
   💡 의미: 당국 압박이 직접 규제가 아니라 은행 자율 축소 형태로 옮겨가는 신호다.

▪️ (같은 구조로 1~2건 더)

━━━━━━━━━━━━━━━━━━
2️⃣ 금융 정책·규제

▪️ (1️⃣과 완전히 같은 구조로 2~3건)

(여기에 3️⃣ 채용 섹션이 자동으로 들어갑니다 — 직접 쓰지 말고 2️⃣ 다음에 바로 4️⃣를 쓰세요)

━━━━━━━━━━━━━━━━━━
4️⃣ 오늘의 면접포인트

❓ 예상 질문: 가계부채 관리 강화가 은행 수익성에 미치는 영향은?
🗂 답변 프레임:
   ① 현상 — 무엇이 어떻게 바뀌었는지 수치로
   ② 영향 — 이자이익과 건전성에 각각 어느 방향으로 작용하는지
   ③ 대응 — 은행들이 실제로 택하고 있는 전략
🔁 꼬리질문: 그렇다면 비이자이익 확대는 현실적으로 가능한가?

### 서식 규칙 (반드시 지킬 것)
- 첫 줄은 반드시 `📬 금융 데일리 브리핑 — {today}` 입니다. 그 앞에 아무것도 쓰지 마세요.
- 인사말·맺음말을 쓰지 마세요. "안녕하세요", "오늘도 좋은 하루 되세요", "도움이 되셨길" 전부 금지입니다.
  제목 바로 다음 줄은 언제나 `오늘의 요약`입니다.
- '오늘의 요약'은 2~3문장. 오늘 브리핑을 관통하는 흐름을 쓰고, 기사 제목을 나열하지 마세요.
- 기사 1건은 세 부분 고정입니다: `▪️ 제목 [트렌드명]` → 사실 2~3문장(3칸 들여쓰기) → `💡 의미:` 1~2문장.
  순서를 바꾸거나 일부를 빼지 마세요.
- 섹션당 기사 수: 1️⃣ {article_count}건, 2️⃣ {article_count}건, 4️⃣ 1건.
- **3️⃣ 섹션은 쓰지 마세요.** 2단계에서 보고한 공고로 자동 생성되어 끼워 넣어집니다.
  2️⃣를 마치면 바로 4️⃣로 넘어가세요.
- 섹션 사이에는 `━━━━━━━━━━━━━━━━━━` 구분선을 넣고, 4️⃣ 뒤에는 넣지 마세요.
- **쓸 수 있는 이모지는 이것뿐입니다: 📬 1️⃣ 2️⃣ 3️⃣ 4️⃣ ▪️ 💡 ❓ 🗂 🔁**
  🔹 📌 ✅ 🏦 📊 📈 같은 다른 이모지는 하나도 쓰지 마세요.
- 마크다운 특수문자(*, _, #, [ ] 등)는 쓰지 말고 일반 텍스트로 작성하세요. ([트렌드명] 태그는 예외)
- 맨 끝에 웹사이트 주소나 칼럼 목록을 쓰지 마세요 — 둘 다 발송할 때 자동으로 붙습니다.
- 도구를 쓰는 동안 "리서치하겠습니다", "추가로 검색하겠습니다" 같은 진행 상황 설명을 쓰지 마세요.
  조용히 하고, 완성된 뉴스레터만 출력하세요. (독자가 그 과정을 그대로 받아보게 됩니다)
- 기사 제목 끝의 [트렌드명]은 아래 4단계의 거시 트렌드 목록에서 고르고, 4단계에서 분류할 trend 값과
  반드시 일치시키세요. 어느 트렌드에도 해당하지 않는 기사(3️⃣ 채용 공고 등)에는 태그를 붙이지 마세요.
- 뉴스레터를 마친 뒤, 그 아래에 오늘 다룬 주제들을 아래 형식으로 정리하세요 (발송 전 자동 제거됨):
<topics>
주제1
주제2
...
</topics>

## 4단계: 기사 분류 (웹사이트 아카이브용 — 발송 전 자동 제거됨)
<topics> 블록 다음 줄에, 1️⃣과 2️⃣에서 실제로 다룬 RSS 기사만 아래 JSON 형식으로 정리하세요.
각 기사의 trend 값은 아래 거시 트렌드 목록 중 가장 잘 맞는 것의 제목을 "그대로" 쓰고,
어디에도 맞지 않으면 "기타"라고 쓰세요. 채용 공고와 칼럼은 기사 목록에서 제외하세요.

거시 트렌드 목록:
{trends_block}

<articles>
[
  {{"title": "기사 제목", "url": "https://...", "press": "언론사 도메인(예: yna.co.kr)", "trend": "트렌드 제목 또는 기타"}}
]
</articles>

## 5단계: 읽어볼 만한 칼럼 고르기 (뉴스레터 맨 끝에 링크로만 붙습니다)
아래는 오늘 수집한 오피니언·칼럼입니다. 이 중 **금융권 취업 준비생이 읽으면 시야가 넓어질 글**을
**최대 {MAX_COLUMNS}편** 고르세요. 마땅한 게 없으면 억지로 고르지 말고 빈 배열을 쓰세요.

- 오늘 브리핑에서 다룬 주제와 **연결되는 글**을 우선하세요.
- 정치 논쟁, 특정 정당·인물 비판, 문화·생활·여행 칼럼은 고르지 마세요.
- 사실 전달에 그치는 일반 기사는 칼럼이 아니므로 제외하세요.
- **요약이나 설명을 쓰지 마세요.** 제목과 링크만 자동으로 붙습니다.
- url은 아래 목록에 있는 것을 **글자 그대로** 쓰세요. 목록에 없는 링크는 버려집니다.

{opinion_block}

<columns>
["https://...", "https://..."]
</columns>"""


def generate_newsletter(client, prompt, *, search_jobs=True):
    # 3.8 Flash의 8,000토큰 한도는 추론과 본문이 공유한다. 다른 모델의 기본 설정은 유지한다.
    thinking = None
    if MODEL.removeprefix("models/") == "gemini-3.8-flash":
        thinking = types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW)
    return generate_checked(
        client, task="newsletter" if search_jobs else "newsletter_rss",
        model=MODEL, prompt=prompt,
        config=types.GenerateContentConfig(
            max_output_tokens=MAX_TOKENS, thinking_config=thinking,
            tools=[types.Tool(google_search=types.GoogleSearch())] if search_jobs else None,
        ),
    )


def generate_briefing(client, prompt_args, *, dry_run):
    """중단된 본문은 폐기한다. 운영 중 한도·도구 오류에만 검색 없이 한 번 다시 쓴다."""
    try:
        raw, sources = generate_newsletter(client, build_prompt(*prompt_args))
    except GenerationStopped as exc:
        if dry_run or exc.block != "-" or exc.finish not in {
            "MAX_TOKENS", "TOO_MANY_TOOL_CALLS", "MALFORMED_FUNCTION_CALL", "UNEXPECTED_TOOL_CALL"
        }:
            raise
        print(f"   {exc.finish} — 채용 검색을 생략하고 RSS 기사로 한 번만 재작성합니다.")
        raw, _ = generate_newsletter(
            client, build_prompt(*prompt_args, search_jobs=False), search_jobs=False
        )
        sources = 0

    body, topics, articles, found_jobs, columns = extract_blocks(raw)
    if not sources:
        print("   검색 근거 없음 — 신규 채용 공고를 반영하지 않습니다.")
        found_jobs = []
    return body, topics, articles, found_jobs, columns, bool(sources)


def validate_newsletter(body: str, topics: list[str]) -> None:
    """발송 전 최종 점검. 두 종류로 나눠 다르게 처리합니다.

    problems — 뉴스레터가 망가졌다는 신호. 발송하지 않고 워크플로를 빨간 X로 끝냅니다.
        2026-08-16에 모델이 '다시 시도하겠습니다'만 반복한 응답이 그대로 발송된 적이
        있어서 추가했습니다. 정상 뉴스레터라면 항상 만족하는 조건들입니다.

    warnings — 표준 서식과 어긋났지만 읽는 데는 지장이 없는 것. 로그만 남기고 발송합니다.
        이모지 하나 때문에 그날 브리핑을 통째로 못 받는 손해가 더 크다고 보았습니다.
        Actions 로그에 며칠에 한 번, 어느 부분이 어긋나는지 쌓이므로,
        경고가 잦아지면 서식을 파이썬이 직접 조립하는 방식으로 옮기면 됩니다.
    """
    problems = []
    if len(body) < MIN_BODY_LENGTH:
        problems.append(f"본문이 너무 짧습니다 ({len(body)}자 < {MIN_BODY_LENGTH}자)")
    if not topics:
        problems.append("<topics> 블록이 없습니다 (모델이 끝까지 작성하지 못함)")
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
    if bullets == 0:
        warnings.append(f"기사 줄({BULLET})이 하나도 없습니다")
    elif sowhats < bullets:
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


def _json_block(newsletter: str, tag: str) -> tuple[list, re.Match | None]:
    """<tag>…</tag> 안의 JSON 배열을 읽는다. 깨져 있으면 빈 목록으로 넘어간다."""
    match = re.search(rf"<{tag}>(.*?)</{tag}>", newsletter, re.DOTALL)
    if not match:
        return [], None
    try:
        parsed = json.loads(match.group(1).strip())
    except json.JSONDecodeError:
        print(f"⚠️  <{tag}> 블록 파싱 실패 — 오늘은 이 부분을 건너뜁니다")
        return [], match
    return (parsed if isinstance(parsed, list) else []), match


def extract_blocks(newsletter: str) -> tuple[str, list[str], list[dict], list[dict], list]:
    """모델 응답을 (발송용 본문, 주제, 기사, 채용 공고, 칼럼 URL)로 나눈다.

    <topics>·<articles>·<jobs>·<columns>는 발송하지 않는 부속 데이터라 본문에서 잘라낸다.
    """
    raw_articles, articles_match = _json_block(newsletter, "articles")
    raw_jobs, jobs_match = _json_block(newsletter, "jobs")
    column_urls, columns_match = _json_block(newsletter, "columns")

    topics: list[str] = []
    topics_match = re.search(r"<topics>(.*?)</topics>", newsletter, re.DOTALL)
    if topics_match:
        topics = [
            t.strip() for t in topics_match.group(1).strip().splitlines() if t.strip()
        ]

    # 본문 = 첫 번째 블록이 시작되기 전까지
    cuts = [
        m.start()
        for m in (topics_match, articles_match, jobs_match, columns_match)
        if m
    ]
    body = newsletter[: min(cuts)] if cuts else newsletter
    return (
        strip_preamble(body.strip()),
        topics,
        [a for a in raw_articles if isinstance(a, dict)],
        [j for j in raw_jobs if isinstance(j, dict)],
        column_urls,
    )


def strip_preamble(body: str) -> str:
    """뉴스레터 제목 앞에 붙은 모델의 진행 상황 멘트를 제거한다.

    모델은 검색하는 동안 "리서치하겠습니다", "추가로 검색하겠습니다" 같은 텍스트를
    별도 블록으로 내보내는데, 텍스트 블록을 전부 이어붙이면 그 혼잣말이 발송 메시지
    맨 앞에 붙는다(2026-08-17 발견). 제목 마커부터 잘라내 본문만 남긴다.
    제목을 못 찾으면 원본을 그대로 두고, 이상하면 validate_newsletter가 걸러낸다.
    """
    idx = body.find(NEWSLETTER_START)
    if idx <= 0:
        return body
    print(f"   앞부분 진행 멘트 {idx}자 제거")
    return body[idx:].strip()


# ────────────────────────── 트렌드별 기사 축적 ──────────────────────────
def load_trend_titles() -> list[str]:
    """data/trends.json에서 트렌드 제목 목록을 읽는다 (분류 기준으로 사용)."""
    try:
        data = json.loads(TRENDS_FILE.read_text(encoding="utf-8"))
        return [t["title"] for t in data["trends"]]
    except (OSError, json.JSONDecodeError, KeyError):
        return []


def merge_articles_into_trends(articles: list[dict]) -> None:
    """분류된 기사를 data/trends.json의 각 트렌드에 추가 (URL 중복 제거, 개수 제한)."""
    if not articles:
        return
    try:
        data = json.loads(TRENDS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        print("⚠️  data/trends.json을 읽을 수 없어 기사 축적을 건너뜁니다")
        return

    today = datetime.now(KST).strftime("%Y-%m-%d")
    trends_by_title = {t["title"]: t for t in data["trends"]}
    data.setdefault("unclassified", [])
    added = 0

    for article in articles:
        title = str(article.get("title", "")).strip()
        url = str(article.get("url", "")).strip()
        if not title or not url.startswith("http"):
            continue
        entry = {
            "title": title,
            "press": str(article.get("press", "")).strip() or "언론사",
            "url": url,
            "date": today,
        }
        trend = trends_by_title.get(str(article.get("trend", "")).strip())
        bucket = trend["articles"] if trend else data["unclassified"]
        if any(a.get("url") == url for a in bucket):
            continue  # 이미 축적된 기사
        bucket.insert(0, entry)
        added += 1

    for trend in data["trends"]:
        trend["articles"] = trend["articles"][:MAX_ARTICLES_PER_TREND]
    data["unclassified"] = data["unclassified"][:MAX_UNCLASSIFIED]
    data["lastUpdated"] = datetime.now(KST).strftime("%Y.%m.%d")

    TRENDS_FILE.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"   기사 {added}건을 트렌드 아카이브에 추가")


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

    client = genai.Client(api_key=api_key)

    today = datetime.now(KST).date()

    if dry_run:
        # 진단 브랜치에서만 쓰는 대조 실험. 검색 응답과 URL은 출력하거나 저장하지 않는다.
        prompt = (
            f"오늘은 {today}입니다. Google 검색으로 한국 금융권의 이번 달 신입·인턴 채용 소식을 "
            "검색 2회 이내로 확인하세요. 은행, 금융공기업, 증권사 채용 게시판을 대상으로 "
            "현재 접수 가능한 공고의 제목과 마감일을 근거를 인용하여 짧게 설명하세요. "
            "접수 중인 공고가 없더라도 어느 채용 게시판을 확인했는지 출처와 함께 설명하세요."
        )
        generate_checked(
            client, model=MODEL, task="jobs_probe", prompt=prompt,
            config=types.GenerateContentConfig(
                max_output_tokens=2000, tools=[types.Tool(google_search=types.GoogleSearch())],
                thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW),
                tool_config=types.ToolConfig(include_server_side_tool_invocations=True),
            ),
        )
        return

    print("1) 과거 주제·트렌드·채용 대장 로드 중...")
    recent_topics = load_recent_topics()
    trend_titles = load_trend_titles()
    open_jobs, closed = jobs_registry.prune(jobs_registry.load(), today)
    print(f"   최근 {HISTORY_DAYS}일 주제 {len(recent_topics)}건, 트렌드 {len(trend_titles)}개")
    print(f"   접수 중인 채용 공고 {len(open_jobs)}건" + (f", 마감 처리 {len(closed)}건" if closed else ""))
    for name in closed:
        print(f"   - 마감: {name}")

    print("2) RSS 피드에서 뉴스 수집 중... (API 비용 없음)")
    rss_articles, failures = rss_feeds.fetch_all()
    for f in failures:
        print(f"   ⚠️  피드 실패: {f}")
    print(f"   총 {len(rss_articles)}건 수집 (프롬프트에 상위 {MAX_RSS_IN_PROMPT}건 사용)")

    opinions, op_failures = rss_feeds.fetch_opinions()
    for f in op_failures:
        print(f"   ⚠️  칼럼 피드 실패: {f}")
    recent_columns = load_recent_columns()
    already = {rss_feeds.dedupe_key(u) for u in recent_columns}
    opinions = [o for o in opinions if rss_feeds.dedupe_key(o["url"]) not in already]
    print(f"   칼럼 후보 {len(opinions)}건 (최근 소개한 {len(recent_columns)}건 제외)")

    if len(rss_articles) < MIN_RSS_ARTICLES:
        # 피드가 대부분 죽었는데 그대로 진행하면 모델이 기억으로 지어낸다.
        # 비싼 검색으로 조용히 대체하지 않고 실패시켜 원인을 보게 한다.
        raise RuntimeError(
            f"RSS 수집이 {len(rss_articles)}건뿐입니다 (최소 {MIN_RSS_ARTICLES}건 필요). "
            "피드 주소가 바뀌었을 수 있습니다 — scripts/rss_feeds.py를 단독 실행해 확인하세요.\n"
            + "\n".join(f"  - {f}" for f in failures)
        )

    print("3) 뉴스레터 생성 중... (채용 검색 포함, 1~2분 소요)")
    prompt_args = (
        recent_topics, trend_titles, rss_articles[:MAX_RSS_IN_PROMPT],
        jobs_registry.known_block(open_jobs), opinions[:MAX_OPINIONS_IN_PROMPT],
    )
    body, topics, articles, found_jobs, column_urls, has_sources = generate_briefing(
        client, prompt_args, dry_run=dry_run
    )
    print(f"   생성 완료: 본문 {len(body)}자, 주제 {len(topics)}건, 기사 {len(articles)}건")

    print("4) 채용 3️⃣ 섹션 조립 중... (D-day는 마감일에서 직접 계산)")
    open_jobs, added, warnings = jobs_registry.merge(open_jobs, found_jobs, today)
    for warning in warnings:
        print(f"   ⚠️  {warning}")
    print(f"   새 공고 {len(added)}건 추가, 접수 중 총 {len(open_jobs)}건")
    body, notes = jobs_registry.insert_section(
        body, jobs_registry.render_section(open_jobs, added, today, has_sources=has_sources)
    )
    for note in notes:
        print(f"   ⚠️  {note}")

    chosen_columns, column_warnings = pick_columns(opinions, column_urls)
    for warning in column_warnings:
        print(f"   ⚠️  {warning}")
    if chosen_columns:
        # 브리핑 룸 링크(SITE_FOOTER) 바로 위에 붙는다
        body = f"{body}\n\n{'━' * 18}\n{render_columns(chosen_columns)}"
        for c in chosen_columns:
            print(f"   📖 칼럼: {c['title'][:45]} ({c['press']})")
    else:
        print("   📖 오늘은 소개할 칼럼 없음")

    print("5) 발송 전 점검 중...")
    validate_newsletter(body, topics)
    print("   점검 통과")
    if dry_run:
        print("진단 완료 — 텔레그램 발송과 데이터 저장을 건너뜁니다.")
        return

    print("6) 텔레그램 발송 중...")
    send_to_telegram(bot_token, chat_id, body + SITE_FOOTER)

    # 발송에 성공한 뒤에만 기록을 남긴다 (실패한 회차의 흔적이 남지 않도록)
    save_topics(topics)  # 점검을 통과했으므로 topics는 비어 있지 않음
    jobs_registry.save(open_jobs, today)
    save_columns(recent_columns, chosen_columns)
    print("7) 주제·채용·칼럼 기록 저장 완료 (data/ 아래 3개 파일)")

    print("8) 기사를 트렌드별로 축적 중... (data/trends.json)")
    merge_articles_into_trends(articles)

    print("✅ 모든 작업 완료")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="Gemini 생성과 검증만 수행")
    main(dry_run=parser.parse_args().dry_run)
