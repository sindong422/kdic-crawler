"""청킹 + 코퍼스 생성.

초기 프로토타입은 글자수 기반 단순 청킹(size 500, overlap 100), 문단 경계 우선.
ingest=False(로그인 페이지)는 링크 전용이므로 청크에서 제외한다.
search_ui 페이지는 동적 결과표(수집 시점 첫 페이지만 잡히는 낡은 부분 데이터)를 빼고
상단 정적 안내문만 청크로 만든다.
source_type: page(본문) | page_intro(검색화면 안내문) | attachment(첨부) | faq(FAQ 게시판, data/faq/*.jsonl)
"""
import json
import os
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


def _cut_lines(block, size, overlap):
    """긴 블록을 '줄 경계'로 자른다. 단어 중간에서 자르지 않는 게 핵심."""
    out, buf = [], ""
    for line in block.split("\n"):
        if buf and len(buf) + len(line) + 1 > size:
            out.append(buf)
            tail = buf[-overlap:] if overlap else ""
            buf = f"{tail}\n{line}" if tail else line
        else:
            buf = f"{buf}\n{line}" if buf else line
    if buf:
        out.append(buf)
    return out


def split(text, size=SIZE, overlap=OVERLAP):
    """절('## ' 헤딩) 경계를 우선해 자르고, 각 청크 앞에 그 절의 헤딩을 프리픽스로 남긴다.

    왜 헤딩 프리픽스가 필요한가: 구비서류 페이지는 '01 본인 / 02 대리인 / 05 사망 상속인' 처럼
    신청인 유형별로 서류가 다르다. 헤딩이 첫 청크에만 남으면 뒤 청크는 '어느 신청인 얘긴지'
    알 수 없어, 챗봇이 대리인 질문에 상속인 서류를 답하게 된다(실측된 위험).
    """
    # 절 단위로 쪼갠다: (헤딩, 본문)
    sections, head, buf = [], "", []
    for line in text.split("\n"):
        if line.startswith("## "):
            if head or buf:
                sections.append((head, "\n".join(buf).strip()))
            head, buf = line[3:].strip(), []
        else:
            buf.append(line)
    if head or buf:
        sections.append((head, "\n".join(buf).strip()))

    chunks = []
    for head, bodytext in sections:
        block = f"## {head}\n{bodytext}".strip() if head else bodytext.strip()
        if not block:
            continue
        if len(block) <= size:
            chunks.append(block)
            continue
        # 절이 길면 줄 경계로 나누되, 조각마다 헤딩을 다시 붙인다
        for i, piece in enumerate(_cut_lines(bodytext, size - len(head) - 4, overlap)):
            chunks.append(f"## {head}\n{piece}".strip() if head else piece.strip())
    return [c.strip() for c in chunks if c.strip()]


def guide_text(m):
    """페이지에서 '무엇을 할 수 있는지'를 meta 의 사실만으로 조립한다.

    왜 필요한가: 첨부 서식 청크의 text 는 서식 '내용'뿐이라, "위임장 양식 어디서 받나요?" 에
    챗봇이 답할 근거가 없다. 게다가 이 사이트 첨부는 JS 다운로드라 '직접 URL 이 아예 없어서',
    안내가 없으면 챗봇이 존재하지 않는 링크를 지어낸다(실측 위험).
    바깥 링크(신청·조회 화면)도 meta 에만 있고 청크엔 안 실려 챗봇이 못 쓴다.
    """
    lines = []
    atts = m.get("attachments") or []
    if atts:
        forms = {}
        for a in atts:
            if "file_name" not in a:
                continue
            stem, ext = os.path.splitext(a["file_name"])
            forms.setdefault(stem, set()).add(ext.lstrip(".").upper())
        if forms:
            lines.append(f"## {m['title']} — 서식 다운로드 안내")
            lines.append(f"아래 서식은 이 페이지({m['source_url']})에서 내려받을 수 있습니다.")
            for stem, exts in forms.items():
                lines.append(f"- {stem} ({'/'.join(sorted(exts))})")
            lines.append("다운로드는 페이지의 [다운로드] 버튼으로만 가능하며, 파일 직접 링크는 제공되지 않습니다.")
    links = m.get("external_links") or []
    if links:
        lines.append("" if lines else "")
        lines.append(f"## {m['title']} — 관련 링크")
        for l in links:
            lines.append(f"- {l['text']}: {l['url']}")
    return "\n".join(lines).strip()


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
                    "collected_at": m["collected_at"],   # 언제 수집한 값인지 (시점성 수치 오답 방지)
                    "text": c,
                })

        # 안내 청크: 이 페이지에서 '무엇을 할 수 있는지'(서식 다운로드·바깥 링크).
        # 사람이 창작한 문장이 아니라 meta 의 사실(서식명·확장자·URL)을 기계가 조립한 것이다.
        # (기계 조립 O / 사람 창작 X — 각 조각을 원문·메타와 대조할 수 있다)
        g = guide_text(m)
        if g:
            chunks.append({
                "chunk_id": f"{m['page_id']}::guide::000",
                "parent_doc_id": m["page_id"],
                "business_function": m["business_function"],
                "sub_category": m["sub_category"],
                "title": m["title"],
                "source_url": m["source_url"],
                "source_type": "guide",
                "unit_title": "서식 다운로드·관련 링크 안내",
                "seq": 0,
                "char_count": len(g),
                "collected_at": m["collected_at"],
                "text": g,
            })

    # 동적 조회표 (fetch_dyntable.py 산출물). 표 1행 = 1청크.
    # 왜 1행 1청크인가: "토마토2저축은행 지급대상인가요? 연락처는요?" 같은 조회형 질문은
    # 회사 단위로 검색돼야 맞다. 표 전체를 한 청크로 넣으면 특정 회사 질의에 안 걸린다.
    dyn_dir = DATA / "dyn"
    if dyn_dir.exists():
        for fp in sorted(dyn_dir.glob("*.jsonl")):
            for line in fp.read_text(encoding="utf-8").splitlines():
                r = json.loads(line)
                text = "\n".join(f"{k}: {v}" for k, v in r["fields"].items() if v)
                chunks.append({
                    "chunk_id": f"{r['page_id']}::record::{r['record_id']}",
                    "parent_doc_id": r["page_id"],
                    "business_function": r["business_function"],
                    "sub_category": r["sub_category"],
                    "title": r["title"],
                    "source_url": r["source_url"],
                    "source_type": "record",
                    "unit_title": next(iter(r["fields"].values()), ""),
                    "seq": 0,
                    "char_count": len(text),
                    "collected_at": r["collected_at"],   # 조회 데이터는 시점이 특히 중요
                    "text": text,
                })

    # FAQ 게시판 (faq_crawler.py 산출물이 있으면 Q&A 1건 = 1청크로 합류)
    # TOP10 게시판은 업무별 게시판의 최다조회 항목 모음이라 질문이 중복된다
    # → 질문 기준 dedupe, 알파벳 순회로 업무별 게시판이 먼저 남는다 (faq_top10 이 마지막)
    faq_dir = DATA / "faq"
    seen_q = set()
    if faq_dir.exists():
        for fp in sorted(faq_dir.glob("*.jsonl")):
            for line in fp.read_text(encoding="utf-8").splitlines():
                r = json.loads(line)
                qkey = " ".join(r["question"].split())
                if qkey in seen_q:
                    continue
                seen_q.add(qkey)
                # FAQ 는 Q&A 1건 = 1청크. 자르지 않는다 —
                # 계산 사례(예1/예2)가 다음 청크로 넘어가면 챗봇이 원칙만 읊고 금액을 틀린다.
                body = f"질문: {r['question']}\n답변: {r['answer']}"
                chunks.append({
                    "chunk_id": f"{r['page_id']}::faq::{r['faq_id']}",
                    "parent_doc_id": r["page_id"],
                    "business_function": r["business_function"],
                    "sub_category": r["sub_category"],
                    "title": r["title"],
                    "source_url": r["source_url"],
                    "source_type": "faq",
                    "unit_title": r["question"][:60],
                    "seq": 0,
                    "char_count": len(body),
                    "collected_at": r.get("collected_at", ""),
                    "text": body,
                })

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
