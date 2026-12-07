# 저비용 로컬 기반 개인화 STT 서비스

2026-2 캡스톤디자인 5조 (김현우, 강서우, 양승훈)

내 PC에서 로컬 STT(`speech2text-v2`)로 먼저 음성을 전사하고, 필요할 때만 외부 API(Vertex AI Gemini · CLOVA Speech)나 로컬 LLM으로 정확도를 보완하는 로컬 우선 하이브리드 STT 웹 서비스입니다.

이 `main` 브랜치는 최종 통합 서비스(**`web-service/`**, **`speech2text-v2/`**, **`docs/`**) 중심으로 정리되어 있습니다. 초기 Desktop 앱(`app/`)·v1 전사(`speech2text/`)·로컬 교정 프로토타입(`correction/`)·중간발표 자료(`midterm_eval/`)는 기존 브랜치(`integration/midterm`, `integration/web-hybrid-v2-20261126`, `feat/web-long90-v3`)와 Git 이력에 그대로 보존되어 있습니다.

## 전체 흐름

```mermaid
flowchart LR
    A["웹 업로드 (/)"] --> B["로컬 전사 (speech2text-v2)"]
    B -- "로컬 전용" --> D["전사문 확인 · TXT 저장"]
    B -- "선택적 보정 / 음성 검수" --> C["Vertex Gemini · CLOVA · 로컬 LLM"]
    C --> D
```

1. **업로드 (`/`)**: 웹에서 음성을 접수하고(단일·다중 파일, FIFO 대기열), 외부 전송 사용 시 파일별 전송 범위와 동의 상태를 확인합니다.
2. **로컬 전사 (`speech2text-v2`)**: FFmpeg 정규화 후 PyTorch CPU VAD와 상주 Whisper 워커(`28s` 청킹·저밀도 폴백)로 1차 전사문, 단어 시각, 토큰 NLL을 생성합니다.
3. **선택적 보정·검수**: 설정에 따라 로컬 전사만 사용하거나, Vertex Gemini 90초 오디오 검수·CLOVA Speech 구간 재전사·로컬 LLM 판별을 추가로 실행합니다. 외부 호출이 실패하거나 중단되어도 로컬 전사문은 보존합니다.
4. **확인·저장·재개 (`/jobs/{id}`, `/library`)**: 최종 전사문과 구간별 초안·교정 비교(Diff), 선택적 망설임 숨기기, 비용 요약을 확인하고 TXT로 저장합니다. 중단된 작업은 완료 단위를 재사용해 수동 재개할 수 있습니다.

## 폴더 구조

| 폴더 | 내용 | 안내 |
|---|---|---|
| [`web-service/`](web-service/) | FastAPI + Jinja2 + SQLite 로컬 웹 서비스, 작업 큐·체크포인트 재개·외부 연결 설정·Diff UI | [web-service/README.md](web-service/README.md) |
| [`speech2text-v2/`](speech2text-v2/) | PyTorch CPU VAD + 상주 Whisper 전사 엔진 독립 패키지 | [speech2text-v2/README.md](speech2text-v2/README.md) |
| [`docs/`](docs/) | 화면 명세, 사용 설명서, 엔진 계약, 외부 서비스 연결 설계 문서 | [docs/web-ui-guide.md](docs/web-ui-guide.md) |

## 빠른 실행 (Windows 10/11 x64)

```powershell
cd web-service
.\setup.bat
.\run.bat
```

- **Mock 모드 확인**: `setup.bat`에서 `1 Mock`을 선택하면 Python·uv·FFmpeg를 자동 준비하며, `run.bat` 실행 시 `http://127.0.0.1:8000`으로 열립니다. 종료는 `.\stop.bat`을 사용합니다.
- **실제 로컬 GPU 전사 (`speech2text-v2`)**: [`speech2text-v2/README.md`](speech2text-v2/README.md)에 따라 별도 추론 환경과 모델 자산을 준비한 뒤, `web-service/local-engine-v2.example.json`을 설정해 `.\setup.bat -Mode local -EngineProfile <경로>`로 연결합니다.
- **외부 서비스 연결**: 웹의 `/settings` 연결 도우미에서 Vertex AI(ADC 또는 Express API 키)나 CLOVA Speech 키를 등록·검사·적용할 수 있습니다. 상세 절차는 [`web-service/README.md`](web-service/README.md)를 참고합니다.

## 주요 특징 및 현재 범위

- **로컬 우선 및 보안**: 기본 접속은 `127.0.0.1`(loopback)로 제한하며, 외부 API 없이 오프라인 로컬 전사만 실행할 수 있습니다. 외부 인증 키는 Windows DPAPI로 암호화해 저장합니다.
- **단계별 체크포인트와 복구**: 정규화 음성, 로컬 기준선, 외부 검수 응답을 단계별로 저장합니다. 외부 API 오류·한도 도달·워커 중단 시에도 로컬 전사 결과를 보존하며, 재개 화면에서 완료 구간을 재사용해 이어서 실행할 수 있습니다.
- **현재 제약**: 한 PC·워커 1개·동시 전사 1건의 로컬 설치형 구조입니다. 공용 다중 사용자 서버 배포나 Linux/Docker 환경 실행을 위해서는 인증·다중 워커 구조와 Linux용 키 암호화 백엔드 추가가 필요합니다.

## 주요 문서

- 화면 설명서·시연 순서: [docs/web-ui-guide.md](docs/web-ui-guide.md)
- 화면·API 명세: [docs/web-ui-spec.md](docs/web-ui-spec.md) · [docs/web-service-spec.md](docs/web-service-spec.md)
- v2 전사 엔진 연동 안내: [docs/web-stt-v2-migration.md](docs/web-stt-v2-migration.md)
- 외부 서비스 연결 설계: [docs/web-provider-connection-plan.md](docs/web-provider-connection-plan.md)

## 협업 규칙

- 각자 브랜치에서 작업하고 리뷰 후 `main`에 합칩니다.
- 파이썬 파트(`web-service/`, `speech2text-v2/`)는 각 폴더에 독립 가상환경(`.venv`)과 의존성 파일을 유지합니다.
- **녹음 파일, 모델 가중치, 가상환경, 실행 DB(`var/`), API 키·인증 파일은 올리지 않습니다** (`.gitignore`에 등록).
- API나 엔진 입출력 계약을 바꿀 때는 `docs/` 문서를 함께 갱신합니다.
