# 웹 서비스·엔진 추가 계약 v0.1

작성일: 2026-11-12. 상태: 서비스 측 구현 기준 초안. 기존 Desktop 계약에 추가할 경계를 정의하며 팀원과 합의·구현·검증이 완료됐다는 뜻이 아니다.

전체 HTTP·상태·예산 기준은 [웹 서비스 구현 명세](web-service-spec.md)를 따른다. 기존 subprocess 형식은 [Desktop v1 계약 기록](../app/docs/subprocess-protocol.md)과 기존 JSON 예제를 재사용한다. 구간 묶기·결과 배정·병합 알고리즘 및 담당 확인은 보류다.

## 1. HTTP와 엔진 호출의 구분

| 경계 | 계약 |
| --- | --- |
| 브라우저/고객 시스템 → FastAPI | HTTP `/v1/jobs` 접수·상태·결과, `/v1/admin/settings` 설정. 파일 제출 후 전사 완료를 기다리지 않고 작업 ID 반환 |
| FastAPI → 작업 저장소 → 워커 | 저장한 작업 ID·입력 파일 참조·설정 스냅샷. 큐 점유와 결과 영속성은 서비스 담당 |
| 워커 → 기존 실행체 | 기존 subprocess v1 `transcribe`·`merge`를 어댑터로 호출 가능. 기존 `correct`는 직접 교정 용도로 유지 |
| 워커 내부의 추가 엔진 경계 | 위험 위치 판별, 창 선택·음성 생성, 클라우드 응답 정규화, 결과 매핑. 아래의 데이터 계약으로 분리 |

HTTP를 추가한다고 Python 엔진 내부 통신까지 HTTP로 바꿀 필요는 없다. 아래 추가 데이터는 우선 Python 어댑터의 입출력 형식이다. 별도 subprocess가 필요해지면 새 operation·프로토콜 버전을 합의하고 기존 실행체와 구분한다. 기존 실행체에 미지원 operation을 보내거나 `correct`의 의미를 위험도 판별로 바꾸지 않는다.

## 2. 그대로 재사용할 계약

| 기존 항목 | 재사용 범위·주의 |
| --- | --- |
| `schema_version="1.0"` | 기존 subprocess 요청·응답 버전 유지. HTTP `/v1` 및 새 어댑터 데이터 버전과 별개 |
| `request_id`, `transcript_id`, `operation` | 요청·응답 일치 검증. 웹 신규 작업은 `transcript_id=job_id`, 엔진 호출마다 새 UUID `request_id` 생성 |
| 구간 ID·정수 ms·원문 | 최초 전사의 ID·순서·원문을 불변으로 보존. 존재하지 않거나 중복된 구간 참조 거부 |
| `confidence: {kind, value}` 또는 `null` | 원래 의미 유지. HTTP의 `higher_is_better`는 신호 종류의 명시적 매핑으로 보충하며 모르면 추측하지 않음 |
| `error: {code, message, retryable}` | Boolean `retryable` 포함. 전체 오류·구간 오류를 구분해 보존하며 자동 유료 재호출 지시로 사용하지 않음 |
| 후보·선택·`merge` | 원래 구간별 후보를 만들 수 있으면 `candidates`와 `selections` 형식 재사용. `source="cloud_stt"`, `origin="automatic"` 사용 가능 |
| 성공 응답의 `producer` | 비어 있지 않은 `model_version`, `config_version`을 보존하고 서비스의 실행 버전 기록에 연결 |

기존 기록의 실행체 호환성 설명은 당시 상태다. 실제 연결할 팀 저장소의 코드·실행 명령·입출력 예제로 다시 확인한다. enum에 `cloud_stt`가 있다는 사실만으로 실제 클라우드 연결이 구현됐다고 판단하지 않는다.

## 3. 작업 실행 문맥

워커는 작업을 점유한 뒤 아래 문맥을 고정해 엔진 어댑터에 전달한다. 관리 파일 경로·비밀 참조는 내부 전용이며 공개 Job JSON에 넣지 않는다.

| 필드 | 의미 |
| --- | --- |
| `contract_version` | 추가 어댑터 데이터의 버전 `"web-engine-0.1"`. 기존 subprocess envelope에 삽입해 버전을 바꾸지 않음 |
| `job_id` / `transcript_id` | 같은 웹 작업을 가리키는 UUID |
| `audio_ref` | 서버가 저장·검사한 관리 파일 참조. 클라이언트가 서버 절대 경로를 지정할 수 없음 |
| `settings_revision`, `settings_snapshot` | 접수 시 저장한 제공사·모델 옵션·정책 버전·예산·과금 추정 규칙. 실행 시 현재 전역 설정으로 덮어쓰지 않음 |
| `credential_refs` | 필요한 경우 버전이 고정된 비밀 저장소 참조. 실제 키를 작업 JSON·로그에 복사하지 않음 |

예산 스냅샷에는 `budget_basis="cloud_stt_cost_ratio"`, `budget_ratio`를 포함한다. 길이 확인 뒤 산출한 전체 전사 기준 비용·허용 한도·요청별 추정량과 그 규칙 버전도 작업에 보존한다. Mock에는 실제 단가·실제 외부 비용을 만들어 넣지 않는다.

기존 subprocess의 stdout 단일 JSON·stderr 로그 구분을 유지한다. stderr의 진행 알림은 선택적 관측 정보이며 최종 결과·영속 상태를 대신하지 않는다. 처리량을 모르면 진행률은 `null`이다. 기존 Desktop의 기본 120초 제한을 장시간 웹 전사에 그대로 적용하지 않으며 실제 엔진 연결 시 단계별 제한을 검증한다.

## 4. LLM 위치·위험도 판별

입력은 고정된 로컬 기준선의 `segment_id`, 정수 ms 시각, `local_text`, 원래 confidence, 필요한 문맥이다. 응답은 같은 기준선의 위치를 가리킨다. 새 교정 문장을 생성·채택하는 기존 `correct` 계약과 구분한다.

추가 어댑터의 판별 결과 예시:

```json
{
  "contract_version": "web-engine-0.1",
  "transcript_id": "11111111-1111-4111-8111-111111111111",
  "producer": {
    "model_version": "mock-risk-v1",
    "config_version": "mock-risk-policy-v1"
  },
  "assessments": [
    {
      "segment_id": "s0001",
      "spans": [
        {"start_char": 0, "end_char": 2, "risk_score": 0.8, "reasons": ["context_mismatch"]}
      ]
    }
  ]
}
```

- 요청한 구간마다 정확히 한 항목을 반환한다. 의심 위치가 없으면 `spans=[]`다. LLM 비활성일 때는 호출 자체를 생략한다.
- `start_char`, `end_char`는 입력 `local_text`의 Unicode 코드 포인트 기준, 0부터 시작하는 반열린 범위다. `0 ≤ start_char < end_char ≤ 문자 수`를 검증한다. 예컨대 `local_text="모의 전사 원문"`이면 위 범위는 `모의`다.
- `risk_score`는 0~1의 판별 신호이며 높을수록 의심도가 높다. 실제 오답 확률이나 Whisper NLL과 같은 단위로 해석하지 않는다. 점수 결합·임계값·선택 우선순위는 미정이다.
- 문자 위치는 텍스트상의 위치다. 단어 시간 정렬 근거 없이 문자 비율을 음성 시각으로 바꾸지 않는다. 실제 재전사 범위 결정은 엔진의 창 선택 단계 책임이다.
- 누락·중복·존재하지 않는 구간·범위 밖 위치·잘못된 점수는 판별 계약 오류다. 필수 판별 단계가 실패하면 `SELECTION_FAILED`로 기록하며 LLM이 만든 임의 교정문을 최종 결과로 사용하지 않는다.

## 5. 전송 창과 클라우드 응답

아래는 엔진 간 전달·기록 항목이다. 어떤 구간을 묶을지 정하는 알고리즘이나 제공사의 원문 JSON 형식을 확정하지 않는다.

| 데이터 | 필수 내용 |
| --- | --- |
| 전송 창 | `window_id`, `target_segment_ids`, `clip_duration_ms`, 전송 파일 참조·해시, `timeline`, 선택·과금 정책 버전 |
| `timeline` 조각 | `clip_start_ms`, `clip_end_ms`, `source_start_ms`, `source_end_ms`. 의미와 예시는 명세 9.4를 따름 |
| 정규화 성공 응답 | `window_id`, `provider_request_id`(미제공 시 `null`), `time_base="clip_relative"`, `text`, `words` |
| 정규화 단어 | 정수 ms의 `start_ms`, `end_ms`, `text`. 전송 파일 길이 안의 시각으로 정규화 |
| 호출 실패 | `window_id`, 가능한 제공사 요청 ID, 공통 `error`. 성공 응답과 혼합하지 않음 |

`words=[]`이면 단어 시각 정보가 없는 응답이다. 전체 `text`만으로 여러 원본 구간에 배정할 수 있다고 간주하지 않는다. 제공사별 초/ms 단위·상대 시각 변환은 클라우드 어댑터, 원본 시각 복원·구간 배정은 `ResultMapper`가 담당한다.

전송 음성과 원본 대응표는 함께 생성·검증한다. 불연속 묶기를 채택하면 여러 조각의 대응이 필요하다. 삽입 무음·절단 경계 단어·빈 응답의 구체 처리와 담당은 협의 보류이며, 대응을 확인할 수 없는 결과는 성공 교체로 내보내지 않는다.

## 6. 구간별 교체 결과와 기존 merge 연결

`ResultMapper`는 전송 대상 구간마다 정확히 하나의 결과를 반환한다. 성공은 `status="mapped"`, 단일 `candidate`, `error=null`이다. 실패는 `status="failed"`, `candidate=null`, 공통 `error`다. 중복·미요청 구간이나 한 구간의 충돌하는 교체 결과는 거부한다.

아래는 서로 다른 요청 창에서 한 구간은 성공하고 다른 구간은 매핑에 실패한 예시다.

```json
{
  "contract_version": "web-engine-0.1",
  "transcript_id": "11111111-1111-4111-8111-111111111111",
  "replacements": [
    {
      "window_id": "w0001",
      "segment_id": "s0001",
      "status": "mapped",
      "candidate": {
        "candidate_id": "11111111-1111-4111-8111-111111111111/s0001/cloud-1",
        "segment_id": "s0001",
        "text": "모의 재전사 결과입니다.",
        "source": "cloud_stt",
        "model_version": "mock-cloud-v1"
      },
      "error": null
    },
    {
      "window_id": "w0002",
      "segment_id": "s0002",
      "status": "failed",
      "candidate": null,
      "error": {
        "code": "RESULT_MAPPING_FAILED",
        "message": "원본 구간에 결과를 배정할 수 없습니다.",
        "retryable": false
      }
    }
  ]
}
```

- 성공 후보만 기존 `merge.payload.candidates`에 넣고 `selections`에는 해당 후보 ID와 `origin="automatic"`을 전달한다. 매핑 실패 구간은 선택하지 않아 로컬 기준선을 유지한다.
- E2B 미채택 상태에서는 로컬 기준선과 최초 원문이 같다. 기준선이 달라지는 확장을 채택하면 merge 어댑터의 입력 뷰에 `local_text`를 사용하되 최초 `original_text`와 대응 관계는 별도로 보존한다. 기존 원문 기록을 덮어쓰지 않는다.
- 기존 merge의 구간 ID·순서·선택 후보 검증을 재사용한다. 웹 최종 전체 텍스트는 명세 7.4대로 최종 구간을 개행으로 결합하며, 기존 실행체를 연결할 때 그 출력도 같은 형식인지 확인한다.
- 실패 이유·창 ID·매핑/병합 버전은 서비스가 별도로 저장한다. 기존 merge payload에 모든 웹 메타데이터를 억지로 넣지 않는다.
- 최종 HTTP 구간의 `source`는 `local`, `retranscribed`, `retranscription_failed`다. 후보의 `source="cloud_stt"`와 같은 enum으로 취급하지 않고 명시적으로 변환한다.

## 7. 서비스가 검증·보존할 결과

최초 전사의 구간 ID·시각·`original_text`, 로컬 기준선 `local_text`, 성공 교체문의 `retranscribed_text`, 최종 `text`를 각각 보존한다. 재전사에 실패한 구간은 `retranscribed_text=null`, `text=local_text`와 구간 오류를 반환한다. 시도하지 않은 구간을 실패로 표시하지 않는다.

최종 전체 결과의 `status`·`outcome`은 서비스 명세 6절을 따른다. 일부 또는 모든 재전사가 실패했어도 유효한 로컬 결과를 제공하면 부분 성공이다. 로컬 전사·필수 판별·최종 병합·저장 실패는 전체 실패로 구분한다.

Mock 계약 검증에는 식별자 불일치, 원문 변조, 잘못된 문자·음성 범위, 중복/누락 구간, 후보 참조 오류, 매핑 실패 시 기준선 유지, 접수 후 설정 변경을 포함한다. 실제 제공사 응답·성능·비용 검증은 별도이며 이 문서는 해당 검증의 통과를 주장하지 않는다.
