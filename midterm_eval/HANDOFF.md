# 측정 인계 — RTX 4060 PC에서 이어서 하기

> **CER 해석 수정본 (2026-10-12)**: 최신 발표는 `deliverables/midterm_CER_revised.pptx`. 3장에 조사·어미·공백 및 간투어 정규화 규칙, 7장에 공백 관련 오류 비중 29.1%→29.3%와 글자 일치·의미 보존의 구분을 반영했다. 조사·추임새 비중은 미확정이며 내용어 누락이 대부분이라는 자동 분류 해석은 철회했다. 공유용 Excel `CER 분석` 58–69행이 공백 통계 근거다. 기존 열린 PPT는 보존했다. 9장과 10분 목표 대본을 유지한다.

> **CER 통계 보충본 (2026-10-12)**: 최신 PPT는 `deliverables/midterm_CER.pptx`. 3장 CER 정의, 4장 실제 계산과 분모, 7장 오류 분해·누락 증가 사례를 추가했다. 공유용 Excel의 `CER 분석` 시트가 추가 통계 출처다. 기존 열린 PPT는 보존했으며 대본의 목표 합계 10분은 유지했다.

> **발표 자료 최신 상태 (2026-10-12)**: 사용자 요청에 따라 원본 9장 템플릿의 구성·배치를 복원하고 10분 목표 대본과 PPT 발표자 메모를 준비했다. 현재 파일은 `deliverables/midterm.pptx`, `deliverables/speaker_notes.md`. 원본은 `templates/midterm_reference.pptx`, 재생성은 `ARTIFACTS.md`의 템플릿 경로를 따른다. 실제 낭독 시간과 PowerPoint 재생은 연습으로 확인해야 한다.

> **현재 PC 최신 상태 (2026-10-11)**: RTX 4060 Ti에서 설치·클립 준비·wide/utterance 각 46개 측정 및 결과 시트·차트·PPT·발표자 메모·숫자 대조 완료. 직접 녹음한 Test01.wav로 **앱 전사·교정·사용자 검토·JSON 저장 확인**, 최신 TXT와 시연 화면의 PPT 반영까지 완료. 다음은 **PowerPoint 실제 재생 확인과 발표 연습**. 아래 설치·측정 절차는 다른 PC 준비용이며 현재 PC에서는 반복할 필요 없음. 최신 집계는 [PROGRESS.md](PROGRESS.md), 산출물 재생성은 [ARTIFACTS.md](ARTIFACTS.md), 시연은 [DEMO.md](deliverables/demo/DEMO.md) 참고.

- 작성: 2026-10-10 밤 · 중간발표 **2026-10-16**
- 대상: 측정을 맡은 팀원 (RTX 4060 PC). 저장소 `KimHyun-Woo/capstone-stt`, 브랜치 **`integration/midterm`**
- 함께 볼 문서: [`PROGRESS.md`](PROGRESS.md) (전체 진행·결정 기록), [`midterm-eval-plan.md`](midterm-eval-plan.md) (작업 지시서), [`LOCAL_RUN.md`](LOCAL_RUN.md) (명령 상세)

> **Claude Code로 이어서 할 때**: 저장소 폴더에서 Claude Code를 열고
> **"midterm_eval/HANDOFF.md 읽고 내 PC 상황 확인한 다음 1단계부터 진행해줘"** 라고 요청한다.
> AI Hub 데이터는 이 PC 안에서만 다루고, 전사 원문은 화면·대화에 출력하지 않는다 (아래 정책).

---

## 지금 어디까지 왔나 (한 줄씩)

아래 표는 최초 인계 시점의 상태이며 현재 PC의 완료 상태는 위 안내와 PROGRESS.md를 우선한다.

| 항목 | 상태 |
|---|---|
| 브랜치 병합·연동 형식 수리 | 완료 |
| 앱 실제 모드 (STT·교정) | 완료. 앱 빌드·테스트 통과 (10/10) |
| 앱: 예상 처리 시간·진행률·남은 시간 표시 | 완료 (10/10) |
| 앱: 교정 지시문(LLM 프롬프트) 편집 | 완료 (10/10). 기본 지시문은 `correction/prompts/default.txt` |
| 원클릭 설치 `setup.bat` | 완료. GPU 없는 노트북에서 끝까지 통과 (스모크 73초) |
| 데이터셋 설계·평가 클립 46개 × 2조건 | 완료 (클립 만드는 규칙 고정, seed 20261016) |
| 비용 조사 (클라우드 단가) | 완료 |
| **측정** | **여기서부터 — 이 PC에서** (노트북 파일럿 2개는 "GPU 없는 PC" 비교용으로 보관) |
| 결과 시트·차트·PPT·숫자 대조 | 틀 완료, 측정값 들어가면 자동 (TBD → 실측) |

알려진 문제: 파일럿 c0001에서 교정이 CER을 오히려 올림(0.113 → 0.194) — 원인 미확인. 저신뢰 판정이 파일 안 상대 순위라 교정 대상이 늘 약 절반. 자세히는 PROGRESS.md 10절.

---

## 0단계 — AI Hub 데이터 직접 받기 (팀원 본인 계정)

데이터 이용정책상 **승인받은 사람 본인이 받아서 본인 PC에서만** 쓴다. 다른 사람에게서 USB·메신저·클라우드로 받지 않는다.

1. https://www.aihub.or.kr/aihubdata/data/view.do?dataSetSn=71314 → 로그인 → 이용 신청 (내국인만, 승인 후 다운로드)
2. **Validation**에서 아래 4개만 받는다 (약 14GB)

   | 파일 | 용량 | filekey |
   |---|---|---|
   | VS_지식교육.zip (원천) | 7.77 GB | 465459 |
   | VL_지식교육.zip (라벨) | 3.89 MB | 465467 |
   | VS_시사.zip (원천) | 6.26 GB | 465456 |
   | VL_시사.zip (라벨) | 3.04 MB | 465464 |

3. 7-Zip으로 한 폴더에 푼다. 예: `D:\aihub\71314\Validation` (`.zip.part0`처럼 쪼개져 있으면 [LOCAL_RUN.md 1절](LOCAL_RUN.md)대로 먼저 합침)
   - 7-Zip은 1단계 `setup.bat`이 설치해 준다. 다운로드와 1단계는 동시에 해도 된다

## 1단계 — 원클릭 설치

1. 저장소 받기 (둘 중 하나)
   - Git이 있으면: `git clone -b integration/midterm https://github.com/KimHyun-Woo/capstone-stt.git`
   - 없으면: GitHub에서 브랜치를 `integration/midterm`으로 바꾸고 **Code → Download ZIP** → 압축 풀기
   - 경로는 짧게 (예: `D:\capstone-stt`). 바탕화면·OneDrive 폴더는 피한다
2. **NVIDIA 드라이버를 최신으로** (NVIDIA 앱 또는 nvidia.com/drivers). 4060은 torch cu128을 쓰므로 570 이상 필요
3. 저장소 폴더의 **`setup.bat` 더블클릭** → 관리자 확인 창이 뜨면 "예". 30분~1시간 (다운로드 약 10GB)
   - 하는 일: Python 3.13·ffmpeg·7-Zip·JDK 21·Node.js·올라마 중 **없는 것만** 설치 → 가상환경 `.venv-eval` → GPU에 맞는 torch(4060 → cu128) → 교정 모델(4.6GB)·Whisper(1.6GB) 받기 → 교정 지시문 기본값을 앱 편집 칸에 넣기 → 합성 음성으로 STT→교정 스모크 테스트
   - 끝에 체크리스트가 나온다. `[실패]`가 있으면 안내대로 고치고 **다시 더블클릭** (끝난 단계는 건너뜀). 기록은 `setup.log`
   - 확인할 것: `[OK] ... torch 2.11.0+cu128 True`, `[OK] 음성인식 모델 준비 완료 (장치 cuda, ...)`

## 2단계 — 평가 클립 만들기 (몇 분)

PowerShell을 저장소 폴더에서 열고:

```powershell
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$py = (Resolve-Path .\.venv-eval\Scripts\python.exe).Path
& $py midterm_eval\scripts\prepare_dataset.py --root D:\aihub\71314\Validation
```

**기본값 그대로** 실행해야 노트북에서 만든 것과 같은 클립이 나온다 (seed 20261016, 60초 구간, 40분, 전문용어 30%).
화면 집계가 아래와 같은지 확인한다. 다르면 받은 파일 범위가 다른 것 → Claude에게 집계만 보여 준다.

| 확인 항목 | 노트북 값 |
|---|---|
| 라벨 파일 수 | 329 |
| 조건별 클립 수 | 46 |
| 분량 (넓게 / 발화만) | 40.17분 / 40.08분 |
| 전문용어 포함 클립 | 14 |

## 3단계 — 측정

측정 중에는 앱 등 무거운 프로그램을 끄고, 노트북 PC라면 전원을 연결한다.

```powershell
cd midterm_eval\scripts
& $py run_eval.py --condition wide --limit 3 --out ..\results\raw_gpu_test.jsonl   # 시간 확인용 3개
& $py run_eval.py --condition wide        # 전체 → results\raw_wide.jsonl (중단돼도 같은 명령으로 이어서)
& $py run_eval.py --condition utterance   # 전체 → results\raw_utterance.jsonl
```

- 3개 결과의 클립당 시간을 보고 전체 시간을 어림한다: (3개 평균) × 46 × 2조건. 4060은 실측 전이라 예상치 없음 (1060 추정이 1시간 녹음당 40분~1시간 10분)
- 측정은 **기본 지시문**(`correction/prompts/default.txt`, prompt-v3)으로 돈다. 앱에서 편집한 지시문은 측정에 쓰이지 않는다 (결과 비교가 흔들리지 않게)
- 환경 기록은 `results\env.json` (GPU·VRAM·모델·정밀도). 4060은 VRAM 8GB라 STT가 float32(약 3.2GB)로 올라간다
- STT(약 3.2GB)와 교정 모델(올라마 표시 5.2GB)을 합치면 8GB를 조금 넘어, 교정 일부가 CPU에서 돌 수 있다. 3개 시험에서 교정 시간이 STT보다 길면 `--stt-dtype float16`을 붙여 비교해 보고, 고른 설정을 PROGRESS.md 결정 기록에 적는다 (정확도 수치는 한 설정으로 통일)

## 4단계 — 결과 시트 → 차트 → PPT → 숫자 대조

[LOCAL_RUN.md 6절](LOCAL_RUN.md) 순서 그대로:

```powershell
& $py build_results.py; & $py build_results.py --share
# 엑셀에서 results.xlsx, results_share.xlsx 각각 열고 Ctrl+S 후 닫기 (수식 값 저장)
# 비용 시트의 '처리 중 평균 소비전력'은 이 PC 기준으로 (예: 4060 데스크톱이면 CPU+GPU 합)
& $py make_charts.py; & $py export_numbers.py; node make_deck.js; & $py number_check.py
```

## 5단계 — 결과 넘기기

- **올려도 되는 것** (원문 없음): `deliverables\results_share.xlsx`, `deliverables\midterm.pptx`, `deliverables\speaker_notes.md`, `deliverables\number_check.md`, `charts\*.png`, `results\env.json`
- **절대 올리지 않는 것** (전사 원문 포함, 이미 gitignore): `data\`, `results\raw*.jsonl`, `results\deck_numbers.json`, `deliverables\results.xlsx`
- 저장소 쓰기 권한이 있으면 `git status`로 위 금지 파일이 목록에 없는지 확인 후 `integration/midterm`에 push. 권한이 없으면 "올려도 되는 것"만 따로 전달

## 6단계 — 앱으로 시연·캡처 (측정이 끝난 뒤)

- 저장소 폴더의 **`run_app.bat` 더블클릭** (첫 실행은 빌드 5~10분). 창 제목에 "실제 STT·교정"이 보여야 함
- WAV를 끌어 놓으면 **예상 처리 시간**이 나오고, 실행 중에는 **진행 막대·단계(음성 인식 n/m 조각, 교정 n/m 구간)·경과·남은 시간**이 나온다. 첫 실행 뒤에는 이 PC의 실제 속도로 예상치가 보정된다
- 툴바 **[교정 지시문]**: 교정 모델에게 주는 지시문을 보고 고칠 수 있다. 처음에는 기본 지시문이 들어 있고, 지우고 새로 써도 된다. [기본값 넣기]로 되돌림. 저장하면 다음 전사부터 적용
- 시연·캡처에는 AI Hub 음성이 아닌 **직접 녹음한 파일**을 쓴다 (발표 화면에 데이터 원문이 나오지 않게)
- 캡처는 PPT 2번 슬라이드 자리 표시에 넣는다

## 데이터 이용정책 (꼭 지킬 것)

- AI Hub 데이터(음성·전사)는 승인받은 본인 PC 안에서만. 커밋·클라우드 드라이브·메신저·해외 API·Claude 클라우드 세션 업로드 금지
- Claude Code에는 화면의 **집계값만** 보여 준다. 에러에 전사 원문이 섞여 있으면 그 부분은 지우고 보낸다
- 발표 자료·시트 출처 표기: "본 결과는 한국지능정보사회진흥원(NIA) AI 허브의 「방송콘텐츠 대화체 음성인식 데이터」를 활용함"

## 막히면

- 설치: `setup.log` 마지막 20줄 · 측정: 에러 마지막 10~20줄 (원문 지우고) → Claude에게
- 결정이 필요한 것(측정 범위 줄이기, 교정 지시문 개선 등)은 PROGRESS.md 8절 결정 기록에 날짜·결정자와 함께 적는다
