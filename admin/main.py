"""KDIC 관리자 — 데이터 파이프라인 · AI 서비스 관리 (포트 8001).

  GET  /                              관리자 UI (단일 HTML)
  GET  /api/stats                     분포 · 인덱스 상태 · 최근 verify/coverage
  GET  /api/pages                     페이지 목록 (업무 필터 · 검색 · 페이징)
  GET  /api/pages/{page_id}           meta + 원문 + 그 페이지의 청크들
  GET  /api/chunks                    청크 목록 (업무 · source_type · 텍스트 검색 · 페이징)
  DEL  /api/pages/{page_id}           삭제 — 청크·벡터·corpus·meta·인벤토리를 함께
  POST /api/preview                   신규 URL 파싱→청킹 미리보기 (적재 안 함)
  POST /api/ingest                    실제 적재 (인벤토리 → 크롤 → 청킹 → 인덱스 upsert)
  POST /api/search-test               파라미터 조합 A/B 검색 결과
  POST /api/eval-compare              테스트셋 기반 품질 비교 (+ 소량↔전체 재현성 검증)
  GET  /api/changes                   check 결과 — 수정·자산·판본흔들림·사라짐·깨짐
  GET  /api/coverage/missing          미수집 페이지 목록 (신규 페이지 발견의 소스)
  POST /api/pages/{page_id}/confirm-gone   GONE 페이지를 사람이 확인하고 삭제
  POST /api/pipeline/{action}         아래 ACTIONS (백그라운드)
  GET  /api/pipeline/status           진행중/완료/실패 + 로그 tail
  GET  /api/variants/{page_id}        FLAKY 판본 목록 + 두 판본 diff
  POST /api/variants/{page_id}/adopt  판본 채택 (inventory 의 expect 갱신)
  GET  /api/backups · POST /api/restore/{stamp}    파괴적 작업 되돌리기

실행: .venv/bin/python -m uvicorn admin.main:app --port 8001
      (포트 8000 은 챗봇 API 가 쓴다)
"""
import json
import os
import re
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from . import ops, paramlab
from rag.store import Store

import update_pipeline                     # noqa: E402  (ops 가 scripts/ 를 sys.path 에 올린다)

HTML = Path(__file__).parent / "index.html"
STATE = Path(__file__).parent / ".pipeline_state.json"
DATA = ops.DATA
CHANGED = DATA / "changed.json"
SNAPSHOT = DATA / "snapshot.json"

app = FastAPI(title="KDIC 관리자")


# ------------------------------------------------------------------ 캐시
_cache: Dict[str, Any] = {"mtime": None, "chunks": None}


def chunks() -> List[Dict[str, Any]]:
    """chunks.jsonl 은 3,662행 2.8MB. 매 요청마다 읽으면 느리다 → mtime 으로 캐시."""
    f = DATA / "chunks.jsonl"
    mt = f.stat().st_mtime if f.exists() else 0
    if _cache["mtime"] != mt:
        _cache["chunks"] = ops.jsonl(f)
        _cache["mtime"] = mt
    return _cache["chunks"]


def metas() -> Dict[str, Dict[str, Any]]:
    return {p.stem: json.loads(p.read_text(encoding="utf-8"))
            for p in sorted((DATA / "meta").glob("*.json"))}


def _count(rows, key):
    out: Dict[str, int] = {}
    for r in rows:
        out[r[key]] = out.get(r[key], 0) + 1
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


def _page(items, page, size):
    total = len(items)
    lo = (page - 1) * size
    return {"total": total, "page": page, "size": size,
            "pages": (total + size - 1) // size, "items": items[lo:lo + size]}


# ------------------------------------------------------------------ 파이프라인
ACTIONS = {
    "snapshot": ["update_pipeline.py", "snapshot"],
    "check": ["update_pipeline.py", "check"],
    "check_assets": ["update_pipeline.py", "check", "--assets"],   # 동적표·FAQ·영상 재수집 (느리다)
    "check_new": ["update_pipeline.py", "check", "--new"],         # 사이트 메뉴 대비 신규 발견
    "apply": ["update_pipeline.py", "apply"],
    "reindex": ["-m", "rag.index"],            # 스크립트가 아니라 모듈이다 → cwd=ROOT 로 실행
    "verify": ["verify.py"],
    "coverage": ["coverage_check.py"],
    "fidelity": ["fidelity_check.py"],
    "testset": ["testset_build.py"],
}
PIPE: Dict[str, Any] = {"action": None, "status": "idle", "started_at": None,
                        "ended_at": None, "returncode": None, "log": []}
_last: Dict[str, Any] = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
_lock = threading.Lock()


def _save_last():
    STATE.write_text(json.dumps(_last, ensure_ascii=False, indent=2), encoding="utf-8")


def _cmd(action: str):
    """(명령, cwd). 스크립트는 scripts/ 에서, 모듈(-m rag.index)은 ROOT 에서 돌아야 한다."""
    a = ACTIONS[action]
    if a[0] == "-m":
        return [sys.executable] + a, str(ops.ROOT)          # rag 패키지는 ROOT 에서만 import 된다
    return [sys.executable, str(ops.SCRIPTS / a[0])] + a[1:], str(ops.SCRIPTS)


def _sync_check() -> str:
    """인덱스를 건드리는 작업(apply · reindex) 뒤에 캐시를 버리고 정합을 확인한다.

    update_pipeline.apply 가 rag.index 재구축까지 한다(예전엔 재청킹까지만 해서 여기서
    변경 페이지만 재임베딩했다 — 지금 그러면 같은 임베딩을 두 번 돌리는 셈이다).
    남은 일은 캐시 무효화와 "정말 맞았나" 확인뿐이다. 어긋나면 reindex 를 하라고 말한다.
    """
    _cache["mtime"] = None
    paramlab.invalidate("main")
    st = Store("main")
    n_file = len(ops.jsonl(DATA / "chunks.jsonl"))
    if len(st) == n_file == len(st.vecs):
        return f"인덱스 정합 OK — {n_file}청크 / {int(len(st.vecs))}벡터"
    return (f"[경고] 인덱스가 어긋났다 — 인덱스 {len(st)}청크 / {int(len(st.vecs))}벡터 / "
            f"chunks.jsonl {n_file}행. reindex 를 실행하라 (챗봇이 옛 벡터를 검색한다).")


def _run(action: str):
    cmd, cwd = _cmd(action)
    # PYTHONUNBUFFERED: 파이프로 받으면 자식의 print 가 블록 버퍼링돼 끝날 때까지 한 줄도 안 나온다.
    # check --assets 는 수 분을 도는데 그동안 화면이 비어 있으면 멈춘 건지 도는 건지 알 수 없다.
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    try:
        p = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, bufsize=1)
        for line in p.stdout:
            PIPE["log"].append(line.rstrip())
            del PIPE["log"][:-400]
        rc = p.wait()
        if action in ("apply", "reindex") and rc == 0:
            PIPE["log"].append("")
            PIPE["log"].append(_sync_check())
        PIPE["returncode"] = rc
        PIPE["status"] = "done" if rc == 0 else "failed"
    except Exception as e:                     # 스크립트가 죽어도 서버는 살아 있어야 한다
        PIPE["log"].append(f"[오류] {e}")
        PIPE["returncode"] = -1
        PIPE["status"] = "failed"
    PIPE["ended_at"] = datetime.now().isoformat(timespec="seconds")
    _last[action] = {k: PIPE[k] for k in ("status", "started_at", "ended_at", "returncode")}
    _last[action]["log"] = PIPE["log"][-40:]
    _save_last()


# ------------------------------------------------------------------ 요청 모델
class Preview(BaseModel):
    url: str
    business_function: str
    sub_category: str = ""
    title: str = ""
    page_id: Optional[str] = None
    summary: str = ""


class Ingest(Preview):
    note: str = "관리자 UI 추가"
    required: bool = True


class SearchTest(BaseModel):
    question: str
    params_a: Dict[str, Any] = {}
    params_b: Dict[str, Any] = {}
    business_function: Optional[str] = None


class EvalCompare(BaseModel):
    params_a: Dict[str, Any] = {}
    params_b: Dict[str, Any] = {}
    limit: int = 20
    neg_pages: Optional[int] = None


class Adopt(BaseModel):
    hash8: str


class ConfirmGone(BaseModel):
    confirm: bool = False


def _err(e: Exception, code: int = 400):
    return JSONResponse({"error": f"{type(e).__name__}: {e}"}, code)


# ------------------------------------------------------------------ 조회
@app.get("/")
def ui():
    return FileResponse(HTML)


@app.get("/api/stats")
def stats():
    m, cs = metas(), chunks()
    st = Store("main")
    idx_ids = {c["chunk_id"] for c in st.chunks}
    file_ids = {c["chunk_id"] for c in cs}
    return {
        "pages": {
            "total": len(m),
            "ingest": sum(1 for x in m.values() if x["ingest"]),
            "by_business": _count(list(m.values()), "business_function"),
            "by_content_type": _count(list(m.values()), "content_type"),
        },
        "chunks": {
            "total": len(cs),
            "by_business": _count(cs, "business_function"),
            "by_source_type": _count(cs, "source_type"),
            "with_time_caveat": sum(1 for c in cs if c.get("time_caveat")),
        },
        "index": {
            "collection": "main",
            "model": st.meta.get("model"), "dim": st.meta.get("dim"),
            "count": len(st), "vectors": int(len(st.vecs)),
            # 인덱스가 chunks.jsonl 과 어긋나면 챗봇이 지워진·옛 청크를 검색한다
            "in_sync": idx_ids == file_ids and len(st.vecs) == len(st.chunks),
            "missing_in_index": sorted(file_ids - idx_ids)[:5],
            "stale_in_index": sorted(idx_ids - file_ids)[:5],
        },
        "collections": sorted(p.name for p in (DATA / "index").glob("*") if p.is_dir()),
        "inventory": len(ops.inv_entries()),
        "testset": sum(1 for _ in (DATA / "testset.jsonl").open(encoding="utf-8"))
        if (DATA / "testset.jsonl").exists() else 0,
        "variants": sorted({p.stem.rsplit("_", 1)[0]
                            for p in (DATA / "variants").glob("*.txt")})
        if (DATA / "variants").exists() else [],
        "last_runs": _last,
        "backups": ops.backups()[:5],
    }


@app.get("/api/pages")
def pages(business_function: Optional[str] = None, q: Optional[str] = None,
          page: int = 1, size: int = 20):
    cs = chunks()
    n_by_page: Dict[str, int] = {}
    for c in cs:
        n_by_page[c["parent_doc_id"]] = n_by_page.get(c["parent_doc_id"], 0) + 1
    items = []
    for pid, m in metas().items():
        if business_function and m["business_function"] != business_function:
            continue
        if q and q.lower() not in (m["title"] + m["sub_category"] + pid + m["source_url"]).lower():
            continue
        items.append({
            "page_id": pid, "title": m["title"],
            "business_function": m["business_function"], "sub_category": m["sub_category"],
            "source_url": m["source_url"], "content_type": m["content_type"],
            "ingest": m["ingest"], "char_count": m["char_count"],
            "attachments": len(m.get("attachments", [])),
            "chunks": n_by_page.get(pid, 0),
            "collected_at": m["collected_at"],
            "expect": next((e.get("expect") for e in ops.inv_entries() if e["id"] == pid), None),
        })
    items.sort(key=lambda x: (x["business_function"], x["page_id"]))
    return _page(items, page, size)


@app.get("/api/pages/{page_id}")
def page_detail(page_id: str):
    m = metas().get(page_id)
    if not m:
        return JSONResponse({"error": f"없는 page_id: {page_id}"}, 404)
    txt = DATA / "text" / f"{page_id}.txt"
    return {
        "meta": m,
        "text": txt.read_text(encoding="utf-8") if txt.exists() else "",
        "chunks": [c for c in chunks() if c["parent_doc_id"] == page_id],
        "inventory": next((e for e in ops.inv_entries() if e["id"] == page_id), None),
        "variants": sorted(p.stem.split("_")[-1]
                           for p in (DATA / "variants").glob(f"{page_id}_*.txt")),
    }


@app.get("/api/chunks")
def chunk_list(business_function: Optional[str] = None, source_type: Optional[str] = None,
               page_id: Optional[str] = None, q: Optional[str] = None,
               page: int = 1, size: int = 20):
    items = chunks()
    if business_function:
        items = [c for c in items if c["business_function"] == business_function]
    if source_type:
        items = [c for c in items if c["source_type"] == source_type]
    if page_id:
        items = [c for c in items if c["parent_doc_id"] == page_id]
    if q:
        ql = q.lower()
        items = [c for c in items if ql in c["text"].lower() or ql in c["chunk_id"].lower()]
    return _page(items, page, size)


# ------------------------------------------------------------------ 삭제 / 적재
@app.delete("/api/pages/{page_id}")
def delete_page(page_id: str):
    try:
        out = ops.delete_page(page_id)
    except Exception as e:
        return _err(e)
    _cache["mtime"] = None
    paramlab.invalidate()
    return out


@app.post("/api/preview")
def preview(body: Preview):
    try:
        return ops.preview(body.url, body.business_function, body.sub_category,
                           body.title, body.page_id, body.summary)
    except Exception as e:
        return _err(e)


@app.post("/api/ingest")
def ingest(body: Ingest):
    try:
        out = ops.ingest(body.url, body.business_function, body.sub_category, body.title,
                         body.page_id, body.summary, body.note, body.required)
    except Exception as e:
        return _err(e, 500)
    _cache["mtime"] = None
    paramlab.invalidate()
    return out


@app.get("/api/backups")
def backups():
    return {"backups": ops.backups()}


@app.post("/api/restore/{stamp}")
def restore(stamp: str):
    try:
        out = ops.restore(stamp)
    except Exception as e:
        return _err(e)
    _cache["mtime"] = None
    paramlab.invalidate()
    return out


# ------------------------------------------------------------------ 파라미터 테스트
@app.post("/api/search-test")
def search_test(body: SearchTest):
    try:
        return paramlab.search_test(body.question, body.params_a, body.params_b,
                                    body.business_function)
    except Exception as e:
        return _err(e)


@app.post("/api/eval-compare")
def eval_compare(body: EvalCompare):
    try:
        return paramlab.eval_compare(body.params_a, body.params_b, body.limit, body.neg_pages)
    except Exception as e:
        return _err(e, 500)


# ------------------------------------------------------------------ 파이프라인
@app.post("/api/pipeline/{action}")
def pipeline(action: str):
    if action not in ACTIONS:
        return JSONResponse({"error": f"알 수 없는 action: {action}"}, 400)
    with _lock:
        if PIPE["status"] == "running":
            return JSONResponse({"error": f"{PIPE['action']} 실행 중입니다"}, 409)
        PIPE.update({"action": action, "status": "running", "returncode": None,
                     "started_at": datetime.now().isoformat(timespec="seconds"),
                     "ended_at": None, "log": [f"$ python {' '.join(ACTIONS[action])}"]})
    threading.Thread(target=_run, args=(action,), daemon=True).start()
    return {"action": action, "status": "running"}


@app.get("/api/pipeline/status")
def pipeline_status(tail: int = 80):
    return {**{k: v for k, v in PIPE.items() if k != "log"},
            "log": PIPE["log"][-tail:], "last_runs": _last}


# ------------------------------------------------------------------ 변경 관리
# check 가 남기는 data/changed.json 은 **객체**다 (예전엔 페이지 배열이었다).
#   {pages: 재수집 대상, assets: 바뀐 자산, flaky: 판본이 갈림,
#    gone: 사이트에서 사라짐(자동 삭제 안 함), broken: 본문 컨테이너 없음(사람이 봐야 함)}
CHG_KEYS = ("pages", "assets", "flaky", "gone", "broken")
ASSET_LABEL = {"dyn": "동적 조회표", "faq": "FAQ", "media": "영상 자막", "att": "첨부"}


def _changed() -> Dict[str, List[str]]:
    st: Any = json.loads(CHANGED.read_text(encoding="utf-8")) if CHANGED.exists() else {}
    if isinstance(st, list):                       # 옛 포맷(배열) — 페이지 목록뿐이었다
        st = {"pages": st}
    return {k: list(st.get(k) or []) for k in CHG_KEYS}


@app.get("/api/changes")
def changes():
    """check 결과. changed.json 이 없으면 빈 결과 (아직 안 돌렸다는 뜻이지 '변경 없음' 이 아니다)."""
    st = _changed()
    m = metas()
    inv = {e["id"]: e for e in ops.inv_entries()}

    def info(pid: str) -> Dict[str, Any]:
        d, e = m.get(pid, {}), inv.get(pid, {})
        return {"page_id": pid,
                "title": d.get("title") or e.get("title") or "",
                "url": d.get("source_url") or e.get("url") or ""}

    snap = json.loads(SNAPSHOT.read_text(encoding="utf-8")) if SNAPSHOT.exists() else {}
    old = snap.get("assets", {})
    now = update_pipeline.asset_hashes()           # 지금 디스크에 있는 자산 (행수 변화를 보여 준다)
    assets = []
    for key in st["assets"]:
        kind = key.split(":", 1)[0]
        assets.append({
            "key": key, "kind": kind, "kind_label": ASSET_LABEL.get(kind, kind),
            "id": key.split(":", 1)[-1],
            "rows_before": (old.get(key) or {}).get("rows"),
            "rows_after": (now.get(key) or {}).get("rows"),
        })

    return {
        "checked_at": datetime.fromtimestamp(CHANGED.stat().st_mtime).isoformat(timespec="seconds")
                      if CHANGED.exists() else None,
        "counts": {k: len(st[k]) for k in CHG_KEYS},
        "pages": [info(p) for p in st["pages"]],
        "assets": assets,
        "flaky": [dict(info(p), variants=sorted(
            f.stem.split("_")[-1] for f in (DATA / "variants").glob(f"{p}_*.txt"))) for p in st["flaky"]],
        "gone": [info(p) for p in st["gone"]],
        "broken": [dict(info(p), probe=f"probe_structure.py {p}") for p in st["broken"]],
    }


# coverage_check 의 누락 줄:  "  ⚠ 누락  <제목> 본문  1234자  [메뉴 > 경로]" + 다음 줄에 URL
MISSING = re.compile(r"⚠ 누락\s+(.+?)\s+본문\s+(\d+)자\s+\[(.*)\]")


@app.get("/api/coverage/missing")
def coverage_missing():
    """미수집 페이지 목록 = '신규 페이지 발견' 의 소스.

    coverage_check.py --quiet 를 돌려 stdout 을 파싱한다(exit 1 = 누락 있음).
    사이트를 다시 훑는다(seed 60페이지 + 1-hop 후보) — 수십 초~수 분 걸린다.
    제목은 coverage_check 이 26자로 잘라 출력한다 — 적재 전에 미리보기로 확인하고 고쳐라.
    """
    try:
        p = subprocess.run([sys.executable, str(ops.SCRIPTS / "coverage_check.py"), "--quiet"],
                           cwd=str(ops.SCRIPTS), capture_output=True, text=True, timeout=900)
    except Exception as e:
        return _err(e, 500)
    lines = p.stdout.split("\n")
    items = []
    for i, line in enumerate(lines):
        hit = MISSING.search(line)
        if hit:
            items.append({"title": hit.group(1).strip(), "chars": int(hit.group(2)),
                          "breadcrumb": hit.group(3).strip(),
                          "url": lines[i + 1].strip() if i + 1 < len(lines) else ""})
    return {"count": len(items), "missing": items,
            "returncode": p.returncode,            # 1 = 누락 있음
            "log": p.stdout[-4000:]}


@app.post("/api/pages/{page_id}/confirm-gone")
def confirm_gone(page_id: str, body: ConfirmGone):
    """GONE 으로 보고된 페이지를 **사람이 확인하고** 삭제한다.

    자동으로 지우지 않는 이유: 이 사이트의 soft 404(200 + '오류' 제목)는 장애로도 나온다.
    그래서 두 겹을 요구한다 — (1) check 가 GONE 으로 찍은 페이지일 것, (2) confirm: true.
    삭제 자체는 ops.delete_page 가 한다 (백업 → 청크·벡터·corpus·meta·원문·첨부·인벤토리 동시 삭제).
    """
    if not body.confirm:
        return JSONResponse({"error": "confirm: true 가 필요합니다 (되돌릴 수 없는 삭제)"}, 400)
    gone = _changed()["gone"]
    if page_id not in gone:
        return JSONResponse({"error": f"{page_id} 는 GONE 으로 보고된 페이지가 아닙니다. "
                                      f"check 를 먼저 실행하세요 (현재 GONE: {gone or '없음'})"}, 400)
    try:
        out = ops.delete_page(page_id)
    except Exception as e:
        return _err(e)

    st = _changed()                                # 지웠으면 목록에서도 뺀다 (유령이 남으면 또 지우려 든다)
    st["gone"] = [p for p in st["gone"] if p != page_id]
    CHANGED.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    _cache["mtime"] = None
    paramlab.invalidate()
    out["confirmed_gone"] = True
    return out


# ------------------------------------------------------------------ 판본 (FLAKY)
@app.get("/api/variants/{page_id}")
def variants(page_id: str):
    try:
        return ops.variants(page_id)
    except Exception as e:
        return _err(e)


@app.post("/api/variants/{page_id}/adopt")
def adopt(page_id: str, body: Adopt):
    try:
        return ops.adopt_variant(page_id, body.hash8)
    except Exception as e:
        return _err(e)


# ------------------------------------------------------------------ 스케줄러
#
# 기획서는 "관리자 트리거" 를 요구한다. 그런데 트리거 방식의 실패 모드는
# **"아무도 버튼을 안 눌러서" 변경이 몇 주씩 방치되는 것**이다.
# 그래서 스케줄러는 **탐지(check)만** 자동으로 돌린다. **반영(apply)·삭제는 항상 사람이다.**
# — 자동 반영은 FLAKY(판본 흔들림) 같은 사람-판단 사안을 기계가 결정하게 만든다. 하지 않는다.
SCHED_FILE = DATA / "schedule.json"
SCHED_DEFAULT = {"enabled": False, "interval_hours": 24, "action": "check",
                 "last_run": None, "last_summary": None}


def _sched_load():
    try:
        cfg = json.loads(SCHED_FILE.read_text(encoding="utf-8"))
        return {**SCHED_DEFAULT, **cfg}
    except Exception:
        return dict(SCHED_DEFAULT)


def _sched_save(cfg):
    SCHED_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def _sched_summary():
    """check 가 남긴 changed.json 을 요약 — UI 배지에 쓴다."""
    ch = _changed()
    counts = {k: len(ch.get(k, [])) for k in CHG_KEYS}
    total = sum(counts.values())
    return {"counts": counts, "attention_needed": total > 0}


def _sched_loop():
    import time as _t
    while True:
        _t.sleep(60)
        cfg = _sched_load()
        if not cfg["enabled"]:
            continue
        last = cfg.get("last_run")
        due = True
        if last:
            try:
                from datetime import datetime as _dt
                elapsed = (_dt.now() - _dt.fromisoformat(last)).total_seconds()
                due = elapsed >= cfg["interval_hours"] * 3600
            except Exception:
                due = True
        if not due:
            continue
        with _lock:
            if PIPE["status"] == "running":     # 수동 실행 중이면 이번 턴은 건너뛴다
                continue
            action = cfg.get("action", "check")
            if action not in ACTIONS:
                action = "check"
            PIPE.update({"action": action, "status": "running", "returncode": None,
                         "started_at": datetime.now().isoformat(timespec="seconds"),
                         "ended_at": None,
                         "log": [f"[스케줄러] $ python {' '.join(ACTIONS[action])}"]})
        _run(action)
        cfg = _sched_load()
        cfg["last_run"] = datetime.now().isoformat(timespec="seconds")
        cfg["last_summary"] = _sched_summary()
        _sched_save(cfg)


threading.Thread(target=_sched_loop, daemon=True).start()


@app.get("/api/schedule")
def schedule_get():
    cfg = _sched_load()
    return {**cfg, "current": _sched_summary()}


class SchedBody(BaseModel):
    enabled: bool
    interval_hours: int = 24
    action: str = "check"


@app.post("/api/schedule")
def schedule_set(body: SchedBody):
    if body.action not in ACTIONS or body.action in ("apply",):
        # apply 는 스케줄 금지 — 반영은 항상 사람이 한다
        return JSONResponse({"error": "스케줄 가능한 action 이 아닙니다 (apply 는 수동 전용)"}, 400)
    if not (1 <= body.interval_hours <= 24 * 7):
        return JSONResponse({"error": "interval_hours 는 1~168 사이"}, 400)
    cfg = _sched_load()
    cfg.update({"enabled": body.enabled, "interval_hours": body.interval_hours,
                "action": body.action})
    _sched_save(cfg)
    return {**cfg, "current": _sched_summary()}

