# 통합 변경 기록 (integration/midterm)

팀원 코드(`app/`, `speech2text/`, `correction/`, `docs/`)는 **수정하지 않았다.** 아래는 병합 내역과 새로 추가한 파일이다.

## 병합

| 순서 | 병합 | 방식 | 충돌 |
|---|---|---|---|
| 1 | `origin/stt-confidence` (033dd3d) → `integration/midterm` (main a12a309 기준) | `--no-ff` | 없음 (speech2text/ 신규 파일만) |
| 2 | `origin/feat/desktop-app-integration` (66872b6) → `integration/midterm` | `--no-ff` | 텍스트 충돌 없음. **계약 충돌 있음** (아래) |

## 해결하지 않고 보고한 충돌

| 파일 | 내용 | 이유 |
|---|---|---|
| `docs/integration/integration-examples/03·04·09·10`, `team-integration-handoff.md` | app 브랜치가 correct 요청을 `targets`/`terms`, 오류에 `retryable` 추가로 변경 → `correction/tests` 18개 중 9개 실패 | 계약(로직) 충돌. 어느 쪽을 기준으로 할지 팀 결정 필요 |

## 추가한 파일 (전부 `midterm_eval/` 아래)

| 파일 | 이유 | 요약 |
|---|---|---|
| `adapters/contract.py` | STT 출력이 계약 형식이 아니고 merge가 없음, 앱 correct 요청 형식이 교정 실행체와 다름 | STT JSON → transcribe 응답, 앱 correct 요청 → correction/main.py 요청, 계약 규칙 병합 대역 |
| `adapters/test_contract.py` | 어댑터 검증 | 모델 없이 형식·변환·병합 규칙 확인 (가짜 STT 출력 사용) |
| `scripts/pipeline.py` | 2단계 스모크 테스트 | WAV 1개를 STT → 변환 → 교정 → 병합까지 프로세스 단위로 실행, 단계별 출력 저장 |
| `.gitignore` 추가 항목 | AI Hub 데이터 재배포 금지 | `midterm_eval/data/` 제외 |
