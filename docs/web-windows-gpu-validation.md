# Windows GPU PC 검증 순서

대상은 현재 로컬 v1 웹 서비스다. 개발 PC에서는 합성 음성·추론 대역으로 검증했다. **GPU PC의 실제 Python·모델·CUDA 실행은 아직 확인하지 않았다.** 모델·드라이버 설치 버전은 GPU PC의 기존 환경을 확인한 뒤 맞춘다.

## 1. 가져올 코드와 별도 준비물

웹 서비스가 포함된 `feature/web-service-mvp` 브랜치를 clone/pull하고 저장소 루트에서 시작한다. 이 브랜치는 `integration/midterm`을 기준으로 웹 서비스를 별도 추가한 것이다.

```powershell
git clone --branch feature/web-service-mvp https://github.com/KimHyun-Woo/capstone-stt.git
Set-Location capstone-stt
```

이미 저장소가 있으면 현재 변경을 확인한 뒤 `git fetch origin`, `git switch --track origin/feature/web-service-mvp`를 사용한다. 로컬 브랜치가 이미 있으면 `git switch feature/web-service-mvp` 후 `git pull --ff-only`한다. 기존 작업을 강제로 초기화하지 않는다.

Git 대상은 웹 소스·테스트·잠금 파일·가짜 설정 예제와 관련 문서다. 다음은 PC별로 별도 준비한다.

- uv와 Python 3.13.13: 웹 실행 환경. `.python-version`과 `uv.lock` 사용.
- FFmpeg·ffprobe: `web-service/var/tools/ffmpeg.exe`, `ffprobe.exe` 등에 둔다. 실행 파일은 Git에 포함하지 않는다.
- 실제 추론 Python: 팀 STT 의존성이 설치된 별도 환경. 웹 `.venv`에 torch 등을 함께 설치하지 않는다.
- 로컬 모델 폴더와 짧은 시험 음성. 모델·음성은 Git에 추가하지 않는다.

개인 지침·키·가상환경·DB·결과도 옮기지 않는다. GPU PC의 새 `var/`에서 시작한다.

## 2. 먼저 웹 Mock 확인

저장소 루트에서 실행한다. uv 설치와 미디어 도구 준비는 [서비스 안내](../web-service/README.md)를 따른다.

```powershell
$repoRoot = (Get-Location).Path
Set-Location (Join-Path $repoRoot 'web-service')
uv sync --locked --no-dev
New-Item -ItemType Directory -Force var/tools | Out-Null
```

FFmpeg·ffprobe를 준비한 뒤 두 터미널에서 같은 `web-service/` 폴더를 연다. 터미널 1은 `.\.venv\Scripts\stt-api.exe`, 터미널 2는 `.\.venv\Scripts\stt-worker.exe`를 실행한다.

GPU PC의 브라우저에서 `http://127.0.0.1:8000`을 열고 짧은 WAV를 제출해 MOCK·처리기 연결·완료·TXT 저장을 확인한다. 여기까지는 모델·GPU를 사용하지 않는다. 완료 후 두 프로세스를 종료하고 다음 설정을 준비한다.

## 3. GPU 추론 환경 확인

추론 Python과 이미 준비한 모델의 실제 경로를 입력한다. 아래 경로는 가짜다.

```powershell
$inferencePython = 'C:\Path\To\Inference\python.exe'
$modelPath = 'D:\Path\To\LocalModel'
nvidia-smi
& $inferencePython -c "import sys,torch,transformers; print(sys.version); print('torch',torch.__version__,'CUDA',torch.version.cuda); print('transformers',transformers.__version__); ok=torch.cuda.is_available(); print('cuda_available',ok); print(torch.cuda.get_device_name(0) if ok else 'no CUDA device'); sys.exit(0 if ok else 1)"
if ($LASTEXITCODE -ne 0) { throw 'GPU 추론 환경부터 확인해야 합니다.' }
```

Python 경로, CUDA True, 기대한 GPU 이름인지 확인한다. 기존 실험 기록은 Python 3.13.13·torch 2.11.0+cu128·Transformers 5.17.0이지만 GPU PC가 같은 환경이라는 뜻은 아니다. 팀 코드의 beam/NLL 추출은 Transformers 버전에 영향을 받으므로 임의의 최신 버전으로 일괄 갱신하지 않는다.

로컬 어댑터는 Hugging Face offline 변수를 적용하므로 실제 모델 파일과 추론 환경을 먼저 준비해야 한다. 이번 안내로 실제 모델 실행이 확인됐다고 보지 않는다.

## 4. 개인 실행 profile 만들기

`web-service/`에서 실행한다. 3절의 두 변수를 같은 터미널에서 사용한다. 저장소 위치는 현재 폴더로부터 구한다.

```powershell
$serviceRoot = (Get-Location).Path
$repoRoot = Split-Path $serviceRoot -Parent
$bridgePath = Join-Path $repoRoot 'midterm_eval/adapters/b_worker.py'
if (-not (Test-Path -LiteralPath $bridgePath)) { throw '팀 v1 bridge가 포함된 브랜치인지 확인하세요.' }
if (-not (Test-Path -LiteralPath $inferencePython)) { throw '추론 Python 경로를 확인하세요.' }
if (-not (Test-Path -LiteralPath $modelPath)) { throw '로컬 모델 경로를 확인하세요.' }
New-Item -ItemType Directory -Force var | Out-Null
$engineProfile = Get-Content -LiteralPath local-engine.example.json -Raw | ConvertFrom-Json
$engineProfile.command = @($inferencePython, '-X', 'utf8', $bridgePath)
$engineProfile.working_directory = Join-Path $repoRoot 'speech2text'
$engineProfile.environment.CAPSTONE_STT_MODEL = $modelPath
$profilePath = Join-Path $serviceRoot 'var/local-engine.json'
$profileJson = $engineProfile | ConvertTo-Json -Depth 6
[System.IO.File]::WriteAllText($profilePath, $profileJson, [System.Text.UTF8Encoding]::new($false))
```

마지막 명령은 Windows PowerShell에서도 BOM 없는 UTF-8로 저장하기 위한 것이다.

실제 profile은 `var/`에만 둔다. 예제의 30분·3600초 한도는 성능 보장값이 아니므로 최초에는 짧은 파일로 시험한다. profile 변경 후 API·워커를 같은 설정으로 다시 실행한다. 대기 작업의 profile 해시와 달라지면 다른 설정으로 대신 실행하지 않고 실패한다.

## 5. API·워커에 같은 설정 적용

두 터미널 각각에서 `web-service/`로 이동하고 다음 변수를 설정한다.

```powershell
$env:STT_DATA_DIR = Join-Path $PWD 'var'
$env:STT_LOCAL_ENGINE_CONFIG = Join-Path $PWD 'var/local-engine.json'
$env:STT_FFPROBE = Join-Path $PWD 'var/tools/ffprobe.exe'
$env:STT_FFMPEG = Join-Path $PWD 'var/tools/ffmpeg.exe'
```

터미널 1은 `.\.venv\Scripts\stt-api.exe`, 터미널 2는 `.\.venv\Scripts\stt-worker.exe`를 실행한다. 브라우저 서버 설정에서 **로컬 STT · v1 실행체**를 선택해 저장하고 새 작업이 LOCAL인지 확인한다. 처리기 연결 표시가 모델 로딩 성공을 뜻하지는 않는다.

## 6. 실제 검증과 기록

먼저 발화가 있는 10~30초 WAV·M4A를 각각 제출한다. 무음 통과만으로 음성 인식 품질을 판정하지 않는다.

| 확인할 것 | 남길 기록 |
| --- | --- |
| 환경 | 코드 커밋, Python·torch·CUDA·Transformers, GPU·드라이버, 모델·dtype |
| 기본 동작 | 작업 ID, LOCAL 표시, 완료/오류 코드, JSON·구간·TXT 본문 일치 |
| 내용 | 실제 발화와 원문 비교, 구간 시각·순서, NLL·review 보존 |
| 시간 | 파일 길이, 업로드·대기를 포함한 전체 소요시간. 순수 모델 시간과 구분 |
| GPU | 실행 중 사용 여부와 메모리 관측값. 전체 GPU 메모리와 작업별 최고치를 구분 |
| 영속성 | API 재시작 후 같은 작업·TXT 재조회 |

짧은 파일 통과 후 1~5분으로 늘린다. 현재 팀 v1은 작업마다 실행체·모델을 다시 올리므로 모델 로딩도 전체 소요시간에 포함된다. 8 GiB·12시간, 품질 개선, LLM·클라우드·구간 병합은 최초 GPU 시험의 통과로 보고하지 않는다.

개인 음성·결과·로그는 `var/gpu-validation/` 등에 보관하고 공유할 측정 조건·요약만 별도로 고른다. 자세한 계약·실패 의미는 [로컬 어댑터 안내](web-local-stt-adapter.md)를 따른다.
