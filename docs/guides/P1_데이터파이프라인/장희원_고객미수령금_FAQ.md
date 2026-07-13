# 장희원 — 고객 미수령금 신청 (4p) + FAQ 게시판 (5곳)

페이지는 적지만 **FAQ 게시판은 팀 전체가 쓰는 자산**입니다. 여기가 비면 챗봇 커버리지에 구멍이 납니다.

## 수집 대상

| page_id | 제목 | 유형 | 첨부 | 동적표 |
|---|---|---|---|---|
| `uc_gudn` | 고객미수령금 | content | - | - |
| `uc_tel` | 예금자 대상 전화문의 안내 | content | - | - |
| `uc_intro` | 안내 | content | - | - |
| `uc_heir` | 상속인 금융거래조회 | content | - | - |

```python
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
```

---

## 특수 과제 1 — FAQ 게시판 5곳 (`faq_crawler.py`)

기존 챗봇 '예솜24' 가 답하던 내용 상당수가 **안내 페이지가 아니라 FAQ 게시판**에 있습니다.
안내 페이지만 긁으면 이게 통째로 빠집니다.

```bash
python3 faq_crawler.py faq_nramt faq_msdr faq_top10 faq_lblt faq_cncm
```

**65건 수집 → 중복 제거 후 고유 58건.** TOP10 게시판이 업무별 게시판의 최다조회 항목 모음이라 겹칩니다.

**FAQ는 Q&A 1건 = 1청크입니다. 자르지 않습니다.**
계산 사례(예1/예2)가 다음 청크로 넘어가면 챗봇이 원칙만 읊고 **금액을 틀립니다.**

게시판은 **페이지 번호가 세션에 저장되는** 서버라, 게시판마다 새 세션을 열고
1페이지는 파라미터 없이 요청해야 합니다. (안 그러면 빈 결과가 나옵니다.)

## 특수 과제 2 — `uc_heir` 의 시점 없는 보호한도 (★)

`uc_heir`(상속인 금융거래조회)에 이런 문장이 있습니다.

> "예금 상속인 경우 상속인의 예금과 합산하여 **5천만원 한도** 여부를 판단합니다."

**이 문장은 틀리지 않았습니다.** 경과규정상 2025.9.1 **이전** 보험사고는 5천만원이 맞고,
`uc_heir` 가 다루는 상속 미수령금은 전부 과거 파산 사건입니다.

**문제는 시점 단서가 없다는 것**입니다. 챗봇이 이 문장만 검색해서
"보호한도는 5천만원입니다"라고 답하면 오답입니다(현행 1억원).

**막는 법**: 원문은 못 고치므로(원칙 1), 청크 **메타데이터**에 `time_caveat` 를 답니다.
`text` 를 안 건드리므로 원문 대조는 그대로 성립합니다. `chunker.py` 가 자동으로 붙이고
`verify.py` 가 빠짐없이 붙었는지 검사합니다.

## 역할 분기

| 구분 | 연락처 |
|---|---|
| 파산재단 (예금보험금·파산배당금) | 1588-0037 |
| KR&C (개산지급금 정산금) | 1899-0057 |

**예금 상속 vs 보험금 상속**이 사망일이 지급결정일 **전이냐 후냐**로 갈립니다. 답이 다릅니다.

---

## 미리 아는 함정

| 증상 | 원인 | 해결 |
|---|---|---|
| `ModuleNotFoundError: bs4` | venv 아닌 시스템 파이썬 | `../.venv/bin/python` 으로 실행 |
| crawler 가 `본문 컨테이너 없음` | 이 페이지만 레이아웃이 다름 | `probe_structure.py` 가 후보를 추천 → inventory 에 `body_selector` |
| verify 가 `첨부 다운로드 누락` FAIL | `--force` 재수집이 meta 의 첨부 기록을 지움 | `fetch_attachments.py` → `extract_att_text.py` → `chunker.py` 재실행 |
| 첨부 다운로드 404 + 1KB | fins 는 경로에 `/api` 접두 | `ENDPOINT` 딕셔너리 확인 |
| 한글 파일명 `FileNotFoundError` | macOS NFC/NFD 차이 | 파일명을 직접 치지 말고 `os.listdir()` 결과 사용 |

| FAQ가 빈 결과 | 페이지 번호가 세션에 저장되는 서버 | 게시판마다 새 세션 + 1페이지는 파라미터 없이 |
| 같은 질문이 여러 번 | TOP10이 업무별 게시판과 겹침 | 정상. `chunker.py` 가 질문 기준 중복 제거 (65 → 58) |
| FAQ 계산 사례가 잘림 | 500자 초과 시 분할 | **FAQ는 자르지 않습니다** |
| `verify.py` 가 `uc_heir` 시점 경고 FAIL | `time_caveat` 미부착 | `chunker.py` 재실행 |
| FAQ 청크의 `parent_doc_id` 가 meta 에 없음 | FAQ는 게시판 id | 정상. `verify.py` 가 따로 봅니다 |

## 수용 기준

- [ ] 4페이지 전부 `data/text/` 에 있고 본문이 비어 있지 않다
- [ ] `data/faq/` 에 게시판 5곳, 청킹 후 **고유 58건**
- [ ] FAQ 청크가 **분할되지 않았다** (Q&A 1건 = 1청크)
- [ ] `uc_heir` 청크에 **`time_caveat` 가 붙어 있다**
- [ ] 평가셋에 **파산재단 vs KR&C** 구분 문항이 있다
- [ ] `verify.py` FAIL 0 / 근거검증 100%
