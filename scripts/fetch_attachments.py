"""첨부파일 다운로드.

gfn_downloadFile(encAtchFilePathNm, encOrgnlFileNm) 를 dev_pjm.js 에서 역해석한 결과:
  POST {host}/cm/file/downloadFile.do   (fins 는 /api 접두어가 붙는다 — 호스트별로 다름)
  body: JSON {encAtchFilePathNm, encOrgnlFileNm}
  응답: 바이너리 + Content-Disposition 에 URL 인코딩된 원본 파일명
세션 쿠키가 필요하므로 원 페이지를 먼저 GET 한다.
"""
import json
import sys
import re
import time
import unicodedata
from pathlib import Path
from urllib.parse import unquote, urlparse

import requests

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    )
}
# 호스트별 경로 차이(/api 접두어). 한쪽 경로로 다 쏘면 404 + 1KB 에러페이지를 받는다.
ENDPOINT = {
    "www.kdic.or.kr": "/cm/file/downloadFile.do",
    "fins.kdic.or.kr": "/api/cm/file/downloadFile.do",
}
MAGIC = [
    (b"\xd0\xcf\x11\xe0", "hwp/ole"),
    (b"%PDF", "pdf"),
    (b"PK\x03\x04", "zip(hwpx/xlsx/docx)"),
]


def sniff(blob):
    for sig, name in MAGIC:
        if blob.startswith(sig):
            return name
    return f"unknown({blob[:4]!r})"


def filename_from(resp, fallback):
    cd = resp.headers.get("Content-Disposition", "")
    m = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)\"?", cd)
    name = unquote(m.group(1)) if m else fallback
    return unicodedata.normalize("NFC", name)


def main():
    # 페이지를 지정하면 그것만 처리한다.
    # 없으면 한 페이지를 갱신할 때도 전 페이지 첨부를 다시 내려받는다(실전프로젝트3에서 발견).
    ids = set(sys.argv[1:])
    metas = [p for p in sorted((DATA / "meta").glob("*.json"))
             if not ids or p.stem in ids]
    total = ok = 0
    for mp in metas:
        meta = json.loads(mp.read_text(encoding="utf-8"))
        atts = meta.get("attachments") or []
        if not atts:
            continue
        host = meta["host"]
        outdir = DATA / "attachments" / meta["page_id"]
        outdir.mkdir(parents=True, exist_ok=True)

        s = requests.Session()
        s.get(meta["source_url"], headers=HEADERS, timeout=30)  # 세션 쿠키 확보

        # 같은 서식이 표의 여러 행에서 링크되는 페이지가 있다(구비서류 안내 등).
        # 같은 토큰은 한 번만 받고 나머지 항목엔 결과만 복사한다 — 중복 다운로드 방지.
        done = {}
        for att in atts:
            total += 1
            key = (att["enc_path"], att["enc_name"])
            if key in done:
                att.update(done[key])
                ok += 1
                print(f"  == {meta['page_id']}[{att['idx']:>2}] 중복 링크 — 재사용        {done[key]['file_name']}")
                continue

            url = f"https://{host}{ENDPOINT[host]}"
            r = s.post(
                url,
                headers={**HEADERS, "Content-Type": "application/json", "Referer": meta["source_url"]},
                data=json.dumps({"encAtchFilePathNm": att["enc_path"], "encOrgnlFileNm": att["enc_name"]}),
                timeout=60,
            )
            fname = filename_from(r, f"{meta['page_id']}_{att['idx']}.bin")
            kind = sniff(r.content)
            if r.status_code != 200 or kind.startswith("unknown"):
                print(f"  !! {meta['page_id']}[{att['idx']}] status={r.status_code} bytes={len(r.content)} {kind}")
                continue
            (outdir / fname).write_bytes(r.content)
            info = {"file_name": fname, "bytes": len(r.content), "format": kind}
            att.update(info)
            done[key] = info
            ok += 1
            print(f"  OK {meta['page_id']}[{att['idx']:>2}] {len(r.content):>8,}B {kind:<18} {fname}")
            time.sleep(0.5)

        mp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n첨부 링크 {ok}/{total} 처리 (매직넘버 검증 통과, 중복 링크는 재사용)")


if __name__ == "__main__":
    main()
