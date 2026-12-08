<div align="center">

# Capstone STT

**로컬 기반 하이브리드 한국어 음성 전사 웹 서비스**<br>
*Whisper large-v3-turbo (`28s+FB2`) + Vertex AI Gemini 90초 음성 검수 (`Long90`)*

2026-2 캡스톤디자인 5조 (김현우 · 강서우 · 양승훈)

[주요 기능](#주요-기능) · [처음 설치하기](#처음-설치-및-실행하기) · [외부 API 연결](#외부-서비스-연결-선택) · [성능·비용 검증](#성능-및-비용-검증-ai-hub-76편--4018시간) · [아키텍처](#아키텍처) · [문서](#문서-안내)

</div>

---

내 PC의 GPU(`speech2text-v2`)로 1차 전사 초안을 생성하고, 필요할 때만 외부 API(**Vertex AI Gemini 90초 음성 검수**, CLOVA Speech, 로컬 Ollama)로 정확도를 보완하는 하이브리드 STT 웹 서비스입니다.

- **비용 효율**: AI-Hub 3개 도메인 **76편(`40.18시간`)** 실측 기준, 상용 전 구간 CLOVA 대비 **`18.9%` 비용 (`3.81원/분`, 약 `81%` 절감)**으로 의미 보조 지표(`SeMaScore`·`BERTScore-F1`) 기준 동급 수준 유지 *(2026-12-03 단가 기준; 2027년 2배 인상 시 `37.9%`)*
- **하이브리드 정확도·안정성**: `28초 연속 발화 청킹 + 저밀도 2-pass 폴백` 로컬 초안과 90초 원음 검수(`Long90`)를 결합해, 초안 없는 Gemini 단독 대비 `SAFETY` 영구 공백을 **`30.3% → 0%`**로 제거하고 76편 전 지표에서 유의 우위
- **체크포인트 복구**: 외부 API 오류·한도 도달·프로세스 중단 시에도 로컬 초안과 완료 청크를 단계별 보존해 로컬 재실행 없이 수동 재개

---

## 주요 기능

| 영역 | 제공 기능 |
| --- | --- |
| **원클릭 로컬 설치** | 루트 `setup.bat` 하나로 `uv` · Python 3.13 · FFmpeg · `web-service` 및 (선택 시) `speech2text-v2` GPU 추론 환경·Whisper/VAD 모델까지 자동 준비 |
| **로컬 1차 전사** | 상주 `speech2text-v2` 워커(CPU `pyannote` VAD + GPU `Whisper large-v3-turbo`), `28s continuous_speech` 청킹 + 2-pass 저밀도 누락 자동 폴백 |
| **선택적 2차 검수** | **Vertex Gemini 90초 음성 검수(`Long90`)**, CLOVA Speech 선택 구간 재전사, 로컬 Ollama 텍스트 판별 지원 (외부 호출 전 파일별 전송 동의 필수) |
| **체크포인트 · 수동 재개** | 정규화 WAV·로컬 기준선·완료 응답을 단계별 불변 저장, 중단·부분 실패 시 완료 단위를 재사용해 이어 처리 |
| **검수 · 비교 · 보관** | 단어·띄어쓰기 Diff 강조, 오디오 타임라인, opt-in `순수 망설임 숨기기`(기본 OFF), CLOVA 대비 예상 비용 비교(미확인 토큰 시 `<금액> + α`), UTF-8 녹음명 TXT 저장, 폴더별 `/library` 보관함 |
| **로컬 보안** | 기본 접속 `127.0.0.1`(loopback) 제한, 외부 API 키·Invoke URL은 Windows DPAPI 암호화 저장 |

---

## 처음 설치 및 실행하기

### 사전 준비물

| 실행 모드 | 필요한 환경 | 사전 수동 설치 |
| --- | --- | --- |
| **1) Mock 모드** *(빠른 UI/API 체험)* | Windows 10/11 x64, 인터넷(최초 1회), 여유 공간 약 `1 GB` | **없음** (`setup.bat`이 Python 3.13 · `uv` · FFmpeg 9.0.2 자동 설치) |
| **2) 로컬 GPU `v2` 모드** *(실제 음성 전사 · 권장)* | Windows 10/11 x64, NVIDIA CUDA GPU(CUDA 12.8 지원 최신 드라이버), 인터넷(최초 1회), 여유 공간 약 `6~8 GB` | **NVIDIA GPU 드라이버만 준비** (Python 3.13 · FFmpeg · PyTorch CUDA · Whisper/VAD 모델 자동 준비) |
| **3) 외부 2차 검수** *(선택)* | Google Cloud Vertex AI (ADC 또는 Express API 키) 또는 CLOVA Speech 장문 인식 빌더 키 | 설치 후 웹 `/settings` 연결 도우미에서 등록 |

> [!TIP]
> 시스템 Python이나 FFmpeg를 미리 설치하거나 환경변수(`PATH`)를 수정할 필요가 없습니다. 모든 런타임과 가상환경은 저장소 내부(`web-service/.venv`, `web-service/var/`, `speech2text-v2/.venv`, `speech2text-v2/models/`)에만 격리 설치됩니다.

### Step 1. 저장소 내려받기

Git이 설치되어 있다면 터미널(PowerShell)에서 클론합니다.

```powershell
git clone https://github.com/KimHyun-Woo/capstone-stt.git
cd capstone-stt
```

> Git이 없다면 GitHub 상단 **`Code` → `Download ZIP`**으로 내려받은 뒤 로컬 디스크(예: `D:\capstone-stt`)에 압축을 풀고 해당 폴더로 이동합니다. *(네트워크 공유 경로 `\\...`는 지원하지 않습니다.)*

### Step 2. 통합 설치 (`setup.bat`)

저장소 최상위 폴더에서 `setup.bat`을 실행합니다(탐색기에서 더블클릭도 가능).

```powershell
.\setup.bat
```

실행 후 원하는 모드를 선택합니다.

```text
=== Capstone STT 통합 설치 (Windows 10/11 x64) ===
  1) Mock 모드          : GPU 불필요 · 빠른 UI/API 체험 (Python·FFmpeg 자동 준비)
  2) 로컬 GPU v2 [권장] : NVIDIA CUDA GPU · speech2text-v2 + Whisper/VAD 모델 일괄 준비
  3) 고급 모드          : web-service 상세 설정 직접 선택 (이전 상주 / v1 호환)
```

- **`1` (Mock 모드)**: GPU 없이 약 1분 내 설치 완료. 가짜 전사 결과로 업로드·대기열·Diff·보관함·TXT 흐름을 바로 확인할 수 있습니다.
- **`2` (로컬 GPU `v2` 모드)**:
  1. `web-service` 도구(`uv`, 관리형 Python 3.13.13, FFmpeg 9.0.2, 웹 의존성) 준비
  2. `speech2text-v2` 독립 추론 `.venv` 생성, 고정 해시 PyTorch CUDA 설치, `Whisper large-v3-turbo`·`pyannote` VAD 모델 다운로드 및 SHA-256 검증 *(약 4~5 GB, 이미 준비되어 있으면 자동 재사용)*
  3. CUDA GPU 인식 확인 및 `v2` 프로필(`web-service/var/local-engine.json`) 자동 연결

<details>
<summary><b>CLI 옵션 예시 (질문 없이 설치 · 포트 변경 · 기존 모델 재사용)</b></summary>

```powershell
# 질문 없이 Mock 모드 설치
.\setup.bat -Mode mock -NoPrompt

# 질문 없이 로컬 GPU v2 전체 설치 (포트 8001 사용)
.\setup.bat -Mode v2 -Port 8001

# 이미 받아 둔 모델 폴더/추론 Python을 재사용해 v2 연결
.\setup.bat -Mode v2 -InferencePython "D:\path\to\python.exe" -AssetRoot "D:\stt-assets\models"

# 모델 저장 위치만 다른 드라이브로 지정해 v2 전체 설치
.\setup.bat -Mode v2 -AssetRoot "D:\stt-assets\models"
```

</details>

### Step 3. 실행 및 종료 (`run.bat` / `stop.bat`)

```powershell
.\run.bat            # API·워커 기동 후 http://127.0.0.1:8000 자동 오픈
.\stop.bat           # 안전 종료 (저장된 DB·전사 결과·대기 작업 유지)
```

- 브라우저만 닫아도 백그라운드 서버는 계속 동작합니다.
- 종료는 `.\stop.bat` 또는 실행 창의 `Ctrl+C`를 사용합니다. 브라우저 자동 열기를 끄려면 `.\run.bat --no-browser`를 사용합니다.

---

## 외부 서비스 연결 (선택)

로컬 `v2` 전사만 사용하면 외부 API 호출 없이 PC 내부에서만 동작합니다. Vertex Gemini 90초 음성 검수(`Long90`)나 CLOVA Speech를 추가하려면:

1. `http://127.0.0.1:8000/settings`에서 **외부 서비스 연결 시작** 버튼을 누릅니다.
2. **Vertex Gemini** (서버 ADC 또는 Google Cloud Express API 키, 권장 모델 `gemini-3.8-flash` · 리전 `global`)를 입력하고 **검수 구간의 음성·Whisper 초안·앞뒤 문맥 전송 허용**을 켠 뒤 **등록 → 설정 검사 → 신규 작업에 적용**합니다.
3. 상단 **전사 설정**에서 **로컬 STT v2 + Whisper v2 + Vertex Gemini · 실제 음성 전송**을 선택해 저장합니다.
4. 업로드 화면(`/`)에서 파일별 전송 범위와 호출 안전캡(기본 `160회`)을 확인·동의한 뒤 제출합니다.

> 상세 설정과 단가 입력 방법은 [web-service/README.md](web-service/README.md) 및 [web-service/VERTEX.md](web-service/VERTEX.md)를 참고하세요.

<details>
<summary><b>자주 묻는 문제 해결 (Troubleshooting)</b></summary>

| 증상 | 해결 방법 |
| --- | --- |
| `포트 8000가 사용 중입니다` | 기존 실행 창을 `.\stop.bat`으로 닫거나 `.\setup.bat -Port 8001`로 포트를 변경합니다. |
| `CUDA를 사용할 수 있는 GPU 추론 환경이 필요합니다` / `nvidia-smi` 실패 | CUDA 12.8 지원 최신 NVIDIA 드라이버가 설치돼 있는지 확인하세요. GPU가 없는 PC에서는 `.\setup.bat -Mode mock`으로 체험할 수 있습니다. |
| `.venv\Lib ... 액세스가 거부되었습니다 (os error 5)` | 실행 중인 앱(`.\stop.bat`)과 `.venv`를 연 IDE/VS Code·Python 터미널을 모두 닫고 `web-service\.venv` 삭제 후 `.\setup.bat`을 다시 실행합니다. |
| 설치 도중 네트워크가 끊김 | `.\setup.bat`을 그대로 다시 실행하면 해시 검증을 통과한 파일은 재사용하고 남은 단계부터 이어서 설치합니다. |
| 폴더를 다른 경로로 이동함 | 앱 종료 후 이동한 폴더에서 `.\setup.bat`을 한 번 다시 실행하면 DB를 유지한 채 경로만 갱신됩니다. |

</details>

---

## 화면 미리보기

> 아래 화면은 개인 음성이나 AI-Hub 원문을 사용하지 않고 합성·Mock 데이터로 촬영한 실제 웹 UI 캡처(`2160×1440`)입니다. 클릭하면 원본 해상도로 확대됩니다.

| 전사 작업 (`/`) | 작업 상세 · 구간 검수 (`/jobs/{id}`) | 서버 설정 · 외부 연결 (`/settings`) |
| :---: | :---: | :---: |
| ![전사 작업 화면](docs/assets/ui-upload-home.png) | ![작업 상세 · 구간 검수 단어 Diff 화면](docs/assets/ui-job-diff-review.png) | ![서버 설정 화면](docs/assets/ui-settings.png) |

---

## 성능 및 비용 검증 (AI-Hub 76편 · 40.18시간)

동일 음성 **76편(`40시간 10분 41초`, `40.18시간`)**을 로컬 `speech2text-v2`, 초안 없는 `Gemini 단독`, 제안 하이브리드 `Long90`(`gemini-3.8-flash`, `global`, `thinkingBudget=0`), 상용 전 구간 `CLOVA Speech` 4개 방식으로 비교했습니다. 로컬 `28s+FB2` 63편 개선 추이, 도메인별·무공백 53편 통계 검정, 포렌식, 폐기 대안은 [docs/evaluation-summary-76files.md](docs/evaluation-summary-76files.md)에, 파일별 정량 원본(원문 미포함)은 [docs/evaluation-76files-metrics.csv](docs/evaluation-76files-metrics.csv)에 정리했습니다.

### 전체 76편 종합 비교

| 방식 | Clean CER ↓ | Content CER ↓ | SeMaScore ↑ *(보조)* | BERTScore-F1 ↑ *(보조)* | NLI 오류율 ↓ *(참고)* | 총 비용 (`원/분`) | `SAFETY` / 영구 공백 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| **Whisper 로컬** (`28s+FB2`) | `11.41%` | `10.04%` | `80.51` | `94.01` | `10.68%` | `0원` (`0.00`) | — |
| **Gemini 단독** (`nodraft`) | `11.73%` | `10.89%` | `85.02` | `92.95` | `10.78%` | `6,970원` (`2.89`) | `183건` / `23편 (44분 3초)` |
| **Long90 하이브리드 (제안)** | **`8.33%`** | **`7.73%`** | **`87.68`** | **`95.72`** | **`7.92%`** | **`9,176원`** (`3.81`) | **`0건` / `0편`** |
| **CLOVA Speech** (전 구간) | `7.76%` | `7.06%` | `87.54` | `95.67` | `8.64%` | `48,430원` (`20.09`) | `0건` / `0편` |

> 1차 평가 기준은 ASR 표준인 `Clean/Content CER`입니다. `SeMaScore`·`BERTScore-F1`(`klue/roberta-base`, 문장부호 제거)은 의미 유사도 보조 지표이며, **NLI 오류율**은 정답과 전사 문장이 논리적으로 같은 뜻인지 양방향 자연어 추론(Natural Language Inference, `kf-deberta-base-cross-nli`)으로 판별해 누락·의미 변질 비율을 집계한 참고 보조 지표입니다.

### 도메인별 비교

| 도메인 | 표본 | Clean CER ↓ (`Long90 / CLOVA / Gemini단독`) | NLI 오류율 ↓ *(참고)* (`Long90 / CLOVA / Gemini단독`) | 핵심 요약 |
| --- | ---: | :---: | :---: | --- |
| **방송·라디오 (`71314`)** | 40편 (`18.25h`) | **`7.00%`** / `7.33%` / `11.76%` | **`9.04%`** / `9.47%` / `12.94%` | CLOVA 대비 문자·NLI 모두 유의 우위 (`Clean p=0.003`, `NLI p=0.032`); Gemini 단독 `40전 전승` |
| **다화자 회의 (`464`)** | 12편 (`7.63h`) | `8.90%` / **`8.57%`** / `10.35%` | **`8.43%`** / `8.74%` / `9.64%` | 발화 누락(`DEL`)은 크게 우위이나 구어체 추임새 삽입(`INS`)으로 문자 CER 소폭 열세; NLI·의미 보조 지표는 CLOVA와 동급 |
| **대학 강의 (`71627`)** | 24편 (`14.30h`) | `10.22%` / **`7.93%`** / `12.64%` | **`5.41%`** / `7.01%` / `7.47%` | 영문 원어·수식 기호 표기 차이로 원시 CER 불리; 순수 한국어(`6.99% vs 7.49%`), 공식 `Dual-Tag` 전문용어(`89.3% vs 86.4%`), NLI 오류율 우위(`p=0.016`) |

- **비용 대비 품질**: `2026-12-03` 단가 기준 `Long90` 확인 비용은 **`9,175.91원 + α`** (`3.81원/분`, 토큰 미확인 `16/1,584`회 별도)으로 CLOVA(`48,430원`)의 **`18.9%`**이며, 의미 보조 지표(`SeMaScore 87.68 vs 87.54`, `BERTScore-F1 95.72 vs 95.67`)에서 통계적 동급 수준을 유지했습니다. *(`2027-01-01` Vertex 단가 2배 인상 가정 시 `37.9%`, `7.62원/분`.)*
- **로컬 초안의 필수성**: 초안 없는 Gemini 단독은 최소 프롬프트·45초 반분할에도 `23/76편(30.3%)`에서 `SAFETY` 영구 공백과 허공 과금(`531원`)이 발생했습니다. 공백이 전혀 없는 **`53편`만 분리해 비교해도** `Long90`이 Clean CER `8.50% vs 9.99%`, `≥10자` 장문 누락 `5.1배` 감소(`821 vs 4,151자`, `p < 1e-10`)로 전 지표 유의 우위를 보였습니다.
- **운영 안정성 (`Long90`)**: 76편 `1,584`회 호출에서 `SAFETY` 차단 `0건`, `thinking` 토큰 `0건`, `HTTP 429` 1건, 타임아웃 반분할 복구 `21회`, 부분 성공 `3건`(실패 슬롯은 로컬 Whisper 초안으로 자동 보존)을 기록했습니다.

<p align="center">
  <img src="docs/assets/aihub-76-cer-comparison.png" alt="AI Hub 76편 도메인별 4자 비교 — Clean CER 및 양방향 NLI 오류율 (보조 지표)" width="88%">
</p>

---

## 아키텍처

```mermaid
flowchart LR
    A["웹 업로드 (/)\n단일·다중 FIFO 큐 · 전송 동의"] --> B["FFmpeg 정규화\n16kHz Mono PCM16 WAV"]
    B --> C["로컬 1차 전사 (speech2text-v2)\nPyTorch CPU VAD + 상주 Whisper\n28s 청킹 · 저밀도 2-pass 폴백"]
    C -- "로컬 전용" --> E["결과 확인 · Diff · TXT 저장\n전사 보관함 (/library)"]
    C -- "선택적 2차 검수" --> D["Vertex Gemini Long90 (90s 원음+초안)\n또는 CLOVA 구간 재전사 · 로컬 LLM"]
    D -- "가드 통과 / 반분할 복구\n(실패 시 로컬 초안 보존)" --> E
```

### 저장소 구조

```text
capstone-stt/
├── setup.bat / run.bat / stop.bat    # 최상위 원클릭 통합 설치·실행·종료 진입점
├── web-service/                      # FastAPI + Jinja2 + SQLite 로컬 웹 서비스 및 워커
│   ├── src/stt_service/              # API, FIFO 큐, 체크포인트 재개, Long90/CLOVA/Ollama 어댑터
│   ├── windows/                      # 통합·웹 Windows 부트스트랩 스크립트 및 고정 도구 해시
│   └── tests/                        # API · DB · 런처 · Playwright 브라우저 E2E 테스트
├── speech2text-v2/                   # 독립 GPU 추론 패키지 (CPU pyannote VAD + 상주 Whisper)
│   ├── transcription_pipeline/       # 28s continuous_speech 청킹, 저밀도 2-pass 폴백, NDJSON 워커
│   ├── scripts/                      # 고정 revision 모델 다운로드 · ONNX→Torch VAD 변환 · 무결성 검증
│   └── tests/                        # 엔진 계약 · 복구 · 프로세스 단위 테스트
└── docs/                             # 76편 최종 검증 요약, 화면 설명서, 시각화 자료, 초기 설계 기록
```

---

## 개발 및 테스트

```powershell
# 1) web-service 정적 분석 및 전체 테스트 (비브라우저 + Playwright 브라우저)
cd web-service
uv sync --locked
.\.venv\Scripts\ruff.exe check src tests
.\.venv\Scripts\python.exe -m pytest -q

# 2) speech2text-v2 엔진 단위·계약·복구 테스트
cd ..\speech2text-v2
.\.venv\Scripts\python.exe -m unittest discover -s tests -q
```

- **정적 분석**: `ruff check src tests` — **`0 errors`**
- **웹 서비스 (`web-service`)**: 비브라우저 **`662 passed`** + Playwright 브라우저 **`76 passed`** + 오프라인 새 폴더 부트스트랩(일반·긴 경로·상대경로·손상 아카이브) **`4 passed`**
- **추론 엔진 (`speech2text-v2`)**: 단위·계약·복구·프로세스 **`116 passed, 0 failed`**
- **루트 통합 실전 E2E**: 격리 폴더에서 루트 `setup.bat` (Mock / `v2` / 대화형 재실행 / 자동 위임) → `run.bat` → RTX 4060 Ti 실제 GPU 전사 → Chromium 업로드·TXT 다운로드·`/library` → `stop.bat` 통과 확인

---

## 문서 안내

### 최종 기준 문서
- **76편 크로스도메인 검증 요약 · 정량 CSV**: [docs/evaluation-summary-76files.md](docs/evaluation-summary-76files.md) · [docs/evaluation-76files-metrics.csv](docs/evaluation-76files-metrics.csv)
- **웹 화면 설명서 · 시연 순서**: [docs/web-ui-guide.md](docs/web-ui-guide.md)
- **웹 서비스 운영 · API 상세**: [web-service/README.md](web-service/README.md) · [web-service/VERTEX.md](web-service/VERTEX.md) · [web-service/LLM.md](web-service/LLM.md)
- **로컬 전사 엔진 계약 · 수동 설치**: [speech2text-v2/README.md](speech2text-v2/README.md)

<details>
<summary><b>초기 설계·마일스톤 기록 (2026-11-11~11-25 v0.2 참고 문서)</b></summary>

> 아래 문서들은 초기 설계·구현 단계의 기록입니다. 이후 추가된 Long90 90초 음성 검수, `28s+FB2`, `/library`, Diff UI, 망설임 필터 등 최종 동작은 위 **최종 기준 문서**를 우선합니다.

- [docs/web-service-spec.md](docs/web-service-spec.md) · [docs/web-ui-spec.md](docs/web-ui-spec.md) · [docs/web-service-design-plan.md](docs/web-service-design-plan.md)
- [docs/web-engine-contract.md](docs/web-engine-contract.md) · [docs/web-stt-v2-migration.md](docs/web-stt-v2-migration.md) · [docs/web-provider-connection-plan.md](docs/web-provider-connection-plan.md)
- [docs/web-ui-design.md](docs/web-ui-design.md) · [docs/web-local-stt-adapter.md](docs/web-local-stt-adapter.md) · [docs/web-service-mock-verification.md](docs/web-service-mock-verification.md) · [docs/web-windows-gpu-validation.md](docs/web-windows-gpu-validation.md)

</details>

<details>
<summary><b>주요 보존 브랜치 안내</b></summary>

| 브랜치 | 역할 |
| --- | --- |
| `main` | 최종 통합 제출물 (루트 진입점 + `web-service` + `speech2text-v2` + 최종 문서) |
| `feat/web-long90-v3` | Long90 웹 통합·Diff UI·망설임 필터·업로드 UX 완료 시점 스냅샷 |
| `fix/long90-correctness` | 단독 Long90 코어 엔진 및 오프라인 평가 기준선 (`@ad48368`) |
| `integration/web-hybrid-v2-20261126` | Long90 통합 이전 웹·v2·CLOVA·초기 Desktop/v1 통합 상태 |
| `integration/midterm` | 중간발표 자료, Desktop MVP(`app/`), 초기 v1(`speech2text/`)·교정 프로토타입 |

</details>

---

## 알려진 제약 및 향후 과제

- **단일 PC · Windows 전용 구조**: 기본 접속을 `127.0.0.1`(loopback), 워커 1개·동시 전사 1건으로 제한하며 외부 API 키는 Windows DPAPI로 암호화합니다. 공용 Linux/Docker 다중 사용자 서버로 확장하려면 인증·다중 워커 구조와 Linux 대칭키 암호화 백엔드가 필요합니다.
- **비용·운영 리스크**: `2027-01-01` Vertex 단가 2배 인상 시 비용 비중 상승(`18.9% → 37.9%`), 원거리 극저음량 OOD에서의 Vertex `SAFETY` 차단 가능성, 다화자 장문 테일 지연 및 로컬→외부 순차 E2E 처리 시간은 후속 최적화 과제입니다.

---

## 팀 및 저작권 고지

- **팀원**: 2026-2 캡스톤디자인 5조 (김현우 · 강서우 · 양승훈)
- **저작권**: 본 저장소의 프로젝트 코드는 **학술·캡스톤 과제 제출용(All Rights Reserved)**으로 작성되었으며, 팀의 사전 허가 없는 무단 복제·상업적 재배포를 허용하지 않습니다.
- **서드파티 고지**: 로컬 추론 모델(`openai/whisper-large-v3-turbo`, `pyannote/segmentation-3.0`) 및 의존성의 원본 라이선스·출처 고지는 [speech2text-v2/THIRD_PARTY_NOTICES.md](speech2text-v2/THIRD_PARTY_NOTICES.md)에 보존되어 있습니다.
- 녹음 파일, 모델 가중치, 가상환경(`.venv/`), 실행 DB(`var/`), API 키·인증 파일은 저장소에 포함하지 않습니다.
