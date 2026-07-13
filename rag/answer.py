"""답변 생성 — 출처 표시 · 환각 방지 · 민원 처리 3단계 안내.

■ 답변 원칙 (기획서)
  1. 출처 표시   — 모든 답변에 근거 원문 URL + 브레드크럼
  2. 민원 안내   — 신청 질문은 절차 → 서류 → 민원 페이지 순으로 연결
  3. 환각 방지   — 근거가 없으면 지어내지 않고 문의 경로를 안내

■ 환각 방지를 '목록' 이 아니라 '규칙' 으로 한다
  "없는 것" 목록(negative facts)은 무한하고 유지비가 영구적이다.
  대신 한 문장으로 끝낸다: **근거 청크에 없는 링크·기능·수치는 없다고 답한다.**
  extractive 모드는 원문 문장만 인용하므로 이 규칙이 구조적으로 보장된다.

■ 실전프로젝트1이 넘긴 '특별 취급이 필요한 청크'
  time_caveat       옛 보호한도(5천만원)를 시점 없이 말하는 청크 → 시점을 반드시 함께 말한다
  video_transcript  STT 자동 인식(원문 아님)   → 자동인식 고지 + 영상 URL 을 함께 말한다
  guide             첨부 서식 안내             → 직접 URL 이 없다는 사실을 그대로 전한다
  record            동적 조회표 1행            → collected_at(수집 시점)을 함께 말한다
  이 넷을 무시하면 챗봇이 틀린 답을 한다. 그래서 답변기에서 강제한다.
"""
import os
import re

from . import llm
from .route import route

# 근거가 이 점수 밑이면 "모른다" 고 답한다.
# 주의: 실전프로젝트1에서 확인했듯 **BM25 점수 임계값으로 범위 밖을 거를 수는 없다**
# (범위 안/밖 점수 분포가 겹친다). 그래서 이 임계값은 '보조' 이고,
# 1차 방어선은 라우팅(업무 미분류 → 즉시 거절)이다.
MIN_SCORE = float(os.environ.get("KDIC_MIN_SCORE", "0.010"))

# 민원(신청) 의도 — 정보 질문과 다르게 처리한다
APPLY_INTENT = re.compile(
    r"신청|접수|어떻게\s*(하|받|찾|해)|절차|방법|서류|양식|서식|제출|어디서|어디로|다운로드")

CONTACT = ("예금보험공사 고객센터 **1588-0037** (평일 09:00~18:00) 또는 "
           "금융안심포털 https://fins.kdic.or.kr 로 문의해 주세요.")

SYSTEM = """너는 예금보험공사(KDIC)의 안내 챗봇이다. 아래 규칙을 반드시 지켜라.

1. **근거에 있는 내용만 답한다.** 근거에 없는 URL·전화번호·금액·기한·기능을 지어내지 마라.
   근거가 부족하면 "제공된 자료로는 확인되지 않습니다" 라고 말하고 문의 경로를 안내하라.
2. **모든 답변 끝에 출처를 붙인다.** 근거 조각에 붙은 [출처] URL 을 그대로 인용하라.
3. **자동 인식(STT) 자막을 인용할 때**는 "영상 자막을 자동 인식한 것이라 부정확할 수 있다" 고
   반드시 밝히고 영상 주소를 함께 제시하라.
4. **옛 보호한도(5천만원)를 말하는 근거를 인용할 때**는 반드시 시점을 함께 말하라
   — 2025.9.1 이후 발생한 보험사고는 1억원이다.
5. **첨부 서식은 직접 다운로드 링크가 없다.** 페이지의 [다운로드] 버튼으로만 받을 수 있다.
   존재하지 않는 파일 링크를 만들어 내지 마라.
6. 금액·기한·구비서류는 **묻는 사람의 역할(신청인 유형)에 따라 달라진다.** 근거에 명시된 역할을 밝혀라.
7. 한국어 존댓말로, 간결하게 답하라."""


def _fmt_evidence(hits):
    """LLM 에 줄 근거 블록. 특별 취급 필드를 눈에 띄게 실어 준다."""
    out = []
    for i, (s, c) in enumerate(hits, 1):
        tags = []
        if c.get("time_caveat"):
            tags.append(f"[시점 주의] {c['time_caveat']}")
        if c["source_type"] == "video_transcript":
            tags.append(f"[자동 인식 자막 — 원문 아님. 영상: {c.get('media_url','')}]")
        if c["source_type"] == "record":
            tags.append(f"[조회 데이터 — 수집 시점 {c.get('collected_at','')[:10]}]")
        if c["source_type"] == "guide":
            tags.append("[첨부 안내 — 직접 다운로드 URL 은 존재하지 않음]")
        head = f"근거 {i} ({c['business_function']} > {c['sub_category']})"
        out.append(f"{head}\n" + ("\n".join(tags) + "\n" if tags else "")
                   + c["text"] + f"\n[출처] {c['source_url']}")
    return "\n\n".join(out)


def _citations(hits):
    seen, out = set(), []
    for _, c in hits:
        if c["source_url"] in seen:
            continue
        seen.add(c["source_url"])
        out.append({"title": c["title"], "url": c["source_url"],
                    "breadcrumb": c.get("sub_category", ""),
                    "source_type": c["source_type"],
                    "collected_at": c.get("collected_at", "")})
    return out


def _caveats(hits):
    """반드시 사용자에게 전해야 하는 주의. 답변기가 빠뜨리지 않게 별도 필드로도 낸다."""
    out = []
    for _, c in hits:
        if c.get("time_caveat"):
            out.append({"kind": "time", "text": c["time_caveat"]})
        if c["source_type"] == "video_transcript":
            out.append({"kind": "stt",
                        "text": "이 내용은 안내 영상의 음성을 자동 인식한 것이라 부정확할 수 있습니다. "
                                f"영상에서 확인해 주세요: {c.get('media_url','')}"})
        if c["source_type"] == "record":
            out.append({"kind": "asof",
                        "text": f"조회 데이터는 {c.get('collected_at','')[:10]} 기준입니다. "
                                "최신 정보는 원문 페이지에서 확인해 주세요."})
    seen, uniq = set(), []
    for c in out:
        if c["text"] in seen:
            continue
        seen.add(c["text"])
        uniq.append(c)
    return uniq


def _complaint_guide(retr, hits):
    """민원 처리 3단계: 절차 안내 → 서류 안내 → 민원 페이지 연결.

    서류·링크는 **meta 의 사실만** 쓴다. 지어내지 않는다.
    이 사이트 첨부는 JS 다운로드라 직접 URL 이 없다 — 그 사실을 그대로 전한다.
    """
    forms, links, pages = [], [], []
    for _, c in hits:
        p = retr.parent(c)
        if p["page_id"] in pages:
            continue
        pages.append(p["page_id"])
        for a in p.get("attachments", []):
            if "file_name" in a:
                stem = a["file_name"].rsplit(".", 1)[0]
                forms.append({"name": stem, "page_url": p["source_url"]})
        for l in p.get("external_links", []):
            links.append({"text": l["text"], "url": l["url"]})
    ded = lambda xs, k: list({x[k]: x for x in xs}.values())
    return {
        "forms": ded(forms, "name"),
        "form_note": "서식은 해당 페이지의 [다운로드] 버튼으로만 받을 수 있습니다. "
                     "파일 직접 링크는 제공되지 않습니다." if forms else "",
        "apply_links": ded(links, "url"),
    }


def ask(retr, question, top_k=5, mode="hybrid", use_llm=True, force_role=None, use_filter=True):
    """질의 → 답변 번들. API·UI·평가가 전부 이걸 쓴다."""
    r = route(question, retr=retr, use_llm=use_llm)
    bf = r["business_function"]
    role = force_role or r["role"]

    # ① 범위 밖 → 거절 (게이트: 도메인 신호어 없음 AND BM25 점수 낮음)
    if not bf:
        return {"status": "out_of_scope", "routing": r, "role": None,
                "answer": "제가 안내할 수 있는 범위는 예금보험공사의 6개 업무입니다"
                          "(예금자보호제도 · 예금보험금 · 고객 미수령금 · 착오송금 반환 · "
                          f"채무조정 · 은닉재산 신고). 다른 문의는 {CONTACT}",
                "citations": [], "caveats": [], "chunks": []}

    # ② 역할이 정해졌으면 그 역할의 페이지 '안에서' 찾는다.
    #    재정렬로는 안 된다 — 상대 역할 문서가 top-k 를 다 채우면 재정렬할 대상이 없다(실측).
    #    역할 페이지에서 근거를 못 찾으면 업무 전체로 되돌아간다(과잉 제한 방지).
    base = retr.search(question, top_k=top_k,
                       business_function=bf if use_filter else None, mode=mode)
    hits = base
    if role and r["role_axis"] and use_filter:
        prefer = r["role_axis"]["roles"][role]["prefer_pages"]
        role_hits = retr.search(question, top_k=top_k, business_function=bf,
                                mode=mode, page_ids=prefer)
        if role_hits and llm.extract(question, [c for _, c in role_hits]):
            hits = role_hits

    hits = [(s, c) for s, c in hits if s >= MIN_SCORE] or hits[:1]

    # ③ 근거에 질의 내용이 실제로 없으면 답하지 않는다(환각 방지).
    sents = llm.extract(question, [c for _, c in hits])
    if not hits or not sents:
        return {"status": "no_evidence", "routing": r, "role": role,
                "answer": f"제공된 자료에서 관련 근거를 찾지 못했습니다. {CONTACT}",
                "citations": [], "caveats": [], "chunks": []}

    # ④ 역할이 특정 안 됨 → 되묻는다 (P1이 넘긴 핵심 숙제)
    #    답이 정반대인 축에서 추측하면 안 된다. 수취인에게 "신청하세요" 는 틀린 안내다.
    #    근거를 확인한 '뒤' 에 되묻는다 — 답할 수 없는 질문에 역할을 물으면 두 번 헛걸음이다.
    if force_role is None and r["need_role_question"]:
        axis = r["role_axis"]
        return {"status": "need_role", "routing": r, "role": None,
                "answer": axis["question"],
                "role_axis": axis["axis"],
                "role_options": list(axis["roles"].keys()),
                "citations": _citations(hits), "caveats": [], "chunks": []}

    caveats = _caveats(hits)
    citations = _citations(hits)
    complaint = _complaint_guide(retr, hits) if APPLY_INTENT.search(question) else None
    role_note = r["role_axis"]["roles"][role]["note"] if (role and r["role_axis"]) else ""

    # ④ 답변 생성
    if llm.PROVIDER != "extractive" and llm.available():
        parent = retr.parent(hits[0][1])          # Parent-Child: 부모 문맥을 함께
        user = (f"[질문]\n{question}\n\n"
                + (f"[질문자 역할] {role} — {role_note}\n\n" if role else "")
                + f"[근거]\n{_fmt_evidence(hits)}\n\n"
                f"[참고: 대표 근거의 원본 페이지 요약]\n{parent['summary']}\n\n"
                "위 근거만으로 답하라.")
        try:
            text = llm.complete(SYSTEM, user)
            gen = "llm"
        except Exception as e:
            text, gen = _extractive(question, hits, role_note), f"extractive(LLM 실패: {e})"
    else:
        text, gen = _extractive(question, hits, role_note), "extractive"

    return {"status": "ok", "routing": r, "role": role, "generator": gen,
            "answer": text, "citations": citations, "caveats": caveats,
            "complaint_guide": complaint,
            "chunks": [{"chunk_id": c["chunk_id"], "score": s, "source_type": c["source_type"],
                        "page_id": c["parent_doc_id"], "title": c["title"],
                        "unit_title": c.get("unit_title", ""), "text": c["text"]} for s, c in hits]}


def _extractive(question, hits, role_note):
    """무-LLM 답변. 원문 문장만 인용하므로 환각이 구조적으로 불가능하다."""
    sents = llm.extract(question, [c for _, c in hits])
    if not sents:
        return f"제공된 자료에서 관련 문장을 찾지 못했습니다. {CONTACT}"
    lines = []
    if role_note:
        lines.append(role_note + "\n")
    lines.append("원문에서 확인된 내용입니다.\n")
    for s, c in sents:
        lines.append(f"- {s}")
    return "\n".join(lines)
