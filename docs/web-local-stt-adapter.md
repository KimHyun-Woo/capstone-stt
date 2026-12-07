# P6 첫 단계: 로컬 STT v1 어댑터

> [!NOTE]
> 초기 v1 어댑터 구현 기록(2026-11-13)입니다. `speech2text/`와 `midterm_eval/`은 아카이브 브랜치(`integration/midterm`, `integration/web-hybrid-v2-20261126`)로 분리되었으며, 최종 `main`의 로컬 전사 엔진은 `speech2text-v2`(`-Mode v2`)입니다. 최신 안내는 루트 [README.md](../README.md)와 [웹 서비스 README](../web-service/README.md)를 참고합니다.

2026-11-13. **로컬 전사 연결 코드와 대역 검증까지 구현했다. 실제 추론용 Python·모델 경로는 사용자 결정 보류이며, 실제 모델 전사·품질·지연·메모리는 검증하지 않았다.** 이 문서는 P6 전체나 하이브리드 STT의 완료 보고서가 아니다.

## 기준 코드와 연결 범위

기존 Desktop은 초기 subprocess v1 계약(`integration/midterm` 브랜치의 `docs/subprocess-protocol.md`)을 사용한다. 초기 브랜치의 `speech2text/main.py`는 WAV CLI·자체 JSON 출력이며, `midterm_eval/adapters/b_worker.py`가 이를 앱의 `transcribe`/`merge` envelope로 연결한다. 웹은 이 bridge의 **transcribe만** 호출한다. 초기 스냅샷의 `workspace/wav_to_json.py`는 평가용 출력이어서 웹 실행체로 직접 복사하지 않았다.

| 경계 | 이번 구현 |
| --- | --- |
| API | 파일 접수·등록·조회 유지. 요청 처리에서 전사 완료까지 기다리지 않음 |
| 별도 워커 | 접수 당시 모드·설정으로 Mock 또는 로컬 v1 파이프라인 선택 |
| 음성 정규화 | FFmpeg로 파일에 16 kHz·mono·PCM s16le WAV 생성, 원본 파일 보존 |
| v1 호출 | 서버 전용 argv·작업 폴더, UTF-8 stdin JSON 1개·stdout JSON 1개, shell 문자열 사용 안 함 |
| 결과 | 구간 ID·순서·정수 ms·원문·NLL·review·producer 버전·요청 ID 보존, 최종문은 원문 개행 결합 |
| 외부 단계 | `correct`, LLM 위험 위치, 클라우드 STT, 복합 창 생성·매핑·merge 후보 선택은 호출하지 않음 |

원본 실험·팀 소스·기존 Desktop은 수정하지 않았다. 팀 bridge의 `handle()`에 추론 함수만 대역으로 넣은 프로세스 시험으로 현재 응답 형식도 확인했다. 비교한 팀 파일의 SHA-256은 로컬 검증 자료에 기록했다. 팀 저장소로 소스를 반영하거나 커밋·push하지 않았다.

## 실행체 설정

웹 기본값은 계속 Mock이다. 서버 운영자가 [설정 예제](../web-service/local-engine.example.json)를 `web-service/var/local-engine.json` 등에 복사한 뒤 **자신의 실제 경로와 한도**를 지정한다. 예제 경로는 가짜이고 30분 한도도 성능 검증값이 아니다.

- `command`: 별도 추론 Python과 팀 `midterm_eval/adapters/b_worker.py`의 절대 경로를 argv 배열로 지정한다. 기존 팀의 추론 의존성은 웹 가상환경에 함께 설치하지 않는다.
- `working_directory`: 팀 `speech2text/` 같은 실행 기준 폴더다.
- `environment`: 로컬에 준비한 `CAPSTONE_STT_MODEL`, 선택한 `STT_DTYPE`·`STT_THREADS` 등이다. 모델 관련 주요 환경은 profile 값으로 전달하며, 기존 셸의 해당 변수가 조용히 섞이지 않게 한다.
- `max_duration_ms`: 로컬 실행체가 실제로 감당할 수 있는 한도를 반드시 지정한다. 현재 팀 실행체는 WAV를 메모리에 읽으므로 웹의 12시간 상한을 그대로 실행 가능하다고 보지 않는다.
- `timeout_seconds`, `normalization_timeout_seconds`, `max_stdout_bytes`: 전사·정규화·응답의 한도다. Desktop의 120초를 장시간 작업에 고정해서 사용하지 않는다.

API와 워커 양쪽 터미널에 같은 설정 파일을 지정한 뒤 실행한다. 다음은 경로 설정 후 사용하는 방법이며, 실제 모델을 이 명령으로 검증했다는 뜻은 아니다.

```powershell
$env:STT_LOCAL_ENGINE_CONFIG = Join-Path $PWD 'var/local-engine.json'
$env:STT_FFPROBE = Join-Path $PWD 'var/tools/ffprobe.exe'
$env:STT_FFMPEG = Join-Path $PWD 'var/tools/ffmpeg.exe'
.\.venv\Scripts\stt-api.exe
```

다른 터미널에도 같은 환경 변수를 지정하고 `.\.venv\Scripts\stt-worker.exe`를 실행한다. 브라우저 서버 설정에서 **로컬 STT · v1 실행체**를 선택해 저장한다. 실행체 설정이 없으면 선택지에 표시하지 않고 API의 선택 요청은 503으로 거절한다. 설정 파일의 존재가 모델 로딩 성공을 뜻하지는 않는다.

로컬 모드에서는 외부 STT가 사용 안 함으로 고정되며, 기존에 저장한 비용 예산 비율은 적용하지 않는다. 설정 변경은 신규 접수부터 적용한다. 예전 Mock 작업은 Mock으로 처리·표시하고, 로컬 작업의 헤더·목록·결과·TXT는 `LOCAL`/`.local.txt`로 구분한다.

모델 자동 다운로드를 방지하도록 실행체에 `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`을 적용한다. Python bytecode도 생성하지 않아 팀 실행체를 import할 때 팀 폴더에 캐시를 쓰지 않는다. **실제 모델 파일과 추론 환경은 별도로 준비해야 한다.** 이것이 임의의 운영자 지정 프로그램 전체에 대한 네트워크 차단 장치라는 뜻은 아니다.

## 스냅샷·정규화·결과 보존

설정 profile의 argv·작업 폴더·명시적 환경·한도를 정규화한 SHA-256을 접수 트랜잭션에서 `local_engine_revision`으로 고정한다. 워커 profile이 달라졌으면 `ENGINE_CONFIGURATION_CHANGED`로 실패시키고 다른 설정이나 Mock으로 바꾸지 않는다. profile 파일 내용 변경을 적용하려면 API·워커를 같은 설정으로 다시 실행한다. 이 해시는 설정 값의 동일성 검사이며 모델 가중치 파일의 바이트 해시가 아니다.

정규화는 전체 음성을 Python 바이트 배열로 읽지 않고 FFmpeg가 파일에 기록한다. 원본 길이뿐 아니라 변환 후 WAV 길이와 출력 크기도 제한해 헤더가 실제 길이를 작게 표시한 경우를 확인한다. 컨테이너의 추정 길이와 디코딩한 길이는 다를 수 있어 둘을 내부 provenance에 구분하고 완료 작업의 길이는 변환한 PCM 기준으로 저장한다. 복합 클라우드 창의 시각 매핑을 구현했다는 뜻은 아니다.

v1의 `schema_version="1.0"`, 새 UUID `request_id`, `transcript_id=job_id`, `operation="transcribe"`를 검사한다. JSON 중복 키·로그 혼입·두 번째 JSON·잘못된 producer·중복 구간·범위 밖/Boolean 시각·비정상 confidence를 거절한다. `whisper_mean_token_nll`은 높을수록 불확실한 신호로 보존하고 확률로 바꾸지 않는다. 알 수 없는 confidence의 방향은 `null`이다. 빈 구간 목록은 무음 결과로 허용한다.

로컬 결과는 `web-result-0.2`, 기존 Mock은 `web-result-0.1`로 저장한다. 기존 v3 DB·Mock 결과는 삭제하거나 일괄 변환하지 않고 계속 읽는다. 로컬 원문은 `original_text=local_text=text`, 재전사 창은 없고 실제 외부 호출은 0이다. 실제 금액·절감률은 `null`이며 Mock 과금 값을 로컬 결과에 넣지 않는다. 원래 producer와 경로 등이 포함될 수 있는 내부 profile/provenance는 공개 Job 응답에 넣지 않는다.

## 프로세스와 실패 처리

stdin 쓰기·stdout 읽기·stderr 배출을 함께 진행하며 stdout 크기와 전체 교환 시간을 제한한다. 원시 stderr·실행체 오류 메시지에는 로컬 경로가 들어갈 수 있어 공개 응답/로그로 그대로 내보내지 않는다. 알려진 구조화 오류의 code·Boolean retryable은 보존하고 공개 설명을 정규화한다. 자동 재시도·유료 호출·Mock 대체는 없다. 파이프 동시 처리와 timeout 후 정리는 [Python subprocess 문서](https://docs.python.org/3.13/library/subprocess.html)의 주의 사항을 따른다.

Windows에서는 stdin을 보내기 전에 실행체를 kill-on-close Job Object에 넣어 추론에서 생성한 자식을 함께 정리한다. timeout·출력 초과·부모 선종료·워커 강제 종료 때의 자식 종료를 시험했다. 동작 근거는 [Microsoft Job Objects](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects)다. stdin 전 임의의 자식을 분리해 만드는 프로그램이나 임의의 외부 프로그램까지 격리한다고 보장하지 않는다. POSIX session 정리 경로는 구현했지만 이 Windows 환경에서는 검증하지 않았다.

| 오류 | 처리 |
| --- | --- |
| 실행 파일/설정 없음 | `ENGINE_UNAVAILABLE` 또는 미디어 도구 오류, 실패 작업/접수 오류 구분 |
| 정규화 실패·길이 상한 | `AUDIO_NORMALIZATION_FAILED`·`DURATION_LIMIT_EXCEEDED`, 실제 추론을 시작하지 않음 |
| ID·구간·응답 계약 위반 | `ENGINE_CONTRACT_INVALID`, 최종 결과를 공개하지 않음 |
| 시간·출력 제한 | `ENGINE_TIMEOUT`·`ENGINE_OUTPUT_LIMIT`, 실행체와 소속 자식 정리 |
| 워커 강제 종료 | 다음 잠금 소유 워커가 `WORKER_INTERRUPTED`로 복구. 중단 작업 자동 재실행 없음 |

정상 완료·처리 가능한 실패 시 변환 임시 폴더를 정리한다. 워커 강제 종료 때의 미참조 변환 파일은 남을 수 있으며, DB/결과의 기존 보존 원칙처럼 임의 전체 삭제로 처리하지 않는다. 원본은 유지한다.

## 이번에 확인한 범위

전체 **154개 시험 통과**: 기존 Mock 회귀, 실제 subprocess 대역, 현재 팀 bridge의 추론 대역, 44.1 kHz·스테레오 WAV/FLAC/MP3/ADTS AAC/AAC M4A의 16 kHz 모노 정규화, 로컬 작업 JSON/구간/TXT·재조회·profile 변경 거절, 웹 모드 선택·이전 Mock 표시, Windows 자식·워커 중단 복구다. 빠르게 끝난 변환 프로세스의 종료 경계와 환경 키 순서가 바뀐 profile 해시의 안정성도 확인했다. 별도 wheel 환경의 Mock·로컬 대역 실행은 설치 시험으로 구분한다.

실제 모델 품질·지연·VRAM·메모리·기기/dtype·모델 파일 동일성은 미검증이다. 기존 v1 merge·LLM 위치 판별·후보 참조·클라우드 응답 매핑·예산 실측은 P6 후속, LAN은 P7이다. 실제 추론은 사용자가 Python·모델 경로를 정한 뒤 작은 합성/승인된 음성으로 별도 검증한다.
