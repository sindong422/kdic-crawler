"""데이터 조작 — 삭제 · 미리보기 · 적재 · 인벤토리 편집.

■ 왜 인벤토리까지 건드리나 (이게 이 파일의 핵심 판단이다)
  적재 대상의 정본은 scripts/inventory.py 의 PAGES 다. 두 곳이 그걸 강제한다:
    chunker.load_metas()  — 인벤토리에 없는 meta 는 청킹에서 버린다
    verify.py             — "페이지 수 == 인벤토리 수" 가 아니면 FAIL
  따라서
    · 삭제: 청크·벡터·corpus·meta 만 지우고 인벤토리를 두면 → 다음 crawler 실행이 되살린다.
            (게다가 verify 가 즉시 FAIL 한다. '지워진 것처럼 보이지만 안 지워진' 상태)
    · 적재: 인벤토리에 안 넣으면 → 다음 chunker 실행이 새 페이지를 '고아 meta' 로 보고 버린다.
  즉 인벤토리를 함께 옮겨야만 삭제·적재가 '진짜' 다. 그래서 ast 로 항목 단위 수술을 한다
  (파일을 통째로 재생성하지 않는다 — 판정 근거가 적힌 주석이 사라지면 안 된다).

■ 되돌리기
  파괴적 작업 전에 data/backup/<timestamp>/ 로 원본을 복사한다. restore() 로 되돌린다.
"""
import ast
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
SCRIPTS = ROOT / "scripts"
INVENTORY = SCRIPTS / "inventory.py"
BACKUP = DATA / "backup"

if str(SCRIPTS) not in sys.path:            # scripts 는 flat import (from inventory import PAGES)
    sys.path.insert(0, str(SCRIPTS))

import chunker                              # noqa: E402
import crawler                              # noqa: E402
import pii                                  # noqa: E402
import verify                               # noqa: E402

from rag import embed                       # noqa: E402
from rag.index import embed_text            # noqa: E402
from rag.store import Store                 # noqa: E402

# 페이지 하나가 흩어져 사는 곳 전부. 삭제는 여기 있는 걸 다 지워야 정합이 맞는다.
PAGE_FILES = [("meta", "{pid}.json"), ("text", "{pid}.txt"), ("raw_html", "{pid}.html")]
PAGE_DIRS = ["att_text", "attachments"]


def _now():
    return datetime.now().strftime("%Y%m%d_%H%M%S")


# page_id·백업 stamp 는 파일 경로에 그대로 들어간다. "../" 가 섞이면 backup/ 밖을
# 읽거나 data/ 밖을 지우는 경로 탐색이 되므로, 경로를 만들기 전에 형식부터 막는다.
_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]+$")


def _check_id(value: str, kind: str = "page_id") -> None:
    if not _SAFE_ID.fullmatch(value or ""):
        raise ValueError(f"잘못된 {kind}: {value!r} (영숫자·_·- 만 허용)")


# ------------------------------------------------------------------ 인벤토리 (ast 수술)
def inv_source(inv: Path = INVENTORY) -> str:
    return inv.read_text(encoding="utf-8")


def _pages_node(src: str):
    """PAGES = [...] 의 List 노드."""
    for node in ast.parse(src).body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "PAGES":
            return node.value
    raise RuntimeError("inventory.py 에서 PAGES 를 찾지 못했습니다")


def inv_entries(inv: Path = INVENTORY) -> List[Dict[str, Any]]:
    """인벤토리 항목 + 소스 줄 범위. 파일을 매번 다시 읽는다
    (import 한 모듈의 PAGES 는 우리가 파일을 고쳐도 안 바뀐다)."""
    src = inv_source(inv)
    out = []
    for d in _pages_node(src).elts:
        e = ast.literal_eval(d)
        e["_lineno"], e["_end_lineno"] = d.lineno, d.end_lineno
        out.append(e)
    return out


ADMIN_MARK = "# === 관리자 UI 로 추가"


def _lit(v: Any) -> str:
    """파이썬 리터럴로. json.dumps 를 쓰면 True 가 'true' 가 돼 inventory.py 가 깨진다."""
    return json.dumps(v, ensure_ascii=False) if isinstance(v, str) else repr(v)


def inv_add(entry: Dict[str, Any], inv: Path = INVENTORY) -> None:
    """PAGES 의 닫는 대괄호 바로 앞에 항목을 끼워 넣는다."""
    _check_id(entry["id"])
    if any(e["id"] == entry["id"] for e in inv_entries(inv)):
        raise ValueError(f"이미 인벤토리에 있는 page_id: {entry['id']}")
    src = inv_source(inv)
    lines = src.split("\n")
    end = _pages_node(src).end_lineno - 1          # ']' 가 있는 줄 (0-based)

    body = ",\n".join(f'        {json.dumps(k, ensure_ascii=False)}: {_lit(v)}'
                      for k, v in entry.items() if not k.startswith("_"))
    block = ["", f"    {ADMIN_MARK} ({_now()}) ===", "    {", body + ",", "    },"]
    lines[end:end] = block
    inv.write_text("\n".join(lines), encoding="utf-8")


def inv_remove(page_id: str, inv: Path = INVENTORY) -> bool:
    """항목의 소스 줄을 지운다.

    앞줄 주석을 무턱대고 함께 지우면 안 된다 — inventory.py 에서 항목 앞 주석은 전부
    **섹션 헤더**(`# === 2. 예금보험금 안내 ===`)라 뒤따르는 다른 항목들의 것이다.
    한 항목을 지우면서 섹션 헤더까지 지우면 남은 항목들의 분류가 사라진다.
    (항목별 판정 근거 주석은 중괄호 '안' 에 있어 lineno~end_lineno 에 이미 포함된다.)
    지우는 건 관리자 UI 가 스스로 붙인 마커뿐이다 — 그건 그 항목의 것이 맞다.
    """
    src = inv_source(inv)
    lines = src.split("\n")
    for e in inv_entries(inv):
        if e["id"] != page_id:
            continue
        start, end = e["_lineno"] - 1, e["_end_lineno"]        # [start, end)
        if start > 0 and lines[start - 1].strip().startswith(ADMIN_MARK):
            start -= 1                                          # 마커 주석
            if start > 0 and not lines[start - 1].strip():
                start -= 1                                      # 마커 앞의 빈 줄
        del lines[start:end]
        inv.write_text("\n".join(lines), encoding="utf-8")
        return True
    return False


def inv_set_expect(page_id: str, expect: str, inv: Path = INVENTORY) -> None:
    """expect(맞는 판본에만 있는 문자열)를 갱신·추가한다.

    문자열 리터럴의 소스 구간만 정확히 바꾼다 — 항목을 재생성하면 채택 근거 주석이 날아간다.
    """
    src = inv_source(inv)
    lines = src.split("\n")
    for d in _pages_node(src).elts:
        e = ast.literal_eval(d)
        if e["id"] != page_id:
            continue
        for k, v in zip(d.keys, d.values):
            if k.value == "expect":                             # 기존 값 교체
                # ast 의 col_offset 은 '문자' 가 아니라 **UTF-8 바이트** 오프셋이다.
                # 한글이 섞인 줄을 문자 인덱스로 자르면 끝의 쉼표가 잘려 나가 파일이 깨진다(실측).
                raw = lines[v.lineno - 1].encode("utf-8")
                lines[v.lineno - 1] = (
                    raw[:v.col_offset]
                    + json.dumps(expect, ensure_ascii=False).encode("utf-8")
                    + raw[v.end_col_offset:]).decode("utf-8")
                inv.write_text("\n".join(lines), encoding="utf-8")
                return
        indent = " " * (len(lines[d.lineno]) - len(lines[d.lineno].lstrip()))
        lines.insert(d.lineno, f'{indent}"expect": {json.dumps(expect, ensure_ascii=False)},')
        inv.write_text("\n".join(lines), encoding="utf-8")
        return
    raise ValueError(f"인벤토리에 없는 page_id: {page_id}")


# ------------------------------------------------------------------ 백업 / 복구
def backup(page_id: Optional[str] = None, data: Path = DATA,
           collection: str = "main", inv: Path = INVENTORY) -> Path:
    """되돌릴 수 있게 원본을 복사한다. page_id 를 주면 그 페이지 파일까지 함께."""
    dst = (data / "backup") / _now()
    dst.mkdir(parents=True, exist_ok=True)
    for name in ("chunks.jsonl", "corpus.jsonl"):
        if (data / name).exists():
            shutil.copy2(data / name, dst / name)
    if inv.exists():
        shutil.copy2(inv, dst / "inventory.py")
    idx = data / "index" / collection
    if idx.exists():
        shutil.copytree(idx, dst / "index" / collection)
    if page_id:
        for sub, pat in PAGE_FILES:
            f = data / sub / pat.format(pid=page_id)
            if f.exists():
                (dst / sub).mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, dst / sub / f.name)
        for sub in PAGE_DIRS:
            d = data / sub / page_id
            if d.exists():
                shutil.copytree(d, dst / sub / page_id)
    return dst


def restore(stamp: str, data: Path = DATA, collection: str = "main",
            inv: Path = INVENTORY) -> Dict[str, Any]:
    """backup(<stamp>) 을 되돌린다."""
    _check_id(stamp, "stamp")
    src = (data / "backup") / stamp
    if not src.exists():
        raise ValueError(f"백업 없음: {stamp}")
    done = []
    for name in ("chunks.jsonl", "corpus.jsonl"):
        if (src / name).exists():
            shutil.copy2(src / name, data / name)
            done.append(name)
    if (src / "inventory.py").exists():
        shutil.copy2(src / "inventory.py", inv)
        done.append("inventory.py")
    if (src / "index" / collection).exists():
        shutil.rmtree(data / "index" / collection, ignore_errors=True)
        shutil.copytree(src / "index" / collection, data / "index" / collection)
        done.append(f"index/{collection}")
    for sub, _ in PAGE_FILES:
        for f in (src / sub).glob("*") if (src / sub).exists() else []:
            (data / sub).mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, data / sub / f.name)
            done.append(f"{sub}/{f.name}")
    for sub in PAGE_DIRS:
        for d in (src / sub).glob("*") if (src / sub).exists() else []:
            shutil.rmtree(data / sub / d.name, ignore_errors=True)
            shutil.copytree(d, data / sub / d.name)
            done.append(f"{sub}/{d.name}/")
    return {"restored": done, "from": str(src)}


def backups(data: Path = DATA) -> List[Dict[str, Any]]:
    b = data / "backup"
    return [{"stamp": p.name, "at": p.name, "files": len(list(p.rglob("*")))}
            for p in sorted(b.glob("*"), reverse=True)] if b.exists() else []


# ------------------------------------------------------------------ 읽기
def jsonl(p: Path) -> List[Dict[str, Any]]:
    if not p.exists():
        return []
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def write_jsonl(p: Path, rows: List[Dict[str, Any]]) -> None:
    with p.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


# ------------------------------------------------------------------ 삭제 (정합성)
def delete_page(page_id: str, data: Path = DATA, collection: str = "main",
                inv: Path = INVENTORY, do_backup: bool = True) -> Dict[str, Any]:
    """페이지 삭제 — 청크·벡터·corpus·meta·원문·첨부·인벤토리를 **함께** 지운다.

    하나라도 빠지면 조용히 깨진다:
      벡터만 남으면   → 삭제된 청크가 검색에 뜬다 (store 의 chunks/vecs 는 행 대응이다)
      chunks.jsonl 만 지우면 → 다음 인덱스 재구축까지는 인덱스에 그대로 살아 있다
      인벤토리를 남기면      → 다음 crawler 실행이 되살리고, verify 가 FAIL 한다
    끝나고 len(store) == chunks.jsonl 행수 를 실제로 확인해서 돌려준다.
    """
    _check_id(page_id)
    metas = {p.stem for p in (data / "meta").glob("*.json")}
    known = {e["id"] for e in inv_entries(inv)}
    if page_id not in metas and page_id not in known:
        raise ValueError(f"없는 page_id: {page_id}")

    bk = str(backup(page_id, data, collection, inv)) if do_backup else None

    st = Store(collection)                      # 저장 위치는 rag.store.INDEX (테스트가 patch 한다)
    n_vec = st.delete_pages([page_id]) if len(st) else 0

    chunks = jsonl(data / "chunks.jsonl")
    kept_chunks = [c for c in chunks if c["parent_doc_id"] != page_id]
    n_chunk = len(chunks) - len(kept_chunks)
    write_jsonl(data / "chunks.jsonl", kept_chunks)

    corpus = jsonl(data / "corpus.jsonl")
    kept_corpus = [c for c in corpus if c["page_id"] != page_id]
    n_corpus = len(corpus) - len(kept_corpus)
    write_jsonl(data / "corpus.jsonl", kept_corpus)

    removed = []
    for sub, pat in PAGE_FILES:
        f = data / sub / pat.format(pid=page_id)
        if f.exists():
            f.unlink()
            removed.append(f"{sub}/{f.name}")
    for sub in PAGE_DIRS:
        d = data / sub / page_id
        if d.exists():
            shutil.rmtree(d)
            removed.append(f"{sub}/{page_id}/")

    inv_removed = inv_remove(page_id, inv)

    # ── 정합성 확인: 이걸 안 하면 '지운 줄 알았는데 안 지워진' 상태를 못 잡는다
    st2 = Store(collection)                     # 디스크에서 다시 읽는다 (메모리 상태를 믿지 않는다)
    n_left_idx = len(st2)
    n_left_file = len(jsonl(data / "chunks.jsonl"))
    ok = (n_left_idx == n_left_file
          and len(st2.vecs) == n_left_idx
          and not any(c["parent_doc_id"] == page_id for c in st2.chunks)
          and not (data / "meta" / f"{page_id}.json").exists()
          and page_id not in {e["id"] for e in inv_entries(inv)})

    return {
        "page_id": page_id, "backup": bk,
        "deleted": {"vectors": n_vec, "chunks": n_chunk, "corpus": n_corpus,
                    "files": removed, "inventory": inv_removed},
        "integrity": {
            "ok": ok,
            "index_chunks": n_left_idx,
            "index_vectors": int(len(st2.vecs)),
            "chunks_jsonl": n_left_file,
            "note": "len(store) == chunks.jsonl 행수 == 벡터 행수 여야 정합",
        },
    }


# ------------------------------------------------------------------ 미리보기
def slug(url: str) -> str:
    """URL 에서 page_id 후보. 사람이 고칠 수 있게 제안만 한다."""
    import re
    parts = [p for p in url.split("?")[0].split("/") if p and p not in ("sp", "do")]
    tail = parts[-1].replace("selectScrn.do", "").replace(".do", "") or (parts[-2] if len(parts) > 1 else "page")
    return re.sub(r"[^a-zA-Z0-9_]", "_", tail).strip("_").lower()[:24] or "new_page"


def preview(url: str, business_function: str, sub_category: str, title: str,
            page_id: Optional[str] = None, summary: str = "",
            data: Path = DATA, inv: Path = INVENTORY) -> Dict[str, Any]:
    """신규 URL 을 **적재하지 않고** 파싱→청킹한 결과. 디스크에 아무것도 쓰지 않는다.

    운영 파이프라인과 같은 함수(crawler.render / chunker.split)를 쓴다 —
    미리보기 전용 파서를 따로 만들면 '미리보기는 멀쩡한데 적재하면 다르다' 가 된다.
    """
    import requests

    pid = page_id or slug(url)
    page = {"id": pid, "business": business_function, "sub_category": sub_category,
            "title": title, "url": url, "required": True, "note": "관리자 UI 추가",
            "summary": summary}

    r, soup, body, text = crawler.render(page, requests.Session())
    content_type = crawler.classify(body)

    warns = []
    # 이 사이트의 알려진 함정: 같은 URL 로 판본 2종. 적재 전에 드러내야 한다.
    _, _, _, text2 = crawler.render(page, requests.Session())
    if text != text2:
        warns.append({"level": "FAIL", "msg":
                      "같은 URL 을 두 번 받았는데 본문이 다릅니다(판본 흔들림). "
                      "적재하면 어느 판본이 저장될지 알 수 없습니다 — "
                      "data/variants 를 확인하고 inventory 에 expect 를 지정하세요."})

    if content_type == "login_required":
        warns.append({"level": "FAIL", "msg": "로그인 전용 화면 — 적재 대상이 아닙니다(ingest=False)."})
    if len(text) < 100:
        warns.append({"level": "FAIL", "msg": f"본문이 {len(text)}자뿐입니다(JS 렌더링 껍데기 의심)."})
    if pid in {e["id"] for e in inv_entries(inv)}:
        warns.append({"level": "FAIL", "msg": f"page_id '{pid}' 가 이미 인벤토리에 있습니다."})
    if url.split("#")[0].rstrip("/") in {e["url"].split("#")[0].rstrip("/") for e in inv_entries(inv)}:
        warns.append({"level": "WARN", "msg": "같은 URL 이 이미 인벤토리에 있습니다(중복 적재)."})
    if business_function not in {e["business"] for e in inv_entries(inv)}:
        warns.append({"level": "WARN", "msg":
                      f"'{business_function}' 는 기존 6개 업무에 없는 값입니다 — "
                      "계층 필터·라우팅이 이 업무를 모르면 검색에서 영영 안 걸립니다."})
    if not summary.strip():
        warns.append({"level": "WARN", "msg":
                      "summary(페이지 요약)가 비었습니다 — verify 의 '모든 페이지에 summary 존재' 가 FAIL 합니다."})

    if content_type == "search_ui":
        units = [("page_intro", title, chunker.strip_result_table(text))]
    else:
        units = [("page", title, text)]

    chunks = []
    for source_type, unit_title, bodytext in units:
        for seq, c in enumerate(chunker.split(bodytext)):
            item = {
                "chunk_id": f"{pid}::{source_type}::{seq:03d}",
                "parent_doc_id": pid, "business_function": business_function,
                "sub_category": sub_category, "title": title, "source_url": url,
                "source_type": source_type, "unit_title": unit_title, "seq": seq,
                "char_count": len(c), "text": pii.mask(c),
            }
            cav = chunker.time_caveat(c)
            if cav:
                item["time_caveat"] = cav
            chunks.append(item)

    if not chunks:
        warns.append({"level": "FAIL", "msg": "청크가 0개입니다 — 적재해도 검색되지 않습니다."})
    for c in chunks:
        if c["char_count"] < 40:
            warns.append({"level": "WARN", "msg":
                          f"{c['chunk_id']} 가 {c['char_count']}자뿐입니다(잘못 잘린 청크 의심)."})
    stale = verify.stale_limit_claims(text)
    if stale:
        warns.append({"level": "WARN", "msg":
                      f"옛 보호한도(5천만원)를 시점 없이 단언하는 문장 {len(stale)}건 — "
                      f"time_caveat 이 자동 부착됩니다. 예: {stale[0][:50]}"})
    if pii.find(text):
        warns.append({"level": "FAIL", "msg": "본문에 주민등록번호로 보이는 문자열이 있습니다."})

    atts = crawler.extract_attachments(body, r.text)
    links = crawler.extract_external_links(body, url)
    return {
        "page_id": pid,
        "meta": {
            "page_id": pid, "business_function": business_function,
            "sub_category": sub_category, "title": title, "summary": summary,
            "source_url": url, "http_status": r.status_code,
            "content_type": content_type,
            "ingest": content_type in ("content", "search_ui"),
            "breadcrumb": crawler.extract_breadcrumb(soup, page),
            "char_count": len(text), "content_sha1": crawler.sha1(text),
            "table_count": len(body.find_all("table")),
            "image_count": len(body.find_all("img")),
            "attachments": atts, "external_links": links,
        },
        "text": text,
        "chunks": chunks,
        "warnings": warns,
        "can_ingest": not any(w["level"] == "FAIL" for w in warns),
    }


# ------------------------------------------------------------------ 적재
def _run(script: str, *args: str) -> str:
    p = subprocess.run([sys.executable, str(SCRIPTS / script), *args],
                       cwd=str(SCRIPTS), capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"{script} 실패 (rc={p.returncode})\n{p.stdout}\n{p.stderr}")
    return p.stdout


def ingest(url: str, business_function: str, sub_category: str, title: str,
           page_id: Optional[str] = None, summary: str = "", note: str = "관리자 UI 추가",
           required: bool = True, collection: str = "main") -> Dict[str, Any]:
    """미리보기에서 확인한 건을 실제 적재한다.

    inventory 추가 → 크롤 → 첨부 → 청킹 → 인덱스 upsert.
    중간에 깨지면 인벤토리 항목을 되돌린다 — 반쯤 등록된 페이지는 chunker·verify 를 둘 다 깨뜨린다.
    """
    pid = page_id or slug(url)
    bk = str(backup(None))
    entry = {"id": pid, "business": business_function, "sub_category": sub_category,
             "title": title, "url": url, "required": required, "note": note,
             "summary": summary}
    inv_add(entry)
    log = []
    try:
        log.append(_run("crawler.py", "--force", pid))

        # 첨부 단계는 새 페이지에 첨부가 있을 때만 돈다.
        # fetch_attachments.py 는 페이지 지정 인자가 없어 **전 페이지의 첨부를 다시 내려받고**
        # meta 59개를 전부 다시 쓴다. 첨부가 0인 페이지를 넣자고 그걸 돌릴 이유가 없다.
        meta = json.loads((DATA / "meta" / f"{pid}.json").read_text(encoding="utf-8"))
        if meta.get("attachments"):
            log.append(_run("fetch_attachments.py"))
            log.append(_run("extract_att_text.py"))
        else:
            log.append(f"첨부 없음 — fetch_attachments/extract_att_text 생략 ({pid})")

        log.append(_run("chunker.py"))
    except Exception:
        inv_remove(pid)                      # 반쯤 등록된 상태로 두지 않는다
        raise

    new = [c for c in jsonl(DATA / "chunks.jsonl") if c["parent_doc_id"] == pid]
    if not new:
        inv_remove(pid)
        raise RuntimeError(f"{pid}: 청킹 결과가 0개입니다 — 적재를 취소했습니다.")

    st = Store(collection)
    vecs = embed.encode([embed_text(c) for c in new], kind="passage",
                        name=st.meta.get("model") or embed.DEFAULT)
    st.upsert(new, vecs)

    return {"page_id": pid, "backup": bk, "chunks_added": len(new),
            "index_count": len(st), "log": "\n".join(log)[-4000:]}


# ------------------------------------------------------------------ 판본 (FLAKY)
def variants(page_id: str, data: Path = DATA, inv: Path = INVENTORY) -> Dict[str, Any]:
    """FLAKY 페이지의 관측된 판본들 + 두 판본 diff.

    해시만 보여 주면 사람이 못 고른다. 어느 줄이 다른지를 보여 줘야 채택할 수 있다.
    """
    import difflib
    files = sorted((data / "variants").glob(f"{page_id}_*.txt")) if (data / "variants").exists() else []
    entry = next((e for e in inv_entries(inv) if e["id"] == page_id), None)
    expect = (entry or {}).get("expect")
    cur = data / "text" / f"{page_id}.txt"
    cur_text = cur.read_text(encoding="utf-8") if cur.exists() else ""

    vs = []
    for f in files:
        t = f.read_text(encoding="utf-8")
        vs.append({"hash8": f.stem.split("_")[-1], "chars": len(t),
                   "mtime": datetime.fromtimestamp(f.stat().st_mtime).isoformat(timespec="seconds"),
                   "has_expect": bool(expect) and expect in t,
                   "is_current": t == cur_text,
                   "text": t})

    diff = []
    if len(vs) >= 2:
        a, b = vs[0], vs[1]
        diff = list(difflib.unified_diff(
            a["text"].split("\n"), b["text"].split("\n"),
            fromfile=a["hash8"], tofile=b["hash8"], lineterm="", n=2))

    # 각 판본에만 있는 줄 = 채택 시 expect 후보
    for v in vs:
        others = set()
        for o in vs:
            if o["hash8"] != v["hash8"]:
                others |= {l.strip() for l in o["text"].split("\n")}
        uniq = [l.strip() for l in v["text"].split("\n")
                if l.strip() and l.strip() not in others and len(l.strip()) > 8]
        v["unique_lines"] = sorted(uniq, key=len, reverse=True)[:5]

    return {"page_id": page_id, "expect": expect, "count": len(vs),
            "variants": [{k: v[k] for k in v if k != "text"} for v in vs],
            "texts": {v["hash8"]: v["text"] for v in vs},
            "diff": diff}


def adopt_variant(page_id: str, hash8: str, data: Path = DATA,
                  inv: Path = INVENTORY) -> Dict[str, Any]:
    """판본 채택 = 그 판본에만 있는 문자열을 inventory 의 expect 로 못박는다.

    크롤러(render_stable)가 이 문자열이 든 판본만 채택하고, 옛 판본을 받으면 다시 받는다.
    다수결로 정하지 않는 이유는 crawler.render_stable 주석에 있다 — 다수 = 정답이 아니다.
    """
    v = variants(page_id, data, inv)
    hit = next((x for x in v["variants"] if x["hash8"] == hash8), None)
    if not hit:
        raise ValueError(f"판본 없음: {page_id}_{hash8}")
    if not hit["unique_lines"]:
        raise ValueError(f"{hash8} 에만 있는 문자열을 찾지 못했습니다 — 판본이 1종뿐이거나 동일합니다.")
    expect = hit["unique_lines"][0]
    bk = str(backup(None))
    inv_set_expect(page_id, expect, inv)
    return {"page_id": page_id, "adopted": hash8, "expect": expect, "backup": bk,
            "next": "변경 관리 탭에서 apply 를 실행하면 이 판본으로 재수집됩니다."}
