"""인덱싱 — chunks.jsonl → 벡터 스토어.

실전프로젝트1의 산출물을 그대로 받는다. 계층 메타(business_function, parent_doc_id 등)를
payload 로 **빠짐없이** 보존해야 한다. 하나라도 빠지면 계층 필터·Parent-Child·출처 표시가 죽는다.

특별 취급이 필요한 청크(P1 이 태깅해 준 것):
  video_transcript  STT 자동 인식 결과. is_verbatim=False. 인용 시 영상 URL + 고지 필수
  time_caveat       옛 보호한도(5천만원)를 시점 없이 말하는 청크. 인용 시 시점 명시 필수
  guide             첨부 서식 다운로드 안내. 직접 URL 이 없다는 사실이 여기 적혀 있다
  record            동적 조회표 1행 (지급대행점 2,153곳 등)
→ 인덱싱은 전부 넣되, 답변기가 필드를 보고 분기한다. 여기서 버리면 안 된다.

    python3 -m rag.index                     # main 컬렉션 재구축
    python3 -m rag.index --collection test   # 파라미터 테스트용 별도 컬렉션
"""
import argparse
import json
import sys
import time
from pathlib import Path

from . import embed
from .store import Store

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"


def load_chunks():
    return [json.loads(l) for l in (DATA / "chunks.jsonl").open(encoding="utf-8")]


def embed_text(c):
    """무엇을 임베딩할 것인가.

    본문만 넣으면 안 된다 — 조회표 레코드("은행명: 하나 / 지점명: 세종중앙금융센터")는
    본문만으로는 무슨 표인지 알 수 없다. 제목·하위분류를 앞에 붙여 문맥을 준다.
    (검색 대상은 이 문자열이고, 사용자에게 보여 줄 때는 원문 text 를 쓴다)
    """
    head = f"{c['business_function']} > {c['sub_category']} > {c['title']}"
    return f"{head}\n{c['text']}"


def main():
    ap = argparse.ArgumentParser(description="chunks.jsonl → 벡터 인덱스")
    ap.add_argument("--collection", default="main")
    ap.add_argument("--model", default=embed.DEFAULT)
    ap.add_argument("--limit", type=int, help="테스트용: 앞 N개만")
    a = ap.parse_args()

    chunks = load_chunks()
    if a.limit:
        chunks = chunks[:a.limit]
    print(f"청크 {len(chunks)}개 · 모델 {a.model}")

    t0 = time.time()
    vecs = embed.encode([embed_text(c) for c in chunks], kind="passage", name=a.model, show=True)
    dim = vecs.shape[1]
    print(f"임베딩 완료 {vecs.shape} · {time.time()-t0:.1f}초")

    st = Store(a.collection).build(chunks, vecs, a.model, dim)
    print(f"인덱스 저장: data/index/{a.collection}/ ({len(st)}청크, {dim}차원)")

    by = {}
    for c in chunks:
        by[c["source_type"]] = by.get(c["source_type"], 0) + 1
    print(f"  source_type: {by}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
