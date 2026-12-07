# Windows GPU PC 검증 순서

> [!NOTE]
> 초기 `feature/web-service-mvp` + v1 어댑터(`speech2text/`, 현재 아카이브 브랜치 보관) 시절의 검증 절차 기록입니다. 현재 `main` 브랜치에서 실제 GPU 전사를 실행하려면 [`speech2text-v2/README.md`](../speech2text-v2/README.md)와 `web-service\setup.bat -Mode v2` 절차를 따릅니다.

대상은 `feature/web-service-mvp`의 웹 서비스·로컬 v1 어댑터입니다. 개발 PC의 Mock·합성 음성·추론 대역 시험과 **GPU PC의 실제 모델 검증을 구분**합니다. 아래 준비·설정 성공만으로 전사 품질이나 성능을 확인한 것은 아닙니다.

## 1. 브랜치 가져오기

```powershell
git clone --branch feature/web-service-mvp https://github.com/KimHyun-Woo/capstone-stt.git
cd capstone-stt\web-service
```

기존 clone은 변경을 확인하고 해당 브랜치에서 `git pull --ff-only`합니다. 기존 작업을 강제로 초기화하지 않습니다. 다른 PC의 가상환경·개인 설정·음성·모델·DB·전사 결과는 복사하지 않습니다.

## 2. 먼저 Mock 확인

이 폴더의 `setup.bat`에서 **1 Mock**을 고르고 `run.bat`를 실행합니다. 웹 Python·의존성·FFmpeg/ffprobe는 설치 도구가 준비합니다. 인터넷은 최초 설치에 필요합니다.

브라우저에서 짧은 WAV·M4A 제출 → `MOCK` 표시 → 완료 → TXT 저장 → `stop.bat` → 재실행 후 같은 작업 조회를 확인합니다. 이 단계는 모델·GPU를 사용하지 않으며 전사문은 가짜입니다. 명령 옵션과 문제 해결은 [웹 README](../web-service/README.md)를 따릅니다.

## 3. 추론 환경·모델 준비

- 기존 추론용 Python 3.13 실행 파일. `speech2text/requirements.txt`의 torch 2.11.0·Transformers 5.17.0 및 STT 의존성이 필요합니다. 웹 `.venv`에 추론 패키지를 함께 설치하지 않습니다.
- 해당 Python에서 CUDA를 사용할 수 있는 GPU·드라이버·PyTorch 환경.
- Transformers Whisper 로컬 모델 폴더. 설정·전처리 설정·가중치를 갖춰야 하며 GGUF 형식이 아닙니다.
- 시험에 사용할 발화가 있는 짧은 WAV·M4A. 개인 음성의 공유 여부는 별도로 판단합니다.

`setup.bat`를 다시 실행해 **2 로컬 GPU**를 선택하고 추론 Python·모델·팀 저장소 경로를 입력합니다. 팀 저장소 기본값은 보통 현재 폴더의 상위 경로입니다. 경로를 명령으로 전달할 수도 있습니다. 아래는 가짜 경로입니다.

```powershell
.\setup.bat -Mode local -NoPrompt -InferencePython 'C:\Path\To\Inference\python.exe' -ModelPath 'D:\Path\To\Whisper' -RepoRoot 'D:\Path\To\capstone-stt'
```

설치 도구는 package import·주요 버전·CUDA 인식과 모델 폴더 구조를 확인하고 `var/local-engine.json`·`launcher.json`을 만듭니다. **드라이버·torch·모델 다운로드나 가중치 로딩·실제 전사는 수행하지 않습니다.** `var/setup-result.json`의 GPU 확인 결과는 환경 확인 자료입니다.

기존 실험은 Python 3.13.13·torch 2.11.0+cu128·Transformers 5.17.0이었습니다. GPU PC가 같은 환경이라는 뜻은 아니므로 해당 PC의 실제 버전과 드라이버를 기록합니다. beam/NLL 추출은 Transformers 버전에 영향을 받으므로 임의의 최신 버전으로 바꾸지 않습니다.

## 4. 실제 전사 시험

`run.bat`를 실행하면 같은 profile이 API·워커에 적용되고 기본 제공사가 v1으로 설정됩니다. `LOCAL` 표시와 처리기 연결을 확인합니다. **처리기 연결은 모델 로딩 성공을 뜻하지 않습니다.**

발화가 있는 10~30초 WAV·M4A를 각각 제출합니다. 무음 통과만으로 음성 인식 품질을 판정하지 않습니다. 다음을 기록합니다.

| 확인할 것 | 남길 기록 |
| --- | --- |
| 환경 | 코드 커밋, Python·torch·CUDA·Transformers, GPU·드라이버, 모델·dtype |
| 기본 동작 | 작업 ID, LOCAL 표시, 완료/오류 코드, JSON·구간·TXT 본문 일치 |
| 내용 | 실제 발화와 원문 비교, 구간 시각·순서, NLL·review 보존 |
| 시간 | 파일 길이, 업로드·대기·정규화·모델 로딩을 포함한 전체 소요시간. 순수 추론 시간과 구분 |
| GPU | 실행 중 GPU 사용과 메모리 관측값. 전체 GPU 메모리와 작업별 최고치를 구분 |
| 영속성 | 종료·재실행 후 같은 작업·TXT 재조회 |

짧은 파일을 통과한 뒤 1~5분으로 늘립니다. 현재 v1은 작업마다 실행체·모델을 다시 올리므로 모델 로딩도 전체 소요시간에 포함됩니다. 30분 profile 한도·3600초 timeout은 성능 보장값이 아닙니다. 웹의 8 GiB·12시간 상한도 실측 통과로 해석하지 않습니다.

실행 도구를 종료하면 진행 중 작업도 중단됩니다. 다음 실행에서 `WORKER_INTERRUPTED`로 기록하고 자동 재실행하지 않습니다. 저장된 완료 결과와 대기 작업은 유지합니다. 대기 로컬 작업이 있으면 모드·profile 변경을 거절하므로 접수 당시 설정으로 작업을 먼저 마칩니다.

## 5. 결과 공유

개인 음성·원시 결과·로그는 `var/gpu-validation/` 같은 Git 제외 경로에 둡니다. 측정 조건·오류·시간·관측값의 요약만 선별해 공유하고 API 키·개인 경로가 섞이지 않았는지 확인합니다. 실제 시험하지 않은 품질·지연·VRAM·LLM·클라우드·LAN은 통과했다고 기록하지 않습니다.

로컬 결과는 현재 원문 전사만 제공합니다. 후보 교정·CLOVA 구간 재전사·병합 정책·실제 과금 검증은 후속 작업입니다. 실패 의미와 profile 계약은 [로컬 어댑터 안내](web-local-stt-adapter.md)를 참고합니다.
