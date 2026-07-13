"""질의 라우팅 — ① 어느 업무인가 ② 누구 입장에서 묻는가.

■ 왜 ①이 필요한가 (실전프로젝트1 실측)
  business_function 필터를 끄면 top-1 의 25.4% 가 타 업무 청크다.
  6개 업무가 "기한/신청 방법/구비서류" 같은 표현을 공유하기 때문이다.
  필터를 켜려면 먼저 질의를 업무로 분류해야 한다. 이 분류기가 틀리면 필터가 독이 된다.

■ 왜 ②가 필요한가 (실전프로젝트1 실측 — rag_probe.py 의 [RB])
  "모르는 돈이 제 계좌로 잘못 들어왔어요"(수취인) 질의가 **착오송금인용 신청서·구비서류**를 물어온다.
  챗봇이 수취인에게 "반환지원 신청하세요" 라고 답하게 된다 — 정반대 안내다.
  (수취인은 신청 대상이 아니라 반환 '의무자' 다. 안 돌려주면 지급명령·강제집행.)

  두 문장의 단어가 거의 같아서 **검색으로는 못 가른다.** 임베딩을 바꿔도, 리랭커를 붙여도
  의미 벡터가 가깝다. 질의 단계에서 역할을 특정하거나 되물어야만 풀린다.

■ 무-LLM 에서도 동작해야 한다
  분류를 LLM 에 맡기면 키가 없을 때 시스템이 죽는다. 그래서 기본은 결정론적 규칙이고,
  LLM 이 있으면 애매한 경우에만 물어본다(rule 이 confident 하면 LLM 호출을 아낀다).
"""
import re

from . import llm

BUSINESSES = ["예금자보호제도", "예금보험금 안내", "고객 미수령금 신청",
              "착오송금 반환 신청", "채무조정 안내", "은닉재산 신고"]

# 업무 분류 신호어. 한 업무에만 나오는 말일수록 강하다.
BF_SIGNALS = {
    "착오송금 반환 신청": [
        (3, r"착오\s*송금|잘못\s*(보|송금|이체)|엉뚱한\s*계좌|반환지원|잘못\s*(받|들어)"),
        (2, r"수취인|송금인|이체수수료\s*환급"),
    ],
    "은닉재산 신고": [
        (3, r"은닉재산|포상금|부실관련자|부실책임|불법행위\s*신고|피조사"),
        (2, r"제보|신고센터|책임추궁|이의제기|소명"),
    ],
    "채무조정 안내": [
        (3, r"채무조정|감면|개인회생|개인파산|신용회복|워크아웃|재기지원"),
        (2, r"주채무자|보증채무자|연체|상환유예|krnc|케이알앤씨"),
    ],
    "고객 미수령금 신청": [
        (3, r"미수령금|찾아가지\s*않은|상속인\s*금융거래|명의변경"),
        (2, r"파산배당금|개산지급금|정산금|통합\s*(조회|신청)"),
    ],
    "예금보험금 안내": [
        (3, r"예금보험금|가지급금|지급대행점|보험금\s*(신청|지급|청구)"),
        (2, r"지급개시|소멸시효|구비서류|지급공고|지급대상\s*금융회사"),
    ],
    "예금자보호제도": [
        (3, r"보호한도|예금자보호|보호대상|부보금융회사|예금보호|비보호"),
        (2, r"1억원|5천만원|상계|퇴직연금|연금저축|cma|표시.?설명.?확인|예금보호\s*로고"),
    ],
}

# 역할 축 — 같은 업무 안에서 '묻는 사람' 이 답을 뒤집는 지점.
# 실전프로젝트1 에서 전 업무 41개를 찾았고, 그중 답이 정반대인 것만 여기 싣는다.
ROLE_AXES = {
    "착오송금 반환 신청": {
        "axis": "착오송금인 / 수취인",
        "question": "어느 쪽이신가요?\n① **잘못 보낸 분**(착오송금인) — 반환지원을 신청하실 수 있습니다\n"
                    "② **잘못 받은 분**(수취인) — 반환 의무가 있습니다",
        "roles": {
            "착오송금인": {
                "hint": r"잘못\s*(보냈|송금|이체)|실수로\s*(보|송금|이체)|엉뚱한\s*계좌.{0,6}(보|송금)|"
                        r"제가\s*(보냈|송금)|돌려받|반환지원.{0,4}신청|되찾",
                "prefer_pages": ["wt_proc", "wt_aply", "wt_trgt", "wt_itrd", "wt_gvbk_proc",
                                 "wt_docs_msdrpr", "wt_msdrpr_attn", "wt_vst", "wt_stut", "wt_qlfc"],
                "note": "반환지원 **신청 대상**입니다. 5만원~5천만원, 착오송금일로부터 1년 이내.",
            },
            "수취인": {
                "hint": r"잘못\s*(받|들어)|모르는\s*돈|엉뚱한\s*돈.{0,6}(들어|받)|"
                        r"제\s*계좌.{0,8}(들어|입금)|돌려달라(고|는)|반환\s*요청.{0,4}받",
                "prefer_pages": ["wt_addrse_attn", "wt_docs_addrse", "wt_law"],
                "note": "**반환 의무**가 있습니다. 신청 대상이 아닙니다. "
                        "정당한 이유 없이 반환하지 않으면 지급명령·강제집행 대상이 되고, "
                        "부당이득 반환의무를 집니다.",
            },
        },
    },
    "은닉재산 신고": {
        "axis": "신고인 / 피조사자",
        "question": "어느 쪽이신가요?\n① **신고하시는 분** — 포상금 지급 기준을 안내드립니다\n"
                    "② **조사를 받으시는 분** — 소명·이의제기 절차를 안내드립니다",
        "roles": {
            "신고인": {
                "hint": r"신고하(면|려|고)|제보|포상금|얼마나\s*받|신고\s*방법|어디서\s*신고",
                "prefer_pages": ["hd_dclr", "hd_faq", "hd_inq", "hd_illegal", "hd_illegal_faq"],
                "note": "포상금은 회수기여금액 구간별로 5~20%(최고 30억원)입니다.",
            },
            "피조사자": {
                "hint": r"조사\s*(대상|받|를\s*받)|피조사|이의제기|소명|변호사\s*입회|동석|조사\s*연기",
                "prefer_pages": ["hd_prot", "hd_objc", "hd_objc_use", "hd_dscsn",
                                 "hd_unrl", "hd_task"],
                "note": "소명(확정 전)과 이의제기(확정 후)는 절차가 다릅니다.",
            },
        },
    },
    "채무조정 안내": {
        "axis": "주채무자 / 보증채무자",
        "question": "어느 쪽이신가요?\n① **주채무자**(본인이 빌린 빚) — 감면율 70~90%\n"
                    "② **보증채무자**(보증을 선 빚) — 감면율 40~60%",
        "roles": {
            "주채무자": {"hint": r"주채무|제가\s*(빌|대출)|본인\s*채무",
                       "prefer_pages": ["dr_syst", "dr_krnc", "dr_cred"],
                       "note": "감면율 70~90%입니다."},
            "보증채무자": {"hint": r"보증(을|인|채무)|연대보증|보증\s*섰",
                        "prefer_pages": ["dr_syst", "dr_krnc"],
                        "note": "감면율 40~60%로 주채무자보다 낮습니다."},
        },
    },
    "예금보험금 안내": {
        "axis": "본인 / 대리인 / 상속인",
        "question": "어느 쪽이신가요?\n① **본인**이 직접 신청\n② **대리인**이 대신 신청\n③ **상속인**이 신청(예금자 사망)",
        "roles": {
            "본인": {"hint": r"제가\s*직접|본인이|내가\s*(받|신청)",
                    "prefer_pages": ["ms_docs", "ms_proc"], "note": ""},
            "대리인": {"hint": r"대리인|대신\s*(가|신청|받)|위임",
                     "prefer_pages": ["ms_docs"], "note": "위임장과 인감증명서가 추가로 필요합니다."},
            "상속인": {"hint": r"상속|돌아가|사망|유족",
                     "prefer_pages": ["ms_docs", "uc_heir"],
                     "note": "상속인은 구비서류가 다릅니다. 3백만원 이하 소액은 상속인 1인 간편 신청이 가능합니다."},
        },
    },
}


def classify_business(q):
    """규칙(신호어) 기반 1차 분류. (업무, 신호점수, 확신) 반환.

    ★ 이것만으로는 부족하다. 실측: 평가셋 378건 중 규칙이 신호를 잡은 건 195건뿐이고
      분류 정확도는 41.5% 였다. "위임장 양식 어디서 받나요?" 처럼 신호어가 없는 질문이 절반이다.
      그래서 route() 는 이 결과를 '거절 게이트' 로만 쓰고, 분류는 검색 기반(80.4%)으로 한다.
    """
    scores = {}
    for bf, sigs in BF_SIGNALS.items():
        s = sum(w for w, pat in sigs if re.search(pat, q, re.I))
        if s:
            scores[bf] = s
    if not scores:
        return None, 0, "none"
    ranked = sorted(scores.items(), key=lambda x: -x[1])
    top, s1 = ranked[0]
    s2 = ranked[1][1] if len(ranked) > 1 else 0
    if s1 >= 3 and s1 > s2:
        return top, s1, "high"
    if s1 > s2:
        return top, s1, "low"
    return top, s1, "tie"          # 동점 — 규칙만으로는 못 정한다


# 범위 밖 거절 임계. '신호어 없음 AND BM25 top-1 < 이 값' 이면 거절한다.
#
# 왜 단일 통계로 못 하나 (실측 — 전부 겹쳤다):
#   임베딩 코사인   범위밖 최대 0.900 > 범위안 최소 0.821
#   어휘 커버리지   범위밖 최대 0.75  > 범위안 최소 0.00
#   근거 중첩       범위밖 최대 0.50  > 범위안 최소 0.00
#   → 실전프로젝트1의 "점수 임계값으로는 범위 밖을 못 거른다" 가 임베딩에서도 그대로 재현됐다.
#
# 그래서 '도메인 신호어' 와 '검색 점수' 를 결합한다(실측 T=24):
#   범위 안 367/378 통과(97.1%)  ·  범위 밖 9/10 거절
#   새는 1건은 "예금보험공사 채용 공고" — 도메인 어휘를 쓰는데 범위 밖이다.
#   통계로는 못 가른다 → 답변 단계에서 '근거 문장 없음' 으로 막는다.
OOS_BM25_MIN = 24.0


def classify_by_retrieval(q, retr, top_k=8):
    """검색 기반 업무 분류 — 실측 정확도 80.4% (규칙 41.5%).

    질의를 필터 없이 검색해 상위 청크의 business_function 을 순위 가중 투표한다.
    코퍼스가 스스로 답을 갖고 있으니, 사람이 키워드를 손으로 적는 것보다 정확하다.
    """
    hits = retr.search(q, top_k=top_k, mode="hybrid")
    if not hits:
        return None, 0.0
    vote = {}
    for i, (_, c) in enumerate(hits):
        vote[c["business_function"]] = vote.get(c["business_function"], 0) + 1.0 / (1 + i)
    bf, v = max(vote.items(), key=lambda x: x[1])
    total = sum(vote.values())
    return bf, v / total          # 득표율 = 확신도


def detect_role(q, bf):
    """질의 → 역할. (역할, 축정보) 반환. 역할이 안 잡히면 (None, 축정보) → 되물어야 한다."""
    axis = ROLE_AXES.get(bf)
    if not axis:
        return None, None
    hits = [(r, cfg) for r, cfg in axis["roles"].items() if re.search(cfg["hint"], q, re.I)]
    if len(hits) == 1:
        return hits[0][0], axis
    return None, axis              # 0개(모름) 또는 2개 이상(모순) → 되묻는다


LLM_SYSTEM = (
    "너는 예금보험공사 안내 챗봇의 질의 분류기다. 사용자의 질문이 아래 6개 업무 중 "
    "어디에 속하는지 하나만 고르고, 업무명만 정확히 출력하라. 다른 말은 하지 마라.\n"
    + "\n".join(f"- {b}" for b in BUSINESSES)
    + "\n어디에도 속하지 않으면 '없음' 이라고만 출력하라."
)


def route(q, retr=None, use_llm=True):
    """최종 라우팅 — ① 범위 밖인가 ② 어느 업무인가 ③ 누구 입장인가.

    순서가 중요하다:
      1) 거절 게이트  — 규칙 신호어 + BM25 점수 결합 (단일 통계로는 못 가른다, 위 주석 참고)
      2) 업무 분류    — 검색 기반(80.4%). 규칙(41.5%)은 여기 안 쓴다.
                        LLM 이 있으면 검색 결과와 어긋날 때만 물어본다(비용 절약).
      3) 역할 판정    — 축이 있는데 역할이 안 잡히면 되묻는다.

    반환: {business_function, confidence, role, role_axis, need_role_question, out_of_scope}
    """
    rule_bf, sig, rule_conf = classify_business(q)

    # ① 거절 게이트
    if retr is not None and sig == 0:
        top = retr.bm25.score(q, range(len(retr.store.chunks)))[0][0]
        if top < OOS_BM25_MIN:
            return {"business_function": None, "confidence": "out_of_scope",
                    "role": None, "role_axis": None, "need_role_question": False,
                    "out_of_scope": True, "bm25_top": round(top, 1)}

    # ② 업무 분류 — 검색 기반이 정본
    bf, conf_val, conf = rule_bf, 0.0, rule_conf
    if retr is not None:
        rbf, rconf = classify_by_retrieval(q, retr)
        if rbf:
            # 규칙이 강하게 확신(high)하고 검색과 어긋나면 규칙을 믿는다.
            # 규칙의 high 신호는 도메인 고유어(착오송금·은닉재산 등)라 오탐이 거의 없다.
            if rule_conf == "high" and rule_bf and rule_bf != rbf:
                bf, conf, conf_val = rule_bf, "rule-high", 1.0
            else:
                bf, conf, conf_val = rbf, "retrieval", rconf
    if not bf:
        return {"business_function": None, "confidence": "unknown", "role": None,
                "role_axis": None, "need_role_question": False, "out_of_scope": True}

    if use_llm and llm.PROVIDER != "extractive" and llm.available() and conf_val < 0.5:
        try:                        # 검색 투표가 갈릴 때만 LLM 에 물어본다
            got = llm.complete(LLM_SYSTEM, q, max_tokens=20).strip()
            if got in BUSINESSES:
                bf, conf = got, "llm"
        except Exception:
            pass                    # LLM 이 죽어도 검색 결과로 계속 간다

    # ③ 역할
    role, axis = detect_role(q, bf)
    return {
        "business_function": bf,
        "confidence": conf,
        "vote": round(conf_val, 2),
        "role": role,
        "role_axis": axis,
        "need_role_question": bool(axis and not role),
        "out_of_scope": False,
    }
