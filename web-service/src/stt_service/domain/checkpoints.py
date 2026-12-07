"""Worker-scoped durable stage outputs, independent of inference providers."""

from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Literal

CheckpointStage = Literal[
    "normalized_audio",
    "v2_output",
    "local_baseline",
    "llm_batch",
    "audio_plan",
    "audio_piece",
    "audio_split",
    "clova_plan",
    "clova_attempt",
    "clova_result",
    "final_candidate",
]


class CheckpointStorageError(RuntimeError):
    """Do not convert persistence failures into an optional LLM failure."""


_writer: ContextVar = ContextVar("checkpoint_writer", default=None)


@contextmanager
def checkpoint_scope(writer):
    token = _writer.set(writer)
    try:
        yield
    finally:
        _writer.reset(token)


def checkpoint(stage: CheckpointStage, unit_id: str, data: dict | Path, **metadata):
    writer = _writer.get()
    if writer is not None:
        return writer(stage, unit_id, data, metadata)


def saved_audio() -> Path | None:
    writer = _writer.get()
    return writer.normalized if writer is not None else None


def saved_audio_sha256() -> str | None:
    writer = _writer.get()
    return writer.normalized_sha256 if writer is not None else None


def checkpoint_active() -> bool:
    return _writer.get() is not None


def reserve_output(additional_bytes: int):
    """Check worker-owned space before a bounded decoder output or reused copy."""
    writer = _writer.get()
    if writer is not None:
        writer.ensure_capacity(additional_bytes)
