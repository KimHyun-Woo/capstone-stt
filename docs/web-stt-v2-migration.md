# 웹 STT v2 호환 연결

> [!NOTE]
> 초기 v2 어댑터 도입 시점(2026-11-25)의 기술 기록입니다. 현재 `main`에서는 ① `speech2text-v2` 기본 정책이 **`28초 continuous_speech` + 2-pass 저밀도 폴백**으로 고도화되었고, ② `web-service\setup.bat -Mode v2`(대화형 `2 v2 GPU [권장]`)로 v2 프로필을 자동 구성할 수 있으며, ③ Vertex Gemini Long90 90초 음성 검수까지 통합 완료되었습니다. 최신 안내는 [웹 서비스 README](../web-service/README.md)와 [크로스도메인 검증 요약](evaluation-summary-76files.md)을 참고합니다.

범위는 일반 웹의 로컬 전사 엔진을 `speech2text-v2`로 선택할 수 있게 하는 것이다. 기존 Mock/v1, 선택적 Ollama/Vertex 위험 위치 판별, 업로드 형식과 TXT 흐름을 유지한다. 통합 웹 브랜치에서는 v2 출력에 선택 구간 CLOVA 재전사·병합을 연결하며 웹 README의 설정 절차를 따른다. 전사 엔진의 요청·응답·출력 계약도 변경하지 않는다.

## 실행 흐름

웹 접수·설정 고정 → FFmpeg PCM16/16kHz/mono WAV → 웹 워커 소유의 상주 `python -m transcription_pipeline` → `ok:true` → 결과 JSON 검증·원본 체크포인트 → 웹 텍스트 투영 → 로컬 기준선 체크포인트 → 선택적 LLM → 결과 JSON/TXT·DB 저장.

웹 워커 하나가 추론 세션 하나를 지연 생성하고 작업 사이에 재사용한다. HTTP 프로세스에서는 모델을 로드하지 않는다. LF로 끝난 두 절대 경로 요청만 보내고 stdout 응답과 stderr를 동시에 소비한다. 정상 종료 시 EOF를 보내며 Windows Job Object로 하위 프로세스도 정리한다. 파일 오류 뒤에는 세션을 유지하고 치명적 오류·시간 초과·통신 계약 실패 뒤에는 폐기한다. 이후 별도 작업에서 필요하면 새 세션을 만든다.

v2의 기본 청크 정책은 `skip_non_speech`다. VAD 음성 구간에 앞뒤 200 ms를 붙여 최대 15초로 묶으며 나머지 비음성 범위는 전사 입력에서 제외한다. 원본 시간은 복원한다. 정책을 바꾼 뒤에는 상주 워커를 재시작하고 프로필의 코드 revision을 갱신한다. 기존 완료 결과는 유지되며 정책 비교는 새 전사 작업으로 한다. 웹 설정/API/워커 요청에 새 정책 필드를 추가하지 않는다.

응답이 유실된 작업은 성공으로 간주하지 않는다. 고유한 `jobs/{id}/v2-output-{uuid}.json`을 보존하고 자동 재시도·삭제·덮어쓰기를 하지 않는다. 이 파일은 공간 집계에 포함한다. 확인된 원본만 불변 `v2_output` 체크포인트로 복사하고 그 뒤 임시 원본을 정리한다. 실패 작업의 수동 재개는 새로운 요청이며 확인된 체크포인트만 재사용한다.

## 설정

1. [v2 설치 안내](../speech2text-v2/README.md)에 따라 별도 Python 추론 환경과 검증된 모델 자산을 준비한다. 웹 환경에 torch를 설치하지 않는다.
2. `web-service/local-engine-v2.example.json`을 Git 제외 경로에 복사한다. Python·cwd·`STTP_ASSET_ROOT`·`STTP_FFMPEG_DIR`를 실제 절대 경로로 바꾼다. 현재 언어는 `ko`만 지원한다.
3. 예제의 0으로 채운 `code_revision`을 설치한 엔진 소스의 Git SHA로, `assets_revision`을 사용한 `speech2text-v2/assets-manifest.json`의 SHA-256으로 교체한다. `package_version`, `model_version`도 설치본과 맞춘다. 자산은 엔진의 `scripts/verify_assets.py`로 검증한다. 이 값들은 운영자가 검증해 고정하는 식별 정보이며 웹이 설치 파일 전체를 실행마다 재해시하는 기능은 아니다. 엔진 코드·가중치를 바꿀 때 프로필도 갱신한다.
4. Windows 실행 도구는 `setup.bat -Mode local -EngineProfile "D:\config\local-engine-v2.json" -NoPrompt`를 사용한다. v2 프로필은 기존 팀 bridge·Silero를 요구하지 않는다. 재설정도 v2 프로필을 유지하며, 대기 중 작업과 프로필이 다르면 변경을 거부한다.
5. 직접 실행할 때는 API와 워커 **모두** `STT_LOCAL_ENGINE_CONFIG`에 같은 프로필을 지정한다. 웹 `/settings`에서 `local_stt_provider=v2`를 선택한다. 실행 도구는 등록된 프로필의 제공사를 자동 선택한다.

프로필은 현재 하나의 로컬 제공사만 활성화한다. v1과 v2를 한 큐에서 설정 없이 자동 대체하지 않는다. 예전 완료 결과의 조회에는 이전 엔진이 필요하지 않으며, 대기·재개 작업에는 접수 당시의 제공사와 실행 지문이 필요하다. v1 프로필의 기존 직렬화·지문은 유지한다.

## 결과·API·저장

- 통합 웹의 신규 v2 결과는 `web-result-0.7`, `producer=v2-local-pipeline-v1`을 사용한다. PR #7에서 저장한 v2 `web-result-0.5`도 읽는다. 기존 `web-result-0.1`~`0.4`는 계속 읽는다. DB의 JSON payload와 기존 체크포인트 테이블을 사용하므로 SQL 테이블 변경은 없다.
- 엔진 원본 JSON의 정확한 바이트를 `v2_output` 체크포인트로 보관한다. 웹 결과의 `transcription_v2`에는 검증한 `vad_regions`, `segments[].tokens`, `segments[].words` 전체를 보존한다.
- 기존 `/v1/jobs/{id}/segments`는 가벼운 웹 구간 투영을 반환한다. `/v1/jobs/{id}/transcription-v2`는 단어·토큰·VAD 구조를 반환하며 로컬 경로는 노출하지 않는다. v1/Mock 결과에는 `V2_DATA_UNAVAILABLE`(409)이다. 기존 전사문/TXT API는 유지한다.
- 구간 ID는 정수를 문자열로 바꾸되 결번을 유지한다. 텍스트는 `words[].text`를 공백 하나로 결합한다. 웹 ms 시각은 바깥쪽으로 반올림해 sub-ms 구간도 양의 길이를 유지하고, 정밀한 원본 초 값은 별도로 보존한다.
- 구간 NLL은 단어 참조 토큰의 합집합 평균이다. 미참조 토큰을 포함하거나 같은 토큰을 중복 집계하지 않는다. 단어 NLL과 참조 인덱스, 전체 시간 순서·비중첩·범위도 검증한다.
- v2가 제공하지 않는 v1 `review`는 `null`로 둔다. 이는 검토 불필요 판정이 아니라 해당 정책 미적용이다. 임의 임계값을 추가하지 않는다. 기존 LLM 의심 위치 판별은 동일 텍스트에 적용하고 단어·토큰·VAD를 LLM으로 자동 전송하지 않는다.
- 새 출력의 VAD 누락은 계약 오류다. 과거 결과의 VAD 없음과 신규 `vad_regions=[]`를 구별한다. VAD가 남고 전사가 비어 있는 성공도 허용한다.
- v2 baseline/final 체크포인트에는 전체 v2 구조가 포함된다. 원본 체크포인트 뒤 웹 변환에 실패하면 정규화 음성과 원본 결과를 검증해 모델 재실행 없이 재개할 수 있다. LLM/최종 저장 재개는 기존 성공 단위를 재사용한다.

## 검증과 한계

`tests/test_local_v2.py`는 실제 별도 Python 프로세스와 NDJSON 대역을 사용한다. 모델·개인 음성·외부 API를 사용하지 않고 프레이밍, stderr 폭주, 연속 요청, 파일/치명적 오류, 시간 초과·자식 정리, 응답 유실·출력 보존, 출력 계약, 실제 FFmpeg 웹 업로드·DB 저장·재조회·재개·선택적 LLM 성공/실패를 검증한다. `tests/test_windows_launcher.py`와 기존 v1·LLM·재개 시험도 함께 실행한다.

```powershell
cd web-service
New-Item -ItemType Directory -Force var | Out-Null
.venv\Scripts\python -m pytest -m "not browser and not windows_bootstrap" -q --basetemp=var/test-v2
```

추론 품질·실제 음성의 속도·장시간 VRAM·Ollama와 상주 Whisper의 GPU 공존은 별도 실측 대상이다. v2의 내부 복구 후 제외된 구간 진단은 현재 stderr에만 있으며 웹은 원시 stderr를 게시하지 않는다. 따라서 이 PR에서 구조화된 제외 구간 경고나 발화 완전성 판정을 제공하지 않는다. VAD와 전사 시간의 차이를 누락 확정으로 취급하지 않는다.

2026-11-25 웹 회귀 결과: 위 명령으로 454 passed, 1 skipped(기존 팀 bridge opt-in), 38 deselected(브라우저·Windows 설치 부트스트랩). Ruff 검사·변경 Python 파일 형식 검사·`git diff --check`와 wheel/sdist 빌드도 확인한다. 브라우저 실행과 설치 다운로드 시험은 이 결과에 포함하지 않는다. Windows venv 실행기의 자식 프로세스까지 종료하도록 테스트 워커의 ProcessGroup 소유권과 비동기 종료 대기도 보완했다.

2026-11-25 실제 엔진 스모크: Windows SAPI로 생성한 영어 합성 음성을 웹 TestClient API로 두 번 업로드하고, 이 체크아웃의 v2 코드와 검증된 모델 자산 14개를 사용했다. RTX 5070 Ti, torch 2.11.0+cu128, Transformers 5.17.0에서 두 작업 모두 성공했고 각각 전사 1구간·VAD 3구간, TXT와 원본 구조 조회 및 API 재시작 뒤 조회를 확인했다. 같은 워커 PID를 재사용했고 작업 처리 1회 측정은 첫 24.294초·후속 0.642초였다. 한국어 고정 엔진에 넣은 합성 데이터의 연결 시험이며 전사 정확도나 일반 성능 벤치마크는 아니다. 개인 음성·AI Hub 데이터·외부 API는 사용하지 않았다. 합성 음성·원시 결과·실행 프로필은 Git 제외 `web-service/var/v2-live-smoke/`에만 보관한다.
