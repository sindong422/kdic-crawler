"""검색 — 하이브리드(BM25 + dense) + 계층 필터 + Parent-Child.

이 프로젝트의 핵심 주장이 여기서 실행된다.
실전프로젝트1 실측: business_function 필터를 끄면 top-1 의 25.4% 가 타 업무 청크였다.
그래서 필터는 '검색 후 자르기' 가 아니라 '검색 전 후보 축소' 다.

RRF(Reciprocal Rank Fusion, Cormack 2009): 점수 스케일이 다른 두 랭킹을 순위로만 합친다.
  score(d) = Σ 1/(k + rank_i(d))
BM25 점수(0~270)와 코사인(0~1)을 직접 더하면 BM25 가 다 이긴다. 순위로 합쳐야 한다.

Parent-Child: 검색은 작은 child 청크로 정밀하게, 답변 생성 시 parent 페이지 전문을 함께 준다.
조건·예외가 top-k 밖으로 밀려 답이 틀리는 걸 막는다(Lost in the Middle 대응).
"""
import json
import math
import re
import unicodedata
from collections import Counter
from pathlib import Path

from . import embed
from .store import Store

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"

K1, B = 1.5, 0.75
RRF_K = 60          # Cormack 2009 권장값


def norm(s):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", s)).strip()


def tokens(s):
    """어절 + 한글 문자 bigram. 한국어는 어미 변화가 심해 어절만으론 매칭이 샌다."""
    out = []
    for m in re.finditer(r"[가-힣]+|[a-z0-9]+", norm(s).lower()):
        w = m.group()
        out.append(w)
        if re.match(r"[가-힣]", w) and len(w) >= 2:
            out.extend(w[i:i + 2] for i in range(len(w) - 1))
    return out


class BM25:
    def __init__(self, docs):
        self.tf = [Counter(tokens(d)) for d in docs]
        self.dl = [sum(c.values()) for c in self.tf]
        self.avgdl = (sum(self.dl) / len(self.dl)) if self.dl else 1
        self.df = Counter()
        for c in self.tf:
            self.df.update(c.keys())
        self.N = max(len(docs), 1)

    def score(self, query, idx):
        q = tokens(query)
        out = []
        for i in idx:
            s = 0.0
            for t in q:
                f = self.tf[i].get(t)
                if not f:
                    continue
                idf = math.log(1 + (self.N - self.df[t] + 0.5) / (self.df[t] + 0.5))
                s += idf * f * (K1 + 1) / (f + K1 * (1 - B + B * self.dl[i] / self.avgdl))
            out.append((s, i))
        return sorted(out, reverse=True)


class Retriever:
    """컬렉션 하나에 대한 검색기. P3 가 컬렉션을 바꿔 가며 A/B 한다."""

    def __init__(self, collection="main"):
        self.store = Store(collection)
        if not len(self.store):
            raise RuntimeError(f"인덱스가 비어 있습니다 — python3 -m rag.index --collection {collection}")
        from .index import embed_text
        self.bm25 = BM25([embed_text(c) for c in self.store.chunks])
        self.model = self.store.meta.get("model", embed.DEFAULT)
        self.by_bf = {}
        for i, c in enumerate(self.store.chunks):
            self.by_bf.setdefault(c["business_function"], []).append(i)
        self.pages = {}
        for p in (DATA / "meta").glob("*.json"):
            m = json.loads(p.read_text(encoding="utf-8"))
            self.pages[m["page_id"]] = m

    # -------------------------------------------------------------- 검색
    def search(self, query, top_k=5, business_function=None, mode="hybrid", rrf_k=RRF_K,
               page_ids=None):
        """mode: hybrid | dense | bm25.  business_function=None 이면 전체(필터 OFF).

        page_ids: 역할 분기용 후보 제한. 역할이 정해졌으면 그 역할의 페이지 안에서만 찾는다.
        왜 '재정렬' 이 아니라 '후보 제한' 인가 —
        재정렬은 이미 검색된 것 안에서 순서만 바꾼다. 수취인 페이지가 애초에 top-k 밖이면
        아무 효과가 없다(실측: 수취인 질의의 top-5 에 수취인 문서가 하나도 없었다).
        """
        idx = self.by_bf.get(business_function, []) if business_function \
            else list(range(len(self.store.chunks)))
        if page_ids:
            pi = set(page_ids)
            idx = [i for i in idx if self.store.chunks[i]["parent_doc_id"] in pi]
        if not idx:
            return []

        ranks = []
        if mode in ("bm25", "hybrid"):
            ranks.append([i for _, i in self.bm25.score(query, idx)])
        if mode in ("dense", "hybrid"):
            qv = embed.encode_query(query, name=self.model)
            sims = self.store.vecs[idx] @ qv
            order = sorted(range(len(idx)), key=lambda j: -sims[j])
            ranks.append([idx[j] for j in order])

        if len(ranks) == 1:
            fused = [(1.0 / (rrf_k + r), i) for r, i in enumerate(ranks[0])]
        else:
            acc = {}
            for rank in ranks:
                for r, i in enumerate(rank):
                    acc[i] = acc.get(i, 0.0) + 1.0 / (rrf_k + r)
            fused = [(s, i) for i, s in acc.items()]
        fused.sort(reverse=True)
        return [(s, self.store.chunks[i]) for s, i in fused[:top_k]]

    # -------------------------------------------------------------- Parent-Child
    def parent(self, chunk):
        """청크의 부모 페이지 문맥. FAQ 는 부모가 게시판 id 라 meta 가 없다 → 청크 자체를 쓴다."""
        m = self.pages.get(chunk["parent_doc_id"])
        if not m:
            return {"page_id": chunk["parent_doc_id"], "title": chunk["title"],
                    "summary": "", "text": chunk["text"], "source_url": chunk["source_url"]}
        txt = (DATA / "text" / f"{m['page_id']}.txt")
        return {"page_id": m["page_id"], "title": m["title"], "summary": m.get("summary", ""),
                "text": txt.read_text(encoding="utf-8") if txt.exists() else chunk["text"],
                "source_url": m["source_url"], "breadcrumb": m.get("breadcrumb", []),
                "attachments": m.get("attachments", []),
                "external_links": m.get("external_links", [])}
