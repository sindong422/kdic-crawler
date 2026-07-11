"""RAG 적합성 점검 — 수집 데이터가 실제 검색 파이프라인에서 동작하는지 시뮬레이션.

평가셋 65문항을 질의로 chunks.jsonl 에 BM25 검색을 수행한다.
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
        holders = [c["chunk_id"] for c in chunks if ev in norm(c["text"])]
        if not holders:
            ev_split.append(qa["qa_id"])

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
    print(f"질의 {n}건 · 청크 {len(chunks)}개 (적재 7페이지 + 첨부)\n")
    print("[R] 정답 페이지 회수율 (Recall@k)")
    print(f"{'':22s}  @1        @3        @5")
    for mode, label in (("on", "business_function 필터 ON"), ("off", "필터 OFF (평면 검색)")):
        row = "  ".join(f"{hits[(mode,k)]}/{n} {100*hits[(mode,k)]/n:5.1f}%" for k in (1, 3, 5))
        print(f"  {label:24s}{row}")
    print(f"  필터 OFF 시 top-1 이 타 업무 청크: {wrong_bf_top1}/{n} ({100*wrong_bf_top1/n:.1f}%)\n")

    print(f"[E] Evidence 무결성: {n - len(ev_split)}/{n} 근거가 단일 청크 안에 온전히 존재")
    for qid in ev_split:
        print(f"    !! 청크 경계로 쪼개짐: {qid}")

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
