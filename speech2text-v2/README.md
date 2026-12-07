# speech2text-v2

한국어 음성 전사 엔진 `sttp-transcription 0.2.0rc2`이다. PyTorch CPU pyannote VAD, Whisper large-v3-turbo, 단어 중심 timestamp와 토큰 NLL을 제공한다. 파일 사이에서 모델을 유지하는 UTF-8 NDJSON 워커다.

이 디렉터리는 웹 서비스와 분리된 독립 추론 패키지다. `web-service`는 v2 프로필(`local-engine-v2.json`)을 통해 이 상주 워커를 호출하며, 웹 연동 경계는 [웹 연결 경계](docs/web-integration.md)에 정리했다. v1의 stdin envelope나 CLI 인자는 이 워커와 호환되지 않는다.

## 포함 범위

```text
speech2text-v2/
  transcription_pipeline/       # 실제 전사 엔진과 파이프 클라이언트
  tests/                        # 모델 가중치 없이 실행하는 계약·복구·프로세스 시험
  docs/                         # 입출력·블록·워커 계약
  scripts/download_models.py    # 고정 revision 다운로드·변환·검증
  scripts/convert_vad.py        # ONNX → 검증된 PyTorch state_dict 변환
  scripts/verify_assets.py      # 별도 모델 자산의 크기·SHA-256 확인
  setup.ps1                    # 독립 환경 설치와 모델 준비
  worker.cmd / transcribe.cmd  # 설치 설정을 읽어 실행
  third_party_licenses/         # 모델별 원본 라이선스
  pyproject.toml                # 설치 메타데이터와 console entry point
  requirements.txt              # 직접 의존성
  requirements-win-cu128.lock   # 검증 환경의 추이 의존성까지 해시 고정
  requirements-conversion.lock # 런타임과 분리할 일회성 ONNX 변환 도구
  assets-manifest.json          # 필요한 모델 파일과 해시
  source-provenance.json        # 가져온 엔진 코드의 출처·해시·이전 검증 범위
```

모델 가중치·녹음·정답·가상환경·wheel·배포 ZIP은 Git에 넣지 않는다. 설치 준비 단계에서 명시적으로 모델을 다운로드하고, 전사 실행 중에는 로컬 모델만 사용한다.

## 설치부터 모델 준비까지

Python 3.13 x64와 FFmpeg/FFprobe를 먼저 준비한 뒤 이 디렉터리에서 실행한다.

```powershell
.\setup.ps1 -Python "C:\Python313\python.exe" -FFmpegDir "C:\tools\ffmpeg\bin"
.\transcribe.cmd --audio-path "D:\audio\input.wav" --output-path "D:\output\new.json"
```

setup은 `.venv` 생성·고정 의존성 설치·현재 패키지 설치·모델 다운로드·VAD 변환·전체 자산 검증·pip check를 수행한다. 모델의 기본 위치는 이 디렉터리의 models이며 `-AssetRoot`로 변경할 수 있다. FFmpeg/FFprobe가 PATH에 있으면 FFmpegDir를 생략한다. Python·FFmpeg·드라이버 자체를 자동 설치하지는 않는다.

설치가 모두 성공한 뒤 `.cache/runtime-config.json`에 자산·도구 위치를 기록한다. worker.cmd는 이 설정으로 상주 워커를, transcribe.cmd는 단일 파일 CLI를 UTF-8 모드로 실행한다. 출력 부모 디렉터리는 미리 준비한다.

유효한 기존 파일은 해시를 확인해 재사용하고 다운로드하지 않는다. 중단된 준비 작업도 완료된 파일부터 이어간다. 크기나 해시가 다른 기존 파일은 덮어쓰지 않고 실패한다. 문제가 있는 파일을 검토하거나 새 AssetRoot를 선택한 뒤 다시 실행한다. ONNX 원본은 `.cache/model-downloads`에 보관한다.

패키지 wheel을 미리 준비했다면 `-Wheelhouse`를 지정할 수 있다. 이 폴더에는 runtime lock과 conversion lock에 필요한 wheel이 모두 있어야 한다. 모델이 아직 없으면 모델 다운로드에는 인터넷이 필요하다.

## 환경과 설치

검증 대상은 Windows x64/Python 3.13, Torch 2.11.0+cu128, Transformers 5.17.0, RTX 5070 Ti 16 GB다. VAD는 CPU FP32이고 STT는 지원 GPU에서 BF16, 그 외 CUDA FP16 또는 CPU FP32다. CUDA가 없는 경우의 짧은 CPU 실행은 확인했지만, CPU 전용 Torch wheel/다른 GPU/다른 OS/새 PC 검증은 별도다.

**웹 가상환경과 분리된 추론 환경**에 설치한다. 다음은 엔진 코드만 수동 설치하는 방법이며 모델 준비까지 포함하려면 위 setup을 사용한다. 이 디렉터리를 cwd로 사용한다.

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

Whisper 파일은 assets-manifest.json에 고정한 Hugging Face revision에서 다운로드한다. VAD는 공개 ONNX 변환본의 고정 revision·원본 해시를 확인한 뒤 포함된 convert_vad.py로 PyTorch state_dict를 만든다. 생성된 파일은 기존 검증본의 크기·SHA-256과 일치해야 공개한다. 공식 원본 Torch 체크포인트를 이름만 바꾸어 사용하지 않는다. 두 모델의 가중치 파일은 Git에 포함하지 않아도 setup으로 준비할 수 있다.

ONNX 1.20.1·protobuf·ml_dtypes는 `.cache/conversion-deps`에만 설치한다. 전사 런타임에는 ONNX Runtime·ONNX·pyannote.audio를 추가하지 않는다. Windows의 긴 경로를 지원하도록 설치용 임시 경로를 별도로 관리한다. 모델은 원본 바이트 해시로 확인하고, 번들 라이선스 텍스트만 LF 정규화 후 검증해 Windows 줄바꿈을 허용한다.

```powershell
$env:STTP_ASSET_ROOT = "D:\stt-assets\models"
$env:STTP_FFMPEG_DIR = "C:\tools\ffmpeg\bin"
.\.venv\Scripts\python.exe scripts/verify_assets.py --asset-root $env:STTP_ASSET_ROOT
```

setup 이후 모델만 추가 준비하거나 다른 경로에 받으려면 다음을 실행한다.

```powershell
.\.venv\Scripts\python.exe scripts/download_models.py --asset-root "D:\stt-assets\models"
```

변환 도구를 단독 실행할 수도 있다. setup에서 준비한 변환 의존성과 고정 ONNX 원본을 사용한다. 알려지지 않은 모델은 원본 해시 검사에서 거절하고 기존 출력은 덮어쓰지 않는다.

```powershell
.\.venv\Scripts\python.exe scripts/convert_vad.py `
  --onnx-path "D:\source\model.onnx" `
  --output-path "D:\stt-assets\models\pyannote-segmentation-3.0\model.pt" `
  --deps-dir ".cache\conversion-deps"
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

출력 계약 v1.1은 최상위 vad_regions와 그 하위 start_sec/end_sec만 추가한다. 기존 segments와 요청·응답·오류·복구·저장 정책은 유지한다. 최상위 키를 엄격하게 검사하는 소비자는 갱신해야 하며 JSON에 schema_version은 추가하지 않는다.

```json
{
  "vad_regions": [{"start_sec": 0.1, "end_sec": 0.5}],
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

vad_regions는 VAD의 최종 검출 구간이며 청크 패딩·묶기 전 원본 시간이다. STT 제외 이후에도 보존하고, 음성 미검출이면 빈 배열이다. 단어 시간이 VAD 안에 있어야 한다는 조건은 없다. 예시 token_id는 실제 토큰 매핑을 의미하지 않는다. 시간은 원본 오디오 기준이고 전역 비중첩이다. words 항목이 언어학적 한 단어임을 보장하지 않는다. NLL은 원래 전체 vocabulary 확률 기준이며 높을수록 불확실하다. 오류 확률이 아니다. 최종 JSON에 모델 메타데이터·성공/실패 상태는 넣지 않는다. [출력 계약](docs/transcription-output-contract.md)

## 복구와 완전성

EOS 없이 토큰 제한을 소진하거나 생성 바이트가 잘못된 UTF-8이면 청크를 한 번 4분할한다. 자식에서도 두 원인 중 하나가 발생하면 그 자식만 제외하고, 다른 오류는 파일 실패다. 두 원인은 분할 한도를 공유한다. 제외 이력은 stderr에 기록한다. **ok:true와 빈 결과는 실제 발화의 완전한 전사나 진짜 무음을 보증하지 않는다.** [복구 계약](docs/transcription-truncation-recovery.md)

기본 STT 배치 16·beam 3, 최대 **28초** 청크, **`continuous_speech`** 정책과 **2-pass 저밀도 폴백(`fallback_low_density=True`)**이다([runtime.py](transcription_pipeline/runtime.py)). VAD 음성 구간을 연속 발화 기준(10초 이상 무음만 건너뜀, 앞뒤 200 ms 패딩)으로 최대 28초씩 묶어 전사하되, 15초 초과·VAD 5초 이상 청크의 글자 밀도가 파일 중앙값의 60% 미만으로 떨어지면 VAD 경계 기준 15초 이하 2분할(필요 시 10초 이하 3분할 캐스케이드)로 재추론하고 온라인 가드를 통과한 결과만 채택한다. `skip_non_speech`와 `preserve_all`은 내부 선택 정책으로 유지된다. OOM이면 미완료 배치를 줄이며 batch 1에서도 실패하면 파일 실패다. 모델을 파일마다 다시 로드하지 않는다.

## 검증

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -q
.\.venv\Scripts\python.exe -m pip wheel --no-deps --wheel-dir dist .
```

엔진 계약·복구·저장·실제 대역 subprocess 테스트는 모델 가중치 없이 실행한다. 오디오 의존성·FFmpeg가 없으면 해당 시험이 skip될 수 있으므로 skip 수도 확인한다. 별도 데이터셋 일괄 처리 클라이언트는 이 모듈에 포함하지 않았다.

이 디렉터리 추가 시의 테스트·wheel 빌드·외부 모델·실제 짧은 전사 검증 결과는 [검증 기록](docs/verification.md)에 있다.

이전 STTP 배포 후보는 독립 설치 환경의 C221236과 A221654 전체 JSON이 기존 기준과 NLL·timestamp까지 일치했고 실제 UTF-8/EOS 복구도 확인했다. 그 범위는 source-provenance.json에 기록했다. 현재 체크아웃의 테스트·모델 검증은 명령을 실행해 확인하며, 이전 결과를 새 웹 통합 시험으로 취급하지 않는다.

## 웹 서비스 연동 및 저작권 고지

`web-service`는 v2 어댑터(`local_stt_provider=v2`)를 통해 이 상주 워커와 연동됩니다. 저장소 최상위의 `.\setup.bat`(대화형 `2 로컬 GPU v2 [권장]` 또는 `.\setup.bat -Mode v2`)을 실행하면 웹 환경·본 추론 환경·모델 자산·`v2` 프로필 연결을 한 번에 준비할 수 있으며, 이미 수동 준비한 경우에는 `web-service\setup.bat -Mode v2`로 연결할 수 있습니다. 상세 경계는 [웹 연결 경계](docs/web-integration.md)와 [루트 README](../README.md)를 따른다.

본 프로젝트 코드는 **2026-2 캡스톤디자인 5조 학술·과제 제출용(All Rights Reserved)**으로 작성되었으며, 팀의 사전 허가 없는 무단 재배포를 허용하지 않는다. 모델의 원본 라이선스 및 출처 고지는 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)에 보존했다.
