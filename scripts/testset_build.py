"""평가 테스트셋 빌드 + 근거 자동 검증.

입력: data/testset_curated.json — 큐레이션 Q&A (question, answer, evidence, source_file, ...)
      data/faq/*.jsonl          — FAQ 게시판 Q&A (있으면 원문 그대로 합류, D5 협의 완료 후 수집분)
출력: data/testset.jsonl

원칙: 답변을 지어내지 않는다. 모든 항목은 수집 원문에 근거를 두고, **스크립트가 이를 검사한다.**
evidence 문자열이 source_file 원문에 글자 그대로 존재하지 않으면 그 항목은 탈락한다.
사람이나 모델의 주장이 아니라 파일이 판정한다.

FAQ 항목은 게시판 원문 Q&A 를 그대로 쓰되(가이드 §9), 일반 IT 문의(시스템·인증서 등)는
정규식으로 제외하고, TOP10 게시판과의 질문 중복은 dedupe 한다.
"""
import json
import re
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
SRC = DATA / "testset_curated.json"
OUT = DATA / "testset.jsonl"

# 일반 IT 문의 — 업무 지식이 아니라 전산 사용법이라 RAG 평가 대상에서 제외
IT_QUESTION = re.compile(r"시스템|인증서|공동인증|브라우저|설치|팝업|전산|비밀번호|원격지원")

_cache = {}


def norm(s):
    """NFC 정규화 + 연속 공백 1칸. 줄바꿈은 공백으로 — 원문 줄바꿈 위치에 근거 판정이 흔들리지 않게."""
    s = unicodedata.normalize("NFC", s)
    return re.sub(r"\s+", " ", s).strip()


def resolve(path):
    """절대·상대 경로 모두 받아 레포 기준 절대경로로. 산출물에는 레포 상대경로만 남긴다."""
    p = Path(path)
    return p if p.is_absolute() else ROOT / p


def source_text(path):
    """근거 대조용 원문. .jsonl 은 JSON 이스케이프 상태라 파싱해서 값만 이어붙인다
    (그냥 파일 문자열로 대조하면 답변에 큰따옴표가 있을 때 \\" 때문에 매칭이 깨진다)."""
    if path not in _cache:
        p = resolve(path)
        if not p.exists():
            _cache[path] = None
        elif p.suffix == ".jsonl":
            vals = []
            for line in p.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                r = json.loads(line)
                vals += [str(v) for v in r.values() if isinstance(v, str)]
                # 동적 조회표(data/dyn/*.jsonl)는 chunker 가 "키: 값" 줄로 렌더한다.
                # 원문 대조도 '청크에 실제로 실리는 그 형태' 로 해야 한다 —
                # data/text 의 파이프 표 문자열로 근거를 쓰면 원문엔 있어도 청크엔 없다(실측).
                if isinstance(r.get("fields"), dict):
                    vals.append("\n".join(f"{k}: {v}" for k, v in r["fields"].items() if v))
            _cache[path] = norm(" \n ".join(vals))
        else:
            _cache[path] = norm(p.read_text(encoding="utf-8"))
    return _cache[path]


def evidence_ok(item):
    """근거 키워드가 실제 원문에 존재하는지 자동 검증."""
    text = source_text(item["source_file"])
    if text is None:
        return False, "source_file 없음"
    ev = norm(item["evidence"])
    if len(ev) < 20:
        return False, f"evidence 가 너무 짧음({len(ev)}자, 20자 이상 필요)"
    if ev not in text:
        return False, "evidence 가 원문에 그대로 존재하지 않음"
    return True, ""


def faq_items():
    """FAQ 게시판 Q&A 를 원문 그대로 평가 항목으로. IT 문의 제외 + 질문 dedupe."""
    out, seen, skipped_it = [], set(), 0
    faq_dir = DATA / "faq"
    if not faq_dir.exists():
        return out, 0
    for fp in sorted(faq_dir.glob("*.jsonl")):
        for line in fp.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            qkey = " ".join(r["question"].split())
            if qkey in seen:
                continue
            seen.add(qkey)
            if IT_QUESTION.search(r["question"]):
                skipped_it += 1
                continue
            out.append({
                "question": r["question"],
                "answer": r["answer"],
                # FAQ 는 답변 자체가 원문 — evidence 검증은 수집 파일과의 무결성 확인이 된다
                "evidence": r["answer"],
                "source_file": f"data/faq/{r['page_id']}.jsonl",
                "category": "faq",
                "page_id": r["page_id"],
                "business_function": r["business_function"],
                "source_url": r["source_url"],
                "_type": "faq",
            })
    return out, skipped_it


def main():
    if not SRC.exists():
        sys.exit(f"{SRC} 없음")
    items = json.loads(SRC.read_text(encoding="utf-8"))
    for it in items:
        it["_type"] = "curated"
    faqs, skipped_it = faq_items()
    items += faqs

    passed, failed = [], []
    for i, it in enumerate(items):
        ok, why = evidence_ok(it)
        (passed if ok else failed).append(it if ok else {**it, "_fail": why})

    for n, it in enumerate(passed):
        it["qa_id"] = f"{it['page_id']}::qa::{n:03d}"
        it["qa_type"] = it.pop("_type")
        it["source_file"] = str(resolve(it["source_file"]).relative_to(ROOT))

    with OUT.open("w", encoding="utf-8") as f:
        for it in passed:
            f.write(json.dumps({k: v for k, v in it.items() if not k.startswith("_")},
                               ensure_ascii=False) + "\n")

    total = len(items)
    rate = 100.0 * len(passed) / total if total else 0.0
    n_faq = sum(1 for it in passed if it["qa_type"] == "faq")
    print(f"평가셋 {len(passed)}/{total}건  근거검증 {rate:.1f}%  (큐레이션 {len(passed)-n_faq} + FAQ {n_faq}, IT문의 제외 {skipped_it})")
    by_bf, by_cat = {}, {}
    for it in passed:
        by_bf[it["business_function"]] = by_bf.get(it["business_function"], 0) + 1
        by_cat[it.get("category", "?")] = by_cat.get(it.get("category", "?"), 0) + 1
    for k, v in sorted(by_bf.items()):
        print(f"  {k}: {v}건")
    print(f"  category: {dict(sorted(by_cat.items()))}")
    for it in failed:
        print(f"  [탈락] {it['page_id']}: {it['_fail']} — {it['question'][:40]}")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
