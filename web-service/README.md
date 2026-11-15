# Capstone STT 웹 서비스

파일을 접수하고 별도 워커에서 전사한 뒤 저장된 결과를 조회하는 **FastAPI + Jinja2 + SQLite** 서비스입니다. 웹 업로드와 `/docs`는 같은 API를 사용합니다. 현재 실행 단위는 **한 PC·워커 1개·동시 전사 1건**이며 주소는 loopback으로 제한합니다.

| 모드 | 하는 일 | 검증 상태 |
| --- | --- | --- |
| **Mock** · 기본 | 가짜 전사·구간 재처리 결과로 접수·대기·완료·TXT 흐름 시험 | API·영속성·브라우저 검증 완료. 음성 인식 아님 |
| **LOCAL / v1** | FFmpeg 정규화 → 팀 Whisper → 원문·구간·NLL 보존, 선택적으로 LLM 위험 위치 판별 | 어댑터·추론 대역 검증 완료. 실제 GPU 품질·속도·VRAM은 별도 검증 |

로컬 LLM은 의심 위치·위험도 판별까지 연결했습니다. 문장 교정·클라우드 재전사·실제 외부 비용 계산은 후속 범위입니다. 외부 LLM은 Vertex Gemini 어댑터를 연결했으며 실제 인증·크레딧 적용·모델 호출은 별도 검증 대상입니다. 외부 STT API를 호출하지 않습니다. LAN 접속은 후속 목표이며 현재 실행 도구로 공개하지 않습니다.

## 1. Windows 빠른 시작

**Windows 10/11 x64**, 로컬 디스크에 받은 저장소, 최초 설치용 인터넷이 필요합니다. Mock은 Python·uv·FFmpeg·모델을 미리 설치할 필요가 없습니다.

```powershell
# 저장소 루트에서
cd web-service
.\setup.bat
.\run.bat
```

탐색기에서는 이 폴더의 `setup.bat`를 한 번 실행한 뒤 `run.bat`를 더블클릭합니다. **저장소 루트의 기존 배치 파일은 Desktop용**입니다.

- **최초 설정**: `1 Mock` 선택. uv 0.11.28, CPython 3.13.13, `uv.lock`의 웹 의존성, FFmpeg/ffprobe 9.0.2를 준비합니다. `.venv/`와 `var/`를 사용하며 시스템 PATH·레지스트리를 바꾸지 않습니다. 관리자 권한은 필요하지 않습니다.
- **실행**: API·워커가 준비되면 기본 브라우저가 열립니다. 기본 주소는 **http://127.0.0.1:8000**. 같은 앱을 다시 실행하면 기존 주소를 열며 중복 프로세스를 만들지 않습니다.
- **확인**: 짧은 음성 선택 → **전사 시작** → 상태 확인 → 완료 후 **TXT 저장**. `/settings`에서 서버 설정, `/jobs/{id}`에서 저장된 결과를 확인합니다.
- **종료**: `stop.bat`, 실행 창의 Ctrl+C, 실행 창 닫기. 브라우저만 닫으면 서버는 유지됩니다. 실행 도구가 만든 API·워커·소속 추론 프로세스만 종료합니다.

종료 당시 처리 중인 작업은 다음 워커 시작 시 `WORKER_INTERRUPTED`로 복구합니다. 자동 재시도하지 않으며 새로 제출해야 합니다. **대기 작업과 완료 결과는 유지**됩니다. 수동 워커의 Ctrl+C는 현재 작업을 마친 뒤 종료하지만, 원클릭 실행 도구의 종료는 진행 중 작업도 중단합니다.

기존 30분 예제로 설정한 PC는 업데이트 후 `setup.bat`를 다시 실행하면 180분으로 갱신됩니다. 대기 작업의 실행체 설정과 달라지면 갱신을 차단하므로 먼저 기존 설정으로 대기 작업을 완료합니다. 직접 지정한 다른 길이 제한은 유지하며 실제 화면에는 해당 제한과 서비스 상한 중 작은 값을 표시합니다.

다른 PC에서는 새로 설치합니다. 업데이트·폴더 이동 후에는 앱을 종료하고 `setup.bat`를 다시 실행합니다. `.venv`·`var`를 PC 사이에 복사하지 않습니다.

### 설치·실행 옵션

아래 명령은 이 폴더에서 실행합니다.

```powershell
.\setup.bat -Mode mock -NoPrompt     # 질문 없이 Mock 설정
.\setup.bat -Port 8001               # 모드·경로는 기존 설정을 기본값으로 사용
.\run.bat --no-browser              # 브라우저 없이 실행
.\stop.bat
```

설치 다운로드의 URL·버전·SHA-256은 [`windows/tools.json`](windows/tools.json)에 고정하며 ZIP을 검사한 뒤 실행 파일만 추출합니다. uv는 [Astral 릴리스](https://github.com/astral-sh/uv/releases/tag/0.11.28), FFmpeg는 [Gyan 릴리스](https://github.com/GyanD/codexffmpeg/releases/tag/9.0.2)를 사용합니다. 실행 파일은 Git에 포함하지 않습니다.

최초 설치에는 인터넷이 필요합니다. 설치와 모델 준비 후 Mock·로컬 STT/Ollama는 원격 추론을 요구하지 않습니다. Vertex를 선택하면 인터넷과 Google Cloud 인증이 필요합니다. `/docs`의 Swagger UI는 기본 CDN을 사용하므로 화면 로딩에 인터넷이 필요할 수 있습니다. 고급 사용자의 `setup.bat -Offline`은 검증된 ZIP·Python·uv 의존성 캐시가 **이미 있는 경우만** 지원합니다. 캐시 경로는 `STT_SETUP_DOWNLOADS_DIR`, `UV_CACHE_DIR`, `UV_PYTHON_INSTALL_DIR`로 지정할 수 있습니다.

## 2. 실제 로컬 GPU 전사 준비

먼저 Mock을 확인합니다. 이후 다음을 별도로 준비하고 `setup.bat`에서 **2 로컬 GPU**를 선택합니다.

| 준비물 | 기준 |
| --- | --- |
| 추론 Python | Python 3.13, 팀 `speech2text/requirements.txt` 설치. 현재 torch 2.11.0·Transformers 5.17.0 기준 |
| GPU 환경 | 선택한 Python에서 `torch.cuda.is_available()`가 True. GPU 지원 torch와 호환 드라이버 필요 |
| 모델 | 로컬 Transformers Whisper 폴더. `config.json`, `preprocessor_config.json`, 가중치 필요. GGUF 형식 제외 |
| 팀 코드 | `midterm_eval/adapters/b_worker.py`, `stt_runner.py`, `contract.py`, `speech2text/main.py`가 있는 저장소 |

설정 창에 **기존 추론 Python 실행 파일·모델 폴더·팀 저장소 경로**를 입력합니다. 팀 저장소는 보통 현재 폴더의 상위 경로가 자동 제안됩니다. Conda 환경은 필요한 DLL 경로를 해당 자식 프로세스에만 추가합니다.

질문 없이 설정하려면 실제 경로로 바꿔 실행합니다.

```powershell
.\setup.bat -Mode local -NoPrompt -InferencePython 'C:\Path\To\Inference\python.exe' -ModelPath 'D:\Path\To\Whisper' -RepoRoot 'D:\Path\To\capstone-stt'
.\run.bat
```

**GPU 패키지·드라이버·모델은 자동 설치하지 않습니다.** 웹 `.venv`에 torch를 넣지 않습니다. 설정은 package import·버전·CUDA 인식·모델 폴더 구조까지만 확인하며, 모델 가중치를 로드하거나 전사 품질을 시험하지 않습니다. 실제 Python·모델 경로는 GPU PC에서 지정해야 합니다.

로컬 실행에는 Hugging Face offline 설정을 적용합니다. 현재 기본 dtype은 팀 실행체의 `auto`이며 Whisper int8을 구현한 상태는 아닙니다. 짧은 발화 WAV·M4A부터 제출해 `LOCAL` 표시·전사문·구간·오류·시간·VRAM을 확인합니다. [GPU 검증 순서](../docs/web-windows-gpu-validation.md)와 [실행체 계약](../docs/web-local-stt-adapter.md)을 따릅니다.

### 모드와 설정의 적용 시점

`setup.bat`의 모드는 **다음 실행의 기본 제공사**입니다. `run.bat`가 시작할 때 Mock/v1 기본값을 서버 설정에 반영합니다. 실행 중 웹에서 바꾼 제공사는 신규 작업부터 적용되지만 다음 실행 때에는 설치 도구에서 정한 모드로 돌아옵니다.

작업은 접수 당시 설정·실행체 profile 해시를 보존합니다. **대기 로컬 작업이 있으면 Mock 전환이나 다른 profile로의 변경을 거절**합니다. 기존 로컬 환경으로 대기 작업을 먼저 끝내야 합니다. 설정 실패 시 기존 설정·DB를 삭제하지 않습니다. 실행 중에는 설치를 차단합니다.

### LLM을 선택해서 사용하기

설정 화면의 **LLM 판별 모드**는 연결 설정 유무와 관계없이 세 모드와 준비 상태를 표시합니다. 설정이 없는 모드는 비활성화하고 필요한 준비를 안내합니다. 업로드 화면은 새 작업의 LLM 모드, 작업 화면은 해당 작업의 접수 당시 LLM 모드를 표시하므로 이후 설정을 바꿔도 이전 작업이 새 모드로 표시되지 않습니다.

로컬 STT 검증 후 LLM은 **사용 안 함 / 로컬 Ollama / Vertex Gemini** 중 등록된 제공사를 선택합니다. 원문은 유지하고 의심 위치·위험도만 저장합니다.

1. 앱을 종료하고 `llm.example.json`을 `var/llm.json`으로 복사합니다.
2. `model`을 로컬 Ollama에 설치한 모델명으로 바꾸고 `run.bat`로 실행합니다.
3. `/settings`에서 로컬 STT v1과 텍스트 LLM을 선택해 저장합니다. 이후 새 작업의 구간 상세에서 위험 위치·점수를 확인합니다.

Vertex는 Google Cloud 프로젝트·지역·Gemini 모델과 ADC 인증을 준비하고, `vertex.example.json`을 `var/vertex.json`으로 복사해 설정합니다. **$300 체험 크레딧의 잔액·만료일·Vertex 적용 여부는 계정에서 먼저 확인**해야 합니다. `allow_text_export` 기본값은 `false`이며, 허용 후 웹에서 Vertex를 선택하면 전사 텍스트·문맥을 Google Cloud로 전송합니다. 음성은 보내지 않습니다.

설치·인증·크레딧 조건과 요청 1회로 제한한 합성 문장 점검 명령은 [Vertex 연결 안내](VERTEX.md)를 따릅니다. 앱은 사용량을 기록하지만 무료 적용이나 계정 지출 한도를 보장하지 않습니다.

LLM은 원문을 수정하지 않습니다. 대기 작업의 LLM 설정도 접수 시 고정하며, 필수 판별 실패는 `SELECTION_FAILED`로 기록합니다. **실제 LLM 품질·속도·VRAM은 미검증**입니다. 모델 준비·설정 항목·외부 어댑터 경계는 [LLM 안내](LLM.md)를 따릅니다.

## 3. 입력·결과·저장

- 단일 파일: WAV, FLAC, MP3, ADTS AAC, AAC M4A. 확장자와 ffprobe 메타데이터를 검사하며 실제 디코딩 실패는 워커 오류로 구분합니다.
- 서비스 기본 상한은 8 GiB·180분(3시간)입니다. **부하·성능 보장값이 아닙니다.** 로컬 예제 profile도 최대 180분이며, 추론 timeout은 별도 3600초입니다. 이는 180분 파일의 실제 처리 완료를 보장하지 않으므로 환경에 맞게 검증해야 합니다. 팀 실행체가 음성을 메모리에 읽으므로 처음부터 장시간 파일을 넣지 않습니다.
- 상태 `queued / running / completed`와 완료 결과 `success / partial_success / failure`를 구분합니다. 결과가 준비되지 않았거나 전체 실패이면 결과 API가 409와 오류 코드를 반환합니다.
- Mock TXT는 `.mock.txt`, 로컬 TXT는 `.local.txt`입니다. 로컬 원문·최종문은 현재 동일하며 NLL을 확률로 바꾸지 않습니다. 실제 비용이 없으면 미설정으로 표시합니다.
- `var/`에는 원본·SQLite·결과·개인 실행 설정·로그를 저장합니다. API와 워커는 동일한 폴더를 사용하고 재실행해도 기존 결과를 조회합니다. 원클릭 실행은 실행 위치와 관계없이 이 폴더 안의 `var/`를 사용합니다.

| 경로 | 내용 |
| --- | --- |
| `var/launcher.json`, `var/local-engine.json` | PC별 실행 모드·경로·한도. 공유·커밋 금지 |
| `var/setup-result.json` | 설정 시 Python·SQLite·GPU 확인 결과. 실제 추론 성공 기록 아님 |
| `var/service.sqlite3`, `uploads/`, `jobs/` | 작업·설정 스냅샷, 원본, 결과 |
| `var/logs/api.log`, `worker.log` | API·워커 로그 |
| `var/runtime/` | 워커·실행 도구 잠금과 상태. 저장된 PID로 다른 프로세스를 종료하지 않음 |

### 단계별 시간 기록

작업 화면의 **단계별 소요 시간**에서 대기·워커 처리·작업 등록 후 총 경과와 실제 실행한 단계의 시작·종료 시각(UTC), 소요 시간, 완료/실패/중단 상태를 확인합니다. **시간 기록 저장**으로 해당 작업의 JSON을 받을 수 있습니다. 같은 데이터는 `GET /v1/jobs/{id}`의 `timings`에 보존합니다.

| 단계 | 측정 범위 |
| --- | --- |
| 입력 확인 | 워커의 입력 파일·길이 검사. 접수 때 수행한 파일 수신·초기 검사는 제외 |
| 음성 변환 | FFmpeg 정규화 프로세스 실행·응답 대기 |
| 로컬 전사 | Python 실행체 시작·모델 로딩·전사·응답 해석. 순수 GPU 추론 시간과 구분 |
| LLM 위험도 판별 | 선택한 LLM의 인증·전체 배치 요청·응답 검증 |
| 결과 검증 | 파이프라인 결과·작업 문맥 계약 확인 |
| 결과 파일·DB 저장 | JSON/TXT 발행과 완료 결과의 DB 저장 |
| Mock 처리 | 고정 예시 처리. 실제 STT·LLM 시간으로 해석하지 않음 |

단계와 워커 소요 시간은 단조 시계로 측정하고, 프로세스를 가로지르는 대기·총 경과는 서버 UTC 시각에서 산출합니다. 워커 처리에는 단계 사이의 기록·검사 시간이 포함되므로 단계 시간 합과 일치할 필요는 없습니다. 총 경과는 작업 DB 등록 이후이며 브라우저 업로드·접수 시 초기 검사 시간을 포함하지 않습니다.

실패한 단계의 측정값도 보존합니다. 강제 종료로 측정을 마치지 못한 단계는 `interrupted`와 `elapsed_ms=null`로 남기고, 재시작까지의 시간을 추론 시간에 더하지 않습니다. 완료 직후 기록을 끝내지 못한 경우는 기록 미완료로 표시합니다. 예전 완료 작업은 계측 이력이 없으므로 `timings=null`이며, 사용하지 않은 LLM·미구현 CLOVA 단계의 시간을 0으로 만들어 넣지 않습니다.

DB는 기존 v1~v3를 보존하면서 **v4(`jobs.timings_json`)**로 전환합니다. 오류 시 전환을 롤백하며 기존 DB·전사 결과를 삭제하지 않습니다. 시간은 작업 메타데이터에 저장하고 기존 전사 JSON/TXT 파일을 계측값 때문에 다시 쓰지 않습니다.

## 4. API와 코드 구조

| 경로 | 용도 |
| --- | --- |
| `POST /v1/jobs` | multipart `file` 접수, 202·작업 ID·Location 반환 |
| `GET /v1/jobs` | 작업 목록 |
| `GET /v1/jobs/{id}` | 상태·완료 결과·오류 |
| `GET /v1/jobs/{id}/transcript` | 전사 JSON. `?format=txt`로 TXT 다운로드 |
| `GET /v1/jobs/{id}/segments` | 구간별 결과 |
| `GET /v1/admin/settings`, `PATCH /v1/admin/settings` | 전역 설정 조회·변경. 변경 시 `expected_revision` 필요 |
| `GET /healthz` | API 상태·워커 연결. 모델 로딩 성공을 의미하지 않음 |
| `/docs` | OpenAPI 시험 화면 |

`src/stt_service/api`·`web`은 HTTP와 화면, `application`은 접수·작업 처리, `domain`은 계약·정책, `adapters`는 DB·파일·미디어·실행체를 담당합니다. `worker.py`는 단일 워커, `windows_config.py`·`windows_launcher.py`와 `windows/setup.ps1`은 Windows 실행 도구입니다. 기존 Desktop의 `app/`·`server/`와 분리합니다.

## 5. 개발과 검증

설치 도구는 개발 의존성을 제외합니다. 개발할 때는 앱을 종료하고 이 폴더에서 uv로 설치합니다. uv가 PATH에 없으면 설치 도구가 받은 `var/tools/uv/uv.exe`를 사용할 수 있습니다.

```powershell
uv sync --locked
.\.venv\Scripts\ruff.exe check src tests
.\.venv\Scripts\python.exe -m pytest -q
```

일반 시험은 실제 모델·GPU·외부 STT 키를 요구하지 않습니다. 미디어·브라우저·설치 시험은 준비물이 없으면 건너뜁니다. 합성 WAV/FLAC/MP3/AAC/M4A, v1 추론 대역, SQLite 재시작·설정 스냅샷, 브라우저, Windows 자식 프로세스 정리를 확인합니다. 새 설치 시험은 다음 조건에서 명시적으로 켭니다.

- `STT_TEST_FFPROBE`, `STT_TEST_FFMPEG`: 미디어 실행 파일.
- `PLAYWRIGHT_BROWSERS_PATH`: 설치한 Chromium headless shell. `STT_TEST_DOCS=1`은 Swagger CDN 접속도 시험.
- `STT_TEST_TEAM_V1`: 팀 `b_worker.py` 경로. 실제 추론을 대역으로 교체해 계약만 시험.
- `STT_TEST_WINDOWS_BOOTSTRAP=1`: 검증된 도구 ZIP·Python·의존성 캐시가 있을 때 새 폴더에서 offline 설치·배치 실행을 시험. `STT_SETUP_DOWNLOADS_DIR`, `UV_CACHE_DIR`, `UV_PYTHON_INSTALL_DIR`를 준비.

2026-11-15 Windows·Python 3.13.13·SQLite 3.53.1에서 팀 브랜치의 **244개 시험을 통과**했습니다. 검증된 캐시를 사용한 한글·공백·`&` 경로의 새 폴더 offline 설치·Mock 전사·TXT·중복 실행·종료를 포함합니다. 실행 창 강제 종료, 소속 추론 자식 종료, 중단 작업 복구, 다른 포트·워커 보호와 LLM 선택·준비 상태·작업별 모드 표시·180분 접수 경계·기존 30분 설정 갱신·판별 계약·원문 보존·재조회와 Vertex ADC/HTTP 대역·요청 전후 사용기록·실패 및 중단 시 기록 보존도 확인했습니다. 단계 시간 측정·브라우저 표시·시간 JSON 저장·재시작 후 보존·기존 DB v4 전환과 오류 시 롤백도 검증했습니다. **실제 모델 품질·속도·VRAM·장시간 부하·LAN은 미검증**입니다.

개별 실행·문제 분석이 필요하면 같은 데이터·미디어·profile 환경 변수를 설정한 두 터미널에서 `.venv/Scripts/stt-api.exe`와 `stt-worker.exe`를 실행할 수 있습니다. 원클릭 실행과 수동 실행을 섞지 않습니다. 상세 환경 변수와 결과 계약은 [로컬 어댑터 문서](../docs/web-local-stt-adapter.md)에 있습니다.

## 6. 문제 해결

| 증상 | 조치 |
| --- | --- |
| 설치 다운로드·SHA 검사 실패 | 네트워크와 오류에 나온 캐시 ZIP 확인. 손상 파일을 정상 다운로드로 교체한 뒤 재실행 |
| `setup.bat` 재실행 안내 | 앱 종료 후 설정 재실행. 경로 이동·잠금 파일 변경을 확인하며 DB는 유지 |
| 포트 사용 중 / 별도 워커 감지 | 기존 실행을 종료하거나 `setup.bat -Port 8001`. 다른 프로세스를 자동 종료하지 않음 |
| CUDA·버전 확인 실패 | 지정한 추론 Python과 GPU 지원 torch·의존성을 확인 |
| `ENGINE_*`, 정규화 오류 | 작업 오류·로그, 모델·bridge·입력 파일·profile 한도 확인 |
| `WORKER_INTERRUPTED` | 진행 중 종료된 작업. 결과를 자동 생성하지 않으므로 새 작업 제출 |
| 대기 profile 불일치 | 접수 당시 설정으로 실행. 대기 중 작업을 다른 모델로 조용히 바꾸지 않음 |

목표는 [명세](../docs/web-service-spec.md), 구현 경계는 [설계](../docs/web-service-design-plan.md)·[엔진 계약](../docs/web-engine-contract.md), 화면 규칙은 [디자인 정책](../docs/web-ui-design.md)을 참고합니다. 기존 [Mock 검증 기록](../docs/web-service-mock-verification.md)은 당시 단계의 기록입니다.
