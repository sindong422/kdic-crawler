# KDIC 예솜24 — RAG 챗봇 시스템

예금보험공사 6개 업무를 안내하는 RAG 챗봇. 데이터 수집부터 챗봇, 관리자 기능까지 전 구간.

멋쟁이사자처럼 NLP5기 · 이예주 · 신동엽 · 장정훈 · 홍주영 · 장희원

```
scripts/  실전프로젝트1  데이터 파이프라인   크롤링 → 파싱 → 메타 태깅 → 청킹 → 평가셋
rag/      실전프로젝트2  RAG 엔진          인덱싱 → 하이브리드 검색 → 라우팅 → 답변
api/      실전프로젝트2  챗봇 API + 데모 UI
admin/    종합프로젝트   관리자 기능        데이터 CRUD · 파라미터 A/B · 갱신 트리거
```

---

## 현재 상태

| | 값 |
|---|---|
| **데이터** | 59페이지 · 3,662청크 · 평가셋 378건 · 동적 조회표 2,797행 · 첨부 50건 · FAQ 58건 |
| **검색** | Hybrid(BM25+dense, RRF) + 계층 필터 → **Recall@3 78.3%** (평면 BM25 63.2% → **+15.1%p**) |
| **근거 청크 회수** | @3 **69.3%** ← 챗봇 성능의 실제 기준선 |
| **역할 분기** | **6/6** — "잘못 보낸 사람"과 "잘못 받은 사람"을 구분해 정반대로 답한다 |
| **근거성** | **100%** — 답변 문장이 전부 근거 청크 안에 실재 |
| **정합성** | verify **PASS 30 / FAIL 0** · 커버리지 미수집 **0** · 무오염 **0건** · 주민번호 **0건** |

상세: [성능 리포트](docs/성능_리포트.md)

---

## 빠르게 돌려 보기

```bash
python3 -m venv .venv
.venv/bin/pip install requests beautifulsoup4 lxml numpy \
                      torch sentence-transformers fastapi "uvicorn[standard]"

# 인덱싱 (첫 실행 시 임베딩 모델 ~470MB 다운로드, CPU로 1분)
.venv/bin/python -m rag.index

# 챗봇 (http://localhost:8000)
.venv/bin/python -m uvicorn api.main:app --port 8000

# 관리자 (http://localhost:8001)
.venv/bin/python -m uvicorn admin.main:app --port 8001

# 성능 측정
.venv/bin/python -m rag.evaluate --compare
```

**LLM API 키가 없어도 끝까지 동작한다.** 기본값은 **추출식(extractive)** — 검색된 원문 문장만
인용하므로 환각이 구조적으로 불가능하다. 키를 넣으면 생성형으로 바뀐다.

```bash
export KDIC_LLM=anthropic  ANTHROPIC_API_KEY=...   # 또는 openai / ollama
```

---

## 이 프로젝트가 실제로 푼 문제

### 1. 6개 업무의 표현이 겹친다 → 계층 필터

"기한", "신청 방법", "구비서류"는 어느 업무에나 나온다.
업무 구분 없이 검색하면 **top-1의 25.4%가 다른 업무의 청크**다.

수집 단계에서 모든 청크에 `business_function`을 태깅하고, 질의를 업무로 분류해 그 안에서만 검색한다.
**필터만으로 Recall@3가 63.2% → 76.7%** (+13.5%p).

> 단, **분류기가 상한을 만든다.** 라우팅 정확도 77% × 필터 Recall 78.3% = **실질 60.3%**.

### 2. 묻는 사람이 다르면 답이 정반대다 → 역할 분기

착오송금은 **잘못 보낸 사람**과 **잘못 받은 사람**이 둘 다 물어본다.

| | 정답 |
|---|---|
| 착오송금인 | 반환지원 **신청 대상**. 5만원~5천만원, 1년 이내 |
| 수취인 | 반환 **의무**. 안 돌려주면 지급명령·강제집행 |

BM25는 두 질의를 구분하지 못하고 **수취인에게 착오송금인용 신청서를 물어왔다.**
챗봇이 "반환지원 신청하세요"라고 답할 뻔했다.

**검색으로는 못 푼다.** 질의 라우팅에서 역할을 판정하고 그 역할의 페이지로 범위를 좁혔다.
역할이 안 잡히면 **되묻는다.** 전 업무에서 역할 축 41개를 찾았다.

### 3. 사이트가 옛 보호한도를 섞어 서빙한다 → 판본 대조

예금보호한도 페이지를 새 세션으로 12번 받으면 **3번은 갱신 전 각주(5천만원)**가 온다.
한 번만 받고 저장하면 **틀린 보호한도**가 코퍼스에 들어간다.

크롤러가 **항상 한 번 더 받아 대조**하고, 갈리면 인벤토리의 `expect`가 든 판본만 채택한다.
**다수결로 정하지 않는다** — 옛 캐시 노드가 다수일 수도 있다.

### 4. 크롤링만으로는 못 가져오는 것들

| | 어떻게 |
|---|---|
| 신청 버튼 URL | `href`가 아니라 `onclick="gfn_openUrl(…)"` → 파싱 |
| 첨부 서식 | JS POST 다운로드라 직접 URL이 없다 → 함수 역해석 |
| 동적 조회표 | `chgPagingNo` 역해석 → **2,797행** (지급대행점 2,153곳) |
| 영상 | 자막 트랙이 없다 → ffmpeg + faster-whisper STT |
| FAQ | 별도 게시판 → 전용 크롤러 |

---

## 파이프라인 실행 순서

```bash
cd scripts
../.venv/bin/python check_robots.py         # 0. robots.txt 준수 확인
../.venv/bin/python coverage_check.py       # 0.5 수집 범위 검증 (사이트 메뉴 vs 인벤토리)
../.venv/bin/python probe_structure.py      # 1. 파서 짜기 전에 구조 실측
../.venv/bin/python crawler.py              # 2. 수집 + 결정론적 HTML→텍스트 (판본 대조 포함)
../.venv/bin/python fetch_attachments.py    # 3. 첨부 (JS 다운로드 역해석 + 매직넘버 검증)
../.venv/bin/python extract_att_text.py     # 4. 첨부 텍스트 (kordoc, HWP 표 보존, PII 마스킹)
../.venv/bin/python faq_crawler.py          # 5. FAQ 게시판
../.venv/bin/python fetch_dyntable.py       # 6. 동적 조회표 전량
../.venv/bin/python fetch_media_text.py     # 7. 영상 자막 STT
../.venv/bin/python chunker.py              # 8. 청킹 + 메타 태깅
../.venv/bin/python testset_build.py        # 9. 평가셋 + 근거 자동 검증
../.venv/bin/python verify.py               # 10. 정합성 (FAIL 0 이어야 완료)
../.venv/bin/python fidelity_check.py       # 11. 원문 충실도 (라이브 대조)
cd .. && .venv/bin/python -m rag.index      # 12. 벡터 인덱싱
        .venv/bin/python -m rag.evaluate    # 13. RAG 성능 측정
```

**갱신** (관리자 트리거) — 사이트의 **모든 변경 유형**을 다룬다.

```bash
cd scripts
../.venv/bin/python update_pipeline.py check           # 페이지 + 자산 프로브 (18초 — 평소엔 이것만)
../.venv/bin/python update_pipeline.py check --assets  # 자산 전체 재수집 (수 분 — 사각지대 보완, 주 1회)
../.venv/bin/python update_pipeline.py check --new     # + 신규 페이지 발견 (메뉴 + 사이트맵 페이지)
../.venv/bin/python update_pipeline.py apply           # 변경분만 반영 → 재청킹 → 인덱스 재구축
```

어드민의 **자동 탐지 스케줄**을 켜면 check 가 주기적으로 돈다(6h~주1회).
**apply 는 스케줄 불가** — FLAKY·GONE 같은 사람-판단 사안은 기계가 결정하지 않는다.

| 변경 | 탐지 | 반영 |
|---|---|---|
| 페이지 **수정** | `content_sha1` | `apply` |
| 페이지 **신규** | `check --new` (사이트 메뉴 대비) | 관리자에서 미리보기 → 적재 |
| 페이지 **삭제** | `GONE` — **soft 404** (이 사이트는 200 + "오류" 제목을 준다) | **자동 삭제 안 함.** 사람이 확인 |
| 페이지 **깨짐** | `BROKEN` (본문 컨테이너 없음) | 레이아웃 변경? `probe_structure.py` |
| **동적표·FAQ·영상·첨부** | 기본 `check` 의 **프로브** (HEAD·꼬리·목록, 18초) | `apply` |
| **판본 흔들림** | `FLAKY` (3회 재확인이 갈림) | **재수집 보류.** 판본 diff → 사람이 채택 |

**휘발성 필드가 세 겹이다** — 전부 실측으로 겪었다. `?ver=<접속시각>`(HTML) ·
**게시판 조회수**(본문 — 스케줄러 첫 자동 실행이 "조회 4856→4857" 오탐으로 발견) ·
`collected_at`(수집 파일). 변경 판정은 전부 이걸 걷어낸 **안정 해시**로 한다.

상세: [갱신 파이프라인](docs/갱신_파이프라인.md)

**자가검사** — 고칠 때마다 회귀를 못박아 뒀다.

```bash
cd scripts
../.venv/bin/python crawler.py --selftest         # 표 처리 (빈 계산기 표 / colspan 병합 / 진짜 0)
../.venv/bin/python verify.py --selftest          # 보호한도 판정 (복합금액·잔액예시·타 제도 구분)
../.venv/bin/python update_pipeline.py selftest   # 판본 흔들림 판정
../.venv/bin/python pii.py                        # 주민번호 마스킹 (체크섬 검증)
cd .. && .venv/bin/python -m admin.test_delete    # 삭제 정합성 (벡터 행 정렬 보존)
```

---

## 산출물

| 산출물 | 위치 |
|---|---|
| **팀 공유 계획** (여기부터 읽으세요) | [docs/팀_공유_계획.md](docs/팀_공유_계획.md) |
| **성능 리포트** | [docs/성능_리포트.md](docs/성능_리포트.md) |
| **한 바퀴 돌고 본 실전1** (회고) | [docs/한바퀴_돌고_본_실전1.md](docs/한바퀴_돌고_본_실전1.md) |
| 막힌 지점과 해결 | [docs/막힌_지점과_해결.md](docs/막힌_지점과_해결.md) |
| 업무별 검색 범위 정의서 | [docs/검색범위_정의서.md](docs/검색범위_정의서.md) |
| 메타데이터 스키마 정의서 | [docs/메타데이터_스키마_정의서.md](docs/메타데이터_스키마_정의서.md) |
| 역할 분기 — 41개 축 | [docs/역할분기_대응방침.md](docs/역할분기_대응방침.md) |
| 갱신 파이프라인 | [docs/갱신_파이프라인.md](docs/갱신_파이프라인.md) |
| **변경 관리 요구사항 점검** | [docs/변경관리_요구사항_점검.md](docs/변경관리_요구사항_점검.md) |
| 데이터 품질 이슈 (고객사 확인 필요) | [docs/데이터_품질_이슈.md](docs/데이터_품질_이슈.md) |
| **고객사 보고서 — 보호한도 판본 불일치** | [docs/고객사_보고_보호한도_판본불일치.md](docs/고객사_보고_보호한도_판본불일치.md) |
| 연구계획서 | [docs/연구계획서.md](docs/연구계획서.md) |
| **팀 실행 가이드** | [docs/guides/README.md](docs/guides/README.md) |
| 챗봇 API | [api/README.md](api/README.md) |
| 관리자 기능·운영 가이드 | [admin/README.md](admin/README.md) |
| 수집 코퍼스 | `data/text/` `data/corpus.jsonl` `data/chunks.jsonl` |
| 평가셋 | `data/testset.jsonl` (378건, 근거검증 100%) |

## 디렉터리

```
scripts/   inventory · check_robots · coverage_check · probe_structure · crawler
           fetch_attachments · extract_att_text · faq_crawler · fetch_dyntable
           fetch_media_text · chunker · pii · testset_build
           verify · fidelity_check · rag_probe · update_pipeline

rag/       store(벡터) · embed · index · retrieve(하이브리드) · route(라우팅·역할)
           llm(provider 추상화 + 추출식) · answer(출처·가드레일·민원안내) · evaluate

api/       main(FastAPI) · index.html(데모 UI)
admin/     main(API) · ops(CRUD·판본채택) · paramlab(A/B·재현성) · index.html · test_delete

data/      text/ meta/ att_text/ faq/ dyn/ media/ variants/ index/
           corpus.jsonl chunks.jsonl testset.jsonl snapshot.json
```

> `data/raw_html/` 과 `data/attachments/` 는 커밋하지 않는다 (용량 + 첨부 서식에 예시 개인정보).
> 필요하면 `crawler.py` / `fetch_attachments.py` 로 다시 받으면 된다.

---

## 고객사에 알릴 것

**예금보험공사 홈페이지가 옛 보호한도(5천만원)를 섞어 서빙하고 있습니다.**
챗봇 문제가 아니라 홈페이지 문제입니다. 지금도 이용자 4명 중 1명은 갱신 전 페이지를 봅니다.
(보고용 문서: [고객사_보고_보호한도_판본불일치.md](docs/고객사_보고_보호한도_판본불일치.md) · 배경: [데이터_품질_이슈 Q-2](docs/데이터_품질_이슈.md))
