# Gemini 90초 롱청크 하이브리드 STT (`long90_v2` · `v3` 보완 진단) 실험 기록

> [!IMPORTANT]
> 본 디렉터리는 **실험 검증 기록·수치 지표·단독 실행 CLI 및 단위테스트 전용**이며, 기존 웹 서비스 프로덕션 코드(`web-service/`, `speech2text-v2/`, `app/`)는 수정하지 않았습니다.
> AI-Hub 전사 원문, 오디오, API 캐시 JSON, 개인 녹음 정보, 인증정보·개인 절대경로는 일절 포함되어 있지 않습니다.

## 디렉터리 구성

- **문서**
  - `00_검증요약_Blind20_long90_v2_20261203.md`: Blind 20 봉인 테스트 핵심 결과 및 5대 리스크 요약
  - `01_EXPERIMENT_LOG_blind20_long90_v2_20261203.md`: Blind 20 20편 전수 성적표·쌍체 통계 검정·토큰/비용 분해
  - `02_동작원리_및_개선메커니즘_long90_v2.md`: 2단 파이프라인(`Whisper 28s+FB2 → long90_v2`) 구조·오류 분해 설명서
  - `03_실전OOD_결함진단_및_v3과제.md`: 원거리 저음량(`-40 dBFS`) 비공개 OOD 강의 2편 스트레스 테스트 결함 4건과 P0/P1 검증 결과(익명 수치·아키텍처 전용)
- **수치 결과 (`results/`)**
  - Blind 20 · `OOD_EDU_5` · 0원 포렌식 CSV/JSON 9종 (전사 원문 0자)
- **코드 (`code/`)**
  - **`standalone/` (바로 실행·버그 수정 가능 — 상세: `code/standalone/RUN_GUIDE.md`)**:
    - `run_long90.py`: 자기 녹음본(`.m4a`/`.wav`) 또는 기존 Whisper JSON으로 `long90_v3`를 바로 돌려보는 CLI (`--dry-run` 지원)
    - `long90_engine.py`: 90초 청킹·Vertex 호출·45초 반분할·`SAFETY` 재시도·원자 캐시·비용/지연 집계
    - `long90_guards_standalone.py`: `dedup` 비대칭 가드·`SAFETY` 분류·출력 반복 차단·`>=4s` 공백 슬롯 삽입
    - `test_long90_guards_standalone.py` / `test_long90_engine.py`: 0원 단위·모의 통합 테스트
  - `reference_scripts/`: Blind 20 / `OOD_EDU_5` 재현용 경로 정제 아카이브 스크립트 *(로컬 AI-Hub 실험 하네스 `experiments/lib` 참고용)*

## 0원 테스트 즉시 실행

```bash
python docs/experiments/long90_v2/code/standalone/test_long90_guards_standalone.py
python docs/experiments/long90_v2/code/standalone/test_long90_engine.py
```

자기 녹음본 실행 방법은 `code/standalone/RUN_GUIDE.md`를 참고하세요.
