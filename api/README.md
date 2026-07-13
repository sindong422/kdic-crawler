# API 서버 + 데모 UI

```bash
cd /Users/dyshin/crawling/kdic-crawler
.venv/bin/python -m uvicorn api.main:app --port 8000     # --reload 로 개발
```
브라우저에서 http://localhost:8000 → 채팅 데모.

인덱스가 없으면 시작 시 `RuntimeError` 로 죽는다. 먼저 만든다:
`.venv/bin/python -m rag.index --collection main`

## 엔드포인트

| | |
|---|---|
| `GET /` | 데모 UI (`api/index.html`) |
| `POST /api/chat` | `{question, role?, top_k?, mode?, use_filter?}` → `rag.answer.ask()` 결과 그대로 |
| `GET /api/health` | `{status, chunks, model, llm_provider, llm_available}` |
| `GET /api/businesses` | 안내 가능한 6개 업무 |

```bash
curl -s localhost:8000/api/health
curl -s -X POST localhost:8000/api/chat -H 'Content-Type: application/json' \
  -d '{"question":"모르는 돈이 제 계좌로 잘못 들어왔어요"}'
```

## 역할 되묻기 (핵심 흐름)

역할이 특정 안 되면 `status: "need_role"` + `role_options` 가 온다.
UI 는 그 옵션을 버튼으로 띄우고, 사용자가 고르면 **같은 질문 + `role`** 로 재요청한다.
착오송금은 보낸 사람(신청 대상)과 받은 사람(반환 의무자)의 답이 정반대라 추측하면 안 된다.

## 생성기

기본은 `extractive`(원문 문장만 인용 — 키 불필요, 환각 불가).
생성형으로 바꾸려면 서버 실행 전에:
```bash
export KDIC_LLM=anthropic ANTHROPIC_API_KEY=...   # 또는 openai / ollama
```

## 알아둘 것

- `Retriever` 는 프로세스당 1회 로드(임베딩 모델). 워커를 늘리면 워커마다 올라간다.
- rate limit 분당 30회/IP, 동일 질의 캐시 — 둘 다 프로세스 메모리. 다중 워커면 무의미하다.
- 에러는 500 대신 `{"status":"error","answer":...}` 로 내려간다.
