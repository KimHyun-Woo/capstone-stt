# Capstone STT 웹·API·워커 (Mock / 로컬 v1)

2026-11-13 기준 P1~P5 Mock 서비스와 P6 첫 단계의 로컬 v1 어댑터를 구현했다. **파일 접수 → 작업 ID → 대기/처리/완료 → 구간·JSON 조회 → TXT 저장**을 별도 워커로 처리한다. 기본값은 Mock이며 서버 실행체 profile이 있을 때만 로컬 v1을 선택할 수 있다. **실제 Python·모델 경로는 추후 지정하며 실제 추론·품질·성능은 아직 검증하지 않았다.** [P6 로컬 어댑터 안내](../docs/web-local-stt-adapter.md)와 [P5 검증 기록](../docs/web-service-mock-verification.md)을 따른다.

`/`에서 파일 제출·최근 작업, `/jobs/{id}`에서 최종 전사문·접힌 구간 상세·TXT 저장, `/settings`에서 지원 제공사·비용 예산 비율을 사용한다. [디자인 정책](../docs/web-ui-design.md)에 따라 연한 회색·흰색·파란색과 공통 메뉴·상태 표시를 적용했다. Astryx·React·프런트엔드 빌드 도구는 사용하지 않는다.

결과 API는 성공·부분 성공 완료에 200, 대기/처리 중에 409 `RESULT_NOT_READY`, 전체 실패에 409 `JOB_FAILED`를 반환한다. 작업별 `pipeline_mode=mock|local`을 보존하고 TXT 파일명도 `.mock.txt`·`.local.txt`로 구분한다. 로컬 모드는 원문 전사만 수행하며 외부 STT·LLM을 호출하지 않는다.

## 실행

다른 Windows GPU PC에서 시작할 때는 [GPU PC 검증 순서](../docs/web-windows-gpu-validation.md)를 따른다. 해당 PC의 실제 추론 환경·모델 검증은 별도로 수행한다.

Python 3.13.13 이상(3.14 미만)과 uv가 필요하다. `.python-version`은 검증한 3.13.13을 선택한다. 이 폴더에서 의존성을 설치한다.

```powershell
uv sync --locked
```

팀 저장소의 Python 3.13 기준과 2026-11-10 실험 스냅샷의 `docs/current_environment.json`에 기록된 Python 3.13.13에 맞췄다. 원본은 Anaconda 배포판이고 웹 개발 환경은 uv 관리 CPython이므로 배포판·설치 패키지까지 동일한 환경은 아니다. 실험 기록의 torch 2.11.0+cu128·Transformers 5.17.0 등 추론 의존성은 웹 환경에 함께 설치하지 않는다. 실제 엔진 연결 시 별도 추론 환경과 기존 subprocess 계약을 검증한다.

현재 웹 개발 환경은 Python 3.13.13·SQLite 3.53.1이다. WAL을 활성화하기 전에 SQLite 3.51.3 이상인지 확인하며, 이전 런타임이면 DB를 변경하기 전에 시작을 중단한다. SQLite는 Python 배포판에 포함되므로 Python 패키지만 갱신해서는 버전이 바뀌지 않는다. 기준은 [SQLite WAL-reset 수정 안내](https://www.sqlite.org/wal.html)다.

음성 기본 검사에는 ffprobe가 필요하다. PATH의 `ffprobe`, `STT_FFPROBE`로 지정한 실행 파일, 또는 기본 데이터 폴더의 `tools/ffprobe.exe`를 사용한다. 도구가 없거나 실행할 수 없으면 해당 음성 접수는 503 `MEDIA_TOOL_UNAVAILABLE`이며 손상 음성으로 기록하지 않는다.

현재 개발 PC에서는 [FFmpeg 공식 다운로드 페이지](https://ffmpeg.org/download.html)가 연결한 [Gyan Windows 빌드](https://www.gyan.dev/ffmpeg/builds/)의 9.0.2 도구를 `var/tools/`에만 두고 SHA-256을 확인했다. 실행 파일·압축 파일은 Git·공유 패키지에 포함하지 않는다. 팀원은 도구를 별도로 준비한다.

```powershell
.\.venv\Scripts\stt-api.exe
```

기본 주소는 `http://127.0.0.1:8000`이다. 브라우저에서 이 주소를 열어 파일 하나를 선택하고 **전사 시작**을 누른다. 작업 화면에서 상태·결과를 확인하고 **TXT 저장**을 사용한다. 실행기는 loopback에만 바인딩한다. 포트를 바꾸려면 `--port 8001`을 사용한다.

다른 터미널에서도 이 폴더로 이동한 뒤 워커를 실행한다. API만 실행하면 정상 작업은 계속 `queued`로 남는다.

```powershell
.\.venv\Scripts\stt-worker.exe
```

워커는 가장 오래된 대기 작업부터 한 건씩 처리한다. 대기 작업 최대 한 건만 처리하고 종료하려면 `--once`를 붙인다. 같은 저장소의 두 번째 워커는 작업을 변경하지 않고 종료 코드 2로 종료한다. Ctrl+C는 새 작업 점유를 중지하고 현재 작업을 마친 뒤 종료한다.

웹에서 실제 파일 전송률과 서버의 처리 상태를 구분한다. 처리기 연결이 끊겨도 대기 접수는 가능하다. 완료 후 작업 상태 조회를 멈추며, 주소를 다시 열거나 새로고침하면 저장된 결과를 다시 조회한다. 설정 충돌 시 입력값을 유지하고 최신 설정을 다시 불러오도록 안내한다. 비용이 미정이면 0원 대신 **미설정**으로 표시한다.

`/docs`의 **Try it out**으로도 같은 API를 시험할 수 있다. `POST /v1/jobs`의 `file`을 제출하고 반환된 ID를 `GET /v1/jobs/{job_id}`에 넣는다. 완료 후 `/transcript`·`/segments`를 조회하고 `format=txt`로 TXT를 받는다. Swagger UI는 FastAPI 기본 CDN 자원을 로드하므로 최초 화면 로딩에 인터넷이 필요하다. Jinja2 웹 UI는 서버에 포함된 CSS·JavaScript만 사용한다.

`STT_DATA_DIR`로 데이터 폴더를 바꿀 수 있다. 기본값은 **실행 위치의 `var/`**이므로 두 터미널 모두 이 폴더에서 실행하거나 같은 고정 데이터 폴더를 지정한다. `STT_FFPROBE`는 서버 운영자가 관리하는 실행 파일 경로다. 클라이언트가 서버 경로·URL을 제출하는 기능은 없다.

```powershell
.\.venv\Scripts\python.exe -X utf8 -m stt_service.main
```

워커는 `python -X utf8 -m stt_service.worker`로도 실행할 수 있다. 실제 프로세스 시험은 API·워커의 모듈 실행 방식을 사용했고, `stt-api.exe --help`, `stt-worker.exe --help`도 확인했다. 각 console 진입점은 해당 모듈과 같은 실행 함수를 사용한다. LAN 공개·방화벽 변경·실제 외부 STT 호출은 수행하지 않았다.

로컬 전사를 사용할 때는 `local-engine.example.json`의 가짜 경로를 실제 별도 추론 Python·팀 `b_worker.py`·이미 준비한 모델 경로로 바꿔 `var/local-engine.json` 등에 둔다. API·워커 모두 `STT_LOCAL_ENGINE_CONFIG`로 같은 파일을 지정하고 FFmpeg의 `STT_FFMPEG`도 지정한다. 자세한 준비·한도·미검증 범위는 [로컬 어댑터 안내](../docs/web-local-stt-adapter.md)를 따른다. 실제 profile·모델·환경 경로를 공유 예제나 Git에 추가하지 않는다.

## 제공 API

| API | 현재 동작 |
| --- | --- |
| `POST /v1/jobs` | 저장·검사 후 202 대기 작업. 음성 자체의 오류는 201 완료·실패 작업 |
| `GET /v1/jobs` | 최신 순 작업 목록, limit·offset |
| `GET /v1/jobs/{id}` | 상태·설정 revision·파일명·길이·오류 조회 |
| `GET /v1/jobs/{id}/transcript` | 성공·부분 성공의 최종 JSON, `?format=txt`는 UTF-8 TXT 다운로드 |
| `GET /v1/jobs/{id}/segments` | 최초·로컬·재전사·최종 텍스트, 구간 시각·출처·오류 |
| `GET/PATCH /v1/admin/settings` | Mock 제공사·비용 예산 비율, expected_revision 충돌 검사 |
| `GET /healthz` | API 상태, 워커 관측 시각·가용 여부 |

처리 상태와 완료 결과를 구분한다. 실패 작업도 상태 API에서는 200으로 사유를 조회한다. 내부 파일 경로·설정 스냅샷·DB 오류 내용은 공개 Job 응답에 넣지 않는다.

설정은 **파일 업로드·검사를 마친 뒤 작업을 DB에 등록하는 트랜잭션에서** 고정된다. 이후 변경은 신규 작업에만 적용한다. `budget_ratio`는 전체 음성의 동일 클라우드 STT 추정 비용 대비 한도이며 LLM 비용·음성 길이 비율과 별개다. 현재 실제 금액은 `null`, 외부 호출 수는 0이다.

## 파일·저장 구조

API·페이지 경로는 `src/stt_service/api/`, 접수·처리·결과 조회는 `application/`, 모델·계약은 `domain/`, DB·파일·미디어·Mock 연결은 `adapters/`, 워커 실행은 `worker.py`에 있다. 화면은 `templates/base.html`을 공유하며 공통 CSS와 `static/`의 화면별 JavaScript 모듈을 사용한다. SQLite v3 스키마는 `jobs`, `job_files`, `settings`, `segments`, `retranscription_windows`, `worker_runtime`이다.

입력은 `var/jobs/<UUID>/input.<확장자>`, DB는 `var/service.sqlite3`에 저장한다. 원래 파일명은 저장 경로에 사용하지 않는다. 기본 상한은 파일 8 GiB·음성 12시간이다. 수신 body·multipart 파일 파트·저장 복사에서 각각 실제 바이트 수를 확인하며, 전체 음성을 메모리에 읽지 않는다. 업로드 임시 저장과 관리 복사에 필요한 디스크 공간을 함께 고려해야 한다.

ffprobe는 지정한 형식의 헤더·스트림을 기본 검사한다. 전체 디코딩·파일 중간 손상 검출·12시간 추론을 완료했다는 뜻이 아니다. 길이가 `null`인 대기 작업은 워커가 다시 검사한다. 그래도 길이를 확인하지 못하면 `DURATION_UNAVAILABLE`로 전체 실패 처리하며 모의 시각을 만들어 넣지 않는다.

수신 중단·파싱 실패·상한 초과 때 임시 파일을 정리한다. 파일 확정과 DB 커밋은 분리되어 있어 비정상 종료로 생긴 미참조 파일을 자동으로 모두 삭제하지 않는다. 미지원 스키마나 출처를 모르는 무버전 DB는 초기화하지 않고 시작을 중단한다.

최초 테이블·인덱스 생성, 기본 설정, 스키마 버전 기록을 명시적인 `BEGIN IMMEDIATE` 트랜잭션으로 묶는다. 중간 오류가 나면 함께 롤백하고 다음 시작에서 다시 생성한다. v1·v2 DB는 작업·설정을 보존하며 v3로 전환한다. v1은 먼저 생성·시작·완료 시각을 UTC·마이크로초 6자리로 정규화하고, 워커·결과용 컬럼과 테이블을 추가한다. 정각도 소수 자릿수를 생략하지 않아 정렬이 유지된다. 변환이 실패하면 데이터와 버전을 이전 상태로 롤백한다.

결과는 작업 폴더의 `result.json`, `result.txt`에 임시 작성·확정하고, 구간·전송 창·파일 해시·완료 상태를 하나의 DB 트랜잭션으로 저장한다. TXT는 최종 구간을 개행으로 연결한 UTF-8, BOM 없는 본문이다. 조회 시 파일 크기·해시·작업 식별자·본문 일치를 확인한다. 파일 유실·변조에는 500 `STORAGE_ERROR`를 반환한다. 일부 파일만 확정되거나 DB 커밋이 실패한 결과는 성공으로 공개하지 않는다.

## Mock 처리·복구

실제 파일 길이 안에서 최대 4개, 각각 15초 이하의 모의 구간을 만든다. 긴 파일 전체를 전사했다는 뜻이 아니다. 모의 선택은 고정 fixture 순서이며 실제 구간 묶기·점수 결합·LLM 정책을 확정하지 않는다. 모의 전송 창 하나는 원래 구간 하나에 대응하고 원본 시각 대응표를 보존한다. 실제 전송 파일이나 외부 요청은 생성하지 않는다.

모의 예산은 전체 음성 기준 15초 과금 단위를 올림한 뒤 `budget_ratio`에 따른 허용 단위를 내림한다. 창마다 한 단위를 사용한다. 예산 0은 로컬 모의 원문으로 성공할 수 있다. 실패 fixture는 테스트에서만 주입하며 HTTP·CLI에는 숨겨진 실패 옵션이 없다. 재전사 실패 시 원문을 유지하고 부분 성공으로 저장하며, 모든 선택 창이 실패해도 유효한 로컬 결과가 있으면 부분 성공이다.

워커는 프로세스 생존 동안 OS 파일 잠금을 유지한다. 작업 점유는 짧은 DB 트랜잭션이고 추론 동안 DB 잠금을 잡지 않는다. 1초 간격으로 상태를 기록한다. health의 가용 여부는 최근 5초 관측·온라인 기록·실제 잠금을 함께 확인한다. 관측 지연만으로 작업을 실패로 변경하지 않는다.

API 재시작은 처리 중 작업에 영향을 주지 않는다. 워커 강제 종료 뒤 새 워커가 단일 잠금을 획득하면 남은 `running`을 `WORKER_INTERRUPTED` 전체 실패로 기록하고 대기 작업을 처리한다. 중단 작업은 자동 재시도하지 않는다. DB 쓰기·최종 결과 저장에 문제가 생기면 신규 점유를 중단하며, 완료된 작업을 실패로 덮어쓰지 않는다. P6에서는 Windows Job Object에 속한 v1 대역과 그 자식의 timeout·부모 선종료·워커 강제 종료 정리를 확인했다. 실제 모델 프로세스·외부 중복 과금 검증은 별도다.

## 검증

2026-11-13 P6 로컬 어댑터 개발 환경에서 `/docs`·현재 팀 bridge 대역 시험을 활성화한 전체 **154개 테스트 통과**, Ruff 검사·포맷 검사, JavaScript 구문 검사를 확인했다. 기본 실행은 CDN·팀 bridge opt-in 시험을 건너뛰며, Windows·미디어 도구·브라우저가 없는 환경에서는 관련 시험도 건너뛴다. P5 당시 118개 시험 기록은 별도 보고서에 보존한다.

```powershell
.\.venv\Scripts\python.exe -X utf8 -m pytest -q
.\.venv\Scripts\ruff.exe check src tests
.\.venv\Scripts\ruff.exe format --check src tests
```

일반 테스트는 임시 DB·미디어 검사 대역을 사용한다. `media` 테스트는 ffprobe/FFmpeg를 사용하며 도구가 없으면 사유와 함께 건너뛴다. `STT_TEST_FFPROBE`, `STT_TEST_FFMPEG`로 시험 도구를 지정할 수 있다.

브라우저 통합 시험은 개발 의존성 Playwright와 Chromium headless shell을 사용한다. 다음은 이 환경에서 실행한 설치·시험 명령이다. 브라우저 실행 파일·캐시·스크린샷은 `var/`에만 저장하며 공유하지 않는다.

```powershell
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $PWD 'var/browsers'
.\.venv\Scripts\python.exe -X utf8 -m playwright install chromium --only-shell
.\.venv\Scripts\python.exe -X utf8 -m pytest -q -m browser
```

브라우저가 설치되지 않으면 해당 시험을 건너뛴다. `/docs` 실제 조작 시험은 CDN 연결이 필요해 기본 실행에서는 건너뛰며, `$env:STT_TEST_DOCS = '1'`을 설정한 뒤 같은 pytest 명령으로 실행한다. 모델·GPU·STT API 키·외부 음성 전송은 필요하지 않다. 일반 검사만 실행하려면 `-m "not media and not browser"`를 사용한다.

현재 팀 bridge 시험은 `STT_TEST_TEAM_V1`에 팀 `midterm_eval/adapters/b_worker.py`의 실제 경로를 지정한 경우에만 실행한다. bridge의 추론 함수만 합성 출력 대역으로 바꾸므로 모델을 호출하지 않으며 bytecode를 팀 폴더에 쓰지 않는다. 해당 파일에 읽기 권한이 있어야 한다.

확인한 항목은 접수·상태·실패 작업, 설정 적용 시점·revision 충돌, 임시 파일 정리, Content-Length 없는 수신 제한, 원본 경로 분리, 실제 합성 WAV·FLAC·MP3·ADTS AAC·AAC M4A의 기본 검사, 실제 API 프로세스 종료·재시작 후 작업·설정 보존이다. 모델·GPU·외부 STT 키를 사용하지 않았다.

저장소 회귀 테스트는 미지원 SQLite 사전 차단, 네 단계의 최초 생성 실패·롤백·재시작, 정각 시각 형식, 기존 v1 시각 정렬·데이터 보존, 변환 실패·롤백·재시도, 알 수 없는 DB 보존을 확인한다. 실제 WAL-reset 데이터 손상을 유발한 시험은 아니며 수정 버전 사용과 시작 시 버전 검사로 대응한다.

P3는 성공·부분/전체 실패, 원문 유지, 접수 설정 적용, 원자적 점유, v2→v3 변환·롤백, 결과 파일·DB 커밋 실패, 완료 직후 오류의 성공 상태 보존을 검증했다. 실제 별도 워커의 중복 실행 거절·독립 heartbeat·강제 종료·대기 작업 재개, 실제 API와 워커의 파일 접수→JSON/구간→TXT→API 재시작 후 결과 재조회를 확인했다. 실행 시험 외에 상태 전이·완료 저장 순서·소유권 조건·결과 공개 경계를 코드로 검토했다.

P4는 실제 Chromium에서 파일 제출→대기→처리 중→성공→TXT 저장·새로고침, 중복 제출 차단·잘못된 확장자, 부분/전체 실패·원문 유지, 파일명 HTML 삽입 방지, 없는 작업·조회 실패·완료 결과 재조회 복구, 목록 페이지 이동 실패 복구, 설정 충돌·소수 예산·신규 작업 적용을 확인했다. `/docs`에서도 파일 접수→상태→결과→TXT를 직접 시험했다. 1440px·390px 창의 화면과 키보드 본문 이동을 점검했다. 실행 시험과 별도로 조회 요청 수명·중복 POST·출력 삽입·revision 충돌 처리를 코드로 검토했다.

P5는 5개 형식의 Mock 완료, 파일/길이 상한 경계, 예산 0·0.5·1의 저장 결과, 예외 로그 비밀 canary 비노출, 최종 엔진 결과의 ID·시각·구간·대상·예산 계약 위반 거절을 보강했다. 실제 별도 API·워커의 연속 접수→워커 강제 종료→API 재시작→대기 순차 처리에서 완료 결과·이전/새 설정을 보존했다. 별도 새 환경에서 wheel의 console 실행 파일·웹 자원·재시작 영속성도 확인했다.

아직 검증하지 않은 항목은 실제 8 GiB·12시간 자원 사용, 다른 브라우저·보조공학 전반, 실제 모델 품질·지연·과금, LAN 접근 보호다. AC-18·19의 실제 복합 시간축/제공사 응답 매핑과 AC-21의 기존 v1·위험 위치·후보 참조 계약은 P6에 남는다. P5 통과를 전체 명세의 완료로 해석하지 않는다.

P6 첫 단계에서는 AC-21 중 **v1 transcribe 연결**만 보강했다. NLL·review·producer·원문과 설정 profile의 revision을 보존하며, 잘못된 응답을 거절한다. 5개 형식의 44.1 kHz 스테레오 입력을 16 kHz 모노 PCM으로 파일 정규화해 v1 대역으로 처리했다. 웹 로컬 모드·TXT와 기존 Mock 작업의 모드 분리도 확인했다. 실제 merge·위험 위치·후보 참조·복합 매핑은 남아 있다.

잠금 파일 확인과 패키징도 수행했다. 배포 소스에는 공유 파일만 명시적으로 포함하고 wheel에는 템플릿·CSS·JavaScript를 포함한다. 다음 명령은 이 환경에서 실행한 명령이다.

```powershell
uv lock --check --offline
uv build --offline
```

개발 도구 캐시가 기본 경로에 없으면 offline 빌드는 필요한 빌드 패키지를 찾지 못할 수 있다. 일반 설치는 `uv sync --locked`를 사용한다.

별도 wheel 환경 시험에서 실행한 명령은 다음과 같다. `uv export`는 비밀값 없는 잠금 파일의 실행 의존성만 내보낸다. 도구·환경·로그는 모두 제외 대상 `var/` 안에 둔다.

```powershell
$env:UV_CACHE_DIR = Join-Path $PWD 'var/uv-cache'
$env:UV_LINK_MODE = 'copy'
uv export --locked --offline --no-dev --no-emit-project --format requirements-txt --output-file var/verification/2026-11-13/p6-local/runtime-lock.txt --quiet
uv venv --python .venv/Scripts/python.exe var/verification/2026-11-13/p6-local/wheel-env
uv pip sync --offline --require-hashes --python var/verification/2026-11-13/p6-local/wheel-env/Scripts/python.exe var/verification/2026-11-13/p6-local/runtime-lock.txt
uv pip install --offline --no-deps --python var/verification/2026-11-13/p6-local/wheel-env/Scripts/python.exe dist/capstone_stt_web_service-0.1.0-py3-none-any.whl
var/verification/2026-11-13/p6-local/wheel-env/Scripts/python.exe -X utf8 tests/package_smoke.py --work-dir var/verification/2026-11-13/p6-local/installed-mock --ffprobe var/tools/ffprobe.exe
```

재현 시 export 대상 폴더를 먼저 만들고 위 빌드로 wheel을 준비한다. offline 설치는 해당 잠금 버전이 uv 캐시에 있을 때만 가능하다. 개발 환경의 Python으로 `package_smoke.py`를 실행하면 editable 설치를 잘못 검증하지 않도록 중단한다. Windows에서는 시험이 생성한 console launcher와 자식 API를 함께 종료하고 포트 종료를 확인한다. 이 시험의 임시 음성·DB는 시험이 끝나면 정리하고 로그·요약만 지정한 작업 폴더에 남긴다.

같은 새 환경에서 로컬 정규화·실행체·Job Object 의존성까지 확인하려면 다음 설치 시험을 사용한다. 테스트 전용 `v1_fixture.py`의 합성 전사문만 사용하며 실제 모델을 호출하지 않는다.

```powershell
var/verification/2026-11-13/p6-local/wheel-env/Scripts/python.exe -X utf8 tests/package_smoke.py --work-dir var/verification/2026-11-13/p6-local/installed-local --ffprobe var/tools/ffprobe.exe --ffmpeg var/tools/ffmpeg.exe --local-fixture
```

## Git·팀 반영

소스·테스트·`pyproject.toml`·`uv.lock`·이 문서는 공유 가능하다. `.venv*/`, `var/`, DB·음성·도구 실행 파일·결과·로그·빌드·개인 설정은 제외한다. 개인 에이전트 지침과 스킬은 폴더를 전달할 때도 복사 대상에서 제외한다.

Windows GPU PC 검증용 공유 브랜치는 `feature/web-service-mvp`이며 저장소 루트의 `web-service/`를 사용한다. Desktop·기존 엔진 파일과 팀 루트 `.gitignore`는 유지하고 웹 소스·테스트·문서·공유 설정만 선별 반영한다. GPU PC에서는 [검증 순서](../docs/web-windows-gpu-validation.md)에 따라 별도 추론 환경·모델 경로를 지정한다.
