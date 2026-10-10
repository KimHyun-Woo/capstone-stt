# 통합 변경 기록 (integration/midterm)

아래는 병합 내역, 새로 추가한 파일, 그리고 팀원 코드를 고친 곳(파일·이유)이다. 팀원 코드 수정은 동작·요청에 필요한 만큼만 했다.

## 병합

| 순서 | 병합 | 방식 | 충돌 |
|---|---|---|---|
| 1 | `origin/stt-confidence` (033dd3d) → `integration/midterm` (main a12a309 기준) | `--no-ff` | 없음 (speech2text/ 신규 파일만) |
| 2 | `origin/feat/desktop-app-integration` (66872b6) → `integration/midterm` | `--no-ff` | 텍스트 충돌 없음. **계약 충돌 있음** (아래) |

## 계약 충돌 처리

10/10 사용자 결정("교체 비용이 적은 쪽으로")에 따라 **교정 파트를 앱 계약에 맞췄다** (앱은 Kotlin DTO·테스트·문서가 모두 새 형식이라 되돌리는 비용이 큼).

| 파일 | 변경 | 이유 |
|---|---|---|
| `correction/main.py` | `payload.targets[{segment, context_before[], context_after[]}]` + `payload.terms` 수용 (문맥 배열은 이어붙여 문자열로, terms는 --glossary 용어와 합침). 이전 `segments` 형식도 계속 허용. 모든 오류에 Boolean `retryable` | 앱 계약과 일치 |
| `correction/tests/test_main.py` | 새 계약 예시 기준으로 갱신, 이전 형식·retryable 테스트 추가 (20/20 통과) | 병합 후 9개 실패하던 테스트 |
| `correction/README.md` | 요청 형식, 오류 코드별 retryable 표 | 문서 갱신 |

## 처음 보고한 충돌 (위에서 해결)

| 파일 | 내용 | 이유 |
|---|---|---|
| `docs/integration/integration-examples/03·04·09·10`, `team-integration-handoff.md` | app 브랜치가 correct 요청을 `targets`/`terms`, 오류에 `retryable` 추가로 변경 → `correction/tests` 18개 중 9개 실패 | 계약(로직) 충돌. 어느 쪽을 기준으로 할지 팀 결정 필요 |

## 추가한 파일 (전부 `midterm_eval/` 아래)

| 파일 | 이유 | 요약 |
|---|---|---|
| `adapters/contract.py` | STT 출력이 계약 형식이 아니고 merge가 없음, 앱 correct 요청 형식이 교정 실행체와 다름 | STT JSON → transcribe 응답, 앱 correct 요청 → correction/main.py 요청, 계약 규칙 병합 대역 |
| `adapters/test_contract.py` | 어댑터 검증 | 모델 없이 형식·변환·병합 규칙 확인 (가짜 STT 출력 사용) |
| `scripts/pipeline.py` | 2단계 스모크 테스트 | WAV 1개를 STT → 변환 → 교정 → 병합까지 프로세스 단위로 실행, 단계별 출력 저장 |
| `.gitignore` 추가 항목 | AI Hub 데이터 재배포 금지 | `midterm_eval/data/` 제외 |
| `scripts/normalize.py`, `prepare_dataset.py`, `run_eval.py` | 4~5단계 | 정규화, 클립 생성·샘플링, 측정 (STT는 팀 함수를 import해 모델 1회 로딩) |
| `scripts/build_results.py`, `make_charts.py`, `export_numbers.py` | 6~7단계 | 수식 기반 결과 시트, 차트, 발표용 숫자 추출 |
| `scripts/make_deck.js`, `number_check.py` | 8단계 | PPT·발표자 메모 생성, 숫자 대조표 |
| `deliverables/`, `charts/` | 산출물 | 측정 전 초안 (TBD 포함) |

## 지시서 개정 반영 (데이터셋: AI Hub 71314)

| 파일 | 변경 |
|---|---|
| `scripts/prepare_dataset.py` | 71314 라벨 파서(utterance start/end, original_form, term, environment, hangeulToNumber), 비식별·1초 미만 발화 제외 + 개수 기록, 도메인×잡음 층화 + 전문용어 클립 30% 이상, `--inspect`는 원문 없이 구조·집계만 출력 |
| `scripts/normalize.py` | 숫자→한글 수사(hangeulToNumber 우선, 한자어/고유어 단위), 비식별 토큰 패턴 |
| `scripts/run_eval.py` | 전문용어 정확도(교정 전/후), 도메인·잡음 조건 기록 |
| `scripts/build_results.py` | 전문용어 정확도, 공식 기준 CER 11.14%·WER 25.14%(참고선), 잡음 조건별·도메인별 CER, AI Hub 출처 문구, `--share`(원문 없는 공유용) |
| `scripts/export_numbers.py`, `make_deck.js` | 슬라이드 3 출처 문구·데이터 설명, 슬라이드 4 전문용어 정확도·참고선, 사례는 짧게(60자) |
| `.gitignore` | 원문이 들어가는 `deliverables/results.xlsx`, `results/deck_numbers.json`, `data/prep_stats.json` 제외 (공유는 `results_share.xlsx`) |

## 평가 단위: 두 조건 (10/10 사용자 결정)

같은 방송 구간(기본 60초)을 두 가지로 잘라 같은 id로 측정한다.

| 조건 | 내용 |
|---|---|
| 넓게 (wide, 주 결과) | 구간을 통째로 (발화 사이 공백·배경음 포함). 비용·속도 계산에 사용 |
| 발화만 (utterance, 비교) | 같은 구간에서 1초 이상 발화만 이어 붙임 |

- `prepare_dataset.py`: `--window-seconds`, `--max-gap` (비식별 발화·긴 공백에서 구간을 끊음), 조건별 매니페스트 `samples_wide.csv`/`samples_utterance.csv`
- `run_eval.py`: `--condition`, 결과 `raw_wide.jsonl`/`raw_utterance.jsonl`
- `build_results.py`: 샘플 시트 2개, 요약 B열(넓게)·C열(발화만)
- 발표 자료: 슬라이드 3 데이터 설명, 슬라이드 4 하단에 발화만 조건 비교

## 앱 실제 모델 연결 (10/10 사용자 요청)

앱을 그냥 실행하면 저장소의 `.venv-eval` 파이썬을 자동으로 찾아 실제 STT·교정을 부른다. 못 찾으면(팀원 PC 등) 기존 Mock으로 켜진다. `CAPSTONE_PIPELINE=mock`으로 강제 Mock 가능.

| 파일 | 변경 | 이유 |
|---|---|---|
| `midterm_eval/adapters/b_worker.py` (신규) | 앱 계약 v1.0의 transcribe·merge 실행체. speech2text/main.py를 그대로 불러 출력만 계약 형식으로 변환, 오류는 retryable 포함 구조화 | STT 파트에 앱 연동 진입점이 없음 |
| `midterm_eval/adapters/test_b_worker.py` (신규) | 계약 예시 01/02, 05→06, 07→08 일치, 오류·프로세스 규칙 테스트 | |
| `midterm_eval/adapters/contract.py` | merge 구분자 옵션 (앱은 줄바꿈, 계약 예시 06과 동일) | |
| `app/.../di/RealPipelineConfig.kt` (신규) | 저장소·가상환경 자동 탐지 (환경 변수로 덮어쓰기) → 실행 명령(파이썬·작업 폴더·제한 시간·용어 파일) | |
| `app/.../di/DesktopAppContainer.kt` | 설정이 있으면 기존 `SubprocessPipeline`(앱 담당이 구현해 둔 어댑터)을 사용, 없으면 기존 Mock. 모듈 stderr를 콘솔에 출력 | 연결 코드는 있었지만 조립되지 않았음 |
| `app/.../TranscriptionScreen.kt`, `MockAppContainer.kt`, `desktopApp/.../main.kt` | 화면·창 제목의 "Mock STT" 고정 문구를 모드에 따라 표시 | 실제 모드에서도 Mock으로 표시되던 문제 |
| `app/.../jvmTest/RealPipelineConfigTest.kt` (신규) | 설정 파싱 테스트 | |
| `midterm_eval/scripts/run_app_real.ps1` (신규) | 실제 모드 실행 스크립트 | |

**앱 담당 팀원 확인 필요**: Kotlin 변경은 이 작업 환경에서 빌드하지 못했다 (Android·Maven 저장소 차단). PC에서 `app\scripts\desktop.ps1 -Verify`로 컴파일·테스트 확인.

## GPU 정밀도 옵션 (GTX 1060 3GB 대응)

| 파일 | 변경 |
|---|---|
| `midterm_eval/adapters/stt_runner.py` (신규) | 팀 STT 함수를 모델 1회 로딩으로 실행. 정밀도 auto: VRAM 6GB 미만 GPU면 float16 (팀 기본 float32 모델 약 3.2GB가 3GB VRAM에 안 들어감) |
| `scripts/run_eval.py` | 위 실행기 사용, `--stt-dtype`, 환경 기록에 실제 정밀도 |
| `adapters/b_worker.py` | 앱에서도 같은 실행기 사용 (GPU PC에서 앱 실행 가능) |

## 원클릭 설치 · 앱 진행률 · 교정 지시문 편집 (10/10 밤, 사용자 요청)

측정 PC가 팀원 RTX 4060으로 바뀜 (사용자 결정). 팀원 PC에 아무것도 없다는 전제로 설치를 자동화하고, 앱 요청 2건을 반영.

| 파일 | 변경 | 이유 |
|---|---|---|
| `setup.bat`, `run_app.bat` (신규, 저장소 맨 위) | 더블클릭 설치 / 앱 실행 (올라마 자동 시작) | 원클릭 |
| `midterm_eval/scripts/setup_pc.ps1` (신규) | 설치 여부 확인 → 없는 것만 winget 설치 → venv·GPU별 torch(cu128/cu126/cpu) → 모델 → 지시문 기본값 → 스모크 테스트 → 체크리스트. 노트북에서 전 단계 통과 | 원클릭 |
| `midterm_eval/HANDOFF.md`, `midterm-eval-plan.md` (신규) | 팀원 인계 문서, 작업 지시서 사본 | 진행 상황 인계 |
| `midterm_eval/adapters/stt_runner.py`, `b_worker.py` | 조각마다 stderr에 `@@progress {"stage","done","total"}` | 앱 진행률 |
| `correction/main.py` | 구간마다 `@@progress`, `--prompt-file`(없거나 비면 기본), 편집 지시문은 config_version `prompt-custom-<해시8>` | 앱 진행률, 지시문 편집 |
| `correction/correction.py` | **코드 안의 지시문(SYSTEM_PROMPT) 삭제** → `correction/prompts/default.txt`에서 읽음 (내용은 prompt-v3 그대로). `correct(..., system_prompt=None)` | 사용자 요청: 지시문은 앱에서 편집 |
| `correction/tests/test_main.py` | 지시문 파일·편집 지시문·버전 테스트 3개 (23/23 통과) | |
| `app/core/.../ProcessingEstimate.kt` (신규) | 단계별 진행·남은 시간 계산(처음엔 PC 속도 기록, 조각이 끝나면 실측 속도), 실행 후 속도 기록 갱신 | 예상·남은 시간 |
| `app/core/.../CorrectionPromptStore.kt` (신규) | 지시문 저장소 인터페이스 | 지시문 편집 |
| `app/.../ProcessRunner.kt` | stderr를 줄 단위로도 전달 (보관 로그는 그대로) | 진행률 수신 |
| `app/.../ProgressLine.kt`, `JsonSpeedProfileStore.kt`, `FileCorrectionPromptStore.kt` (신규) | 진행률 줄 해석, PC 속도 기록(`speed_profile.json`), 지시문 사본(`correction_prompt.txt`, 처음엔 기본 지시문 복사) | |
| `app/.../RealPipelineConfig.kt`, `DesktopAppContainer.kt` | 교정 명령에 `--prompt-file`, 진행률·속도 기록·지시문 저장소 연결. 속도 기본값: CPU = 노트북 파일럿 실측(STT 4.5배·교정 0.6배), NVIDIA = 추정(0.4·0.15, 첫 실행 후 실측으로 대체) | |
| `app/.../TranscriptionViewModel.kt`, `TranscriptionUiState.kt`, `TranscriptionScreen.kt`, `App.kt` | 예상 처리 시간, 진행 막대(%)·단계 n/m·경과·남은 시간, 끝나면 걸린 시간. 툴바 [교정 지시문] 편집 창(모두 지우기·기본값 넣기·저장) | 사용자 요청 |
| `app/.../ProcessingProgressTest.kt`, `PromptEditorTest.kt` (신규), `FixtureWorker.kt` | 진행률·속도·지시문 테스트 10개. 앱 jvmTest 21개 클래스 전부 통과 | |
| `.gitignore` | `setup.log` | |

측정(`run_eval.py`)은 기본 지시문 파일을 쓰므로 앱에서 지시문을 바꿔도 측정 결과는 영향 없음.
