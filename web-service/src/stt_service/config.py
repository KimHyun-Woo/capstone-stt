import os
from dataclasses import dataclass
from pathlib import Path

from stt_service.domain.llm import OllamaRiskConfig, VertexRiskConfig
from stt_service.domain.local_engine import V1EngineConfig

DEFAULT_MAX_DURATION_MS = 180 * 60 * 1000


@dataclass(frozen=True)
class RuntimeConfig:
    data_dir: Path
    ffprobe: str = "ffprobe"
    max_file_bytes: int = 8 * 1024**3
    max_duration_ms: int = DEFAULT_MAX_DURATION_MS
    probe_timeout_seconds: float = 15
    chunk_bytes: int = 64 * 1024
    multipart_overhead_bytes: int = 64 * 1024
    ffmpeg: str = "ffmpeg"
    local_engine: V1EngineConfig | None = None
    local_llm: OllamaRiskConfig | None = None
    vertex_llm: VertexRiskConfig | None = None

    @property
    def llm_profiles(self) -> dict:
        profiles = {"ollama": self.local_llm} if self.local_llm else {}
        if self.vertex_llm and self.vertex_llm.allow_text_export:
            profiles["vertex_gemini"] = self.vertex_llm
        return profiles

    @property
    def llm_revisions(self) -> dict[str, str]:
        return {name: profile.fingerprint for name, profile in self.llm_profiles.items()}

    @classmethod
    def from_env(cls) -> "RuntimeConfig":
        data_dir = Path(os.environ.get("STT_DATA_DIR", "var")).resolve()
        local_probe = data_dir / "tools" / "ffprobe.exe"
        probe = os.environ.get("STT_FFPROBE") or (
            str(local_probe) if local_probe.is_file() else "ffprobe"
        )
        local_ffmpeg = data_dir / "tools" / "ffmpeg.exe"
        ffmpeg = os.environ.get("STT_FFMPEG") or (
            str(local_ffmpeg) if local_ffmpeg.is_file() else "ffmpeg"
        )
        profile = os.environ.get("STT_LOCAL_ENGINE_CONFIG")
        engine = V1EngineConfig.model_validate_json(Path(profile).read_bytes()) if profile else None
        llm_path = Path(os.environ.get("STT_LLM_CONFIG", str(data_dir / "llm.json")))
        llm = (
            OllamaRiskConfig.model_validate_json(llm_path.read_bytes())
            if llm_path.is_file()
            else None
        )
        if os.environ.get("STT_LLM_CONFIG") and not llm_path.is_file():
            raise ValueError("STT_LLM_CONFIG file missing")
        vertex_path = Path(os.environ.get("STT_VERTEX_CONFIG", str(data_dir / "vertex.json")))
        vertex = (
            VertexRiskConfig.model_validate_json(vertex_path.read_bytes())
            if vertex_path.is_file()
            else None
        )
        if os.environ.get("STT_VERTEX_CONFIG") and not vertex_path.is_file():
            raise ValueError("STT_VERTEX_CONFIG file missing")
        return cls(
            data_dir=data_dir,
            ffprobe=probe,
            ffmpeg=ffmpeg,
            local_engine=engine,
            local_llm=llm,
            vertex_llm=vertex,
        )

    def prepare(self) -> None:
        for name in ("uploads", "jobs", "runtime"):
            (self.data_dir / name).mkdir(parents=True, exist_ok=True)
