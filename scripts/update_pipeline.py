"""갱신 파이프라인 — 사이트의 '모든' 변경을 탐지하고 반영한다.

  snapshot              baseline 저장 (페이지 + 자산)
  check   [--ids]       페이지 변경 + 자산 프로브 (수십 초 — 평소엔 이것만)
  check   --assets      자산 전체 재수집 비교      (수 분 — 프로브 사각지대 보완, 주 1회)
  check   --new         + 신규 페이지 발견       (사이트 메뉴 대비)
  apply                 변경분만 반영 → 재청킹 → 벡터 인덱스 재구축

다루는 변경 유형 — 하나라도 빠지면 챗봇이 낡은 답을 한다.

  | 변경                | 탐지                          | 반영                       |
  |---------------------|-------------------------------|----------------------------|
  | 페이지 수정         | content_sha1                  | crawler --force            |
  | 페이지 신규         | coverage_check (사이트 메뉴)  | 관리자가 확인 후 인벤토리 추가 |
  | 페이지 삭제         | PageGone (soft 404)           | 관리자가 확인 후 삭제        |
  | 페이지 깨짐         | PageBroken (컨테이너 없음)     | 사람이 봐야 한다            |
  | 동적 조회표 행 변경 | dyn 파일 해시                 | fetch_dyntable             |
  | FAQ 항목 변경       | faq 파일 해시                 | faq_crawler                |
  | 영상 교체           | media_url (본문에 포함)        | fetch_media_text           |
  | 첨부 변경           | meta.attachments 해시          | fetch_attachments          |

■ 감지 키는 본문 텍스트 해시(content_sha1)
  원본 HTML 해시(raw_sha1)로 비교하면 내용이 그대로여도 항상 CHANGED 가 뜬다 —
  HTML 에 common.js?ver=<접속시각> 이 박혀 있기 때문.

■ 삭제는 자동으로 하지 않는다
  페이지가 사라진 것처럼 보여도 지우지 않는다. 사이트 장애일 수도 있다.
  GONE 으로 보고만 하고, 관리자가 확인한 뒤 삭제한다(되돌릴 수 없는 작업이므로).
"""
import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

import requests

from crawler import DATA, HEADERS, ROOT, PageBroken, PageGone, now_iso, render, sha1
from inventory import PAGES

SNAP = DATA / "snapshot.json"
BY_ID = {p["id"]: p for p in PAGES}
SCRIPTS = Path(__file__).parent


def load_meta(pid):
    p = DATA / "meta" / f"{pid}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


# ---------------------------------------------------------------- 안정 해시
#
# 본문 '안'에도 휘발성 필드가 있다 — 게시판형 페이지의 **조회수**다.
# 실측: 스케줄러의 첫 자동 check 가 dp_gudn_data 를 CHANGED 로 보고했는데,
#       diff 를 떠 보니 바뀐 건 "조회 4856 → 4857" 뿐이었다.
#       조회수는 사람이 열람할 때마다 오르므로 이런 페이지는 '영원히 변경' 으로 뜬다.
# ?ver=(raw_sha1), collected_at(자산 해시)과 같은 부류다 — 변경 '판정' 은 안정 해시로 한다.
# 저장·원문 대조는 그대로 원문(content_sha1)을 쓴다. 판정만 마스킹한다.
VIEWS = re.compile(r"(조회\s*(수)?\s*[:|]?\s*)\d[\d,]*")


def stable_text(text):
    return VIEWS.sub(r"\g<1>N", text)


def stable_sha1(text):
    return sha1(stable_text(text))


# ---------------------------------------------------------------- 자산 해시
#
# ★ 파일을 통째로 해시하면 안 된다. 수집 시각(collected_at / transcribed_at)이 들어 있어서
#   내용이 그대로여도 재수집할 때마다 해시가 바뀐다 — 289행 → 289행인데 CHANGED 로 뜬다(실측).
#   raw_sha1(?ver=<접속시각>) 로 페이지를 비교하면 안 되는 것과 똑같은 실수다.
#   **내용만** 해시한다.
VOLATILE = {"collected_at", "transcribed_at", "record_id", "faq_id"}


def _content_of(rec):
    """레코드에서 휘발성 필드를 뺀 '내용' 만."""
    if "fields" in rec:                                   # 동적 조회표 1행
        return json.dumps(rec["fields"], ensure_ascii=False, sort_keys=True)
    if "segments" in rec:
        # 영상 자막 — **자막 텍스트로 비교하면 안 된다.**
        # STT 는 비결정적이다(beam search + 부동소수점). 같은 영상을 다시 받아도
        # 자막이 미세하게 달라져서 매번 CHANGED 오탐이 난다(실측).
        # '영상이 바뀌었나' 는 영상 자체(주소 + 길이)로 판정한다. 자막은 그 결과물일 뿐이다.
        return json.dumps([rec.get("media_url"), rec.get("duration_sec")], ensure_ascii=False)
    if "question" in rec:                                 # FAQ
        return json.dumps([rec["question"], rec["answer"]], ensure_ascii=False)
    return json.dumps({k: v for k, v in rec.items() if k not in VOLATILE},
                      ensure_ascii=False, sort_keys=True)


def asset_hashes():
    """페이지 본문 밖의 수집물. 이것들도 안 보면 챗봇이 낡은 답을 한다.

    동적 조회표(지급대행점 2,153곳)가 늘어나도, FAQ 가 추가돼도, 영상이 바뀌어도
    페이지 본문 해시는 그대로다 — 그 데이터는 본문이 아니라 별도 파일에 있으니까.
    """
    out = {}
    for d in ("dyn", "faq", "media"):
        if not (DATA / d).exists():
            continue
        for p in sorted((DATA / d).glob("*.jsonl")):
            recs = [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
            body = "\n".join(_content_of(r) for r in recs)
            out[f"{d}:{p.stem}"] = {"sha1": sha1(body), "rows": len(recs)}
    # 첨부: 파일명 + **추출된 텍스트** 의 해시.
    # 파일명만 보면 '같은 이름으로 내용이 바뀐 서식' 을 못 잡는다 —
    # 서식이 개정되면 파일명은 그대로인 채 안의 표만 바뀌는 게 흔하다.
    for pid in BY_ID:
        d = DATA / "att_text" / pid
        if not d.exists():
            continue
        parts = []
        for f in sorted(d.glob("*.md")):
            parts.append(f.stem + "\n" + f.read_text(encoding="utf-8"))
        if parts:
            out[f"att:{pid}"] = {"sha1": sha1("\n\n".join(parts)), "rows": len(parts)}
    return out


# ---------------------------------------------------------------- 싼 프로브
#
# 자산 변경을 '재수집 없이' 몇 초 만에 잡는다. 이게 없으면 자산 확인이 항상 수 분이다
# (동적표 300 POST + FAQ 5게시판). 프로브가 용의자를 찾으면 그 자산만 재수집해 확정한다.
#
#   | 자산   | 프로브                                   | 요청 수 | 잡는 것                    |
#   | 영상   | HEAD → Content-Length + Last-Modified    | 1       | 파일 교체                  |
#   | 동적표 | 마지막 페이지 + 그 너머 (꼬리 프로브)      | 2/표    | 행 추가·삭제 + 꼬리 변경    |
#   | FAQ    | 게시판 전 페이지 (원래 2~3 GET 뿐)        | 2~3/판  | 전부 (사실상 전체 확인)     |
#
# 사각지대(정직하게): 동적표의 '중간 행만' 바뀌는 경우.
#   머리(첫 10행)는 페이지 본문에 실려 content_sha1 이 잡고, 꼬리는 프로브가 잡는다.
#   중간만 바뀌면 둘 다 못 본다 → 주기적으로 check --assets (전체 재수집) 를 돌려 보완한다.
PROBE_DELAY = 0.3


def _dyn_tail_probe(session, page, rows_known):
    """마지막 페이지의 내용 + 그 너머의 행 존재 여부. 요청 2번."""
    last = max((rows_known - 1) // 10, 0)
    out = {}
    for cur in (last, last + 1):
        r = session.post(page["url"], headers={**HEADERS, "Referer": page["url"]},
                         data={"curPage": str(cur), "pageSize": "10"}, timeout=20)
        r.encoding = "utf-8"
        _, rows = _dyn_parse(r.text, page.get("body_selector", "div.contents"))
        out[cur] = rows
        time.sleep(PROBE_DELAY)
    tail = json.dumps(out[last], ensure_ascii=False, sort_keys=True)
    return {"tail_sha": sha1(tail), "beyond_rows": len(out[last + 1])}


def _dyn_parse(html, selector):
    from fetch_dyntable import parse_rows
    return parse_rows(html, selector)


def _faq_probe(board_id):
    """게시판 전 페이지를 읽어 asset_hashes 와 '같은 형태'의 내용 해시를 만든다.

    FAQ 는 원래 게시판당 2~3 GET 뿐이라 프로브가 곧 전체 확인이다.
    _content_of 와 같은 표현을 쓰므로 baseline 자산 해시와 직접 비교된다.
    """
    from faq_crawler import BOARDS, parse_items
    board = BOARDS[board_id]
    session = requests.Session()          # 게시판마다 새 세션 (curPage 세션 오염 방지)
    seen, parts = set(), []
    for page_no in range(1, 11):
        url = board["url"] if page_no == 1 else f"{board['url']}?curPage={page_no}"
        r = session.get(url, headers=HEADERS, timeout=20)
        r.encoding = "utf-8"
        fresh = [(q, a) for q, a in parse_items(r.text) if q not in seen]
        if not fresh:
            break
        for q, a in fresh:
            seen.add(q)
            parts.append(json.dumps([q, a], ensure_ascii=False))
        time.sleep(PROBE_DELAY)
    # ★ 구분자가 asset_hashes 와 '한 글자라도' 다르면 전 게시판이 CHANGED 오탐이 난다(실측).
    #   비교 가능한 해시는 같은 코드로 만들어야 한다 — 그래서 조립 형식을 asset_hashes 와 맞춘다.
    return {"sha1": sha1("\n".join(parts)), "rows": len(parts)}


def _media_probe(url):
    """HEAD 요청 — 파일 크기·수정시각. 영상이 교체됐는지 1요청으로 안다."""
    r = requests.head(url, headers=HEADERS, timeout=15, allow_redirects=True)
    return {"length": r.headers.get("Content-Length"),
            "modified": r.headers.get("Last-Modified")}


def probe_assets(snap, recollect_suspects=True):
    """싼 프로브로 자산 변경을 잡는다 (~25 요청, 수십 초).

    반환: 확정된 변경 자산 키 목록.
    동적표는 프로브가 용의자만 찾고, 재수집으로 확정한다(그 표 하나만).
    """
    print("\n== 자산 프로브 (재수집 없이 빠르게) ==")
    old_probes = snap.get("probes", {})
    old_assets = snap.get("assets", {})
    changed = []
    session = requests.Session()

    # 영상 — HEAD
    media_dir = DATA / "media"
    for f in sorted(media_dir.glob("*.jsonl")) if media_dir.exists() else []:
        rec = json.loads(f.read_text(encoding="utf-8").splitlines()[0])
        key = f"media:{f.stem}"
        try:
            now = _media_probe(rec["media_url"])
        except Exception as e:
            print(f"  {'ERROR':<8} {key}  {type(e).__name__}")
            continue
        was = old_probes.get(key)
        if was and (was.get("length"), was.get("modified")) != (now["length"], now["modified"]):
            changed.append(key)
            print(f"  {'CHANGED':<8} {key}  파일 크기/수정시각이 다름 → 영상 교체됨")
        else:
            print(f"  {'SAME':<8} {key}  ({now['length']}B)")

    # FAQ — 프로브가 곧 전체 확인
    from faq_crawler import BOARDS
    for board_id in BOARDS:
        key = f"faq:{board_id}"
        if key not in old_assets:
            continue
        try:
            now = _faq_probe(board_id)
        except Exception as e:
            print(f"  {'ERROR':<8} {key}  {type(e).__name__}")
            continue
        if now["sha1"] != old_assets[key]["sha1"]:
            changed.append(key)
            print(f"  {'CHANGED':<8} {key}  {old_assets[key]['rows']}건 -> {now['rows']}건")
        else:
            print(f"  {'SAME':<8} {key}  ({now['rows']}건)")

    # 동적표 — 꼬리 프로브 → 용의자만 재수집해 확정
    for pid, page in BY_ID.items():
        key = f"dyn:{pid}"
        if key not in old_assets:
            continue
        rows_known = old_assets[key]["rows"]
        try:
            now = _dyn_tail_probe(session, page, rows_known)
        except Exception as e:
            print(f"  {'ERROR':<8} {key}  {type(e).__name__}")
            continue
        was = old_probes.get(key)
        suspicious = (now["beyond_rows"] > 0                       # 행이 늘었다
                      or (was and was.get("tail_sha") != now["tail_sha"]))   # 꼬리가 바뀌었다
        if not suspicious:
            print(f"  {'SAME':<8} {key}  (꼬리 일치, 행수 불변)")
            continue
        if not recollect_suspects:
            changed.append(key)
            print(f"  {'SUSPECT':<8} {key}  꼬리/행수 변화 — check --assets 로 확정 필요")
            continue
        print(f"  {'SUSPECT':<8} {key}  꼬리/행수 변화 → 이 표만 재수집해 확정 …")
        from fetch_dyntable import crawl as dyn_crawl
        dyn_crawl(pid, delay=0.5)
        new_hash = asset_hashes().get(key)
        if new_hash and new_hash["sha1"] != old_assets[key]["sha1"]:
            changed.append(key)
            print(f"  {'CHANGED':<8} {key}  {rows_known}행 -> {new_hash['rows']}행")
        else:
            print(f"  {'SAME':<8} {key}  (재수집 결과 내용 동일)")

    if not changed:
        print("  자산 변경 없음")
    return changed


def current_probes():
    """snapshot 에 저장할 프로브 baseline."""
    out = {}
    media_dir = DATA / "media"
    for f in sorted(media_dir.glob("*.jsonl")) if media_dir.exists() else []:
        rec = json.loads(f.read_text(encoding="utf-8").splitlines()[0])
        try:
            out[f"media:{f.stem}"] = _media_probe(rec["media_url"])
        except Exception as e:
            print(f"  프로브 실패 media:{f.stem} — {type(e).__name__}: {e}")
    session = requests.Session()
    for pid, page in BY_ID.items():
        key = f"dyn:{pid}"
        p = DATA / "dyn" / f"{pid}.jsonl"
        if not p.exists():
            continue
        rows = sum(1 for _ in p.open(encoding="utf-8"))
        if not rows:
            continue
        try:
            out[key] = _dyn_tail_probe(session, page, rows)
        except Exception as e:
            print(f"  프로브 실패 {key} — {type(e).__name__}: {e}")
    return out


def snapshot():
    snap = {"created_at": now_iso(), "pages": {}, "assets": asset_hashes(),
            "probes": current_probes()}
    for p in PAGES:
        m = load_meta(p["id"])
        if m:
            txt = (DATA / "text" / f"{p['id']}.txt")
            snap["pages"][p["id"]] = {
                "content_sha1": m["content_sha1"], "raw_sha1": m["raw_sha1"],
                # 변경 '판정' 용 — 조회수 등 본문 내 휘발성 필드를 마스킹한 해시
                "stable_sha1": stable_sha1(txt.read_text(encoding="utf-8")) if txt.exists() else None,
            }
    SNAP.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"baseline 저장: {len(snap['pages'])}페이지 + 자산 {len(snap['assets'])}종 "
          f"+ 프로브 {len(snap['probes'])}종 -> {SNAP}")


# ---------------------------------------------------------------- 판본 흔들림
CONFIRM_TRIES = 3      # '바뀌었다' 고 말하기 전에 새 세션으로 몇 번 더 받아보나


def decide(seen, old):
    """재확인 결과 판정. None = 서버가 흔들림(사람이 봐야 함) / True = 진짜 변경 / False = 아님.

    이 판정을 틀리면 '좋은 데이터를 옛 판본으로 덮어쓴다'. 그래서 따로 떼어 자가검사한다.
    """
    if len(set(seen)) > 1:
        return None
    return seen[0] != old


def confirm(pid, old):
    """변경으로 보이면 새 세션으로 다시 받아 재확인한다.

    왜: 이 사이트는 같은 URL 로 판본 2종을 번갈아 준다(실측).
    dp_protlmts 는 12회 중 3회가 '5천만원'(옛 한도), 나머지가 '1억원'(현행 한도)이었다.
    한 번만 받고 판정하면 재수집이 옛 판본을 덮어써 '틀린 보호한도' 를 저장한다.

    관측한 판본은 전부 data/variants/ 에 남긴다 — 해시만으로는 사람이 판단할 수 없다.
    """
    seen, texts = [], {}
    for _ in range(CONFIRM_TRIES):
        _, _, _, text = render(BY_ID[pid], requests.Session())   # 매번 새 세션
        h = stable_sha1(text)          # 조회수 차이를 판본 차이로 오인하지 않게
        seen.append(h)
        texts.setdefault(h, text)
        time.sleep(1.0)

    if len(texts) > 1:
        outdir = DATA / "variants"
        outdir.mkdir(parents=True, exist_ok=True)
        for h, t in texts.items():
            (outdir / f"{pid}_{h[:8]}.txt").write_text(t, encoding="utf-8")
        print(f"      판본 {len(texts)}종을 data/variants/{pid}_*.txt 에 저장 (diff 로 비교하세요)")

    return decide(seen, old), seen


def _selftest():
    # ① 판본 흔들림 판정 — 틀리면 좋은 데이터를 옛 판본으로 덮어쓴다
    assert decide(["new", "new", "new"], "old") is True,  "일관되게 다르면 진짜 변경"
    assert decide(["old", "old", "old"], "old") is False, "일관되게 같으면 변경 아님"
    assert decide(["new", "old", "new"], "old") is None,  "흔들리면 판정 보류 (재수집 금지)"
    assert decide(["new", "old", "new"], "new") is None,  "baseline 과 같은 판본이 섞여도 보류"

    # ② 자산 해시 — 휘발성 필드가 섞이면 매번 CHANGED 오탐이 난다(실측: 289행→289행인데 CHANGED)
    same_content = {"record_id": "000", "collected_at": "2026-07-13T00:00:00+09:00",
                    "fields": {"회사명": "A은행", "연락처": "02-1"}}
    later = {**same_content, "record_id": "999", "collected_at": "2099-01-01T00:00:00+09:00"}
    assert _content_of(same_content) == _content_of(later), \
        "수집 시각·순번만 달라도 같은 내용이면 같은 해시여야 한다"
    changed = {**same_content, "fields": {"회사명": "A은행", "연락처": "02-2"}}
    assert _content_of(same_content) != _content_of(changed), "내용이 바뀌면 잡아야 한다"

    faq_a = {"faq_id": "001", "question": "Q", "answer": "A", "collected_at": "x"}
    faq_b = {"faq_id": "777", "question": "Q", "answer": "A", "collected_at": "y"}
    assert _content_of(faq_a) == _content_of(faq_b), "FAQ 도 내용만 본다"

    # ③ 안정 해시 — 조회수만 바뀐 건 변경이 아니다 (실측: dp_gudn_data "조회 4856 → 4857")
    a = "| 30 | 가이드라인(2024.2) | 등록일 2024-04-01 | 조회 4856 |"
    b = "| 30 | 가이드라인(2024.2) | 등록일 2024-04-01 | 조회 4857 |"
    assert stable_sha1(a) == stable_sha1(b), "조회수 차이는 변경이 아니어야 한다"
    c = "| 30 | 가이드라인(2025.1) | 등록일 2025-01-05 | 조회 1 |"
    assert stable_sha1(a) != stable_sha1(c), "자료가 실제로 바뀌면 잡아야 한다"
    assert stable_sha1("조회수: 1,234 안내문") == stable_sha1("조회수: 9 안내문")

    # ④ 프로브 해시 == 자산 해시 — 같은 데이터면 같은 해시가 나와야 한다.
    #    구분자가 한 글자만 달라도(" \n " vs "\n") 전 게시판이 CHANGED 오탐이 난다(실측).
    items = [("Q1", "A1"), ("Q2", "A2")]
    probe_style = sha1("\n".join(json.dumps([q, a], ensure_ascii=False) for q, a in items))
    asset_style = sha1("\n".join(_content_of({"question": q, "answer": a, "faq_id": "x"})
                                 for q, a in items))
    assert probe_style == asset_style, "FAQ 프로브와 자산 해시의 조립 형식이 어긋났다"

    # ⑤ 영상 — STT 는 비결정적이다. 자막이 미세하게 달라져도 같은 영상이면 같아야 한다
    vid_a = {"media_url": "u.mp4", "duration_sec": 121.9,
             "segments": [{"text": "착오송금인"}], "transcribed_at": "x"}
    vid_b = {"media_url": "u.mp4", "duration_sec": 121.9,
             "segments": [{"text": "차고송금인"}], "transcribed_at": "y"}   # STT 가 다르게 받아씀
    assert _content_of(vid_a) == _content_of(vid_b), \
        "같은 영상이면 자막이 달라도 같은 해시여야 한다 (STT 는 비결정적)"
    vid_c = {**vid_a, "media_url": "new.mp4"}
    assert _content_of(vid_a) != _content_of(vid_c), "영상이 바뀌면 잡아야 한다"

    print("selftest OK — 흔들리는 서버 응답에 재수집을 걸지 않는다 / 자산 해시가 수집 시각에 안 흔들린다")


# ---------------------------------------------------------------- check
def run(script, *args, cwd=None):
    return subprocess.run([sys.executable, str(SCRIPTS / script), *args],
                          check=True, cwd=cwd)


def check_assets(snap):
    """자산(동적표·FAQ·영상)을 재수집해 비교한다.

    페이지 본문 해시로는 절대 못 잡는다 — 그 데이터는 본문이 아니라 별도 파일에 있다.
    재수집해야만 알 수 있어서 비싸다(동적표 300 POST + FAQ 5게시판). 그래서 --assets 옵션이다.
    재수집 결과는 data/ 에 그대로 쓴다. 바뀌었으면 chunker + index 만 돌리면 된다.
    """
    print("\n== 자산 재수집 (동적표 · FAQ · 영상) ==")
    old = snap.get("assets", {})
    search_ui = [pid for pid in BY_ID
                 if (load_meta(pid) or {}).get("content_type") == "search_ui"]
    if search_ui:
        run("fetch_dyntable.py", *search_ui)
    if (DATA / "faq").exists():
        boards = [p.stem for p in (DATA / "faq").glob("*.jsonl")]
        if boards:
            run("faq_crawler.py", *boards)
    if (DATA / "media").exists() and list((DATA / "media").glob("*.jsonl")):
        run("fetch_media_text.py")

    new = asset_hashes()
    changed = []
    for k in sorted(set(old) | set(new)):
        o, n = old.get(k), new.get(k)
        if o is None:
            changed.append(k); print(f"  {'NEW':<8} {k}  ({n['rows']}행)")
        elif n is None:
            changed.append(k); print(f"  {'GONE':<8} {k}  (수집물이 사라짐)")
        elif o["sha1"] != n["sha1"]:
            changed.append(k)
            print(f"  {'CHANGED':<8} {k}  {o['rows']}행 -> {n['rows']}행")
    if not changed:
        print("  변경 없음")
    return changed


def check_new_pages():
    """사이트 메뉴 대비 미수집 페이지를 찾는다 (신규 페이지 발견)."""
    print("\n== 신규 페이지 발견 (사이트 메뉴 대비) ==")
    r = subprocess.run([sys.executable, str(SCRIPTS / "coverage_check.py"), "--quiet"],
                       capture_output=True, text=True)
    lines = [l for l in r.stdout.split("\n") if "누락" in l or "미수집" in l]
    print("\n".join(lines) if lines else "  미수집 0")
    return r.returncode == 1        # coverage_check 는 누락이 있으면 1


def check(ids, assets=False, new=False):
    if not SNAP.exists():
        sys.exit("snapshot 먼저 실행")
    snap = json.loads(SNAP.read_text(encoding="utf-8"))
    pages = snap["pages"]
    session = requests.Session()
    changed, flaky, added, gone, broken = [], [], [], [], []

    print("== 페이지 변경 ==")
    for pid in ids or [p["id"] for p in PAGES]:
        if pid not in pages:            # 인벤토리에 새로 추가된 페이지 — baseline 이 없다
            added.append(pid)
            changed.append(pid)
            print(f"  {'NEW':<8} {pid:<15} baseline 없음 — 신규 수집 대상")
            continue
        try:
            _, _, _, text = render(BY_ID[pid], session)
        except PageGone as e:
            # 사이트에서 사라졌다. **자동으로 지우지 않는다** — 사이트 장애일 수도 있다.
            gone.append(pid)
            print(f"  {'GONE':<8} {pid:<15} {e}")
            continue
        except PageBroken as e:
            broken.append(pid)
            print(f"  {'BROKEN':<8} {pid:<15} 레이아웃 변경? — {str(e)[:60]}")
            continue
        except Exception as e:          # 네트워크 실패 등 — 한 페이지 때문에 전체가 죽으면 안 된다
            broken.append(pid)
            print(f"  {'ERROR':<8} {pid:<15} {type(e).__name__}: {str(e)[:50]}")
            continue

        base = pages[pid]
        # 안정 해시로 판정한다 (조회수만 바뀐 건 변경이 아니다).
        # 옛 snapshot 에 stable_sha1 이 없으면 content_sha1 로 폴백.
        old_h = base.get("stable_sha1") or base["content_sha1"]
        new_h = stable_sha1(text) if base.get("stable_sha1") else sha1(text)
        if new_h == old_h:
            print(f"  {'SAME':<8} {pid:<15} {old_h[:10]}")
            time.sleep(1.0)
            continue

        real, seen = confirm(pid, old_h)      # 바뀐 것처럼 보인다 → 재확인
        if real is None:
            flaky.append(pid)
            print(f"  {'FLAKY':<8} {pid:<15} 서버가 판본 여러 개를 서빙: "
                  f"{sorted({h[:10] for h in seen})} — 재수집 보류, 원본 확인 필요")
        elif real:
            changed.append(pid)
            print(f"  {'CHANGED':<8} {pid:<15} {old_h[:10]} -> {seen[0][:10]}")
        else:
            print(f"  {'SAME':<8} {pid:<15} {old_h[:10]} (첫 응답만 달랐음 — 서버 캐시)")

    # 자산: 기본은 싼 프로브(수십 초), --assets 는 전체 재수집(수 분, 사각지대 보완용)
    changed_assets = check_assets(snap) if assets else probe_assets(snap)
    has_new = check_new_pages() if new else False

    print(f"\n{'='*66}")
    print(f"변경 {len(changed)}건: {changed or '없음'}" + (f" (신규 {len(added)}건 포함)" if added else ""))
    if changed_assets:
        print(f"자산 변경 {len(changed_assets)}건: {changed_assets}")
    if flaky:
        print(f"판본 불안정 {len(flaky)}건: {flaky} — 자동 재수집에서 제외했습니다")
    if gone:
        print(f"★ 사라진 페이지 {len(gone)}건: {gone}")
        print("  자동으로 지우지 않습니다. 사이트 장애일 수도 있습니다.")
        print("  관리자 UI 에서 확인 후 삭제하거나, 며칠 뒤 다시 check 하세요.")
    if broken:
        print(f"★ 확인 필요 {len(broken)}건: {broken} — 레이아웃 변경 가능. probe_structure.py 로 확인하세요")
    if has_new:
        print("★ 사이트에 미수집 페이지가 있습니다 — coverage_check.py 로 목록을 보세요")

    (DATA / "changed.json").write_text(json.dumps({
        "pages": changed, "assets": changed_assets,
        "flaky": flaky, "gone": gone, "broken": broken,
    }, ensure_ascii=False), encoding="utf-8")
    return changed


# ---------------------------------------------------------------- apply
def apply(ids):
    """변경분만 재수집 → 재적재 → 벡터 인덱스 재구축 → baseline 이동.

    빠지면 안 되는 것 (전부 실제로 빠뜨렸다가 고쳤다):
      1) fetch_attachments — crawler --force 가 meta 의 첨부 기록을 지운다
      2) fetch_dyntable    — 동적표는 페이지 본문이 아니라 별도 파일이다
      3) fetch_media_text  — 영상이 바뀌면 자막을 다시 받아야 한다
      4) faq_crawler       — FAQ 게시판은 페이지가 아니다
      5) rag.index         — 재청킹만 하면 챗봇은 '옛 벡터' 를 계속 검색한다
      6) snapshot          — baseline 을 안 옮기면 다음 check 가 영원히 CHANGED 를 뱉는다
    """
    st = json.loads((DATA / "changed.json").read_text(encoding="utf-8")) \
        if (DATA / "changed.json").exists() else {}
    if isinstance(st, list):                    # 옛 포맷 호환
        st = {"pages": st, "assets": []}
    changed = ids or st.get("pages", [])
    changed_assets = st.get("assets", [])

    if not changed and not changed_assets:
        print("변경 없음 — 재적재 생략")
        return

    if changed:
        run("crawler.py", "--force", *changed)
        run("fetch_attachments.py", *changed)
        run("extract_att_text.py", *changed)

        # 변경 페이지 중 동적 조회 화면이 있으면 결과표를 다시 받는다
        dyn_ids = [pid for pid in changed
                   if (load_meta(pid) or {}).get("content_type") == "search_ui"]
        if dyn_ids:
            run("fetch_dyntable.py", *dyn_ids)

        # 변경 페이지에 영상이 있으면 자막을 다시 받는다
        media_ids = [pid for pid in changed
                     if "[영상:" in (DATA / "text" / f"{pid}.txt").read_text(encoding="utf-8")]
        if media_ids:
            run("fetch_media_text.py", *media_ids)

    # 자산만 바뀐 경우 (check --assets 가 이미 재수집해 뒀다) → 청킹만 하면 된다
    if changed_assets:
        print(f"\n자산 변경 {len(changed_assets)}건은 check --assets 가 이미 재수집했습니다.")

    run("chunker.py")

    # ★ 벡터 인덱스까지 고쳐야 '반영 완료' 다.
    #   재청킹만 하고 끝내면 챗봇은 '옛 벡터' 를 계속 검색한다 — 갱신이 사용자에게 도달하지 않는다.
    if (DATA / "index" / "main").exists():
        print("\n벡터 인덱스 재구축 …")
        subprocess.run([sys.executable, "-m", "rag.index"], cwd=str(ROOT), check=True)
    else:
        print("\n(벡터 인덱스 없음 — python3 -m rag.index 로 만드세요)")

    snapshot()
    (DATA / "changed.json").write_text(json.dumps({"pages": [], "assets": []}), encoding="utf-8")
    print(f"\n재적재 완료: 페이지 {changed or '없음'} · 자산 {changed_assets or '없음'}")
    print("→ verify.py 로 정합성을 확인하세요. 원문이 바뀌었으면 평가셋 evidence 도 깨질 수 있습니다.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="갱신 파이프라인")
    ap.add_argument("cmd", choices=["snapshot", "check", "apply", "selftest"])
    ap.add_argument("--ids", nargs="*", default=[])
    ap.add_argument("--assets", action="store_true", help="자산 전체 재수집 비교 (느림 · 기본 check 의 프로브가 못 보는 동적표 중간 행 변경까지 잡음)")
    ap.add_argument("--new", action="store_true", help="사이트 메뉴 대비 신규 페이지 발견")
    a = ap.parse_args()
    {
        "snapshot": lambda: snapshot(),
        "check": lambda: check(a.ids, assets=a.assets, new=a.new),
        "apply": lambda: apply(a.ids),
        "selftest": _selftest,
    }[a.cmd]()
