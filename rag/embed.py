"""임베딩 — 한국어 문장 임베딩 모델 래퍼.

모델을 갈아끼울 수 있게 해 둔다(실전프로젝트1 계획서의 E3 실험: BGE-M3 vs multilingual-E5).
기본값은 multilingual-e5-small — CPU 에서 3,662청크를 몇 분 안에 처리한다.
BGE-M3 는 품질이 높지만 2.2GB 라, 여력이 있을 때 KDIC_EMBED_MODEL 로 바꾼다.

E5 계열은 프리픽스가 필수다("query: " / "passage: ").
안 붙이면 성능이 눈에 띄게 떨어진다 — 모델 카드에 명시된 사용법이다.
"""
import os

import numpy as np

DEFAULT = os.environ.get("KDIC_EMBED_MODEL", "intfloat/multilingual-e5-small")

_MODEL = None
_NAME = None


def _load(name):
    global _MODEL, _NAME
    if _MODEL is None or _NAME != name:
        from sentence_transformers import SentenceTransformer
        _MODEL = SentenceTransformer(name, device="cpu")
        _NAME = name
    return _MODEL


def _prefix(name, kind):
    """e5 계열만 프리픽스를 쓴다. bge-m3 는 안 쓴다."""
    if "e5" in name.lower():
        return "query: " if kind == "query" else "passage: "
    return ""


def encode(texts, kind="passage", name=None, batch_size=32, show=False):
    """L2 정규화된 float32 벡터를 돌려준다 (내적 = 코사인)."""
    name = name or DEFAULT
    m = _load(name)
    p = _prefix(name, kind)
    vecs = m.encode([p + t for t in texts], batch_size=batch_size,
                    normalize_embeddings=True, show_progress_bar=show)
    return np.asarray(vecs, dtype=np.float32)


def encode_query(text, name=None):
    return encode([text], kind="query", name=name)[0]


def dim(name=None):
    return _load(name or DEFAULT).get_sentence_embedding_dimension()
