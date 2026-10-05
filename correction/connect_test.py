"""올라마 연결 확인 + 용어 목록 유무에 따른 속도 비교.

같은 문장을 조건마다 3번씩 보내서 결과가 매번 같은지, 몇 초 걸리는지 본다.
첫 요청은 모델 로딩 시간이 섞일 수 있어서 따로 표시한다.
"""
import time

from openai import OpenAI

MODEL = "gemma4-e4b-q4"
SENTENCE = "패팻 소자의 특성을 설명합니다."
TERMS = ["FeFET", "강유전체", "하프늄 옥사이드", "분극", "문턱 전압", "MOSFET", "게이트 절연막",
         "히스테리시스", "비휘발성 메모리", "NAND", "DRAM", "트랜지스터", "커패시터", "도핑",
         "에피택시", "리소그래피", "식각", "증착", "ALD", "CVD", "TEM", "XRD", "누설 전류",
         "내구성", "리텐션", "스위칭 속도", "항전계", "잔류 분극", "웨이크업", "임프린트"]

client = OpenAI(base_url="http://localhost:11434/v1", api_key="ollama", max_retries=0)


def ask(system, user):
    start = time.time()
    r = client.chat.completions.create(
        model=MODEL,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        temperature=0,
        reasoning_effort="none",
    )
    return time.time() - start, r.choices[0].message.content.strip(), r.usage.prompt_tokens


conditions = {
    "용어 없음": "STT 전사 문장의 오류만 고쳐서 문장만 출력하라.",
    "용어 30개": "STT 전사 문장의 오류만 고쳐서 문장만 출력하라.\n용어 목록: " + ", ".join(TERMS),
}

for name, system in conditions.items():
    print(f"\n[{name}]")
    for i in range(3):
        sec, text, tokens = ask(system, SENTENCE)
        note = "  (첫 요청)" if i == 0 else ""
        print(f"  {i + 1}회: {sec:5.1f}초, 입력 {tokens}토큰 → {text}{note}")
