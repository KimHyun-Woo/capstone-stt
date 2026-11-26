"""Operator-owned execution profile; never accepted through an upload/settings API."""

import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class EngineProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    command: tuple[str, ...] = Field(min_length=1)
    working_directory: Path
    environment: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: float = Field(default=3600, gt=0, le=86400, allow_inf_nan=False)
    max_stdout_bytes: int = Field(default=32 * 1024**2, ge=1024, le=256 * 1024**2)
    max_duration_ms: int = Field(gt=0, le=43_200_000)
    normalization_timeout_seconds: float = Field(default=300, gt=0, le=3600, allow_inf_nan=False)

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


class V1EngineConfig(EngineProfile):
    language: Literal["ko", "en", "auto"] = "ko"

    @property
    def provider(self) -> str:
        return "v1"


class V2EngineConfig(EngineProfile):
    """Pinned server profile for the two-path, persistent STTP worker.

    Explicit code/asset revisions participate in the job fingerprint. The
    operator verifies these when preparing the separate inference environment.
    """

    provider: Literal["v2"] = "v2"
    language: Literal["ko"] = "ko"
    package_version: str = Field(default="0.2.0rc2", min_length=1)
    model_version: str = Field(default="whisper-large-v3-turbo", min_length=1)
    code_revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    assets_revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    max_result_bytes: int = Field(default=32 * 1024**2, ge=1024, le=256 * 1024**2)
    shutdown_timeout_seconds: float = Field(default=30, gt=0, le=60, allow_inf_nan=False)


class ResidentEngineConfig(V1EngineConfig):
    """The operator's process profile, not fields sent to transcription_pipeline."""

    protocol: Literal["transcription-worker-v1"] = "transcription-worker-v1"
    language: Literal["ko"] = "ko"
    max_response_bytes: int = Field(default=65536, ge=1024, le=256 * 1024)
    shutdown_timeout_seconds: float = Field(default=5, gt=0, le=60, allow_inf_nan=False)
    # Inherited max_stdout_bytes bounds the result JSON file for this protocol.

    @property
    def provider(self) -> str:
        return "resident"


EngineConfig = V1EngineConfig | ResidentEngineConfig | V2EngineConfig


def load_engine_config(body: bytes) -> EngineConfig:
    value = json.loads(body)
    if not isinstance(value, dict):
        raise ValueError("Engine profile must be an object")
    if value.get("provider") == "v2":
        return V2EngineConfig.model_validate(value)
    if value.get("protocol") == "transcription-worker-v1":
        return ResidentEngineConfig.model_validate(value)
    return V1EngineConfig.model_validate(value)


def load_engine_profile(raw: bytes) -> EngineConfig:
    return load_engine_config(raw)


def engine_provider(profile: EngineConfig | None) -> str | None:
    return profile.provider if profile is not None else None
