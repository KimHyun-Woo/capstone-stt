# 중간발표 평가 (midterm_eval)

작업 지시서(midterm-eval-plan.md)에 따른 통합 확인·측정·발표 자료. 현재 상태와 남은 일은 맨 아래.

## 폴더

| 경로 | 내용 |
|---|---|
| `01_repo_status.md` | 1단계 저장소 현황, 인터페이스 불일치 목록 |
| `CHANGES.md` | 병합·추가 파일 기록 (팀원 코드는 수정하지 않음) |
| `adapters/contract.py` | STT 출력 → 계약 형식, 앱 correct 요청 → 교정 형식, 병합 대역 (+ `test_contract.py`) |
| `scripts/pipeline.py` | 2단계 스모크 테스트 (WAV 1개, 파트별 프로세스 실행) |
| `scripts/prepare_dataset.py` | 4단계: AI Hub → 16 kHz 클립 + `data/samples.csv` |
| `scripts/normalize.py` | 정답·출력 공통 정규화 (`results/normalization_rules.md`) |
| `scripts/run_eval.py` | 5단계 측정 → `results/raw.jsonl`, `results/env.json` |
| `scripts/build_results.py` | 7단계 `deliverables/results.xlsx` (수식, 비용 가정 셀) |
| `scripts/make_charts.py` | `charts/*.png` |
| `scripts/export_numbers.py` | results.xlsx → `results/deck_numbers.json` |
| `scripts/make_deck.js` | `deliverables/midterm.pptx`, `deliverables/speaker_notes.md` |
| `scripts/number_check.py` | `deliverables/number_check.md` (숫자 대조표) |
| `LOCAL_RUN.md` | **내 PC에서 실제 실행하는 방법** (Windows) |
| `HANDOFF.md` | **측정 인계** — 다른 PC(팀원 RTX 4060)에서 데이터 받기 → 설치 → 측정 → 결과 넘기기 |
| `midterm-eval-plan.md` | 작업 지시서 (데이터셋 개정판) |
| `scripts/setup_pc.ps1` | 원클릭 설치 (저장소 맨 위 `setup.bat`이 실행) |
| `requirements.txt` | 평가 전체를 venv 하나로 돌릴 때 |
| `data/` | 클립·매니페스트 — **커밋 금지 (AI Hub 데이터 이용정책, .gitignore 등록)** |

**데이터 이용정책**: AI Hub 71314 데이터는 승인받은 사람의 PC에서만 처리한다. 커밋·공유 드라이브·Claude 세션 업로드·해외 API 전송 금지.
스크립트는 화면에 전사 원문을 출력하지 않는다. 원문이 들어가는 파일(`data/`, `results/raw*.jsonl`, `results/deck_numbers.json`, `deliverables/results.xlsx`)은 gitignore.
발표 자료·시트 출처 표기: "본 결과는 한국지능정보사회진흥원(NIA) AI 허브의 「방송콘텐츠 대화체 음성인식 데이터」를 활용함"

## 측정 데이터가 생긴 뒤 다시 돌리는 순서

```bash
# 0) 환경 (STT 3.13 venv에 평가 패키지 추가)
pip install -r speech2text/requirements.txt openai==3.24.0 jiwer psutil openpyxl python-pptx matplotlib koreanize-matplotlib
ollama pull hf.co/ggml-org/gemma-4-E4B-it-GGUF:Q4_0 && ollama cp hf.co/ggml-org/gemma-4-E4B-it-GGUF:Q4_0 gemma4-e4b-q4

# 1) 스모크 테스트 (30초 내외 한국어 WAV)
python midterm_eval/scripts/pipeline.py sample.wav --out midterm_eval/results/smoke/sample

# 2) 데이터 준비 — 구조 먼저 확인
python midterm_eval/scripts/prepare_dataset.py --inspect --root <AI Hub 71314 Validation 폴더>
python midterm_eval/scripts/prepare_dataset.py --root <폴더> --window-seconds 60 --target-minutes 40 --term-ratio 0.3   # 넓게/발화만 두 조건

# 3) 측정: 파일럿 10개 → 확인 후 전체 (중단돼도 같은 명령으로 이어서)
cd midterm_eval/scripts
python run_eval.py --condition wide --limit 10 --out ../results/raw_pilot_wide.jsonl
python run_eval.py --condition wide          # 넓게 (주 결과)
python run_eval.py --condition utterance     # 발화만 (비교)

# 4) 결과 시트 → 재계산 → 차트 → 발표 자료 → 대조표
python build_results.py            # 원문 포함 (로컬 전용, gitignore)
python build_results.py --share    # 원문 없는 공유용 results_share.xlsx (커밋 가능)
python <xlsx 스킬>/scripts/recalc.py ../deliverables/results.xlsx      # 또는 엑셀에서 열고 저장 (share도 동일)
python make_charts.py && python export_numbers.py
NODE_PATH=<pptxgenjs node_modules> node make_deck.js
python number_check.py
```

- 비용 가정(환율·전기요금·소비전력·월 사용량·업체 단가)은 `results.xlsx`의 `비용 분석` 시트 파란 글씨 셀만 고치면 된다. CLOVA Speech 단가는 노란 칸에 입력
- 슬라이드 7은 결과에 따라 결론형/분석형이 자동 선택된다 (교정 후 CER 감소 + 개선 > 악화 → 결론형)

## 현재 상태 (2026-10-10)

- 실제 Whisper·Gemma 실행은 아직 못 함: 작업 컨테이너의 네트워크 정책이 Hugging Face·올라마 모델 다운로드와 AI Hub를 차단
- 그래서 정확도·속도·리소스·로컬/하이브리드 비용은 전부 **TBD**. 클라우드 단가 비교만 계산됨
- 측정 스크립트는 가짜 STT/LLM으로 흐름(기록·이어하기·집계)만 검증함 — 실제 모델로는 미검증
