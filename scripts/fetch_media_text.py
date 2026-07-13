"""영상 자막 확보 (STT).

왜 필요한가: 이 사이트의 영상은 <track>(자막 트랙)도, 별도 스크립트 페이지도 없다.
HTML 안의 "영상내용입니다" 는 개발용 더미 문구다(실측). 즉 크롤링만으로는
영상 안에서 말하는 내용을 한 글자도 가져올 수 없다.
크롤러는 [영상: URL] 로 '존재와 주소'까지만 남기므로,
"착오송금 영상에서 3주라고 하던데" 같은 질문에 챗봇이 답할 근거가 없다.

대안: 오디오를 뽑아 STT 로 받아쓴다.
    ffmpeg (오디오만 추출, 16kHz mono) → faster-whisper large-v3

원문 보존 원칙과의 관계 — STT 결과는 '원문'이 아니라 '기계가 받아쓴 것'이다.
따라서 별도 source_type("video_transcript")으로 격리하고,
    - 청크마다 자동 생성 고지 + 영상 URL 을 함께 싣고
    - 평가셋 evidence 로는 절대 쓰지 않으며 (fidelity_check 대조 대상에서 제외)
사람이 확인해야 할 근거는 영상 URL 그 자체로 남긴다.

도메인 용어 보정 — large-v3 도 '착오송금'을 '차고송금'으로 계속 흘린다(실측 7회).
initial_prompt 로 어휘를 바이어스하고, 그래도 남는 것은 아래 고정 표로 치환한다.
표는 손으로 만든 1:1 치환이며 문장을 새로 쓰지 않는다(창작 아님).

출력: data/media/<page_id>.jsonl
"""
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from crawler import DATA, now_iso

MODEL = "large-v3"

# STT 가 자주 흘리는 도메인 용어 (음이 비슷해 base/large 모두 틀림). 1:1 고정 치환.
FIXES = {
    "차고송금": "착오송금",
    "착오 송금": "착오송금",
    "예근보험": "예금보험",
    "예금보험 공사": "예금보험공사",
}
# 인식 어휘 바이어스 (whisper 의 initial_prompt)
PROMPT = ("예금보험공사의 착오송금 반환지원 제도 안내입니다. "
          "착오송금인, 수취인, 반환지원, 지급명령, 강제집행, 이체확인증, 예금보험.")

VIDEO_RE = re.compile(r"\[영상: (https?://[^\]]+)\]")


def find_videos(ids=None):
    """data/text/*.txt 의 [영상: URL] 마커에서 영상 목록을 뽑는다.

    ids 를 주면 그 페이지만 (갱신 시 바뀐 페이지의 영상만 다시 받는다).
    """
    out = []
    for p in sorted((DATA / "text").glob("*.txt")):
        if ids and p.stem not in ids:
            continue
        for url in VIDEO_RE.findall(p.read_text(encoding="utf-8")):
            out.append((p.stem, url))
    return out


def to_wav(url, wav):
    """영상에서 오디오만 16kHz mono 로 뽑는다(영상 전체를 받지 않아 빠르다)."""
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", url,
         "-vn", "-ac", "1", "-ar", "16000", wav],
        check=True,
    )


def fix(text):
    for bad, good in FIXES.items():
        text = text.replace(bad, good)
    return re.sub(r"\s+", " ", text).strip()


def main():
    vids = find_videos(set(sys.argv[1:]) or None)
    if not vids:
        print("영상 없음"); return

    from faster_whisper import WhisperModel
    model = WhisperModel(MODEL, device="cpu", compute_type="int8")

    outdir = DATA / "media"
    outdir.mkdir(parents=True, exist_ok=True)

    for page_id, url in vids:
        meta = json.loads((DATA / "meta" / f"{page_id}.json").read_text(encoding="utf-8"))
        with tempfile.NamedTemporaryFile(suffix=".wav") as t:
            print(f"[{page_id}] 오디오 추출: {url}")
            to_wav(url, t.name)
            print(f"[{page_id}] STT ({MODEL}) …")
            segs, info = model.transcribe(t.name, language="ko", initial_prompt=PROMPT)
            segments = [{"start": round(s.start, 1), "end": round(s.end, 1), "text": fix(s.text)}
                        for s in segs]

        rec = {
            "page_id": page_id,
            "business_function": meta["business_function"],
            "sub_category": meta["sub_category"],
            "title": meta["title"],
            "source_url": meta["source_url"],
            "media_url": url,
            "duration_sec": round(info.duration, 1),
            "stt_model": f"faster-whisper {MODEL}",
            "is_verbatim": False,          # 원문 아님 — evidence 로 쓰지 말 것
            "transcribed_at": now_iso(),
            "segments": segments,
        }
        (outdir / f"{page_id}.jsonl").write_text(
            json.dumps(rec, ensure_ascii=False) + "\n", encoding="utf-8")
        chars = sum(len(s["text"]) for s in segments)
        print(f"[{page_id}] {len(segments)}구간 {chars}자 -> data/media/{page_id}.jsonl")

    print("\n청크 반영: python3 chunker.py")


if __name__ == "__main__":
    sys.exit(main())
