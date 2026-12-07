# 외부 제공사 웹 연결 설정·구현 현황

> [!NOTE]
> 초기 웹 연결 구현 기록(2026-11-17~11-18)입니다. 이후 최종 통합에서 **Vertex Gemini 90초 음성 검수(`Long90`)**와 **CLOVA 구간 재전사**가 연결되었으며 76편(40.17h) 실측이 완료되었습니다. 최신 운영 절차와 검증 결과는 [웹 서비스 README](../web-service/README.md) 및 [크로스도메인 검증 요약](evaluation-summary-76files.md)을 참고합니다.

작성일: 2026-11-17. 갱신일: 2026-11-18. 웹 연결의 등록·로컬 검사·버전 적용/중지·명시적 합성 데이터 시험을 구현했다. **실제 계정 인증·유료 요청·크레딧 적용은 검증하지 않았다.** CLOVA 일반 작업의 구간 재전사·시간 매핑·최종 병합은 후속 범위다.

기능 기준은 [서비스 명세](web-service-spec.md), 실행 순서는 [서비스 README](../web-service/README.md)와 [Vertex 안내](../web-service/VERTEX.md)를 따른다. 브라우저는 같은 서버의 관리 API만 호출하고 Google/NAVER 모델 API는 서버에서 호출한다.

## 1. 제공사별 구현 범위

| 항목 | Vertex Gemini | CLOVA Speech |
| --- | --- | --- |
| 웹 입력 | 서버 ADC / Google Cloud Express API 키, 프로젝트·지역·모델, 요청·출력 한도, 텍스트 전송 허용 | 장문 인식 빌더 Invoke URL·Secret Key, 언어, 음성 전송 허용 |
| 일반 작업 적용 | 로컬 STT v1의 위험 위치·위험도 판별. 원문 유지 | 미연결. 연결 버전을 지정해도 외부 STT 선택은 활성화하지 않음 |
| 실제 시험 기능 | 고정 합성 문장 1회, 출력 최대 32토큰 | 1초 합성 무음 WAV 1회, 동기 로컬 파일 인식 |
| 이번 검증 | 가짜 ADC/API 키와 HTTP 대역, 별도 워커 프로세스 | 가짜 키·URL과 합성 응답. 실제 음성 전송 없음 |

Express는 프로젝트·지역이 없는 `https://aiplatform.googleapis.com/v1/publishers/google/models/{model}:generateContent`와 `x-goog-api-key`를 사용한다. ADC의 프로젝트 경로와 별도이며 AI Studio 또는 임의의 표준 프로젝트 키에 대한 호환성을 보장하지 않는다. 계정·키의 Express 자격은 사용자가 확인한다. [Google Cloud API 키](https://docs.cloud.google.com/vertex-ai/generative-ai/docs/start/api-keys) · [Express API](https://docs.cloud.google.com/vertex-ai/generative-ai/docs/start/express-mode/vertex-ai-express-mode-api-reference)

CLOVA는 장문 인식 빌더의 Invoke URL + Secret Key와 `X-CLOVASPEECH-API-KEY`를 사용한다. NCP 범용 Access Key·CLOVA Studio 키와 구분한다. 허용 URL은 HTTPS의 `clovaspeech-gw.ncloud.com/external/v1/{domain}/{token}`이며 임의 호스트·포트·쿼리·리다이렉트는 허용하지 않는다. [장문 인식 빌더](https://guide.ncloud-docs.com/docs/clovaspeech-builder-long) · [로컬 파일 인식 API](https://api.ncloud-docs.com/docs/ai-application-service-clovaspeech-longsentence-local)

## 2. 웹 사용 순서와 상태

### 처음 연결하는 사용자를 위한 도우미

`서버 설정 → 외부 서비스 연결 시작`으로 선택적으로 연다. 실행 시 자동 표시하지 않고 Mock 흐름을 유지한다. 서비스 선택 → 계정·인증 준비 → 정보 입력 → 검사·시험 → 적용·완료의 5단계다. Vertex Express 키/서버 ADC의 차이와 준비 순서를 설명하고 사용자가 고른다. CLOVA는 콘솔 이용 신청·도메인·빌더 설정 → 연동 정보까지 안내한다. 공식 문서/콘솔 링크를 제공하며 ADC 터미널 명령은 복사만 한다. 가입·CLI 실행·결제 변경·OAuth 인증을 앱이 대신 수행하지 않는다.

도우미는 기존 연결 카드·관리 API를 재사용한다. 등록된 버전과 입력이 일치해야 검사로 진행하고, **로컬 검사 `local_ready`가 필수이며 실제 API 시험은 선택**이다. 미등록·미저장 변경·로컬 검사 실패·폐기 버전은 다음/적용을 막는다. 실제 시험은 기존 합성 데이터 전송·과금 확인과 요청 원장을 사용한다. 시험 실패/불명확을 성공으로 표시하지 않지만 로컬 검사를 통과한 연결의 적용을 강제 차단하지 않는다. 실제 시험이 없으면 제공사 권한/호출 성공 미확인을 표시한다.

Vertex 적용 후 전사 설정으로 이동해 로컬 STT v1·Vertex를 선택하고 별도로 저장한다. 도우미는 전역 모드를 자동 변경하지 않는다. CLOVA 완료는 연결 정보 지정이며 일반 구간 재전사 지원을 뜻하지 않는다. 처리 중 단계 이동/닫기를 막고 닫기·등록 응답 뒤 비밀 입력을 비운다. 모달을 닫으면 같은 입력 카드를 원래 위치로 돌려놓으며 새 API·DB·인증 저장 경로를 추가하지 않는다.

### 직접 관리

1. `서버 설정 → 외부 서비스 연결`에서 인증 방식·일반 설정을 입력하고 **새 버전 등록**을 누른다. 키·Invoke URL은 비밀번호 입력란이며 응답 성공/실패 후 비운다. 기존 키로 설정만 바꾸려면 표시 중 버전의 인증 재사용을 명시한다.
2. **설정 검사**로 필수값·형식·암호 해독·ADC 출처를 로컬에서 확인한다. `local_ready`는 모델 호출이나 실제 권한 검증의 성공이 아니다. 미등록·미검증·설정 재확인·폐기 상태를 구분한다.
3. 필요하면 접힌 **실제 호출 시험**에서 합성 데이터 전송과 과금 가능성을 각각 확인한다. 저장·조회·검사·적용만으로 시험을 시작하지 않는다.
4. Vertex는 **신규 작업에 적용** 후 위쪽 전사 설정에서 로컬 STT v1과 Vertex LLM을 선택해 저장한다. 연결 버전 발행과 LLM 모드 선택은 별도다. 웹 변경은 API·워커 재시작 없이 신규 작업부터 적용한다.
5. **신규 적용 중지**는 기존 대기 작업의 버전을 유지한다. 활성 Vertex를 중지/폐기하거나 텍스트 전송을 허용하지 않는 버전을 발행하면 신규 작업의 전역 LLM 모드는 `none`으로 전환한다. 제공사 계정 로그아웃·전역 키 폐기는 수행하지 않는다.
6. **인증 버전 폐기**는 과거 재개가 막힐 수 있다는 확인이 필요하다. 해당 버전을 참조하는 대기/실행 작업이 있으면 409로 거절한다. 이미 시작한 외부 요청의 취소를 보장하지 않는다.

시험 상태는 연결 버전별 과거 기록이며 현재 모델 가용성·무료 적용을 뜻하지 않는다. CLOVA에는 항상 일반 구간 재전사/매핑 미연결을 표시한다. 화면 재조회는 비밀값을 복원하지 않으며 요청 ID·버전 외의 인증값을 브라우저 저장소에 넣지 않는다.

## 3. 비밀 저장·ADC·운영 경계

- Windows 서버 실행 계정의 **DPAPI**로 키·민감한 Invoke URL·ADC 출처 설명을 암호화해 DB의 별도 연결 버전에 저장한다. 작업 스냅샷에는 비밀값 없는 설정 지문과 연결 버전 UUID만 보존한다. 평문 저장 대체 경로는 없다. API와 워커는 같은 데이터 폴더·Windows 계정을 사용해야 한다.
- DPAPI 복구는 일반적으로 같은 사용자·PC에 종속된다. 다른 PC/계정에서는 연결을 다시 등록한다. `var/`·DB·WAL·백업은 개인 데이터로 관리하며 Git에 넣지 않는다. 앱의 버전 폐기는 현재 비밀 참조를 제거하지만 SQLite 이전 페이지·백업의 완전 삭제나 제공사 키 폐기를 보장하지 않는다. [CryptProtectData](https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata)
- ADC는 서버의 `GOOGLE_APPLICATION_CREDENTIALS` 또는 gcloud 기본 ADC 파일에서 지원 형식(`authorized_user`, `service_account`)을 읽는다. 웹에 JSON·access/refresh token을 업로드하지 않는다. 메타데이터 서버·연합 인증·웹 OAuth 로그인은 이번 구현에 포함하지 않는다.
- ADC 연결은 출처 경로와 refresh grant/서비스 계정·quota project 등의 지문에 고정한다. 토큰·만료 시각 같은 갱신 값은 지문에서 제외하고 SDK가 토큰을 갱신한다. 출처/계정/인증 자료를 바꾸면 이전 작업이 다른 인증으로 전환되지 않고 실패한다. 재로그인·계정 변경 후에는 새 연결 버전을 등록한다.
- 관리 세션은 만료 1시간의 HttpOnly·SameSite 쿠키와 CSRF 헤더를 사용한다. 변경 요청의 Origin 일치·기존 loopback Host 보호·32 KiB 본문 제한을 검사한다. 연결 API 응답은 오류도 `no-store`이며 원시 제공사 오류·키·인증 경로를 공개하지 않는다. **이 세션은 LAN 사용자 인증/권한 구현이 아니다.** LAN 공개는 명세 3.1 검증 후 별도로 진행한다.

## 4. 작업 스냅샷·교체·호환성

DB **v9**는 `connection_heads`(신규 적용/초안·revision), `connection_versions`(불변 profile·암호문·검사 상태), `connection_probes`(시험 요청 원장), `admin_sessions`(세션/CSRF 해시·만료)를 추가한다. 기존 작업·결과·요청 키는 유지하며 초기화/전환 실패 시 롤백한다.

웹 연결 초안을 저장한 것만으로 기존 `var/vertex.json`의 설정을 중지하지 않는다. 명시적으로 발행하거나 중지한 뒤부터 웹 관리 상태를 우선한다. 접수 트랜잭션에서 활성 버전 UUID와 profile 지문을 고정하고, 별도 워커는 작업 버전을 읽는다. 키 교체·신규 적용 중지 후에도 이미 접수한 작업·수동 재개는 원래 버전을 사용하며 실패 시 다른 키/모델/계정으로 자동 전환하지 않는다. **웹 연결 도입 전 파일 설정으로 접수한 작업은 기존 profile/ADC 계약을 유지하며 인증 버전을 소급 생성하지 않는다.**

전사 설정 저장은 같은 쓰기 트랜잭션에서 현재 적용 가능한 LLM profile을 재확인한다. 연결 중지 직전의 화면이 Vertex를 다시 선택해 저장하는 경합은 거절한다. 텍스트 전송을 허용하지 않는 버전을 발행할 때도 신규 작업의 전역 Vertex 모드를 `none`으로 전환하며 기존 작업 스냅샷은 유지한다.

Vertex의 원본·재개 계보 요청 한도와 기존 사용량은 키 교체로 초기화하지 않는다. CLOVA 응답 정규화는 제공사 응답의 상대 시각을 읽는 단계까지만 구현했다. 음성 창 묶기·원본 시각 복원·구간 배정·최종 병합·실제 과금/예산 정책은 기존 엔진 계약의 후속 범위이며 담당을 임의로 확정하지 않는다.

## 5. 시험 원장·전송·과금

실제 시험은 전송 허용 설정과 별도의 전송/과금 확인을 모두 요구한다. 외부 HTTP 전에 `(provider, Idempotency-Key)`와 연결 버전을 `prepared`로 커밋한다. 같은 키·같은 버전은 기존 상태만 반환하고, 다른 버전은 충돌로 거절한다. 성공·실패·응답 불명 모두 자동 재호출하지 않는다.

응답을 받으면 `response_received` 또는 `failed`, 전송 결과를 알 수 없으면 `unknown`으로 기록한다. 도중 프로세스가 끝나 남은 `prepared`는 진행 중 또는 결과 불명으로 취급하고 같은 키로 다시 전송하지 않는다. 브라우저는 현재 탭에 시험 키/버전만 보존하며 **새 시험 요청 준비**는 별도 동작으로 동의 체크를 해제한다. 새 키 요청은 이전 처리가 진행됐더라도 추가 비용을 발생시킬 수 있다.

기록에는 안전한 오류 코드·HTTP 상태·보고된 토큰·전송 길이와 제공사 응답 ID의 SHA-256 지문만 남긴다. 모델 응답 원문·인증값·사용자 전사문은 시험 기록에 넣지 않는다. CLOVA의 1초 음성은 **전송 길이**이며 최소 청구 단위·실패 과금·금액은 미확인이다. Vertex 모델 HTTP도 1회로 제한하며 ADC는 필요할 때 별도 토큰 교환 통신을 할 수 있다.

$300 크레딧 잔액·유효기간·서비스 적용 여부와 Express 체험 자격은 각 계정에서 확인해야 한다. 앱은 결제 전환·크레딧 차단·계정 지출 상한을 설정하지 않는다. 최신 조건과 제한은 [Vertex 안내](../web-service/VERTEX.md)를 참고한다. 이번 구현 중 실제 사용자 자격증명이나 유료 요청은 사용하지 않았다.

## 6. 관리 API와 완료 근거

기본 경로는 `/v1/admin/connections`다. `/session` 외에는 관리 쿠키와 `X-STT-CSRF`, 변경 요청에는 같은 서버의 `Origin`이 필요하다. 키는 기존 전역 설정 PATCH나 작업 업로드에 넣지 않는다.

| 메서드·상대 경로 | 동작 |
| --- | --- |
| `GET /session` | 로컬 관리 세션·CSRF 발급 |
| `GET` | 비밀값 없는 버전·검사 상태·최근 시험 조회 |
| `POST /{provider}` | `expected_revision`·일반 설정·새 비밀값 또는 명시적 인증 재사용으로 버전 등록 |
| `POST /{provider}/{version_id}/check` | 로컬 검사. 외부 요청 없음 |
| `POST /{provider}/{version_id}/publish` | revision 확인 후 신규 적용 버전 지정 |
| `POST /{provider}/disable` | revision 확인 후 신규 적용 중지 |
| `POST /{provider}/{version_id}/revoke` | revision·재개 불가 확인 후 해당 인증 버전 폐기 |
| `POST /{provider}/{version_id}/probe` | 필수 요청 키·전송/과금 확인 후 합성 데이터 시험 1회 또는 기존 기록 조회 |

`provider`는 `vertex_gemini` 또는 `clova`다. 등록·적용/중지·폐기는 낙관적 revision 충돌을 검사하며 비밀값을 응답에 돌려주지 않는다. 요청 모델은 OpenAPI에서도 확인할 수 있으나 비밀 입력은 관리 웹을 우선한다.

2026-11-18 전체 회귀 **391개 통과·4개 opt-in 건너뜀**. DPAPI·평문 비저장·CSRF/Origin/본문 제한·오류 응답 비밀 비노출·legacy profile 호환·별도 워커의 교체 전/후 인증 고정·사용 중지/폐기·키 교체/중지 후 원래 인증으로 재개·모드 저장 경합·전송 금지 버전 적용·시험 동의/같은 키 보호·CLOVA 합성 요청/응답·v8→v9 전환/롤백·넓은 화면/390px를 검증했다. 상세 실행은 서비스 README를 따른다. 실제 모델·외부 인증·유료 전송·GPU 성능·LAN·CLOVA 일반 구간 통합은 검증 결과에 포함하지 않는다.

연결 도우미 추가 후 연결 화면 8개와 Ruff가 통과했다. 전체 회귀 첫 실행의 기존 업로드 3개 `ReadTimeout`과 최종 재검증 11개 통과는 [서비스 README의 검증 기록](../web-service/README.md#5-개발과-검증)을 따른다. 새 도우미 검증은 가짜 키·HTTP 대역·서버 ADC 미준비 상태로 수행했으며 실제 외부 계정 인증이나 유료 전송을 수행한 기록이 아니다.
