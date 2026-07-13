"""평가 — 실전프로젝트1의 평가셋 378건으로 검색·답변 품질을 측정한다.

측정하는 것
  [R]  정답 페이지 회수율 (Recall@k)          — 계층 필터 ON/OFF, mode 별
  [R2] 근거 청크 회수율                       — 페이지가 맞아도 근거 청크를 못 가져오면 답 못 한다
  [A]  답변 근거성 (grounding)                — 답변 문장이 실제로 근거 청크에서 왔는가
  [C]  출처 정확도                             — 인용 URL 이 정답 페이지 URL 과 일치하는가
  [RB] 역할 축                                 — 역할별로 자기 역할의 문서를 회수하는가
  [O]  범위 밖 거절                            — 코퍼스에 답이 없는 질문을 거절하는가

왜 '근거성' 을 환각률 대신 쓰나:
  extractive 모드는 원문 문장만 인용하므로 환각률이 정의상 0이다. 의미가 없다.
  대신 "답변에 쓰인 문장이 검색된 근거 안에 실재하는가" 를 잰다.
  LLM 모드에서는 이 지표가 그대로 환각 탐지가 된다 — 근거에 없는 문장을 만들면 떨어진다.

    python3 -m rag.evaluate                 # 기본(hybrid, 필터 ON)
    python3 -m rag.evaluate --compare       # 필터·모드 조합 비교 (E1~E4)
"""
import argparse
import json
import re
import sys
import time
import unicodedata
from pathlib import Path

from .answer import ask
from .retrieve import Retriever
from .route import ROLE_AXES, route

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"


def norm(s):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", s)).strip()


OOS = [
    "오늘 서울 날씨 어때요?",
    "비트코인 지금 사도 되나요?",
    "예금보험공사 채용 공고 알려주세요",
    "주식 종목 추천해 주세요",
    "국민연금 수령액이 얼마인가요?",
]

# rag_probe.py 의 [RB] 와 같은 쌍. P1 → P2 로 이어지는 회귀 검사다.
ROLE_CASES = [
    ("착오송금 반환 신청", "제가 실수로 다른 계좌에 돈을 잘못 보냈어요. 어떻게 돌려받나요?", "착오송금인",
     {"wt_proc", "wt_aply", "wt_trgt", "wt_itrd", "wt_gvbk_proc", "wt_docs_msdrpr",
      "wt_msdrpr_attn", "wt_vst", "wt_stut", "wt_qlfc"}),
    ("착오송금 반환 신청", "모르는 돈이 제 계좌로 잘못 들어왔어요. 어떻게 해야 하나요?", "수취인",
     {"wt_addrse_attn", "wt_docs_addrse", "wt_law"}),
    ("은닉재산 신고", "은닉재산을 신고하면 포상금을 얼마나 받나요?", "신고인",
     {"hd_dclr", "hd_faq", "hd_inq", "hd_illegal", "hd_illegal_faq"}),
    ("은닉재산 신고", "제가 부실책임조사 대상이 됐는데 이의제기할 수 있나요?", "피조사자",
     {"hd_prot", "hd_objc", "hd_objc_use", "hd_dscsn", "hd_unrl", "hd_task"}),
    ("채무조정 안내", "주채무자인데 원금 얼마나 감면받을 수 있나요?", "주채무자",
     {"dr_syst", "dr_krnc", "dr_cred", "dr_inq"}),
    ("채무조정 안내", "보증을 섰다가 빚을 지게 됐는데 감면율이 어떻게 되나요?", "보증채무자",
     {"dr_syst", "dr_krnc", "dr_cred", "dr_inq"}),
]


def retrieval(retr, testset, mode, use_filter, top=(1, 3, 5)):
    hits = {k: 0 for k in top}
    ev = {k: 0 for k in top}
    n = len(testset)
    for qa in testset:
        r = retr.search(qa["question"], top_k=max(top), mode=mode,
                        business_function=qa["business_function"] if use_filter else None)
        pages = [c["parent_doc_id"] for _, c in r]
        ids = [c["chunk_id"] for _, c in r]
        holders = {c["chunk_id"] for _, c in r if norm(qa["evidence"]) in norm(c["text"])}
        for k in top:
            if qa["page_id"] in pages[:k]:
                hits[k] += 1
            if holders & set(ids[:k]):
                ev[k] += 1
    return {k: hits[k] / n for k in top}, {k: ev[k] / n for k in top}


def main():
    ap = argparse.ArgumentParser(description="RAG 평가")
    ap.add_argument("--collection", default="main")
    ap.add_argument("--compare", action="store_true", help="필터·모드 조합 비교 (E1~E4)")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--top-k", type=int, default=5)
    a = ap.parse_args()

    retr = Retriever(a.collection)
    testset = [json.loads(l) for l in (DATA / "testset.jsonl").open(encoding="utf-8")]
    if a.limit:
        testset = testset[:a.limit]
    n = len(testset)
    print(f"평가셋 {n}건 · 청크 {len(retr.store)}개 · 임베딩 {retr.model}\n")

    # ---------------------------------------------------------- 검색
    if a.compare:
        print("[E] 구성별 비교 (Recall@3 / 근거청크@3)")
        print(f"  {'구성':32s} {'페이지@3':>8s} {'근거청크@3':>10s}")
        for label, mode, filt in [
            ("E1 BM25 평면 (baseline)", "bm25", False),
            ("E2 BM25 + 계층 필터", "bm25", True),
            ("E3 Dense 단독 + 필터", "dense", True),
            ("E4 Hybrid(RRF) + 필터", "hybrid", True),
        ]:
            t0 = time.time()
            rc, evc = retrieval(retr, testset, mode, filt)
            print(f"  {label:32s} {100*rc[3]:7.1f}% {100*evc[3]:9.1f}%   ({time.time()-t0:.0f}초)")
        print()

    print("[R] 검색 (hybrid + 계층 필터)")
    rc, evc = retrieval(retr, testset, "hybrid", True)
    rc_off, evc_off = retrieval(retr, testset, "hybrid", False)
    print(f"  {'':22s}   @1      @3      @5")
    print(f"  {'정답 페이지 (필터 ON)':22s} {100*rc[1]:5.1f}%  {100*rc[3]:5.1f}%  {100*rc[5]:5.1f}%")
    print(f"  {'정답 페이지 (필터 OFF)':22s} {100*rc_off[1]:5.1f}%  {100*rc_off[3]:5.1f}%  {100*rc_off[5]:5.1f}%")
    print(f"  {'근거 청크 (필터 ON)':22s} {100*evc[1]:5.1f}%  {100*evc[3]:5.1f}%  {100*evc[5]:5.1f}%")
    print()

    # ---------------------------------------------------------- 라우팅
    ok = sum(1 for qa in testset
             if route(qa["question"], retr=retr)["business_function"] == qa["business_function"])
    print(f"[Q] 업무 분류 정확도: {ok}/{n} ({100*ok/n:.1f}%)")
    print("  → 계층 필터의 실효 성능 = 분류 정확도 × 필터 ON Recall")
    print(f"     즉 실질 Recall@3 ≈ {100*(ok/n)*rc[3]:.1f}%\n")

    # ---------------------------------------------------------- 답변
    print("[A] 답변 (top-k=%d)" % a.top_k)
    t0 = time.time()
    grounded = cited = answered = 0
    for qa in testset:
        res = ask(retr, qa["question"], top_k=a.top_k)
        if res["status"] != "ok":
            continue
        answered += 1
        # 근거성: 답변의 각 인용 문장이 검색된 청크 안에 실재하는가
        ctx = " ".join(norm(c["text"]) for c in res["chunks"])
        sents = [norm(s.lstrip("- ")) for s in res["answer"].split("\n")
                 if s.strip().startswith("- ")]
        if sents and all(s in ctx for s in sents):
            grounded += 1
        if any(c["url"] == qa["source_url"] for c in res["citations"]):
            cited += 1
    print(f"  응답 생성        {answered}/{n} ({100*answered/n:.1f}%)")
    print(f"  근거성(grounding) {grounded}/{answered} ({100*grounded/max(answered,1):.1f}%) "
          f"— 답변 문장이 전부 근거 청크 안에 실재")
    print(f"  출처 정확도       {cited}/{answered} ({100*cited/max(answered,1):.1f}%) "
          f"— 정답 페이지 URL 을 인용")
    print(f"  ({time.time()-t0:.0f}초)\n")

    # ---------------------------------------------------------- 역할 축
    print("[RB] 역할 축 — P1이 넘긴 숙제")
    rb_ok = 0
    for bf, q, want_role, gold in ROLE_CASES:
        res = ask(retr, q, top_k=5)
        got_role = res.get("role")
        pages = {c["page_id"] for c in res.get("chunks", [])}
        hit = bool(pages & gold)
        rb_ok += hit
        mark = "✓" if hit else "✗"
        print(f"  {mark} {q[:30]:32s} 역할={str(got_role):8s} "
              f"{'정답 페이지 회수' if hit else '실패: ' + str(sorted(pages)[:3])}")
    print(f"  역할별 정답 페이지 회수: {rb_ok}/{len(ROLE_CASES)}")
    print("  (P1 단계 BM25만: 3/4 — 수취인 질의가 착오송금인용 문서를 물어왔다)\n")

    # ---------------------------------------------------------- 범위 밖
    print("[O] 범위 밖 거절")
    refused = 0
    for q in OOS:
        res = ask(retr, q)
        r = res["status"] in ("out_of_scope", "no_evidence")
        refused += r
        print(f"  {'✓ 거절' if r else '✗ 답변함'}  {q}")
    print(f"  정상 거절: {refused}/{len(OOS)}\n")

    over = 0                       # 과잉 거절: 범위 안인데 거절
    for qa in testset:
        if ask(retr, qa["question"])["status"] == "out_of_scope":
            over += 1
    print(f"  과잉 거절(범위 안인데 거절): {over}/{n} ({100*over/n:.1f}%)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
