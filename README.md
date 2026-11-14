# Capstone STT

2026-2 캡스톤디자인 5조 · 김현우, 강서우, 양승훈

로컬 STT의 전사 결과와 불확실한 구간을 보존하고, 필요한 구간만 재처리하는 서비스를 개발합니다. 기존 Desktop 앱과 STT·교정 엔진을 유지하면서 **FastAPI 웹 UI·작업 API·별도 전사 워커**를 추가한 브랜치입니다.

**현재 브랜치: `feature/web-service-mvp` · 기본 실행: 한 Windows PC의 `127.0.0.1` · 동시 전사: 1건**

## 지금 사용할 수 있는 것

| 항목 | 현재 상태 |
| --- | --- |
| 웹에서 파일 하나 제출 → 작업 ID → 대기·처리·완료 → TXT 저장 | 구현·Mock 검증 완료 |
| 작업 목록, 구간별 결과, 설정, 재시작 후 조회 | 구현·검증 완료. 설정은 접수 당시 값으로 고정 |
| WAV·FLAC·MP3·AAC·M4A | 형식 검사 및 합성 음성의 변환·처리 검증 완료 |
| Windows 설치·실행·종료 도구 | `web-service/setup.bat`, `run.bat`, `stop.bat` |
| 기존 팀 Whisper 실행체 연동 | 원문 전사 어댑터 구현·대역 검증 완료. **실제 GPU·모델 추론은 미검증** |
| LLM 구간 판별, CLOVA 재전사·병합, 실제 비용·품질 개선 | 후속 구현·검증 대상. 현재 외부 API 호출 없음 |
| 다른 PC에서 GPU 서버로 접속 | 후속 LAN 목표. 현재 실행 도구는 loopback 전용 |

Mock은 화면과 작업 흐름을 시험하는 가짜 전사입니다. LOCAL은 실제 실행체를 연결하는 모드지만 현재 결과는 **원문 전사**이며 교정 전·후 품질 비교가 완성된 상태는 아닙니다. 명세에 적힌 목표와 구현 완료 범위를 구분합니다.

## Windows에서 시작하기

Windows 10/11 **x64**, 로컬 디스크의 작업 폴더, 최초 설치용 인터넷이 필요합니다. Git이 없다면 해당 브랜치의 ZIP을 받아 압축을 풀어도 됩니다.

```powershell
git clone --branch feature/web-service-mvp https://github.com/KimHyun-Woo/capstone-stt.git
cd capstone-stt\web-service
.\setup.bat
.\run.bat
```

탐색기에서도 **`web-service` 폴더의** `setup.bat`를 한 번 실행한 뒤 `run.bat`를 더블클릭하면 됩니다. 저장소 루트의 기존 `setup.bat`·`run_app.bat`는 Desktop용입니다.

1. `setup.bat`에서 **1 Mock**을 선택합니다. uv·Python 3.13.13·잠금된 웹 의존성·FFmpeg/ffprobe를 자동 준비합니다. 시스템 PATH·레지스트리를 변경하지 않고 관리자 권한을 요구하지 않습니다.
2. `run.bat`가 API와 워커를 실행하고 준비가 끝나면 기본 브라우저를 엽니다. 기본 주소는 **http://127.0.0.1:8000**입니다.
3. 짧은 음성을 제출해 작업 상태, `MOCK` 표시, 결과, **TXT 저장**을 확인합니다. Mock 문장은 실제 발화를 인식한 결과가 아닙니다.
4. **`stop.bat`**, 실행 창의 **Ctrl+C**, 또는 실행 창 닫기로 종료합니다. 브라우저만 닫으면 서버는 계속 실행됩니다.

완료 결과·대기 작업은 `web-service/var/`에 남습니다. 종료 당시 처리 중이던 작업은 다음 워커 시작 시 `WORKER_INTERRUPTED`로 기록하며 자동 재실행하지 않습니다. 다시 제출해 새 작업으로 시험합니다.

업데이트는 앱을 종료한 뒤 해당 브랜치에서 `git pull --ff-only`하고 `setup.bat`를 다시 실행합니다. 폴더를 옮긴 경우에도 다시 설정합니다. 다른 PC의 `.venv`·`var`를 복사하지 않습니다.

### 실제 GPU 전사로 바꾸기

먼저 Mock 동작을 확인한 뒤 `setup.bat`를 다시 실행해 **2 로컬 GPU**를 선택합니다. 다음은 별도로 준비해야 합니다.

- **추론용 Python 실행 파일**: 팀 `speech2text/requirements.txt`의 의존성이 설치된 Python 3.13 환경. 현재 기준은 torch 2.11.0, Transformers 5.17.0이며 CUDA를 사용할 수 있어야 합니다.
- **로컬 Whisper 모델 폴더**: Transformers 형식의 설정·전처리 설정·가중치. GGUF나 whisper.cpp 모델을 받는 방식은 아닙니다.
- NVIDIA 드라이버와 해당 추론 환경에서 실제 사용할 수 있는 GPU. 모델에 필요한 VRAM은 아직 실측하지 않았습니다.

설치 도구가 추론 Python·모델·팀 저장소 경로를 받아 개인 설정을 만들고, 패키지 import·CUDA 인식·모델 폴더 구조를 확인합니다. **GPU 패키지·드라이버·모델은 자동 설치하지 않으며 모델 가중치를 로드해 시험하지도 않습니다.** 웹 환경과 추론 환경은 분리합니다.

다시 `run.bat`를 실행해 `LOCAL` 표시를 확인하고 발화가 있는 10~30초 WAV·M4A부터 시험합니다. 모델 로딩 오류, 전사 내용, 구간 시각, 처리 시간, VRAM은 GPU PC에서 별도로 검증해야 합니다. 순서는 [GPU PC 검증 안내](docs/web-windows-gpu-validation.md)에 있습니다.

## 구조와 처리 원칙

```text
브라우저 / API 클라이언트
          │ 업로드·상태·결과 조회
          ▼
FastAPI + Jinja2 ── SQLite / 파일 저장
                              ▲
                              │ 작업 1건씩 점유·결과 저장
                         별도 Python 워커
                              │
                    Mock 또는 로컬 v1 실행체
                              │
                  FFmpeg 정규화 → 팀 Whisper
```

HTTP 요청은 전사 완료를 기다리지 않고 작업 ID를 반환합니다. API와 워커가 같은 `var/`를 사용하며 DB·원본·결과를 보존합니다. `queued → running → completed`와 완료 결과 `success / partial_success / failure`를 구분합니다. 설정 변경은 신규 접수부터 적용하고 대기 작업에도 접수 당시 설정을 유지합니다.

로컬 전사에서는 입력을 16 kHz 모노 PCM WAV로 정규화하고 팀 `midterm_eval/adapters/b_worker.py`의 v1 `transcribe`를 호출합니다. 현재 실행체·모델은 작업마다 새로 실행됩니다. 재전사 구간 묶기·원본 시각 매핑·최종 병합은 향후 엔진 계약에 따르며 웹에서 임의 정책을 추가하지 않습니다.

| 위치 | 내용 |
| --- | --- |
| [`web-service/`](web-service/README.md) | 현재 웹 서비스, Windows 실행 도구, API·워커·테스트 |
| [`app/`](app/README.md) | 기존 Kotlin/Compose Desktop 앱 |
| [`speech2text/`](speech2text/README.md) | 팀 Whisper 전사 엔진과 추론 의존성 |
| [`correction/`](correction/README.md) | 기존 교정 실행체·프롬프트·평가 |
| `midterm_eval/` | 기존 평가 코드와 v1 실행체 어댑터 |
| [`docs/integration/`](docs/integration/team-integration-handoff.md) | 기존 팀 연동 계약 |
| [`docs/web-service-spec.md`](docs/web-service-spec.md) | 웹 서비스 목표 명세. 구현·실측 완료 보고서와 구분 |

기존 Desktop 실행은 `app/`에서 `.\scripts\desktop.ps1`, 검증은 `.\scripts\desktop.ps1 -Verify`를 사용합니다. 상세 준비 사항은 [Desktop README](app/README.md)를 따릅니다.

## 문제 해결·검증 범위

| 증상 | 확인할 것 |
| --- | --- |
| 설치 실패 | 인터넷·회사/학교 네트워크 제한, 설치 창의 오류. 손상된 ZIP은 SHA-256 검사로 거절 |
| 포트 사용 중 | 기존 실행을 종료하거나 `setup.bat -Port 8001` 후 재실행 |
| 실행 환경 변경 안내 | 앱을 종료한 뒤 `setup.bat` 재실행. DB를 삭제하지 않음 |
| CUDA 확인 실패 | 선택한 **추론 Python**의 GPU 지원 torch·드라이버·패키지 버전 확인 |
| 모델 로딩/전사 실패 | `var/logs/api.log`, `worker.log`와 작업 오류 코드 확인. 설정 성공이 모델 실행 성공을 보장하지 않음 |
| 대기 로컬 작업 때문에 설정 변경 거절 | 접수 당시 모델·실행 설정으로 대기 작업을 먼저 완료 |

2026-11-14 Windows에서 팀 브랜치의 전체 시험 **171개를 통과**했습니다. Mock·합성 음성 변환·v1 대역·브라우저·Windows 프로세스 정리와, 검증된 캐시를 사용한 새 폴더의 offline 설치·실행·중복 실행·종료를 포함합니다. 실제 Whisper 품질·속도·VRAM, 장시간 부하, LLM·클라우드·LAN은 검증 완료로 주장하지 않습니다. 상세 실행·개발 시험은 [웹 서비스 README](web-service/README.md), 기존 검증 기록은 [Mock](docs/web-service-mock-verification.md)·[로컬 어댑터](docs/web-local-stt-adapter.md)를 참고합니다.

개인 음성·모델·API 키·실제 `.env`·가상환경·DB·전사 결과·개인 에이전트 설정은 커밋하지 않습니다. 각 파트의 브랜치에서 작업하고 계약을 변경할 때 관련 문서와 예제를 함께 갱신합니다.
