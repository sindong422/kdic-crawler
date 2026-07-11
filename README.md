# KDIC 예솜24 RAG 데이터 파이프라인 — 청사진 (6개 업무 전량)

6개 업무 36페이지 전량 수집·검증 완료. 팀 실습의 참조 구현이다.

예금보험공사 공개 웹페이지를 결정론적으로 텍스트화하고, 계층 검색용 메타데이터를 태깅해
RAG 적재 단계로 넘긴다. HTML→텍스트 변환에 LLM을 쓰지 않는다(원문 보존).

> **다른 업무(기능 1·4·5·6) 담당 팀원**: 이 파이프라인으로 자기 업무를 수집하는 방법은
> [docs/팀원_온보딩_가이드.md](docs/팀원_온보딩_가이드.md)를 따라가면 된다.
> 환경 설정부터 inventory 등록, 수집, 검증, 평가셋 작성까지 단계별 명령어와 예상 출력이 있다.

## 현재 상태

| 지표 | 값 |
|---|---|
| 수집 페이지 | **36** (6개 업무 전량) — 전 페이지 적재·요약 태깅 |
| FAQ 게시판 | 5곳 65건 수집 (D5 확정 2026-07-11) → 중복 제거 후 고유 58건 |
| 첨부파일 | 10 다운로드 · 5 텍스트 추출 (HWP·PDF 중복 제거) |
| 청크 | **709** (본문 246 / 첨부 337 / 안내 22 / 조회레코드 45 / FAQ 58 / 검색화면 1) |
| 평가 Q&A | **281건** (큐레이션 231 + FAQ 50), 근거검증 **100%** · 역할 축 검증 99건 |
| E2E 검증 | **PASS 22 / WARN 1 / FAIL 0** (WARN 은 원본 콘텐츠 문제 — 아래 공유사항 1) |
| 원문 충실도 검수 | 안정성 8/8 · 무오염 0건 · 무누락(크롬만 제거) · 첨부 재다운로드 10/10 일치 |
| RAG 적합성 | 계층 필터 ON R@3 80.4% vs OFF 66.2% · 타 업무 혼입 24.9% · Evidence 무결성 281/281 |

## 설치

```bash
python3 -m venv .venv
.venv/bin/pip install requests beautifulsoup4 lxml
npm install kordoc          # 저장소 상위 디렉터리에 설치 (Node 18+)
```

## 재현 실행 순서

```bash
cd scripts
../.venv/bin/python check_robots.py         # 0. robots.txt 준수 확인
../.venv/bin/python probe_structure.py      # 1. 페이지 구조 실측 (파서 설계 전)
../.venv/bin/python crawler.py              # 2. 크롤 + 결정론적 HTML→텍스트
../.venv/bin/python fetch_attachments.py    # 3. 첨부 다운로드 (매직넘버 검증)
../.venv/bin/python extract_att_text.py     # 4. 첨부 텍스트 추출 (kordoc)
../.venv/bin/python faq_crawler.py faq_nramt faq_msdr faq_top10 faq_lblt faq_cncm  # 4.5 FAQ 게시판
../.venv/bin/python fetch_dyntable.py        # 4.6 동적 조회표 (지급대상 금융회사 45행)
../.venv/bin/python chunker.py              # 5. 청킹 + 코퍼스 (FAQ 자동 합류·중복 제거)
../.venv/bin/python testset_build.py        # 6. 평가 Q&A 근거검증
../.venv/bin/python update_pipeline.py snapshot   # 7. 갱신 baseline
../.venv/bin/python verify.py               # 8. end-to-end 점검
../.venv/bin/python fidelity_check.py       # 9. 원문 충실도 검수 (라이브 대조; --attachments 로 첨부까지)
../.venv/bin/python rag_probe.py            # 10. RAG 검색 시뮬레이션 (Recall@k, 필터 효과, evidence 무결성)
```

`crawler.py` 는 resume 가능하다 — `meta/<id>.json` 이 있으면 건너뛴다. 재수집은 `--force`.

## 갱신 반영

```bash
../.venv/bin/python update_pipeline.py check     # 변경분 탐지 (content_sha1 비교)
../.venv/bin/python update_pipeline.py apply     # 변경분만 재크롤 + 재청킹
../.venv/bin/python update_pipeline.py snapshot  # baseline 재설정
```

## 산출물

| 산출물 | 위치 |
|---|---|
| 업무별 검색 범위 정의서 | [docs/검색범위_정의서.md](docs/검색범위_정의서.md) |
| 수집 코퍼스 (원본 HTML + 텍스트 변환본) | `data/raw_html/` · `data/text/` · `data/corpus.jsonl` |
| 메타데이터 스키마 정의서 + 페이지별 메타데이터 | [docs/메타데이터_스키마_정의서.md](docs/메타데이터_스키마_정의서.md) · `data/meta/` |
| 평가용 질의-답변 테스트셋 | `data/testset.jsonl` (65건) |
| 데이터 파이프라인 코드 | `scripts/` |
| 갱신 반영 프로토타입 + 동작 데모 | `scripts/update_pipeline.py` · [docs/갱신_파이프라인_데모.md](docs/갱신_파이프라인_데모.md) |
| 작업 방법 보고서 | [docs/작업_방법_보고서.md](docs/작업_방법_보고서.md) |
| 데이터 품질 이슈 (고객사 확인 필요) | [docs/데이터_품질_이슈.md](docs/데이터_품질_이슈.md) |
| RAG 적합성 점검 (검색·응답 시뮬레이션) | [docs/RAG_적합성_점검.md](docs/RAG_적합성_점검.md) · `scripts/rag_probe.py` |

## 팀에 공유할 것

1. **보호한도가 페이지별로 다른 건 오류가 아니라 신·구 사고의 적용 한도 차이다** (법령 확인 완료).
   경과규정상 2025.9.1 이후 보험사고는 1억원, 그 이전 사고(기존 파산건 전부)는 5천만원 —
   `uc_heir`(상속 미수령금)의 "5천만원"은 그 페이지가 다루는 옛 파산 사건 기준으로 정확하다.
   다만 RAG 가 질의 맥락(사고 시점) 구분 없이 두 수치를 섞어 답할 위험이 있어, 보호한도 답변에
   시점 단서를 붙이는 설계가 필요하다 (상세: 데이터_품질_이슈 Q-1).
2. **`div.location` 은 브레드크럼이 아니다.** 모든 페이지에서 같은 메가메뉴를 반환한다.
   www 는 `<title>`, fins 는 인벤토리를 계층 정본으로 써야 한다. 다른 업무도 동일할 것.
3. **첨부 다운로드 엔드포인트는 호스트별로 다르다.** `www → /cm/file/downloadFile.do`,
   `fins → /api/cm/file/downloadFile.do`.
4. **`ms_expln` 은 매달 CHANGED 로 뜬다** — 월별 공시이율 문구 때문이며 오탐이 아니다.

## 디렉터리

```
scripts/   inventory · check_robots · probe_structure · crawler
           fetch_attachments · extract_att_text · faq_crawler · fetch_dyntable · chunker
           testset_build · update_pipeline · verify · fidelity_check · rag_probe
data/      raw_html/ text/ meta/ attachments/ att_text/ faq/ dyn/(조회표 레코드)
           corpus.jsonl chunks.jsonl testset.jsonl testset_curated.json(평가셋 빌드 입력)
           snapshot.json changed.json(check 산출·apply 입력)
docs/      검색범위 정의서 · 메타데이터 스키마 · 갱신 데모 · 작업 방법 보고서 · 데이터 품질 이슈
```

추가 과제(웹 데이터 EDA·FAQ 500건 확장)는 필수 범위가 아니어서 미수행 — 상세는 작업_방법_보고서 참조.
