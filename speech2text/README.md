# STT

Whisper turbo로 WAV를 전사하고 구간·단어별 NLL을 출력합니다. 선택적으로 일부 단어의 완성된 대체 후보를 제공합니다. 원문과 NLL은 후보로 변경하지 않습니다.

## 설치와 실행

Python 3.13 가상환경에서 `speech2text` 폴더를 기준으로 실행합니다. beam 3의 raw 확률 추출은 `transformers==5.17.0`에 맞춰져 있으므로 의존성 버전을 유지합니다.

```powershell
python -m pip install -r requirements.txt
python main.py input.wav --language ko
python main.py input.wav --language ko --word-top-n 3
python main.py input.wav --model D:\models\whisper-large-v3-turbo
```

- `--language`: `ko`, `en`, `auto`(기본값). 처음 감지한 언어를 파일 전체에 유지합니다.
- `--model`: 모델 이름 또는 로컬 경로. 기본값 `openai/whisper-large-v3-turbo`. 원격 모델은 최초 실행 시 내려받으며 로컬 경로는 해당 폴더의 모델을 사용합니다.
- `--word-top-n`: 원문을 포함한 최대 후보 수. 1~10, 기본값 1. 1이면 후보를 탐색하지 않습니다.
- CUDA가 있으면 GPU, 없으면 CPU에서 float32·eager attention·beam 3으로 실행합니다. 이전 구간의 텍스트를 prompt로 사용하지 않습니다.
- 성공하면 UTF-8 JSON 객체 하나를 stdout에 출력하고 로그는 stderr로 보냅니다. 실패하면 stderr에 오류를 기록하고 0이 아닌 종료 코드로 종료합니다. 부분 JSON은 출력하지 않습니다.

GPU를 사용하려면 CUDA를 지원하는 PyTorch가 필요합니다. CUDA 12.8 wheel 설치 예시:

```powershell
python -m pip install --upgrade torch==2.11.0 --index-url https://download.pytorch.org/whl/cu128
```

## JSON 출력

아래는 후보를 탐색한 단어와 탐색하지 않은 단어가 함께 있는 예시입니다. 수치는 형식 설명용입니다.

```json
{
  "metadata": {
    "model": "openai/whisper-large-v3-turbo",
    "language": "ko",
    "sample_rate": 16000,
    "duration_seconds": 3.2,
    "max_segment_seconds": 15,
    "word_top_n": 3
  },
  "text": "왕자의 이야기를 들어보세요.",
  "segments": [
    {
      "id": 0,
      "start": 0.0,
      "end": 3.2,
      "text": "왕자의 이야기를 들어보세요.",
      "nll": 0.55,
      "low_confidence": true,
      "words": [
        {
          "nll": 0.8,
          "token_count": 2,
          "top_n": [
            { "text": "왕자의", "completion_mass": 0.16 },
            { "text": "왕좌의", "completion_mass": 0.22 },
            { "text": "왕자", "completion_mass": 0.04 }
          ]
        },
        {
          "nll": 0.2,
          "token_count": 2,
          "top_n": [
            { "text": "이야기를", "completion_mass": null }
          ]
        },
        {
          "nll": 0.6,
          "token_count": 4,
          "top_n": [
            { "text": "들어보세요.", "completion_mass": 0.07 },
            { "text": "들어보셔요.", "completion_mass": 0.02 }
          ]
        }
      ]
    }
  ]
}
```

- `metadata.model`은 실행에 사용한 모델 이름 또는 로컬 경로입니다. `auto`에서 전체 입력이 디지털 무음이면 `metadata.language`는 `null`입니다.
- `start`, `end`는 원본 WAV 기준 초 단위입니다. mono·16 kHz로 변환하고 VAD 경계를 이용해 최대 15초로 분할합니다. 원본 시간축에 겹침·누락이 없으며 VAD로 음성을 삭제하지 않습니다.
- `words`는 공백 단위로 나눈 한국어 어절 또는 영어 단어입니다. 문장부호·숫자 표기를 보존하고 단어별 시간은 출력하지 않습니다.
- 단어 `nll`은 원문 단어의 UTF-8 바이트 범위와 겹치는 텍스트 토큰의 raw 확률에 대한 평균 `-ln(p)`입니다. `token_count`는 그 토큰 수입니다. Prefix·EOS 등 특수 토큰과 공백 전용 토큰은 제외합니다.
- 구간 `nll`은 단어에 기여한 토큰을 한 번씩만 집계한 평균입니다. 단어 NLL의 단순 평균이 아닙니다. NLL은 높을수록 불확실성이 크며 오류 확률이 아닙니다.
- `low_confidence`는 전사가 있는 구간 중 NLL이 높은 `ceil(N/2)`개에 표시합니다. 동률이면 앞선 구간을 선택합니다. 파일 내부의 상대 순위이며 오류 확률 50%를 뜻하지 않습니다.
- 빈 전사는 `text: ""`, `words: []`, `nll: null`, `low_confidence: false`입니다. 전체 `text`는 비어 있지 않은 구간 텍스트를 시간순으로 공백 하나로 연결합니다.

## 제한적 대체 후보

`--word-top-n`이 2 이상이면 각 구간에서 탐색 가능한 단어 중 원래 NLL이 높은 단어를 최대 2개 선택합니다. 동률이면 앞선 단어를 우선합니다. 원문 단어의 기여 토큰은 최대 24개로 제한하고, 이미 선택한 단어와 토큰을 공유하는 단어는 건너뜁니다. 발음거리로 후보를 평가하거나 탐색 대상을 제한하지 않습니다. 탐색은 단계별 raw top-30, beam 8, 최대 24토큰으로 제한하고 원문 경로를 유지합니다.

- 모든 단어의 `top_n`은 최소 1개이며 **첫 번째는 항상 원문**입니다.
- `top_n[1:]`만 `completion_mass` 내림차순이며 동점은 텍스트 순입니다. 원문과 같은 텍스트 또는 중복된 대체 후보는 제외합니다.
- 탐색하지 않은 단어는 원문 하나와 `completion_mass: null`을 반환합니다. `null`은 미계산이며 0점이 아닙니다. 기본값 1에서는 모든 단어가 이 형식입니다.
- 탐색한 단어는 원문을 포함해 계산된 후보만 반환합니다. 완성된 대체 후보가 없으면 숫자 점수를 가진 원문 하나만 반환합니다. 후보 수는 요청한 수보다 적을 수 있습니다.
- 숫자 `completion_mass`는 동일한 원문 prefix를 조건으로 해당 단어와 종료 경계를 생성하는, 탐색에서 계산한 경로의 raw 확률 질량 합입니다. 0~1의 유한수이며 후보끼리 재정규화하지 않습니다. 제한된 탐색의 점수로, 정답 확률이 아닙니다.
- 탐색 실패나 확률 계산 오류를 `null`로 숨기지 않습니다. 탐색한 원문의 점수를 얻지 못하면 오류로 종료합니다. 단어·구간 NLL은 원래 전사의 값을 유지합니다.

## 검증과 범위

```powershell
python -m unittest -v test_stt
```

핵심 검증은 raw NLL과 beam 경로, 한국어 UTF-8·영어 단어 대응, 후보 확률·원문 우선 순서, 15초 분할, 저신뢰 구간 선택입니다. 구간 `text.split()`은 각 단어의 `top_n[0].text` 목록과 일치합니다.

`speech2text` 단독 CLI의 출력 계약입니다. 앱 subprocess 출력으로 변환하는 기능은 포함하지 않습니다.
