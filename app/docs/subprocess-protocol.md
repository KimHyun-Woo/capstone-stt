# B/C subprocess v1 — 구현된 초안 계약

이 계약은 앱 Adapter와 JVM fixture에서 검증한다. B/C 담당자와 실제 실행 명령,
지원 형식, confidence 의미, 모델 설정을 합의하기 전까지 팀의 최종 계약으로 간주하지 않는다.
실제 STT·LLM은 연결하지 않았으며 Desktop의 기본 처리 경로는 기존 Mock이다.

C 요청은 `targets`(대상 Segment + 앞뒤 인접 원본 Segment 문맥 배열)와 `terms` 용어 목록으로 구현됐다.
현재 범위는 앞뒤 1개씩이다. [팀 전달 문서와 JSON 예시](team-integration-handoff.md)의 요청 형식과 일치한다.
모든 operation의 schema_version은 사용자 수정본대로 "1.0"을 유지한다.
전체/구간별 오류의 `code`, 원문 `message`, Boolean `retryable`을 Domain·UI·JSON 저장에 보존한다.
오류 응답에서 retryable 누락·null·문자열·숫자는 거부한다. 과거 저장 결과의 없는 retryable은 null(알 수 없음)로 읽는다.
저장소의 `correction/main.py`는 이전 segments/문자열 문맥 계약이므로 새 targets 요청과 바로 호환되지 않는다.
실제 연결 전에 C 실행체의 계약을 맞춰야 한다. B 전사·병합 payload는 유지한다.

## 실행과 스트림

- 작업별로 프로세스를 한 번 실행하고 결과 하나를 받은 뒤 종료한다.
- 실행 명령은 `ProcessCommand(listOf(executable, argument1, ...), workingDirectory)`로 전달한다.
  인자에 공백/한글 경로를 그대로 넣는다. 셸 문자열로 결합하지 않는다.
- stdin: UTF-8 JSON 객체 하나. 앱은 작성 후 flush하고 stdin을 닫는다.
- stdout: UTF-8 JSON 객체 하나. 앞뒤 공백/개행은 허용하지만 로그나 두 번째 JSON은 거부한다.
- stderr: 진단 로그. stdout과 동시에 읽으며 결과 파싱에 섞지 않는다.
- 성공 및 구조화된 실패 응답은 종료 코드 0을 사용한다. 비정상 종료 코드는 프로세스 실패다.
- Windows Python은 UTF-8 스트림을 명시하고, Java도 PrintStream의 인코딩을 명시한다.
- stdout NDJSON과 지속 실행 worker는 이번 버전에 포함하지 않는다.

기본 제한은 요청 8 MiB, 결과 8 MiB, 보관 로그 64 KiB, 실행 후 교환 시간 120초다.
`ProcessLimits`로 변경할 수 있다. 제한을 넘은 stdout은 오류로 처리하고 프로세스를 정리한다.
stderr는 제한 이후에도 계속 읽어 막힘을 방지하고, 로그 sink에 잘림 여부를 전달한다.
기본 로그 sink는 저장하지 않으므로 실연동 시 별도 진단 sink를 주입한다.
timeout·취소·입출력 실패 시 실행한 프로세스와 관찰한 자손을 강제 종료하고 스트림을 닫는다.
Windows Job Object 기반 완전한 프로세스 트리 격리는 아직 제공하지 않는다.
부모가 종료하기 전에 분리되어 관찰되지 않은 자손까지 종료한다고 보장하지 않는다.

## 공통 envelope

모든 요청·응답은 다음 네 필드를 일치시킨다.

| 필드 | 의미 |
|---|---|
| `schema_version` | 정확히 `"1.0"` |
| `request_id` | 호출마다 생성되는 UUID. 응답은 그대로 반사 |
| `transcript_id` | 앱이 생성한 전사 ID. 응답은 그대로 반사 |
| `operation` | `transcribe`, `correct`, `merge` |

요청에는 `payload` 객체가 필요하다. 성공 응답에는 `status: "success"`,
`producer.model_version`, `producer.config_version`, `payload`가 필요하다.
두 producer 버전은 비어 있을 수 없다. 전사의 model_version은 Domain에 연결한다.
config_version은 통신 응답에서 검증하지만 아직 Snapshot Domain에 저장하지 않는다.
알 수 없는 추가 필드는 허용하되 버전·식별자·필수 필드·구간 관계는 검증한다.

실패 응답은 `status: "error"`와 비어 있지 않은 `error.code`, `error.message` 및 Boolean `error.retryable`을
반환하며 payload를 포함하지 않는다. 앱은 code와 message를 합친 문자열로 저장하지 않고 각각 보존한다. 예:

```json
{
  "schema_version": "1.0",
  "request_id": "req-001",
  "transcript_id": "tr-001",
  "operation": "transcribe",
  "status": "error",
  "error": { "code": "MODEL_UNAVAILABLE", "message": "모델을 불러올 수 없습니다.", "retryable": false }
}
```

이하 예시의 request_id는 설명용이다. 실제 값은 앱 요청을 그대로 사용한다.

## B: 전사

요청:

```json
{
  "schema_version": "1.0", "request_id": "req-001",
  "transcript_id": "tr-001", "operation": "transcribe",
  "payload": {
    "audio_path": "D:/audio/lecture.wav", "audio_id": "audio-001", "language": "ko"
  }
}
```

응답:

```json
{
  "schema_version": "1.0", "request_id": "req-001",
  "transcript_id": "tr-001", "operation": "transcribe", "status": "success",
  "producer": { "model_version": "b-stt-v1", "config_version": "b-config-v1" },
  "payload": {
    "segments": [{
      "segment_id": "s-1", "start_ms": 0, "end_ms": 4200,
      "original_text": "패팻 소자의 특성",
      "confidence": { "value": 0.51, "kind": "normalized_stt_score" },
      "review": { "required": true, "reasons": ["low_confidence"] }
    }]
  }
}
```

confidence가 없으면 명시적으로 `null`을 반환한다. 앱이 확률로 다시 해석하지 않는다.
시간은 ms이며 start ≥ 0, end > start, 시작 시간 순서와 구간 ID 유일성을 검증한다.
검토 판단은 B의 review.required를 그대로 사용하며 별도 검토 선택 API는 없다.
무음인 경우 빈 segments를 반환할 수 있다.

## C: 검토 구간 교정

요청 envelope의 operation은 `correct`다. payload는 `targets` 배열과 `terms` 배열이다.
각 target은 `segment`, `context_before`, `context_after`를 가진다.
segment에는 B 원본의 ID·시간·텍스트·confidence·review를 그대로 담으며 review.required인 구간만 대상에 포함한다.
문맥은 전체 원본 전사 목록에서 바로 앞뒤 Segment 1개씩의 `{segment_id, text}`를 배열로 전달한다.
검토가 필요 없는 이웃도 문맥에 포함하고, 여러 문장인 Segment는 텍스트를 분할하지 않는다.
교정 후보나 이전 교정 결과는 문맥에 사용하지 않는다. 문맥이 없으면 `[]`로 전달한다.
검토 대상이 없으면 C를 호출하지 않는다.

용어는 작업별 `ProcessAudioUseCase(request, terms = listOf("FeFET", "RAG"))`로 전달한다.
목록은 호출 시 복사하며 다음 작업에 자동 재사용하지 않는다. 기본값은 `[]`이고 현재 UI도 빈 목록을 사용한다.
[전체 요청 예시](integration-examples/03-c-correct-request.json)를 참고한다.

성공 payload 예시:

```json
{
  "outcomes": [{
    "segment_id": "s-1", "status": "corrected",
    "candidates": [{
      "candidate_id": "tr-001/s-1/c-1", "segment_id": "s-1",
      "text": "FeFET 소자의 특성", "source": "local_llm", "model_version": "c-llm-v1"
    }]
  }]
}
```

구간마다 정확히 하나의 outcome이 필요하다. 순서는 달라도 되며 누락·중복·추가 구간을 거부한다.
candidate_id는 해당 응답에서 유일해야 하고 후보의 segment_id는 outcome과 일치해야 한다.
source는 `local_llm`, `cloud_stt`, `user`를 Domain enum으로 매핑한다.
이 매핑 자체는 Cloud 기능 구현을 의미하지 않는다.

| status | 규칙 |
|---|---|
| `corrected` | 후보 한 개 이상, error 없음 |
| `unchanged` | 후보 없음, error 없음 |
| `failed` | 후보 없음, `error: {code, message, retryable}` 필요 |

전체 프로세스/프로토콜 실패는 기존 UseCase가 대상 구간의 교정 실패로 기록하고 원본을 유지한다.
coroutine 취소는 실패 outcome으로 바꾸지 않고 전파한다.
자동 정책은 첫 후보 선택이며 사용자 확정과 구분한다. 사용자는 이후 후보 적용 또는 원본 유지를 확정할 수 있다.

## B: 병합

operation은 `merge`다. payload는 다음 형태다.

```json
{
  "segments": [{
    "segment_id": "s-1", "start_ms": 0, "end_ms": 4200,
    "original_text": "패팻 소자의 특성", "confidence": null,
    "review": { "required": true, "reasons": [] }
  }],
  "candidates": [{
    "candidate_id": "tr-001/s-1/c-1", "segment_id": "s-1",
    "text": "FeFET 소자의 특성", "source": "local_llm", "model_version": "c-llm-v1"
  }],
  "selections": [{
    "segment_id": "s-1", "candidate_id": "tr-001/s-1/c-1", "origin": "automatic"
  }]
}
```

선택 주체 origin은 `automatic` 또는 `user`다.
사용자의 원본 확정은 로컬 Snapshot에 candidateId: null, origin: USER로 기록한다.
v1 병합 요청에서는 해당 선택을 selections 배열에서 제외한다. B는 선택이 없는 구간을 원본으로 병합하며
교정 후보 목록은 그대로 전달한다. 후보 확정은 candidate_id와 origin: user를 전달한다.
따라서 기존 v1.0 통신 형식은 유지하고, 원본 확정 이력은 앱 저장소가 보관한다.
응답의 성공 payload:

```json
{
  "segments": [{ "segment_id": "s-1", "text": "FeFET 소자의 특성" }],
  "text": "FeFET 소자의 특성"
}
```

구간 ID·순서는 원본과 같아야 하며 각 텍스트는 선택 후보 또는 선택이 없는 구간의 원본이다.
전체 text의 줄바꿈/문단 형식은 B 책임이다. 앱은 전체 문자열을 재조립하지 않는다.
원본·후보 관계 검증은 별도 TranscriptMergeService Adapter와 기존 UseCase에서 수행한다.
병합 실패 시 이전에 저장한 원본·후보를 보존한다.

## 실연동 조립 위치

`SubprocessPipeline`은 B 전사, C 교정, B 병합 서비스를 조립한다.
B가 전사와 병합에 같은 명령을 사용하면 bClient 하나를 재사용할 수 있다.
명령이 다르면 mergeClient를 별도로 주입한다.

```kotlin
val bClient = JsonSubprocessClient(bCommand, JvmProcessRunner(bLimits), reportLog)
val cClient = JsonSubprocessClient(cCommand, JvmProcessRunner(cLimits), reportLog)
val pipeline = SubprocessPipeline(bClient, cClient, desktopFiles::resolveAudio)
val processAudio = pipeline.createUseCase(repository)
```

실제 앱 모드 전환 때 DesktopAppContainer의 조립과 화면의 backend 표시를 함께 변경한다.
현재는 실제 명령·모델·설정이 없으므로 기본 앱 조립을 전환하지 않는다.
UI/Application/Domain에는 ProcessBuilder, raw JSON, 실행 명령을 전달하지 않는다.
저장 Snapshot DTO는 이 통신 DTO와 별개다.

## 검증

`scripts/desktop.ps1 -Verify`가 기존 회귀 테스트와 실제 JVM 자식 프로세스 fixture를 실행한다.
Python·모델 설치는 필요 없다. fixture는 고정 문자열을 반환하므로 STT 품질 검증이 아니다.

- 실제 WAV 관리 참조 해석 → 전사 → 검토 구간 교정 → B 병합 → JSON 복원
- confidence/review 보존, 부분 실패·무변경·잘못된 구간 응답
- 버전·request/transcript/operation 불일치, 잘못된 JSON, stdout 로그, 복수 JSON
- 구조화된 오류, 비정상 종료, producer 누락, UTF-8 오류
- 대량 stderr 배출/로그 제한, 요청·stdout 제한, 실행 실패
- stdin을 읽지 않는 프로세스 timeout, 부모·관찰된 자손 취소 정리
- 교정 중 취소와 병합 오류 시 원본/후보 저장 보존

다음은 B/C 담당자와 이 초안을 맞추고 실제 실행 명령을 연결하는 단계다.

## 오류 정보 저장·복원

구간 오류는 Snapshot의 failures에 segmentId, code, 원문 message, retryable을 저장한다.
전체 호출 오류는 전사 전 실패도 표현할 수 있도록 별도 PipelineFailureRepository를 사용한다.
Desktop은 %LOCALAPPDATA%/Capstone/errors/latest.json에 최근 전체 호출 오류 하나를 원자적으로 저장한다.
transcriptId, 입력 AudioAsset, operation, code/message/retryable과 수신 가능한 requestId를 보존한다.
이는 오류 진단 데이터이며 PipelineJob 영속 시스템이나 자동 작업 재개가 아니다.

최근 결과 복원 시 오류와 Snapshot의 transcriptId가 같은 경우에만 함께 표시한다.
전사 자체가 실패하면 오래된 성공 결과를 해당 실패의 결과로 표시하지 않고 오류와 입력 음성만 복원한다.
C 전체 실패는 각 검토 구간에도 같은 오류 정보를 남기고 원본으로 병합을 계속한다.
B 전사·병합 실패는 중단하며 이미 저장한 원본·후보·이전 검토 선택을 유지한다.
취소는 실패로 기록하지 않는다. 오류 파일은 다음 처리/실제 재검토 시 초기화하고 최근 전체 오류 하나만 보관한다.
기존 Transcript Snapshot의 구간 오류는 해당 결과에 남는다.
재검토 성공 후에는 이전 전체 병합 오류를 더 이상 표시하지 않는다.

모듈이 반환한 retryable true/false는 그대로 보존한다. 로컬 프로세스/프로토콜 오류와 과거 저장 결과처럼
근거가 없는 경우 null로 둔다. Boolean 값만으로 자동 재시도하거나 검토 구간만 재처리하지 않는다.
다시 실행은 기존과 같이 새로운 전체 전사를 만든다.
오류 저장 자체가 실패하면 원래 예외를 유지하고 저장 오류를 suppressed 진단으로 연결한다.
오류 데이터 저장이 디스크 장애까지 극복한다고 보장하지 않는다.
