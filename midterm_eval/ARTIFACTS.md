# GPU 평가 산출물 (2026-10-11)

현재 PC는 측정·발표 자료 생성과 직접 녹음 앱 시연까지 완료했다. 다음 작업은 PowerPoint에서 자료를 실제로 재생하고 발표 메모를 보며 연습하는 것이다.

공유 대상: `deliverables/results_share.xlsx`, `deliverables/midterm.pptx`, `speaker_notes.md`, `number_check.md`, `charts/*.png`. `results.xlsx`, `data/`, 원시 JSONL, 임시 작업 폴더는 외부 공유하지 않는다.

직접 녹음 시연: `deliverables/demo/DEMO.md`, 전후 TXT, `demo_summary.json`, `screenshots/app_demo_candidates.png`, `screenshots/app_demo_reviewed.png`. AI Hub 평가와 분리한 사용자 녹음 자료다. 최신 TXT는 앱 확정 JSON에서 추출했으며 바탕화면의 기존 Test01.txt는 덮어쓰지 않았다. 앱 시연 화면은 PPT에 반영했다.

## 결과 해석

- 넓게: CER 11.48% → 11.61%, 발화만: 11.42% → 11.36%. 일관된 전체 정확도 개선은 확인되지 않았다.
- 전문용어 적중률: 넓게 73.3% → 80.0%, 발화만 73.3% → 76.7%. 교정용 용어 목록은 주지 않았고 라벨 용어는 채점에만 사용했다.
- 전체 처리 RTF 약 0.127/0.122. 앱 UI 전체 대기시간 측정이 아닌 평가 스크립트의 순수 처리시간이다.
- 비용은 PC 전체 250W 가정과 실측 RTF로 계산한 전기요금 약 8.17원/오디오 1시간. 파워서플라이 정격 600W를 실제 소비전력으로 사용하지 않았다.
- 전력·환율·전기요금은 가정값이며 Excel에서 수정 가능하다. 클라우드 정확도·속도는 호출해 측정하지 않았다.

## 재생성

현재 발표의 재생성 경로는 아래 Artifact Tool 스크립트다. 기존 `build_results.py`/`make_deck.js`는 초기 노트북용 초안 경로이며 최신 PPT 내용·공유 정책이 반영된 경로는 아래를 사용한다.

Codex가 제공한 Node/Python 런타임을 사용한다. 이 PC의 런타임 루트는 `%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies`이다. 다른 PC에서는 Codex의 `load_workspace_dependencies`로 실제 경로를 확인한다. 기본 경로가 다르면 `RUNTIME_NODE_MODULES`, `RUNTIME_PYTHON`, `PRESENTATION_SKILL_DIR` 환경 변수로 지정한다.

저장소 루트에서 순서대로 실행한다 (각 명령 별도 실행):

```powershell
$artifactPython = "$env:USERPROFILE\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
$artifactNode = "$env:USERPROFILE\.cache\codex-runtimes\codex-primary-runtime\dependencies\node\bin\node.exe"
& $artifactPython -X utf8 midterm_eval/scripts/artifact_plan.py
& $artifactNode midterm_eval/scripts/build_results_artifact.mjs
& $artifactPython -X utf8 midterm_eval/scripts/export_numbers.py --xlsx midterm_eval/deliverables/results_share.xlsx
& ./.venv-eval/Scripts/python.exe -X utf8 midterm_eval/scripts/make_charts.py --xlsx midterm_eval/deliverables/results_share.xlsx
& $artifactNode midterm_eval/scripts/make_deck_artifact.mjs
& $artifactPython -X utf8 midterm_eval/scripts/number_check.py
& $artifactPython -X utf8 midterm_eval/scripts/verify_artifacts.py
```

`results/runs/artifacts/`에 템플릿 사본·계산 계획·미리보기·PPT 검증 기록이 생긴다. 이 폴더는 원문이 포함될 수 있으므로 로컬 전용이다. 측정 데이터는 다시 실행하지 않는다. 차트의 내장 Excel은 완전한 숫자 스냅샷이며, 원래 출처 셀과 값은 발표 메모와 검증 코드가 연결한다.

재생성 후 모든 슬라이드와 공유용 시트 미리보기를 확인한다. 자동 검증은 PowerPoint 앱에서 실제 재생해 보는 것을 대신하지 않는다.

`make_deck_artifact.mjs`는 시연 화면 `screenshots/app_demo_reviewed.png`를 사용한다. 검증 기록은 재실행마다 `validation-<revision>.json`으로 보관한다. `export_demo.py`는 `--before`, `--after`, `--prompt`, `--ui-seconds`로 지정한 사용자 Test01 저장 JSON만 읽어 시연 TXT·집계·로컬 원본 사본을 만든다. 앱에서 다시 실행하면 새 결과가 생기므로 발표에 사용할 확정 결과를 선택해 지정한다. 기존 AI Hub 측정은 재실행하지 않는다.
