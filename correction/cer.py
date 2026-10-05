"""CER(글자 오류율) 계산.

CER = (정답을 결과로 바꾸는 데 필요한 최소 글자 수정 횟수) / 정답 글자 수
수정은 바꾸기·빼기·넣기 한 글자당 1회로 센다 (편집 거리).

한국어는 띄어쓰기가 사람마다 흔들려서, 기본으로 공백과 문장부호를 빼고 비교한다.
"""
import unicodedata


def normalize(text: str, keep_spaces: bool = False, keep_punct: bool = False) -> str:
    text = unicodedata.normalize("NFC", text)
    out = []
    for ch in text:
        if ch.isspace():
            if keep_spaces:
                out.append(" ")
            continue
        if not keep_punct and unicodedata.category(ch).startswith("P"):
            continue
        out.append(ch)
    result = "".join(out)
    return " ".join(result.split()) if keep_spaces else result


def edit_distance(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1,               # 빼기
                           cur[j - 1] + 1,            # 넣기
                           prev[j - 1] + (ca != cb)))  # 바꾸기
        prev = cur
    return prev[-1]


def cer(reference: str, hypothesis: str, **norm) -> float:
    ref, hyp = normalize(reference, **norm), normalize(hypothesis, **norm)
    if not ref:
        raise ValueError("정답 텍스트가 비어 있습니다.")
    return edit_distance(ref, hyp) / len(ref)
