"""트리거 기반 갱신 감지 프로토타입.

  snapshot        baseline 해시 저장
  check [--ids]   재수집 후 비교 → 변경분 목록
  apply           변경분만 재크롤 + 재청킹

감지 키는 본문 텍스트 해시(content_sha1).
원본 HTML 해시(raw_sha1)로 비교하면 내용이 그대로여도 항상 CHANGED 가 뜬다.
HTML 에 common.js?ver=20260710174243 같은 휘발성 버전 타임스탬프가 박혀 있기 때문.
"""
import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

import requests

from crawler import DATA, now_iso, render, sha1
from inventory import PAGES

SNAP = DATA / "snapshot.json"
BY_ID = {p["id"]: p for p in PAGES}


def load_meta(pid):
    return json.loads((DATA / "meta" / f"{pid}.json").read_text(encoding="utf-8"))


def snapshot():
    snap = {"created_at": now_iso(), "pages": {}}
    for p in PAGES:
        m = load_meta(p["id"])
        snap["pages"][p["id"]] = {"content_sha1": m["content_sha1"], "raw_sha1": m["raw_sha1"]}
    SNAP.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"baseline 저장: {len(snap['pages'])}페이지 -> {SNAP}")


def check(ids):
    if not SNAP.exists():
        sys.exit("snapshot 먼저 실행")
    snap = json.loads(SNAP.read_text(encoding="utf-8"))["pages"]
    session = requests.Session()
    changed = []
    for pid in ids or [p["id"] for p in PAGES]:
        _, _, _, text = render(BY_ID[pid], session)
        new, old = sha1(text), snap[pid]["content_sha1"]
        state = "SAME" if new == old else "CHANGED"
        if state == "CHANGED":
            changed.append(pid)
        print(f"  {state:<8} {pid:<13} {old[:10]} -> {new[:10]}")
        time.sleep(1.0)
    print(f"\n변경 {len(changed)}건: {changed or '없음'}")
    (DATA / "changed.json").write_text(json.dumps(changed, ensure_ascii=False), encoding="utf-8")
    return changed


def apply(ids):
    changed = ids or json.loads((DATA / "changed.json").read_text(encoding="utf-8"))
    if not changed:
        print("변경 없음 — 재적재 생략"); return
    here = Path(__file__).parent
    subprocess.run([sys.executable, str(here / "crawler.py"), "--force", *changed], check=True)
    subprocess.run([sys.executable, str(here / "chunker.py")], check=True)
    # 소화된 변경 목록을 비워 stale apply 재실행을 막는다
    (DATA / "changed.json").write_text("[]", encoding="utf-8")
    print(f"재적재 완료: {changed}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["snapshot", "check", "apply"])
    ap.add_argument("--ids", nargs="*", default=[])
    a = ap.parse_args()
    {"snapshot": lambda: snapshot(), "check": lambda: check(a.ids), "apply": lambda: apply(a.ids)}[a.cmd]()
