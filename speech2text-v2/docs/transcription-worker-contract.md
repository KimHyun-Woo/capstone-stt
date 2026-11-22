# 음성 전사 워커 파이프 계약 v1

2026-11-22 구현. 기본 호출 방식을 파일별 CLI 인자에서 상주 워커의 stdin/stdout 파이프로 변경했다. 파일 입력 필드와 최종 전사 JSON은 유지하며, 요청별 성공·실패와 워커 프로세스의 종료를 분리한다.

## 1. 실행과 수명

```powershell
.\.venv\Scripts\python.exe -m transcription_pipeline
```

부모 프로그램이 위 명령을 stdin/stdout/stderr 파이프와 함께 실행한다. `python -m transcription_pipeline.worker`도 같은 진입점이다. 워커에는 파일 경로 CLI 옵션을 전달하지 않는다. 기존 단일 파일 실행은 `python -m transcription_pipeline.cli --audio-path ... --output-path ...`로 보존한다.

터미널에서 직접 대화식으로 입력하는 모드는 제공하지 않는다. stdin은 파이프 또는 요청 파일 리다이렉션으로 연결한다.

워커는 파일을 하나씩 순서대로 처리한다. 부모는 요청 한 줄을 쓰고 flush한 뒤 그 응답을 읽으며, stdout과 stderr는 동시에 소비한다. 별도 서버·포트·named pipe 이름·로그인·프로필 파일은 없다.

| 자원 | 수명 |
|---|---|
| pyannote PyTorch CPU 모델 | 첫 VAD 필요 시 로딩하고 워커가 종료할 때까지 유지. |
| Whisper 모델·토크나이저 | 첫 음성 청크 필요 시 로딩하고 워커가 종료할 때까지 유지. |
| BF16·배치 설정 | 현재 내부 기본값 BF16 지원 GPU에서 BF16, batch 16, beam 3. |
| 표준 WAV·청크·STT 결과 | 파일 작업 하나의 지역 데이터. 다음 요청에 재사용하지 않음. |
| 모델 로드 실패 | 완전히 초기화되지 않은 모델을 캐시하지 않음. |
| 모델 상태가 불확실해진 오류 | 실패 응답 후 워커 종료. 부모가 새 워커를 실행. |

무음 파일만 처리하면 Whisper를 로딩하지 않는다. OOM 배치 축소는 해당 파일 안에서만 적용하고 다음 파일은 내부 기본 배치로 시작한다.

EOS 없이 생성 한도를 소진했거나 전체 생성 텍스트 바이트열이 잘못된 UTF-8인 청크에는 [1회 4분할 복구·재실패 제외](transcription-truncation-recovery.md)를 적용한다. 두 원인은 분할 한도를 공유하며 예상 가능한 청크 결과로 처리해 워커를 종료하지 않는다. 이 정책까지 완료해 검증·저장한 파일도 ok:true다. 제외한 하위 구간·사유·개수는 stderr에 기록하며 요청·응답과 최종 전사 JSON 필드는 늘리지 않는다.

## 2. 메시지 프레이밍

| 항목 | 규약 |
|---|---|
| 형식 | UTF-8, BOM 없는 NDJSON. 한 줄에 JSON 객체 하나. |
| 요청 구분 | LF로 끝난 요청만 완결된 요청이다. 입력 CRLF도 허용. |
| 출력 구분 | 응답 한 개를 LF로 끝내고 즉시 flush. |
| 요청 크기 | 끝 LF를 포함해 최대 256 KiB. |
| 읽기 단위 | OS read 한 번을 메시지 하나로 간주하지 않음. 분할된 UTF-8·부분 줄·여러 줄을 복원. |
| 요청 순서 | 응답은 요청 순서와 대응. v1은 순차 요청/응답이므로 request_id 없음. |
| stdout | 응답만 기록. 시작·준비·종료 이벤트나 진행률을 추가하지 않음. |
| stderr | 진행 상황, 모델 로드, 경고, 실패 진단. 성공 작업에서도 로그가 있을 수 있음. |

빈 줄도 요청으로 해석해 INVALID_REQUEST로 응답한다. stdout만 읽고 stderr를 방치하면 로그 파이프 때문에 작업이 멈출 수 있으므로 부모는 두 스트림을 동시에 읽어야 한다.

## 3. 요청

```json
{"audio_path":"D:/audio/a.mp3","output_path":"D:/results/a.json"}
```

정확히 `audio_path`, `output_path` 두 필드를 받는다. 둘 다 비어 있지 않은 문자열이어야 한다. 중복 필드, 알 수 없는 필드, NUL, 잘못된 UTF-8·Unicode escape, JSON이 아닌 데이터는 거부한다. 언어·모델·메타데이터·상태 필드는 추가하지 않는다.

원시 파이프에서 상대 경로는 **워커 시작 시 작업 디렉터리**를 기준으로 고정한다. 한 요청마다 cwd를 전달하거나 작업 도중 프로세스 cwd를 바꾸지 않는다. 아래 Python 클라이언트는 편의를 위해 호출 부모의 현재 디렉터리에서 경로를 절대 경로로 바꿔 전송한다.

기존 MP3·FLAC·WAV 지원, 출력 부모 존재 요구, OUTPUT_EXISTS·비덮어쓰기 규칙과 ko·mono 16 kHz·단어 중심 시간·토큰 NLL 요구는 유지한다.

## 4. 응답과 종료 코드

성공 응답:

```json
{"ok":true}
```

파일 실패 응답:

```json
{"ok":false,"code":"OUTPUT_EXISTS","message":"Output path already exists: D:/results/a.json"}
```

`ok:true`는 해당 파일의 모든 필수 처리·검증·최종 JSON 저장이 끝났음을 뜻한다. 응답의 상태·진단 필드는 **전사 결과 파일 밖의 통신 규약**이며 최종 `segments/tokens/words` JSON에는 추가하지 않는다.

| 상황 | 응답 | 워커 수명·종료 |
|---|---|---|
| 파일 성공 | ok:true | 다음 요청 수신. |
| 경로·형식·디코딩·점수·기존 출력 등 파일 실패 | ok:false, 진단 코드 | 작업 임시 자원 정리 후 다음 요청 수신. |
| batch 1에서도 OOM | ok:false, STT_OOM | 실패 trace·캐시를 해제하고 상태가 정상이라면 다음 요청 수신. |
| 완결된 줄의 JSON·필드 오류 | ok:false, INVALID_REQUEST | 다음 요청 수신. 모델 실행 없음. |
| 요청 크기 초과 | ok:false, REQUEST_TOO_LARGE | 종료 1. 남은 바이트를 다음 요청으로 추정하지 않음. |
| 줄 중간 EOF | ok:false, INCOMPLETE_REQUEST | 종료 1. 불완전 요청은 실행하지 않음. |
| 예상하지 못한 내부·모델 RuntimeError | ok:false, WORKER_FATAL | 종료 1. 같은 세션으로 다음 파일을 실행하지 않음. |
| 정상 EOF | 추가 응답 없음 | 이미 수신한 완결 요청을 처리한 후 모델 해제, 종료 0. |
| 응답 파이프 단절 | 전달 가능한 응답 없음 | 종료 1. 확정한 결과는 보존. |

파일 실패가 있어도 이후 정상 EOF로 끝나면 워커 종료 코드는 0이다. 부모는 **각 응답의 ok로 파일 성공을 판정**하고 워커 종료 코드로 전체 파일의 성공 여부를 추정하지 않는다.

정상적인 전사 결과를 확정한 뒤 모델 캐시 정리에서 안전한 재사용이 불가능해지면 해당 요청의 ok:true를 유지하고 워커는 종료 1로 끝낸다. 이미 확정한 파일을 되돌리거나 실패 JSON으로 교체하지 않는다. 이때 이후 요청을 위해 새 워커가 필요하다.

## 5. 종료·취소와 응답 유실

권장 정상 종료는 부모가 stdin을 닫는 것이다. 처리 중인 파일은 마친 뒤 응답하고, EOF를 읽으면 모델을 해제하고 종료한다. v1에는 파일별 취소 메시지나 동시 파일 처리가 없다.

SIGINT·SIGTERM은 지원되는 환경에서 워커 전체 취소 요청으로 처리한다. 대기 중에도 취소를 관측하고 종료 1로 끝낸다. 실행 중인 FFmpeg는 종료하고 GPU 작업은 제어가 돌아온 뒤 취소를 관측한다. 확정 전 취소는 CANCELLED, 확정 후 도착한 요청은 완성된 결과를 유지한다. OS의 강제 프로세스 종료는 정상 정리를 보장하지 않는다.

최종 파일 공개 직후 응답 전 프로세스가 죽을 수 있다. 응답을 받지 못한 요청은 부모 관점에서 성공·실패 미확정이며, 기존 출력은 보존한다. 자동 삭제·덮어쓰기·재전송·자동 성공 간주는 하지 않는다.

## 6. 부모 프로그램용 Python 클라이언트

[client.py](../transcription_pipeline/client.py)의 WorkerClient가 워커 생성, 순차 호출, 응답 확인, 로그 병렬 소비와 EOF 종료를 제공한다.

```python
from transcription_pipeline.client import WorkerClient

# 출력 부모 디렉터리는 호출 프로그램이 미리 준비한다.
with WorkerClient() as worker:
    first = worker.transcribe("D:/audio/a.mp3", "D:/results/a.json")
    second = worker.transcribe("D:/audio/b.flac", "D:/results/b.json")
    print(first, second)  # 각 응답의 ok를 확인한다.
```

기본 응답 대기 제한은 없다. `timeout=120`처럼 지정하면 응답 대기 시간 초과 시 클라이언트가 워커를 종료하고 WorkerConnectionError를 발생시킨다. 이 경우 해당 파일 결과는 미확정이다. 작업을 자동 재시도하지 않는다. 로그 콜백이 실패해도 stderr 소비는 계속하여 파이프가 막히지 않게 한다.

상위 프로그램이 직접 구현한다면 subprocess.Popen에 stdin/stdout/stderr PIPE를 지정하고, 요청을 UTF-8 바이트로 기록·flush하며 별도 작업에서 stderr를 계속 읽으면 된다. 프로세스와 파일의 상태는 워커 응답 및 위 종료 규칙으로 판단한다.

## 7. 구현과 검증

핵심 파일은 [worker.py](../transcription_pipeline/worker.py), [PipelineSession](../transcription_pipeline/runner.py), [client.py](../transcription_pipeline/client.py)다. 모델 초기화는 완료한 뒤에만 세션에 연결한다. Python stdout, C 런타임 stdout, Windows 표준 출력 핸들을 stderr로 돌리고 별도 보관한 응답 파이프에만 JSON을 쓴다.

Windows에서는 stdin을 막은 채 CRT read를 유지하면 NumPy 확장 초기화와 대기가 겹치는 문제가 재현됐다. [PeekNamedPipe](https://learn.microsoft.com/en-us/windows/win32/api/namedpipeapi/nf-namedpipeapi-peeknamedpipe)로 읽을 바이트를 확인하고 같은 입력 스레드에서 해당 바이트만 읽도록 수정했다. 익명 파이프의 유효한 읽기 핸들을 사용하며, 여러 스레드가 같은 입력을 동시에 읽지 않는다.

검증 명령:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -X utf8 validate_transcription_worker.py --full
```

실제 워커 검증에서 한 프로세스로 무음→짧은 음성→출력 충돌→손상 파일→짧은 음성→전체 녹음→짧은 음성→무음을 처리했다. pyannote·Whisper 로딩은 각각 1회였다. 첫 음성은 약 23.32초, 같은 음성의 후속 요청은 약 0.46–0.47초, 이미 로딩한 모델로 C221236 전체는 약 35.22초였다. 요청 기록부터 응답까지의 현재 환경 1회 실행값이며 변환·VAD·병합·저장도 포함한다.

C221236의 최종 JSON은 기존 프로토타입과 객체 전체가 정확히 일치했다. 152개 세그먼트의 텍스트뿐 아니라 토큰 ID·NLL·시간·참조도 일치하므로, 앞서 측정한 C221236 WER·CER·형태소 지표도 유지한다. 오류 뒤 다음 요청이 성공했고 기존 출력 바이트·입력 오디오를 보존했으며 정상 EOF 종료는 0이었다.

현재 체크아웃의 시험은 [README 검증 절](../README.md#검증)에 따른다. 이전 STTP 검증 범위와 코드 해시는 [source-provenance.json](../source-provenance.json)에 기록했다. 새 웹 통합 시험은 별도다.
