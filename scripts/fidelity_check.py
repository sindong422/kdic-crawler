"""수집 데이터 충실도 검증 — 저장본을 만든 파서와 '독립적인' 방법으로 라이브 원문과 대조.

crawler.py 를 재실행해 같은 값이 나오는지 보는 건 결정론 확인일 뿐, 파서가 콘텐츠를
누락/오염했는지는 못 잡는다. 그래서 세 가지를 따로 본다.

  [A] 안정성: 라이브 fetch → crawler.render() 텍스트 해시 == 저장된 content_sha1
  [B] 무오염: 저장 텍스트의 모든 내용(표 셀 포함)이 '노이즈 필터 없는' 원시 추출에 존재
              (파서가 지어낸 문장이 없다는 증명)
  [C] 무누락: 원시 추출 − 저장 텍스트 = 전부 알려진 크롬/노이즈인지 리포트
              (노이즈 필터가 진짜 콘텐츠를 먹지 않았다는 증명 — 사람이 최종 확인)

  [D] 첨부: 라이브 재다운로드 sha1 == 저장 파일 sha1  (--attachments)
"""
import argparse
import copy
import hashlib
import json
import re
import time
from pathlib import Path

import requests
from bs4 import BeautifulSoup

from crawler import DATA, HEADERS, render, sha1
from inventory import PAGES

WS = re.compile(r"\s+")


def norm(s):
    return WS.sub(" ", s).strip()


def naive_text(html, selector="div.contents"):
    """노이즈 필터·표 변환 없이 본문 컨테이너를 통째로 텍스트화한 대조군."""
    soup = BeautifulSoup(html, "lxml")
    body = copy.copy(soup.select_one(selector))
    for t in body(["script", "style", "noscript"]):
        t.decompose()
    return body.get_text("\n", strip=True)


def stored_units(text):
    """저장 텍스트를 검사 단위로 분해. 마크다운 표는 셀 단위로 푼다.

    파서가 '붙인 표식'은 대조 대상에서 뺀다. 안 빼면 우리가 만든 마커를
    "라이브에 없는 문장"으로 오탐한다(실측 221건 전부 이것이었다).

      '## 제목'      → 마커만 떼고 '제목' 을 본다. 제목 글자는 원문에 실재한다.
      '[그림: …]'    → alt 속성에서 온 것. 원시 추출(get_text)은 속성을 안 읽으므로 대조 불가 → 건너뛴다.
      '[영상: …]'    → src 속성. 위와 같다.
    """
    units = []
    for line in text.split("\n"):
        line = line.strip()
        if not line or re.fullmatch(r"\|(---\|)+", line):
            continue
        if line.startswith(("[그림:", "[영상")):   # HTML 속성 유래 — 텍스트 대조 대상 아님
            continue
        if line.startswith("## "):                 # 우리가 붙인 절 경계 마커
            line = line[3:].strip()
        if line.startswith("|"):
            for cell in line.strip("|").split("|"):
                cell = norm(cell.replace("\\|", "|"))
                if cell:
                    units.append(cell)
        else:
            units.append(norm(line))
    return units


def check_page(page, session):
    pid = page["id"]
    stored = (DATA / "text" / f"{pid}.txt").read_text(encoding="utf-8")
    meta = json.loads((DATA / "meta" / f"{pid}.json").read_text(encoding="utf-8"))

    r, _, _, live_text = render(page, session)
    live_naive = naive_text(r.text, page.get("body_selector", "div.contents"))
    naive_blob = norm(live_naive)

    # [A] 안정성
    a_ok = sha1(live_text) == meta["content_sha1"]

    # [B] 무오염: 저장 내용이 전부 라이브 원시 텍스트에 존재하는가
    missing = [u for u in stored_units(stored) if u not in naive_blob]

    # [C] 무누락: 원시 라인 중 저장본에 없는 것
    stored_blob = norm(" ".join(stored_units(stored)))
    dropped = []
    for line in live_naive.split("\n"):
        n = norm(line)
        if n and n not in stored_blob and n not in dropped:
            dropped.append(n)

    return a_ok, missing, dropped


def check_attachments(session):
    print("\n[D] 첨부 재다운로드 대조")
    from fetch_attachments import ENDPOINT
    for mp in sorted((DATA / "meta").glob("*.json")):
        meta = json.loads(mp.read_text(encoding="utf-8"))
        if not meta["attachments"]:
            continue
        session.get(meta["source_url"], headers=HEADERS, timeout=30)
        for att in meta["attachments"]:
            local = DATA / "attachments" / meta["page_id"] / att["file_name"]
            r = session.post(
                f"https://{meta['host']}{ENDPOINT[meta['host']]}",
                headers={**HEADERS, "Content-Type": "application/json", "Referer": meta["source_url"]},
                data=json.dumps({"encAtchFilePathNm": att["enc_path"], "encOrgnlFileNm": att["enc_name"]}),
                timeout=60,
            )
            same = hashlib.sha1(r.content).hexdigest() == hashlib.sha1(local.read_bytes()).hexdigest()
            print(f"  {'PASS' if same else 'FAIL'}  {meta['page_id']}/{att['file_name']}  ({len(r.content):,}B)")
            time.sleep(0.5)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("ids", nargs="*")
    ap.add_argument("--attachments", action="store_true")
    args = ap.parse_args()

    session = requests.Session()
    total_missing = 0
    for p in PAGES:
        if args.ids and p["id"] not in args.ids:
            continue
        a_ok, missing, dropped = check_page(p, session)
        print(f"\n=== {p['id']} ===")
        print(f"  [A] 라이브 == 저장본 (content_sha1): {'PASS' if a_ok else 'CHANGED — 원본이 바뀜, update_pipeline 로 확인'}")

        # [A] 가 CHANGED 면 지금 받은 라이브가 저장본과 '다른 판본' 이다.
        # 그 상태에서 [B](저장 내용 ⊆ 라이브)를 판정하면 당연히 어긋난다 — 파서 결함이 아니다.
        # 이 사이트는 같은 URL 로 판본 2종을 번갈아 주므로(데이터_품질_이슈 Q-2) 실제로 자주 걸린다.
        if not a_ok:
            print("  [B] 무오염: 판정 보류 — 라이브가 저장본과 다른 판본입니다 "
                  "(파서 문제 아님). update_pipeline check 로 진짜 변경인지 확인하세요")
        else:
            print(f"  [B] 무오염 (저장 내용 ⊆ 라이브 원시): {'PASS' if not missing else f'FAIL {len(missing)}건'}")
            for u in missing[:5]:
                print(f"        !! 라이브에 없음: {u[:80]}")
            total_missing += len(missing)
        print(f"  [C] 파서가 버린 라인 {len(dropped)}건 (전부 크롬이어야 정상):")
        for d in dropped:
            print(f"        - {d[:90]}")
        time.sleep(1.0)

    if args.attachments:
        check_attachments(session)

    print(f"\n무오염 위반 합계: {total_missing}건")


if __name__ == "__main__":
    main()
