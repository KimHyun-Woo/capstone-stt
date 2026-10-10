# 교정 파트 (correction)

담당: 김현우

STT가 검토 필요로 표시한 구간을 로컬 LLM(Gemma 4 E4B, 올라마)으로 교정합니다.
앱은 [main.py](main.py)를 subprocess로 실행합니다 (`operation: "correct"`).

## 설치

1. [올라마](https://ollama.com) 설치 후 실행 (트레이에 아이콘이 있어야 합니다)
2. 모델 받기 (약 4.6GB, 처음 한 번)
   ```
   ollama pull hf.co/ggml-org/gemma-4-E4B-it-GGUF:Q4_0
   ollama cp hf.co/ggml-org/gemma-4-E4B-it-GGUF:Q4_0 gemma4-e4b-q4
   ```
3. 이 폴더에서 가상환경
   ```
   py -3.14 -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```

## 앱에서 호출하는 방법

| 항목 | 값 |
|---|---|
| 인터프리터 | `correction\.venv\Scripts\python.exe` (Python 3.14) |
| 인자 | `main.py --glossary <용어 목록 파일>` |
| 작업 디렉터리 | `correction\` |
| 워밍업 (앱 시작 시 권장) | `main.py --warmup` — stdout 출력 없음, 성공 0 / 실패 1 |
| 환경 변수 | 필요 없음 |
| 자식 프로세스 | 없음. 모델은 별도로 실행 중인 올라마 서버(`localhost:11434`)가 들고 있으므로, 취소 시 이 프로세스만 종료하면 됩니다 |
| 인터넷 | 필요 없음 (모델을 받은 뒤) |

`--glossary`는 생략할 수 있습니다(용어 없이 교정). 파일 형식은 [terms.example.txt](terms.example.txt)처럼 UTF-8, 한 줄에 하나, `#`은 주석입니다.

### 요청

앱 계약 [예시 03](../docs/integration/integration-examples/03-c-correct-request.json) 형식입니다 (10/10 앱 계약에 맞춤).

```json
"payload": {
  "terms": ["FeFET", "RRAM"],
  "targets": [{
    "segment": { "segment_id": "s-2", "original_text": "패팻 소자의 특성을 설명합니다.", ... },
    "context_before": [{ "segment_id": "s-1", "text": "오늘은 차세대 메모리 소자를 다룹니다." }],
    "context_after":  [{ "segment_id": "s-3", "text": "먼저 구조부터 보겠습니다." }]
  }]
}
```

- 문맥 배열의 `text`를 이어붙여 앞뒤 문맥으로 씁니다. 없으면 `[]`
- `terms`는 `--glossary` 파일 용어 뒤에 중복 없이 합칩니다. 둘 다 없어도 됩니다
- 이전 형식(`payload.segments` + 문자열 `context_before/after`)도 당분간 받습니다. [samples/correct-request.json](samples/correct-request.json)은 이전 형식 샘플입니다 → [samples/correct-response.json](samples/correct-response.json)

### 응답

구간마다 outcome 하나: `corrected`(후보 1개) / `unchanged` / `failed`. 형식은 계약 예시 04, 09, 10과 같습니다.

- `candidate_id`: `{transcript_id}/{segment_id}/c-1`
- `producer.model_version`: `gemma4-e4b-q4_0`
- `producer.config_version`: 프롬프트 버전 (현재 `prompt-v3`). 프롬프트를 고치면 올라갑니다

### 오류 코드

모든 오류는 `error: {code, message, retryable}`이고 `retryable`은 Boolean입니다 (앱 계약 필수).

| 코드 | 범위 | 원인 | `retryable` |
|---|---|---|---|
| `INVALID_REQUEST` | 전체 | JSON 파싱 실패, schema_version/operation 불일치, targets·segment 누락, segment_id 중복, terms 형식 오류 | `false` (요청 수정 필요) |
| `MODEL_UNAVAILABLE` | 전체 | 올라마가 꺼져 있거나 연결 불가 | `true` (올라마 실행 후) |
| `GLOSSARY_UNAVAILABLE` | 전체 | `--glossary` 파일을 읽을 수 없음 | `false` (경로 수정 필요) |
| `INFERENCE_FAILED` | 구간 | 해당 구간 추론 중 오류 (요청당 60초 초과 포함) | `true` |
| `EMPTY_OUTPUT` | 구간 | 모델이 빈 결과를 반환 | `true` |

구간 오류가 있어도 다른 구간은 정상 반환합니다 (envelope는 `success`).

## 성능 (측정 환경: i5-1135G7, RAM 16GB, 전용 GPU 없음, 올라마 0.35.1)

| 항목 | 값 |
|---|---|
| 첫 호출 (모델 로딩 포함) | 약 15~25초 |
| 이후 구간당 | 약 3초 (용어 30개 포함) |
| 프로세스 시작 오버헤드 | 약 1.4초 |
| 메모리 | 약 5.6GB (올라마, 100% CPU) |

현재 120초 timeout 기준으로 검토 구간 약 35개까지 한 번에 처리할 수 있습니다.
올라마는 마지막 요청 후 5분 동안 모델을 메모리에 둡니다. 그 뒤 첫 요청은 다시 로딩 시간이 듭니다.

## 파일

| 파일 | 내용 |
|---|---|
| [main.py](main.py) | 앱 연동 진입점 (요청 검증, 구간별 결과, 오류 처리) |
| [correction.py](correction.py) | 프롬프트와 LLM 호출. 프롬프트 변경 기록이 주석에 있습니다 |
| [prompt_check.py](prompt_check.py) | 프롬프트를 고칠 때 돌리는 확인용 문장 세트 |
| [evaluate.py](evaluate.py), [cer.py](cer.py) | 세 조건 CER 비교표 |
| [connect_test.py](connect_test.py) | 올라마 연결과 용어 목록 유무에 따른 속도 확인 |
| [tests/](tests/) | 계약 형식·CER 테스트 (`python -m unittest discover tests`) |
| [samples/](samples/) | **연습용으로 만든 가짜 데이터**와 그 결과. 실제 녹음 결과가 아닙니다 |

## CER 비교 (중간발표용)

```
.\.venv\Scripts\python.exe evaluate.py --ref 정답전사.txt --stt 전사결과.json --glossary terms.txt
```

- `--stt`: STT의 transcribe 응답 JSON 그대로
- 앱과 같이 검토 필요 구간만, 앞뒤 구간을 문맥으로 넣어 교정합니다
- CER은 공백과 문장부호를 빼고 계산합니다 (한국어 띄어쓰기 편차 때문)
- 결과는 `results/`에 마크다운으로 저장됩니다

연습 데이터 결과 예시: [samples/practice-cer-result.md](samples/practice-cer-result.md)
— 용어 목록이 없으면 "패팻"을 "패턴"으로 잘못 고치고, 용어 목록이 있으면 "FeFET"으로 고칩니다.

## 남은 일

- [ ] 테스트 녹음의 정답 전사와 용어 목록 (녹음 선정 대기)
- [ ] 실제 STT 결과로 프롬프트 재검증, 세 조건 CER 측정
- [x] 요청 형식을 앱 계약(targets/terms, retryable)에 맞춤 (10/10)
