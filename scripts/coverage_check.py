"""수집 커버리지 검증 — "그 업무의 페이지를 다 가져왔나" 를 증명한다.

왜 필요한가: 인벤토리를 사전조사 목록만 보고 채웠다. 그건 '사람이 손으로 적은 목록' 이지
'사이트에 실제로 있는 것' 이 아니다. 검증 없이 "6개 업무 수집 완료" 라고 말하고 있었다.
실제로 돌려보니 '착오송금반환지원 지원현황'(반환 실적 통계)과 '지급대행점 조회' 가
통째로 빠져 있었다 — 챗봇이 "반환지원 얼마나 됐나요?", "어디서 받나요?" 에 답할 근거가 0이었다.

범위 판정을 URL 접두사로 하면 안 된다(실패함):
    /di/bzpblnt/ 는 예금자보호한도(해외)도 있지만 임원현황·ESG 도 있다 → 오탐 100건 이상.
사이트가 스스로 알려주는 '메뉴 경로'(<title> 의 브레드크럼)로 판정한다.

한계(정직하게): 메뉴에 링크되지 않은 고아 페이지는 못 찾는다. sitemap.xml 로 따로 봐야 한다.
"""
import argparse
import re
import sys
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from crawler import HEADERS, collapse, node_to_text
from inventory import PAGES

# ---- 범위 판정 -------------------------------------------------------------
# www: <title> 이 메뉴 경로를 그대로 담는다("제도·정책 … 예금자보호제도 … 보호한도").
#      URL 접두사로 판정하면 안 된다 — /di/bzpblnt/ 에는 예금자보호한도(해외)도 있지만
#      임원현황·ESG·조직도도 있어서 오탐이 100건 넘게 나온다(실측).
#
# 깊이를 업무마다 다르게 잡는다. '지원자금관리' 를 통째로 넣으면 공적자금 회수·파산재단 관리
# 같은 기관 공시(예금자 대상이 아니다)까지 끌려온다 — 실측 48건 중 30건이 그거였다.
# 우리 6대 업무는 그 아래 '부실책임조사' 가지에만 있다.
WWW_SCOPE = [
    ("제도·정책", "예금자보호제도"),                     # 업무1 + 업무2(예금보험금) + 업무3(미수령금)이 이 아래 중첩
    ("제도·정책", "착오송금 반환지원제도"),               # 업무4
    ("제도·정책", "채무조정 재기지원"),                  # 업무5
    ("제도·정책", "지원자금관리", "부실책임조사"),        # 업무6(은닉재산 신고)
]
# fins(금융안심포털): <title> 이 generic('금융안심포털')이라 메뉴 경로를 못 준다 → 경로로 판정.
#   /ir/ 착오송금 반환지원  /ms/ 착오송금 신청  /ua/ 미수령금
#   (/iz/ 경력증명서, /cm/ 공통은 6개 업무가 아니다)
FINS_SCOPE = ("/ir/", "/ms/", "/ua/")

SKIP_TEXT = re.compile(r"^(본문|주메뉴|풋터|퀵메뉴)\s*바로가기$|^(처음|이전|다음|마지막|\d+)$")
MIN_BODY = 150      # 이보다 짧으면 JS 렌더링 껍데기 → 정적 크롤 대상이 아니다


def menu_path(soup):
    """<title> 에 박힌 메뉴 경로. 사이트가 스스로 알려주는 계층이다."""
    title = soup.title.get_text() if soup.title else ""
    return [p.strip() for p in re.split(r"[\n\t]+", title) if p.strip()]


def in_scope(url, soup):
    """6개 업무 구역 안인가. (범위 안 여부, 표시용 경로)"""
    if "fins.kdic.or.kr" in url:
        path = url.split("kdic.or.kr", 1)[1]
        hit = any(path.startswith(p) for p in FINS_SCOPE)
        return hit, ["금융안심포털"] + [s for s in FINS_SCOPE if path.startswith(s)]
    bc = menu_path(soup)
    return any(tuple(bc[:len(s)]) == s for s in WWW_SCOPE), bc   # 규칙마다 깊이가 다르다


def fetch(session, url):
    r = session.get(url, headers=HEADERS, timeout=20)
    r.raise_for_status()
    r.encoding = "utf-8"
    return BeautifulSoup(r.text, "lxml")


def main():
    ap = argparse.ArgumentParser(description="수집 커버리지 검증 (메뉴 경로 기반)")
    ap.add_argument("--quiet", action="store_true", help="범위 밖 후보는 출력하지 않는다")
    args = ap.parse_args()

    have = {p["url"].split("#")[0].rstrip("/") for p in PAGES}
    session = requests.Session()

    print("업무 구역 (사이트가 알려주는 메뉴 경로 기준)")
    for s in WWW_SCOPE:
        print(f"  www   {' > '.join(s)}")
    print(f"  fins  {', '.join(FINS_SCOPE)}")

    # 링크 소스 = 수집 페이지 전체(메가메뉴 포함) + **사이트맵 페이지**.
    # 메뉴만 보면 '메뉴에서 빠진 고아 페이지' 를 못 찾는다.
    # www 는 사람용 사이트맵 페이지가 있다(725링크, 실측) — 메뉴에 없는 페이지도 여기 실린다.
    # (sitemap.xml 은 두 사이트 다 없다 — 302 로 오류 페이지가 온다. fins 는 사이트맵 페이지도
    #  없지만, fins 범위 전 페이지가 이미 seed 라 GNB 로 커버된다.)
    SITEMAP_PAGES = ["https://www.kdic.or.kr/cm/gudn/selectSiteMap.do"]

    seeds = [(p["url"], p["url"]) for p in PAGES] + [(u, u) for u in SITEMAP_PAGES]
    print(f"\nseed {len(PAGES)}페이지 + 사이트맵 {len(SITEMAP_PAGES)}페이지에서 링크 수집 …")
    cand = {}
    for base, url in seeds:
        try:
            soup = fetch(session, url)
        except Exception:
            continue
        for a in soup.select("a[href]"):
            u = urljoin(base, a["href"]).split("#")[0].rstrip("/")
            t = " ".join(a.get_text(" ", strip=True).split())
            if not t or SKIP_TEXT.match(t) or "kdic.or.kr" not in u or u in have:
                continue
            cand.setdefault(u, t)

    print(f"인벤토리 밖 링크 {len(cand)}개 → 메뉴 경로로 범위 판정 …\n")
    missing, out_of_scope, shells = [], 0, 0
    for u, t in sorted(cand.items(), key=lambda x: x[1]):
        try:
            soup = fetch(session, u)
        except Exception:
            continue
        ok, bc = in_scope(u, soup)
        if not ok:
            out_of_scope += 1
            if not args.quiet:
                print(f"  · 범위 밖  {t[:26]:28s} [{' > '.join(bc[:2])}]")
            continue
        body = soup.select_one("div.contents")
        n = len(collapse(node_to_text(body, u))) if body else 0
        if n < MIN_BODY:
            shells += 1
            print(f"  · 껍데기   {t[:26]:28s} 본문 {n}자 (JS 렌더링) — 정적 크롤 대상 아님")
            continue
        missing.append((bc, t, u, n))
        print(f"  ⚠ 누락     {t[:26]:28s} 본문 {n:5d}자  [{' > '.join(bc[1:])}]\n              {u}")

    print(f"\n{'='*72}")
    print(f"범위 밖 {out_of_scope}개 · JS 껍데기 {shells}개 · **업무 구역 안 미수집 {len(missing)}개**")
    if missing:
        print("\n→ inventory.py 에 추가하거나, 제외한다면 note 에 근거를 남기세요.")
        print("   \"수집 완료\" 라고 말하려면 이 목록이 0이어야 합니다.")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
