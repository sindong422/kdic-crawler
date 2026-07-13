"""KDIC RAG 챗봇 API — FastAPI.

  GET  /               데모 UI (api/index.html)
  POST /api/chat       질의 → rag.answer.ask() 결과 그대로
  GET  /api/health     인덱스·모델·LLM 상태
  GET  /api/businesses 안내 가능한 6개 업무

실행: .venv/bin/python -m uvicorn api.main:app --port 8000
"""
import time
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from rag import llm
from rag.answer import ask
from rag.retrieve import Retriever
from rag.route import BUSINESSES

HTML = Path(__file__).parent / "index.html"

# 임베딩 모델을 매 요청마다 올리면 질의당 수 초가 날아간다. 프로세스당 1회.
RETR = Retriever()

app = FastAPI(title="KDIC RAG 챗봇")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

RATE_LIMIT = 30                     # 분당 IP별 허용 질의 수
_hits = {}                          # ponytail: 메모리 카운터. 워커 늘리면 Redis 로.
_cache = {}                         # ponytail: 무제한 dict. 질의 종류가 만 단위면 LRU 로.


def _rate_ok(ip):
    now = time.time()
    q = [t for t in _hits.get(ip, []) if now - t < 60]
    q.append(now)
    _hits[ip] = q
    return len(q) <= RATE_LIMIT


class Chat(BaseModel):
    question: str
    role: Optional[str] = None
    top_k: int = 5
    mode: str = "hybrid"
    use_filter: bool = True


@app.get("/")
def ui():
    return FileResponse(HTML)


@app.get("/api/health")
def health():
    return {"status": "ok", "chunks": len(RETR.store), "model": RETR.model,
            "llm_provider": llm.PROVIDER, "llm_available": llm.available()}


@app.get("/api/businesses")
def businesses():
    return {"businesses": BUSINESSES}


@app.post("/api/chat")
def chat(body: Chat, request: Request):
    q = body.question.strip()
    if not q:
        return JSONResponse({"status": "error", "answer": "질문을 입력해 주세요."}, 400)

    ip = request.client.host if request.client else "?"
    if not _rate_ok(ip):
        return JSONResponse(
            {"status": "error", "answer": f"요청이 너무 잦습니다. 분당 {RATE_LIMIT}회까지 가능합니다."}, 429)

    key = (q, body.role, body.top_k, body.mode, body.use_filter)
    if key in _cache:
        return _cache[key]
    try:
        out = ask(RETR, q, top_k=body.top_k, mode=body.mode,
                  force_role=body.role, use_filter=body.use_filter)
    except Exception as e:      # 검색·생성 실패를 500 스택트레이스로 흘리지 않는다
        return JSONResponse({"status": "error", "answer": f"처리 중 오류가 발생했습니다: {e}"}, 200)
    _cache[key] = out
    return out
