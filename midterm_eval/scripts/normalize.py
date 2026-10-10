"""정답·STT·교정 텍스트를 같은 규칙으로 정규화한다. 규칙 설명: results/normalization_rules.md

AI Hub 한국어 음성 전사 규칙(KsponSpeech 계열)을 가정한다. 실제 데이터의 전사 규칙 문서를 받으면
DUAL_PICK, NOISE_TAGS, FILLERS를 그 문서에 맞춰 확인한다.

    from normalize import normalize
    normalize("(3G)/(쓰리 지) 어/ 요금이 b/ 비싸요.")  # -> "3G 요금이 비싸요"
"""
import re
import unicodedata

# 이중전사 (철자)/(발음) → 철자 쪽. Whisper는 숫자·영문을 철자로 적으므로 철자 쪽과 비교한다.
DUAL_RE = re.compile(r"\(([^()]*)\)\s*/\s*\(([^()]*)\)")
DUAL_PICK = 1  # 1: 첫 괄호(철자), 2: 둘째 괄호(발음)

# 잡음·특수 태그: 단독 토큰 "b/" "l/" "o/" "n/" "u/" (숨소리·웃음·겹침·잡음·불명확)
NOISE_TAG_RE = re.compile(r"(?<!\S)[blonu]/(?!\S)")
# 간투어 표시 "어/" "음/" 처럼 단어 뒤에 붙은 '/' → 토큰째 제거
MARKED_FILLER_RE = re.compile(r"(?<!\S)\S+/(?!\S)")
# 그 밖의 표시 기호: '*'(불명확 단어 표시), '+'(반복 표시)는 기호만 지운다
MARK_CHARS_RE = re.compile(r"[*+]")
# 태그가 없는 STT·교정 출력에도 같은 기준을 적용하기 위한 순수 간투어 목록 (단독 토큰일 때만 제거).
# '그', '저', '이제'처럼 일반 단어로도 쓰이는 말은 넣지 않는다.
FILLERS = {"어", "음", "아", "에", "으", "엄", "흠", "어어", "음음", "아아"}


def normalize(text, remove_fillers=True, keep_spaces=True):
    """정규화한 문자열. keep_spaces=False면 공백까지 제거(띄어쓰기 무시 CER용)."""
    t = unicodedata.normalize("NFC", text or "")
    t = DUAL_RE.sub(lambda m: m.group(DUAL_PICK), t)
    t = NOISE_TAG_RE.sub(" ", t)
    t = MARKED_FILLER_RE.sub(" ", t)
    t = MARK_CHARS_RE.sub("", t)
    # 문장부호·기호 제거 (유니코드 P*, S* 범주). 숫자·영문·한글은 유지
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
