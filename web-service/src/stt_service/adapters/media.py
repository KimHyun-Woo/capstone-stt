import json
import subprocess
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

from stt_service.config import RuntimeConfig
from stt_service.domain.models import ErrorInfo, MediaInfo, MediaInspection, ServiceError


class FFprobeInspector:
    def __init__(self, config: RuntimeConfig):
        self.config = config

    def inspect(self, path: Path, extension: str) -> MediaInspection:
        # Pin the demuxer: an uploaded playlist must not open URLs or other files.
        demuxer = {".wav": "wav", ".flac": "flac", ".mp3": "mp3", ".aac": "aac", ".m4a": "mov"}
        command = [
            self.config.ffprobe,
            "-v",
            "error",
            "-protocol_whitelist",
            "file",
            "-probesize",
            "5000000",
            "-analyzeduration",
            "5000000",
            "-f",
            demuxer[extension],
            "-show_entries",
            "format=format_name,duration:stream=codec_type,codec_name,duration",
            "-of",
            "json",
            str(path),
        ]
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                timeout=self.config.probe_timeout_seconds,
                creationflags=subprocess.CREATE_NO_WINDOW
                if hasattr(subprocess, "CREATE_NO_WINDOW")
                else 0,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ServiceError(
                "MEDIA_TOOL_UNAVAILABLE", "미디어 검사 도구를 실행할 수 없습니다.", True
            ) from exc
        if result.returncode:
            return self._failure("CORRUPT_AUDIO", "음성 헤더나 스트림을 해석할 수 없습니다.")
        try:
            data = json.loads(result.stdout)
            streams = [s for s in data.get("streams", []) if s.get("codec_type") == "audio"]
            if not streams:
                return self._failure("UNSUPPORTED_AUDIO", "지원하는 음성 스트림이 없습니다.")
            codec = streams[0].get("codec_name")
            if extension in (".m4a", ".aac") and codec != "aac":
                return self._failure("UNSUPPORTED_AUDIO", "AAC 코덱의 AAC·M4A만 지원합니다.")
            raw_duration = data.get("format", {}).get("duration", streams[0].get("duration"))
            duration_ms = None
            if raw_duration not in (None, "N/A"):
                seconds = Decimal(str(raw_duration))
                if seconds.is_finite():
                    duration_ms = int((seconds * 1000).to_integral_value(rounding=ROUND_HALF_UP))
                    if duration_ms <= 0:
                        return self._failure("EMPTY_AUDIO", "재생 가능한 음성 길이가 없습니다.")
            return MediaInspection(
                media=MediaInfo(
                    format_name=data.get("format", {}).get("format_name", extension[1:]),
                    duration_ms=duration_ms,
                )
            )
        except (ValueError, TypeError, KeyError, InvalidOperation) as exc:
            raise ServiceError(
                "MEDIA_TOOL_UNAVAILABLE", "미디어 검사 응답을 해석할 수 없습니다."
            ) from exc

    @staticmethod
    def _failure(code: str, message: str) -> MediaInspection:
        return MediaInspection(error=ErrorInfo(code=code, message=message, retryable=False))
