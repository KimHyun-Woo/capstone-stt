# STT 변환 모듈 (임시문서)

입력된 오디오를 바탕으로 단어별 신뢰도가 포함된 전사 결과를 생성한다.\
신뢰도와 결합된 결과는 llm 보정의 힌트와 외부 STT 재전사 결정에 활용된다.

### 책임
- 오디오(wav) -> 텍스트 + 신뢰도

### 입력
- 오디오 (wav)

### 출력
- Json 파일명
    - (stdout)

- Json 파일 
    - %temp%/stt_[해쉬].json

### Json 출력 형식
```
{
    "metadata": {
        "model": "openai/whisper-large-v3-turbo",
        "language": "ko",
         "sample_rate": 16000,
        "duration_seconds": 30.0,
        "max_segment_seconds": 15
    },
    "segments": [
        {
            "id": 0,
            "start": 0.0,
            "end": 15.0,
            "text": "안녕하세요.",
            "nll": 0.12,
            "words": [
                {
                    "text": "안녕하세요.",
                    "nll": 0.12,
                    "token_count": 3
                }
            ]
        },
        {
            "id": 1,
            "start": 15.0,
            "end": 30.0,
            "text": "확인해주세요.",
            "nll": 0.78,
            "words": [
                {
                "text": "확인해주세요.",
                "nll": 0.78,
                "token_count": 4
                }
            ]
        }
    ]
}
```
