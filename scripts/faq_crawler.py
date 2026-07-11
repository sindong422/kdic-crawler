"""FAQ 게시판 수집 (fins /cm/bbs/selectFaq*.do).

!! 실행 전 확인: robots.txt 는 Googlebot 만 차단하지만, 팀 방침상 게시판 수집은
   고객사 허용 확인(D5) 후 진행한다. 협의 확정 전에는 돌리지 말 것.

구조(실측): dl > dt(질문)/dd(답변). "질문"/"답변" 접두어로 실제 항목만 필터
(숨김 IP차단 템플릿·네비게이션 dl 제외). dt 끝의 "열기" 는 아코디언 버튼 텍스트라 제거.
페이지네이션: 1페이지 = 파라미터 없는 기본 응답, 이후 ?curPage=2.. 순회, 새 항목 없으면 종료.
함정: 세션을 게시판 간 공유하면 서버가 curPage 를 세션에 저장해 결과가 오염된다
→ 게시판마다 새 세션을 만들고, 기본 응답을 1페이지로 쓴다.

출력: data/faq/<board_id>.jsonl — Q&A 1건 = 1행. chunker.py 가 자동으로 청크에 합류시킨다.
"""
import argparse
import json
import re
import time
import unicodedata
from datetime import datetime, timezone

import requests
from bs4 import BeautifulSoup

from crawler import DATA, HEADERS

# 사전조사 확정 게시판 5곳. 담당 업무의 게시판 id 를 인자로 지정해 실행한다.
BOARDS = {
    "faq_nramt": {
        "business": "예금자보호제도",
        "sub_category": "고객센터 > FAQ > 미수령금통합신청",
        "title": "FAQ 미수령금통합신청(실제 내용은 예금보호)",
        "url": "https://fins.kdic.or.kr/cm/bbs/selectFaqNramtAply.do",
    },
    "faq_msdr": {
        "business": "착오송금 반환 신청",
        "sub_category": "고객센터 > FAQ > 착오송금반환지원신청",
        "title": "FAQ 착오송금반환지원신청",
        "url": "https://fins.kdic.or.kr/cm/bbs/selectFaqMsdrGvbkAply.do",
    },
    "faq_top10": {
        "business": "착오송금 반환 신청",
        "sub_category": "고객센터 > FAQ > TOP 10",
        "title": "FAQ TOP 10",
        "url": "https://fins.kdic.or.kr/cm/bbs/selectFaqTop10.do",
    },
    "faq_lblt": {
        "business": "채무조정 안내",
        "sub_category": "고객센터 > FAQ > 채무정보조회",
        "title": "FAQ 채무정보조회",
        "url": "https://fins.kdic.or.kr/cm/bbs/selectFaqLbltInfoInq.do",
    },
    "faq_cncm": {
        "business": "은닉재산 신고",
        "sub_category": "고객센터 > FAQ > 은닉재산신고",
        "title": "FAQ 은닉재산신고",
        "url": "https://fins.kdic.or.kr/cm/bbs/selectFaqCncmPrptDclr.do",
    },
}

Q_PREFIX = re.compile(r"^질문\s*\d*\.?\s*")
A_PREFIX = re.compile(r"^답변\s*")


def norm(s):
    return unicodedata.normalize("NFC", re.sub(r"\s+", " ", s).strip())


def parse_items(html):
    """한 페이지에서 실제 FAQ 항목만 뽑는다."""
    soup = BeautifulSoup(html, "lxml")
    items = []
    for dl in soup.select("dl"):
        dt, dd = dl.find("dt"), dl.find("dd")
        if not dt or not dd:
            continue
        q_raw = norm(dt.get_text(" ", strip=True))
        a_raw = norm(dd.get_text(" ", strip=True))
        # "질문"/"답변" 접두어가 있는 것만 실제 항목 (IP차단 템플릿·네비 제외)
        if not (q_raw.startswith("질문") and a_raw.startswith("답변")):
            continue
        q = Q_PREFIX.sub("", re.sub(r"\s*열기$", "", q_raw))
        a = A_PREFIX.sub("", a_raw)
        if q and a:
            items.append((q, a))
    return items


def crawl_board(board_id, max_pages, delay):
    board = BOARDS[board_id]
    session = requests.Session()  # 게시판마다 새 세션 (curPage 세션 오염 방지)
    seen, rows = set(), []

    for page_no in range(1, max_pages + 1):
        # 1페이지는 파라미터 없이 — ?curPage=1 을 직접 치면 빈 결과가 온다
        url = board["url"] if page_no == 1 else f"{board['url']}?curPage={page_no}"
        r = session.get(url, headers=HEADERS, timeout=30)
        r.raise_for_status()
        r.encoding = "utf-8"
        fresh = [(q, a) for q, a in parse_items(r.text) if q not in seen]
        if not fresh:
            break
        for q, a in fresh:
            seen.add(q)
            rows.append({
                "faq_id": f"{len(rows):03d}",
                "page_id": board_id,
                "business_function": board["business"],
                "sub_category": board["sub_category"],
                "title": board["title"],
                "source_url": board["url"],
                "page_no": page_no,
                "question": q,
                "answer": a,
                "collected_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
            })
        time.sleep(delay)

    outdir = DATA / "faq"
    outdir.mkdir(parents=True, exist_ok=True)
    with (outdir / f"{board_id}.jsonl").open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"[{board_id}] {len(rows)}건 수집 -> data/faq/{board_id}.jsonl")
    return len(rows)


def main():
    ap = argparse.ArgumentParser(description="FAQ 게시판 수집. 실행 전 D5(고객사 허용) 확정 여부를 확인할 것.")
    ap.add_argument("boards", nargs="+", choices=sorted(BOARDS), help="수집할 게시판 id")
    ap.add_argument("--max-pages", type=int, default=50)
    ap.add_argument("--delay", type=float, default=1.0)
    args = ap.parse_args()

    print("주의: 게시판 수집은 고객사 허용 확인(D5) 후 진행하기로 한 팀 방침이 있다.\n")
    total = sum(crawl_board(b, args.max_pages, args.delay) for b in args.boards)
    print(f"\n합계 {total}건. 청크 반영: python3 chunker.py")


if __name__ == "__main__":
    main()
