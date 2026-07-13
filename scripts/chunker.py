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

import pii
from inventory import PAGES

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
SIZE, OVERLAP = 500, 100

# 검색 UI 시작 지점: "…검색하기" 헤딩, "초기화" 버튼, 마크다운 표 중 먼저 나오는 것
SEARCH_UI_MARKER = re.compile(r"(검색하기$|^초기화$|^\|)")


def strip_result_table(text):
    """search_ui 페이지에서 '수집 시점의 첫 페이지 결과표' 만 뺀다.

    예전엔 '검색 폼 앞부분만' 잘라 썼다. 두 가지가 틀렸다(실측):
      1) 지급대행점 조회(ms_agent_inq)는 검색 폼이 맨 앞이고 설명문이 뒤에 있다.
         → 앞부분만 취하니 잘라낸 결과가 '빈 문자열' 이라 청크가 0개였다.
            예금보험금·가지급금·개산지급금 '정의' 가 통째로 사라졌다.
      2) 버려야 할 건 안내문이 아니라 '낡은 부분 결과표' 다.
         전량은 fetch_dyntable 이 record 청크로 따로 넣으므로 여기선 표만 빼면 된다.

    즉 표(마크다운 파이프 행)와 표 캡션만 지우고 나머지 산문은 전부 살린다.
    """
    out, prev_blank = [], True
    for ln in text.split("\n"):
        s = ln.strip()
        if s.startswith("|"):                       # 결과표 본체 (전량은 record 청크에 있다)
            continue
        if s.endswith("항목으로 구성된") or "항목으로 구성된" in s and s.endswith("표"):
            continue                                # 표 캡션(접근성 텍스트) — 내용이 아니다
        if not s and prev_blank:
            continue
        out.append(ln)
        prev_blank = not s
    return "\n".join(out).strip()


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


# ------------------------------------------------------------------ 역할 태그
#
# 왜 필요한가 (실전프로젝트2를 만들고 나서 알았다):
#   같은 페이지 안에서도 절(## 헤딩)마다 '누구 얘긴지' 가 다르다.
#   구비서류 페이지는 "01 본인 / 02 대리인 / 05 사망 상속인" 별로 서류가 다르다.
#   챗봇은 이 역할로 검색을 좁혀야 하는데, 헤딩 '문자열' 로만 있고 '필드' 로는 없었다.
#   그래서 P2 가 41개 역할 축을 코드에 손으로 옮겨 적어야 했다(prefer_pages 하드코딩).
#   여기서 태그를 달면 라우팅이 데이터 기반이 된다.
ROLE_PATTERNS = [
    ("본인",       r"본인이\s*(찾|신청|수령)|예금자\s*본인|신고인|착오송금인|주채무자"),
    ("대리인",     r"대리인|위임받은|법정대리"),
    ("상속인",     r"상속인|사망한?\s*경우|피상속인"),
    ("미성년자",   r"미성년|친권자|후견인"),
    ("수취인",     r"수취인|잘못\s*받은|착오송금\s*수취"),
    ("보증채무자", r"보증채무자|연대보증"),
    ("피조사자",   r"피조사자|조사\s*대상|이의제기|소명"),
    ("국외거주",   r"국외\s*거주|해외\s*거주|재외국민"),
    ("군복무",     r"군\s*복무|현역"),
]


def role_of(text):
    """청크의 헤딩(첫 '## ' 줄)에서 신청인 유형을 뽑는다. 없으면 None."""
    head = next((l[3:] for l in text.split("\n") if l.startswith("## ")), "")
    if not head:
        return None
    for role, pat in ROLE_PATTERNS:
        if re.search(pat, head):
            return role
    return None


# 검색 폼의 UI 라벨. 청크에 남으면 검색 노이즈가 된다.
# 실측: dp_fnst_srch 의 page_intro 에 "검색 / 초기화 / 다음 페이지 / 1 2 3 4 5" 가 그대로 있었다.
UI_LABEL = re.compile(r"^(검색|초기화|전\s*체|검색하기|다음 페이지|마지막 페이지|이전 페이지|"
                      r"처음 페이지|더보기|목록|\d+)$")


def strip_ui(text):
    return "\n".join(l for l in text.split("\n") if not UI_LABEL.match(l.strip()))


def render_record(fields, title):
    """동적 조회표 1행을 '자연어 문장' 으로도 렌더한다.

    왜 (실전프로젝트2에서 드러남): record 가 코퍼스의 76%(2,797/3,662)를 차지하는데
    text 가 "은행명: 하나 / 지점명: 세종중앙금융센터" 같은 키:값 나열이라
    "세종시에서 예금보험금 어디서 받나요?" 같은 자연어 질의와 어휘가 안 겹친다.
    키:값(정확 조회용)과 문장(자연어 검색용)을 둘 다 남긴다.
    """
    kv = "\n".join(f"{k}: {v}" for k, v in fields.items() if v)
    vals = [str(v) for v in fields.values() if v and not str(v).isdigit()]
    return kv, f"{title} — " + ", ".join(vals)


def time_caveat(text):
    """청크가 '옛 보호한도(5천만원)'를 시점 단서 없이 단언하면 경고를 붙인다.

    원문은 틀리지 않았다 — 경과규정상 2025.9.1 이전 보험사고에는 5천만원이 맞다.
    문제는 챗봇이 그 문장만 검색해서 "보호한도는 5천만원입니다" 라고 답하는 것이다.
    원문은 고칠 수 없으니(원문 보존), 청크 '메타데이터' 에 경고를 단다.
    text 를 건드리지 않으므로 원문 대조(fidelity/evidence)는 그대로 성립한다.
    RAG 는 이 필드가 있는 청크를 인용할 때 반드시 시점을 함께 말해야 한다.
    """
    import verify                      # stale_limit_claims 는 verify 가 정본(자가검사도 거기 있다)
    if not verify.stale_limit_claims(text):
        return None
    return ("이 문장의 '5천만원'은 2025.9.1 이전에 발생한 보험사고에 적용되는 한도입니다. "
            "2025.9.1 이후 발생한 보험사고의 보호한도는 1억원입니다. "
            "답변 시 어느 시점의 사건인지 확인하거나, 두 경우를 함께 안내하세요.")


def load_metas():
    """meta 를 읽되 '인벤토리에 있는 페이지' 만 신뢰한다.

    왜: 예전엔 data/meta/*.json 을 무조건 다 읽었다. 그러면 폴더에 굴러다니는 파일 하나가
    그대로 챗봇 지식이 된다(실측: 테스트로 만든 합성 페이지 하나가 청크 21개로 들어갔다).
    verify 가 나중에 잡아 주긴 하지만, chunker 를 먼저 돌리면 이미 오염된 뒤다.
    적재 대상의 정본은 인벤토리다 — 여기서 막는다.
    P3 관리자 기능이 데이터를 추가·삭제하게 되면 이 경계가 더 중요해진다.
    """
    known = {p["id"] for p in PAGES}
    metas, stray = [], []
    for p in sorted((DATA / "meta").glob("*.json")):
        m = json.loads(p.read_text(encoding="utf-8"))
        (metas if m["page_id"] in known else stray).append(m if m["page_id"] in known else p.name)
    if stray:
        print(f"⚠ 인벤토리에 없는 meta {len(stray)}개를 건너뜁니다: {stray[:5]}")
        print("  → 지우거나, 수집 대상이면 inventory.py 에 등록하세요.")
    return metas


def main():
    metas = load_metas()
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
            units = [("page_intro", m["title"], strip_ui(strip_result_table(text)))]
        else:
            units = [("page", m["title"], text)]
        units += [("attachment", f.stem, f.read_text(encoding="utf-8")) for f in att_files]

        for source_type, unit_title, body in units:
            for seq, c in enumerate(split(body)):
                chunk = {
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
                    "text": pii.mask(c),
                }
                cav = time_caveat(c)                     # 옛 보호한도를 단언하는 청크에 시점 경고
                if cav:
                    chunk["time_caveat"] = cav
                role = role_of(c)                        # 신청인 유형 (검색 범위 좁히기용)
                if role:
                    chunk["role"] = role
                # 표가 지배적인 청크 — 문장 추출이 안 되므로 답변기가 알아야 한다
                # (첨부 356개 중 327개가 표 지배적이다. 실측)
                if c.count("|") >= 6:
                    chunk["is_table"] = True
                chunks.append(chunk)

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
                "text": pii.mask(g),
            })

    # 동적 조회표 (fetch_dyntable.py 산출물). 표 1행 = 1청크.
    # 왜 1행 1청크인가: "토마토2저축은행 지급대상인가요? 연락처는요?" 같은 조회형 질문은
    # 회사 단위로 검색돼야 맞다. 표 전체를 한 청크로 넣으면 특정 회사 질의에 안 걸린다.
    dyn_dir = DATA / "dyn"
    if dyn_dir.exists():
        for fp in sorted(dyn_dir.glob("*.jsonl")):
            for line in fp.read_text(encoding="utf-8").splitlines():
                r = json.loads(line)
                kv, sentence = render_record(r["fields"], r["title"])
                # 키:값(정확 조회) + 자연어 문장(어휘 매칭) 을 함께 넣는다.
                # 문장이 없으면 "세종시에서 어디서 받나요" 같은 질의와 어휘가 안 겹친다(실측).
                text = f"{sentence}\n{kv}"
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
                    "text": pii.mask(text),
                })

    # 영상 자막 (fetch_media_text.py 의 STT 산출물).
    # 이건 '원문'이 아니라 '기계가 받아쓴 것'이다. 그래서
    #   - source_type 을 따로 두어 평가셋 evidence·fidelity_check 대조에서 빼고
    #   - 청크 첫 줄에 자동 생성 고지 + 영상 URL 을 박아, 챗봇이 인용할 때 출처를 함께 말하게 한다.
    # 자르지 않는다 — 2분짜리 안내 영상은 통째로 하나의 절차 설명이라 쪼개면 순서가 깨진다.
    media_dir = DATA / "media"
    if media_dir.exists():
        for fp in sorted(media_dir.glob("*.jsonl")):
            r = json.loads(fp.read_text(encoding="utf-8").strip())
            script = " ".join(s["text"] for s in r["segments"])
            body = (f"## {r['title']} — 안내 영상 자막 (자동 인식)\n"
                    f"영상 주소: {r['media_url']}\n"
                    f"아래는 영상 음성을 자동 인식(STT)한 것으로 원문 그대로가 아닐 수 있습니다. "
                    f"정확한 내용은 영상에서 확인해 주세요.\n"
                    f"{script}")
            chunks.append({
                "chunk_id": f"{r['page_id']}::video_transcript::000",
                "parent_doc_id": r["page_id"],
                "business_function": r["business_function"],
                "sub_category": r["sub_category"],
                "title": r["title"],
                "source_url": r["source_url"],
                "source_type": "video_transcript",
                "unit_title": "안내 영상 자막(자동 인식)",
                "seq": 0,
                "char_count": len(body),
                "collected_at": r["transcribed_at"],
                "is_verbatim": False,           # 원문 대조 대상 아님
                "media_url": r["media_url"],
                "text": pii.mask(body),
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
                    "text": pii.mask(body),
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
