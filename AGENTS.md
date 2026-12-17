# 금융 브리핑 룸 개발 지침

## 새 작업을 시작할 때

ChatGPT, Codex, Claude Code 모두 아래 순서로 읽는다. 이전 대화가 없어도 이 저장소에서 출발한다.

1. [AGENTS.md](AGENTS.md)에서 작업 범위와 보존 원칙을 확인한다.
2. [VISION.md](VISION.md)에서 목적과 아직 선택하지 않은 방향을 구분한다.
3. [PROJECT_STATUS.md](PROJECT_STATUS.md)에서 기준 커밋, 검증 범위, 남은 문제를 확인한다.
4. [DECISIONS.md](DECISIONS.md)에서 관련 결정과 대체 관계를 확인한다.
5. [단계별 변경 기록](IMPLEMENTATION.md)과 작업할 **실제 코드·데이터·테스트**를 읽는다. 설치와 운영은 [README.md](README.md)를 따른다.

코딩 입문자가 이해할 수 있도록 한국어로 설명한다. 관찰한 사실, 추론, 제안, 미확인을 구분한다.
문서가 코드와 다르면 현재 동작은 해당 버전의 코드와 실행 증거로 확인한다. 의도와 다른 구현은 불일치로 기록하고 기존 결정을 임의로 바꾸지 않는다.

## 수정 전 Git 점검

- 먼저 `git status -sb`, `git log -1 --oneline`으로 브랜치와 미커밋 작업을 확인한다. 사용자 작업을 지우거나 함께 커밋하지 않는다.
- 봇이 원격 데이터를 갱신한다. 수정 전 `git fetch origin main` 후 `git log --oneline --left-right HEAD...origin/main`으로 비교한다. 깨끗한 로컬 main이 뒤처졌을 때만 `git merge --ff-only origin/main`으로 받는다. 분기·충돌 시 덮어쓰지 않는다.
- 클라우드에서 로컬 파일이나 원격 실행 내역에 접근할 수 없다면 읽을 수 있는 브랜치·커밋과 미확인 범위를 밝힌다. 원격 문서에는 미커밋 작업이 보이지 않는다.
- 사용자의 이번 요청 범위를 따른다. 평소 로컬 변경·커밋 후 사용자가 GitHub Desktop에서 푸시한다. 커밋 보류 요청을 지키고 AI의 푸시는 명시적으로 허용된 경우에만 한다. 지난 작업의 예외 승인을 재사용하지 않는다. 보관된 이전 뉴스레터 저장소는 수정하지 않는다.

## 어디를 수정할지

Python 3.12와 [requirements.txt](requirements.txt)를 사용한다. 웹은 빌드가 없는 HTML·CSS·JavaScript다.

| 담당 | 먼저 읽을 파일 |
|---|---|
| 예약·수동 실행, 진단, 실패 알림, 데이터 반영 | [daily.yml](.github/workflows/daily.yml) |
| 뉴스·칼럼 수집, 필터, URL 정리 | [rss_feeds.py](scripts/rss_feeds.py) |
| 프롬프트, 응답 분리, 검증, 텔레그램, 기록 | [newsletter_bot.py](scripts/newsletter_bot.py), [gemini_response.py](scripts/gemini_response.py), [briefing.py](scripts/briefing.py), [storage.py](scripts/storage.py) |
| 공식 게시판, 링커리어, 공고 대장과 표시 | [job_sources.py](scripts/job_sources.py), [linkareer.py](scripts/linkareer.py), [jobs.py](scripts/jobs.py) |
| 미분류 기사에서 새 테마 발굴 | [discover_trends.py](scripts/discover_trends.py) |
| 보드·목록·상세 패널 | [index.html](index.html), [style.css](style.css), [script.js](script.js) |

## 변경 시 지킬 원칙

- **뉴스** · [선정 기준](README.md#뉴스-선정-기준)을 유지한다. RSS 10건 미만이면 중단한다. 검색으로 조용히 대체하지 않는다. `dedupe_key()`는 추적값만 제거하고 기사 식별자 `idxno` 등을 보존한다. 칼럼은 실제 후보 URL만 허용한다.
- **발송** · 구조화 응답과 원문 후보 번호를 검사한다. 상세 본문 조립과 `check_format()`의 `SUMMARY_MARKER`·`BULLET`·`SOWHAT`·`ALLOWED_EMOJI`를 함께 점검한다. 비정상 생성·차단 응답은 버린다. `validate_newsletter()`는 본문 500자 미만, 주제 누락, 섹션 번호 2개 미만일 때 발송을 막는다. 서식 경고만으로 막지 않는다. 진행 멘트는 차단한다. 검증을 마친 해설에서만 짧은 메시지를 조립한다. 전송 결과가 불분명하면 자동 재발송하지 않는다. 발송 성공 전에 운영 기록을 저장하지 않는다.
- **채용** · 공고 요약은 Python이 조립한다. 게시일을 접수 시작일로 쓰지 않는다. 공고별 출처·접수일·마감일, 중복 제거, 한국 날짜 기준 D-day를 유지한다. 불명확한 자격을 단정하지 않는다. 조회 실패와 결과 없음은 구분한다. 공개 접근 지침과 요청 상한을 지킨다.
- **데이터** · [JSON 구조와 보관 범위](PROJECT_STATUS.md#데이터와-흐름)를 확인한다. 기존 트렌드 설명 `desc`를 자동 재작성하지 않는다. 발굴 문턱을 낮추거나 기존 데이터·고유 URL을 임의로 삭제하지 않는다. 형식 변경 시 이전 레코드와 웹 호환성을 검증한다.
- **화면** · 흰 배경, Pretendard, 무채색과 얇은 선, 당일 진전 보도 표시용 초록을 유지한다. 파란색은 기존 링크·상호작용에 한정한다. 제목을 바로 읽을 수 있게 한다. 다크 터미널과 익명 점 그래프는 폐기했다. CSS 또는 JS를 바꾸면 HTML의 두 `?v=` 숫자를 함께 올리고 모바일과 데스크톱을 확인한다.
- **비용과 보안** · RSS·직접 조회를 우선한다. 입력 기사 수·출력 한도·재시도·발굴 간격 변경 전 비용과 실패 영향을 검토한다. 실제 API 호출, 발송, 배포는 승인 범위를 지킨다. 무발송 진단도 과금될 수 있다. 공개 파일·로그·대화에 비밀값, 인증 URL, 개인정보, 개인 지원 이력, 결제 정보, 로컬 절대경로를 남기지 않는다. 환경변수 이름과 필요한 통계만 기록한다.

## 완료 전 문서 갱신 규칙

주요 작업마다 아래 표를 검토하고 **바뀐 내용의 소유 문서만** 갱신한다. 다른 문서는 상대 링크로 연결한다.

| 바뀐 내용 | 갱신할 문서와 기준 |
|---|---|
| 기능·오류·검증·우선순위 | [PROJECT_STATUS.md](PROJECT_STATUS.md)에 날짜, 기준 버전, 증거와 남은 검증을 적는다. 해결된 오류는 현재 문제에서 내린다. |
| 중요한 선택·폐기·대체 | [DECISIONS.md](DECISIONS.md)에 새 ADR을 추가하고 이전 기록을 보존한다. |
| 사용자가 확정한 목적·장기 방향 | [VISION.md](VISION.md)에서 검토와 확정을 구분한다. |
| 단계별 인계 | [IMPLEMENTATION.md](IMPLEMENTATION.md)에 단계, 변경 이유, 경로, 검증 경계와 후속 작업을 남긴다. |
| 구조·개발 원칙·검증 절차 | 이 파일의 해당 규칙만 고친다. 도구별 문서에는 고유 지침만 둔다. |
| 설치·설정·실행·배포·장애 대응 | [README.md](README.md)의 실제 명령과 절차를 갱신한다. |

- 상태 문서에는 확인한 코드 커밋을 쓴다. 아직 없는 문서 커밋 해시를 예상하지 않는다. 봇의 매일 데이터 변경만으로 문서를 전부 고치지 않는다.
- 코드 변경 시 [오프라인 테스트](README.md#설치와-로컬-실행)를 실행하고 변경 경계에 맞는 테스트를 보완한다. 문서만 바꾸면 상대 링크, 명령, 변수명, 결정 번호와 상태를 확인한다.
- 끝으로 `git diff --check`, `git status -sb`와 실제 변경 파일을 확인한다. 새 파일과 스테이징된 변경도 따로 점검한다. 비밀정보와 범위 밖 변경이 없는지 확인하고, 문서 갱신 결과와 미실행 검증을 보고한다.
