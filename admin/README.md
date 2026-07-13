# KDIC 관리자 — AI 서비스 · 데이터 파이프라인

운영자가 **데이터를 넣고 · 빼고 · 갱신하고 · 파라미터를 정하는** 화면.
`rag/` 와 `scripts/` 는 그대로 쓴다(읽기 전용). 이 디렉터리는 그 위에 관리 계층만 얹는다.

```bash
cd /Users/dyshin/crawling/kdic-crawler
.venv/bin/python -m uvicorn admin.main:app --port 8001
# → http://127.0.0.1:8001   (포트 8000 은 챗봇 API 가 쓴다)
```

삭제 정합성 자가검사 (운영 데이터를 건드리지 않는다):

```bash
.venv/bin/python -m admin.test_delete
```

---

## 이 화면이 지키는 것

### 1. 적재 대상의 정본은 `scripts/inventory.py` 다

두 곳이 그걸 강제한다.

- `chunker.load_metas()` — 인벤토리에 없는 `meta` 는 청킹에서 **버린다**
- `verify.py` — `페이지 수 == 인벤토리 수` 가 아니면 **FAIL**

그래서 추가·삭제는 인벤토리를 함께 옮겨야 '진짜' 다.

| 인벤토리를 안 건드리면 | 무슨 일이 나나 |
|---|---|
| 삭제 시 남겨 두면 | 다음 `crawler` 실행이 **되살린다**. 그전에 `verify` 가 FAIL 한다 |
| 적재 시 안 넣으면 | 다음 `chunker` 실행이 새 페이지를 고아 meta 로 보고 **버린다** |

`admin/ops.py` 는 `ast` 로 **항목 단위 수술**을 한다. 파일을 재생성하지 않는다 —
판정 근거가 적힌 주석(`dp_protlmts` 의 판본 근거 등)이 날아가면 안 된다.
항목 앞 주석은 전부 **섹션 헤더**(`# === 2. 예금보험금 안내 ===`)라 뒤따르는 다른 항목의 것이므로
삭제 시 건드리지 않는다. 관리자 UI 가 스스로 붙인 마커만 함께 지운다.

### 2. 삭제는 흩어진 것을 **전부** 지워야 정합이 맞는다

`DELETE /api/pages/{id}` 가 지우는 것:

```
벡터 (data/index/main/vectors.npy)   ← Store.delete_pages()
인덱스 청크 (index/main/chunks.jsonl)
data/chunks.jsonl · data/corpus.jsonl
data/meta|text|raw_html/<id>.*
data/att_text|attachments/<id>/
scripts/inventory.py 의 항목
```

하나라도 빠지면 **조용히** 깨진다.

- 청크만 지우고 벡터를 안 지우면 → 지워진 청크가 검색에 뜬다
- 벡터를 지웠는데 **행 정렬이 어긋나면** → 남은 청크가 남의 벡터를 쓴다.
  개수만 세는 검사로는 **절대 못 잡는다**. `test_delete.py` 가 청크마다 고유 벡터를 박아 대조한다.

삭제 후 `len(store) == chunks.jsonl 행수 == 벡터 행수` 를 실제로 확인해 응답에 담는다(`integrity.ok`).

### 3. 파괴적 작업은 되돌릴 수 있다

삭제·적재·판본채택 **전에** `data/backup/<timestamp>/` 로 백업한다
(chunks · corpus · inventory · index · 해당 페이지 파일).

```
GET  /api/backups            백업 목록
POST /api/restore/{stamp}    되돌리기
```

---

## 운영 가이드

### 데이터 추가

1. **처리 결과 미리보기** 탭 → URL · 업무 · 하위분류 · 제목 · summary 입력 → **미리보기**
   - 디스크에 **아무것도 쓰지 않는다.** 운영과 **같은 함수**(`crawler.render` / `chunker.split`)를 쓴다 —
     미리보기 전용 파서를 따로 두면 "미리보기는 멀쩡한데 적재하면 다르다" 가 된다.
2. 경고를 확인한다. `FAIL` 이 하나라도 있으면 적재 버튼이 안 열린다.

   | 경고 | 뜻 |
   |---|---|
   | `FAIL` 판본 흔들림 | 같은 URL 을 두 번 받았는데 본문이 다르다 → `expect` 를 정해야 한다 |
   | `FAIL` 로그인 전용 / 본문 100자 미만 | 정적 크롤 대상이 아니다 |
   | `FAIL` page_id 중복 / 청크 0개 / 주민번호 | 적재하면 안 된다 |
   | `WARN` summary 없음 | `verify` 의 "모든 페이지에 summary 존재" 가 FAIL 한다 |
   | `WARN` 업무명이 6개 밖 | 계층 필터·라우팅이 모르는 업무는 검색에서 영영 안 걸린다 |
   | `WARN` 옛 보호한도 단언 | `time_caveat` 이 자동 부착된다 |

3. 잘못 잘린 청크가 없는지 **눈으로** 본다 → **적재**
   `inventory 추가 → crawler --force → (첨부 있으면) fetch_attachments·extract_att_text → chunker → 인덱스 upsert`
   중간에 깨지면 인벤토리 항목을 **되돌린다**(반쯤 등록된 페이지는 chunker·verify 를 둘 다 깨뜨린다).

> 첨부가 **0개인 페이지**는 첨부 단계를 건너뛴다. `fetch_attachments.py` 는 페이지 지정 인자가 없어
> 전 페이지의 첨부를 다시 내려받고 meta 59개를 전부 다시 쓴다 — 첨부 없는 페이지 하나 넣자고 돌릴 일이 아니다.

### 데이터 삭제

**데이터 관리** 탭 → 페이지 행의 `삭제`.
백업 → 벡터·청크·corpus·meta·원문·첨부·인벤토리 동시 삭제 → 정합성 확인 결과를 보여 준다.

### 변경 관리 — 사이트의 모든 변경 유형

**변경 관리** 탭 하나가 여섯 가지를 다 받는다. 하나라도 빠지면 챗봇이 낡은 답을 한다.

| 변경 | 탐지 | 대응 |
|---|---|---|
| 페이지 **신규** | `신규 페이지 탐색` (check --new) / ① 미수집 목록 | ① 행의 **미리보기** → 확인 → **적재** |
| 페이지 **수정** | `페이지 변경 확인` (check) → `CHANGED` | ② **반영 (apply)** |
| 페이지 **삭제** | `페이지 변경 확인` → `GONE` | ③ **확인 후 삭제** (확인 모달 필수) |
| **동적표·FAQ·영상·첨부** 변경 | `자산까지 확인` (check --assets) | ⑥ 행수 변화 확인 → **반영 (apply)** |
| **레이아웃** 변경 | `BROKEN` (본문 컨테이너 없음) | ④ `probe_structure.py <id>` 로 셀렉터 확인 → 인벤토리에 `body_selector` |
| **판본 흔들림** | `FLAKY` | ⑤ 판본 diff → **채택** (expect 고정) |

탐지 버튼 셋 — 비용이 다르다.

```
페이지 변경 확인   check              본문 해시만 비교. 싸다. 자주 돌린다
자산까지 확인      check --assets     동적표(300 POST)·FAQ·영상을 다시 받아 비교. 느리다 (수 분)
신규 페이지 탐색   check --new        사이트 메뉴 대비 미수집 페이지
```

변경 감지 키는 **본문 텍스트 해시(`content_sha1`)** 다.
원본 HTML 해시(`raw_sha1`)로 비교하면 안 된다 — HTML 에 `?ver=20260712122032` 같은 요청 시각이 박혀 있어
내용이 같아도 매번 CHANGED 가 뜬다.

**자산은 본문 해시로 절대 못 잡는다.** 지급대행점이 2,148 → 2,153곳이 되어도, FAQ 가 늘어도, 영상이 바뀌어도
페이지 본문은 그대로다 — 그 데이터는 본문이 아니라 별도 파일(`data/dyn|faq|media/*.jsonl`)에 있다.
그래서 `--assets` 는 **재수집해야만** 알 수 있고, 그래서 느리다.

#### ③ GONE — 사라진 페이지는 자동으로 지우지 않는다

이 사이트는 없는 페이지에 **404 를 안 준다. HTTP 200 + `<title>오류 | KDIC 예금보험공사</title>`** 를 준다(soft 404, 실측).
상태코드만 보면 삭제된 페이지를 영영 못 잡으므로 `crawler.render` 가 제목으로 판정해 `PageGone` 을 던진다.

**그런데 점검·장애 중에도 같은 화면이 나온다.** 그래서 기계가 지우지 않는다.

```
POST /api/pages/{id}/confirm-gone   {"confirm": true}
```

두 겹을 요구한다 — (1) `check` 가 **GONE 으로 찍은 페이지**여야 하고, (2) `confirm: true` 여야 한다.
둘 중 하나라도 없으면 **400**. UI 는 그 위에 확인 모달을 더 씌우고
*"사이트 장애일 수도 있습니다. 며칠 뒤 다시 확인하는 것을 권장합니다"* 를 띄운다.
삭제 자체는 `ops.delete_page()` — 백업 → 청크·벡터·corpus·meta·원문·첨부·인벤토리 동시 삭제 → 정합성 확인.

#### apply 뒤 인덱스

`update_pipeline.apply` 가 재크롤 → 재청킹 → **`rag.index` 재구축** → `snapshot` 까지 한다.
관리자는 끝난 뒤 **캐시를 버리고 정합을 확인**한다(`len(store) == chunks.jsonl 행수 == 벡터 행수`).
어긋나면 로그가 `reindex` 를 실행하라고 말한다. 대시보드의 `in_sync` 가 이 상태를 항상 감시한다.

### FLAKY — 판본이 갈리는 페이지

이 사이트는 **같은 URL 로 판본 2종을 번갈아 서빙한다**(실측).
`dp_protlmts`(예금보호한도)를 새 세션으로 12회 받으면 3회가 갱신 전 각주("5천만원 이하 예금자는…"),
9회가 현행("1억원 이하 예금자는…")을 준다.
**한 번만 받고 판정하면 재수집이 틀린 예금보호한도를 덮어쓴다.**

`check` 는 3회 재확인해 갈리면 `FLAKY` 로 찍고 **자동 재수집에서 제외**하며,
관측된 판본을 `data/variants/<page_id>_<hash8>.txt` 에 전부 남긴다.

관리자 화면은 두 판본을 **diff 로 나란히** 보여주고 **사람이 채택**하게 한다.
해시만 보여주면 사람이 못 고른다 — 어느 줄이 다른지를 봐야 고를 수 있다.

채택하면 그 판본에만 있는 문장이 인벤토리의 `expect` 로 박히고,
크롤러(`render_stable`)는 **그 문자열이 든 판본만** 받아들인다(옛 판본을 받으면 다시 받는다).

> **다수결로 정하지 않는다.** 옛 캐시 노드가 다수일 수도 있다. 다수 ≠ 정답이다.
> 기계가 정할 일이 아니라서 사람에게 diff 를 보여 주는 것이다.

### 파라미터 반영

**파라미터는 반영 비용이 다른 두 종류다.** 화면이 이 둘을 갈라 놓는다.

#### 검색 시점 — Top-K · mode(hybrid/dense/bm25) · rrf_k · 계층필터

인덱스를 안 건드린다 → **운영 인덱스에 그대로 질의**. 즉시 비교된다.
바꾸려면 API 호출 파라미터만 바꾸면 끝이다(재적재 없음).

#### 적재 시점 — Chunk Size · overlap · 임베딩 모델

바꾸면 **전체 재청킹·재적재**(3,662청크)가 필요하다. 그래서 소량만 별도 컬렉션에 재적재해 비교한다.

소량 비교에는 함정이 둘 있고, 둘 다 처리한다.

1. **소량 컬렉션은 방해 문서가 적어 Recall 이 부풀려진다.**
   → 적재 시점 파라미터를 비교할 때는 **양쪽 다** 같은 페이지 집합의 소량 컬렉션(`test_a` / `test_b`)으로 만든다.
   한쪽만 소량, 다른 쪽은 전체 `main` 이면 크기가 달라 비교가 성립하지 않는다.

2. **정답 페이지만 모으면 아무거나 찍어도 맞는다.**
   → **Hard Negative**: 타 업무의 '유사 문구' 페이지를 **원본 업무 분포대로** 섞는다.
   유사도는 *어느* 페이지를 뽑을지를 정하고, 원본 분포는 *몇 개를* 뽑을지를 정한다.
   (유사도만 보고 뽑으면 한 업무가 negative 를 다 차지해 계층 필터 효과가 왜곡된다)

**그래서 소량이 전체를 재현하는가 — 추측하지 않고 잰다.**
`main` 과 **똑같은 파라미터**로 소량 컬렉션(`test_base`)을 하나 더 만들고,
같은 질문을 (a) `test_base` (b) 전체 `main` 에 던져 비교한다. 차이는 '컬렉션 크기' 하나뿐이다.

- **일치율** — hit/miss 가 같은 질문의 비율
- **상관** — 질문별 역순위(RR)의 Pearson 상관

일치율 ≥ 0.85 이고 상관 ≥ 0.7 이면 `reproducible: true` — A/B 결론을 전체 반영에 써도 된다.
낮으면 화면이 **"지금 A/B 결론을 전체에 적용하면 안 된다"** 고 말한다(Hard Negative 나 질문 수를 늘려 다시 재라).

실측(질문 12건 · 정답 10페이지 + Hard Negative 8페이지 · 439청크):
일치율 **91.7%**, RR 상관 **0.812** → 재현 가능.
소량 MRR 0.892 vs 전체 0.792 — 소량이 부풀려지지만 **순위 관계는 보존된다**. 그래서 A/B 비교가 성립한다.

**반영 결정 시** 전체를 다시 만든다:

```bash
.venv/bin/python -m rag.index          # main 컬렉션 전체 재구축
```

> 조회표(`record`) 청크는 크기 기반 청킹 대상이 아닌데(1행=1청크) 2,797개나 된다.
> 소량 컬렉션에 통째로 넣으면 '소량' 이 아니게 되므로 페이지당 100개로 균등 샘플링한다
> (`paramlab.MAX_RECORDS_PER_PAGE`). 이 단순화가 대표성을 깨는지는 **재현성 검증이 실측해서 알려 준다.**

---

## API

| | |
|---|---|
| `GET /api/stats` | 페이지·청크 분포, 인덱스 상태(`in_sync`), 최근 verify/coverage |
| `GET /api/pages` | 업무 필터 · 검색 · 페이징 |
| `GET /api/pages/{id}` | meta + 원문 + 그 페이지의 청크들 + 판본 |
| `GET /api/chunks` | 업무 · source_type · page_id · 텍스트 검색 · 페이징 |
| `DELETE /api/pages/{id}` | 삭제 (정합성 확인 결과 포함) |
| `POST /api/preview` | 신규 URL 파싱→청킹 미리보기 (**적재 안 함**) |
| `POST /api/ingest` | 실제 적재 |
| `POST /api/search-test` | `{question, params_a, params_b}` → 두 조합 나란히 |
| `POST /api/eval-compare` | `{params_a, params_b, limit, neg_pages}` → 품질 비교 + 재현성 검증 |
| `GET /api/changes` | check 결과 — `{pages, assets, flaky, gone, broken}` + 항목별 상세 (자산은 행수 변화) |
| `GET /api/coverage/missing` | 미수집 페이지 `[{url, title, breadcrumb, chars}]` — **느리다(수십 초~수 분)** |
| `POST /api/pages/{id}/confirm-gone` | `{"confirm": true}` → GONE 페이지 삭제. GONE 이 아니거나 confirm 없으면 **400** |
| `POST /api/pipeline/{action}` | `snapshot`\|`check`\|`check_assets`\|`check_new`\|`apply`\|`reindex`\|`verify`\|`coverage`\|`fidelity`\|`testset` (백그라운드) |
| `GET /api/pipeline/status` | 진행중/완료/실패 + 로그 tail |
| `GET /api/variants/{id}` | 판본 목록 + 두 판본 diff + 판본별 고유 문장 |
| `POST /api/variants/{id}/adopt` | `{hash8}` → 채택 (inventory 의 `expect` 갱신) |
| `GET /api/backups` · `POST /api/restore/{stamp}` | 되돌리기 |

## 파일

```
admin/main.py        FastAPI 엔드포인트 + 파이프라인 러너
admin/ops.py         삭제·미리보기·적재·인벤토리 수술·판본 채택·백업/복구
admin/paramlab.py    검색/적재 시점 A/B · Hard Negative · 재현성 검증
admin/index.html     단일 HTML UI (탭 5개, 외부 CDN 없음)
admin/test_delete.py 삭제 정합성 자가검사 (샌드박스)
```

## 자동 탐지 스케줄

"관리자 트리거"의 실패 모드는 **아무도 버튼을 안 눌러 변경이 몇 주씩 방치되는 것**입니다.

변경 관리 탭에서 스케줄을 켜면 check 가 주기적으로 돕니다 (6h / 12h / 24h / 주 1회).
변경이 발견되면 목록에 쌓이고 상단에 "확인 필요" 배지가 뜹니다.

**apply(반영)는 스케줄할 수 없습니다** — API 가 400 으로 거부합니다.
FLAKY(판본 흔들림)·GONE(페이지 소멸) 같은 사람-판단 사안을 기계가 결정하면 안 되기 때문입니다.

권장 운용: `check` 24시간마다 (18초) + `check --assets` 주 1회 (수 분, 프로브 사각지대 보완).
설정은 `data/schedule.json` 에 저장됩니다.
