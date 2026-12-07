# LLM 선택과 위험 위치 판별 (텍스트 판별 경로)

> [!NOTE]
> 이 문서는 **텍스트 전용 의심 위치·위험도 판별(`RiskAssessor`: Ollama / Vertex 텍스트)** 경로를 설명합니다. 최종 주력 하이브리드 검수 방식인 **Vertex Gemini 90초 음성 검수(`Long90`)**는 원음 클립과 Whisper 초안을 함께 검수하며, 설정 및 검증 결과는 [웹 서비스 README](README.md)와 [크로스도메인 검증 요약](../docs/evaluation-summary-76files.md)를 참고합니다.

웹 설정에서 텍스트 판별용 LLM을 **사용 안 함 / 등록된 로컬 Ollama / Vertex Gemini** 중 선택할 수 있습니다. 외부 LLM은 같은 `RiskAssessor` 계약의 Vertex Gemini 어댑터를 사용합니다. 실제 모델·프로젝트·지역은 PC별로 지정하며 가격·크레딧 적용을 가정하지 않습니다. 인증과 설정은 [Vertex 연결 안내](VERTEX.md)를 따릅니다.

텍스트 판별 경로의 LLM은 전사 원문을 교정하지 않고 구간별 **의심 문자 위치·위험도·이유**만 반환합니다. (초기 실험 결과 소형 로컬 LLM 선별은 `0W/9L`로 주력 경로에서 제외하고, 현재 최종 서비스는 `speech2text-v2` + Vertex Long90 음성 검수를 기본 하이브리드 경로로 사용합니다.)

## 로컬 Ollama 설정

1. 기존 GPU 전사 설정을 완료합니다. 로컬에 설치한 모델을 사용할 Ollama 서버를 준비합니다. 모델 선택·설치와 실제 품질 검증은 별도입니다.
2. 앱을 종료하고 이 폴더의 `llm.example.json`을 **`var/llm.json`**으로 복사합니다. `model`을 실제 설치된 로컬 모델명으로 바꿉니다. 모델을 자동 다운로드하지 않습니다.
3. `run.bat`로 다시 실행하고 `/settings`의 로컬 STT를 v1으로, 텍스트 LLM을 **로컬 LLM · 모델명**으로 선택해 저장합니다. 새 작업부터 적용합니다.

```json
{
  "base_url": "http://127.0.0.1:11434",
  "model": "REPLACE_WITH_INSTALLED_LOCAL_MODEL",
  "timeout_seconds": 120,
  "total_timeout_seconds": 1800,
  "batch_size": 8,
  "max_input_chars": 24000,
  "max_response_bytes": 262144,
  "think": false,
  "keep_alive": "30s",
  "unload_after_job": true
}
```

이 값들은 LLM 요청의 시간·배치·입출력 크기 한도이며 음성 길이 제한과 다릅니다. `think=false`는 reasoning 모델의 숨은 추론 토큰 폭증을 막고, `keep_alive="30s"` + `unload_after_job=true`는 작업 중 배치 사이 모델 재로딩을 피하면서 마지막 배치 후 VRAM을 즉시 반환합니다. CUDA 8GB 환경에서는 Ollama 서버 실행 시 `OLLAMA_FLASH_ATTENTION=0`, `GGML_CUDA_DISABLE_GRAPHS=1`, `OLLAMA_NUM_PARALLEL=1`, `OLLAMA_MAX_LOADED_MODELS=1`, `OLLAMA_CONTEXT_LENGTH=4096` 설정을 권장합니다. 잘라서 버리지 않고 요청을 배치로 나누며, 한 구간과 문맥조차 요청 한도를 넘으면 명시적으로 실패합니다. 한도는 실제 모델의 문맥 크기·처리 속도에 맞춰 설정합니다.

`STT_LLM_CONFIG`를 지정하면 해당 파일을 사용하고, 지정하지 않으면 데이터 폴더의 `llm.json`을 읽습니다. API·워커 양쪽에 같은 설정을 적용해야 합니다. 원클릭 실행은 같은 `var/`를 사용합니다. 설정 파일이 없으면 LLM은 **사용 안 함**만 표시됩니다. 파일이 존재한다는 사실은 모델의 실행·품질 검증이 아닙니다.

이 어댑터는 loopback Ollama 주소만 받습니다. Ollama의 클라우드 모델을 로컬 모델로 등록하지 않습니다. 모델 가중치·Ollama 서버는 실행 도구가 관리하거나 종료하지 않습니다. GPU에서 STT와 LLM이 함께 사용될 때의 VRAM·모델 상주 상태도 별도로 확인해야 합니다.

## 처리와 저장

- 원래 구간 ID·원문·confidence와 앞뒤 구간의 원문을 전달합니다. 음성은 LLM에 전송하지 않습니다.
- Ollama `/api/chat`에 `stream=false`와 JSON schema를 사용하고 결과를 다시 검증합니다. 모델 응답의 구조화 형식은 [Ollama Chat API](https://docs.ollama.com/api/chat)와 [Structured Outputs](https://docs.ollama.com/capabilities/structured-outputs)를 따릅니다.
- 원문을 유지하고 `segment.llm_assessment`에 `segment_id`, `spans`를 저장합니다. 위치는 Unicode 코드 포인트 기준 0부터 시작하는 `[start_char, end_char)`입니다. 위험도는 0~1의 의심 신호이며 실제 오답 확률이 아닙니다.
- 작업별 제공사·요청 모델·프롬프트/설정 해시를 고정합니다. 설정 파일을 바꾸고 다시 실행해도 이미 접수한 작업을 새 설정으로 대신 처리하지 않습니다. 불일치는 `LLM_CONFIGURATION_CHANGED`로 실패합니다.
- `web-result-0.3`은 로컬 원문과 LLM 판별 메타데이터를 보존합니다. 기존 Mock 0.1·로컬 원문 0.2 결과도 계속 조회합니다. DB 스키마를 삭제하거나 초기화하지 않습니다.
- 웹 구간 상세에서 의심한 원문과 위험도를 확인합니다. TXT는 원문입니다. LLM 활성화가 재전사·교정이나 품질 개선 완료를 뜻하지 않습니다.
- 필수 LLM 판별의 통신·응답 계약 실패는 작업 전체 실패 `SELECTION_FAILED`입니다. 자동 재시도나 조용한 LLM 생략은 없습니다. LLM을 생략하려면 **사용 안 함**으로 저장한 뒤 새 작업을 제출합니다.

## 외부 제공사를 추가할 때

공통 `domain/llm.py`의 `RiskAssessor`는 작업 ID와 구간 입력을 받아 `RiskEvaluation`을 반환합니다. 외부 제공사별 SDK·HTTP 형식은 어댑터 내부에서 이 계약으로 정규화합니다. 작업 ID·구간 누락/중복·문자 범위 검증은 공통으로 적용합니다. 현재 실행 설정의 제공사는 `none`, `ollama`, `vertex_gemini`입니다. Vertex는 별도 설정과 텍스트 전송 허용이 있을 때 선택할 수 있습니다.

Vertex는 ADC와 고정된 프로젝트·지역 endpoint를 사용하며 요청 전후의 사용량을 DB에 기록합니다. 다른 외부 제공사를 추가할 때도 인증 참조, 실행 설정 스냅샷, 요청·토큰·실패 기록과 비용 근거를 갖춰야 합니다. 키를 작업 JSON·브라우저·Git에 넣지 않습니다. 미연결 제공사를 선택 가능한 옵션으로 노출하지 않습니다. 실제 호출은 비용과 텍스트 전송 범위를 확인한 뒤 별도 승인된 시험으로 진행합니다.

## 검증 범위

HTTP 대역으로 정상 응답·배치·한글/이모지 위치·누락/중복·범위 초과·잘못된 점수·문장 교정 필드 혼입·시간/크기 제한·재시도 없음·원문 보존·접수 스냅샷·재시작 후 조회를 확인합니다. 브라우저의 제공사 선택과 위험 위치 표시도 별도로 시험합니다.

실제 Ollama 모델의 판별 품질·시간·VRAM과 외부 LLM API는 미검증입니다. 일반 시험은 실제 모델·API 키·유료 호출을 사용하지 않습니다.
