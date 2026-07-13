"""LLM provider 추상화 + 무-LLM 추출식 폴백.

왜 폴백이 1급 시민인가:
  이 저장소에는 LLM API 키가 없다. 그래도 파이프라인은 끝까지 돌아야 하고,
  평가도 나와야 한다. "키가 있어야 실행되는 시스템" 은 검증할 수 없다.

  extractive 모드는 검색된 청크에서 '질의어와 겹치는 문장' 만 뽑아 답을 만든다.
  LLM 이 없으니 **구조적으로 환각이 불가능하다** — 원문 문장만 인용하기 때문이다.
  대신 말이 매끄럽지 않다. 그게 정확히 이 모드의 성격이다: 사실성 상한, 유창성 하한.

키를 넣으면 그대로 생성형으로 바뀐다 (repo 루트 .env 또는 export):
  KDIC_LLM=openai     OPENAI_API_KEY=...
  KDIC_LLM=anthropic  ANTHROPIC_API_KEY=...
  KDIC_LLM=hcx        CLOVASTUDIO_API_KEY=...  (하이퍼클로바X, 기본 HCX-005)
  KDIC_LLM=ollama     (localhost:11434, KDIC_LLM_MODEL 로 모델 지정)
  KDIC_LLM=extractive (기본값, 키 불필요)
"""
import json
import os
import re
import urllib.request

from dotenv import load_dotenv

# repo 루트의 .env 를 읽는다. 이미 export 된 값이 우선한다(override=False 기본).
load_dotenv(os.path.join(os.path.dirname(__file__), "..", ".env"))

PROVIDER = os.environ.get("KDIC_LLM", "extractive")
MODEL = os.environ.get("KDIC_LLM_MODEL", "")


def available():
    """실제로 호출 가능한 provider 인가."""
    if PROVIDER == "openai":
        return bool(os.environ.get("OPENAI_API_KEY"))
    if PROVIDER == "anthropic":
        return bool(os.environ.get("ANTHROPIC_API_KEY"))
    if PROVIDER == "hcx":
        return bool(os.environ.get("CLOVASTUDIO_API_KEY"))
    if PROVIDER == "ollama":
        try:
            urllib.request.urlopen("http://localhost:11434/api/tags", timeout=2)
            return True
        except Exception:
            return False
    return PROVIDER == "extractive"


# ------------------------------------------------------------------ 생성형
def _openai(system, user, max_tokens):
    req = urllib.request.Request(
        "https://api.openai.com/v1/chat/completions",
        data=json.dumps({
            "model": MODEL or "gpt-4o-mini",
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
            "max_tokens": max_tokens, "temperature": 0,
        }).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)["choices"][0]["message"]["content"]


def _anthropic(system, user, max_tokens):
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=json.dumps({
            "model": MODEL or "claude-sonnet-5",
            "system": system,
            "messages": [{"role": "user", "content": user}],
            "max_tokens": max_tokens, "temperature": 0,
        }).encode(),
        headers={"Content-Type": "application/json",
                 "x-api-key": os.environ["ANTHROPIC_API_KEY"],
                 "anthropic-version": "2023-06-01"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)["content"][0]["text"]


def _hcx(system, user, max_tokens):
    """네이버 클로바스튜디오 (하이퍼클로바X). v3 chat-completions, 비스트리밍."""
    model = MODEL or "HCX-005"
    req = urllib.request.Request(
        f"https://clovastudio.stream.ntruss.com/v3/chat-completions/{model}",
        data=json.dumps({
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
            "maxTokens": max_tokens, "temperature": 0,
        }).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {os.environ['CLOVASTUDIO_API_KEY']}"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)["result"]["message"]["content"]


def _ollama(system, user, max_tokens):
    req = urllib.request.Request(
        "http://localhost:11434/api/chat",
        data=json.dumps({
            "model": MODEL or "qwen2.5:7b",
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
            "stream": False, "options": {"temperature": 0, "num_predict": max_tokens},
        }).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as r:
        return json.load(r)["message"]["content"]


def complete(system, user, max_tokens=800):
    """생성형 호출. extractive 모드에서는 부르면 안 된다(answer.py 가 분기한다)."""
    if PROVIDER == "openai":
        return _openai(system, user, max_tokens)
    if PROVIDER == "anthropic":
        return _anthropic(system, user, max_tokens)
    if PROVIDER == "hcx":
        return _hcx(system, user, max_tokens)
    if PROVIDER == "ollama":
        return _ollama(system, user, max_tokens)
    raise RuntimeError(f"complete() 는 생성형 provider 에서만 쓴다 (현재: {PROVIDER})")


# ------------------------------------------------------------------ 추출식
_STOP = {"은", "는", "이", "가", "을", "를", "의", "에", "도", "와", "과", "요", "나요", "인가요", "어떻게", "무엇"}


def _terms(q):
    out = set()
    for w in re.findall(r"[가-힣]{2,}|[A-Za-z0-9]{2,}", q):
        if w in _STOP:
            continue
        out.add(w)
        for i in range(len(w) - 1):     # 한글은 어미 변화가 심해 bigram 도 같이 본다
            out.add(w[i:i + 2])
    return out


def extract(question, chunks, max_sents=6):
    """검색된 청크에서 질의어와 겹치는 문장만 골라 답을 조립한다.

    원문 문장만 쓰므로 환각이 구조적으로 불가능하다.
    반환: [(문장, 출처 청크)] — 답변기가 출처를 붙일 수 있게 청크를 같이 준다.
    """
    terms = _terms(question)
    if not terms:
        return []
    scored = []
    for c in chunks:
        for raw in re.split(r"(?<=[.!?])\s+|\n", c["text"]):
            s = raw.strip().lstrip("#").strip()
            if len(s) < 12:
                continue
            # 마크다운 표 행은 문장이 아니다. 서식(HWP) 표는 셀 값이 반복돼
            # "계좌번호 | 계좌번호 | 계좌번호" 같은 조각이 답변에 실린다(실측).
            if s.startswith("|") or s.count("|") >= 2:
                continue
            hit = sum(1 for t in terms if t in s)
            if hit:
                # 짧은 문장이 어휘 밀도로 이기지 않게 길이를 살짝 보정
                scored.append((hit / (1 + len(s) / 220), s, c))
    scored.sort(key=lambda x: -x[0])
    out, seen = [], set()
    for _, s, c in scored:
        key = s[:40]
        if key in seen:
            continue
        seen.add(key)
        out.append((s, c))
        if len(out) >= max_sents:
            break
    return out
