# 저비용 로컬 기반 개인화 STT 서비스

2026-2 캡스톤디자인 5조 (김현우, 강서우, 양승훈)

로컬 STT로 받아쓰고, 틀렸을 것 같은 구간만 로컬 LLM으로 고치는 데스크톱 앱입니다.
강의·회의 자료의 전문용어를 교정 근거로 써서, 클라우드 없이 내 PC에서 전문용어까지 정확하게 받아적는 것이 목표입니다.

새 전사 엔진은 [speech2text-v2](speech2text-v2/README.md)에 독립 패키지로 추가했습니다. PyTorch CPU VAD, 상주 Whisper 워커, 단어 timestamp와 토큰 NLL을 제공하며 모델 자산은 별도로 준비합니다. 현재 웹은 기존 v1 실행체를 사용하고, 웹 어댑터 전환은 후속 단계입니다.

## 전체 흐름

```mermaid
flowchart LR
    A[앱: WAV 선택] --> B[STT: transcribe]
    B -- 검토 필요 구간만 --> C[교정: correct]
    B -- 나머지 --> D[STT: merge]
    C -- 교정 후보 --> D
    D --> E[앱: 교정 전/후 비교 · 저장 · TXT]
```

1. **앱**이 WAV를 관리 폴더로 복사하고 STT를 호출합니다.
2. **STT**가 구간별 원문, 신뢰도, 검토 필요 여부(`review.required`)를 돌려줍니다.
3. 앱이 검토 필요 구간만 **교정**에 보내고, 교정은 구간마다 후보 / 변경 없음 / 실패를 돌려줍니다.
4. 앱이 후보 선택(자동 또는 사용자)을 **STT의 merge**에 보내 전체 전사본을 만듭니다.

## 폴더 구조

| 폴더 | 담당 | 내용 |
|---|---|---|
| `app/` | 앱 담당 | Kotlin Compose Desktop Mock MVP → [실행·기능 안내](app/README.md) |
| `stt/` | STT 담당 | `transcribe`, `merge` 실행 진입점 (추가 예정) |
| [`correction/`](correction/) | 김현우 | `correct` 실행 진입점, 프롬프트, CER 평가 → [README](correction/README.md) |
| [`docs/integration/`](docs/integration/) | 공통 | 연동 계약 문서와 JSON 예시 |

역할 최종 배정은 확정 전입니다. 확정되면 위 표를 고쳐주세요.

## 파트 간 연동 규칙 (subprocess 통신 v1.0)

자세한 내용은 [team-integration-handoff.md](docs/integration/team-integration-handoff.md), 예시는 [integration-examples/](docs/integration/integration-examples/)를 봅니다.

- 앱이 작업마다 프로세스를 새로 실행합니다. HTTP 서버나 상시 실행 프로세스가 아닙니다.
- stdin으로 UTF-8 JSON 요청 1개를 받고, stdout으로 JSON 결과 1개만 출력한 뒤 종료합니다.
- **로그는 전부 stderr로.** stdout에 `print("loading...")`이 섞이면 앱이 결과를 읽지 못합니다.
- 요청의 `schema_version`, `request_id`, `transcript_id`, `operation`을 응답에 그대로 돌려줍니다.
- 정상 결과와 구조화된 오류(`status: "error"`)는 모두 종료 코드 0입니다.
- 작업별 timeout은 현재 120초(임시값)입니다. 각 파트가 처리 시간을 측정해 앱 담당에게 알려줍니다.

### 팀 합의 기록

| 날짜 | 내용 |
|---|---|
| 10/05 | 교정 요청 구간에 앞뒤 한 문장씩 문맥을 포함 (필드 이름 제안: `context_before`, `context_after`, 없으면 `null`) |
| 10/05 | 중간발표는 손으로 만든 용어 목록으로 효과를 증명하고, PDF 용어 추출(RAG)은 중간발표 이후에 진행 |
| — | 도커는 사용하지 않음. 데스크톱 앱이라 사용자에게 도커를 요구할 수 없고, 개발은 가상환경 + requirements.txt로 충분 |

## 일정

| 날짜 | 할 일 |
|---|---|
| ~10/9 (금) | 각 파트 단독 동작 (가짜 데이터로 테스트) |
| 10/10~11 | 첫 연결 |
| ~10/14 | 테스트 녹음으로 세 조건 CER 측정 (STT / +교정 / +교정+용어) |
| ~10/16 (금) | 전체 흐름 완성 + 비교표 + 중간발표 자료 |
| 이후 | 배포 구조, PDF 용어 자동 추출, 외부 API 모드 |

## 협업 규칙

- 각자 브랜치에서 작업하고 `main`에 합칩니다 (예: `correction/prompt-v4`).
- 파이썬 파트는 자기 폴더에 `requirements.txt`와 `.venv`를 따로 둡니다. 가상환경은 `py -3.14 -m venv .venv`로 만듭니다.
- **녹음 파일, 모델 파일, 가상환경은 올리지 않습니다** (`.gitignore`에 등록). 녹음과 정답 전사 원본은 구글 드라이브로 공유합니다.
- 계약(JSON 형식)을 바꿀 때는 먼저 팀에 알리고 `docs/integration/`을 함께 고칩니다.

## Desktop Mock MVP 실행

Windows PowerShell에서 저장소 루트에서 앱 프로젝트로 이동한 뒤 실행합니다. JDK/Android SDK 경로는 각 개발 PC에서 설정하고 `local.properties`는 커밋하지 않습니다.

```powershell
cd app
.\scripts\desktop.ps1
# 컴파일 및 공유 JVM 테스트
.\scripts\desktop.ps1 -Verify
```

앱은 현재 Mock STT·교정·병합으로 실행됩니다. 기존 C 실행 파일과 자동 연결하지 않습니다.
앱 correct Adapter는 `payload.targets`와 앞뒤 원본 Segment 1개씩, `payload.terms`를 전달합니다. 현재 `correction/main.py`는 `payload.segments`를 받으므로 실제 연결 전에 C 실행체의 요청 계약도 맞춰야 합니다. 앱은 전체·구간 오류의 `code`, `message`, `retryable`을 저장·복원합니다. C 실행체도 오류에 Boolean `retryable`을 반환해야 합니다.
팀 공통 계약은 `docs/integration/`, 현재 앱 구현과 전달안 참고 문서는 `app/docs/`에 있습니다. 상세 기능과 제약은 [app/README.md](app/README.md)를 확인합니다.

앱 프로젝트 전체는 `app/`에 있으며, 내부의 `app/`, `core/`, `server/`는 기존 KMP 모듈 구조를 유지합니다. Android·Web·iOS·Server는 템플릿이며 이번 구현·검증 범위는 Desktop입니다.
