# `long90` 단독 실행 · 버그 수정 가이드 (웹 통합 전 테스트용)

그저께 통합 코드(`web-service/.venv`, `speech2text-v2`, `stt-assets`, `gcloud` ADC)가 이미 설치된 PC에서 **웹 UI 없이 자기 녹음본(`.m4a`/`.wav`/`.mp3`)으로 `long90_v3`를 바로 돌리고 디버깅**하기 위한 가이드입니다.

---

## 1. 3줄 빠른 실행 (Windows PowerShell 기준)

```powershell
# 1) 캐시 수정본을 체크아웃한 저장소에서 현재 브랜치 확인
git branch --show-current

# 2) 0원 단위·모의 테스트 (가드 + 반분할 + SAFETY 재시도 + CLI dry-run)
.\web-service\.venv\Scripts\python.exe docs\experiments\long90_v2\code\standalone\test_long90_guards_standalone.py
.\web-service\.venv\Scripts\python.exe docs\experiments\long90_v2\code\standalone\test_long90_engine.py
.\web-service\.venv\Scripts\python.exe docs\experiments\long90_v2\code\standalone\test_long90_cache.py
.\web-service\.venv\Scripts\python.exe docs\experiments\long90_v2\code\standalone\test_long90_windows.py
.\web-service\.venv\Scripts\python.exe docs\experiments\long90_v2\code\standalone\test_long90_failures.py

# 3) 자기 녹음본 사전 점검 (0원, 청크 수·예상 비용 먼저 확인)
.\web-service\.venv\Scripts\python.exe docs\experiments\long90_v2\code\standalone\run_long90.py --audio C:\path\to\my_recording.m4a --dry-run

# 4) 실제 실행 (2026-12-03 단가 기준 분당 약 4원 추정)
.\web-service\.venv\Scripts\python.exe docs\experiments\long90_v2\code\standalone\run_long90.py --audio C:\path\to\my_recording.m4a
```

- `web-service/var/vertex.json`과 `web-service/var/local-engine-v2.json`이 이미 있으면 **자동으로 읽어서 실행**합니다.
- 설정 파일이 없거나 다른 경로를 쓰고 싶다면 아래 플래그를 직접 넘기면 됩니다:
  - `--project-id <GCP_PROJECT_ID>` (`--location global`, `--model gemini-3.8-flash`)
  - `--whisper-python <speech2text-v2_python.exe>` / `--asset-root <stt-assets_dir>` / `--ffmpeg-dir <tools_dir>`
- 이미 웹 UI나 Whisper로 뽑은 JSON(`result.json` 또는 `v2.json`)이 있으면 GPU 없이 2단계만 바로 실행할 수 있습니다:
  ```powershell
  .\web-service\.venv\Scripts\python.exe docs\experiments\long90_v2\code\standalone\run_long90.py `
    --audio C:\path\to\my_recording.wav `
    --whisper-json C:\path\to\result.json
  ```

---

## 2. 버그 수정 · 튜닝용 주요 옵션

| 옵션 | 기본값 | 용도 |
| :--- | :---: | :--- |
| `--enable-gap-slots` | `OFF` | P1 `>=4초` Whisper 누락 공백에 빈 슬롯(`draft: ""`) 삽입 테스트 |
| `--chunk-sec` / `--max-chunk-sec` | `90` / `105` | `60`초 축소 청킹 vs `90`초 테일 지연 비교 |
| `--timeout` | `45` | 청크당 HTTP 타임아웃(초) 조정 (`ReadTimeout` 시 45초 반분할) |
| `--hedge-max-calls` | `0` (OFF) | 막판 지연 청크 복제 헤징 최대 호출 수 (선택 옵션, 미확인 과금 방지 위해 기본 꺼짐) |
| `--workers` | `6` | 병렬 동시 호출 수 조정 (테일 지연 원인 분리) |
| `--safety-half-retries` | `1` | `prompt_blocked:SAFETY` 걸린 45초 절반에 대한 추가 재시도 횟수 |

기본 설정은 Whisper가 검출한 발화를 검수합니다. 검출 구간 사이에 4초 이상 공백이 있으면 청크를 나누고, 각 청크의 앞뒤 문맥은 각각 최대 2초까지 포함합니다. `--enable-gap-slots`를 켜면 긴 공백도 검수 대상에 넣습니다. `--max-chunk-sec`는 문맥과 짧은 마지막 구간을 포함한 실제 WAV 길이 상한입니다. 단어 시각이 없는 단일 발화가 상한보다 길면 전송 전에 해당 구간을 알려줍니다.

### 코드 수정 포인트
- **가드·반복압축·공백슬롯**: `long90_guards_standalone.py` (`dedup_whisper_repetitions`, `validate_and_guard_segments_v3`, `insert_gap_slots`)
- **프롬프트·청킹·반분할·`SAFETY` 복구**: `long90_engine.py` (`SYSTEM_PROMPT_V2`, `SYSTEM_PROMPT_V3_GAP`, `call_gemini_chunk`, `process_chunk_with_recovery`)

Gemini가 발화 구간을 빈 문자열로 반환하면 해당 구간에 Whisper 초안을 복구합니다. 결과 JSON의 `source`와 `fallback_reason`에 `whisper`와 `empty_speech`를 기록하고, 보고서의 `empty_speech_restored`에 복구 건수를 표시합니다. 빈 공백 슬롯은 그대로 둘 수 있습니다. 여러 긴 구간이 한꺼번에 누락되면 기존 반분할 재시도가 적용됩니다. 원문 복구가 필요한 응답은 성공 캐시에 저장하지 않으므로 다음 실행에서 새 호출이 발생할 수 있습니다.

복구한 문구가 이웃 구간의 시작이나 끝에도 있고 그 문구를 제외한 단어들이 이웃의 초안과 일치하면 중복된 문구를 정리합니다. 이웃 문장까지 변경되어 이동 여부가 불분명하면 양쪽 텍스트를 보존하고 `boundary_review`를 표시합니다. 비교 TXT에서도 복구 및 경계 검수 사유를 확인할 수 있습니다.

결과 보고서의 `verification_status`는 Gemini가 채택된 구간을 기준으로 전체 성공(`success`), 일부 성공(`partial_success`), 전체 원문 복구(`failed`)를 표시합니다. Vertex 응답 본문 오류는 `response_json`, 모델이 작성한 구간 JSON 오류는 `model_json`으로 기록합니다. 복구가 가능한 청크는 반분할하고 끝까지 실패한 구간에는 Whisper 원문을 사용합니다.

인증 정보 준비 실패, HTTP 401·403, 모델 엔드포인트 오류(404·405), 공통 생성 설정의 명시적 필드 오류는 작업 전체를 중단합니다. 워커는 새 전송과 재시도를 멈추고 이미 전송한 요청의 종료를 기다립니다. CLI는 종료 코드 1을 반환합니다.

### 비용 보고서 읽기

`total_api_calls`는 이번 실행이 시도한 HTTP POST 수입니다. 503 뒤 재전송에 성공하면 2회로 집계합니다. `cache_hits`는 별도로 표시합니다. 각 청크의 `http_attempts`에는 상태 코드, HTTP 요청 경과 시간(ms), 보고된 토큰, 비용을 확인할 수 없는 사유가 들어갑니다. 캐시를 만든 당시의 기록은 `cached_original_requests`에 표시하며 이전 형식의 캐시는 이 값이 `null`일 수 있습니다.

모든 시도의 사용량을 확인한 경우 `krw_2026`과 `savings_vs_clova_pct`에 설정 단가 기준 예상 비용과 절감률을 표시합니다. 타임아웃이나 사용량 누락이 있으면 두 값은 `null`이고 `unknown_usage_attempts`에 건수를 기록합니다. 일부 토큰만 확인되면 `reported_krw_2026`에서 계산 가능한 부분을 볼 수 있습니다. 전부 캐시에서 읽으면 이번 외부 비용은 0원입니다. 작업이 중단된 경우에는 해당 실행의 집계를 `long90_aborted_report.json`에서 확인합니다.

`--dry-run` 금액은 전송 계획에 포함된 기본 청크의 합산 길이에 분당 약 4원을 적용한 사전 추정치입니다. 실제 재시도 및 캐시 적용 결과는 실행 보고서에 기록됩니다.

---

## 3. 출력 위치 및 보안 주의
- 모든 실행 결과와 캐시는 `docs/experiments/long90_v2/runs/<파일명>/`에 저장되며 `.gitignore`로 Git 추적이 차단되어 있습니다.
  - `long90_compare.txt`: Whisper(`LOCAL`) vs `LONG90` 타임스탬프 1:1 대조표
  - `long90_transcript.txt`: 최종 전사 텍스트
  - `long90_result.json`: 타임스탬프 정렬 JSON
  - `long90_report.json`: 지연·비용·`safety_blocks`·거절률 수치 리포트
- 파일명이 같아도 음성이 바뀌면 변환 WAV와 Whisper 초안을 다시 식별합니다. 로컬 추론을 자동으로 실행하는 경우 모델 가중치도 실행당 한 번 읽어 확인합니다.
- Gemini는 음성 클립·구간 시각·초안·앞뒤 문맥·프롬프트·모델 설정이 일치하고 응답이 현재 검사를 통과한 청크를 재사용합니다. 기존 파일명 기반 캐시는 첫 실행에서 새 요청이 발생할 수 있습니다. 결과 보고서의 `cache_hits`는 재사용 건수이고 비용 추정에는 이번 실행의 새 응답 사용량이 들어갑니다.
- 캐시 회귀 테스트는 합성 음성과 모의 Vertex 응답을 사용합니다. 실제 FFmpeg를 거치는 CLI 사례는 FFmpeg가 `PATH` 또는 `STTP_FFMPEG_DIR`에 있을 때 함께 실행됩니다.
- **주의**: 개인 녹음·전사본·`vertex.json` 인증정보는 절대 커밋하지 마세요.
