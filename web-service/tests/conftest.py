import io
import wave
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from stt_service.config import RuntimeConfig
from stt_service.domain.models import MediaInfo, MediaInspection
from stt_service.main import create_app


class StubInspector:
    def inspect(self, _path: Path, _extension: str) -> MediaInspection:
        return MediaInspection(media=MediaInfo(format_name="wav", duration_ms=1000))


@pytest.fixture
def config(tmp_path):
    return RuntimeConfig(data_dir=tmp_path / "data", max_file_bytes=8192)


@pytest.fixture
def app(config):
    return create_app(config, StubInspector())


@pytest.fixture
def client(app):
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


def wave_bytes(seconds=0.1) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(bytes(int(16000 * seconds) * 2))
    return buffer.getvalue()
