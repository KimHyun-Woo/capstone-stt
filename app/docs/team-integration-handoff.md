# B/C 전달용 구현 요청 — Desktop MVP 통합

갱신 기준: 2026-10-06, 현재 앱 Adapter에 반영된 subprocess 통신 v1.0 전달안.
공유용 전달 문서와 JSON의 기준 경로는 [docs/integration/team-integration-handoff.md](../../docs/integration/team-integration-handoff.md)다.
이 앱 내부 문서는 구현 참고본이며, 최신 전달안은 공유 경로를 확인한다.
팀 합의 전 초안이며, 모델 이름·실행 명령·confidence 의미·지원 음성 형식은 각 담당자가 회신해야 한다.
실제 STT/교정 모델은 아직 연결하지 않았다. 앱 기본 실행은 Mock이다.
상세 계약은 [subprocess-protocol.md](subprocess-protocol.md), 실행 가능한 JSON 예시는 아래 파일을 참고한다.

반영 상태: 이 문서와 예시는 사용자가 수정한 전달 계약을 기준으로 한다.
현재 앱 correct 요청은 `payload.targets`·앞뒤 원본 Segment 1개씩·`payload.terms`를 전달한다.
문맥이 없으면 빈 배열이며 용어는 UseCase의 작업별 terms 인자로 전달한다(기본 []). Desktop 용어 입력 UI는 아직 없다.
앱은 전체·구간 오류의 `code`, `message`, `retryable`을 저장·복원한다. retryable은 JSON Boolean이 필수다. 저장소의 C 실행체는 아직 `payload.segments`를 받으므로,
요청 예시와 앱 Adapter가 일치해도 실제 C 실행체까지 호환되는 것은 아니다.
전달 계약의 schema_version은 사용자 수정본대로 모든 operation에서 `"1.0"`을 유지한다.
실제 연결 전에 C 요청 형식 변경에 대한 앱·B/C 버전 호환 정책을 확정한다.

## 역할과 제출물

| 담당 | 요청할 기능 | 제출물 |
|---|---|---|
| B | `transcribe`: WAV → 원본 Segment + confidence + ReviewDecision | 실행 진입점, 지원 음성 형식, 점수 의미·검토 기준, 실제 입력/결과 샘플 |
| B | `merge`: 전체 원본 + 후보 + 선택 → 구간별 결과 + 전체 문자열 | 별도 병합 계약 구현. 전사와 같은 실행 파일이어도 operation으로 분리 |
| C | `correct`: 검토 대상 Segment + 인접 원본 문맥 + 용어 목록 → 교정 후보 / 무변경 / 실패 | 실행 진입점, 후보 생성 정책, 문맥 범위, 용어 목록 형식, RAG 지식 자료·인덱스 준비 방법, 실제 입력/결과 샘플 |
| 앱 담당 | 파일 선택·관리 복사, 호출 순서, 사용자 확정, 결과 저장·복원·TXT | 기존 Application/Adapter에 연결하고 통합 검증 |

B에게 별도 `selectReviewSegments()` API를 요청하지 않는다. 검토 판단은 전사 응답에 함께 포함한다.
C는 전체 전사 병합, 사용자 후보 확정, 앱 DB/JSON 파일 수정을 하지 않는다.
후보 생성 후 앱이 선택을 관리하고 B의 병합 계약에 전달한다.
Android, Cloud STT, Closed-loop adaptation, 사용자 확정 데이터의 자동 학습은 이번 통합 범위에서 제외한다.

## 공통 실행 규칙

1. 작업 한 번마다 프로세스를 시작한다. stdin의 UTF-8 JSON 객체 하나를 EOF까지 읽는다.
2. stdout에는 UTF-8 JSON 결과 객체 하나만 출력하고 flush한 뒤 종료한다.
3. 모델 로딩 메시지, 진행 로그, 라이브러리 로그는 stderr로 보낸다. stdout에 `print("loading...")`을 섞지 않는다.
4. 요청의 `schema_version`, `request_id`, `transcript_id`, `operation`을 응답에 그대로 돌려준다.
5. 성공 응답에는 `status: "success"`, `producer.model_version`, `producer.config_version`, `payload`가 필요하다.
6. 전체 작업 오류는 `status: "error"`, `error.code`, `error.message`, `error.retryable`을 반환하고 payload는 생략한다.
7. 정상 결과와 구조화된 오류는 종료 코드 0으로 종료한다. 비정상 종료는 앱에서 프로세스 실패로 처리한다.
8. 이번 버전은 NDJSON 이벤트 스트림, 지속 실행 worker, HTTP 서버를 요구하지 않는다.

현재 기본 timeout은 작업별 120초이며 모델 로딩·추론·출력·종료까지 포함한다.
실제 모델의 최초 실행/긴 음성 처리 시간을 받아 앱에서 조정한다. 120초를 모델 성능 요구사항으로 확정하지 않는다.
요청/결과 기본 한도는 각각 8 MiB, 보관 stderr는 64 KiB다. 대량 자료나 긴 음성에 맞춘 조정 여부를 합의한다.
취소/timeout 시 앱은 실행 프로세스를 종료한다. 외부 자식 worker가 있다면 생성 방식과 종료 방법도 알려준다.

Python 구현 시 stdin/stdout/stderr에 UTF-8을 명시하고 `json.load(sys.stdin)`으로 EOF까지 읽는 방식을 사용할 수 있다.
실제 실행 파일·Python 인터프리터 경로, 인자 목록, 작업 디렉터리를 제출한다. 셸 명령 문자열 대신 분리된 인자로 호출한다.
Docker 이미지는 필수 제출물이 아니다. 우선 해당 Windows PC에서 실행할 수 있는 진입점과 환경 명세가 필요하다.

## B: 전사 요청

[요청 JSON](integration-examples/01-b-transcribe-request.json) → [응답 JSON](integration-examples/02-b-transcribe-response.json).
예시 `audio_path`는 설명용이며 실제 파일 경로로 교체해야 한다. 앱이 관리 폴더로 복사한 파일의 절대 경로를 보낸다.
공백·한글 경로를 처리하고 입력 파일을 이동·삭제·덮어쓰지 않는다.

입력 payload: `audio_path`, `audio_id`, `language` (현재 앱은 `"ko"`).
출력 payload: `segments` 배열. 각 구간에 다음 필드를 포함한다.

| 필드 | 규칙 |
|---|---|
| `segment_id` | 비어 있지 않으며 해당 전사 내에서 유일. 이후 C와 병합에서 같은 ID 사용 |
| `start_ms`, `end_ms` | 파일 시작 기준 ms 정수, start ≥ 0, end > start. 시작 시간 순서로 반환 |
| `original_text` | 원본 STT 텍스트. C 교정 결과로 덮어쓰지 않음 |
| `confidence` | `{ "value": 숫자, "kind": "점수 종류" }` 또는 명시적 null. NaN/Infinity 금지 |
| `review` | `{ "required": true/false, "reasons": ["이유"] }`. B가 판단 |

예시의 `stt_score`는 설명용이다. 실제 점수의 범위, 계산 단위, 높고 낮음의 의미를 회신한다.
음수 로그 확률 등 모델 점수를 사용한다면 그 의미를 표시하며 0~1 확률로 임의 변환하지 않는다.
무음은 정상 성공 응답의 `segments: []`로 표현할 수 있다.

반드시 합의할 내용:

- 모델 이름/버전, confidence 산출 방법과 ReviewDecision 기준.
- 필요한 sample rate, 채널 수, sample bit depth, PCM encoding, 최대 길이/크기.
- 앱은 현재 PCM WAV를 가져오지만 모델용 리샘플링·모노 변환·정규화는 하지 않는다.
  필요한 전처리를 B 실행체가 담당할지, 앱의 별도 파일 Adapter가 담당할지 합의한다.
- 구간 분할 방식과 겹치는 구간 처리. 현재 계약은 end > start와 시작 시간 순서를 검증하며, 겹침 금지를 별도로 가정하지 않는다.

## C: 교정 요청

[요청 JSON](integration-examples/03-c-correct-request.json) → [응답 JSON](integration-examples/04-c-correct-response.json).
앱은 B의 `review.required == true` 구간만 `payload.targets`에 담아 **한 번에 호출**한다.
검토 구간이 없으면 C를 호출하지 않는다. 각 target은 교정 대상 원본 Segment와 인접 문맥을 함께 가진다.

- `target.segment`: B가 반환한 교정 대상 Segment. ID·시간·`original_text`·confidence·review를 그대로 전달한다.
- `target.context_before`: 대상 앞쪽의 인접 Segment 문맥 배열. 각 항목은 `segment_id`, `text`를 가진다.
- `target.context_after`: 대상 뒤쪽의 인접 Segment 문맥 배열. 각 항목은 `segment_id`, `text`를 가진다.
- `payload.terms`: 이번 작업에서 참고할 용어 목록. 용어가 없으면 빈 배열 `[]`을 전달한다.
- 문맥의 `text`는 **항상 B가 반환한 원본 `original_text`**를 사용한다. 앞 구간의 교정 결과를 다음 구간의 문맥으로 사용하지 않는다.
- 현재 앱은 앞뒤 1개씩 전달한다. JSON 구조는 배열이며 범위를 늘릴 필요가 있으면 C와 합의 후 변경한다. 첫/마지막 구간처럼 문맥이 없으면 빈 배열을 전달한다.
- 여기서 문맥 단위는 '문장'이 아니라 **B가 생성한 인접 Segment**다. Segment 하나가 반드시 문장 하나라는 가정은 하지 않는다.

요청한 target마다 정확히 하나의 outcome을 반환한다. 응답 순서는 달라도 되지만 누락·중복·추가 구간은 거부한다.

| outcome.status | 응답 내용 | 예시 |
|---|---|---|
| `corrected` | 후보 1개 이상, error 없음 | [04](integration-examples/04-c-correct-response.json) |
| `unchanged` | candidates 비어 있음, error 없음 | [09](integration-examples/09-c-unchanged-response.json) |
| `failed` | candidates 비어 있음, 구간별 error.code/message/retryable 필요 | [10](integration-examples/10-c-segment-failure-response.json) |

각 후보는 `candidate_id`, `segment_id`, `text`, `source`, `model_version`을 포함한다.
candidate_id는 응답 전체에서 유일하며, 후보의 segment_id는 해당 outcome의 ID와 같아야 한다.
현재 로컬 LLM 후보는 source: `"local_llm"`으로 전달한다.
앱은 첫 후보를 자동으로 사용하되 미확정으로 표시한다. C는 가장 우선하는 후보부터 반환한다.
여러 후보도 지원하며 사용자가 다른 후보를 선택할 수 있다. 후보 text에는 구간의 완성된 교정 문장을 담는다.

RAG와 설정 관련 합의:

- 사용할 문서/용어집, 자료 제공 담당, 파일 형식, 인덱스 생성·갱신 명령.
- 모델/인덱스/설정 파일 경로와 최초 준비 단계, 인터넷 연결 필요 여부.
- **앞뒤 원본 문맥과 용어 목록은 correct JSON으로 앱이 전달한다.** 용어 목록의 작성·갱신 담당과 입력 형식은 팀에서 합의한다.
- 10/16 MVP에서는 `audio_path`, 작업별 `document_path`, 검색 근거, vector index 경로를 correct JSON에 넣지 않는다.
  RAG용 고정 지식 자료/인덱스는 우선 C 실행 인자 또는 설정 파일에서 관리한다.
- 추후 사용자가 작업별 문서를 선택하거나 검색 근거를 앱에 표시해야 하면 기존 필드를 임의로 재해석하지 않고 새 프로토콜 버전으로 확장한다.

일부 구간 추론이 실패해도 나머지 outcome은 반환한다. 이때 envelope는 success이고 실패 구간만 failed다.
전체 모델 초기화 실패 등은 공통 error envelope를 사용한다.

## B: 병합 요청과 사용자 원본 유지

[후보 선택 요청](integration-examples/05-b-merge-request.json) → [응답](integration-examples/06-b-merge-response.json).
payload에는 전체 `segments`, 모든 `candidates`, 현재 `selections`를 전달한다.
selections의 origin은 자동 선택이면 `"automatic"`, 사용자 후보 확정이면 `"user"`다.

- 선택된 candidate_id가 있으면 해당 구간의 후보 text를 정확히 사용한다.
- 해당 구간에 selection이 없으면 원본 original_text를 정확히 사용한다.
- **후보가 존재해도 selection이 없으면 자동 적용하지 않는다.**
- 응답 segments는 원본 구간과 동일한 ID·개수·순서를 유지한다. 재분할/내용 재작성은 하지 않는다.
- 응답의 전체 text는 B가 구간 텍스트를 줄바꿈/문단 등으로 조합한다. 앱은 B의 전체 text를 저장·TXT로 내보낸다.
- 사용자 선택 변경 시 같은 transcript_id로 merge가 다시 호출되며 request_id는 새 값이다.
  B는 전사를 다시 돌리지 않고 전달된 원본·후보·선택만으로 병합할 수 있어야 한다.

원본 유지 예시: [07 요청](integration-examples/07-b-merge-original-request.json) → [08 응답](integration-examples/08-b-merge-original-response.json).
앱 내부에는 candidateId: null + origin: USER로 원본 확정을 저장하지만,
**통신 v1.0에서는 그 구간의 selection을 생략**한다. candidate_id: null을 전송하지 않는다.
후보는 유지되므로 나중에 다시 적용할 수 있다. 원본 확정 이력과 검토 상태는 앱이 관리한다.
앱 저장 Snapshot은 일반 결과 1.0, 원본 확정 1.1, 구조화된 구간 오류가 있으면 1.2를 사용한다. subprocess 통신은 계속 1.0이다.

## 공통 오류 예시

[전체 작업 실패 JSON](integration-examples/11-operation-error-response.json).
이 파일은 transcribe 실패 예시다. correct/merge에서 쓰려면 현재 요청의 식별자와 operation을 반사한다.
코드는 설명용이다. `error.retryable`은 동일 요청을 다시 실행해 볼 수 있는 오류인지 나타낸다. 담당자는 발생 가능한 코드와 각 코드의 재시도 가능 여부를 제출한다.
stderr traceback만 남기고 끝내지 말고 가능한 경우 공통 error envelope를 반환한다.

## 팀원에게 받을 환경 정보

다음 내용을 각 담당자의 README에 담아 전달받는다.

- 실행 파일 또는 진입 스크립트, 정확한 인터프리터 버전과 실행 인자, working directory.
- requirements/lock 파일 등 의존성 명세, 설치·모델 다운로드·인덱스 준비 명령.
- 모델/설정 파일 위치와 model_version/config_version, 필요한 환경 변수 이름.
- CPU/GPU 실행 가능 여부, 측정한 RAM/VRAM 사용량, GPU 사용 시 필요한 실행 환경.
- 최초 모델 로딩과 반복 호출 시간, 10초/1분/시연용 긴 음성에서 측정한 시간 및 측정 환경.
- 실제 발화가 있는 테스트 WAV와 예상 JSON. 현재 앱의 알림음 WAV/고정 Mock은 STT 정확도 검증 자료가 아니다.
- 오류 코드 목록, 취소 시 자식 프로세스 유무, 최초 실행 시 추가 다운로드 여부.

## 최소 전달 단계와 통합 확인

1. 먼저 위 JSON 규칙대로 입력을 읽고 고정 JSON을 반환하는 실행 진입점을 받는다.
2. B 전사와 병합, C 교정을 각각 직접 실행해 stdin/stdout/stderr·식별자 규칙을 확인한다.
   앱의 CorrectionRequest·문맥 구성·통신 DTO는 `targets`/`terms` 형식으로 구현됐다. C 실행체를 같은 계약으로 맞추고 전체/구간별 오류에 Boolean retryable을 반환하도록 한다. 앱의 오류 보존은 구현됐다.
3. 실제 모델 결과로 교체하고 한글 경로의 WAV로 전사 → 교정 → 병합을 연결한다.
4. C unchanged/부분 실패/전체 실패, B 병합 실패, timeout·취소 시 결과 보존을 확인한다.
5. 사용자의 후보 적용·원본 유지·재적용 후 JSON 복원과 전체 TXT 결과를 확인한다.
6. 문맥 없음(빈 배열), 인접 Segment의 여러 문장, 연속 검토 대상, 용어 없음(terms: []), retryable 값을 검증한다.

JSON 예시는 모델 결과가 아닌 합의/연동 검증용이다. sample request_id는 설명용 UUID이며 실제 응답은 앱 요청 값을 반사한다.
앱은 이미 JVM fixture로 subprocess 계약을 검증했지만 실제 B/C 모델 품질·속도·환경 호환성은 팀 실행체로 추가 검증해야 한다.

## 복사해서 보낼 요청 문구

### B에게

> Windows Desktop 앱 연동을 위해 transcribe와 merge 실행 진입점을 부탁합니다.
> stdin UTF-8 JSON 요청 1개, stdout JSON 결과 1개, stderr 로그 방식으로 호출합니다.
> transcribe는 원본 구간·시간·confidence·review 판단을 함께 반환하고 별도 검토 구간 API는 필요하지 않습니다.
> merge는 전달한 후보 선택만 반영하고, 선택이 없는 구간은 후보가 있어도 원본을 유지해야 합니다.
> 첨부 예시와 함께 실행 명령, 환경/모델 버전, 지원 WAV 형식, 점수 의미와 검토 기준, 처리 시간, 실제 샘플을 알려주세요.

### C에게

> Windows Desktop 앱 연동을 위해 correct 실행 진입점을 부탁합니다.
> B가 검토 대상으로 표시한 구간만 한 번에 보내며, 각 대상에는 B 원본 전사 기준의 앞뒤 인접 Segment 문맥과 작업 용어 목록을 함께 전달합니다. 문맥 범위 N은 협의 후 정하고 예시는 앞뒤 1개씩입니다.
> 구간마다 corrected/unchanged/failed 결과가 하나씩 필요하며, 후보 ID·구간 ID·교정 문장·source·model_version을 포함하고 후보는 우선순위 순으로 반환해주세요.
> 문맥에는 교정된 텍스트가 아니라 B의 original_text를 사용합니다. 사용자 선택과 전체 병합·저장은 앱과 B가 담당합니다.
> 10/16 MVP에서는 RAG 문서/인덱스 경로를 요청 JSON에 넣지 않고 C 설정으로 관리하는 방향입니다. 첨부 예시와 함께 실행 명령, 환경/모델 버전, RAG 문서·인덱스 준비 방법, 설정 경로, 권장 문맥 범위, 처리 시간, 실제 샘플을 알려주세요.
