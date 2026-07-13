"""첨부 텍스트 추출 (kordoc). 결정론적 파서라 'LLM 미사용' 원칙과 호환.

hwp5txt 는 HWP 표를 못 살려 내용이 거의 소실된다(<표> 마커만 남음).
kordoc 은 표 구조까지 마크다운으로 복원하므로 이걸로 통일한다.

중복 제거: 같은 서식이 HWP·PDF 두 형식으로 존재 → base 이름 기준 1개만 추출, HWP 우선.
한글 파일명은 NFC/NFD 정규화 차이로 open() 이 깨지므로 os.listdir() 이 준 실제 이름을 그대로 쓴다.
"""
import os
import re
import subprocess
import sys
import unicodedata

import pii
from pathlib import Path

from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
KORDOC = ROOT.parent / "node_modules" / ".bin" / "kordoc"
PREFERENCE = [".hwp", ".hwpx", ".pdf", ".docx", ".doc", ".xlsx", ".xls"]
# 문서가 아닌 첨부는 텍스트로 만들 게 없다 (예: 예금보호 로고 이미지 묶음 PROTECT_LOGO.zip)
NON_DOC = {".zip", ".png", ".jpg", ".jpeg", ".gif", ".ai", ".psd"}

HTML_TABLE = re.compile(r"<table[\s\S]*?</table>", re.I)


def _md_table(html):
    """kordoc 이 복잡한 표를 HTML 로 내보낼 때가 있다. 마크다운 표로 바꾼다.

    안 그러면 청크에 <table><tr><th> 태그가 그대로 섞여 임베딩 품질이 떨어진다(실측).
    crawler.table_to_md 와 같은 방식이지만, 여기선 rowspan/colspan 을 펼쳐야 한다.
    """
    soup = BeautifulSoup(html, "lxml")
    table = soup.find("table")
    if not table:
        return ""
    grid, spans = [], {}          # spans: (row, col) -> 값 (rowspan 이월분)
    for r, tr in enumerate(table.find_all("tr")):
        row, c = [], 0
        while (r, c) in spans:    # 위 행에서 내려온 rowspan 자리 먼저 채운다
            row.append(spans.pop((r, c))); c += 1
        for cell in tr.find_all(["th", "td"]):
            txt = re.sub(r"\s+", " ", cell.get_text(" ", strip=True)).replace("|", "\\|")
            cs, rs = int(cell.get("colspan", 1) or 1), int(cell.get("rowspan", 1) or 1)
            for _ in range(cs):
                row.append(txt)
                for extra in range(1, rs):
                    spans[(r + extra, c)] = txt
                c += 1
            while (r, c) in spans:
                row.append(spans.pop((r, c))); c += 1
        if row:
            grid.append(row)
    if not grid:
        return ""
    w = max(len(x) for x in grid)
    grid = [x + [""] * (w - len(x)) for x in grid]
    out = ["| " + " | ".join(grid[0]) + " |", "|" + "---|" * w]
    out += ["| " + " | ".join(x) + " |" for x in grid[1:]]
    return "\n".join(out)


def clean(md):
    """kordoc 산출물에서 HTML 표를 마크다운으로 치환하고, 남은 태그를 정리한다."""
    md = HTML_TABLE.sub(lambda m: "\n" + _md_table(m.group(0)) + "\n", md)
    md = re.sub(r"<br\s*/?>", " ", md, flags=re.I)
    md = re.sub(r"</?[a-zA-Z][^>]*>", "", md)     # 남은 짝 없는 태그 제거
    return re.sub(r"\n{3,}", "\n\n", md).strip()


def pick(names):
    """base 이름별로 선호 형식 1개만 남긴다."""
    groups = {}
    for n in names:
        stem, ext = os.path.splitext(n)
        groups.setdefault(unicodedata.normalize("NFC", stem), []).append((ext.lower(), n))
    chosen = []
    for stem, items in sorted(groups.items()):
        items.sort(key=lambda x: PREFERENCE.index(x[0]) if x[0] in PREFERENCE else 99)
        chosen.append(items[0][1])
    return chosen


def main():
    if not KORDOC.exists():
        sys.exit(f"kordoc 없음: {KORDOC}  ->  npm install kordoc")
    ids = set(sys.argv[1:])
    base = DATA / "attachments"
    if not base.exists():
        print("첨부 없음"); return

    for page_dir in sorted(base.iterdir()):
        if not page_dir.is_dir() or (ids and page_dir.name not in ids):
            continue
        outdir = DATA / "att_text" / page_dir.name
        outdir.mkdir(parents=True, exist_ok=True)
        names = [n for n in os.listdir(page_dir)
                 if not n.startswith(".") and os.path.splitext(n)[1].lower() not in NON_DOC]
        for name in pick(names):
            src = page_dir / name
            r = subprocess.run([str(KORDOC), str(src)], capture_output=True)  # 진행로그는 stderr
            md = clean(unicodedata.normalize("NFC", r.stdout.decode("utf-8", "replace")))
            # 신청서 '샘플' 서식에 체크섬이 맞는 주민번호가 들어 있다(실측 620123-2234567).
            # 디스크·git·청크 어디에도 남기지 않는다 — 원문 보존의 유일한 예외다(pii.py 참고).
            md = pii.mask(md)
            if r.returncode != 0 or not md:
                print(f"  !! {page_dir.name}/{name}: rc={r.returncode} {r.stderr.decode()[:120]}")
                continue
            dst = outdir / (unicodedata.normalize("NFC", os.path.splitext(name)[0]) + ".md")
            dst.write_text(md, encoding="utf-8")
            print(f"  OK {page_dir.name}/{name:<40} -> {len(md):>6,}자")


if __name__ == "__main__":
    main()
