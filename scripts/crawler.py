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
import sys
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


# JS 가 채우는 빈 결과표의 셀 값. 크롤 시점엔 껍데기라 그대로 두면 거짓이 된다.
# 실측: 은닉재산 포상금 자동계산기(hd_dclr) 가 "| 100% | 0 | 0 | 0 |" 10행을 그대로 뱉어
#      챗봇이 "포상금 0원" 이라고 답할 수 있었다.
PLACEHOLDER_CELL = {"", "0", "-", "0원"}


def _is_shell_table(body):
    """JS 가 채우기 전의 '빈 껍데기 표' 인가. body = [(원본 셀, 펼친 셀)] 데이터 행들.

    행 단위로는 못 잡는다: 계산기 행은 '| 100% | 0 | 0 | 0 |' 처럼 첫 칸이 라벨이라
    '전부 0' 규칙에 안 걸린다. 그래서 표 전체를 보되, '라벨+값' 행(원본 셀 2개 이상)만 센다 —
    '예상실회수금액을 입력해주세요.' 같은 전체폭 병합 안내 행(원본 셀 1개)까지 값으로 세면
    껍데기가 껍데기로 안 보인다(실측).
    """
    vals = [c.strip() for raw, cells in body if len(raw) > 1 for c in cells[1:]]
    return bool(vals) and all(v in PLACEHOLDER_CELL for v in vals)


def _is_placeholder_row(raw):
    """같은 안내문이 여러 칸에 복사된 행 ('예상실회수금액을 입력해주세요.' × 4칸).

    반드시 colspan 을 펼치기 '전' 의 원본 셀로 판정해야 한다.
    펼친 뒤에 보면 <td colspan=4> 짜리 병합 셀 하나가 '같은 값 4개' 로 보여
    멀쩡한 안내 행을 지운다(실측: dp_protlmts 의 계약이전 안내 행이 통째로 날아갔다).
    """
    v = [c.strip() for c in raw]
    return len(v) > 1 and len(set(v)) == 1


def table_to_md(table):
    """<table> 을 마크다운 파이프 표로. 열 구조를 보존하는 게 목적.

    JS 로 채워지는 결과표는 크롤 시점에 빈 껍데기다. 그 껍데기를 그대로 실으면
    챗봇이 '0원' 같은 없는 사실을 근거로 삼는다 → 빈 행은 버리고,
    남는 데이터 행이 없으면 표 자체를 버린다(헤딩과 [계산하기] 버튼은 본문에 남는다).
    """
    rows = []            # [(원본 셀, colspan 펼친 셀)]
    for tr in table.select("tr"):
        raw, cells = [], []
        for c in tr.find_all(["th", "td"], recursive=False):
            # colspan 만 펼친다. rowspan 은 이 사이트 표에 없어 무시.
            span = int(c.get("colspan", 1) or 1)
            raw.append(_cell(c))
            cells.extend([_cell(c)] * span)
        if cells:
            rows.append((raw, cells))
    if not rows:
        return ""
    head = rows[0][1]
    body = [(raw, cells) for raw, cells in rows[1:] if not _is_placeholder_row(raw)]
    if len(rows) > 1 and (not body or _is_shell_table(body)):   # 값이 하나도 없는 표 → 버린다
        return ""
    rows = [head] + [cells for _, cells in body]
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
class PageGone(Exception):
    """사이트에서 페이지가 사라졌다 (삭제/이동)."""


class PageBroken(Exception):
    """페이지는 있는데 본문 컨테이너를 못 찾았다. 레이아웃 변경일 수도, 삭제일 수도 있다."""


# 이 사이트는 없는 페이지에 404 를 안 준다. **HTTP 200 + '오류' 제목**을 준다(soft 404, 실측).
#   존재하지 않는 www URL  → 200, <title>오류 | KDIC 예금보험공사</title>, div.contents 없음
#   완전히 엉뚱한 경로      → 404
# 그래서 상태코드만 보면 '삭제된 페이지' 를 영원히 못 잡는다.
SOFT_404_TITLE = re.compile(r"^\s*오류\s*\|")


def render(page, session):
    """페이지를 받아 (응답, soup, body, 본문텍스트) 반환. 저장은 하지 않는다.

    update_pipeline 의 변경 감지도 이 함수를 써야 크롤과 동일한 텍스트를 비교하게 된다.
    본문 컨테이너는 기본 div.contents (KDIC 두 사이트 공통, 실측).
    구조가 다른 페이지는 인벤토리 항목에 "body_selector" 를 넣어 페이지 단위로 바꿀 수 있다.

    예외를 두 가지로 나눈다 — 갱신 감지가 '삭제' 와 '레이아웃 변경' 을 구분해야 하기 때문이다.
      PageGone   확실히 사라졌다 (404/410 또는 soft 404)
      PageBroken 있긴 한데 본문을 못 찾았다 → 사람이 봐야 한다 (자동 삭제하면 안 된다)
    """
    selector = page.get("body_selector", "div.contents")
    r = session.get(page["url"], headers=HEADERS, timeout=30)
    if r.status_code in (404, 410):
        raise PageGone(f"{page['id']}: HTTP {r.status_code} — 페이지가 사라졌습니다")
    r.raise_for_status()
    r.encoding = "utf-8"
    soup = BeautifulSoup(r.text, "lxml")

    title = soup.title.get_text() if soup.title else ""
    if SOFT_404_TITLE.match(title):
        raise PageGone(f"{page['id']}: 오류 페이지가 반환됨 (soft 404) — 페이지가 사라졌습니다")

    body = soup.select_one(selector)
    if body is None:
        raise PageBroken(
            f"{page['id']}: 본문 컨테이너({selector}) 없음. 레이아웃이 바뀌었거나 페이지가 사라졌습니다 — "
            f"probe_structure.py {page['id']} 로 확인하세요"
        )
    return r, soup, body, collapse(node_to_text(body, page["url"]))


VARIANT_TRIES = 5      # 판본이 갈릴 때 몇 번까지 다시 받아보나


def render_stable(page, session):
    """판본이 흔들리는 페이지를 안전하게 받는다.

    이 사이트는 같은 URL 로 서로 다른 판본을 준다(실측). dp_protlmts 는 12회 중 3회가
    갱신 전 각주("5천만원 이하 예금자는 …")를 달고 온다. 한 번만 받고 저장하면
    운에 따라 '틀린 예금보호한도' 가 코퍼스에 들어간다 — 챗봇이 그걸 근거로 답한다.

    그래서 항상 새 세션으로 한 번 더 받아 대조한다(+1 요청). 갈리면:
      - 인벤토리에 expect(반드시 들어 있어야 할 문자열)가 있으면 → 그 판본만 채택
      - 없으면 → 멈춘다. 어느 쪽이 맞는지는 기계가 정할 일이 아니다(사람이 원본을 봐야 한다).
    다수결로 정하지 않는 이유: 옛 캐시 노드가 다수일 수도 있다. 다수 = 정답이 아니다.
    """
    r, soup, body, text = render(page, session)
    r2, soup2, body2, text2 = render(page, requests.Session())      # 새 세션으로 재확인
    if text == text2:
        return r, soup, body, text

    seen = {text: (r, soup, body), text2: (r2, soup2, body2)}
    expect = page.get("expect")
    for _ in range(VARIANT_TRIES - 2):
        if expect and any(expect in t for t in seen):
            break
        time.sleep(DELAY_SEC)
        rn, sn, bn, tn = render(page, requests.Session())
        seen.setdefault(tn, (rn, sn, bn))

    (DATA / "variants").mkdir(parents=True, exist_ok=True)          # 사람이 볼 수 있게 전부 남긴다
    for t in seen:
        (DATA / "variants" / f"{page['id']}_{sha1(t)[:8]}.txt").write_text(t, encoding="utf-8")

    if not expect:
        raise RuntimeError(
            f"{page['id']}: 서버가 판본 {len(seen)}종을 서빙합니다 — 어느 쪽이 맞는지 자동으로 정할 수 없습니다.\n"
            f"  data/variants/{page['id']}_*.txt 를 열어 diff 로 비교하고, 맞는 판본에만 있는 문자열을\n"
            f"  인벤토리 항목에 \"expect\": \"...\" 로 넣어 주세요 (판정 근거는 주석으로 남기세요)."
        )
    for t, (rr, ss, bb) in seen.items():
        if expect in t:
            print(f"      판본 {len(seen)}종 관측 → expect 로 채택 ({sha1(t)[:8]})")
            return rr, ss, bb, t
    raise RuntimeError(
        f"{page['id']}: {VARIANT_TRIES}회 받았는데 expect(\"{expect}\")가 든 판본이 한 번도 안 왔습니다.\n"
        f"  원본이 실제로 바뀌었을 수 있습니다. data/variants/{page['id']}_*.txt 확인 후 expect 를 갱신하세요."
    )


def crawl(page, session, force=False):
    meta_path = DATA / "meta" / f"{page['id']}.json"
    if meta_path.exists() and not force:
        return "skip"

    r, soup, body, text = render_stable(page, session)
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


def _selftest():
    """table_to_md 회귀 검사. 둘 다 실제로 겪은 사고다.

    python3 crawler.py --selftest
    """
    def md(html):
        return table_to_md(BeautifulSoup(html, "lxml").find("table"))

    # 1) JS 가 채우기 전의 빈 계산기 표 → 통째로 버려야 한다.
    #    안 버리면 챗봇이 "포상금 0원" 이라고 답한다.
    shell = """<table><tr><th>회수기여도</th><th>포상금</th><th>원천징수</th><th>실지급액</th></tr>
    <tr><td>100%</td><td>0</td><td>0</td><td>0</td></tr>
    <tr><td>90%</td><td>0</td><td>0</td><td>0</td></tr></table>"""
    assert md(shell) == "", md(shell)

    # 2) 전체 폭을 차지하는 colspan 병합 행 → 살려야 한다.
    #    펼친 뒤에 '같은 값 4개' 로 보고 지웠다가 dp_protlmts 안내문을 통째로 날렸다.
    merged = """<table><tr><th>구분</th><th>내용</th></tr>
    <tr><td colspan="2">1억원 이하 예금자는 계속 거래하실 수 있습니다.</td></tr></table>"""
    assert "1억원 이하 예금자는 계속 거래하실 수 있습니다." in md(merged), md(merged)

    # 3) 0 이 진짜 값인 통계표 → 살려야 한다 (부보금융회사 변동 현황에 0 이 실제로 있다).
    real = """<table><tr><th>권역</th><th>신규</th><th>해산</th></tr>
    <tr><td>은행</td><td>0</td><td>1</td></tr></table>"""
    assert "| 은행 | 0 | 1 |" in md(real), md(real)

    print("selftest OK — 빈 계산기 표 버림 / colspan 병합 행 살림 / 0 인 실제 값 살림")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
        sys.exit(0)
    main()
