# speech2text-v2

한국어 음성 전사 엔진 `sttp-transcription 0.2.0rc1`이다. PyTorch CPU pyannote VAD, Whisper large-v3-turbo, 단어 중심 timestamp와 토큰 NLL을 제공한다. 파일 사이에서 모델을 유지하는 UTF-8 NDJSON 워커다.

이 디렉터리는 엔진을 독립 패키지로 추가하는 단계다. **web-service는 아직 기존 v1 실행체를 호출한다.** 웹 어댑터·설치 도구·결과 모델 전환은 [웹 연결 경계](docs/web-integration.md)에 정리했다. v1의 stdin envelope나 CLI 인자는 이 워커와 호환되지 않는다.

## 포함 범위

```text
speech2text-v2/
  transcription_pipeline/       # 실제 전사 엔진과 파이프 클라이언트
  tests/                        # 모델 가중치 없이 실행하는 계약·복구·프로세스 시험
  docs/                         # 입출력·블록·워커 계약
  scripts/verify_assets.py      # 별도 모델 자산의 바이트·SHA-256 확인
  third_party_licenses/         # 모델별 원본 라이선스
  pyproject.toml                # 설치 메타데이터와 console entry point
  requirements.txt              # 직접 의존성
  requirements-win-cu128.lock   # 검증 환경의 추이 의존성까지 해시 고정
  assets-manifest.json          # 필요한 모델 파일과 해시
  source-provenance.json        # 가져온 엔진 코드의 출처·해시·이전 검증 범위
```

모델 가중치·녹음·정답·가상환경·wheel·배포 ZIP은 Git에 넣지 않는다. 모델을 실행 중 자동 다운로드하지 않는다.

## 환경과 설치

검증 대상은 Windows x64/Python 3.13, Torch 2.11.0+cu128, Transformers 5.17.0, RTX 5070 Ti 16 GB다. VAD는 CPU FP32이고 STT는 지원 GPU에서 BF16, 그 외 CUDA FP16 또는 CPU FP32다. CUDA가 없는 경우의 짧은 CPU 실행은 확인했지만, CPU 전용 Torch wheel/다른 GPU/다른 OS/새 PC 검증은 별도다.

**웹 가상환경과 분리된 추론 환경**에 설치한다. 이 디렉터리를 cwd로 사용한다.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --require-hashes `
  --extra-index-url https://download.pytorch.org/whl/cu128 `
  -r requirements-win-cu128.lock
.\.venv\Scripts\python.exe -m pip install --no-deps .
.\.venv\Scripts\python.exe -m pip check
```

lock에는 본 프로젝트의 wheel을 넣지 않았다. 위 마지막 설치가 현재 체크아웃을 설치한다. `requirements.txt`는 직접 의존성 설명용이며 동일한 배포 환경을 재현하려면 lock을 사용한다. ONNX Runtime, pyannote.audio, torchaudio, Silero VAD는 요구하지 않는다. FFmpeg와 FFprobe는 별도로 준비한다.

## 모델 자산

준비한 외부 자산 루트의 구조는 다음과 같다. 파일 목록·해시는 [assets-manifest.json](assets-manifest.json)에 있다.

```text
<asset-root>/
  pyannote-segmentation-3.0/model.pt
  whisper-large-v3-turbo/
    model.safetensors
    config.json
    generation_config.json
    tokenizer.json
    ...
```

VAD의 model.pt는 기존 ONNX에서 추출해 검증한 고정 추론 state_dict다. 공식 원본 Torch 체크포인트를 같은 이름으로 바꾸어 사용할 수 없다. 현재는 기존에 준비한 모델 디렉터리나 별도 모델 묶음에서 제공하며, 이 Git 저장소가 가중치 다운로드 위치를 제공하는 것은 아니다. 모델 묶음의 전달·릴리스 위치는 별도로 관리한다.

```powershell
$env:STTP_ASSET_ROOT = "D:\stt-assets\models"
$env:STTP_FFMPEG_DIR = "C:\tools\ffmpeg\bin"
.\.venv\Scripts\python.exe scripts/verify_assets.py --asset-root $env:STTP_ASSET_ROOT
```

STTP_ASSET_ROOT를 생략하면 이 패키지의 상위 디렉터리 아래 models를 사용한다. wheel 설치 위치와 관계없이 외부 자산 루트의 절대 경로를 지정하는 방식을 권장한다. STTP_FFMPEG_DIR를 생략하면 PATH에서 두 도구를 찾는다. 이 값들은 호스트의 내부 설정이며 요청 JSON 필드가 아니다.

## 워커 호출

```powershell
.\.venv\Scripts\python.exe -X utf8 -m transcription_pipeline
```

부모 프로그램은 stdin/stdout/stderr를 파이프로 연결한다. 요청 한 줄을 쓰고 flush한 뒤 응답을 기다리고, 그 다음 요청을 보낸다. stdout과 stderr는 동시에 읽는다.

```json
{"audio_path":"D:/audio/input.mp3","output_path":"D:/output/new.json"}
```

각 요청은 LF로 끝나는 UTF-8 JSON 객체이며 두 필드만 받는다. 성공은 `{"ok":true}`, 실패는 `{"ok":false,"code":"...","message":"..."}`다. 성공 응답 후 지정한 결과 파일을 읽는다. 진행·진단은 stderr에 기록한다. 입력 확장자는 mp3/flac/wav, 언어는 ko 고정이다. 출력 부모 디렉터리는 미리 만들고, 이미 존재하는 출력 파일은 덮어쓰지 않는다.

stdin EOF로 정상 종료하며 파일 오류는 응답으로 판정한다. 치명적 오류면 워커를 종료하고 후속 작업을 위해 새 워커를 시작한다. 응답이 유실된 파일은 결과가 확정됐을 수 있으므로 자동 재전송·덮어쓰기를 하지 않는다. [전체 워커 계약](docs/transcription-worker-contract.md)

Python 호스트에서는 [WorkerClient](transcription_pipeline/client.py)를 사용할 수 있다. 웹 환경에 본 패키지를 일반 설치하면 Torch 의존성도 설치되므로 웹 통합 시에는 경량 통신 어댑터를 분리한다.

```python
from transcription_pipeline.client import WorkerClient

with WorkerClient() as worker:
    first = worker.transcribe("D:/audio/a.wav", "D:/output/a.json", timeout=600)
    second = worker.transcribe("D:/audio/b.flac", "D:/output/b.json", timeout=600)
```

## 결과

```json
{
  "segments": [
    {
      "segment_id": 1,
      "tokens": [{"token_id": 123, "nll": 0.2}],
      "words": [
        {"start_sec": 0.1, "end_sec": 0.5, "text": "안녕", "token_indices": [0], "nll": 0.2}
      ]
    }
  ]
}
```

예시 token_id는 실제 토큰 매핑을 의미하지 않는다. 시간은 원본 오디오 기준이고 전역 비중첩이다. words 항목이 언어학적 한 단어임을 보장하지 않는다. NLL은 원래 전체 vocabulary 확률 기준이며 높을수록 불확실하다. 오류 확률이 아니다. 최종 JSON에 모델 메타데이터·성공/실패 상태는 넣지 않는다. [출력 계약](docs/transcription-output-contract.md)

## 복구와 완전성

EOS 없이 토큰 제한을 소진하거나 생성 바이트가 잘못된 UTF-8이면 청크를 한 번 4분할한다. 자식에서도 두 원인 중 하나가 발생하면 그 자식만 제외하고, 다른 오류는 파일 실패다. 두 원인은 분할 한도를 공유한다. 제외 이력은 stderr에 기록한다. **ok:true와 빈 결과는 실제 발화의 완전한 전사나 진짜 무음을 보증하지 않는다.** [복구 계약](docs/transcription-truncation-recovery.md)

기본 STT 배치 16·beam 3, 최대 15초 청크, 원본 전체 보존 정책이다. OOM이면 미완료 배치를 줄이며 batch 1에서도 실패하면 파일 실패다. 모델을 파일마다 다시 로드하지 않는다.

## 검증

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -q
.\.venv\Scripts\python.exe -m pip wheel --no-deps --wheel-dir dist .
```

엔진 계약·복구·저장·실제 대역 subprocess 테스트는 모델 가중치 없이 실행한다. 오디오 의존성·FFmpeg가 없으면 해당 시험이 skip될 수 있으므로 skip 수도 확인한다. 별도 데이터셋 일괄 처리 클라이언트는 이 모듈에 포함하지 않았다.

이 디렉터리 추가 시의 테스트·wheel 빌드·외부 모델·실제 짧은 전사 검증 결과는 [검증 기록](docs/verification.md)에 있다.

이전 STTP 배포 후보는 독립 설치 환경의 C221236과 A221654 전체 JSON이 기존 기준과 NLL·timestamp까지 일치했고 실제 UTF-8/EOS 복구도 확인했다. 그 범위는 source-provenance.json에 기록했다. 현재 체크아웃의 테스트·모델 검증은 명령을 실행해 확인하며, 이전 결과를 새 웹 통합 시험으로 취급하지 않는다.

## 웹 교체의 후속 범위

기존 web-service 설치 도구는 v1 bridge·Silero import를 검사하고, 웹 결과에는 단어 timestamp/토큰 배열이 없다. 엔진 추가만으로 웹이 v2를 사용하지 않는다. [웹 연결 경계](docs/web-integration.md)의 통신·수명·저장·설치 변경을 별도 단계로 진행한다. 기존 완료 결과는 계속 읽고, 대기 작업의 엔진 버전을 조용히 바꾸지 않는다.

프로젝트 코드의 배포 조건은 아직 별도로 확정하지 않았다. 모델의 원본 고지는 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)에 보존했다.
