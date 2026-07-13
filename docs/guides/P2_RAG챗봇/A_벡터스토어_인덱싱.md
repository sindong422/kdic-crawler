# A. 벡터스토어와 인덱싱 — 3,662개 청크를 검색 가능한 상태로 만들기

실전프로젝트2 · A 담당자 문서

> **표기 규칙**
> - `[검증됨]` — P1에서 실제로 만들고 측정한 것.
> - `[제안]` — 설계 선택지입니다. 바꿔도 됩니다.
>
> **참조 구현이 완성되어 있습니다** — `rag/`(엔진) · `api/`(챗봇 API+UI). 실측: Hybrid+필터 R@3 78.3% · 근거청크 69.3% · 역할 축 6/6 · 근거성 100%. 이 문서는 그 구현을 이해하고 직접 재현·개선하기 위한 가이드입니다. 수치·스키마가 어긋나면 **코드와 `docs/성능_리포트.md` 가 정본**입니다.
>
> 이 문서에서 임베딩 모델 선택, 벡터 DB 선택은 **전부 `[제안]`입니다.**
> 실제로 재보고 바꾸세요. 다만 **payload 스키마만은 바꾸지 마세요** — B·C·D·E가 전부 여기에 의존합니다.

---

## 무엇을 만드나

`data/chunks.jsonl`(710개)를 벡터스토어에 적재하고, **메타 필드를 하나도 잃지 않은 채로**
B 담당자가 필터링 검색을 할 수 있는 상태로 넘깁니다.

만드는 것 4개:
1. **임베딩 파이프라인** — 청크 `text` → 벡터
2. **벡터스토어 컬렉션** — 벡터 + payload(메타 필드 전부)
3. **parent 저장소** — `corpus.jsonl` 59페이지. `parent_doc_id`로 조회 가능하게.
4. **재적재 인터페이스** — 데이터가 갱신되면 다시 넣는 함수. **P3의 갱신 트리거가 이걸 호출합니다.**

이 문서에서 안 하는 것: 검색 로직(B), 리랭킹(B), 라우팅(C).
A는 "**넣는 것**"까지입니다. 꺼내는 건 B입니다.

---

## 왜 이렇게 하나 (근거)

### payload를 보존해야 하는 이유 — 없으면 프로젝트가 안 굴러갑니다 `[검증됨]`

벡터스토어에 텍스트와 벡터만 넣고 메타를 버리면 **아래가 전부 불가능해집니다.**

| 잃는 필드 | 안 되는 것 | 얼마나 심각한가 |
|---|---|---|
| `business_function` | 업무 필터링 | **Recall@3이 75.1% → 63.5%로 떨어집니다.** top-1의 25.4%가 다른 업무 청크가 됩니다. `[검증됨]` |
| `source_url` | 출처 표시 | 답변 원칙 1번이 통째로 불가능. 프로젝트 목표 미달성 |
| `parent_doc_id` | Parent-Child Retrieval | 원문 문맥을 못 붙임 |
| `source_type` | guide/record/video 특수 취급 | 챗봇이 없는 다운로드 링크를 지어냅니다 |
| `time_caveat` | 시점 경고 | "보호한도 5천만원입니다" 오답이 그대로 나갑니다 |
| `media_url` | 영상 출처 | STT 청크를 원문인 척 인용하게 됩니다 |
| `is_verbatim` | 원문 여부 구분 | 위와 동일 |

**payload 보존은 A의 존재 이유입니다.** 다른 건 다 바꿔도 이건 안 됩니다.

### 왜 하이브리드를 전제로 설계하나 `[검증됨 → 제안]`

BM25(단어 + 한글 문자 bigram)만으로 필터 ON 상태에서 **Recall@3 = 75.1%**가 나왔습니다.
이건 임베딩도 LLM도 없는 하한선입니다.

즉 **dense 벡터만 쓰는 설계는 위험합니다.** BM25가 이미 80%를 잡는데,
dense가 그걸 못 넘길 수도 있습니다. 특히 이 도메인은:
- 고유명사가 많습니다 (`토마토2저축은행`, `KR&C`, `1588-0037`)
- 정확한 수치가 답입니다 (`1년`, `5천만원`, `70~90%`)

고유명사·수치 매칭은 **BM25(sparse)가 dense보다 잘합니다.**
그래서 A는 **sparse 벡터도 같이 저장할 수 있는 구조**로 만들어야 합니다. → B가 RRF로 합칩니다.

---

## 설계 결정과 선택지

### 결정 1: 벡터 DB — Qdrant `[제안]`

| 후보 | 장점 | 단점 |
|---|---|---|
| **Qdrant** | payload 필터링이 1급 시민. sparse+dense 하이브리드 네이티브 지원. 로컬 Docker 한 줄 | 학습 곡선 약간 |
| Chroma | 제일 쉬움. 파일 하나 | sparse 벡터 미지원 → 하이브리드를 직접 짜야 함 |
| FAISS | 빠름 | 메타 필터링이 없음. **`business_function` 필터를 직접 구현해야 함** |
| pgvector | 이미 Postgres 쓰면 좋음 | 우리는 안 씁니다 |

**Qdrant를 추천합니다.** 이유는 딱 하나 — **payload 필터링과 sparse 벡터를 둘 다 기본 제공**합니다.
우리 프로젝트의 핵심 요구사항 두 개가 정확히 그겁니다.

> 3,662개 청크는 **아주 작습니다.** 성능 걱정할 규모가 아닙니다.
> 인메모리 모드로도 충분히 돌아갑니다. DB 선택에 시간 쓰지 마세요.

```python
# ponytail: 710 chunks. 인메모리로 시작하고, 영속화가 필요해지면 그때 Docker.
from qdrant_client import QdrantClient
client = QdrantClient(":memory:")   # 개발용
# client = QdrantClient(url="http://localhost:6333")  # 팀 공유용
```

### 결정 2: 임베딩 모델 `[제안 — 반드시 재보세요]`

한국어 모델을 골라야 합니다. 다국어 모델의 한국어 성능은 편차가 큽니다.

**선택 기준 (이 순서로 보세요):**
1. **한국어 검색(retrieval) 태스크**에 학습됐는가 — 문장 유사도(STS)용 모델과 다릅니다
2. 최대 시퀀스 길이가 우리 청크를 담는가 — `char_count` 분포를 먼저 보세요
3. 로컬에서 돌릴 수 있는가 / API 비용이 감당되는가

**후보 (전부 `[제안]`, 실측 필요):**

| 후보 | 성격 | 봐야 할 것 |
|---|---|---|
| `BAAI/bge-m3` | 다국어. **dense + sparse + multi-vector를 한 모델이 다 냄** | 하이브리드를 한 모델로 해결. 우리 구조와 궁합이 좋습니다 |
| `intfloat/multilingual-e5-large` | 다국어 retrieval | 쿼리에 `query: `, 문서에 `passage: ` 프리픽스 필수. 안 붙이면 성능이 떨어집니다 |
| `dragonkue/BGE-m3-ko` 등 한국어 파인튜닝 | 한국어 특화 | 라이선스·유지보수 상태 확인 |
| OpenAI `text-embedding-3-large` | API | 비용. 재적재할 때마다 돈이 나갑니다 |

**결정 방법 — 추측하지 말고 재세요.** 이미 평가 코드가 있습니다:

```python
# 후보 2~3개를 이 함수 하나로 줄세우면 끝입니다.
for model in candidates:
    index(model)
    print(model, recall_at_k(retrieve_dense_only, testset, k=3))
```

**판정선: 필터 ON에서 dense-only Recall@3이 75.1%(BM25 하한선)에 근접하거나 넘는가.**
크게 밑돈다면 그 모델은 이 도메인에 안 맞는 겁니다. 다음 후보로 가세요.

> 주의: dense-only가 BM25보다 낮아도 **하이브리드로 합치면 둘 다보다 높아지는 게 정상**입니다.
> 서로 다른 걸 잡기 때문입니다. dense-only 점수만 보고 모델을 버리지 마세요.
> 다만 60%대가 나온다면 그 모델은 확실히 문제가 있습니다.

### 결정 3: 무엇을 임베딩할 것인가 `[제안]`

`text`만 넣을지, `title`·`unit_title`을 앞에 붙일지 결정해야 합니다.

```python
def embed_text(chunk: Chunk) -> str:
    # [제안] 헤딩 프리픽스를 붙입니다.
    # 근거: unit_title에 "## 02 대리인이 찾을 경우" 같은 역할 단서가 보존돼 있습니다.
    #       본문만 임베딩하면 이 단서가 검색에 안 잡힙니다.
    return f"{chunk['title']}\n{chunk['unit_title']}\n{chunk['text']}"
```

**이건 A/B 테스트 대상입니다.** 두 버전으로 인덱싱하고 Recall@3을 비교하세요.
특히 **역할 축 질의**(`rag_probe.py` `[RB]`, 현재 3/4)가 개선되는지를 따로 보세요. 헤딩에 역할 단서가 있으니까요.

### 결정 4: payload 스키마 — **이건 고정입니다** `[제안이지만 바꾸지 마세요]`

```python
# A → B 인터페이스. 이 스키마가 계약입니다.
payload = {
    # ── 필터링에 쓰는 필드 (인덱스 필수) ──
    "business_function": chunk["business_function"],   # 6개 문자열 중 하나. B의 필수 필터
    "source_type":       chunk["source_type"],         # 7종. D의 특수 취급 분기
    "sub_category":      chunk["sub_category"],

    # ── 출처 표시에 쓰는 필드 ──
    "source_url":        chunk["source_url"],          # D가 답변에 그대로 표시
    "title":             chunk["title"],               # 브레드크럼 구성
    "unit_title":        chunk["unit_title"],          # 브레드크럼 + 역할 단서

    # ── Parent-Child에 쓰는 필드 ──
    "parent_doc_id":     chunk["parent_doc_id"],       # corpus.jsonl의 page_id
    "seq":               chunk["seq"],

    # ── 본문 ──
    "chunk_id":          chunk["chunk_id"],
    "text":              chunk["text"],                # 평가 채점(evidence in text)에 필요
    "char_count":        chunk["char_count"],
    "collected_at":      chunk["collected_at"],        # D가 시점 명시에 사용

    # ── 가드레일에 쓰는 조건부 필드 (없으면 None으로) ──
    "time_caveat":       chunk.get("time_caveat"),     # 있으면 D가 시점 경고
    "media_url":         chunk.get("media_url"),       # video_transcript의 영상 URL
    "is_verbatim":       chunk.get("is_verbatim", True),  # False면 STT 결과
}
```

**`is_verbatim`의 기본값을 `True`로 두세요.** 710개 중 1개만 `False`입니다.
`None`으로 두면 D가 `if not is_verbatim:` 으로 체크할 때 정상 청크까지 경고가 붙습니다.

**필터 인덱스는 `business_function`에 반드시 거세요.** Qdrant는 payload 인덱스를 명시적으로 만듭니다.
안 만들면 필터가 느리게 돌거나(작은 데이터라 티는 안 나겠지만) 동작 방식이 달라집니다.

### 결정 5: corpus.jsonl을 parent 저장소로 `[제안]`

Parent-Child Retrieval을 하려면 **자식으로 검색하고 부모를 꺼내야** 합니다.
부모 36개는 벡터스토어에 넣을 필요가 없습니다. **dict 하나면 됩니다.**

```python
# ponytail: 36개다. DB 필요 없음. 파일 읽어서 dict.
PARENTS: dict[str, dict] = {
    row["page_id"]: row
    for row in (json.loads(l) for l in open("data/corpus.jsonl"))
}

def get_parent(parent_doc_id: str) -> dict | None:
    return PARENTS.get(parent_doc_id)
```

B가 이걸 호출해서 원문 문맥을 동봉합니다. A는 로더만 제공하면 됩니다.

---

## 만드는 순서

### 1단계: 데이터 로드와 검증

```python
def load_chunks(path="data/chunks.jsonl") -> list[Chunk]:
    ...

def validate(chunks: list[Chunk]) -> None:
    """적재 전에 반드시 통과시킬 것."""
    assert len(chunks) == 710
    assert {c["business_function"] for c in chunks} == set(BUSINESS_FUNCTIONS)  # 오타 잡기
    assert all(c["parent_doc_id"] in PARENTS for c in chunks)                   # 고아 청크 잡기
    assert sum(c["source_type"] == "record" for c in chunks) == 45
    assert sum(c["source_type"] == "faq" for c in chunks) == 58
```

→ **검증**: `validate()`가 통과합니다. 실패하면 데이터가 손상된 겁니다. 적재하지 마세요.

### 2단계: 임베딩 모델 후보 2~3개 비교

```python
# 이 루프 한 번이 결정 2를 끝냅니다. 논쟁하지 말고 돌리세요.
for name in ["BAAI/bge-m3", "intfloat/multilingual-e5-large"]:
    build_index(name)
    r3 = recall_at_k(dense_only_retrieve, testset, k=3)
    print(f"{name}: dense-only Recall@3 = {r3:.1%}  (BM25 하한선 75.1%)")
```

→ **검증**: 후보별 Recall@3 숫자가 표로 나옵니다. 이게 임베딩 선택의 근거 자료입니다.

### 3단계: 컬렉션 생성 + 적재

```python
def build_collection(client, name: str, dense_dim: int) -> None:
    """dense + sparse 둘 다 담을 수 있는 컬렉션."""
    ...

def index_chunks(client, chunks: list[Chunk], embedder) -> None:
    """청크를 벡터 + payload로 적재. payload는 위 스키마 그대로."""
    ...
```

→ **검증**: `client.count()` == 710. 임의의 청크 하나를 꺼내 payload에 `time_caveat` 키가 있는지 확인.

### 4단계: 필터 동작 확인 (제일 중요)

```python
def test_filter_isolation():
    """다른 업무 청크가 섞이지 않는가 — P2 구현목표에 명시된 검증 항목."""
    for bf in BUSINESS_FUNCTIONS:
        results = search(query="신청 방법", business_function=bf, k=20)
        assert all(r.payload["business_function"] == bf for r in results), f"{bf}에 타 업무 혼입!"
```

→ **검증**: 6개 업무 전부에서 타 업무 청크가 0건. **이게 통과 안 되면 A는 끝나지 않은 겁니다.**
노션 구현목표에 "타 업무 청크 혼입 차단 검증"이 명시돼 있습니다. 이 테스트가 그 증거입니다.

### 5단계: 재적재 인터페이스 (P3가 호출합니다)

```python
def reindex(chunks_path: str = "data/chunks.jsonl") -> dict:
    """전체 재적재. P1/P3의 갱신 파이프라인이 새 chunks.jsonl을 만들면 이 함수를 호출한다.

    Returns: {"indexed": 710, "collection": "kdic_v2", "elapsed_s": 42.1}
    """
    ...
```

**[제안] 전체 재적재(full rebuild)로 시작하세요.** 증분 갱신(변경분만 upsert)은 만들지 마세요.
3,662개 청크 재임베딩은 몇 분이면 끝납니다. 증분 로직은 "어떤 청크가 바뀌었는가"를 판정해야 하는데,
그 판정 버그가 조용히 오래된 청크를 남깁니다. **그 리스크가 몇 분보다 비쌉니다.**

```
# ponytail: full rebuild. 710개라 몇 분이면 끝난다.
#           증분 upsert는 청크 수가 수만 개가 되면 그때.
```

**무중단이 필요하면** 새 컬렉션에 적재 후 alias를 스왑하세요. 이건 Qdrant 기본 기능입니다.

---

## 미리 아는 함정

- **payload를 안 넣고 나중에 붙이려는 것.** "일단 벡터만 넣고 돌아가는지 보자"로 시작하면
  B가 필터를 못 만들고, D가 출처를 못 붙이고, 결국 다 다시 넣게 됩니다. **처음부터 payload 전부 넣으세요.**
- **`business_function` 문자열 오타.** `"예금보험금 안내"`(공백 있음) vs `"예금자보호제도"`(공백 없음).
  `validate()`의 `set() == set()` 검사가 이걸 잡습니다. 반드시 넣으세요.
- **e5 계열 모델의 프리픽스 누락.** `multilingual-e5-*`는 쿼리에 `query: `, 문서에 `passage: `를 붙여야 합니다.
  안 붙이면 성능이 눈에 띄게 떨어지는데, 원인을 찾기 어렵습니다. 모델 카드를 꼭 읽으세요.
- **쿼리와 문서를 다른 모델/다른 방식으로 임베딩하는 것.** 인덱싱 때 헤딩 프리픽스를 붙였으면
  검색 쿼리 처리도 그 전제 위에 있어야 합니다. **인덱싱 코드와 검색 코드가 같은 `embed()` 함수를 쓰게** 하세요.
- **`is_verbatim`을 payload에서 빠뜨리는 것.** 710개 중 1개뿐이라 없어도 티가 안 납니다.
  그러다 챗봇이 STT 오인식 텍스트를 원문인 것처럼 인용합니다. **조건부 필드도 전부 payload에 넣으세요** (없으면 None).
- **증분 갱신을 미리 만드는 것.** 아무도 요청하지 않았습니다. full rebuild로 충분합니다.
- **벡터 DB 고르는 데 이틀 쓰는 것.** 710개입니다. 리스트에 넣고 코사인 유사도를 돌려도 즉시 끝납니다.
  DB 선택이 이 프로젝트 성패를 가르지 않습니다. **임베딩 모델 실측에 시간을 쓰세요.**

---

## 수용 기준 (체크리스트)

- [ ] `validate()`가 통과한다: 청크 3,662개, `business_function` 집합이 정확히 6개, 고아 청크 0건.
- [ ] 벡터스토어 payload에 **아래 필드가 전부 존재한다** (조건부 필드는 없으면 `None`):
      `business_function`, `parent_doc_id`, `source_url`, `source_type`, `title`, `unit_title`,
      `chunk_id`, `text`, `collected_at`, `time_caveat`, `media_url`, `is_verbatim`
- [ ] `business_function`에 payload 인덱스가 걸려 있고, **필터 검색 시 타 업무 청크가 0건**이다 (6개 업무 전부에서 확인).
- [ ] 임베딩 모델 후보 **2개 이상**의 dense-only Recall@3을 실측한 표가 있다.
      (BM25 하한선 75.1%와 나란히 비교 가능한 형태로)
- [ ] `corpus.jsonl` 36개가 `parent_doc_id`로 조회 가능하다 (`get_parent()` 동작 확인).
- [ ] `reindex()` 함수가 존재하고, 호출하면 전체가 다시 적재된다. 적재 후 count == 710.
- [ ] 인덱싱과 검색이 **같은 `embed()` 함수**를 사용한다 (프리픽스·전처리 불일치 방지).
- [ ] B 담당자가 이 컬렉션으로 `business_function` 필터 검색을 성공시켰다. (A는 여기서 끝납니다.)
