"""청킹 + 코퍼스 생성.

초기 프로토타입은 글자수 기반 단순 청킹(size 500, overlap 100), 문단 경계 우선.
ingest=False(로그인 페이지)는 링크 전용이므로 청크에서 제외한다.
search_ui 페이지는 동적 결과표(수집 시점 첫 페이지만 잡히는 낡은 부분 데이터)를 빼고
상단 정적 안내문만 청크로 만든다.
source_type: page(본문) | page_intro(검색화면 안내문) | attachment(첨부) | faq(FAQ 게시판, data/faq/*.jsonl)
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
SIZE, OVERLAP = 500, 100

# 검색 UI 시작 지점: "…검색하기" 헤딩, "초기화" 버튼, 마크다운 표 중 먼저 나오는 것
SEARCH_UI_MARKER = re.compile(r"(검색하기$|^초기화$|^\|)")


def intro_only(text):
    """search_ui 페이지에서 검색 폼 이전의 정적 안내문만 잘라낸다."""
    lines = text.split("\n")
    for i, ln in enumerate(lines):
        if SEARCH_UI_MARKER.search(ln.strip()):
            return "\n".join(lines[:i]).strip()
    return text


def split(text, size=SIZE, overlap=OVERLAP):
    """문단(빈 줄) 경계를 우선하되, 한 문단이 size 를 넘으면 그 자리에서 자른다."""
    paras = [p.strip() for p in text.split("\n\n") if p.strip()]
    chunks, buf = [], ""
    for p in paras:
        while len(p) > size:
            if buf:
                chunks.append(buf); buf = ""
            chunks.append(p[:size]); p = p[size - overlap:]
        if len(buf) + len(p) + 2 <= size:
            buf = f"{buf}\n\n{p}" if buf else p
        else:
            chunks.append(buf)
            tail = buf[-overlap:] if overlap else ""
            buf = f"{tail}\n\n{p}" if tail else p
    if buf:
        chunks.append(buf)
    return [c.strip() for c in chunks if c.strip()]


def main():
    metas = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((DATA / "meta").glob("*.json"))]
    chunks, corpus = [], []

    for m in metas:
        text = (DATA / "text" / f"{m['page_id']}.txt").read_text(encoding="utf-8")
        att_dir = DATA / "att_text" / m["page_id"]
        att_files = sorted(att_dir.glob("*.md")) if att_dir.exists() else []

        corpus.append({
            "page_id": m["page_id"],
            "business_function": m["business_function"],
            "sub_category": m["sub_category"],
            "title": m["title"],
            "summary": m.get("summary", ""),
            "source_url": m["source_url"],
            "content_type": m["content_type"],
            "ingest": m["ingest"],
            "char_count": m["char_count"],
            "attachment_count": len(m["attachments"]),
            "attachment_text_count": len(att_files),
            "collected_at": m["collected_at"],
            "content_sha1": m["content_sha1"],
            "text": text,
        })
        if not m["ingest"]:
            continue

        if m["content_type"] == "search_ui":
            units = [("page_intro", m["title"], intro_only(text))]
        else:
            units = [("page", m["title"], text)]
        units += [("attachment", f.stem, f.read_text(encoding="utf-8")) for f in att_files]

        for source_type, unit_title, body in units:
            for seq, c in enumerate(split(body)):
                chunks.append({
                    "chunk_id": f"{m['page_id']}::{source_type}::{unit_title}::{seq:03d}"
                    if source_type == "attachment" else f"{m['page_id']}::{source_type}::{seq:03d}",
                    "parent_doc_id": m["page_id"],
                    "business_function": m["business_function"],
                    "sub_category": m["sub_category"],
                    "title": m["title"],
                    "source_url": m["source_url"],
                    "source_type": source_type,
                    "unit_title": unit_title,
                    "seq": seq,
                    "char_count": len(c),
                    "text": c,
                })

    # FAQ 게시판 (faq_crawler.py 산출물이 있으면 Q&A 1건 = 1청크로 합류)
    # TOP10 게시판은 업무별 게시판의 최다조회 항목 모음이라 질문이 중복된다
    # → 질문 기준 dedupe, 알파벳 순회로 업무별 게시판이 먼저 남는다 (faq_top10 이 마지막)
    faq_dir = DATA / "faq"
    n_faq = 0
    seen_q = set()
    if faq_dir.exists():
        for fp in sorted(faq_dir.glob("*.jsonl")):
            for line in fp.read_text(encoding="utf-8").splitlines():
                r = json.loads(line)
                qkey = " ".join(r["question"].split())
                if qkey in seen_q:
                    continue
                seen_q.add(qkey)
                body = f"질문: {r['question']}\n답변: {r['answer']}"
                for seq, c in enumerate(split(body)):
                    chunks.append({
                        "chunk_id": f"{r['page_id']}::faq::{r['faq_id']}::{seq:03d}",
                        "parent_doc_id": r["page_id"],
                        "business_function": r["business_function"],
                        "sub_category": r["sub_category"],
                        "title": r["title"],
                        "source_url": r["source_url"],
                        "source_type": "faq",
                        "unit_title": r["question"][:60],
                        "seq": seq,
                        "char_count": len(c),
                        "text": c,
                    })
                    n_faq += 1

    with (DATA / "chunks.jsonl").open("w", encoding="utf-8") as f:
        for c in chunks:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")
    with (DATA / "corpus.jsonl").open("w", encoding="utf-8") as f:
        for c in corpus:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")

    by_src = {}
    for c in chunks:
        by_src[c["source_type"]] = by_src.get(c["source_type"], 0) + 1
    print(f"corpus {len(corpus)}행 (적재대상 {sum(c['ingest'] for c in corpus)})")
    print(f"chunks {len(chunks)}개  {by_src}")


if __name__ == "__main__":
    main()
