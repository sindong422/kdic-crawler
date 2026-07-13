"""삭제 정합성 자가검사 — 운영 데이터를 건드리지 않고 샌드박스에서 돈다.

    .venv/bin/python -m admin.test_delete

무엇이 조용히 깨지는가 (이 셋이 검사의 이유다):
  1) 청크만 지우고 벡터를 안 지우면 → 지워진 청크가 검색에 뜬다.
  2) 벡터를 지웠는데 **행 정렬이 어긋나면** → 남은 청크가 남의 벡터를 쓴다.
     이건 개수만 세는 검사로는 절대 못 잡는다. 청크마다 고유 벡터를 박아 놓고 대조한다.
  3) 인벤토리를 안 지우면 → 다음 crawler 실행이 되살리고 verify 가 FAIL 한다.
"""
import json
import shutil
import sys
import tempfile
import zlib
from pathlib import Path

import numpy as np

import rag.store
from admin import ops
from rag.store import Store

DIM = 8


def vec_for(chunk_id):
    """청크마다 고유하고 재현 가능한 벡터. 행이 어긋나면 즉시 드러난다."""
    rs = np.random.RandomState(zlib.crc32(chunk_id.encode()) % (2 ** 31))
    v = rs.rand(DIM).astype(np.float32)
    return v / np.linalg.norm(v)


INV = '''PAGES = [
    {
        "id": "aa", "business": "예금자보호제도", "sub_category": "s", "title": "A",
        "url": "https://x/aa", "required": True, "note": "n", "summary": "요약 A",
    },

    # === 섹션 헤더 — bb 를 지워도 남아야 한다 (뒤따르는 cc 의 분류이기도 하다) ===
    {
        "id": "bb", "business": "예금자보호제도", "sub_category": "s", "title": "B",
        # 이 주석은 bb 의 판정 근거다(중괄호 안) — 항목과 함께 지워져야 한다.
        "url": "https://x/bb", "required": True, "note": "n", "summary": "요약 B",
    },
    {
        "id": "cc", "business": "착오송금 반환 신청", "sub_category": "s", "title": "C",
        "url": "https://x/cc", "required": True, "note": "n", "summary": "요약 C",
    },
]
'''


def build_sandbox(root: Path):
    data = root / "data"
    for d in ("meta", "text", "raw_html", "index"):
        (data / d).mkdir(parents=True, exist_ok=True)

    chunks, corpus = [], []
    for pid, bf in [("aa", "예금자보호제도"), ("bb", "예금자보호제도"), ("cc", "착오송금 반환 신청")]:
        (data / "text" / f"{pid}.txt").write_text(f"{pid} 본문", encoding="utf-8")
        (data / "raw_html" / f"{pid}.html").write_text("<html/>", encoding="utf-8")
        (data / "meta" / f"{pid}.json").write_text(json.dumps({
            "page_id": pid, "parent_doc_id": pid, "business_function": bf,
            "sub_category": "s", "title": pid.upper(), "summary": "요약",
            "source_url": f"https://x/{pid}", "content_type": "content", "ingest": True,
            "char_count": 10, "collected_at": "2026-07-13T00:00:00+09:00",
            "content_sha1": "x", "raw_sha1": "y", "http_status": 200,
            "attachments": [], "external_links": [], "breadcrumb": ["a", "b"],
        }, ensure_ascii=False), encoding="utf-8")
        corpus.append({"page_id": pid, "business_function": bf, "text": f"{pid} 본문"})
        for seq in range(3):                                   # 페이지당 청크 3개
            chunks.append({"chunk_id": f"{pid}::page::{seq:03d}", "parent_doc_id": pid,
                           "business_function": bf, "sub_category": "s", "title": pid.upper(),
                           "source_url": f"https://x/{pid}", "source_type": "page",
                           "unit_title": pid, "seq": seq, "char_count": 5,
                           "collected_at": "2026-07-13T00:00:00+09:00", "text": f"{pid} 청크 {seq}"})

    ops.write_jsonl(data / "chunks.jsonl", chunks)
    ops.write_jsonl(data / "corpus.jsonl", corpus)

    rag.store.INDEX = data / "index"                           # Store 를 샌드박스로 돌린다
    vecs = np.vstack([vec_for(c["chunk_id"]) for c in chunks])
    Store("main").build(chunks, vecs, "fake-model", DIM)

    inv = root / "inventory.py"
    inv.write_text(INV, encoding="utf-8")
    return data, inv


def main():
    root = Path(tempfile.mkdtemp(prefix="kdic_admin_test_"))
    try:
        data, inv = build_sandbox(root)

        assert len(Store("main")) == 9, "준비: 청크 9개"
        assert len(ops.inv_entries(inv)) == 3, "준비: 인벤토리 3건"

        # ---------------------------------------------------------------- 삭제
        out = ops.delete_page("bb", data=data, inv=inv)

        assert out["integrity"]["ok"], f"정합성 실패: {out['integrity']}"
        assert out["deleted"]["chunks"] == 3, out["deleted"]
        assert out["deleted"]["vectors"] == 3, out["deleted"]
        assert out["deleted"]["corpus"] == 1, out["deleted"]
        assert out["deleted"]["inventory"] is True, out["deleted"]

        st = Store("main")
        left = ops.jsonl(data / "chunks.jsonl")

        # (1) 청크·벡터·파일이 함께 사라졌나
        assert len(st) == len(left) == 6, f"index {len(st)} / file {len(left)}"
        assert len(st.vecs) == 6, f"벡터 {len(st.vecs)}행 — 청크와 개수가 다르면 인덱스가 깨진 것"
        assert st.meta["count"] == 6, st.meta
        assert not any(c["parent_doc_id"] == "bb" for c in st.chunks), "인덱스에 bb 잔존"
        assert not any(c["parent_doc_id"] == "bb" for c in left), "chunks.jsonl 에 bb 잔존"
        assert not any(c["page_id"] == "bb" for c in ops.jsonl(data / "corpus.jsonl")), "corpus 잔존"
        for sub, pat in ops.PAGE_FILES:
            assert not (data / sub / pat.format(pid="bb")).exists(), f"{sub} 파일 잔존"

        # (2) ★ 행 정렬 — 남은 청크가 '자기' 벡터를 그대로 쓰고 있나
        #     개수만 맞고 정렬이 틀리면 aa 질의에 cc 문서가 나온다. 개수 검사로는 못 잡는다.
        for i, c in enumerate(st.chunks):
            assert np.allclose(st.vecs[i], vec_for(c["chunk_id"]), atol=1e-6), \
                f"행 {i} 벡터 어긋남: {c['chunk_id']} — 삭제가 벡터 정렬을 깨뜨렸다"

        # (3) 인벤토리에서도 사라졌나 (안 지우면 다음 crawler 가 되살린다)
        ids = [e["id"] for e in ops.inv_entries(inv)]
        assert ids == ["aa", "cc"], ids
        src = inv.read_text(encoding="utf-8")
        assert "bb 의 판정 근거" not in src, "중괄호 안 주석이 항목과 함께 안 지워졌다"
        assert "=== 섹션 헤더" in src, "섹션 헤더까지 지웠다 — 남은 항목들의 분류가 사라진다"
        assert '"id": "aa"' in src and "요약 C" in src, "다른 항목이 손상됐다"

        # ---------------------------------------------------------------- 되돌리기
        stamp = Path(out["backup"]).name
        ops.restore(stamp, data=data, inv=inv)
        st = Store("main")
        assert len(st) == 9, f"복구 후 {len(st)}개"
        assert len(ops.jsonl(data / "chunks.jsonl")) == 9
        assert [e["id"] for e in ops.inv_entries(inv)] == ["aa", "bb", "cc"]
        assert (data / "meta" / "bb.json").exists(), "meta 복구 안 됨"
        for i, c in enumerate(st.chunks):
            assert np.allclose(st.vecs[i], vec_for(c["chunk_id"]), atol=1e-6), "복구 후 정렬 어긋남"

        # ---------------------------------------------------------------- 인벤토리 편집
        src0 = inv.read_text(encoding="utf-8")
        ops.inv_add({"id": "dd", "business": "채무조정 안내", "sub_category": "s", "title": "D",
                     "url": "https://x/dd", "required": True, "note": "n", "summary": "요약 D"}, inv)
        assert [e["id"] for e in ops.inv_entries(inv)] == ["aa", "bb", "cc", "dd"]

        ops.inv_set_expect("dd", "1억원 이하 예금자는", inv)     # 신규 키 추가
        assert next(e for e in ops.inv_entries(inv) if e["id"] == "dd")["expect"] == "1억원 이하 예금자는"
        ops.inv_set_expect("dd", "5천만원 이하 예금자는", inv)   # 기존 키 교체 (한글 줄 — 바이트 오프셋)
        assert next(e for e in ops.inv_entries(inv) if e["id"] == "dd")["expect"] == "5천만원 이하 예금자는"
        assert "요약 A" in inv.read_text(encoding="utf-8"), "expect 갱신이 다른 항목을 건드렸다"

        # add → remove 왕복은 원본을 바이트 단위로 되돌려야 한다
        # (마커 주석·빈 줄이 남으면 인벤토리에 쓰레기가 쌓인다)
        ops.inv_remove("dd", inv)
        assert inv.read_text(encoding="utf-8") == src0, "inv_add → inv_remove 왕복이 원본을 안 되돌린다"

        print("삭제 정합성 OK — 청크·벡터·corpus·meta·인벤토리 동시 삭제 / "
              "벡터 행 정렬 보존 / 백업 복구 / 인벤토리 수술")
        return 0
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
