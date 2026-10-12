# GPU 평가·템플릿 발표 산출물 (2026-10-12)

최신 발표 파일은 **`deliverables/midterm_CER_revised.pptx`**다. 열린 이전 PPT는 보존했다. 3장은 CER과 조사·어미·공백 및 일부 간투어 정규화 규칙, 4장은 계산식·샘플/용어 분모, 7장은 오류 분해와 공백 관련 비중 및 의미 보존과의 구분이다. 조사·추임새 비중은 미확정이며 CER 악화를 곧바로 중요한 내용 손실로 해석하지 않는다. 통계 근거는 `results_share.xlsx`의 `CER 분석` 시트(공백 분석 58–69행)와 원문 없는 `deliverables/cer_statistics.json`이다.

현재 PC는 측정·발표 자료 생성과 직접 녹음 앱 시연까지 완료했다. 다음 작업은 PowerPoint에서 자료를 실제로 재생하고 발표 메모를 보며 연습하는 것이다.

2026-10-12 사용자 요청으로 원본 9장 템플릿의 순서·배치·표·지표 칸·일정선을 복원했다. `templates/midterm_reference.pptx`가 원본이며 수정하지 않는다. 먼저 `prepare_template_talk.py`로 10분 목표 대본·시간 배분(`deliverables/presentation_plan.json`, `speaker_notes.md`)을 준비한 뒤 `make_deck_template.mjs`가 원본을 직접 불러와 현재 값과 상태를 채운다. 질문 시간은 별도이며 실제 낭독 시간은 아직 측정하지 않았다.

공유 대상: `deliverables/results_share.xlsx`, `deliverables/midterm_CER_revised.pptx`, `speaker_notes.md`, `number_check.md`, `charts/*.png`. `results.xlsx`, `data/`, 원시 JSONL, 임시 작업 폴더는 외부 공유하지 않는다.

직접 녹음 시연: `deliverables/demo/DEMO.md`, 전후 TXT, `demo_summary.json`, `screenshots/app_demo_candidates.png`, `screenshots/app_demo_reviewed.png`. AI Hub 평가와 분리한 사용자 녹음 자료다. 최신 TXT는 앱 확정 JSON에서 추출했으며 바탕화면의 기존 Test01.txt는 덮어쓰지 않았다. 앱 시연 화면은 PPT에 반영했다.

## 결과 해석

- 넓게: CER 11.48% → 11.61%, 발화만: 11.42% → 11.36%. 일관된 전체 정확도 개선은 확인되지 않았다.
- 전문용어 적중률: 넓게 73.3% → 80.0%, 발화만 73.3% → 76.7%. 교정용 용어 목록은 주지 않았고 라벨 용어는 채점에만 사용했다.
- 전체 처리 RTF 약 0.127/0.122. 앱 UI 전체 대기시간 측정이 아닌 평가 스크립트의 순수 처리시간이다.
- 비용은 PC 전체 250W 가정과 실측 RTF로 계산한 전기요금 약 8.17원/오디오 1시간. 파워서플라이 정격 600W를 실제 소비전력으로 사용하지 않았다.
- 전력·환율·전기요금은 가정값이며 Excel에서 수정 가능하다. 클라우드 정확도·속도는 호출해 측정하지 않았다.

## 재생성

현재 발표의 재생성 경로는 아래 Artifact Tool 스크립트다. `make_deck_artifact.mjs`는 이전 재구성 디자인이며 이번 템플릿 요청에는 사용하지 않는다. `build_results.py`/`make_deck.js`도 초기 초안 경로다.

Codex가 제공한 Node/Python 런타임을 사용한다. 이 PC의 런타임 루트는 `%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies`이다. 다른 PC에서는 Codex의 `load_workspace_dependencies`로 실제 경로를 확인한다. 기본 경로가 다르면 `RUNTIME_NODE_MODULES`, `RUNTIME_PYTHON`, `PRESENTATION_SKILL_DIR` 환경 변수로 지정한다.

저장소 루트에서 순서대로 실행한다 (각 명령 별도 실행):

```powershell
$artifactPython = "$env:USERPROFILE\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
$artifactNode = "$env:USERPROFILE\.cache\codex-runtimes\codex-primary-runtime\dependencies\node\bin\node.exe"
& $artifactPython -X utf8 midterm_eval/scripts/artifact_plan.py
& $artifactNode midterm_eval/scripts/build_results_artifact.mjs
& $artifactPython -X utf8 midterm_eval/scripts/export_numbers.py --xlsx midterm_eval/deliverables/results_share.xlsx
& ./.venv-eval/Scripts/python.exe -X utf8 midterm_eval/scripts/make_charts.py --xlsx midterm_eval/deliverables/results_share.xlsx
& ./.venv-eval/Scripts/python.exe -X utf8 midterm_eval/scripts/prepare_cer_analysis.py
& $artifactNode midterm_eval/scripts/add_cer_sheet.mjs
& $artifactPython -X utf8 midterm_eval/scripts/prepare_template_talk.py
& $artifactNode midterm_eval/scripts/make_deck_template.mjs
& $artifactPython -X utf8 midterm_eval/scripts/number_check.py
& $artifactPython -X utf8 midterm_eval/scripts/verify_artifacts.py
```

`results/runs/artifacts/`에 시트 계산 계획·미리보기가 생기고, `results/runs/template_revision/`에 이전 PPT·메모 사본, 템플릿/최종 렌더, 위치 대조, 검증 기록이 생긴다. 두 폴더는 로컬 전용이다. 측정 데이터는 다시 실행하지 않는다. 이번 PPT는 템플릿 예시대로 PNG 차트 3개를 삽입하며 진행표와 본문은 수정 가능한 객체다. 이전 PPT의 네이티브 차트 3개·내장 Excel과 구분한다.

재생성 후 모든 슬라이드와 공유용 시트 미리보기를 확인한다. 자동 검증은 PowerPoint 앱에서 실제 재생해 보는 것을 대신하지 않는다.

`make_deck_template.mjs`는 시연 화면 `screenshots/app_demo_reviewed.png`를 원본 오른쪽 캡처 자리에 사용한다. 검증 기록은 재실행마다 `validation-<revision>.json`으로 보관한다. 템플릿에 인코딩된 글꼴 상속은 읽기 도구가 해석하지 못하므로 내용이 동일한 import/export 사본을 로컬에 만들어 Malgun Gothic 확인에 사용한다. 원본 템플릿 자체는 그대로 유지한다.

`prepare_cer_analysis.py`는 원래 측정 결과를 로컬에서 재정렬해 대체·삭제·삽입 및 사례 수치를 계산한다. 출력은 집계값만 포함한다. `add_cer_sheet.mjs`는 공유용 Excel에 해당 분석만 추가하며 개인용 원문 Excel은 수정하지 않는다. 발표의 오류 분해 표는 네이티브 표이며 전·후·증감 합계를 검증한다. 9장과 600초 목표 시간 배분을 유지한다.

공백 관련 오류는 같은 최소 편집거리 정렬에서 공백 삭제·삽입과 공백이 포함된 대체를 합산한다. 전체 wide 오류 중 637/2,189=29.1%, 648/2,214=29.3%다. 공백 제외 CER와의 차이를 뺀 수치가 아니다. `omission_analysis.md`는 검증되지 않은 내용어 자동 분류 해석을 철회하고 확인 가능한 수치와 평가 한계를 기록한다. 원문을 사용자가 직접 보는 `results/runs/cer_analysis/actual_error_report.html`은 PC 내부용이며 공유하지 않는다.

`export_demo.py`는 `--before`, `--after`, `--prompt`, `--ui-seconds`로 지정한 사용자 Test01 저장 JSON만 읽어 시연 TXT·집계·로컬 원본 사본을 만든다. 앱에서 다시 실행하면 새 결과가 생기므로 발표에 사용할 확정 결과를 선택해 지정한다. 기존 AI Hub 측정은 재실행하지 않는다.
