# 내 PC에서 실제로 돌려보기 (Windows, PowerShell)

클라우드 작업 환경은 모델 다운로드가 막혀 있어서, 실제 실행은 팀 PC에서 한다.
여기서 나온 속도·메모리가 발표의 "일반 PC" 수치가 된다.

## 1. 받기 (처음 한 번)

```powershell
git clone -b integration/midterm https://github.com/KimHyun-Woo/capstone-stt.git
cd capstone-stt
py -3.13 -m venv .venv-eval
.\.venv-eval\Scripts\python.exe -m pip install -r midterm_eval\requirements.txt
```

- NVIDIA GPU가 있으면 CUDA용 torch로 바꿔 설치: `.\.venv-eval\Scripts\python.exe -m pip install --upgrade torch==2.11.0 --index-url https://download.pytorch.org/whl/cu128`
- 올라마 설치 후 (트레이 아이콘 확인) 모델 받기 — 약 4.6GB:

```powershell
ollama pull hf.co/ggml-org/gemma-4-E4B-it-GGUF:Q4_0
ollama cp hf.co/ggml-org/gemma-4-E4B-it-GGUF:Q4_0 gemma4-e4b-q4
```

- Whisper 모델(약 1.6GB)은 첫 실행 때 자동으로 받는다.

## 2. 테스트 녹음 준비

30초 내외 한국어 녹음. 스마트폰·윈도우 녹음기(m4a)라면 WAV로 변환:

```powershell
ffmpeg -i 녹음.m4a -ac 1 -ar 16000 sample.wav
```

전문용어가 들어간 문장을 섞으면 교정 효과를 보기 좋다 (예: 용어 목록 `correction\terms.example.txt`).

## 3. 스모크 테스트 (오디오 → STT → 저신뢰 구간 → 교정 → 병합)

```powershell
$py = (Resolve-Path .\.venv-eval\Scripts\python.exe).Path
& $py midterm_eval\scripts\pipeline.py sample.wav --out midterm_eval\results\smoke\sample `
    --stt-python $py --correction-python $py --glossary correction\terms.example.txt
```

`midterm_eval\results\smoke\sample\` 에 단계별 결과가 생긴다.

| 파일 | 내용 |
|---|---|
| `01_stt_raw.json` | STT 원본 출력 (구간·NLL·low_confidence) |
| `02_transcribe_response.json` | 앱 계약 형식으로 바꾼 전사 결과 |
| `03_correct_request.json` / `04_correct_response.json` | 교정 요청·응답 |
| `06_final.txt` | 최종 텍스트 |
| `summary.json` | 단계별 시간, 저신뢰 구간 수, 교정 결과 요약 |

**판정**: 에러 없이 끝나고, `06_final.txt`가 정상 한국어이고, 저신뢰 구간이 1개 이상(또는 0개인 이유 설명 가능)이면 통과.

## 4. 결과 공유

`summary.json`과 `01_stt_raw.json`을 Claude 세션에 올리거나 내용을 붙여 넣는다.
녹음 파일과 결과 폴더는 커밋하지 않는다 (.gitignore 등록됨). 실패하면 `01_stt.stderr.txt`, `04_correct.stderr.txt`를 같이 보낸다.

## 5. 데이터셋이 준비되면

`midterm_eval\README.md`의 "측정 데이터가 생긴 뒤 다시 돌리는 순서"를 같은 가상환경으로 실행한다.
