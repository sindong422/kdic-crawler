"""동적 조회 화면의 결과표 수집 (search_ui 페이지).

왜 필요한가: '보험금 지급대상 금융회사' 같은 화면은 검색 폼 + 페이지네이션 결과표다.
그냥 크롤하면 첫 페이지 10행만 잡히고 나머지는 안 잡히니, chunker 가 그것마저 버린다.
그래서 챗봇이 "토마토2저축은행 지급대상인가요? 파산재단 연락처는요?" 에 쓸 데이터가 0이다.

메커니즘 역해석 (페이지 인라인 JS 의 chgPagingNo):
    $("#srchForm").append(<input hidden name="curPage" value={0-based 페이지}>)
    $("#srchForm").append(<input hidden name="pageSize" value="10">)
    → 같은 URL 로 POST
즉 세션 쿠키를 얻은 뒤 curPage 를 0,1,2… 로 올리며 POST 하면 전량을 받을 수 있다.

출력: data/dyn/<page_id>.jsonl — 표 1행 = 1레코드. chunker 가 record 청크로 합류시킨다.
"""
import argparse
import json
import time
from pathlib import Path

import requests
from bs4 import BeautifulSoup

from crawler import DATA, HEADERS, now_iso
from inventory import PAGES

BY_ID = {p["id"]: p for p in PAGES}
MAX_PAGES = 20


def parse_rows(html, selector="div.contents"):
    """결과표를 (헤더, 행) 으로 판다. 검색 폼이 아니라 '데이터가 있는' 표를 고른다."""
    body = BeautifulSoup(html, "lxml").select_one(selector)
    for table in body.find_all("table"):
        heads = [th.get_text(" ", strip=True) for th in table.find_all("th")]
        rows = []
        for tr in table.find_all("tr"):
            tds = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
            if tds and len(tds) == len(heads):
                rows.append(dict(zip(heads, tds)))
        if heads and rows:
            return heads, rows
    return [], []


def crawl(page_id, delay=1.0):
    page = BY_ID[page_id]
    s = requests.Session()
    r = s.get(page["url"], headers=HEADERS, timeout=30)   # 세션 쿠키 확보
    r.raise_for_status()
    r.encoding = "utf-8"

    heads, all_rows = [], []
    seen = set()
    for cur in range(MAX_PAGES):            # curPage 는 0-based
        if cur == 0:
            html = r.text                   # 1페이지는 방금 받은 응답
        else:
            resp = s.post(
                page["url"],
                headers={**HEADERS, "Referer": page["url"]},
                data={"curPage": str(cur), "pageSize": "10"},
                timeout=30,
            )
            resp.encoding = "utf-8"
            html = resp.text
        h, rows = parse_rows(html, page.get("body_selector", "div.contents"))
        if not rows:
            break
        heads = heads or h
        fresh = [x for x in rows if json.dumps(x, ensure_ascii=False) not in seen]
        if not fresh:                        # 같은 페이지가 반복되면 끝
            break
        for x in fresh:
            seen.add(json.dumps(x, ensure_ascii=False))
        all_rows += fresh
        time.sleep(delay)

    outdir = DATA / "dyn"
    outdir.mkdir(parents=True, exist_ok=True)
    stamp = now_iso()
    with (outdir / f"{page_id}.jsonl").open("w", encoding="utf-8") as f:
        for i, row in enumerate(all_rows):
            f.write(json.dumps({
                "record_id": f"{i:03d}",
                "page_id": page_id,
                "business_function": page["business"],
                "sub_category": page["sub_category"],
                "title": page["title"],
                "source_url": page["url"],
                "collected_at": stamp,
                "fields": row,
            }, ensure_ascii=False) + "\n")
    print(f"[{page_id}] {len(all_rows)}행 수집 (열: {', '.join(heads)}) -> data/dyn/{page_id}.jsonl")
    return len(all_rows)


def main():
    ap = argparse.ArgumentParser(description="동적 조회 화면의 결과표 전량 수집")
    ap.add_argument("ids", nargs="*", help="page_id (미지정 시 content_type=search_ui 전체)")
    ap.add_argument("--delay", type=float, default=1.0)
    args = ap.parse_args()

    ids = args.ids
    if not ids:      # 지정 안 하면 meta 에서 search_ui 페이지를 찾는다
        ids = [json.loads(p.read_text(encoding="utf-8"))["page_id"]
               for p in (DATA / "meta").glob("*.json")
               if json.loads(p.read_text(encoding="utf-8"))["content_type"] == "search_ui"]
    if not ids:
        print("search_ui 페이지 없음"); return
    total = sum(crawl(i, args.delay) for i in ids)
    print(f"\n합계 {total}행. 청크 반영: python3 chunker.py")


if __name__ == "__main__":
    main()
