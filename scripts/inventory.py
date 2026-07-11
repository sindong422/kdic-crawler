# summary: 페이지 전체 요약(기획서의 LLM 추론용 요약 메타데이터).
# 수집 원문을 근거로 작성해 사람이 검수한 큐레이션 필드 — 결정론 변환 원칙은 본문 변환에만
# 적용되고 요약 생성에는 적용되지 않는다. 원문이 크게 바뀌면(갱신 감지 CHANGED) 함께 재검토한다.
PAGES = [
    # === 2. 예금보험금 안내 (담당: 신동엽) — 필수 3 / 분석필요 1 ===
    {
        "id": "ms_docs",
        "business": "예금보험금 안내",
        "sub_category": "예금보험금 안내 > 신청시 구비서류",
        "title": "신청시 구비서류",
        "url": "https://www.kdic.or.kr/sp/dpstrprot/DpsmIbamtAplyPossDcmnt/selectScrn.do",
        "required": True,
        "note": "예솜24 2.1 신청서류 항목과 개념 일치 / 본인·대리인·미성년자 등 신청인 유형별 구비서류 안내",
        "summary": "예금보험금 신청 시 신청인 유형별(본인·대리인·군복무·미성년자·사망 상속·국외거주) 구비서류를 안내하고, 지급청구 및 동의서·위임장·친권자합의서 등 서식 5종을 HWP·PDF로 제공한다. 3백만 원 이하 소액 상속은 상속인 1인 간편 지급 신청이 가능하다."
    },
    {
        "id": "ms_proc",
        "business": "예금보험금 안내",
        "sub_category": "예금보험금 신청 절차 > 예금보험금 신청절차",
        "title": "예금보험금 신청절차",
        "url": "https://www.kdic.or.kr/sp/dpstrprot/DpsmIbamtAplyProc/selectScrn.do",
        "required": True,
        "note": "예솜24 2.2 신청 절차 항목과 개념 일치 / 지급공고~지급까지 절차 설명",
        "summary": "보험사고(1종: 지급정지, 2종: 인·허가 취소·청산·파산선고) 발생부터 예금보험금 지급공고(일간지·홈페이지 게재, 우편물·휴대폰 문자 안내), 신청, 지급까지의 절차를 단계별로 설명한다."
    },
    {
        "id": "ms_expln",
        "business": "예금보험금 안내",
        "sub_category": "예금보험금이란?",
        "title": "예금보험금이란?",
        "url": "https://www.kdic.or.kr/sp/dpstrprot/DpsmIbamtExpln/selectScrn.do",
        "required": True,
        "note": "예솜24 기능2 대표항목과 개념 일치 / 가지급금·개산지급금 정의",
        "summary": "예금보험금·가지급금·개산지급금의 정의와 지급되는 경우, 신청 안내(본인·대리인 구비서류, 지급대행지점 방문), 청구권 소멸시효(지급 개시일부터 5년), 적용 이율(공사 공시이율과 약정이율 중 낮은 금리, 월별 공시이율 표)을 설명하는 대표 안내 페이지."
    },
    {
        "id": "ms_fnst_trgt",
        "business": "예금보험금 안내",
        "sub_category": "예금보험금 안내 > 보험금 지급대상 금융회사",
        "title": "보험금 지급대상 금융회사",
        "url": "https://www.kdic.or.kr/sp/dpstrprot/selectProtSystBamtGiveTrgtFnst.do",
        "required": False,
        "note": "파산금융회사별 지급대상 검색",
        "summary": "예금보험금 지급대상 금융회사를 금융권역·회사명으로 검색하는 동적 조회 화면(적재 제외, 링크 안내용). 예금보험금 지급은 지급 개시일로부터 5년간 가능하다는 안내를 포함한다."
    },

    # === 3. 고객 미수령금 신청 (담당: 신동엽) — 필수 3 / 분석필요 1 ===
    {
        "id": "uc_gudn",
        "business": "고객 미수령금 신청",
        "sub_category": "미수령금 통합조회/신청 > 고객미수령금",
        "title": "고객미수령금",
        "url": "https://www.kdic.or.kr/sp/dpstrprot/ProtSystNramtInqAplyNramtGudn/selectScrn.do",
        "required": True,
        "note": "예솜24 기능3 대표항목과 제목·개념 일치 / 미수령금 정의, 인터넷·방문 신청 방법",
        "summary": "고객 미수령금의 정의(부실화된 금융회사의 예금자 등이 찾아가지 않은 금액)와 종류(예금보험금·파산배당금·개산지급금 정산금), 파산 금융회사 정보 검색, 전국 지급대행점 통합신청('16.10월부터) 안내 페이지."
    },
    {
        "id": "uc_tel",
        "business": "고객 미수령금 신청",
        "sub_category": "미수령금통합신청 > 소개와 신청방법 안내 > 예금자 대상 전화문의 안내",
        "title": "예금자 대상 전화문의 안내",
        "url": "https://fins.kdic.or.kr/ua/aplygudn/DpstrTrgtTelQustGudn/selectScrn.do",
        "required": True,
        "note": "예솜24 3.2 방문 신청 항목과 유사 / 명의변경 문의, 전화상담 안내",
        "summary": "미수령금 관련 전화문의 채널 안내 — 고객 문의 02-1588-0037(ARS 3번: 예금보험금·파산배당금·정산금 수령), IT서비스 데스크 02-758-1117, 운영시간 09:00~18:00(공휴일·토/일 휴무), 개명 등 명의 변경 시 문의 방법."
    },
    {
        "id": "uc_intro",
        "business": "고객 미수령금 신청",
        "sub_category": "미수령금통합신청 > 소개와 신청방법 안내 > 안내",
        "title": "안내",
        "url": "https://fins.kdic.or.kr/ua/aplygudn/NramtItgrAplyItrdMthdGudn/selectScrn.do",
        "required": True,
        "note": "예솜24 기능3 및 3.1·3.2와 개념 일치 / 미수령금 종류, 온·오프라인 신청방법",
        "summary": "미수령금의 종류(예금보험금·개산지급금·정산금·가지급금·파산배당금) 정의와 신청 방법 안내 — 온라인은 금융안심포털 통합 확인·신청(모바일 가능), 오프라인은 전국 지급대행점 방문 통합신청."
    },
    {
        "id": "uc_heir",
        "business": "고객 미수령금 신청",
        "sub_category": "미수령금 통합조회/신청 > 상속인 금융거래조회",
        "title": "상속인 금융거래조회",
        "url": "https://www.kdic.or.kr/sp/dpstrprot/ProtSystHrpeHistInq/selectScrn.do",
        "required": False,
        "note": "사망자(피상속인) 미수령금을 상속인이 조회하는 서비스",
        "summary": "상속인이 사망예금자(피상속인) 명의 미수령금·채무정보를 조회하는 상속인 금융거래조회 서비스 안내 — 접수처, 제공 정보(거래 금융회사명·미수령금 잔액 구간·파산재단 연락처), 정확한 금액은 파산재단·케이알앤씨 담당자 확인 필요."
    },

    # ──────────────────────────────────────────────────────────────
    # 병합 충돌 방지: 각자 자기 업무 섹션 '안에만' 추가하세요 (온보딩 가이드 STEP 1)
    # ──────────────────────────────────────────────────────────────

    # === 1. 예금자보호제도 (담당: 이예주) — 여기에 추가 ===

    # === 4. 착오송금 반환 신청 (담당: 장정훈·홍주영) — 여기에 추가 ===

    # === 5. 채무조정 안내 (담당: 장희원) — 여기에 추가 ===

    # === 6. 은닉재산 신고 (담당: 장희원) — 여기에 추가 ===
]

# robots 차단 판정은 check_robots.py 의 is_blocked() 를 사용한다 (RobotFileParser 기반 실구현).
