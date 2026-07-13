"""벡터 스토어 — numpy 기반 정확 검색.

왜 Chroma/FAISS/Qdrant 를 안 쓰나:
  청크가 3,662개다. 벡터 3,662 × 768 = 11MB. 전수 내적이 1ms 안에 끝난다.
  ANN 인덱스는 '근사' 라서 정확도를 잃는데, 이 규모에서 얻을 속도가 없다.
  의존성 하나 안 늘리고 정확 검색을 한다. 수십만 건이 되면 그때 바꾼다.

P3(관리자)가 요구하는 것을 여기서 받는다:
  - collection: 파라미터 테스트용 별도 컬렉션(운영 인덱스를 건드리지 않고 비교)
  - upsert / delete: 데이터 추가·삭제 (벡터·메타·BM25 가 함께 갱신돼야 정합이 맞는다)
저장: data/index/<collection>/{vectors.npy, chunks.jsonl, meta.json}
"""
import json
import shutil
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
INDEX = ROOT / "data" / "index"


class Store:
    def __init__(self, collection="main"):
        self.collection = collection
        self.dir = INDEX / collection
        self.chunks = []
        self.vecs = np.zeros((0, 0), dtype=np.float32)
        self.meta = {}
        if (self.dir / "chunks.jsonl").exists():
            self.load()

    # ------------------------------------------------------------------ 영속화
    def load(self):
        self.chunks = [json.loads(l) for l in (self.dir / "chunks.jsonl").open(encoding="utf-8")]
        self.vecs = np.load(self.dir / "vectors.npy")
        self.meta = json.loads((self.dir / "meta.json").read_text(encoding="utf-8"))
        return self

    def save(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        with (self.dir / "chunks.jsonl").open("w", encoding="utf-8") as f:
            for c in self.chunks:
                f.write(json.dumps(c, ensure_ascii=False) + "\n")
        np.save(self.dir / "vectors.npy", self.vecs)
        (self.dir / "meta.json").write_text(
            json.dumps(self.meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return self

    def drop(self):
        if self.dir.exists():
            shutil.rmtree(self.dir)

    # ------------------------------------------------------------------ 쓰기
    def build(self, chunks, vecs, model_name, dim):
        """전체 재구축. 벡터는 이미 L2 정규화돼 있어야 한다(내적 = 코사인)."""
        assert len(chunks) == len(vecs), f"청크 {len(chunks)} != 벡터 {len(vecs)}"
        self.chunks = list(chunks)
        self.vecs = np.asarray(vecs, dtype=np.float32)
        self.meta = {"model": model_name, "dim": dim, "count": len(chunks)}
        return self.save()

    def upsert(self, chunks, vecs):
        """chunk_id 기준 갱신·추가. P3 의 '신규 URL 추가' 가 이걸 부른다."""
        by_id = {c["chunk_id"]: i for i, c in enumerate(self.chunks)}
        add_c, add_v = [], []
        for c, v in zip(chunks, np.asarray(vecs, dtype=np.float32)):
            i = by_id.get(c["chunk_id"])
            if i is None:
                add_c.append(c)
                add_v.append(v)
            else:
                self.chunks[i] = c
                self.vecs[i] = v
        if add_c:
            self.chunks += add_c
            self.vecs = np.vstack([self.vecs, np.asarray(add_v, dtype=np.float32)]) \
                if len(self.vecs) else np.asarray(add_v, dtype=np.float32)
        self.meta["count"] = len(self.chunks)
        return self.save()

    def delete_pages(self, page_ids):
        """페이지 단위 삭제. 청크만 지우면 벡터가 남아 정합이 깨지므로 함께 지운다."""
        page_ids = set(page_ids)
        keep = [i for i, c in enumerate(self.chunks) if c["parent_doc_id"] not in page_ids]
        n = len(self.chunks) - len(keep)
        self.chunks = [self.chunks[i] for i in keep]
        self.vecs = self.vecs[keep] if len(self.vecs) else self.vecs
        self.meta["count"] = len(self.chunks)
        self.save()
        return n

    # ------------------------------------------------------------------ 읽기
    def search(self, qvec, top_k=10, business_function=None, source_types=None, page_ids=None):
        """코사인 유사도 상위 k. business_function 필터가 이 프로젝트의 핵심이다.

        필터를 '검색 후 자르기' 가 아니라 '검색 전 후보 축소' 로 하는 이유:
        후보를 안 줄이면 타 업무 청크가 top-k 를 채워 버린다(실측 25.4%).
        page_ids 는 역할 분기용 — 역할이 정해지면 그 역할의 페이지로 후보를 좁힌다.
        """
        if not len(self.chunks):
            return []
        idx = np.arange(len(self.chunks))
        if business_function:
            idx = idx[[self.chunks[i]["business_function"] == business_function for i in idx]]
        if page_ids:
            pi = set(page_ids)
            idx = idx[[self.chunks[i]["parent_doc_id"] in pi for i in idx]]
        if source_types:
            st = set(source_types)
            idx = idx[[self.chunks[i]["source_type"] in st for i in idx]]
        if not len(idx):
            return []
        sims = self.vecs[idx] @ np.asarray(qvec, dtype=np.float32)
        order = np.argsort(-sims)[:top_k]
        return [(float(sims[o]), self.chunks[idx[o]]) for o in order]

    def __len__(self):
        return len(self.chunks)
