# Vertex AI Gemini 연결

> [!IMPORTANT]
> **최종 제출 기준 두 가지 Vertex 사용 모드 구분**
> 1. **주력 모드 — Vertex Gemini 90초 음성 검수 (`Long90`, `audio_review_mode=vertex_audio`)**: `speech2text-v2` 로컬 초안과 90초 단위 원음 클립·앞뒤 문맥을 `gemini-3.8-flash`(`location=global`, `thinkingBudget=0`)로 전송해 직접 검수·교정합니다. 연결 등록 시 **음성·초안·문맥 전송 허용**을 켜고, 파일 제출 시 전송 범위 동의가 필요합니다. AI-Hub 76편(40.17h) 실측 결과와 비용은 [크로스도메인 검증 요약](../docs/evaluation-summary-76files.md), 웹 운영 절차는 [웹 서비스 README](README.md)를 참고합니다.
> 2. **레거시 모드 — 텍스트 위험 위치 판별 (`RiskAssessor`)**: 아래 본문에 정리된 초기 텍스트 전용 판별 경로로, 음성을 보내지 않고 의심 문자 위치·위험도만 반환합니다.

웹 설정에서 **사용 안 함 / 로컬 Ollama / Vertex Gemini** 또는 **Whisper v2 + Vertex Gemini 음성 검수**를 선택합니다. Vertex는 서버 ADC 또는 Google Cloud Express API 키를 지원하며 AI Studio로 자동 전환하지 않습니다. 아래 절차는 공통 인증 준비와 레거시 텍스트 판별 경로(`var/vertex.json` 포함)를 함께 설명합니다.

## 먼저 $300 크레딧 확인

$300는 토큰 수가 아니라 Google Cloud 체험 크레딧입니다. 계정이 있다는 사실만으로 잔액이나 Vertex 적용 여부가 확인되지는 않습니다. **결제 → 크레딧**에서 상태·잔액·만료일·서비스 적용 범위를 확인합니다. [크레딧 확인 안내](https://docs.cloud.google.com/billing/docs/how-to/resolve-issues)

2026-11-18 재확인한 공식 조건에는 **2026-11-16 이후 체험 가입 또는 유료 계정 전환 시 Vertex 계열 서비스에 $300 크레딧을 사용할 수 없다는 제한**이 있습니다. AI Studio Gemini API도 이 크레딧의 사용 대상에서 제외됩니다. 자신의 크레딧 조건을 먼저 확인하며, 이 안내를 위해 유료 전환을 수행하지 않습니다. Express 체험 자격과 $300 크레딧 적용은 별개로 확인해야 합니다. [체험 프로그램 조건](https://docs.cloud.google.com/free/docs/free-cloud-features) · [API 키·Express 계정 조건](https://docs.cloud.google.com/vertex-ai/generative-ai/docs/start/api-keys)

앱은 Google 결제 잔액을 조회하거나 '$300까지만 사용'을 보장하지 않습니다. 실제 단가·크레딧 적용·청구 금액은 결제 내역에서 확인합니다. 선택 모델·지역의 가격도 [공식 가격표](https://cloud.google.com/vertex-ai/generative-ai/pricing)에서 확인합니다.

## 웹에서 연결 등록하기

`/settings → 외부 서비스 연결 → Vertex Gemini`에서 아래 중 하나를 선택합니다.

| 인증 방식 | 준비·호출 방식 |
| --- | --- |
| 서버 ADC | 서버 계정에서 아래 ADC 절차를 수행하고 프로젝트·지역·모델 입력. 지원되는 로컬 사용자/서비스 계정 파일의 출처·인증 자료 지문에 고정 |
| Google Cloud Express API 키 | Express에 사용할 수 있는 Google Cloud 키와 모델 입력. 프로젝트·지역 없이 전용 endpoint와 `x-goog-api-key` 사용 |

Express는 `https://aiplatform.googleapis.com/v1/publishers/google/models/{model}:generateContent`를 사용합니다. 모든 프로젝트 API 키 또는 AI Studio 키에 대한 호환성을 뜻하지 않습니다. 계정/키 자격과 모델을 먼저 확인합니다. [Express API 형식](https://docs.cloud.google.com/vertex-ai/generative-ai/docs/start/express-mode/vertex-ai-express-mode-api-reference)

**새 버전 등록 → 설정 검사 → 필요 시 명시적 합성 데이터 시험 → 신규 작업에 적용** 순서로 진행합니다. 검사는 로컬 준비만 확인하며 실제 모델 권한 검증이 아닙니다. 웹 시험은 별도 전송·과금 확인 후 고정 합성 문장 1회/출력 최대 32토큰이며 동일 요청 키로 재호출하지 않습니다. 이후 전사 설정에서 로컬 STT v1 + Vertex를 선택해 저장합니다.

API와 워커는 같은 데이터 폴더·Windows 계정을 사용해야 합니다. 키는 DPAPI로 암호화하며 웹에서 다시 조회할 수 없습니다. 웹 발행은 재시작 없이 신규 작업부터 적용하고 기존 작업·재개는 당시 버전을 유지합니다. ADC 재로그인/계정 변경 후에는 새 버전을 등록합니다. 관리 세션·키 교체/중지·폐기·시험 원장과 지원 범위는 [웹 연결 안내](../docs/web-provider-connection-plan.md)를 따릅니다.

기존 `var/vertex.json` 방식은 아래 절차로 계속 사용할 수 있습니다. 웹 초안 등록만으로 기존 파일 설정을 중지하지 않으며, 웹 발행/중지 후에는 웹 관리 상태가 우선합니다.

## 1. 프로젝트와 ADC 준비

크레딧이 연결된 프로젝트, 사용할 지역, 해당 지역에서 사용 가능한 Gemini 모델 ID를 확인합니다. 모델 ID는 설정으로 지정하며 예제의 가짜 값을 그대로 호출하지 않습니다. `global`과 지역 endpoint를 구분하고 지역 선택만으로 데이터 보관 위치를 보장한다고 해석하지 않습니다. [지역·endpoint 안내](https://cloud.google.com/vertex-ai/generative-ai/docs/learn/locations)

Google Cloud CLI를 설치하고 초기화한 뒤 아래 명령의 `YOUR_PROJECT_ID`를 실제 프로젝트 ID로 바꿉니다. 프로젝트에서 API 활성화·모델 호출·quota project 사용 권한이 필요합니다. 계정 로그인은 사용자가 직접 수행합니다.

```powershell
gcloud config set project YOUR_PROJECT_ID
gcloud services enable aiplatform.googleapis.com --project YOUR_PROJECT_ID
gcloud auth application-default login
gcloud auth application-default set-quota-project YOUR_PROJECT_ID
```

이 앱은 ADC를 읽습니다. 일반 `gcloud auth login`만 수행한 상태와 다릅니다. 로컬 사용자 인증 파일은 gcloud가 관리하며 저장소 안으로 복사하지 않습니다. 브라우저나 설정 API에 토큰·인증 JSON을 붙여 넣지 않습니다. [로컬 ADC](https://docs.cloud.google.com/docs/authentication/set-up-adc-local-dev-environment) · [quota project 명령](https://docs.cloud.google.com/sdk/gcloud/reference/auth/application-default/set-quota-project)

## 2. PC별 Vertex 설정

앱 종료 후 `web-service/`에서 `setup.bat`를 다시 실행해 새 의존성을 설치합니다. `vertex.example.json`을 **`var/vertex.json`**으로 복사하고 다음 값을 맞춥니다.

| 값 | 의미 |
| --- | --- |
| `project_id` | 결제·크레딧을 확인한 Google Cloud 프로젝트 ID |
| `location` | 기본 예제는 서울 리전 `asia-northeast3`(5조 데이터 규칙). 선택 모델이 이 지역을 지원하지 않으면 `global` 또는 지원 지역으로 바꾼다. API 키(Express) 모드는 `global` 고정 |
| `model` | 해당 프로젝트·지역에서 사용할 실제 Gemini 모델 ID |
| `allow_text_export` | 기본 `false`. 크레딧·요금·전송 범위 확인 후 사용자가 `true`로 변경 |
| `max_requests_per_job` | 작업별 외부 모델 요청 수 한도. 예제 12회는 기본 배치(12구간) 기준 약 25~30분 음성을 고려한 초기값이며 제품의 음성 길이 정책이 아님 |
| `max_output_tokens` | 요청별 출력 토큰 상한. 기본 `thinking_budget=0`으로 추론 토큰을 끄며, 필요 시 thinking 예산을 켤 때도 여유가 있도록 예제 16384를 유지 (품질·비용 실측값은 아님) |
| `thinking_budget` | 기본 `0` (`thinkingConfig.thinkingBudget=0`). `null`로 지정하면 `thinkingConfig`를 전송하지 않음 |
| 요청 시간·배치·입출력 크기 | 기본 배치 12구간(`batch_size=12`). 실제 모델에 맞춰 조절하며 입력을 조용히 잘라 버리지 않음 |

기본 파일은 데이터 폴더의 `vertex.json`이며 `STT_VERTEX_CONFIG`로 다른 설정 파일을 지정할 수 있습니다. API·워커는 같은 설정을 사용합니다. 웹 연결을 발행하지 않은 기존 파일 모드에서는 `allow_text_export=false`이거나 파일이 없으면 Vertex를 선택할 수 없습니다. 파일 변경 후에는 재시작합니다. 설정 등록·선택이 ADC 인증이나 크레딧 적용 검증을 뜻하지는 않습니다.

요청 횟수는 배치 기준입니다. 필요한 배치 수가 한도를 넘으면 외부 호출 전에 `LLM_REQUEST_LIMIT`로 실패합니다. 더 긴 음성을 처리하려면 예상 전송 범위·비용을 확인하고 이 설정을 조정합니다. 이 한도는 전체 계정 지출이나 크레딧 잔액을 차단하는 기능이 아닙니다.

## 3. 작은 연결 시험 검토

이 폴더에서 다음 명령은 **전송하지 않고 계획만 출력**합니다. 프로젝트·지역·모델과 전송할 합성 문장, 최대 요청 1회·최대 출력 512토큰을 확인합니다.

```powershell
.\.venv\Scripts\python.exe -X utf8 -m stt_service.vertex_check --config var/vertex.json
```

실제 전송 문장은 **내일 회의는 오후 두 시에 시작합니다.** 입니다. 개인 음성과 전사문은 사용하지 않습니다. 크레딧 적용·모델 가격·계획을 확인하고 실제 요청을 실행하기로 한 경우에만 다음 명령을 사용합니다. 이 저장소의 자동 검증에서는 실행하지 않았습니다.

```powershell
.\.venv\Scripts\python.exe -X utf8 -m stt_service.vertex_check --config var/vertex.json --allow-billable-request
```

성공·실패와 관계없이 요청을 준비한 이후의 사용 기록은 `var/vertex-check-usage.json`에 남습니다. 응답이 없어도 무료로 단정하지 않습니다. 앱 종료가 이미 접수된 Google 처리나 청구의 취소를 보장하지 않습니다. 이 시험은 연결·응답 계약 검사이며 판별 품질 평가가 아닙니다.

## 4. 웹 작업에 적용

`run.bat`로 실행한 뒤 `/settings`에서 로컬 STT v1과 **Vertex Gemini · 모델명**을 선택해 저장합니다. 이후 새 작업부터 적용합니다. 전사 원문·구간 confidence·앞뒤 문맥·작업 ID를 Google Cloud로 전송하고 위험 위치·점수만 받습니다. 음성, 로컬 경로, 인증 정보는 모델 입력에 포함하지 않습니다.

모델·지역·프로젝트·요청 한도 등은 접수 시 profile 해시로 고정합니다. 웹 연결 작업은 인증 버전 UUID도 고정하고 키 교체 뒤에도 원래 버전을 읽습니다. 기존 파일 모드의 profile 변경이나 웹 인증 버전 폐기/출처 변경은 다른 모델·계정으로 자동 전환하지 않고 실패로 기록합니다. 로컬 원문과 TXT는 그대로 유지합니다. 웹 도입 전 파일 작업의 인증을 소급 고정하지는 않습니다.

## 사용량과 실패 기록

- 외부 요청 전에 DB에 `prepared` 기록을 저장하며, 저장 실패 시 모델 요청을 보내지 않습니다.
- HTTP 응답을 받으면 상태와 제공사 응답 ID, 보고된 입력·출력·thinking·총 토큰 수를 저장합니다. 응답에 없는 수치는 `null`입니다.
- 판별 JSON이 잘못되거나 차단·출력 잘림이 있어도 이미 보고된 사용량은 남깁니다. 자동 재시도는 없습니다.
- 타임아웃·강제 종료로 서비스 도달 여부를 확인할 수 없으면 `actual_external_request_count=null`이며 요청 시도 목록을 유지합니다. 다음 워커의 중단 복구에서도 이 기록을 지우거나 재실행하지 않습니다.
- 웹의 작업 정보에 요청 시도와 보고된 토큰을 표시합니다. LLM 비용은 클라우드 STT의 `budget_ratio`와 별개입니다. 금액·크레딧 적용·절감률은 실제 근거가 없으므로 미설정(`null`)으로 유지합니다.

`billing_policy_version=vertex-llm-v1`은 사용기록 형식을 구분하는 값이며 실제 Google 단가·청구 규칙의 재현을 뜻하지 않습니다. `web-result-0.3`에 원문과 판별 결과를 저장하며 기존 결과도 계속 조회합니다.

인증 오류는 `LLM_AUTH_FAILED`, 전송 허용 누락은 `LLM_EXPORT_DISABLED`, 판별 통신·응답 실패는 `SELECTION_FAILED`입니다. 로그·공개 오류에 원시 토큰·인증 파일·제공사 오류 본문을 그대로 내보내지 않습니다.

## 검증 상태와 구현 근거

가짜 ADC와 HTTP 대역으로 endpoint·구조화 응답·배치·토큰 기록·사용기록 저장 실패 차단·설정 스냅샷·타임아웃·중단 복구·브라우저를 검증합니다. 주력 **Long90 90초 음성 검수** 경로의 실제 Vertex API(`gemini-3.8-flash`, `global`) 정확도·비용·안정성은 AI-Hub 76편(40.17h) 실측 및 웹 E2E로 검증 완료했으며 상세 수치는 [크로스도메인 검증 요약](../docs/evaluation-summary-76files.md)에 기록했습니다. 레거시 텍스트 전용 위험 위치 판별(`RiskAssessor`)은 호환 경로로 유지합니다. 모델·인증 파일·실제 프로젝트 설정·개인 전사문·DB는 Git에 넣지 않습니다.

API 형식은 [Vertex generateContent](https://cloud.google.com/vertex-ai/generative-ai/docs/reference/rest/v1/projects.locations.publishers.models/generateContent)와 [구조화 출력](https://cloud.google.com/vertex-ai/generative-ai/docs/multimodal/control-generated-output), 응답 사용량은 [GenerateContentResponse](https://cloud.google.com/vertex-ai/generative-ai/docs/reference/rest/v1/GenerateContentResponse)를 따릅니다. 구조화 형식 지원과 실제 위험도 판별 품질은 구분합니다.
