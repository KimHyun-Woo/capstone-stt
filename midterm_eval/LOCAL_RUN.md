# 내 PC에서 처음부터 끝까지 돌리기 (Windows, PowerShell)

> **데이터 이용정책**: AI Hub 데이터(음성·전사)는 이 PC 안에서만 다룬다. 커밋·업로드·해외 클라우드 API 전송 금지.
> 스크립트는 화면에 전사 원문을 출력하지 않는다. Claude에게 공유할 땐 화면에 나온 집계값만 붙여 넣는다.

명령은 전부 **PowerShell**, `capstone-stt` 폴더 안에서 실행한다.

---

## 0. 준비물 설치 (처음 한 번, 20~40분)

> **원클릭**: 저장소 맨 위 **`setup.bat` 더블클릭**이면 아래 표와 코드 블록을 전부 자동으로 한다
> (없는 것만 설치, GPU에 맞는 torch 선택, 모델 받기, 교정 지시문 기본값 넣기, 스모크 테스트). 다시 실행해도 안전.
> 결과 체크리스트에 `[실패]`가 있을 때만 아래를 보고 손으로 한다. 앱은 **`run_app.bat`** 더블클릭.

| 프로그램 | 설치 |
|---|---|
| Python 3.13 | https://www.python.org/downloads/ (설치 시 "py launcher" 포함) |
| Git | `winget install Git.Git` |
| ffmpeg | `winget install Gyan.FFmpeg` |
| Node.js (PPT 생성용) | `winget install OpenJS.NodeJS.LTS` |
| 올라마 | https://ollama.com 에서 설치 → 트레이 아이콘 확인 |
| 7-Zip (압축 해제) | `winget install 7zip.7zip` |

winget으로 설치한 뒤에는 **PowerShell 창을 새로 연다**.

```powershell
# 저장소 받기 (이미 있으면 그 폴더에서: git checkout integration/midterm; git pull)
git clone -b integration/midterm https://github.com/KimHyun-Woo/capstone-stt.git
cd capstone-stt

# 파이썬 환경
py -3.13 -m venv .venv-eval
.\.venv-eval\Scripts\python.exe -m pip install -r midterm_eval\requirements.txt

# (NVIDIA GPU가 있을 때만) CUDA용 torch로 교체
#   RTX 20 시리즈 이상: cu128 / GTX 10 시리즈(Pascal, 예: 1060)·900 시리즈: 반드시 cu126 (torch 2.11 기준, cu128·기본 CUDA 13 빌드는 미지원)
.\.venv-eval\Scripts\python.exe -m pip install --upgrade torch==2.11.0 --index-url https://download.pytorch.org/whl/cu128
.\.venv-eval\Scripts\python.exe -m pip install --upgrade torch==2.11.0 --index-url https://download.pytorch.org/whl/cu126   # GTX 1060 등

# 교정 모델 (약 4.6GB)
ollama pull hf.co/ggml-org/gemma-4-E4B-it-GGUF:Q4_0
ollama cp hf.co/ggml-org/gemma-4-E4B-it-GGUF:Q4_0 gemma4-e4b-q4

# PPT 생성 도구
cd midterm_eval; npm install; cd ..
```

**PowerShell 창을 새로 열 때마다** `capstone-stt` 폴더에서 아래 두 줄을 먼저 실행한다.

```powershell
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$py = (Resolve-Path .\.venv-eval\Scripts\python.exe).Path
```

## 1. 데이터 압축 풀기 (10~20분)

받은 zip을 7-Zip으로 한 폴더에 푼다. 예: `D:\aihub\71314\Validation` (오디오와 라벨 JSON의 파일 이름이 짝지어 있으면 폴더 구조는 상관없음)

- `.zip.part0`, `.part1`처럼 쪼개져 있으면 먼저 합친다:
  `cmd /c copy /b "VS_지식교육.zip.part0"+"VS_지식교육.zip.part1" "VS_지식교육.zip"`

아래에서 `D:\aihub\71314\Validation`은 실제 경로로 바꿔 쓴다.

## 2. 구조 확인 (1분) → Claude에게 공유

```powershell
& $py midterm_eval\scripts\prepare_dataset.py --inspect --root D:\aihub\71314\Validation | Out-File inspect.txt -Encoding utf8
notepad inspect.txt
```

`inspect.txt` 내용을 Claude에게 붙여 넣는다 (원문 없이 구조·통계만 있음).
"발화(start/end)를 찾지 못함"이 나오거나 키 이름이 다르면 Claude가 스크립트를 고쳐 준다 → `git pull` 후 다시 실행.

## 3. 평가 클립 만들기 (몇 분)

같은 방송 구간을 **두 가지로** 자른다 (id가 같아서 바로 비교 가능):

| 조건 | 자르는 법 | 파일 |
|---|---|---|
| 넓게 (주 결과) | 구간을 통째로 — 발화 사이 쉬는 부분·배경음 포함. 실제 녹음과 비슷 | `data\clips\wide\`, `data\samples_wide.csv` |
| 발화만 (비교) | 같은 구간에서 라벨의 발화(1초 이상)만 잘라 이어 붙임 | `data\clips\utterance\`, `data\samples_utterance.csv` |

```powershell
& $py midterm_eval\scripts\prepare_dataset.py --root D:\aihub\71314\Validation --window-seconds 60 --target-minutes 40 --term-ratio 0.3
```

- `--window-seconds 60`: 구간 길이(넓게 기준). 길게 하면 실사용에 가깝지만 구간 수가 줄어든다 (40분 ÷ 60초 ≈ 40구간)
- 구간은 이름이 가려진(비식별) 발화나 10초 넘는 공백(`--max-gap`)에서 끊는다 — 정답 없는 소리가 섞이지 않게
- 화면 집계(구간 수, 조건별 분량, 도메인·잡음 분포, 제외 개수)를 Claude에게 공유. 결과는 커밋되지 않음

## 4. 스모크 테스트 (5~10분, 첫 실행은 Whisper 1.6GB 다운로드 포함)

```powershell
& $py midterm_eval\scripts\pipeline.py midterm_eval\data\clips\wide\c0000.wav --out midterm_eval\results\smoke\c0000 --stt-python $py --correction-python $py
Get-Content midterm_eval\results\smoke\c0000\summary.json
```

통과 기준: 에러 없이 끝나고 `summary.json`에 `"exit_code": 0`, 저신뢰 구간(`segments_review`)이 1개 이상.
실패하면 `01_stt.stderr.txt`, `04_correct.stderr.txt` 마지막 부분을 Claude에게 보낸다.

## 5. 측정 (조건별로 한 번씩)

```powershell
cd midterm_eval\scripts

# 파일럿 10개 — 클립당 시간이 화면에 나온다. 전체 예상 = (파일럿 시간 ÷ 10) × 구간 수 × 2조건
& $py run_eval.py --condition wide --limit 10 --out ..\results\raw_pilot_wide.jsonl

# 전체 (중단돼도 같은 명령으로 이어서 실행)
& $py run_eval.py --condition wide         # → results\raw_wide.jsonl
& $py run_eval.py --condition utterance    # → results\raw_utterance.jsonl
```

- GPU 없는 PC는 오래 걸린다. 파일럿 결과를 보고 너무 길면 3단계를 `--target-minutes 30`으로 다시 만든다
- 측정 중에는 다른 무거운 프로그램을 끄고, 노트북은 전원을 연결한다 (속도·전력 수치가 달라짐)

## 6. 결과 시트 → 차트 → PPT

```powershell
& $py build_results.py            # deliverables\results.xlsx (원문 포함, 커밋 금지). 요약 B열 = 넓게, C열 = 발화만
& $py build_results.py --share    # deliverables\results_share.xlsx (원문 없음, 공유용)
```

**엑셀에서 `results.xlsx`와 `results_share.xlsx`를 각각 열고 저장(Ctrl+S) 후 닫는다.**
(수식 값이 계산돼 저장되어야 다음 단계가 읽을 수 있다)

이 PC 사양에 맞게 비용 가정을 바꾸려면, 저장하기 전에 `비용 분석` 시트의 파란 글씨 칸을 고친다.
예: '처리 중 평균 소비전력' — 노트북은 어댑터 W, 데스크톱은 CPU+GPU TDP 합 정도.
`results_share.xlsx`도 같은 값으로 고친다.

```powershell
& $py make_charts.py
& $py export_numbers.py
node make_deck.js
& $py number_check.py
cd ..\..
```

결과물: `midterm_eval\deliverables\midterm.pptx`, `speaker_notes.md`, `number_check.md`, `midterm_eval\charts\*.png`
PPT를 열어 글자 넘침이 없는지 보고, 2번 슬라이드 자리 표시에 앱 스크린샷을 넣는다.

## 7. 올리기

```powershell
git status          # data\, raw*.jsonl, results.xlsx, deck_numbers.json 이 목록에 없어야 정상
git add midterm_eval
git commit -m "중간발표 실측 결과 반영"
git push
```

## 8. 앱에서 실제로 써 보기

- 실행: 저장소 맨 위 `run_app.bat` 더블클릭 (올라마가 꺼져 있으면 켜고 앱 실행)
- WAV를 고르면 **예상 처리 시간**, 실행 중에는 **진행 막대·단계별 n/m·경과·남은 시간**. 실행이 끝나면 이 PC 속도를 `%LOCALAPPDATA%\Capstone\speed_profile.json`에 기록해 다음 예상에 반영
- 툴바 **[교정 지시문]**: 교정 LLM 지시문 편집 (`%LOCALAPPDATA%\Capstone\correction_prompt.txt`). 처음엔 기본 지시문(`correction/prompts/default.txt`)이 들어 있고, 지우고 새로 써도 된다. 측정(`run_eval.py`)은 항상 기본 지시문을 쓴다

앱은 **그냥 켜면 실제 STT·교정으로 동작**한다. 저장소의 `.venv-eval` 파이썬을 자동으로 찾아 쓰고, 못 찾으면 Mock(고정 샘플)으로 켜진다.
0단계 설치(파이썬 가상환경, 올라마 + 교정 모델)가 끝나 있어야 하고, **JDK**가 필요하다: `winget install Microsoft.OpenJDK.21`

```powershell
# 올라마를 먼저 켜 둔다 (트레이 아이콘)
cd app
.\scripts\desktop.ps1
```

- 창 제목에 **"실제 STT·교정"**이 보이면 실제 모드, "Mock STT"면 파이썬 환경을 못 찾은 것
- 용어 목록·제한 시간을 바꾸려면 `.\midterm_eval\scripts\run_app_real.ps1 -Glossary correction\terms.example.txt -TimeoutMinutes 480` (저장소 루트에서)
- 첫 실행은 빌드(5~10분)와 Whisper 모델 다운로드(1.6GB)로 오래 걸린다
- WAV만 가져올 수 있다 (PCM WAV). 휴대폰 녹음(m4a)은 `ffmpeg -i 녹음.m4a -ac 1 -ar 16000 녹음.wav`로 변환
- 진행 로그는 PowerShell 창에 `[transcribe]`, `[correct]`, `[merge]`로 나온다. 실패하면 그 부분을 Claude에게 보낸다
- GPU 없는 노트북(스모크 테스트 기준)은 녹음 길이의 약 5배 시간이 걸린다: 1분 → 약 5분, 1시간 → 약 4.5~5.5시간 (작업당 제한 시간 기본 8시간)
- 측정(`run_eval`)이 돌고 있을 때는 앱을 같이 돌리지 않는다 (CPU를 나눠 써서 측정 속도가 느리게 기록됨)

## 9. 다른 PC(GPU)에서 측정하기 — 예: GTX 1060 3GB 데스크톱

클립은 노트북에서 이미 만들었으니 **`midterm_eval\data` 폴더만** 옮기면 된다 (원본 14GB는 필요 없음).

1. GPU PC 준비 (0단계와 같고, 아래만 다름)
   - NVIDIA 드라이버를 최신으로 업데이트
   - torch는 **cu126** 빌드 (GTX 10 시리즈는 cu128·기본 빌드 미지원):
     `.\.venv-eval\Scripts\python.exe -m pip install --upgrade torch==2.11.0 --index-url https://download.pytorch.org/whl/cu126`
   - 확인: `.\.venv-eval\Scripts\python.exe -c "import torch; print(torch.cuda.is_available(), torch.cuda.get_device_name(0))"` → `True`와 GPU 이름
   - ffmpeg·7-Zip은 필요 없음 (클립이 이미 WAV)
2. 노트북의 `C:\aihub\capstone-stt\midterm_eval\data` 폴더를 **USB나 집 안 네트워크 공유**로 GPU PC의 같은 위치에 복사
   - 클라우드 드라이브(구글 드라이브 등)·메신저로 보내지 않는다 (AI Hub 이용정책: 승인자 본인 PC 사이 이동만)
3. 시간 확인용 3개: `& $py run_eval.py --condition wide --limit 3 --out ..\results\raw_gpu_test.jsonl`
   - VRAM 6GB 미만이면 음성인식 모델이 자동으로 float16으로 올라간다 (`results\env.json`의 `stt_dtype`로 확인)
4. 전체: `& $py run_eval.py --condition wide` → `& $py run_eval.py --condition utterance`
5. 6~7단계 (결과 시트 → PPT → push)

노트북에서 잰 파일럿(`raw_pilot_wide.jsonl`)은 "GPU 없는 노트북" 비교 자료로 따로 보관한다.

## 막히면

에러 메시지 마지막 10~20줄을 Claude에게 붙여 넣는다. 데이터 원문이 섞여 있으면 그 부분은 지우고 보낸다.
