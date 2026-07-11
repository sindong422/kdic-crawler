"""첨부 텍스트 추출 (kordoc). 결정론적 파서라 'LLM 미사용' 원칙과 호환.

hwp5txt 는 HWP 표를 못 살려 내용이 거의 소실된다(<표> 마커만 남음).
kordoc 은 표 구조까지 마크다운으로 복원하므로 이걸로 통일한다.

중복 제거: 같은 서식이 HWP·PDF 두 형식으로 존재 → base 이름 기준 1개만 추출, HWP 우선.
한글 파일명은 NFC/NFD 정규화 차이로 open() 이 깨지므로 os.listdir() 이 준 실제 이름을 그대로 쓴다.
"""
import os
import subprocess
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
KORDOC = ROOT.parent / "node_modules" / ".bin" / "kordoc"
PREFERENCE = [".hwp", ".hwpx", ".pdf", ".docx", ".doc", ".xlsx", ".xls"]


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
        names = [n for n in os.listdir(page_dir) if not n.startswith(".")]
        for name in pick(names):
            src = page_dir / name
            r = subprocess.run([str(KORDOC), str(src)], capture_output=True)  # 진행로그는 stderr
            md = unicodedata.normalize("NFC", r.stdout.decode("utf-8", "replace")).strip()
            if r.returncode != 0 or not md:
                print(f"  !! {page_dir.name}/{name}: rc={r.returncode} {r.stderr.decode()[:120]}")
                continue
            dst = outdir / (unicodedata.normalize("NFC", os.path.splitext(name)[0]) + ".md")
            dst.write_text(md, encoding="utf-8")
            print(f"  OK {page_dir.name}/{name:<40} -> {len(md):>6,}자")


if __name__ == "__main__":
    main()
