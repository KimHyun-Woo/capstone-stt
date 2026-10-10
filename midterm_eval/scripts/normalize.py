"""정답·STT·교정 텍스트를 같은 규칙으로 정규화한다. 규칙 설명: results/normalization_rules.md

대상 데이터: AI Hub 「방송콘텐츠 대화체 음성인식 데이터」(dataSetSn=71314).
정답은 original_form(철자 전사)을 쓰고, form의 (철자)/(발음) 이중전사를 쓸 때는 철자 쪽을 고른다.
숫자는 한글 수사로 통일한다 (STT가 "10분"으로 내도 정답 "십 분"과 같게 비교).

    from normalize import normalize
    normalize("(3G)/(쓰리 지) 어/ 요금이 b/ 10% 올랐어요.")  # -> "3G 요금이 십 퍼센트 올랐어요"
"""
import re
import unicodedata

# 이중전사 (철자)/(발음) → 철자 쪽
DUAL_RE = re.compile(r"\(([^()]*)\)\s*/\s*\(([^()]*)\)")
DUAL_PICK = 1  # 1: 첫 괄호(철자), 2: 둘째 괄호(발음)

# 잡음·특수 태그: 단독 토큰 "b/" "l/" "o/" "n/" "u/" (숨소리·웃음·겹침·잡음·불명확)
NOISE_TAG_RE = re.compile(r"(?<!\S)[blonu]/(?!\S)")
# 간투어 표시 "어/" "음/" 처럼 단어 뒤에 붙은 '/' → 토큰째 제거
MARKED_FILLER_RE = re.compile(r"(?<!\S)\S+/(?!\S)")
# 그 밖의 표시 기호: '*'(불명확 단어 표시), '+'(반복 표시)는 기호만 지운다
MARK_CHARS_RE = re.compile(r"[*+]")
# 태그 없는 STT·교정 출력에도 같은 기준을 적용하기 위한 순수 간투어 (단독 토큰일 때만 제거).
# '그', '저', '이제'처럼 일반 단어로도 쓰이는 말은 넣지 않는다.
FILLERS = {"어", "음", "아", "에", "으", "엄", "흠", "어어", "음음", "아아"}

# 비식별 처리 토큰 (예: &name1&, @이름1) — 이런 발화는 샘플에서 제외한다 (prepare_dataset.py)
DEIDENT_RE = re.compile(r"&[^&\s]{1,20}&|@[^\s@]*\d")

# ---------- 숫자 → 한글 수사 ----------
DIGIT = "영일이삼사오육칠팔구"
SMALL = ["", "십", "백", "천"]
BIG = ["", "만", "억", "조", "경"]
# 고유어로 읽는 단위 (1~99). "10시" → "열 시", "3명" → "세 명"
NATIVE_COUNTERS = ("시간", "시", "명", "개", "살", "마리", "번째", "번", "가지", "달", "잔", "권", "대", "군데", "곳", "사람", "분의")
NATIVE_ONES = ["", "한", "두", "세", "네", "다섯", "여섯", "일곱", "여덟", "아홉"]
NATIVE_TENS = ["", "열", "스물", "서른", "마흔", "쉰", "예순", "일흔", "여든", "아흔"]
SYMBOL_WORDS = {"%": " 퍼센트", "℃": " 도", "㎞": " 킬로미터", "km": " 킬로미터", "kg": " 킬로그램", "㎏": " 킬로그램"}


def sino(n: int) -> str:
    """정수 → 한자어 수사. 10 → 십, 2026 → 이천이십육, 10000 → 만."""
    if n == 0:
        return "영"
    out, group = [], 0
    while n > 0:
        chunk, n = n % 10000, n // 10000
        if chunk:
            s = ""
            for i, d in enumerate(f"{chunk:04d}"):
                d = int(d)
                pos = 3 - i
                if d:
                    s += ("" if d == 1 and pos > 0 else DIGIT[d]) + SMALL[pos]
            if group == 1 and s == "일":
                s = ""  # 일만 → 만
            out.append(s + BIG[group])
        group += 1
    return "".join(reversed(out))


def native(n: int) -> str:
    """1~99 → 고유어 수 관형형 (두, 스무 …). 범위 밖이면 한자어."""
    if not 1 <= n <= 99:
        return sino(n)
    tens, ones = divmod(n, 10)
    t = "스무" if (tens == 2 and ones == 0) else NATIVE_TENS[tens]
    return t + NATIVE_ONES[ones]


def number_to_hangul(text: str) -> str:
    for sym, word in SYMBOL_WORDS.items():
        text = re.sub(rf"(?<=\d)\s*{re.escape(sym)}", word, text)

    def repl(m):
        raw, after = m.group(1).replace(",", ""), m.group(2)
        if "." in raw:
            whole, frac = raw.split(".", 1)
            return f"{sino(int(whole or 0))} 점 {' '.join(DIGIT[int(c)] for c in frac)}" + (f" {after}" if after else "")
        n = int(raw)
        if after and after.startswith(NATIVE_COUNTERS) and not after.startswith("분") and n < 100:
            return f"{native(n)} {after}"
        return sino(n) + (f" {after}" if after else "")

    # 숫자 덩어리(쉼표·소수점 포함) + 바로 뒤 한글 단위. 영문과 붙은 숫자(3G, MP3)는 그대로 둔다
    return re.sub(r"(?<![A-Za-z\d])(\d[\d,]*(?:\.\d+)?)(?![A-Za-z\d])([가-힣]*)", repl, text)


def apply_number_map(text: str, number_map):
    """라벨의 hangeulToNumber 같은 (숫자 표기 → 한글 읽기) 목록이 있으면 먼저 그대로 바꾼다."""
    for num_form, hangul in number_map or ():
        if num_form and hangul:
            text = text.replace(num_form, hangul)
    return text


def normalize(text, remove_fillers=True, keep_spaces=True, number_map=None):
    """정규화한 문자열. keep_spaces=False면 공백까지 제거(띄어쓰기 무시 CER용)."""
    t = unicodedata.normalize("NFKC", text or "")
    t = DUAL_RE.sub(lambda m: m.group(DUAL_PICK), t)
    t = NOISE_TAG_RE.sub(" ", t)
    t = MARKED_FILLER_RE.sub(" ", t)
    t = MARK_CHARS_RE.sub("", t)
    t = apply_number_map(t, number_map)
    t = number_to_hangul(t)
    # 문장부호·기호 제거 (유니코드 P*, S* 범주). 한글·영문은 유지
    t = "".join(" " if unicodedata.category(c)[0] in "PS" else c for c in t)
    tokens = t.split()
    if remove_fillers:
        tokens = [w for w in tokens if w not in FILLERS]
    t = " ".join(tokens)
    return t if keep_spaces else t.replace(" ", "")


if __name__ == "__main__":
    import sys
    for line in sys.stdin:
        print(normalize(line))
