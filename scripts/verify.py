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
             for a in m["attachments"] if "file_name" in a})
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
    else:
        check("평가셋 존재", False, "testset.jsonl 없음 — testset_build.py 실행 필요")

    print("\n== 원본 콘텐츠 품질 (파서 문제 아님) ==")
    # '예금보호한도' 를 말하는 페이지에서만 본다 — 은닉재산 포상금 같은 무관한 금액은 제외
    LIMIT_CTX = re.compile(r"보호한도|예금보호|보호됩니다|보호받")
    amounts = {}
    for pid, m in metas.items():
        t = (DATA / "text" / f"{pid}.txt").read_text(encoding="utf-8")
        if not LIMIT_CTX.search(t):
            continue
        found = {a for a in re.findall(r"\d+천만원|\d+억원", t) if a in ("5천만원", "1억원")}
        if found:
            amounts[pid] = sorted(found)
    limits = {a for v in amounts.values() for a in v}
    if len({"5천만원", "1억원"} & limits) == 2:
        warn("보호한도 수치가 페이지별로 병존",
             f"{amounts} — 오류 아님: 경과규정상 2025.9.1 이후 보험사고는 1억원, 이전 사고(기존 파산건)는 5천만원. "
             f"RAG 는 질의의 사고 시점 맥락 구분 필요 (데이터_품질_이슈 Q-1)")

    print()
    fails = [r for r in results if not r[0]]
    warns = [r for r in results if r[0] and r[1].startswith("[WARN]")]
    passes = len(results) - len(fails) - len(warns)
    print(f"PASS {passes} / WARN {len(warns)} / FAIL {len(fails)}")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
