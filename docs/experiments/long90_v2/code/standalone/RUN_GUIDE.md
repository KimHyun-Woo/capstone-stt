# `long90` 단독 실행 · 버그 수정 가이드 (웹 통합 전 테스트용)

그저께 통합 코드(`web-service/.venv`, `speech2text-v2`, `stt-assets`, `gcloud` ADC)가 이미 설치된 PC에서 **웹 UI 없이 자기 녹음본(`.m4a`/`.wav`/`.mp3`)으로 `long90_v3`를 바로 돌리고 디버깅**하기 위한 가이드입니다.

---

## 1. 3줄 빠른 실행 (Windows PowerShell 기준)

```powershell
# 1) 브랜치 전환
git fetch origin
git checkout exp/gemini-long90-v2

# 2) 0원 단위·모의 테스트 (가드 + 반분할 + SAFETY 재시도 + CLI dry-run)
.\web-service\.venv\Scripts\python.exe docs\experiments\long90_v2\code\standalone\test_long90_guards_standalone.py
.\web-service\.venv\Scripts\python.exe docs\experiments\long90_v2\code\standalone\test_long90_engine.py

# 3) 자기 녹음본 사전 점검 (0원, 청크 수·예상 비용 먼저 확인)
.\web-service\.venv\Scripts\python.exe docs\experiments\long90_v2\code\standalone\run_long90.py --audio C:\path\to\my_recording.m4a --dry-run

# 4) 실제 실행 (2026-12-03 단가 기준 분당 약 4원, 청크별 캐시로 재실행 시 0원)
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
| `--timeout` | `45` | 청크당 HTTP 타임아웃(초) 조정 |
| `--workers` | `6` | 병렬 동시 호출 수 조정 (테일 지연 원인 분리) |
| `--safety-half-retries` | `1` | `prompt_blocked:SAFETY` 걸린 45초 절반에 대한 추가 재시도 횟수 |

### 코드 수정 포인트
- **가드·반복압축·공백슬롯**: `long90_guards_standalone.py` (`dedup_whisper_repetitions`, `validate_and_guard_segments_v3`, `insert_gap_slots`)
- **프롬프트·청킹·반분할·`SAFETY` 복구**: `long90_engine.py` (`SYSTEM_PROMPT_V2`, `SYSTEM_PROMPT_V3_GAP`, `call_gemini_chunk`, `process_chunk_with_recovery`)

---

## 3. 출력 위치 및 보안 주의
- 모든 실행 결과와 캐시는 `docs/experiments/long90_v2/runs/<파일명>/`에 저장되며 `.gitignore`로 Git 추적이 차단되어 있습니다.
  - `long90_compare.txt`: Whisper(`LOCAL`) vs `LONG90` 타임스탬프 1:1 대조표
  - `long90_transcript.txt`: 최종 전사 텍스트
  - `long90_result.json`: 타임스탬프 정렬 JSON
  - `long90_report.json`: 지연·비용·`safety_blocks`·거절률 수치 리포트
- **주의**: 개인 녹음·전사본·`vertex.json` 인증정보는 절대 커밋하지 마세요.
