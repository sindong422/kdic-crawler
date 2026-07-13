"""개인정보 마스킹 — 원문 보존 원칙의 유일한 예외.

왜 예외를 두나: 챗봇이 유효한 주민등록번호를 출력하게 둘 수는 없다.
실측 — 첨부 '신청서 샘플'(wt_docs_msdrpr)에 620123-2234567 이 10회 들어 있었다.
       체크섬까지 맞는 번호다. 공사가 예시로 쓴 것이라도 우리가 재서빙하면 안 된다.
       "신청서 어떻게 쓰나요?" 에 챗봇이 그대로 뱉는다.

어디서 지우나: 첨부 텍스트를 만드는 시점(extract_att_text)에 지운다.
디스크에도, git 에도, 청크에도 남기지 않는다. HTML 본문에도 같은 마스킹을 적용한다.
fidelity_check 는 라이브에서 새로 뽑은 쪽에도 같은 마스킹을 걸고 비교하므로 대조가 계속 성립한다.

무엇을 안 지우나: 공사 대표 연락처·업무 이메일(1588-0037, kmrs@kdic.or.kr 등)은 지우지 않는다.
안내에 필요한 정보이고, 개인의 정보가 아니다.
"""
import re

# 앞 6자리는 생년월일 꼴이어야 한다(월 01~12, 일 01~31). 뒷자리 첫 숫자는 1~4.
RRN = re.compile(r"\b(\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01]))-?([1-4]\d{6})\b")


def rrn_valid(digits):
    """주민번호 체크섬. 자릿수만 보고 지우면 계좌번호·사업자번호를 망친다."""
    if len(digits) != 13 or not digits.isdigit():
        return False
    w = [2, 3, 4, 5, 6, 7, 8, 9, 2, 3, 4, 5]
    s = sum(int(digits[i]) * w[i] for i in range(12))
    return (11 - (s % 11)) % 10 == int(digits[12])


def mask(text):
    """체크섬이 맞는 주민번호만 마스킹한다."""
    return RRN.sub(
        lambda m: f"{m.group(1)}-*******" if rrn_valid(m.group(1) + m.group(2)) else m.group(0),
        text,
    )


def find(text):
    """마스킹되지 않은 유효 주민번호 목록 (검증용)."""
    return [m.group(0) for m in RRN.finditer(text) if rrn_valid(m.group(1) + m.group(2))]


def _selftest():
    assert mask("주민등록번호 620123-2234567 입니다") == "주민등록번호 620123-******* 입니다"
    assert mask("6201232234567") == "620123-*******", "하이픈 없는 표기도 잡는다"
    # 체크섬이 안 맞으면 주민번호가 아니다 — 계좌번호 등을 망치면 안 된다
    assert mask("620123-2234568") == "620123-2234568", "체크섬 불일치는 건드리지 않는다"
    assert mask("계좌 110-1234-567890") == "계좌 110-1234-567890"
    # 날짜 꼴이 아니면 제외 (13월, 32일)
    assert mask("621323-2234567") == "621323-2234567"
    assert not find(mask("620123-2234567"))
    print("selftest OK — 유효 주민번호만 마스킹하고 계좌·기타 숫자는 건드리지 않는다")


if __name__ == "__main__":
    _selftest()
