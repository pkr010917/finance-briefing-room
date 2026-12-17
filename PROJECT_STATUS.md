# 프로젝트 현황

**2026-12-17 KST · 0·1단계 배포 및 무발송 진단 성공** · 검증 코드 [main `0336103`](https://github.com/pkr010917/finance-briefing-room/commit/03361034a3d306a8a34cb846ccf50d05184cbfbd)

[단계별 구현 기록](IMPLEMENTATION.md)에서 새 파일, 단계별 판단 기준, 후속 검증을 확인한다.
작업 시작 코드는 `0e08f3f`였고 당시 원격 `main`은 [efe514a](https://github.com/pkr010917/finance-briefing-room/commit/efe514a)로 1커밋 앞섰다.
운영 JSON 4개만 달라 로컬 변경 23개를 임시 보관한 뒤 원격 커밋을 그대로 통합했다.
복원 직후 23개 파일의 SHA-256 일치와 기존 운영 JSON 4개의 원격본 일치를 확인했다.
[예약 실행 #109](https://github.com/pkr010917/finance-briefing-room/actions/runs/49955350310)는
기존 코드 `0e08f3f`로 한국 시간 12월 17일 10시 59분에 생성됐다. 발송·발굴·푸시 단계 모두 성공했다.
예약 시각 07시보다 늦었으며 지연 원인과 수신자의 열람 여부는 미확인이다.

| 상태 | 근거와 다음 확인 |
|---|---|
| 로컬 검증 | Python 3.12.16에서 `python -B -m unittest discover -s tests` 42개 통과. 기존 26개를 새 형식에 맞게 보완하고 16개 추가. 임시 복사본에서 원격 데이터 4개와 새 JSON 2개를 함께 읽고 모의 발송·저장·재로딩 확인 |
| 화면 검증 | Chrome 390·820·1280px에서 초기 자료, 모의 발행, 부분 수집, 브리핑 로드 실패를 확인. 본문 폭·세 메뉴·해설·트렌드 패널과 한국 오전 7시 날짜 확인. 외부 폰트·실기기 Safari는 미확인 |
| [진단 #110](https://github.com/pkr010917/finance-briefing-room/actions/runs/50032998013) | 수동 무발송 1회 성공. RSS 36시간 163건, 칼럼 후보 8건, 미확인 피드 0개. Gemini `STOP`, 입력 9,495·출력 1,495토큰. 해설 1,491자·알림 초안 829자·사건 4건 검사 통과. 발송·저장·발굴·푸시·실패 알림 모두 건너뜀 |
| 채용 부분 확인 | #110에서 링커리어 후보 8건 중 기간 확인 6건, 농협은행 활동 1건, 잡알리오 1건. 대장 병합 후 7건, 신규 0건. 금융투자협회 목록 두 곳은 #109와 #110 모두 재시도 후 연결 시간 초과로 상세 조회 0건. 모집 여부 미확인 |
| [Pages #77](https://github.com/pkr010917/finance-briefing-room/actions/runs/50032960644) | 배포 성공. 공개 HTML·CSS·JS와 trends·jobs·briefing·events JSON의 HTTP 200 및 로컬 파일 일치 확인. 첫 운영 전에는 저장 기사 기반의 배경 읽기가 표시된다. 진단 초안은 공개되지 않는다. |
| 남은 검증 | #102는 12월 17일 조회에서도 대기 중이었다. 새 예약 실행에서 발송·저장·푸시·배포를 순서대로 확인하고 해설과 원문의 일치 여부를 검토한다. 사람인 API는 승인 미확인·미연동 |
| 보류 | 2주 사용 검증 뒤 타임라인, 과거 복원, 금융 구조 설명, 개인화 여부 결정 |

## 데이터와 흐름

1. [발송 모듈](scripts/newsletter_bot.py)이 저장 파일을 확인하고 [공고](scripts/job_sources.py)와 [RSS](scripts/rss_feeds.py)를 수집한다.
2. [편집 모듈](scripts/briefing.py)이 Gemini 응답의 기사 번호를 대조하고 보도·후보·배경을 구분한다. [응답 검사](scripts/gemini_response.py)와 상세 본문 검사를 통과한 뒤에만 짧은 텔레그램을 보낸다.
3. 진단은 전송과 파일 저장 없이 끝난다. 운영은 전송 확인 후 [저장 모듈](scripts/storage.py)이 파일을 교체한다. [daily](.github/workflows/daily.yml)는 이 단계가 성공해야 발굴과 데이터 반영을 진행한다.
4. [웹](script.js)은 브리핑, 트렌드, 공고 파일을 읽는다. 웹 갱신과 전송은 시차가 있을 수 있다.

| 파일 | 구조와 보관 규칙 | 통합 시점 데이터 또는 초기값 |
|---|---|---|
| [trends.json](data/trends.json) | 고정 설명·테마별 최근 20건 및 미분류 80건. 신규 저장 시 ID와 기사 발행일 분리. 기존 기사 날짜는 저장일 | 9개, 180건, 미분류 76건 |
| [history.json](data/history.json) | 최근 60회, 지난 14일 중복 방지 | 57회 |
| [jobs.json](data/jobs.json) | 마감일 순 최대 60건. 접수일 미상은 원문 확인 | 7건 |
| [columns.json](data/columns.json) | 소개한 칼럼 URL 최대 40건 | 25건 |
| [briefing.json](data/briefing.json) | 최신 1회, 부분 수집 표시, 상세 해설·근거 | 첫 발행 전 `pending` |
| [events.json](data/events.json) | 주요 진전과 후보의 장기 보관. 별도 개수 제한 없음 | 빈 목록. 과거 기사 자동 복원 없음 |

## 운영 검증 결과

아래 표의 수동 실행은 2026-12-16에 진행됐다. 아래 번호는 서로 다른 코드 버전의 증거다.

| 확인 대상 | 관찰 결과 | 해석 |
|---|---|---|
| [#103](https://github.com/pkr010917/finance-briefing-room/actions/runs/49694035439) · `6ef9be4` | 뉴스레터 Gemini 비정상 종료. 발굴은 미분류 76건을 검토해 새 테마 없음. 실패 알림 HTTP 200. | 당시 세부 종료 이유는 미기록. 이후 진단·추론량 제한·재작성 처리를 추가했다. 현재 계속 실패한다는 뜻은 아니다. |
| [#104](https://github.com/pkr010917/finance-briefing-room/actions/runs/49695482861) · [#105](https://github.com/pkr010917/finance-briefing-room/actions/runs/49695925879) | 무발송 진단에서 생성 종료 `STOP`, 발송 전 검사 통과. | 발송이나 저장 증거로 쓰지 않는다. |
| [#106](https://github.com/pkr010917/finance-briefing-room/actions/runs/49696382508) · `5470827` | Gemini `STOP`, 텔레그램 메시지 1건 전송 성공 로그, 기사 6건 추가. [봇 커밋](https://github.com/pkr010917/finance-briefing-room/commit/8709c41)에서 JSON 4개 변경. | 수동 운영 경로 확인. 수신자 열람, 이후 추가된 채용 코드와 예약 실행은 별도다. |
| [#107](https://github.com/pkr010917/finance-briefing-room/actions/runs/49697835735) · 진단 전용 브랜치 `bc20304` | 채용 단독 Google 검색 도구 호출 1회, 응답 검색어 2개, 출처 10개. | #104~106의 응답 출처 0건만으로 검색 미호출을 단정할 수 없다. 현재 운영에서 이 검색은 사용하지 않는다. |
| [#108](https://github.com/pkr010917/finance-briefing-room/actions/runs/49713111012) · `03d2363` | 무발송 진단 통과. 잡알리오 1건, 금융투자협회 두 목록 모두 연결 시간 초과. | `7dc11a2`에서 목록 재시도 추가, `0e08f3f`에서 링커리어 추가. 두 변경 모두 이 실행 이후다. |
| 로컬 · `0e08f3f` | 이전 무저장 실조회에서 11건 중 중복 제거 후 채용 7건·취준활동 3건. 다시 합쳤을 때 신규 0건. 이번 문서 점검에서 Python 3.12.16으로 `python -B -m unittest discover -s tests` 26개 통과. | 실조회 당시의 표본과 오프라인 테스트다. 모든 공고의 수집이나 지원 자격을 보장하지 않는다. |
| [Pages #75](https://github.com/pkr010917/finance-briefing-room/actions/runs/49746246429) · `0e08f3f` | 배포 성공. [공개 사이트](https://pkr010917.github.io/finance-briefing-room/)의 HTML·CSS·JS와 [트렌드 JSON](https://pkr010917.github.io/finance-briefing-room/data/trends.json)이 각각 HTTP 200이고 로컬과 바이트 단위로 일치했다. | 배포 파일을 확인했다. 브라우저 화면 조작은 이번 점검에서 시험하지 않았다. |

## 12월 16일 당시 남아 있던 문제

1. **예약 실행 확인** · 조회된 마지막 `schedule`은 12/07 #101 실패다. 그 이후 12/16 점검 시점까지 예약 실행 기록은 없었다. 당시 다음 예정 시각은 12/17 07시 KST였다. 수동 성공과 구별해 이벤트, 대상 SHA, 실행 시각을 확인한다. 누락 원인은 미확인이다.
2. **오래된 대기 상태 추적** · 12/12 수동 [#102](https://github.com/pkr010917/finance-briefing-room/actions/runs/48953472658)는 재조회해도 `queued`였다. 이전 일반·강제 취소는 409로 거절됐다. 이후 수동 실행은 진행됐다. 예약 누락과의 인과관계나 지원팀 처리 여부는 미확인이다. 재실행 전 중복 발송 위험을 확인한다.
3. **최신 운영 경로 대조** · 출처별 성공·실패, 새 공고 수, 실제 전송, 봇 커밋의 JSON 변경, Pages 최신 기사일 순으로 확인한다. 금융투자협회 시간 초과와 링커리어 접근 제한은 전체 워크플로가 성공해도 남을 수 있다.
4. **사용자 결정** · 장기 보존 범위와 개편 방향, 추가 알림 빈도, 승인된 API를 어떤 조건으로 사용할지 결정이 필요하다. 결정 전에는 [현재 운영 방식](README.md)을 유지한다.

## 기존 문서와 구현의 차이

- 구 AGENTS·CLAUDE의 Claude 도구 호출, 검색 횟수·비용, `pause_turn`, 모델의 채용 JSON 생성 지침은 이력이다. 현재 코드의 Gemini 종료 검사와 게시판 수집을 따른다.
- 구 설정 가이드의 네이버·Anthropic 키와 테스트 시 무조건 실발송된다는 설명은 폐기했다. 네이버 뉴스 링크는 웹 검색용이며 수집 API가 아니다.
- 구 문서의 점 그래프와 고정된 트렌드 개수는 현재 화면 설명에 맞지 않는다. 당시 제목 카드와 동적 목록을 사용했다. 이후 ADR-014에서 첫 화면을 변경했다. 강조색은 초록이며 기존 링크에는 파란색도 있다.
- 구 문서의 발굴 강화·채용 대장·칼럼 도입 날짜 일부가 Git과 다르다. [의사결정 기록](DECISIONS.md)은 확인 가능한 반영 커밋 날짜를 쓴다.
