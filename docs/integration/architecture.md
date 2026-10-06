# Desktop MVP 아키텍처

이 문서는 승인된 설계와 사용자 수정사항을 반영한 첫 구현의 기준이다.

## 현재 구현 범위

PCM WAV 선택 → 관리 폴더로 가져오기 → Mock 전사 → B가 표시한 검토 구간만 교정
→ Mock 병합 → 비교 화면 → Snapshot JSON 저장 → 최근 결과 복원 / UTF-8 TXT 내보내기.

subprocess Adapter와 JSON v1 초안 계약은 JVM fixture로 검증한다.
실제 음성 인식, B/C 실제 모델 연결, Room, Android 전용 기능, Cloud STT, 적응 루프는 후속 단계다.
음성 파일은 실제로 가져오지만 Mock STT는 음성을 인식하지 않고 고정 샘플 결과를 반환한다.
화면에 이를 명시한다. Desktop 결과는 앱 종료 후에도 JSON에 남는다.
기존 MockAppContainer는 InMemory 저장소를 사용하는 개발·테스트 조립으로 유지한다.
DesktopAppContainer는 JsonMockTranscriptionService를 사용하여 jvmMain/resources/mock/scroll-transcript.json의
36개 구간을 읽는다. 이후 교정·병합·Snapshot JSON 저장은 기존 파이프라인으로 처리한다.
JSON은 입력 음성과 무관한 UI 스크롤 검증 데이터이며, 기존 공통 4구간 Mock은 단위 테스트용으로 유지한다.

## 계층과 의존성

```text
app/desktopApp: 실행 진입점과 의존성 조립
    → app/shared: Presentation, Mock 서비스, Repository 구현
        → core: Domain 모델, 서비스/저장소 계약, Application UseCase
```

공유 commonMain에는 JVM 파일 API나 ProcessBuilder를 넣지 않는다.
JVM 파일 구현과 Desktop 의존성 조립은 shared/jvmMain에 둔다.
현재 JVM 전용 공유 소스셋 이름은 desktopMain 대신 jvmMain이다.
기존 플랫폼 템플릿은 유지하되 이번 검증 대상은 Desktop JVM이다.
공통 화면은 TranscriptScrollbars Presentation 슬롯과 목록/텍스트의 스크롤 상태를 제공한다.
DesktopTranscriptScrollbars가 Compose Desktop 스크롤바를 연결하며, 두 영역은 독립적으로 이동한다.
오버플로가 있는 경우에만 스크롤바를 표시하고 텍스트와 열 제목에 동일한 여백을 확보한다.
검색어와 검토 필터는 화면의 Presentation 상태로만 보관한다. 원본·현재 결과 텍스트를 함께 검색하며
검토 필터와 교집합으로 목록을 표시한다. 필터 변경 시 목록을 위로 이동하고 표시/전체 수를 구분한다.
전체 병합 결과와 TXT 내보내기에는 필터를 적용하지 않는다. ViewModel·Application·Domain 계약은 유지한다.

### 파일 선택 경계

FileRef와 AudioAsset은 core의 플랫폼 독립 모델이다.
FilePicker는 Presentation/Platform 경계에서 구현한다.
선택한 FileRef를 ImportAudioUseCase에 넘기며,
ImportAudioUseCase가 FilePicker를 직접 호출하지 않는다.
DesktopFilePicker는 Windows에서 JNA를 통해 COM IFileOpenDialog/IFileSaveDialog를 사용하고
선택한 경로를 로컬 file URI로 변환한다. 마지막으로 선택한 폴더를 앱 실행 동안 기억한다.
COM 객체는 선택창마다 별도의 STA 스레드에서 생성·해제하며 부모 창 HWND를 전달한다.
WAV/TXT 필터, 기본 TXT 확장자, 덮어쓰기 확인은 Windows 대화상자가 처리한다.
선택창 취소는 null이며 Windows COM 실패를 구형 선택창으로 숨기지 않는다.
다른 Desktop 플랫폼에서는 AWT FileDialog를 사용한다. JNA 의존성은 jvmMain에만 둔다.
App이 선택창을 호출하고 ViewModel이 ImportAudioUseCase에 FileRef를 전달한다.
DesktopAudioDropArea는 Compose drop target에서 AWT 파일 목록을 받으며 같은 importFile 흐름으로 연결한다.
드롭은 화면 전체에서 WAV 한 개만 받고 복사 동작으로 처리한다. 처리/파일 작업/선택창이
진행 중이면 차단하고 메시지를 표시한다. 드래그가 들어온 동안만 테두리와 안내를 표시한다.
공통 Presentation의 AudioDropArea 슬롯으로 주입하므로 native event는 Desktop 경계를 벗어나지 않는다.
Domain/Application/ViewModel 계약은 drag & drop 추가로 변경하지 않는다.
core의 FileService 계약은 가져오기/텍스트 쓰기만 담당하고 선택창을 알지 못한다.
DesktopFileService는 PCM WAV를 관리 폴더로 복사해 크기, SHA-256, 길이를 계산한다.
저장된 참조는 managed:audio/<UUID>.wav이며 플랫폼 구현만 실제 경로로 해석한다.

### 서비스 계약

- TranscriptionService.transcribe(request): Transcript
- CorrectionService.correct(request): 구간별 교정 결과
- TranscriptMergeService.merge(request): MergedTranscript

모든 연산은 suspend 계약이다. 전사 서비스가 confidence와 ReviewDecision을
Segment에 함께 반환하므로 별도 selectReviewSegments API는 없다.
ProcessAudioUseCase는 ReviewDecision.required로 대상만 추려 C에 전달한다.
신뢰도 기준을 앱에서 다시 계산하거나 B의 판단을 변경하지 않는다.

병합 알고리즘의 담당은 B다. MockTranscriptMergeService는 개발용 대역이며,
향후 B Adapter로 교체한다. UseCase는 병합 호출 순서와 결과 보존을 관리한다.
첫 MVP의 병합 계약은 원본 구간 순서를 유지하고, 선택 후보가 없는 구간에 원본을 사용한다.
구간 재분할이나 선택되지 않은 텍스트 변경은 이 버전의 계약에 포함하지 않는다.

### 모델

- AudioAsset: 입력 음성의 식별자, FileRef, 표시 이름, 선택적인 크기/SHA-256/길이
- Transcript: 한 번의 전사, 음성, 원본 구간, STT 모델 버전
- Segment: 불변 원문, 시간(ms), confidence, ReviewDecision
- ReviewDecision: B가 판단한 검토 필요 여부와 이유
- CorrectionCandidate: 구간별 후보, 출처, 교정 모델 버전
- SegmentSelection: 현재 적용 후보와 자동/사용자 선택 주체. candidateId가 null이고 origin이 USER이면 원본 확정
- TranscriptSnapshot: 원본과 별도 후보/선택/실패/병합 결과의 저장 묶음

Segment ID는 해당 Transcript 안에서 유일하다. 외부 연동은 transcript_id와
segment_id를 함께 사용한다. 재전사는 새 Transcript ID를 생성한다.
원본 STT를 후보로 덮어쓰지 않는다. InMemory와 Snapshot JSON 저장소는 동일 Transcript의 원본 변경을 거부한다.
후보와 선택 결과만 별도로 갱신한다.

현재 자동 정책은 C가 반환한 첫 후보를 선택한다. SelectionOrigin.AUTOMATIC이며
사용자 확인이나 검증된 적응 라벨로 간주하지 않는다.
ReviewSegmentUseCase는 완료된 Snapshot의 검토 구간에 사용자 선택을 기록하고,
같은 TranscriptMergeService 계약으로 전체 결과를 재병합한다. 후보를 선택하지 않는 원본 확정도 별도 선택으로 남긴다.
원본·후보·다른 구간의 선택·실패 기록은 보존한다. 병합 결과 검증과 저장에 성공한 뒤 ViewModel 결과를 갱신한다.
실패 시 이전 Snapshot과 화면 결과를 유지하고, 처리 중에는 중복 검토·전사·복원·내보내기를 차단한다.
UI는 후보 목록과 현재 결과를 구분하고, 사용자 확정/자동 선택 미확정을 표시한다.
검토 필터는 B의 ReviewDecision을 유지하므로 확정한 대상도 포함한다. 확정 결과를 학습 데이터로 사용하지 않는다.
confidence 값은 종류와 함께 보존한다. 임의로 정확도 확률로 표시하지 않는다.

## 처리와 실패

전사 → 원본 저장 → 선택 구간 교정 → 후보/선택/실패 저장 → 병합 → 결과 저장.

교정 대상이 없으면 C 호출을 생략한다. 부분 교정 실패는 해당 원본을 유지하며
다른 후보는 계속 병합한다. 교정 모듈 전체 실패나 계약에 맞지 않는 응답은
대상 구간의 실패로 기록하고 원본으로 완료한다.
병합 실패는 원본과 후보를 보존하고 실패 상태를 표시한다.
취소는 일반 오류로 변환하지 않고 coroutine 취소를 전파한다.

ProcessingStage와 UiState로 진행/완료/부분 실패/실패/취소를 관리한다.
ViewModel이 작업 Flow를 한 번 수집하고, 중복 클릭을 차단한다.
백분율 대신 실제 처리 단계를 표시한다.
현재 '다시 처리'는 새 전사 ID로 전체 Mock을 재실행한다.
실패 구간만 재시도하는 기능은 아직 없다.

PipelineJob은 향후 작업 ID, 시도, 복구 이력을 저장하는 설계 항목으로 남긴다.
첫 Mock에는 영속 Job 시스템이나 작업 큐를 구현하지 않는다.

## 저장 확장

```text
InMemoryTranscriptRepository (개발·테스트)
    → SnapshotJsonTranscriptRepository (현재 Desktop)
    → Room KMP + SQLite
```

Snapshot JSON은 구조화된 구간 오류가 있으면 schema_version: "1.2", 원본 확정 선택만 있으면 "1.1", 그 외에는 "1.0"을 명시한다.
세 버전을 모두 읽으며 기존 1.0·1.1 결과도 그대로 복원·검토할 수 있다. 1.1 이상은 SelectionData.candidateId에 null을 허용한다.
1.2는 구간 오류의 code/message/retryable을 보존하며 이전 결과에서 없는 code·retryable은 null(알 수 없음)로 읽는다.
null은 USER 원본 확정에만 허용하고 자동 선택의 null 또는 다른 구간 후보 연결은 거부한다.
임시 파일 작성 후 교체하며, 저장용 버전은 subprocess 통신 버전과 독립적이다.
저장용 DTO는 B/C 통신 DTO와 분리한다.
Desktop 기본 경로는 %LOCALAPPDATA%/Capstone이다.
audio/에는 복사한 음성을, transcripts/<Transcript ID>.json에는 결과를 저장한다.
개발·테스트에서는 JVM 속성 capstone.dataDir로 저장 위치를 변경할 수 있다.
저장 때마다 임시 파일을 작성·flush하고 교체하며, 파일 시스템이 원자 교체를
지원하지 않으면 일반 교체로 대체한다. 전원 장애에 대한 DB 수준의 보장은 아직 없다.
원본 저장, 후보 저장, 병합 결과 저장은 기존 파이프라인의 각 단계에서 수행한다.
실패/취소된 작업은 마지막으로 저장된 중간 결과를 복원할 수 있다.
영속 Job 상태나 자동 재개는 제공하지 않는다. 재실행은 새 Transcript ID를 만든다.
앱 시작 또는 '최근 결과' 버튼은 수정 시간이 가장 최근인 JSON 하나를 읽는다.
파일 버전/식별자/구간 연결/선택/병합을 검증하며, 손상 또는 미지원 버전이면 오류를 표시한다.
현재 결과는 복원 실패로 지우지 않는다. 전체 이력 탐색 화면은 후속 범위다.
TXT 내보내기는 저장된 병합 결과만 사용하며 UTF-8과 마지막 개행으로 작성한다.
PCM WAV만 가져올 수 있고 MP3/압축 WAV/형식 변환은 아직 지원하지 않는다.
Room은 공통 Entity/DAO/Repository와 플랫폼별 DB builder로 도입한다.
DB에는 텍스트/메타데이터/관계/파일 참조를 두고 대용량 파일은 파일 시스템에 둔다.
B/C는 앱 DB를 직접 수정하지 않는다.

Room 도입은 가능하면 2026-10-16 MVP 안에 진행하되,
문제가 생겨도 파일 저장으로 전체 파이프라인을 시연할 수 있게 한다.
Room을 commonMain에 넣기 전 기존 Web 타깃과 의존성 경계를 정리해야 한다.

## 다음 구현 순서

1. 구현된 [subprocess 초안 계약](../../app/docs/subprocess-protocol.md)을 B/C 담당자와 확정한다.
2. B 실제 STT·ReviewDecision·병합과 C 교정을 각각 Adapter에 연결한다.
   지원 음성 형식과 confidence 의미는 팀 계약에 맞춘다.
3. Room KMP 저장소를 추가한다. 도입 문제가 있으면 JSON 저장소로 시연을 유지한다.

## subprocess v1 계약

구현된 Adapter는 첫 버전부터 다음 식별 필드를 유지한다.
내부 언어와 프레임워크는 B/C가 결정하며 앱은 아래 프로토콜과 Domain 계약에만 의존한다.

- stdin: UTF-8 단일 JSON request. 전송 후 입력 스트림을 닫는다.
- stdout: UTF-8 단일 JSON result. 로그를 섞지 않는다.
- stderr: 진단 로그. stdout과 동시에 소비한다.
- schema_version: 호환성 확인용 버전(초기 "1.0")
- request_id: 요청/응답 일치 확인
- transcript_id: 전사 묶음 식별
- operation: transcribe / correct / merge
- 성공/실패, 모델/설정 버전 및 구간별 식별 정보를 명시한다.

요청 예시(플랫폼 Adapter가 FileRef를 실제 경로로 해석한다):

```json
{
  "schema_version": "1.0",
  "request_id": "req-001",
  "transcript_id": "tr-001",
  "operation": "transcribe",
  "payload": { "audio_path": "D:/audio/lecture.wav", "audio_id": "audio-001", "language": "ko" }
}
```

응답 예시:

```json
{
  "schema_version": "1.0",
  "request_id": "req-001",
  "transcript_id": "tr-001",
  "operation": "transcribe",
  "status": "success",
  "producer": { "model_version": "stt-v1", "config_version": "config-v1" },
  "payload": {
    "segments": [{
      "segment_id": "s-1",
      "start_ms": 0,
      "end_ms": 4200,
      "original_text": "패팻 소자의 특성",
      "confidence": { "value": 0.51, "kind": "normalized_stt_score" },
      "review": { "required": true, "reasons": ["low_confidence"] }
    }]
  }
}
```

ProcessRunner/통신 DTO/mapper는 Data·Platform 안에 둔다. UI와 Domain에는 raw JSON을 전달하지 않는다.
추후 NDJSON을 지원할 때는 이 Adapter의 읽기/이벤트 변환 부분을 교체한다.
단일 JSON 응답 단계에서는 중간 구간 진행률/구간별 crash 복구를 제공한다고 주장하지 않는다.

B/C와 지원 음성 형식, confidence 의미, 구간 ID, 교정 실패 표현, 병합 계약,
실행 명령, timeout, 취소 및 모델/설정 버전을 합의한 뒤 실제 모델에 Adapter를 연결한다.
## C 요청의 원본 문맥과 용어

Application은 B 전체 원본 목록에서 review.required 구간을 CorrectionTarget으로 구성한다.
각 대상에 바로 앞뒤 원본 Segment 1개씩의 SegmentContext(segmentId, text)를 연결한다.
문맥에 검토 대상이 아닌 구간도 포함하며 문장 분할이나 교정 후보 반영을 하지 않는다.
첫/마지막 구간의 없는 문맥은 빈 목록으로 전달한다.

CorrectionRequest는 transcriptId, targets, terms를 갖는 플랫폼 독립 계약이다.
작업별 terms는 ProcessAudioUseCase의 선택 인자로 전달하며 기본값은 빈 목록이다.
Domain 원본 Segment는 유지하고, Data Adapter에서 targets/context_before/context_after/terms JSON으로 변환한다.
B transcribe/merge 요청과 저장 Snapshot 형식은 그대로 유지한다.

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
