"""Operator-owned execution profile; never accepted through an upload/settings API."""

import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class V1EngineConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    command: tuple[str, ...] = Field(min_length=1)
    working_directory: Path
    environment: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: float = Field(default=3600, gt=0, le=86400, allow_inf_nan=False)
    max_stdout_bytes: int = Field(default=32 * 1024**2, ge=1024, le=256 * 1024**2)
    max_duration_ms: int = Field(gt=0, le=43_200_000)
    normalization_timeout_seconds: float = Field(default=300, gt=0, le=3600, allow_inf_nan=False)
    language: Literal["ko", "en", "auto"] = "ko"

    @model_validator(mode="after")
    def validate_paths(self):
        if not Path(self.command[0]).is_absolute() or not self.working_directory.is_absolute():
            raise ValueError("Engine executable and working_directory must be absolute paths")
        if any(not part or "\0" in part for part in self.command):
            raise ValueError("Invalid command argument")
        return self

    @property
    def fingerprint(self) -> str:
        value = json.dumps(
            self.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        return hashlib.sha256(value).hexdigest()


class ResidentEngineConfig(V1EngineConfig):
    """The operator's process profile, not fields sent to transcription_pipeline."""

    protocol: Literal["transcription-worker-v1"] = "transcription-worker-v1"
    language: Literal["ko"] = "ko"
    max_response_bytes: int = Field(default=65536, ge=1024, le=256 * 1024)
    shutdown_timeout_seconds: float = Field(default=5, gt=0, le=60, allow_inf_nan=False)
    # Inherited max_stdout_bytes bounds the result JSON file for this protocol.


def load_engine_profile(raw: bytes) -> V1EngineConfig | ResidentEngineConfig:
    value = json.loads(raw)
    if isinstance(value, dict) and value.get("protocol") == "transcription-worker-v1":
        return ResidentEngineConfig.model_validate(value)
    return V1EngineConfig.model_validate(value)


def engine_provider(profile: V1EngineConfig | None) -> str | None:
    return "resident" if isinstance(profile, ResidentEngineConfig) else "v1" if profile else None
