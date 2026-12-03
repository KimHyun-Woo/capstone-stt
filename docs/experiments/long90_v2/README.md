# Gemini 90초 롱청크 하이브리드 STT (`long90_v2` · `v3` 보완 진단) 실험 기록

> [!IMPORTANT]
> 본 디렉터리는 **실험 검증 기록·수치 지표·독립 실행 가드 단위테스트 전용**이며, 기존 웹 서비스 프로덕션 코드(`web-service/`, `speech2text-v2/`, `app/`)는 수정하지 않았습니다.
> AI-Hub 전사 원문, 오디오, API 캐시 JSON, 개인 녹음 정보, 인증정보·개인 절대경로는 일절 포함되어 있지 않습니다.

## 디렉터리 구성

- **문서**
  - `00_검증요약_Blind20_long90_v2_20261203.md`: Blind 20 봉인 테스트 핵심 결과 및 5대 리스크 요약
  - `01_EXPERIMENT_LOG_blind20_long90_v2_20261203.md`: Blind 20 20편 전수 성적표·쌍체 통계 검정·토큰/비용 분해
  - `02_동작원리_및_개선메커니즘_long90_v2.md`: 2단 파이프라인(`Whisper 28s+FB2 → long90_v2`) 구조·오류 분해 설명서
  - `03_실전OOD_결함진단_및_v3과제.md`: 원거리 저음량(`-40 dBFS`) 비공개 OOD 강의 2편 스트레스 테스트에서 추가로 노출된 치명 결함 4건과 P0/P1 검증 결과(익명 수치·아키텍처 전용)
- **수치 결과 (`results/`)**
  - `blind20_long90_v2_report.json` / `blind20_long90_v2_per_file.csv` / `blind20_long90_v2_chunks.csv`
  - `ood5_v2_report.json` / `ood5_v2_per_file.csv` / `ood5_v2_chunks.csv`
  - `long90_forensics_report.json` / `long90_chunk_loco.csv`
  - `blind20_and_all26_per_file.csv`
- **코드 (`code/`)**
  - `standalone/`: **외부 의존성 없이 Python 표준 라이브러리만으로 즉시 실행 가능한** `long90_v3` 안전 가드·공백 슬롯 모듈 및 단위/적대적 테스트
  - `reference_scripts/`: Blind 20 / `OOD_EDU_5` 재현용 경로 정제 아카이브 스크립트 *(로컬 AI-Hub 실험 하네스 `experiments/lib`가 필요하므로 저장소 단독 실행 대상이 아닌 참고용)*

## 독립 가드 테스트 즉시 실행 (외부 의존성 없음)

```bash
python docs/experiments/long90_v2/code/standalone/test_long90_guards_standalone.py
```
