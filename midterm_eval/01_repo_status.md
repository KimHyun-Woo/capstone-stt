# 1단계 — 저장소 현황 (2026-10-10 기준)

저장소: `KimHyun-Woo/capstone-stt` (private), 기본 브랜치 `main`

## 1. 브랜치와 병합 상태

| 브랜치 | 최근 커밋 | 작성자 | 날짜 (KST) | main 병합 |
|---|---|---|---|---|
| `main` | a12a309 교정 파트 첫 버전과 팀 공통 문서 추가 | KimHyun-Woo | 10-05 21:38 | — |
| `stt-confidence` | 033dd3d Inital stt stage implemented (외 3개) | SeowooKang | 10-09 00:27 | **미병합** |
| `feat/desktop-app-integration` | 66872b6 Desktop Mock MVP와 앱 연동 계약 추가 | yshoon1008 | 10-06 17:44 | **미병합** |

- 두 브랜치 모두 a12a309(main)에서 갈라졌고, main은 그 뒤로 변경이 없음
- PR: 열린 것·닫힌 것 모두 **0개** (GitHub API 확인)
- STT 업로드(10-09) 커밋 033dd3d는 `stt-confidence`에만 있음

**결론: 병합되지 않은 상태 → 3단계(병합/수리) 진행.** 로컬 `integration/midterm`에 두 브랜치를 `--no-ff`로 병합했을 때 **텍스트 충돌은 없었음**. 하지만 아래 4절의 **계약 충돌**이 있음.

## 2. 파트 위치·의존성·진입점

| 파트 | 위치 | 언어/런타임 | 의존성 | 진입점 |
|---|---|---|---|---|
| 앱 | `app/` (app 브랜치) | Kotlin Compose Multiplatform, Desktop JVM | Gradle (`app/gradle/libs.versions.toml`) | `.\scripts\desktop.ps1`, `gradlew :app:desktopApp:run` |
| STT | `speech2text/` (stt 브랜치). README 표에는 `stt/`로 적혀 있음 | Python 3.13 | `speech2text/requirements.txt` (torch 2.11.0, transformers 5.17.0, silero-vad 6.2.3 등) | `python main.py input.wav --language ko` |
| 교정 | `correction/` (main) | Python 3.14 + 올라마 | `correction/requirements.txt` (openai 3.24.0), 올라마 `gemma4-e4b-q4` (Gemma 4 E4B Q4_0, 약 4.6GB) | `python main.py [--glossary 용어.txt] < req.json` |

- STT: Whisper large-v3-turbo, beam 3, float32. CUDA 없으면 CPU. VAD(silero)로 최대 15초 구간 분할
- 교정: 검토 구간마다 LLM 1회 호출, temperature 0, 프롬프트 v3. README 측정치: i5-1135G7 CPU에서 구간당 약 3초, 메모리 약 5.6GB
- 앱: 기본 실행은 **Mock** (`DesktopAppContainer`가 `JsonMockTranscriptionService`/`MockCorrectionService`/`MockTranscriptMergeService` 사용). subprocess 어댑터(`SubprocessPipeline`)는 구현·fixture 테스트됐지만 Desktop 조립에 아직 연결 안 됨
- 평가 도구: `correction/evaluate.py`(세 조건 CER), `correction/cer.py`(공백·문장부호 제거 CER)

## 3. 파트 간 데이터 흐름 (계약 v1.0)

앱 → B `transcribe` → (review.required 구간만) C `correct` → B `merge` → 앱. 모든 호출은 프로세스 1회 실행, stdin JSON 1개 → stdout JSON 1개, 로그는 stderr.

## 4. 인터페이스 불일치 목록 (핵심)

| # | 구간 | 내용 | 영향 | 처리 |
|---|---|---|---|---|
| 1 | STT ↔ 계약 | STT는 **단독 CLI**: WAV 경로를 인자로 받고 자체 JSON 출력. stdin 요청·`schema_version`/`request_id`/`transcript_id`/`operation` 반사·`status`·`producer` 없음 (README에 "앱 subprocess 출력 변환 기능은 포함하지 않음"이라고 명시) | 앱이 그대로 호출 불가 | 평가용 어댑터 작성 (`adapters/contract.py`). 앱 연결용 래퍼는 STT 담당 결정 필요 |
| 2 | STT ↔ 계약 | 필드: `id`(int)→`segment_id`(str), `start/end`(초)→`start_ms/end_ms`, `text`→`original_text`, `nll`+`low_confidence`→`confidence{value,kind}`+`review{required,reasons}` | 형식 변환 필요 | 어댑터로 해결 (`s-{id}`, ms 반올림, kind=`whisper_mean_token_nll`) |
| 3 | STT | **`merge` operation 없음** | 앱의 병합 단계 불가 | 평가용 병합 대역 작성 (계약 05→06 규칙). 실제 구현은 STT 담당 |
| 4 | STT | 실패 시 **종료 코드 1 + stderr**. 계약은 구조화된 오류 `status:"error"` + 종료 코드 0 | 앱이 오류를 "프로세스 실패"로만 인식 | 어댑터 래퍼에서 처리 가능 (미작성, 결정 필요) |
| 5 | STT 저신뢰 기준 | `low_confidence` = 파일 안에서 NLL 상위 **ceil(N/2)개** (상대 순위, 임계값 아님) | ① 항상 약 50% 구간이 검토 대상 → 하이브리드 비용 절감률이 구조적으로 약 50%로 고정됨 ② **구간이 1개인 짧은 클립은 항상 검토 대상(100%)** | 평가 단위 결정 필요(아래 ⏸). 어댑터에 절대 임계값 옵션(`--nll-threshold`) 추가해 민감도 분석 가능 |
| 6 | 앱 ↔ 교정 | 앱 브랜치가 correct 요청을 **`targets[{segment, context_before[], context_after[]}]` + `terms`**로 바꿈. `correction/main.py`는 **`segments[]` + 문자열 `context_before/after`**, 용어는 `--glossary` 파일 | 실제 연결 시 교정이 `INVALID_REQUEST` 반환 | 평가용 변환 어댑터 작성. **계약 확정은 팀 결정** |
| 7 | 앱 ↔ 교정 | 앱은 오류에 `retryable`(Boolean)이 **필수**, 없으면 거부. `correction/main.py` 오류 응답에 `retryable` 없음 | 교정 오류가 프로토콜 오류로 처리됨 | 팀 결정 (교정 쪽 수정이 간단) |
| 8 | 병합 부작용 | app 브랜치가 공용 `docs/integration/integration-examples/03·04·09·10`을 새 형식으로 바꿈 → `correction/tests` **18개 중 9개 실패** (main에서는 18/18 통과) | 병합 후 교정 테스트 깨짐 | **로직(계약) 충돌로 판단 → 해결하지 않고 보고** |
| 9 | Python 버전 | STT 3.13 / 교정 3.14 (README) | 파트별 venv 따로 필요 | 문제 없음 (앱도 파트별 실행) |
| 10 | 앱 실행 환경 | Windows 전용 경로·스크립트(`%LOCALAPPDATA%`, `desktop.ps1`, COM 파일 대화상자) | 이 Linux 컨테이너에서 앱 GUI 실행 불가 | 앱 화면은 팀이 Windows에서 캡처 |

## 5. 이 컨테이너의 제약 (작업 시점)

- 네트워크 정책이 `huggingface.co`(Whisper 가중치), `ollama.com`/`registry.ollama.ai`(Gemma), `download.pytorch.org`, `aihub.or.kr`을 **차단(403)**. PyPI·GitHub는 허용
- 하드웨어: CPU 4코어, RAM 15GB, GPU 없음
- → **실제 Whisper/Gemma 실행(스모크 테스트·측정)은 현재 불가**. 어댑터는 모델 없는 형식 테스트(`adapters/test_contract.py`, 5/5 통과)로만 검증

## 6. 예상 작업량

| 작업 | 규모 | 상태 |
|---|---|---|
| 평가용 어댑터(STT→계약, 앱 요청→교정 형식, 병합 대역) | 소 | 완료 |
| 스모크 테스트 | 소 (모델만 있으면 `scripts/pipeline.py` 1회 실행) | 네트워크 대기 |
| 계약 충돌(#6·7·8) 정리 | 중 — 팀 합의 필요 | ⏸ 결정 대기 |
| STT subprocess 래퍼 + merge 구현 (앱 실제 연결용) | 중 — STT 담당 | 범위 밖 (평가에는 어댑터로 충분) |
| 측정 스크립트·결과 시트·발표 자료 | 대 | 진행 |

## ⏸ 결정이 필요한 것

1. **계약 기준**: correct 요청은 앱 형식(`targets`/`terms`/`retryable`)과 교정 형식(`segments`/`--glossary`) 중 무엇으로 확정할지. 정해지면 한쪽을 고치거나 어댑터를 유지
2. **평가 단위**(#5 때문에 중요): 발화 단위 짧은 클립이면 구간이 1개라 항상 100% 검토 대상이 됨. 연속 발화를 약 60초 단위로 묶어(실제 강의 녹음과 가까움) 평가하는 것을 권장. `prepare_dataset.py --group-seconds`로 둘 다 지원
3. **네트워크 허용**: Whisper·Gemma를 이 컨테이너에서 돌리려면 환경 설정에서 `huggingface.co`, `*.hf.co`, `registry.ollama.ai`, `ollama.com` 허용 필요. 아니면 측정은 팀 PC에서 진행
