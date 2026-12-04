import math
import os
from dataclasses import dataclass
from pathlib import Path

from stt_service.adapters.engines.recorded_review import load_recorded_reviewer
from stt_service.domain.audio_review import AudioReviewer, AudioReviewProfile
from stt_service.domain.llm import OllamaRiskConfig, VertexRiskConfig
from stt_service.domain.local_engine import EngineConfig, load_engine_config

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
    local_engine: EngineConfig | None = None
    local_llm: OllamaRiskConfig | None = None
    vertex_llm: VertexRiskConfig | None = None
    clova_job_ready: bool = False
    max_pending_jobs: int = 10
    max_concurrent_uploads: int = 2
    max_stored_bytes: int = 64 * 1024**3
    min_free_disk_bytes: int = 1024**3
    upload_idle_timeout_seconds: float = 60
    audio_reviewer: AudioReviewer | None = None
    live_audio_profile: AudioReviewProfile | None = None

    def __post_init__(self):
        if (
            isinstance(self.upload_idle_timeout_seconds, bool)
            or not math.isfinite(self.upload_idle_timeout_seconds)
            or self.upload_idle_timeout_seconds <= 0
        ):
            raise ValueError("Invalid server limit: upload_idle_timeout_seconds")
        for name in (
            "max_pending_jobs",
            "max_concurrent_uploads",
            "max_stored_bytes",
            "min_free_disk_bytes",
        ):
            value = getattr(self, name)
            if type(value) is not int or value < (0 if name == "min_free_disk_bytes" else 1):
                raise ValueError(f"Invalid server limit: {name}")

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
        engine = load_engine_config(Path(profile).read_bytes()) if profile else None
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
        recorded_review = os.environ.get("STT_AUDIO_REVIEW_FIXTURE")
        return cls(
            data_dir=data_dir,
            audio_reviewer=load_recorded_reviewer(Path(recorded_review)) if recorded_review else None,
            ffprobe=probe,
            ffmpeg=ffmpeg,
            local_engine=engine,
            local_llm=llm,
            vertex_llm=vertex,
            max_pending_jobs=int(os.environ.get("STT_MAX_PENDING_JOBS", "10")),
            max_concurrent_uploads=int(os.environ.get("STT_MAX_CONCURRENT_UPLOADS", "2")),
            max_stored_bytes=int(os.environ.get("STT_MAX_STORED_BYTES", str(64 * 1024**3))),
            min_free_disk_bytes=int(os.environ.get("STT_MIN_FREE_DISK_BYTES", str(1024**3))),
            upload_idle_timeout_seconds=float(
                os.environ.get("STT_UPLOAD_IDLE_TIMEOUT_SECONDS", "60")
            ),
        )

    def prepare(self) -> None:
        for name in ("uploads", "jobs", "runtime"):
            (self.data_dir / name).mkdir(parents=True, exist_ok=True)
