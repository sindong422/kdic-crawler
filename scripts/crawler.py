"""크롤러 + 결정론적 HTML→텍스트 변환.

원칙(기획서): HTML→텍스트 변환은 규칙 기반. LLM 미사용. 원문 보존.
저장 구조: data/raw_html/<id>.html · data/text/<id>.txt · data/meta/<id>.json

resume 지원: meta/<id>.json 이 있으면 건너뛴다 (--force 로 무시).
"""
import argparse
import copy
import hashlib
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup, NavigableString

from inventory import PAGES

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    )
}
DELAY_SEC = 1.0
DOWNLOAD_RE = re.compile(r"gfn_downloadFile\s*\(\s*'([^']*)'\s*,\s*'([^']*)'\s*\)")

# 헤더/푸터 크롬. div.contents 안쪽까지 섞여 들어오므로 '정확일치'로만 지운다.
# 정확일치로만 지우는 이유: "예솜이 : ..." 같은 캐릭터 대사는 진짜 콘텐츠라 부분일치로 지우면 오제거된다.
NOISE_EXACT = {
    "글자", "크기", "글자확대", "글자축소", "KOR", "ENG", "상단으로 이동",
    "퀵메뉴", "예솜이", "에게 물어보세요", "똑똑한 예보챗봇비서",
    "앱 설치", "QR 코드", "공식", "홈페이지",
    "KDIC(예금보험공사)", "KDIC(예금보험공사) 금융안심포털",
    "창립 30주년 예금보험공사 디지털역사관 바로가기",
    "좌우로 움직여보세요", "열기", "닫기",
}
# 레이아웃 마커: camelCase 클래스명이 텍스트로 노출되는 케이스 (lineBox, topTit 등)
NOISE_LINE = re.compile(r"^[a-z][a-zA-Z0-9_]*[A-Z][a-zA-Z0-9_]*$")

# 모든 페이지 푸터에 붙는 크롬 링크. 정확일치로만 제외해 본문 교차참조 링크는 살린다.
NOISE_URLS = {"http://www.kdic30th.kr", "https://www.kdic.or.kr/sp/main.do"}


def now_iso():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def sha1(s):
    return hashlib.sha1(s.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- 표 → 마크다운
def _cell(td):
    return re.sub(r"\s+", " ", td.get_text(" ", strip=True)).replace("|", "\\|")


def table_to_md(table):
    """<table> 을 마크다운 파이프 표로. 열 구조를 보존하는 게 목적."""
    rows = []
    for tr in table.select("tr"):
        cells = []
        for c in tr.find_all(["th", "td"], recursive=False):
            # ponytail: colspan 만 펼친다. rowspan 은 이 사이트 표에 없어 무시.
            span = int(c.get("colspan", 1) or 1)
            cells.extend([_cell(c)] * span)
        if cells:
            rows.append(cells)
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    out = ["| " + " | ".join(rows[0]) + " |", "|" + "---|" * width]
    for r in rows[1:]:
        out.append("| " + " | ".join(r) + " |")
    caption = table.find("caption")
    if caption:
        out.insert(0, _cell(caption))
    return "\n".join(out)


# ------------------------------------------------------- DOM → 텍스트 (결정론)
def node_to_text(body):
    body = copy.copy(body)
    for tag in body(["script", "style", "noscript"]):
        tag.decompose()
    for table in body.find_all("table"):
        table.replace_with(NavigableString("\n\n" + table_to_md(table) + "\n\n"))
    return body.get_text("\n", strip=True)


def collapse(text):
    """공백 정리 + 레이아웃 마커 제거 + 헤더/푸터 크롬 정확일치 제거."""
    kept = []
    for raw in text.split("\n"):
        line = re.sub(r"[ \t ]+", " ", raw).strip()
        if not line:
            kept.append("")
            continue
        if line in NOISE_EXACT or NOISE_LINE.match(line):
            continue
        kept.append(line)
    out = "\n".join(kept)
    return re.sub(r"\n{3,}", "\n\n", out).strip()


# ------------------------------------------------------------------ 메타 추출
def extract_breadcrumb(soup, page):
    """계층 경로. www 는 <title> 이 '대분류 ... 소분류' 를 담고, fins 는 generic 이라 인벤토리를 정본으로 쓴다.

    div.location 은 브레드크럼이 아니라 메가메뉴 전체 목록이므로 쓰지 않는다(실측).
    """
    title = soup.title.get_text() if soup.title else ""
    parts = [p.strip() for p in re.split(r"[\n\t]+", title) if p.strip()]
    if len(parts) >= 2:
        return parts
    return [p.strip() for p in page["sub_category"].split(">")]


def extract_attachments(body, html):
    """첨부는 <a href> 가 아니라 onclick="gfn_downloadFile('경로토큰','파일명토큰')" (JS 다운로드)."""
    out = []
    for i, node in enumerate(body.select("[onclick]")):
        m = DOWNLOAD_RE.search(node.get("onclick", ""))
        if not m:
            continue
        row = node.find_parent("tr")
        label = ""
        if row:
            first = row.find(["th", "td"])
            if first:
                label = _cell(first)
        out.append({
            "idx": i,
            "label": label or _cell(node),
            "enc_path": m.group(1),
            "enc_name": m.group(2),
        })
    return out


def extract_external_links(body, base_url):
    """다른 호스트로 나가는 링크. www↔fins 교차참조는 실제 콘텐츠이므로 남긴다."""
    host = urlparse(base_url).netloc
    seen, out = set(), []
    for a in body.select("a[href]"):
        href = a["href"].strip()
        if href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        url = urljoin(base_url, href)
        p = urlparse(url)
        if p.scheme not in ("http", "https") or p.netloc == host or url in seen or url in NOISE_URLS:
            continue
        seen.add(url)
        out.append({"text": _cell(a)[:80], "url": url})
    return out


def classify(body):
    """동적/로그인 페이지 플래그. 스냅샷 수집이 무의미한 페이지를 적재 대상에서 뺀다.

    로그인 판정은 password 입력창(구조 신호)만 쓴다. "공동인증서" 키워드 규칙은
    "공동인증서 로그인 후 신청" 같은 안내 문구가 있는 정상 페이지(기능4 신청방법, 실측)를
    오분류해서 제거했다. 진짜 로그인 전용 화면은 정책상 수집 목록에 넣지 않는다.
    """
    txt = body.get_text(" ", strip=True)
    if body.select_one("input[type=password]"):
        return "login_required"
    paginated = "다음 페이지" in txt and "마지막 페이지" in txt
    search_form = bool(body.select_one("select")) and "초기화" in txt
    if paginated and search_form:
        return "search_ui"
    return "content"


# ---------------------------------------------------------------------- 크롤
def render(page, session):
    """페이지를 받아 (응답, soup, body, 본문텍스트) 반환. 저장은 하지 않는다.

    update_pipeline 의 변경 감지도 이 함수를 써야 크롤과 동일한 텍스트를 비교하게 된다.
    본문 컨테이너는 기본 div.contents (KDIC 두 사이트 공통, 6개 업무 37페이지 실측).
    구조가 다른 페이지는 인벤토리 항목에 "body_selector" 를 넣어 페이지 단위로 바꿀 수 있다.
    """
    selector = page.get("body_selector", "div.contents")
    r = session.get(page["url"], headers=HEADERS, timeout=30)
    r.raise_for_status()
    r.encoding = "utf-8"
    soup = BeautifulSoup(r.text, "lxml")
    body = soup.select_one(selector)
    if body is None:
        raise RuntimeError(
            f"{page['id']}: 본문 컨테이너({selector}) 없음 — "
            f"probe_structure.py {page['id']} 로 후보를 확인하고 인벤토리에 body_selector 를 지정하세요"
        )
    return r, soup, body, collapse(node_to_text(body))


def crawl(page, session, force=False):
    meta_path = DATA / "meta" / f"{page['id']}.json"
    if meta_path.exists() and not force:
        return "skip"

    r, soup, body, text = render(page, session)
    html = r.text
    content_type = classify(body)
    meta = {
        "page_id": page["id"],
        "parent_doc_id": page["id"],
        "business_function": page["business"],
        "sub_category": page["sub_category"],
        "title": page["title"],
        "summary": page["summary"],
        "source_url": page["url"],
        "host": urlparse(page["url"]).netloc,
        "breadcrumb": extract_breadcrumb(soup, page),
        "required": page["required"],
        "note": page["note"],
        "content_type": content_type,
        # search_ui 도 적재 대상 — 단 chunker 가 동적 결과표를 빼고 정적 안내문만 청크로 만든다
        # (2026-07-11 팀 협의: 분석필요 항목도 필수와 동일하게 진행)
        "ingest": content_type in ("content", "search_ui"),
        "collected_at": now_iso(),
        "http_status": r.status_code,
        "raw_sha1": sha1(html),
        "content_sha1": sha1(text),
        "char_count": len(text),
        "table_count": len(body.find_all("table")),
        "image_count": len(body.find_all("img")),
        "attachments": extract_attachments(body, html),
        "external_links": extract_external_links(body, page["url"]),
    }

    (DATA / "raw_html" / f"{page['id']}.html").write_text(html, encoding="utf-8")
    (DATA / "text" / f"{page['id']}.txt").write_text(text, encoding="utf-8")
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return f"{len(text):>5}자  {content_type:<14} 첨부{len(meta['attachments']):>2}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("ids", nargs="*", help="특정 page_id 만 (미지정 시 전체)")
    ap.add_argument("--force", action="store_true", help="meta 가 있어도 재수집")
    args = ap.parse_args()

    for d in ("raw_html", "text", "meta"):
        (DATA / d).mkdir(parents=True, exist_ok=True)

    session = requests.Session()
    targets = [p for p in PAGES if not args.ids or p["id"] in args.ids]
    for p in targets:
        status = crawl(p, session, args.force)
        print(f"[{p['id']:<13}] {status}")
        if status != "skip":
            time.sleep(DELAY_SEC)


if __name__ == "__main__":
    main()
