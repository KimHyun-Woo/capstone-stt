"""교정 로직. LLM 호출은 call_llm() 한 곳에서만 한다.

main.py(앱 연동 껍데기)는 correct()만 부른다. 기본 지시문은 prompts/default.txt, 바꾸면 PROMPT_VERSION도 올린다.
→ 응답의 config_version에 들어가서, 어떤 프롬프트로 만든 결과인지 추적할 수 있다.
"""
import functools
import logging
from pathlib import Path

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

# 지시문(자연어 프롬프트)은 코드에 두지 않고 파일로 둔다. 앱 사용자는 자기 사본(--prompt-file)을 편집한다.
# 기본 지시문을 바꾸면 PROMPT_VERSION도 올린다 (기본 지시문이 아닌 것은 main.py가 내용 해시로 구분).
DEFAULT_PROMPT_FILE = Path(__file__).resolve().parent / "prompts" / "default.txt"


@functools.lru_cache(maxsize=1)
def default_prompt() -> str:
    """기본 지시문 (prompts/default.txt)."""
    return DEFAULT_PROMPT_FILE.read_text(encoding="utf-8-sig").strip()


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
            terms: list[str], system_prompt: str | None = None) -> str:
    """검토 구간 하나를 교정해서 완성된 문장을 돌려준다.

    - text: STT 원문 (검토 대상 구간)
    - context_before / context_after: 앞뒤 한 문장. 첫/마지막 구간이면 None
    - terms: 용어 목록 (--glossary 파일). 없으면 빈 리스트
    - system_prompt: 지시문을 바꿀 때 (앱에서 사용자가 편집, main.py --prompt-file). None이면 기본 지시문(prompts/default.txt)
    - 반환: 교정된 문장. 고칠 게 없으면 text를 그대로 돌려준다 → main.py가 unchanged로 처리

    속도 메모 (connect_test.py 측정):
    올라마는 프롬프트 앞부분이 직전 요청과 같으면 다시 읽지 않는다.
    용어 30개(+126토큰)를 넣어도 첫 요청만 느리고 이후는 용어 없을 때와 같은 약 1.3초였다.
    → 매번 같은 내용(지시문, 용어 목록)은 앞에, 매번 바뀌는 내용(문맥, 원문)은 뒤에 둘 것.
    """
    system = system_prompt or default_prompt()
    if terms:
        system += "\n\n[용어 목록]\n" + ", ".join(terms)
    user = (f"앞 문장: {context_before or '(없음)'}\n"
            f"교정할 문장: {text}\n"
            f"뒤 문장: {context_after or '(없음)'}")
    return call_llm([{"role": "system", "content": system}, {"role": "user", "content": user}])


def warmup() -> None:
    """모델을 메모리에 올려둔다. 첫 요청의 로딩 시간(약 20초)을 미리 써두는 용도."""
    call_llm([{"role": "user", "content": "안녕"}])
