"""파서 설계 전 구조 실측. 추측으로 파서를 짜면 갈아엎게 됨.

본문 컨테이너 / 계층 소스 / 표 / 첨부 메커니즘 4가지를 8개 페이지에서 직접 확인한다.
파일명 주의: inspect.py 로 저장하면 표준 라이브러리 inspect 와 충돌해 bs4 import 가 깨진다.
"""
import re
import sys

import requests
from bs4 import BeautifulSoup

from inventory import PAGES

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    )
}
DOWNLOAD_RE = re.compile(r"gfn_downloadFile\s*\(([^)]*)\)")

# 기본 컨테이너가 없을 때 훑어볼 후보들. probe 가 글자수와 함께 추천해 준다.
BODY_CANDIDATES = ["div.contents", "#contents", "div.content", "#content",
                   "main", "article", "div.sub_contents", "div.container"]


def probe(page):
    selector = page.get("body_selector", "div.contents")
    r = requests.get(page["url"], headers=HEADERS, timeout=20)
    r.encoding = r.apparent_encoding or "utf-8"
    html = r.text
    soup = BeautifulSoup(html, "lxml")

    contents = soup.select(selector)
    body = contents[0] if contents else None
    onclicks = DOWNLOAD_RE.findall(html)

    print(f"\n{'='*78}\n[{page['id']}] {page['title']}\n  {page['url']}")
    print(f"  status={r.status_code} ctype={r.headers.get('Content-Type')} enc={r.encoding} bytes={len(r.content)}")
    print(f"  <title>: {soup.title.get_text(strip=True) if soup.title else None!r}")
    print(f"  {selector}: {len(contents)}개")
    if not contents:
        print("  !! 본문 컨테이너를 못 찾음. 후보 셀렉터 스캔:")
        for cand in BODY_CANDIDATES:
            found = soup.select(cand)
            if found:
                tl = len(found[0].get_text(" ", strip=True))
                print(f"     {cand:16s} {len(found)}개, 첫 요소 텍스트 {tl:,}자")
        print("     → 본문으로 보이는 셀렉터를 인벤토리 항목에 \"body_selector\": \"...\" 로 추가한 뒤 다시 probe")
    if body:
        print(f"    본문 텍스트 길이: {len(body.get_text(' ', strip=True))}자")
        print(f"    <table>: {len(body.select('table'))}개  <img>: {len(body.select('img'))}개")
        heads = [h.get_text(' ', strip=True)[:40] for h in body.select("h1,h2,h3,h4")][:6]
        print(f"    헤딩: {heads}")
    print(f"  gfn_downloadFile onclick: {len(onclicks)}개")
    for oc in onclicks[:4]:
        print(f"    - {oc[:110]}")
    # 브레드크럼 후보
    for sel in ("div.location", ".breadcrumb", "#location", ".lnb_path", ".path"):
        el = soup.select_one(sel)
        if el:
            print(f"  breadcrumb[{sel}]: {el.get_text(' > ', strip=True)[:90]!r}")
    # 동적/로그인 신호
    for kw in ("로그인", "공동인증서", "본인인증", "검색결과가 없습니다"):
        if kw in html:
            print(f"  [신호] '{kw}' 발견")


if __name__ == "__main__":
    ids = set(sys.argv[1:])
    unknown = ids - {p["id"] for p in PAGES}
    if unknown:
        print(f"!! inventory 에 없는 id: {sorted(unknown)} — scripts/inventory.py 에 먼저 등록하세요")
    for p in PAGES:
        if not ids or p["id"] in ids:
            probe(p)
