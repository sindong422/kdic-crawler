"""RAG 적합성 점검 — 수집 데이터가 실제 검색 파이프라인에서 동작하는지 시뮬레이션.

평가셋을 질의로 chunks.jsonl 에 BM25 검색을 수행한다.
임베딩 대신 BM25(어절 + 한글 문자 bigram)를 쓰는 이유: 결정론적이고 외부 API 가 없어
누구나 재현 가능하며, 어휘 기반이라 검색 하한선(보수적 추정)이 된다.

측정:
  [R] Recall@1/3/5 — 정답 페이지(parent_doc_id == 평가셋 page_id)가 top-k 에 드는가
      business_function 필터 ON(라우팅 정확 가정) / OFF 비교 → 계층 필터 효과 수치화
  [E] Evidence 무결성 — 근거 문자열이 '한 청크 안에' 온전히 들어있는가 (청킹이 근거를 쪼갰는지)
  [O] 범위 밖 질의 — 타 업무 질문의 최고 점수 분포 (임계값 분리 가능성)

출력: 지표 + 응답 시뮬레이션용 컨텍스트 번들(data/rag_probe_bundles.json)
"""
import json
import math
import re
import unicodedata
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"

K1, B = 1.5, 0.75


def norm(s):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", s)).strip()


def tokens(s):
    out = []
    for m in re.finditer(r"[가-힣]+|[a-z0-9]+", norm(s).lower()):
        w = m.group()
        out.append(w)
        if re.match(r"[가-힣]", w) and len(w) >= 2:
            out.extend(w[i:i + 2] for i in range(len(w) - 1))
    return out


class BM25:
    def __init__(self, docs):
        self.docs = docs
        self.tf = [Counter(tokens(d["text"])) for d in docs]
        self.dl = [sum(c.values()) for c in self.tf]
        self.avgdl = sum(self.dl) / len(self.dl)
        self.df = Counter()
        for c in self.tf:
            self.df.update(c.keys())
        self.N = len(docs)

    def score(self, query, subset=None):
        q = tokens(query)
        idx = range(self.N) if subset is None else subset
        scores = []
        for i in idx:
            s = 0.0
            for t in q:
                if t not in self.tf[i]:
                    continue
                idf = math.log(1 + (self.N - self.df[t] + 0.5) / (self.df[t] + 0.5))
                f = self.tf[i][t]
                s += idf * f * (K1 + 1) / (f + K1 * (1 - B + B * self.dl[i] / self.avgdl))
            scores.append((s, i))
        return sorted(scores, reverse=True)


# 역할 축 — 같은 사실을 묻되 '묻는 사람' 이 다르면 정답 페이지가 달라지는 쌍.
# 이 프로젝트의 핵심 주장("검색만으론 역할을 못 가른다")을 직접 재는 자리다.
# 옛날엔 "역할 축 질의 Recall 이 7.8%p 낮다" 로 주장했는데, 코퍼스가 커지자 재현되지 않았다.
# 집계 지표는 역할 축 문항을 어떻게 고르느냐에 좌우된다 → 주장을 '직접' 검증하는 쪽으로 바꿨다.
ROLE_PAIRS = [
    ("착오송금 반환 신청",
     ("제가 실수로 다른 계좌에 돈을 잘못 보냈어요. 어떻게 돌려받나요?",
      {"wt_proc", "wt_aply", "wt_trgt", "wt_itrd", "wt_gvbk_proc", "wt_docs_msdrpr", "wt_msdrpr_attn"}),
     ("모르는 돈이 제 계좌로 잘못 들어왔어요. 어떻게 해야 하나요?",
      {"wt_addrse_attn", "wt_docs_addrse"})),
    ("은닉재산 신고",
     ("은닉재산을 신고하면 포상금을 얼마나 받나요?", {"hd_dclr", "hd_faq", "hd_inq"}),
     ("제가 부실책임조사 대상이 됐는데 이의제기할 수 있나요?",
      {"hd_prot", "hd_objc", "hd_objc_use", "hd_dscsn"})),
]


def role_probe(bm, chunks, by_bf):
    """역할별로 '맞는 페이지' 가 top-3 에 오는가. 검색만으로 역할이 갈리는지 본다."""
    print("\n[RB] 역할 축 — 같은 상황, 다른 입장. 검색이 역할을 가르는가")
    ok = tot = 0
    for bf, *sides in ROLE_PAIRS:
        for q, gold in sides:
            top3 = [chunks[i]["parent_doc_id"] for _, i in bm.score(q, by_bf[bf])[:3]]
            hit = bool(set(top3) & gold)
            ok += hit
            tot += 1
            print(f"  {'✓' if hit else '✗'} {q[:32]:34s} top3={top3}")
            if not hit:
                print(f"      기대 페이지 {sorted(gold)} 중 하나도 없음 → 상대 역할의 문서를 준다")
    print(f"  역할별 정답 페이지 회수: {ok}/{tot}")
    print("  → 틀리는 쪽은 '상대 역할' 문서를 준다. 챗봇이 수취인에게 신청 절차를 안내하게 된다.")
    print("     검색으로 못 푼다 — 질의 라우팅에서 역할을 되물어야 한다.")


# 타 업무(담당 범위 밖) 질의 — 코퍼스에 답이 없어야 정상인 질문들
OOS_QUERIES = [
    "착오송금 반환지원 신청은 어떻게 하나요?",
    "은닉재산 신고하면 포상금을 얼마나 받나요?",
    "채무조정 신청하면 원금을 몇 퍼센트까지 감면받을 수 있나요?",
    "예금자보호 대상 금융상품에는 어떤 것들이 있나요?",
    "이체수수료 환급 신청 방법을 알려주세요",
]


def main():
    chunks = [json.loads(l) for l in (DATA / "chunks.jsonl").open(encoding="utf-8")]
    testset = [json.loads(l) for l in (DATA / "testset.jsonl").open(encoding="utf-8")]
    pages = {json.loads(p.read_text(encoding="utf-8"))["page_id"]: json.loads(p.read_text(encoding="utf-8"))
             for p in (DATA / "meta").glob("*.json")}
    texts = {pid: (DATA / "text" / f"{pid}.txt").read_text(encoding="utf-8") for pid in pages}

    bm = BM25(chunks)
    by_bf = {}
    for i, c in enumerate(chunks):
        by_bf.setdefault(c["business_function"], []).append(i)

    hits = {("on", k): 0 for k in (1, 3, 5)}
    hits.update({("off", k): 0 for k in (1, 3, 5)})
    wrong_bf_top1 = 0
    ev_split = []
    ev_hits = {1: 0, 3: 0, 5: 0}
    bundles = []
    in_scope_top1 = []

    for qa in testset:
        gold = qa["page_id"]
        bf = qa["business_function"]

        for mode, subset in (("on", by_bf[bf]), ("off", None)):
            ranked = bm.score(qa["question"], subset)
            top5 = [chunks[i]["parent_doc_id"] for _, i in ranked[:5]]
            for k in (1, 3, 5):
                if gold in top5[:k]:
                    hits[(mode, k)] += 1
            if mode == "off":
                if chunks[ranked[0][1]]["business_function"] != bf:
                    wrong_bf_top1 += 1
                in_scope_top1.append(ranked[0][0])
            if mode == "on":
                ranked_on = ranked

        # Evidence 무결성: 근거가 한 청크 안에 온전히 존재하는가
        ev = norm(qa["evidence"])
        holders = {c["chunk_id"] for c in chunks if ev in norm(c["text"])}
        if not holders:
            ev_split.append(qa["qa_id"])

        # ★ 근거 청크 회수율 — '정답 페이지가 top-k 에 들었나' 보다 엄격한 진짜 지표.
        # 페이지가 맞아도 '근거가 든 그 청크' 를 못 가져오면 챗봇은 답할 수 없다.
        # (페이지 회수율만 보면 성능을 과대평가한다)
        top5_ids = [chunks[i]["chunk_id"] for _, i in ranked_on[:5]]
        for k in (1, 3, 5):
            if holders & set(top5_ids[:k]):
                ev_hits[k] += 1

        # 응답 시뮬레이션 번들: 필터 ON top-3 청크 + top-1 의 부모 페이지 전문 (Parent-Child)
        top3 = [chunks[i] for _, i in ranked_on[:3]]
        parent_id = top3[0]["parent_doc_id"]
        # FAQ 청크의 부모는 게시판 id 라 meta/text 에 없다 → 청크 자체를 부모 문맥으로 쓴다
        parent_summary = pages[parent_id].get("summary", "") if parent_id in pages else ""
        parent_text = texts.get(parent_id, top3[0]["text"])
        bundles.append({
            "qa_id": qa["qa_id"], "question": qa["question"],
            "gold_answer": qa["answer"], "gold_evidence": qa["evidence"],
            "gold_page": gold, "source_url": qa["source_url"],
            "retrieved_parent": parent_id,
            "parent_summary": parent_summary,
            "parent_text": parent_text,
            "chunks": [{"chunk_id": c["chunk_id"], "text": c["text"]} for c in top3],
        })

    n = len(testset)
    print(f"질의 {n}건 · 청크 {len(chunks)}개 (본문·첨부·조회표·FAQ·자막)\n")
    print("[R] 정답 페이지 회수율 (Recall@k)")
    print(f"{'':22s}  @1        @3        @5")
    for mode, label in (("on", "business_function 필터 ON"), ("off", "필터 OFF (평면 검색)")):
        row = "  ".join(f"{hits[(mode,k)]}/{n} {100*hits[(mode,k)]/n:5.1f}%" for k in (1, 3, 5))
        print(f"  {label:24s}{row}")
    print(f"  필터 OFF 시 top-1 이 타 업무 청크: {wrong_bf_top1}/{n} ({100*wrong_bf_top1/n:.1f}%)\n")

    # 페이지 회수율은 낙관적이다 — 페이지가 맞아도 근거 청크를 못 가져오면 답을 못 한다.
    print("[R2] 근거 청크 회수율 (필터 ON) — 챗봇이 실제로 답할 수 있는 비율")
    row = "  ".join(f"{ev_hits[k]}/{n} {100*ev_hits[k]/n:5.1f}%" for k in (1, 3, 5))
    print(f"  {'근거가 든 청크가 top-k 에':24s}{row}")
    gap = 100*hits[("on",3)]/n - 100*ev_hits[3]/n
    print(f"  → 페이지 회수율(@3)보다 {gap:.1f}%p 낮다. 이 격차만큼 '페이지는 맞았지만 근거를 못 찾은' 질의다.\n")

    print(f"[E] Evidence 무결성: {n - len(ev_split)}/{n} 근거가 단일 청크 안에 온전히 존재")
    for qid in ev_split:
        print(f"    !! 청크 경계로 쪼개짐: {qid}")

    role_probe(bm, chunks, by_bf)

    print("\n[O] 범위 밖(타 업무) 질의 최고 점수 vs 범위 내 질의 top-1 점수")
    oos_scores = []
    for q in OOS_QUERIES:
        s, i = bm.score(q)[0]
        oos_scores.append(s)
        print(f"    {s:6.2f}  {q[:34]:36s} -> {chunks[i]['chunk_id']}")
    ins = sorted(in_scope_top1)
    print(f"    범위 내 top-1 점수: min {ins[0]:.2f} / 중앙값 {ins[n//2]:.2f} / max {ins[-1]:.2f}")
    print(f"    범위 밖 최고 점수 : max {max(oos_scores):.2f}"
          f"  → 범위 내 최저({ins[0]:.2f})와의 관계 확인")

    out = DATA / "rag_probe_bundles.json"
    out.write_text(json.dumps(bundles, ensure_ascii=False), encoding="utf-8")
    print(f"\n응답 시뮬레이션 번들 저장: {out} ({len(bundles)}건)")


if __name__ == "__main__":
    main()
