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
# 신청·조회 버튼은 href 가 아니라 onclick="gfn_openUrl('https://…')" 안에 URL 이 있다
OPENURL_RE = re.compile(r"gfn_openUrl\s*\(\s*'([^']+)'")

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

# 모든 페이지 헤더/푸터에 붙는 크롬 링크. 정확일치로만 제외해 본문 교차참조 링크는 살린다.
NOISE_URLS = {
    "http://www.kdic30th.kr",
    "https://www.kdic.or.kr/sp/main.do",
    "https://www.kdic.or.kr/en/main.do",     # 헤더의 ENG 전환 버튼
}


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
            # colspan 만 펼친다. rowspan 은 이 사이트 표에 없어 무시.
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
# 헤딩·절 제목. 실측(8페이지)으로 확인한 실제 태그만 쓴다:
#   dt          = 아코디언 제목 24개 ("01 예금자 본인이 찾을 경우" 등) ← 신청인 유형이 여기 있다
#   h3.imgTit   = 절 제목 15개 ("예금보험금이란?" 등)
#   h4          = 하위 절 제목
# strong 은 크롬("예솜이")이 섞여 있어 제외. 추측으로 셀렉터를 넣으면 아무것도 못 잡는다(실제로 겪음).
HEADING_SEL = "h2, h3, h4, h5, dt"
HEADING_SKIP = {"퀵메뉴"}          # sr-only 접근성 헤딩 등 크롬


def mark_headings(body):
    """헤딩·아코디언 제목을 '## 제목' 한 줄로 치환한다.

    원문 글자를 지우지 않는다 — 제목 텍스트는 그대로 두고 '## ' 마커만 앞에 붙인다
    (아코디언 버튼 텍스트 '열기/닫기'만 뗀다. 이건 콘텐츠가 아니라 UI 조작 버튼이다).
    이 마커가 있어야 chunker 가 절 경계로 자르고 청크마다 어느 절 얘긴지 프리픽스를 달 수 있다.
    이걸 안 하면 '01 본인 / 02 대리인' 구분이 청크 경계와 어긋나 엉뚱한 신청인 서류를 답하게 된다.

    주의: h.insert(0, "## ") 로 하면 get_text("\\n") 가 '## ' 를 별도 줄로 떼어놔서 무용지물이다(실측).
    반드시 요소를 통째로 한 줄 문자열로 치환해야 한다.
    """
    for h in body.select(HEADING_SEL):
        txt = re.sub(r"\s+", " ", h.get_text(" ", strip=True)).strip()
        txt = re.sub(r"\s*(열기|닫기)$", "", txt).strip()
        if txt and txt not in HEADING_SKIP:
            h.replace_with(NavigableString(f"\n## {txt}\n"))
    return body


def node_to_text(body, base_url=""):
    """DOM → 텍스트. 이미지·영상은 '있다는 사실 + 절대 주소'로 남긴다.

    base_url 이 필요한 이유: src 가 "/assets/images/ci.mp4" 같은 상대경로라
    그대로 두면 챗봇이 사용자에게 줘도 열리지 않는다(실측). 반드시 절대 URL 로 바꾼다.
    """
    body = copy.copy(body)
    for tag in body(["script", "style", "noscript"]):
        tag.decompose()
    for img in body.find_all("img"):                       # 이미지: alt 가 있으면 정보다 (장식은 alt="")
        alt = (img.get("alt") or "").strip()
        src = urljoin(base_url, (img.get("src") or "").strip()) if img.get("src") else ""
        if alt:
            body_txt = f"\n[그림: {alt}" + (f" | {src}]" if src else "]") + "\n"
            img.replace_with(NavigableString(body_txt))
        else:
            img.replace_with(NavigableString(""))
    for m in body.find_all(["video", "iframe"]):           # 영상: 존재 + 주소만 (자막·STT 는 범위 밖)
        src = urljoin(base_url, (m.get("src") or "").strip()) if m.get("src") else ""
        m.replace_with(NavigableString(f"\n[영상: {src}]\n" if src else "\n[영상 있음]\n"))
    for table in body.find_all("table"):
        table.replace_with(NavigableString("\n\n" + table_to_md(table) + "\n\n"))
    mark_headings(body)
    return body.get_text("\n", strip=True)


def collapse(text):
    """공백 정리 + 레이아웃 마커 제거 + 헤더/푸터 크롬 정확일치 제거.

    '## 헤딩' 앞에 빈 줄을 넣어 절 경계를 만든다. 이 사이트 HTML 은 문단 구분이 없어
    그냥 두면 빈 줄이 하나도 안 생기고, 그러면 청킹이 500자 지점에서 단어 중간을 자른다(실측).
    """
    kept = []
    for raw in text.split("\n"):
        line = re.sub(r"[ \t\xa0]+", " ", raw).strip()
        if not line:
            kept.append("")
            continue
        if line in NOISE_EXACT or NOISE_LINE.match(line):
            continue
        if line.startswith("## "):
            line = re.sub(r"\s*(열기|닫기)$", "", line)     # 아코디언 버튼 텍스트가 제목 뒤에 붙는다
            if kept and kept[-1] != "":
                kept.append("")                             # 절 경계 = 빈 줄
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
    """이용자가 '다음에 갈 곳'(신청·조회 화면, 관련 안내) 링크.

    a[href] 만 보면 안 된다 — 이 사이트의 신청·조회 버튼은 onclick="gfn_openUrl('https://fins…')"
    형태라 href 가 javascript:void(0) 다. 실측 8페이지에서 이 방식 URL 8개를 전부 놓치고 있었다.
    "어디서 신청하나요"가 최빈 질문인데 그 URL 이 데이터에 없으면 챗봇이 링크를 지어낸다.

    같은 호스트 링크도 남긴다 — 챗봇에겐 '다음 화면'이 같은 사이트인지 아닌지가 중요하지 않다.
    """
    seen, out = set(), []

    def add(text, raw):
        url = urljoin(base_url, raw.strip())
        p = urlparse(url)
        if p.scheme not in ("http", "https") or url in seen or url in NOISE_URLS or url == base_url:
            return
        seen.add(url)
        out.append({"text": (text or "")[:80], "url": url})

    for a in body.select("a[href]"):
        href = a["href"].strip()
        if not href.startswith(("#", "javascript:", "mailto:", "tel:")):
            add(_cell(a), href)

    for node in body.select("[onclick]"):                     # gfn_openUrl('https://...')
        for raw in OPENURL_RE.findall(node.get("onclick", "")):
            add(_cell(node), raw)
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
    return r, soup, body, collapse(node_to_text(body, page["url"]))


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
