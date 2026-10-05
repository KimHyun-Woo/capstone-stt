"""교정 로직. LLM 호출은 call_llm() 한 곳에서만 한다.

main.py(앱 연동 껍데기)는 correct()만 부른다. 프롬프트를 바꾸면 PROMPT_VERSION도 올린다.
→ 응답의 config_version에 들어가서, 어떤 프롬프트로 만든 결과인지 추적할 수 있다.
"""
import logging

from openai import OpenAI

MODEL_NAME = "gemma4-e4b-q4"
MODEL_VERSION = "gemma4-e4b-q4_0"
PROMPT_VERSION = "prompt-v3"
# 프롬프트 변경 기록 (prompt_check.py 기준, 8문장)
# v1: 입력/할 일/규칙 3단 구성 → 7/8. 구어체 문장의 군말 "음"을 지움
# v2: 군말은 실제로 한 말이라 오류가 아니라고 명시 (정답 전사에는 군말도 들어가서, 지우면 CER이 오름)
#     → 8/9. 군말이 4개인 문장에서는 여전히 "어" 하나를 지움
# v3: 할 일을 "고친다"에서 "단어를 바꾸기만 한다, 빼거나 넣지 않는다"로 좁힘 → 9/9
REQUEST_TIMEOUT_SEC = 60

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """너는 음성 인식(STT) 결과의 오류를 고치는 교정기다.

[입력]
- 교정할 문장: STT가 받아적은 문장. 발음이 비슷한 다른 말로 잘못 적힌 부분이 있을 수 있다.
- 앞 문장, 뒤 문장: 문맥 참고용이다. 고치거나 출력하지 않는다.
- 용어 목록: 이 녹음에 나오는 전문용어와 고유명사의 올바른 표기.

[할 일]
교정할 문장에서 STT 오류로 보이는 단어만 올바른 단어로 바꿔서 문장 전체를 출력한다.
발음이 비슷한 말이 용어 목록에 있으면 용어 목록의 표기로 바꾼다.
단어를 바꾸기만 하고, 빼거나 새로 넣지 않는다. 나머지 부분은 한 글자도 바꾸지 않고 그대로 옮긴다.

[규칙]
- 교정한 문장 한 줄만 출력한다. 설명, 따옴표, "교정:" 같은 머리말을 붙이지 않는다.
- 고칠 곳이 없으면 교정할 문장을 그대로 출력한다.
- 말투, 어미, 문장 구조는 바꾸지 않는다.
- "어", "음", "그", "이제", "네" 같은 군말은 실제로 한 말이므로 오류가 아니다. 지우지 않는다.
- 문장부호를 추가하거나 빼지 않는다.
- 확신이 없으면 고치지 않는다."""

_client = OpenAI(
    base_url="http://localhost:11434/v1",
    api_key="ollama",
    timeout=REQUEST_TIMEOUT_SEC,
    max_retries=0,  # 재시도가 숨어 있으면 앱의 timeout 계산이 틀어진다
)


def call_llm(messages: list[dict]) -> str:
    """messages를 보내고 모델 답변 텍스트만 돌려준다."""
    r = _client.chat.completions.create(
        model=MODEL_NAME,
        messages=messages,
        temperature=0,
        reasoning_effort="none",
    )
    return (r.choices[0].message.content or "").strip()


def correct(text: str, context_before: str | None, context_after: str | None,
            terms: list[str]) -> str:
    """검토 구간 하나를 교정해서 완성된 문장을 돌려준다.

    - text: STT 원문 (검토 대상 구간)
    - context_before / context_after: 앞뒤 한 문장. 첫/마지막 구간이면 None
    - terms: 용어 목록 (--glossary 파일). 없으면 빈 리스트
    - 반환: 교정된 문장. 고칠 게 없으면 text를 그대로 돌려준다 → main.py가 unchanged로 처리

    속도 메모 (connect_test.py 측정):
    올라마는 프롬프트 앞부분이 직전 요청과 같으면 다시 읽지 않는다.
    용어 30개(+126토큰)를 넣어도 첫 요청만 느리고 이후는 용어 없을 때와 같은 약 1.3초였다.
    → 매번 같은 내용(지시문, 용어 목록)은 앞에, 매번 바뀌는 내용(문맥, 원문)은 뒤에 둘 것.
    """
    system = SYSTEM_PROMPT
    if terms:
        system += "\n\n[용어 목록]\n" + ", ".join(terms)
    user = (f"앞 문장: {context_before or '(없음)'}\n"
            f"교정할 문장: {text}\n"
            f"뒤 문장: {context_after or '(없음)'}")
    return call_llm([{"role": "system", "content": system}, {"role": "user", "content": user}])


def warmup() -> None:
    """모델을 메모리에 올려둔다. 첫 요청의 로딩 시간(약 20초)을 미리 써두는 용도."""
    call_llm([{"role": "user", "content": "안녕"}])
