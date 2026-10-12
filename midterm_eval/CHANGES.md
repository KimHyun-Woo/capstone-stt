# 통합 변경 기록 (integration/midterm)

## 조사·추임새·공백과 CER 해석 수정 (2026-10-12)

- 사용자 원문 검토 의견을 반영해 CER 증가를 중요한 내용 손실로 확정하는 표현을 수정. 자동 분류의 내용 표현 31자 해석은 채택하지 않으며 조사·추임새 비중은 미확정으로 표시.
- 3장 정규화·오류 범위, 7장 공백 관련 오류 637→648개 및 비중 29.1%→29.3%, 글자 일치와 의미 보존·가독성 구분을 반영. 발표 대본과 예상 질문도 갱신.
- 공유용 Excel `CER 분석`에 공백 삭제·삽입·대체 집계와 합계·비중 수식 추가. 기존 7개 시트의 값·수식은 변경 없음 확인.
- 열린 기존 PPT는 유지하고 `deliverables/midterm_CER_revised.pptx` 저장. 원본 템플릿, 9장과 목표 600초 시간 배분 유지. 측정 재실행이나 교정 파이프라인 변경은 하지 않음.

## CER 계산·오류 분해 통계 추가 (2026-10-12)

- `prepare_cer_analysis.py`, `add_cer_sheet.mjs`, `cer_statistics.json`: 기존 측정의 글자 오류를 대체·삭제·삽입으로 재정렬하여 집계값만 공유용 Excel에 추가. 기존 값과 수식 유지 확인.
- 템플릿 3장 정의·4장 계산과 분모·7장 실제 오류 분해 표 및 c0001 누락 증가 사례 추가. 확인된 현상과 원인 가설을 구분. PPT 이름은 열린 기존 파일을 보존하도록 `midterm_CER.pptx` 사용.
- 오류 분해 표는 네이티브 표와 산술 검증 계약으로 작성. 대본을 갱신하고 600초 시간 배분·9장 구성 유지. 숫자 대조는 공유용 Excel의 새 CER 분석 셀까지 검증.

## 원본 템플릿 복원·10분 발표 대본 (2026-10-12)

- 원본을 `templates/midterm_reference.pptx`에 보관하고 `make_deck_template.mjs`로 직접 편집. 이전 디자인 재구성 경로는 이번 발표의 재생성에서 제외.
- 계획·완료·진행 중·미착수 5열 진행표, 데이터·지표·비용 3영역, 6개 속도·메모리 칸, 비용·월 비용 배치, 원본 일정선 유지. 템플릿의 PNG 차트 자리에 기존 측정 그래프 삽입.
- `prepare_template_talk.py`, `deliverables/presentation_plan.json`: 600초 목표 시간 배분과 9장 순서의 대본·예상 질문·숫자 출처 준비. 대본을 PPT 발표자 메모에도 삽입. 실제 낭독 시간은 미측정.
- `number_check.py`, `verify_artifacts.py`: 발표 시간 배분과 팀 이름 분류, 템플릿 PNG 포함·5열 표·PPT 메모 대본·계획 시간 합계 검증 추가. 기존 평가와 Excel은 변경하지 않음.
- 이전 PPT·메모 및 검증 자료는 로컬 전용 `results/runs/template_revision/`에 보존.

## 직접 녹음 앱 시연 반영 (2026-10-11)

- 사용자 Test01.wav의 저장 JSON과 검토 완료 화면을 확인하고 전후 TXT·시연 집계·설명 자료를 `deliverables/demo/`에 보관. 바탕화면의 기존 TXT는 보존.
- PPT 앱 시연 화면과 수정 가능한 교정 비교 표, 미교정 사례, 다음 단계(발표 연습) 및 발표자 메모 갱신. 기존 AI Hub 평가 숫자는 변경하지 않음.
- ‘실시간 개수’ 미교정은 교정 대상 선별의 한계 사례로 기록. 단일 녹음 관찰이며 용어 입력의 통제된 효과 측정으로 주장하지 않음.
- `export_demo.py` 추가, `verify_artifacts.py`에 직접 녹음 시연 집계·TXT·원본 PNG 포함 확인 추가. `make_deck_artifact.mjs` 검증 기록 이름을 재실행마다 새 이름으로 생성하도록 수정.
- HANDOFF·PROGRESS·ARTIFACTS 최신 상태 갱신. PowerPoint 실제 재생·발표 연습은 사용자 확인 단계로 남음.

## GPU 실측 산출물 반영 (2026-10-11)

- 두 조건 각 46개 실측으로 로컬/공유 Excel·차트 4개·PPT 9장·발표 메모·숫자 대조표 갱신. 앱 실제 연결 완료와 전체 CER 개선 미확인, 전문용어 적중률 상승을 반영.
- `artifact_plan.py`, `build_results_artifact.mjs`, `make_deck_artifact.mjs`, `verify_artifacts.py`: 제공된 Artifact Tool로 시트/수정 가능한 PPT 표·차트 생성, 원시 집계·차트 출처 검증. 실행 순서는 `ARTIFACTS.md`.
- 시트: 조건별 로딩/워밍업 출처 분리, 비교 조건 CER 변화 수식 수정, 범위 제한 수식, 교정 중 GPU 사용량은 장치 전체라고 명시. 교정 실패 구간·총 처리 시간 행 추가.
- 비용: 초기 노트북 65W 대신 PC 전체 250W 가정. 사용자가 600W는 파워서플라이 정격이라고 확인했으며 실제 소비전력으로 사용하지 않음. 공개 공식 확인 단가만 비용 차트 표시, 환율·전기요금은 시나리오 값.
- `export_numbers.py`: CER/변화를 두 자리로 표시, 발표 JSON에 정답·STT·교정 원문을 넣지 않고 사례 지표만 출력.
- `make_charts.py`: Windows 맑은 고딕, CER 두 자리, 공식 확인 비용만 표시, 입력 소비전력으로 각주 생성.
- `number_check.py`: 출처 셀 주소와 측정 장비 설정을 명시적으로 분류, 사용하지 않는 TBD를 발표 항목으로 집계하지 않음.
- 발표 숫자 35개 불일치 0·TBD 0·미분류 0, 네이티브 차트 9개 데이터 점 일치, 두 시트 수식 오류 0. PPT 9장 렌더 검토 및 구조·글꼴·재열기 검증 통과.
- 원문/개인용 시트와 임시 파일은 로컬 전용. 커밋·push·외부 전달 없음.

## RTX 4060 Ti 측정 준비 (2026-10-10)

- `scripts/run_eval.py`: 교정에 전달하는 `--glossary` 용어 목록을 채점용 라벨 용어와 분리. 이전에는 첫 클립 채점 후 `terms`가 덮어써져 다음 클립 교정에 이전 클립의 정답 용어가 들어갔음. 기본 측정은 모든 클립에 빈 교정 용어 목록을 유지하고, 라벨 용어는 전문용어 정확도 계산에만 사용.
- `scripts/test_run_eval.py`: 두 클립을 연속 처리하는 회귀 테스트 추가. `--glossary` 유무 두 경우 모두 교정 입력 유지 및 라벨 용어 채점 기록 보존 검증 통과.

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
