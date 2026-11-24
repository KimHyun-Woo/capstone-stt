# 하이브리드 한 바퀴 첫 실제 실행 결과 (2026-11-23)

녹음 1개로 `받아쓰기 → Gemini 위험 위치 판별 → 구간 고르기 → CLOVA 재전사 → 합치기`를 끝까지 실행한 결과입니다.
숫자만 정리했습니다. 결과 JSON(`var/run1.json`)에는 AI Hub 전사 글자가 들어 있어서 저장소에 올리지 않습니다.

## 조건

| 항목 | 값 |
|---|---|
| 녹음 | AI Hub 71314 Validation `C221111` (시사, 약 37분) |
| 로컬 받아쓰기 | 서우 speech2text-v2 결과 (Whisper large-v3-turbo), 구간 174개 |
| 위험 위치 판별 | Vertex Gemini `gemini-3.8-flash` (API 키, global), 요청 22개 |
| 구간 점수 | `nll_word_llm`: Σ 글자별 (1−exp(−단어 NLL)) + λ×LLM 위험, λ = 3 |
| 예산 | 녹음 길이의 50% (15초 단위 147개 중 73개) |
| 재전사 | CLOVA Speech 장문 인식 (베이직 도메인), 구간마다 sync 호출 |
| 정답 | 같은 번호의 라벨 `utterance[].form` 311개를 시간순으로 이음 |
| 정확도 | 글자 오류율(CER). 소문자화, 글자·숫자만 남기고 레벤슈타인 거리 / 정답 글자 수 |

## 결과

| | 글자 오류율 | 오류 수 | CLOVA 비용(추정) |
|---|---|---|---|
| 로컬만 | 9.82% | 1,356 | 0원 |
| 한 바퀴 (예산 50%) | **8.78%** | 1,212 | 약 365원 |
| (참고) 전 구간 CLOVA | 측정 안 함 | | 약 735원 |

- 정답 13,806자 기준. 오류가 11% 줄었습니다.
- CLOVA로 보낸 73개 구간은 모두 성공(재시도 0, 빈 결과 0). 최종 174개 중 101개 로컬, 73개 CLOVA.
- 비용은 15초 단위 올림, 15초당 5원, VAT 별도로 계산한 추정입니다.

## Gemini 사용량

| 항목 | 값 |
|---|---|
| 입력 토큰 | 51,510 |
| 출력 토큰 | 8,102 |
| 생각(thinking) 토큰 | 83,061 (전체의 58%) |
| 합계 | 142,673 |
| 걸린 시간 | 약 12분 |
| 위험 위치를 표시한 구간 | 174개 중 62개 |
| 범위를 벗어난 위치(보정) | 0개 |

처음 실행은 출력 토큰 상한 4,096에 걸려 실패했습니다(생각 토큰이 상한을 다 씀). `--llm-max-output-tokens 16384`로 해결했습니다.

## 앞 17분 부분 비교 (참고)

무료 도메인으로 앞쪽 80개 구간(약 17분, 정답 6,259자)은 전부 CLOVA로도 받아 두었습니다. 구간별 합 기준입니다.

| 방법 | 글자 오류율 |
|---|---|
| 로컬만 | 9.73% |
| 전부 CLOVA | 8.72% |
| NLL만으로 예산 50% 고르기 | 9.59% |
| 무작위 50% (20회 평균) | 9.23% |
| 정답을 보고 고른 상한 50% | 7.88% |

- 80개 중 CLOVA가 나은 구간 39 · 같음 17 · 로컬이 나은 구간 24.
- NLL만으로 고르면 무작위와 비슷했습니다. Gemini 판별을 더한 전체 실행에서 효과가 보였지만 녹음 1개라 확정은 아닙니다.

## 다음 시험

1. CLOVA 결과를 받은 뒤 로컬/CLOVA 중 나은 쪽을 고르기 (상한 7.9%, CLOVA 추가 비용 없음)
2. `stt_service.hybrid_eval`로 녹음 여러 개에서 λ·예산·프롬프트 비교
3. Gemini 생각 토큰 줄이기 (시간·비용)

## 재현

```powershell
cd web-service
$env:PYTHONPATH="src"
$a = (Get-ChildItem C:\aihub\71314\Validation\01.원천데이터 -Recurse -Filter "C221111.*" | Select-Object -First 1).FullName
# 1) 연습 실행: Gemini만 호출, CLOVA 없음
.venv\Scripts\python -m stt_service.hybrid --audio $a --transcript var\samples\C221111.json --gemini var\vertex.json --budget 0.5 --ffmpeg var\tools\ffmpeg.exe --llm-max-output-tokens 16384 --dry-run --out var\run1-dry.json
# 2) 실제 실행: 저장한 Gemini 결과 재사용, CLOVA 호출
.venv\Scripts\python -m stt_service.hybrid --audio $a --transcript var\samples\C221111.json --llm-from var\run1-dry.json --clova var\clova-basic.json --budget 0.5 --ffmpeg var\tools\ffmpeg.exe --out var\run1.json
```

키는 `var/clova-basic.json`(`key`), `var/vertex.json`(`api_key`)에 두며 `var/`는 git에 올라가지 않습니다.
