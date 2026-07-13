"""파라미터 A/B — 검색 시점 vs 적재 시점.

■ 파라미터는 반영 비용이 다른 두 종류다
  검색 시점 (top_k, mode, rrf_k, 계층필터) — 인덱스를 안 건드린다 → 운영 인덱스에 그대로 질의. 즉시.
  적재 시점 (chunk_size, overlap, 임베딩 모델) — 바꾸면 **전체 재청킹·재적재**(3,662청크, 수 분).
      → 소량만 별도 컬렉션에 재적재해 비교하고, 반영 결정 시에만 전체를 다시 만든다.

■ 소량 비교의 함정 두 개. 둘 다 여기서 처리한다.
  ① 소량 컬렉션은 방해 문서가 적어 Recall 이 부풀려진다.
     → 적재 시점 파라미터를 비교할 때는 **양쪽 다** 같은 페이지 집합의 소량 컬렉션으로 만든다.
        (한쪽만 소량, 다른 쪽은 전체 main 이면 비교가 성립하지 않는다 — 크기가 다르다)
  ② 정답 페이지만 모아 놓으면 '아무거나 찍어도 맞는' 컬렉션이 된다.
     → **Hard Negative**: 타 업무의 '유사 문구' 페이지를 원본 업무 분포대로 섞는다.

■ 그래서 소량이 전체를 재현하는가? (reproducibility)
  섞었다고 재현된다는 보장은 없다. 그래서 실제로 잰다:
  main 과 **똑같은 파라미터**로 소량 컬렉션(test_base)을 하나 더 만들고,
  같은 질문을 (a) test_base (b) 전체 main 에 던져 결과가 일치하는지 본다.
  일치율이 낮으면 소량으로 잰 A/B 를 믿으면 안 된다 — 리포트에 그렇게 적는다.
"""
import json
import random
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

import numpy as np

from . import ops
from rag import embed
from rag.index import embed_text
from rag.retrieve import Retriever
from rag.store import Store

import chunker                                   # ops 가 sys.path 에 scripts 를 넣어 둔다
import pii

DATA = ops.DATA
MAIN_SIZE, MAIN_OVERLAP = chunker.SIZE, chunker.OVERLAP        # 500, 100
INGEST_KEYS = ("chunk_size", "overlap", "model")

# ponytail: 조회표(record) 청크는 크기 기반 청킹 대상이 아닌데(1행=1청크) 2,797개나 된다.
# 소량 컬렉션에 통째로 넣으면 '소량' 이 아니게 된다 → 페이지당 상한을 두고 균등 샘플링한다.
# 이 단순화가 대표성을 깨는지 여부는 reproducibility 가 실측해서 알려 준다.
MAX_RECORDS_PER_PAGE = 100
VERBATIM_TYPES = ("record", "faq", "video_transcript")          # 재청킹 대상이 아닌 청크

_RETR: Dict[str, Retriever] = {}


def retriever(collection: str = "main") -> Retriever:
    if collection not in _RETR:
        _RETR[collection] = Retriever(collection)
    return _RETR[collection]


def invalidate(collection: Optional[str] = None) -> None:
    if collection:
        _RETR.pop(collection, None)
    else:
        _RETR.clear()


def is_ingest_time(p: Dict[str, Any]) -> bool:
    return any(p.get(k) not in (None, "") for k in INGEST_KEYS)


def _search(p: Dict[str, Any], question: str, business_function: Optional[str],
            collection: str) -> List[Any]:
    return retriever(collection).search(
        question,
        top_k=int(p.get("top_k", 5)),
        business_function=business_function if p.get("use_filter", True) else None,
        mode=p.get("mode", "hybrid"),
        rrf_k=int(p.get("rrf_k", 60)),
    )


# ---------------------------------------------------------------- 검색 시점 A/B
def search_test(question: str, pa: Dict[str, Any], pb: Dict[str, Any],
                business_function: Optional[str] = None) -> Dict[str, Any]:
    """같은 질의에 파라미터 조합 두 개를 나란히. 운영 인덱스에 그대로 질의한다."""
    from rag.route import classify_business
    bf = business_function or classify_business(question)[0]

    def one(p):
        col = p.get("collection") or "main"
        hits = _search(p, question, bf, col)
        return {
            "params": {**p, "collection": col},
            "hits": [{
                "rank": i + 1, "score": round(s, 5), "chunk_id": c["chunk_id"],
                "page_id": c["parent_doc_id"], "title": c["title"],
                "business_function": c["business_function"], "source_type": c["source_type"],
                "source_url": c["source_url"],
                "text": c["text"][:400],
                "time_caveat": bool(c.get("time_caveat")),
            } for i, (s, c) in enumerate(hits)],
        }

    a, b = one(pa), one(pb)
    ia = {h["chunk_id"] for h in a["hits"]}
    ib = {h["chunk_id"] for h in b["hits"]}
    return {
        "question": question, "business_function": bf, "a": a, "b": b,
        "diff": {
            "shared": sorted(ia & ib),
            "only_a": sorted(ia - ib),
            "only_b": sorted(ib - ia),
            "jaccard": round(len(ia & ib) / max(len(ia | ib), 1), 3),
            "top1_same": bool(a["hits"] and b["hits"]
                              and a["hits"][0]["chunk_id"] == b["hits"][0]["chunk_id"]),
        },
    }


# ---------------------------------------------------------------- 소량 컬렉션
def _page_meta() -> Dict[str, Dict[str, Any]]:
    return {p.stem: json.loads(p.read_text(encoding="utf-8"))
            for p in (DATA / "meta").glob("*.json")}


def hard_negatives(gold_pages: Set[str], n: int, store: Store) -> List[Dict[str, Any]]:
    """gold 와 가장 유사한 '타 업무' 페이지를, **원본 업무 분포를 유지해** 고른다.

    분포를 유지하는 이유: 유사도만 보고 뽑으면 한 업무가 negative 를 다 차지한다.
    그러면 소량 컬렉션의 업무 구성이 원본과 달라져, 계층 필터의 효과가 과대·과소평가된다.
    유사도는 '어느 페이지를 뽑을지'(업무 안에서)를 정하고, 분포는 '몇 개를 뽑을지'를 정한다.
    """
    gold_idx = [i for i, c in enumerate(store.chunks) if c["parent_doc_id"] in gold_pages]
    if not gold_idx or n <= 0:
        return []
    cen = store.vecs[gold_idx].mean(axis=0)
    cen = cen / (float(np.linalg.norm(cen)) or 1.0)

    best: Dict[str, Dict[str, Any]] = {}
    for i, c in enumerate(store.chunks):
        pid = c["parent_doc_id"]
        if pid in gold_pages:
            continue
        s = float(store.vecs[i] @ cen)
        if s > best.get(pid, {"sim": -1})["sim"]:
            best[pid] = {"page_id": pid, "sim": s, "business_function": c["business_function"],
                         "title": c["title"]}

    by_bf: Dict[str, List[Dict[str, Any]]] = {}
    for v in best.values():
        by_bf.setdefault(v["business_function"], []).append(v)
    for v in by_bf.values():
        v.sort(key=lambda x: -x["sim"])

    total = sum(len(v) for v in by_bf.values())                # 원본(비-gold) 페이지 분포
    out: List[Dict[str, Any]] = []
    for bf, cands in sorted(by_bf.items(), key=lambda kv: -len(kv[1])):
        take = min(len(cands), max(1, round(n * len(cands) / total)))
        out += [{**c, "sim": round(c["sim"], 4)} for c in cands[:take]]
    out.sort(key=lambda x: -x["sim"])
    return out[:n]


def rechunk_page(pid: str, meta: Dict[str, Any], size: int, overlap: int,
                 all_chunks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """페이지 하나를 새 chunk_size 로 다시 청킹한다. chunker 와 같은 규칙을 그대로 쓴다
    (여기서 규칙을 새로 쓰면 '테스트는 좋았는데 반영하니 다르다' 가 된다)."""
    txt = DATA / "text" / f"{pid}.txt"
    if not txt.exists():                          # FAQ 게시판 등 — 원문 페이지가 없다
        return [c for c in all_chunks if c["parent_doc_id"] == pid]

    text = txt.read_text(encoding="utf-8")
    if meta["content_type"] == "search_ui":
        units = [("page_intro", meta["title"], chunker.strip_result_table(text))]
    else:
        units = [("page", meta["title"], text)]
    att_dir = DATA / "att_text" / pid
    units += [("attachment", f.stem, f.read_text(encoding="utf-8"))
              for f in (sorted(att_dir.glob("*.md")) if att_dir.exists() else [])]

    base = {"parent_doc_id": pid, "business_function": meta["business_function"],
            "sub_category": meta["sub_category"], "title": meta["title"],
            "source_url": meta["source_url"], "collected_at": meta["collected_at"]}
    out = []
    for source_type, unit_title, body in units:
        for seq, c in enumerate(chunker.split(body, size=size, overlap=overlap)):
            cid = (f"{pid}::{source_type}::{unit_title}::{seq:03d}" if source_type == "attachment"
                   else f"{pid}::{source_type}::{seq:03d}")
            item = {**base, "chunk_id": cid, "source_type": source_type,
                    "unit_title": unit_title, "seq": seq, "char_count": len(c),
                    "text": pii.mask(c)}
            cav = chunker.time_caveat(c)
            if cav:
                item["time_caveat"] = cav
            out.append(item)

    g = chunker.guide_text(meta)
    if g:
        out.append({**base, "chunk_id": f"{pid}::guide::000", "source_type": "guide",
                    "unit_title": "서식 다운로드·관련 링크 안내", "seq": 0,
                    "char_count": len(g), "text": pii.mask(g)})

    # 크기 기반 청킹 대상이 아닌 것(조회표·FAQ·자막)은 원본 청크를 그대로 쓴다.
    verbatim = [c for c in all_chunks
                if c["parent_doc_id"] == pid and c["source_type"] in VERBATIM_TYPES]
    records = [c for c in verbatim if c["source_type"] == "record"]
    if len(records) > MAX_RECORDS_PER_PAGE:
        step = len(records) / MAX_RECORDS_PER_PAGE
        keep = {id(records[int(i * step)]) for i in range(MAX_RECORDS_PER_PAGE)}
        verbatim = [c for c in verbatim
                    if c["source_type"] != "record" or id(c) in keep]
    return out + verbatim


def build_collection(collection: str, pages: Set[str], size: int, overlap: int,
                     model: str) -> Dict[str, Any]:
    """선택된 페이지만 재청킹·재임베딩해 별도 컬렉션으로. 운영(main)은 건드리지 않는다."""
    metas = _page_meta()
    all_chunks = ops.jsonl(DATA / "chunks.jsonl")
    chunks: List[Dict[str, Any]] = []
    for pid in sorted(pages):
        chunks += rechunk_page(pid, metas[pid], size, overlap, all_chunks) if pid in metas \
            else [c for c in all_chunks if c["parent_doc_id"] == pid]
    if not chunks:
        raise RuntimeError("소량 컬렉션에 청크가 하나도 없습니다")

    vecs = embed.encode([embed_text(c) for c in chunks], kind="passage", name=model)
    Store(collection).build(chunks, vecs, model, int(vecs.shape[1]))
    invalidate(collection)
    return {"collection": collection, "pages": len(pages), "chunks": len(chunks),
            "chunk_size": size, "overlap": overlap, "model": model,
            "dim": int(vecs.shape[1])}


# ---------------------------------------------------------------- 평가
def _testset(limit: int, seed: int = 0) -> List[Dict[str, Any]]:
    ts = ops.jsonl(DATA / "testset.jsonl")
    rnd = random.Random(seed)                     # 고정 시드 — A/B 가 같은 질문을 봐야 비교가 된다
    rnd.shuffle(ts)
    return ts[:limit]


def _norm(s: str) -> str:
    import re
    import unicodedata
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", s)).strip()


def _measure(p: Dict[str, Any], testset: List[Dict[str, Any]], collection: str,
             tops=(1, 3, 5)) -> Dict[str, Any]:
    """정답 페이지 회수율 + 근거 청크 회수율 + MRR. rag.evaluate 와 같은 정의를 쓴다."""
    import time
    top_k = max(int(p.get("top_k", 5)), max(tops))
    hits = {k: 0 for k in tops}
    ev = {k: 0 for k in tops}
    rr, per_q = [], []
    t0 = time.time()
    for qa in testset:
        r = retriever(collection).search(
            qa["question"], top_k=top_k,
            business_function=qa["business_function"] if p.get("use_filter", True) else None,
            mode=p.get("mode", "hybrid"), rrf_k=int(p.get("rrf_k", 60)))
        pages = [c["parent_doc_id"] for _, c in r]
        ids = [c["chunk_id"] for _, c in r]
        holders = {c["chunk_id"] for _, c in r if _norm(qa["evidence"]) in _norm(c["text"])}
        for k in tops:
            if qa["page_id"] in pages[:k]:
                hits[k] += 1
            if holders & set(ids[:k]):
                ev[k] += 1
        q_rr = 1.0 / (pages.index(qa["page_id"]) + 1) if qa["page_id"] in pages else 0.0
        rr.append(q_rr)
        per_q.append({"qa_id": qa["qa_id"], "rr": q_rr,
                      "hit": qa["page_id"] in pages[:max(tops)]})
    n = max(len(testset), 1)
    return {
        "params": {**p, "collection": collection},
        "n": len(testset),
        "page_recall": {f"@{k}": round(hits[k] / n, 4) for k in tops},
        "evidence_recall": {f"@{k}": round(ev[k] / n, 4) for k in tops},
        "mrr": round(sum(rr) / n, 4),
        "elapsed_sec": round(time.time() - t0, 1),
        "_rr": rr,
        "_per_q": per_q,
    }


def _pearson(a: List[float], b: List[float]) -> Optional[float]:
    x, y = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
    if len(x) < 3 or x.std() == 0 or y.std() == 0:
        return None                                # 전부 같은 값이면 상관을 정의할 수 없다
    return round(float(np.corrcoef(x, y)[0, 1]), 4)


def reproducibility(testset: List[Dict[str, Any]], pages: Set[str],
                    p: Dict[str, Any]) -> Dict[str, Any]:
    """소량이 전체를 재현하는가 — 실제로 잰다.

    main 과 똑같은 파라미터로 소량 컬렉션(test_base)을 만들고, 같은 질문을
    (a) test_base (b) 전체 main 에 던져 결과를 비교한다.
      일치율   hit/miss 가 같은 질문의 비율
      상관     질문별 역순위(RR)의 Pearson 상관
    이 두 값이 낮으면 소량으로 잰 A/B 결론은 전체에 적용되지 않는다.
    """
    main_model = Store("main").meta.get("model", embed.DEFAULT)
    built = build_collection("test_base", pages, MAIN_SIZE, MAIN_OVERLAP, main_model)
    small = _measure(p, testset, "test_base")
    full = _measure(p, testset, "main")

    agree = [s["hit"] == f["hit"] for s, f in zip(small["_per_q"], full["_per_q"])]
    rate = sum(agree) / max(len(agree), 1)
    corr = _pearson(small["_rr"], full["_rr"])
    ok = rate >= 0.85 and (corr is None or corr >= 0.7)
    return {
        "baseline_collection": built,
        "small": {k: small[k] for k in ("page_recall", "evidence_recall", "mrr")},
        "full": {k: full[k] for k in ("page_recall", "evidence_recall", "mrr")},
        "agreement": round(rate, 4),
        "rr_pearson": corr,
        "disagreed": [s["qa_id"] for s, f in zip(small["_per_q"], full["_per_q"])
                      if s["hit"] != f["hit"]][:10],
        "reproducible": bool(ok),
        "verdict": (
            "소량 컬렉션이 전체를 재현한다 — 아래 A/B 결론을 전체 반영에 써도 된다."
            if ok else
            "소량이 전체를 재현하지 못한다 — Hard Negative 를 늘리거나(neg_pages↑) "
            "질문 수를 늘려(limit↑) 다시 재라. 지금 A/B 결론을 전체에 적용하면 안 된다."),
        "how": "test_base = main 과 동일 파라미터(chunk 500/100, 동일 모델)로 만든 소량 컬렉션. "
               "A/B 와 같은 페이지 집합·같은 질문을 쓴다. 차이는 '컬렉션 크기' 하나뿐이다.",
    }


def eval_compare(pa: Dict[str, Any], pb: Dict[str, Any], limit: int = 20,
                 neg_pages: Optional[int] = None) -> Dict[str, Any]:
    """테스트셋 기반 전후 품질 비교."""
    testset = _testset(limit)
    if not testset:
        raise RuntimeError("data/testset.jsonl 이 비었습니다")
    small = is_ingest_time(pa) or is_ingest_time(pb)

    out: Dict[str, Any] = {"n_questions": len(testset), "mode": "ingest" if small else "search"}

    if not small:
        # 검색 시점만 다르다 → 운영 인덱스에 그대로 질의한다. 재적재 없음.
        ca = pa.get("collection") or "main"
        cb = pb.get("collection") or "main"
        a, b = _measure(pa, testset, ca), _measure(pb, testset, cb)
        out["note"] = "검색 시점 파라미터만 다르다 — 운영 인덱스(main)에 그대로 질의했다. 재적재 불필요."
    else:
        # 적재 시점이 다르다 → 양쪽 다 같은 페이지 집합의 소량 컬렉션으로 만든다.
        # (한쪽만 소량이면 방해 문서 수가 달라 비교가 성립하지 않는다)
        store = Store("main")
        gold = {qa["page_id"] for qa in testset}
        n_neg = neg_pages if neg_pages is not None else len(gold)
        negs = hard_negatives(gold, n_neg, store)
        pages = gold | {d["page_id"] for d in negs}

        main_model = store.meta.get("model", embed.DEFAULT)
        cfg = lambda p: (int(p.get("chunk_size") or MAIN_SIZE),
                         int(p.get("overlap") or MAIN_OVERLAP),
                         p.get("model") or main_model)
        ba = build_collection("test_a", pages, *cfg(pa))
        bb = build_collection("test_b", pages, *cfg(pb))
        a, b = _measure(pa, testset, "test_a"), _measure(pb, testset, "test_b")

        out["subset"] = {
            "gold_pages": len(gold),
            "hard_negative_pages": len(negs),
            "hard_negatives": negs[:10],
            "built": [ba, bb],
            "why": "정답 페이지만 모으면 아무거나 찍어도 맞는다 → 타 업무의 유사 문구 페이지를 "
                   "원본 업무 분포대로 섞었다(Hard Negative).",
        }
        out["reproducibility"] = reproducibility(testset, pages, pa)
        out["note"] = ("적재 시점 파라미터가 다르다 — 양쪽 다 같은 페이지 집합의 소량 컬렉션에 "
                       "재청킹·재적재해 비교했다. 반영하려면 rag.index 로 전체를 다시 만들어야 한다: "
                       ".venv/bin/python -m rag.index")

    delta = {
        "page_recall@3": round(b["page_recall"]["@3"] - a["page_recall"]["@3"], 4),
        "evidence_recall@3": round(b["evidence_recall"]["@3"] - a["evidence_recall"]["@3"], 4),
        "mrr": round(b["mrr"] - a["mrr"], 4),
    }
    flips = [{"qa_id": qa["qa_id"], "question": qa["question"][:50],
              "a": sa["hit"], "b": sb["hit"]}
             for qa, sa, sb in zip(testset, a["_per_q"], b["_per_q"]) if sa["hit"] != sb["hit"]]

    strip = lambda m: {k: v for k, v in m.items() if not k.startswith("_")}
    out.update({
        "a": strip(a), "b": strip(b), "delta": delta,
        "winner": "b" if delta["mrr"] > 0 else ("a" if delta["mrr"] < 0 else "tie"),
        "flips": flips[:20],
        "flip_count": len(flips),
    })
    return out
