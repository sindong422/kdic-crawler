"""end-to-end 점검. 매 단계 끝에 돌리고, 전부 PASS 여야 완료로 친다.

FAIL 은 파이프라인 결함, WARN 은 원본 콘텐츠 자체의 문제(우리가 고칠 수 없는 것)를 뜻한다.
"""
import hashlib
import json
import re
import sys
import unicodedata
from pathlib import Path

from inventory import PAGES

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
# 담당 업무는 인벤토리에서 도출 — 다른 팀원이 자기 업무를 등록해도 그대로 동작한다
BUSINESSES = {p["business"] for p in PAGES}

results = []


def check(name, ok, detail=""):
    results.append((ok, name, detail))
    print(f"  {'PASS' if ok else 'FAIL'}  {name}{'  — ' + detail if detail else ''}")


def warn(name, detail):
    results.append((True, f"[WARN] {name}", detail))
    print(f"  WARN  {name} — {detail}")


def jsonl(p):
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


# 텍스트 병기가 없는 그림 중, 사람이 열어보고 '정보 유실 없음' 을 확인한 것.
# 영구히 뜨는 WARN 은 아무도 안 본다 → 검토가 끝난 건 여기 등록해 경보에서 빼고,
# '미검토가 0인가' 를 대신 검사한다. 새로 생긴 그림은 그대로 걸린다.
REVIEWED_IMAGES = {
    "uc_tel:예금보험공사": "로고 이미지. 정보 없음",
    "wt_itrd:송금 후 아차 싶은 순간, 기억하세요 예금보험공사": "홍보 배너. 문구가 alt 에 그대로 있고, "
                                                        "제도 설명은 같은 페이지 영상 자막에 있다",
    "wt_msdrpr_attn:신청대상 여부 확인": "신청 절차 4단계 아이콘. alt 가 곧 단계명이다",
    "wt_msdrpr_attn:정보입력": "위와 같음 (2단계)",
    "wt_msdrpr_attn:전자서명": "위와 같음 (3단계)",
    "wt_msdrpr_attn:신청완료": "위와 같음 (4단계)",
    "dp_gudn:예금보험공사 보호금융상품 1인당 최고 1억원": "예금보호 로고 이미지. alt 가 곧 로고에 적힌 문구다",
    "dp_gudn:예금보험공사비보호": "비보호 로고 이미지. 위와 같음",
    "hd_task:부실채무기업 이미지": "부실책임조사 흐름도의 아이콘. 절차 단계는 앞뒤에 텍스트로 다 있다",
}

# 문서가 아닌 첨부 — 텍스트 추출 대상이 아니다.
# 실측: dp_logo 의 PROTECT_LOGO.zip 은 예금보호 로고 '이미지 묶음' 이다. kordoc 이 열 수 없고,
# 열 필요도 없다(내용이 텍스트가 아니다). 첨부 안내(guide 청크)에는 그대로 이름이 실린다.
NON_DOC_EXT = {".zip", ".png", ".jpg", ".jpeg", ".gif", ".ai", ".psd"}


# ---------------------------------------------- 옛 보호한도(5천만원) 서술 탐지
#
# 예전 검사는 "5천만원 이라는 글자가 있나" 로 봤다. 두 가지가 다 틀렸다(실측):
#   오탐 — "DC형 퇴직연금 적립금 1억 5천만원" 의 뒷토막을 5천만원으로 읽었다 (dp_faq_page)
#   누락 — 정작 시점 단서 없이 "5천만원 한도" 라고 단언하는 uc_heir 는 아예 안 봤다
#          (페이지에 '예금보호' 라는 단어가 없어서 컨텍스트 필터에 걸러졌다)
#
# 문제는 '금액이 등장하는 것' 이 아니라 '그 금액을 한도라고 단언하는 문장' 이다.
# 그래서 문장 단위로, 5천만원이 한도 단언과 붙어 있는지를 본다.
COMPOUND = re.compile(r"\d+\s*억\s*\d+\s*천만원")           # "1억 5천만원" — 한도가 아니라 복합금액
LIMIT_CLAIM = re.compile(
    r"보호한도[^.\n]{0,10}5\s*천만원"          # "보호한도가 5천만원"
    r"|5\s*천만원[^.\n]{0,6}(한도|까지\s*보호|이하\s*예금자)"   # "5천만원 한도", "5천만원 이하 예금자"
    r"|1인당[^.\n]{0,6}5\s*천만원"             # "1인당 5천만원"
)
TIME_HINT = re.compile(r"과거|종전|이전에는|당시|상향|2025|’25|9\.\s*1")   # 시점이 명시된 서술
OTHER_POLICY = re.compile(r"착오송금")     # 착오송금 반환지원 금액범위(5천만원)는 예금보호한도가 아니다


def stale_limit_claims(text):
    """시점 단서 없이 '5천만원이 보호한도' 라고 단언하는 문장들."""
    out = []
    for sent in re.split(r"[.\n]", text):
        s = COMPOUND.sub("<복합금액>", sent)      # "1억 5천만원" 을 먼저 치워야 오탐이 안 난다
        if not LIMIT_CLAIM.search(s):
            continue
        if OTHER_POLICY.search(s) or TIME_HINT.search(s):
            continue                              # 다른 제도이거나, 시점이 이미 밝혀져 있다
        out.append(" ".join(sent.split()))
    return out


def stale_limit_sentences(metas):
    for pid in metas:
        t = (DATA / "text" / f"{pid}.txt").read_text(encoding="utf-8")
        for s in stale_limit_claims(t):
            yield pid, s


def _selftest():
    """실측한 8개 '5천만원' 등장 전부를 판정 기준으로 박아둔다."""
    flag = lambda s: bool(stale_limit_claims(s))

    # 잡아야 하는 것 — 시점 단서 없이 5천만원을 한도라고 단언
    assert flag("예금 상속인 경우 상속인의 예금과 합산하여 5천만원 한도 여부를 판단합니다."), "uc_heir"
    assert flag("5천만원 이하 예금자는 기존 계약조건 대로 계약인수금융회사와 계속 거래하실 수 있습니다."), "dp_protlmts 옛 판본"

    # 잡으면 안 되는 것
    assert not flag("DC형 퇴직연금 적립금 1억 5천만원이 예금 7천만원, 펀드 8천만원으로 운용되는 경우"), \
        "복합금액 '1억 5천만원' 은 한도가 아니다"
    assert not flag("예금자 홍길동이 A은행에 3천만원, 4천만원, 5천만원의 예금 계좌를 보유 중이라면 1억원이 보호됩니다."), \
        "계좌 잔액 예시는 한도가 아니다"
    assert not flag("보호한도가 5천만원인 과거에는 2천만원 한도로 가지급금을 지급한 바 있습니다."), \
        "'과거에는' 으로 시점이 밝혀져 있다"
    assert not flag("반환지원 대상 : (1천만원 초과 5천만원 이하) 2023년 1월 1일 이후 발생한 착오송금"), \
        "착오송금 반환지원 금액범위는 예금보호한도가 아니다"

    print("selftest OK — 한도 단언만 잡고, 복합금액·잔액예시·시점명시·타 제도는 거른다")


def main():
    metas = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in (DATA / "meta").glob("*.json")}
    corpus = jsonl(DATA / "corpus.jsonl")
    chunks = jsonl(DATA / "chunks.jsonl")

    print("== 수집 ==")
    check("페이지 수 = 인벤토리 수", len(metas) == len(PAGES), f"{len(metas)}/{len(PAGES)}")
    check("corpus 행수 = 페이지 수", len(corpus) == len(PAGES), f"{len(corpus)}/{len(PAGES)}")
    check("모든 페이지 HTTP 200", all(m["http_status"] == 200 for m in metas.values()))
    check("모든 페이지 본문 비어있지 않음", all(m["char_count"] > 100 for m in metas.values()))

    bad_hash = [
        pid for pid, m in metas.items()
        if hashlib.sha1((DATA / "text" / f"{pid}.txt").read_text(encoding="utf-8").encode()).hexdigest()
        != m["content_sha1"]
    ]
    check("content_sha1 == 저장된 텍스트 해시", not bad_hash, str(bad_hash))

    print("\n== 계층 메타데이터 ==")
    check("business_function 이 인벤토리의 담당 업무와 일치",
          {m["business_function"] for m in metas.values()} == BUSINESSES)
    check("모든 페이지에 sub_category 존재", all(m["sub_category"] for m in metas.values()))
    check("모든 페이지에 breadcrumb 2단계 이상", all(len(m["breadcrumb"]) >= 2 for m in metas.values()))
    check("parent_doc_id == page_id", all(m["parent_doc_id"] == m["page_id"] for m in metas.values()))
    check("모든 페이지에 summary(페이지 전체 요약) 존재",
          all(m.get("summary", "").strip() for m in metas.values()))

    print("\n== 청킹 ==")
    ingest_ids = {m["page_id"] for m in metas.values() if m["ingest"]}
    faq_ids = {p.stem for p in (DATA / "faq").glob("*.jsonl")} if (DATA / "faq").exists() else set()
    page_chunks = [c for c in chunks if c["source_type"] != "faq"]
    faq_chunks = [c for c in chunks if c["source_type"] == "faq"]
    orphan = [c["chunk_id"] for c in page_chunks if c["parent_doc_id"] not in metas]
    orphan += [c["chunk_id"] for c in faq_chunks if c["parent_doc_id"] not in faq_ids]
    check("모든 청크의 parent_doc_id 가 유효", not orphan, str(orphan[:3]))
    leaked = [c["chunk_id"] for c in page_chunks if c["parent_doc_id"] not in ingest_ids]
    check("청크는 적재대상(ingest=True) 페이지만 참조", not leaked, str(leaked[:3]))
    check("청크 존재", len(chunks) > 0, f"{len(chunks)}개")
    check("모든 청크 텍스트 비어있지 않음", all(c["text"].strip() for c in chunks))
    check("청크 ID 유일", len({c["chunk_id"] for c in chunks}) == len(chunks))

    print("\n== 첨부 ==")
    for pid, m in metas.items():
        for a in m["attachments"]:
            if "file_name" not in a:
                check(f"{pid} 첨부 다운로드 누락", False, str(a["idx"]))
    att_files = list((DATA / "attachments").rglob("*")) if (DATA / "attachments").exists() else []
    n_link = sum(len(m["attachments"]) for m in metas.values())
    # 같은 서식이 표의 여러 행에서 링크될 수 있다 → 기대 파일 수는 '유니크 파일명' 기준
    n_file = sum(
        len({a["file_name"] for a in m["attachments"] if "file_name" in a}) for m in metas.values()
    )
    check("첨부 파일 실제 저장", len([f for f in att_files if f.is_file()]) == n_file,
          f"{n_file}개 (첨부 링크 {n_link}개)")
    n_att_text = len(list((DATA / "att_text").rglob("*.md"))) if (DATA / "att_text").exists() else 0
    # 기대 추출 수 = 서식(base 이름) 단위 유니크 수. 같은 서식이 HWP·PDF 로 중복 제공되면 1개만 추출된다.
    expected_att_text = sum(
        len({unicodedata.normalize("NFC", Path(a["file_name"]).stem)
             for a in m["attachments"] if "file_name" in a
             and Path(a["file_name"]).suffix.lower() not in NON_DOC_EXT})
        for m in metas.values()
    )
    check("첨부 텍스트 추출(서식 단위 중복제거 후)", n_att_text == expected_att_text,
          f"{n_att_text}/{expected_att_text} (파일 {n_file}개)")

    print("\n== 평가셋 ==")
    ts_path = DATA / "testset.jsonl"
    if ts_path.exists():
        ts = jsonl(ts_path)
        check("평가셋 존재", len(ts) > 0, f"{len(ts)}건")
        # FAQ 게시판 항목은 타 업무(기능 1·4·5·6)를 담을 수 있다 — 담당 업무 포함 여부만 강제
        check("평가셋이 담당 업무를 모두 커버",
              BUSINESSES <= {t["business_function"] for t in ts})
        check("모든 항목에 evidence + source_url", all(t.get("evidence") and t.get("source_url") for t in ts))
        check("평가셋 page_id 가 모두 적재대상(페이지) 또는 FAQ 게시판",
              all(t["page_id"] in ingest_ids or t["page_id"] in faq_ids for t in ts))
        # 근거검증율: evidence 가 source_file 원문에 실재하는지 원문 대조 (testset_build 와 동일 판정)
        import testset_build as tb
        bad_ev = [t["qa_id"] for t in ts if not tb.evidence_ok(t)[0]]
        check("모든 evidence 가 원문에 실재 (근거검증 100%)", not bad_ev, str(bad_ev[:3]))

        # ★ 원문에 있는 것만으론 부족하다 — '청크 안에' 있어야 챗봇이 검색해서 답할 수 있다.
        #   실측: search_ui 페이지의 근거 7건이 원문엔 있는데 청크엔 없었다
        #   (그 페이지가 통째로 청킹에서 빠져 있었다). 이 검사가 없어서 못 잡았다.
        norm = lambda s: re.sub(r"\s+", " ", unicodedata.normalize("NFC", s)).strip()
        ctexts = [norm(c["text"]) for c in chunks]
        orphan_ev = [t["qa_id"] for t in ts
                     if not any(norm(t["evidence"]) in ct for ct in ctexts)]
        check("모든 evidence 가 '단일 청크 안에' 존재 (검색으로 도달 가능)",
              not orphan_ev, str(orphan_ev[:5]))
    else:
        check("평가셋 존재", False, "testset.jsonl 없음 — testset_build.py 실행 필요")

    print("\n== 개인정보 ==")
    # 첨부 '신청서 샘플' 에 체크섬이 맞는 주민번호가 들어 있었다(620123-2234567, 10회).
    # 공사가 예시로 쓴 것이라도 챗봇이 재출력하면 안 된다.
    # 디스크(att_text)·git·청크 어디에도 남기지 않는다 — extract_att_text 에서 마스킹한다.
    import pii
    leak_chunk = [c["chunk_id"] for c in chunks if pii.find(c["text"])]
    check("서빙 청크에 주민번호 없음", not leak_chunk, str(leak_chunk[:3]))

    att_md = list((DATA / "att_text").rglob("*.md")) if (DATA / "att_text").exists() else []
    leak_disk = [str(f.relative_to(DATA)) for f in att_md
                 if pii.find(f.read_text(encoding="utf-8"))]
    check("디스크(att_text)에 주민번호 없음 — git 에 올라가는 파일이다",
          not leak_disk, str(leak_disk[:3]))

    print("\n== 비텍스트 자산 (영상·그림·JS 표) ==")
    # 1) STT 자막은 '원문'이 아니다. 평가셋 근거로 새어나가면 원문 대조(fidelity)가 무의미해진다.
    stt = [c for c in chunks if c["source_type"] == "video_transcript"]
    if stt:
        check("영상 자막 청크에 영상 주소 + 자동인식 고지 포함",
              all(c["media_url"] in c["text"] and "자동 인식" in c["text"] for c in stt),
              f"{len(stt)}개")
        # evidence_ok 는 data/text·att_text 만 원문으로 본다(자막이 있는 data/media 는 안 본다).
        # 따라서 자막 문장을 evidence 로 쓰면 근거검증에서 자동으로 걸린다 —
        # 그 성질이 유지되는지 확인한다(자막 첫 문장을 일부러 대조해 본다).
        import testset_build as tb
        probe = stt[0]["text"].split("\n")[-1][:40]
        fake = {"evidence": probe,
                "source_file": f"data/text/{stt[0]['parent_doc_id']}.txt"}
        check("STT 자막은 원문 대조 대상이 아님 (evidence 로 쓰면 근거검증에서 걸림)",
              not tb.evidence_ok(fake)[0], f"probe={probe[:24]}…")

    # 2) 그림: OCR 을 만들기 전에 '정말 필요한지' 부터 잰다.
    #    이 사이트는 웹접근성 인증 사이트라 흐름도 바로 아래에 같은 내용을 텍스트로 병기한다
    #    (실측: 그림 38개 중 32개). 병기가 없는 그림만 정보 유실 후보다.
    IMG_RE = re.compile(r"\[그림: ([^|\]]+)")
    unreviewed = []
    for pid in metas:
        lines = (DATA / "text" / f"{pid}.txt").read_text(encoding="utf-8").split("\n")
        for i, ln in enumerate(lines):
            m = IMG_RE.match(ln.strip())
            if not m:
                continue
            nearby = sum(len(l) for l in lines[i + 1:i + 6]
                         if l.strip() and not l.startswith(("[", "##")))
            key = f"{pid}:{m.group(1).strip()}"
            if nearby < 30 and key not in REVIEWED_IMAGES:
                unreviewed.append(key)
    check("텍스트 병기 없는 그림이 전부 검토됨 (미검토 0)", not unreviewed,
          f"검토완료 {len(REVIEWED_IMAGES)}개" if not unreviewed
          else f"미검토 {unreviewed} — 열어보고 alt 로 뜻이 서면 REVIEWED_IMAGES 에 사유와 함께 등록, "
               f"안 서면 OCR/수기 대체텍스트 필요")

    # 3) JS 가 채우는 빈 결과표가 껍데기째 실렸는지.
    #    "0 이 여러 칸" 으로 잡으면 안 된다 — 부보금융회사 변동 현황(dp_fnst)처럼
    #    0 이 진짜 값인 통계표를 오탐한다(실측). 실제로 걸린 그 표(포상금 자동계산기)만 못박아 본다.
    ghost = [c["chunk_id"] for c in chunks if "| 100% | 0 | 0 | 0 |" in c["text"]]
    check("포상금 자동계산기의 빈 결과표가 청크에 없음", not ghost, str(ghost[:3]))

    print("\n== 원본 콘텐츠 품질 (파서 문제 아님) ==")
    # 원문은 틀리지 않았다(경과규정). 위험은 RAG 가 시점 없이 인용하는 것이므로,
    # 그런 문장을 담은 청크에 time_caveat 메타가 빠짐없이 달렸는지를 본다.
    # (원문은 손대지 않는다 — 경고는 text 가 아니라 메타 필드에 있다)
    stale_pages = {pid for pid, _ in stale_limit_sentences(metas)}
    missing_caveat = [
        c["chunk_id"] for c in chunks
        if stale_limit_claims(c["text"]) and not c.get("time_caveat")
    ]
    check("옛 보호한도를 단언하는 청크에 시점 경고(time_caveat) 부착",
          not missing_caveat,
          f"해당 페이지 {sorted(stale_pages)} · 경고 부착 "
          f"{sum(1 for c in chunks if c.get('time_caveat'))}개"
          if not missing_caveat else str(missing_caveat[:3]))

    print()
    fails = [r for r in results if not r[0]]
    warns = [r for r in results if r[0] and r[1].startswith("[WARN]")]
    passes = len(results) - len(fails) - len(warns)
    print(f"PASS {passes} / WARN {len(warns)} / FAIL {len(fails)}")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
        sys.exit(0)
    main()
