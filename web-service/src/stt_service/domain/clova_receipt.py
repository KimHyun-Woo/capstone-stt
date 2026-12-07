"""Durable CLOVA request outcome, projected onto the selected source segments."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .clova import ClovaAttempt, ClovaWindow
from .clova_mapping import Recognition, assign_response
from .models import ErrorInfo
from .timing import measure_clova


class ClovaReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal["clova-receipt-v1"] = "clova-receipt-v1"
    state: Literal["received", "failed", "unconfirmed", "not_sent", "mapping_failed"]
    attempt: ClovaAttempt | None = None
    http_status: int | None = Field(default=None, ge=100, le=599)
    recognition: Recognition | None = None
    error: ErrorInfo | None = None

    @model_validator(mode="after")
    def validate_outcome(self):
        if (self.attempt is not None) != (self.state in {"received", "failed", "unconfirmed"}):
            raise ValueError("Attempt differs from receipt state")
        if (self.http_status is not None) != (self.state in {"received", "failed"}):
            raise ValueError("Invalid receipt status")
        if self.state == "received":
            if self.recognition is None or self.error or not 200 <= self.http_status < 300:
                raise ValueError("Invalid recognition receipt")
        elif self.recognition is not None or self.error is None:
            raise ValueError("Missing failure reason")
        return self

    @classmethod
    def unconfirmed(cls, attempt):
        return cls(
            state="unconfirmed",
            attempt=attempt,
            error=ErrorInfo(
                code="CLOVA_UNCONFIRMED",
                message="CLOVA 응답을 확인하지 못했습니다. 같은 구간은 다시 전송하지 않습니다.",
                retryable=False,
            ),
        )

    def project(self, clip, targets):
        assigned = (
            measure_clova("assign_response", assign_response, clip, self.recognition)
            if self.recognition
            else {}
        )
        for target in targets:
            state, error, replacement = self.state, self.error, None
            if self.recognition:
                item = assigned[target.segment_id]
                state, replacement = item.state, item.replacement
                if state == "mapping_failed":
                    error = ErrorInfo(
                        code="CLOVA_MAPPING_FAILED",
                        message="응답 문구가 구간 경계를 넘어 로컬 원문을 유지했습니다."
                        if item.reason == "crosses_boundary"
                        else "응답 시각을 원본 구간과 맞출 수 없어 로컬 원문을 유지했습니다.",
                        retryable=False,
                    )
            yield ClovaWindow(
                target=target,
                request_id=targets[0].window_id,
                state=state,
                attempt=self.attempt,
                http_status=self.http_status,
                error=error,
                retranscribed_text=replacement.strip() if replacement else None,
            )


def read_clova_result(value):
    if value.get("version") == "clova-receipt-v1":
        return ClovaReceipt.model_validate(value)
    return ClovaWindow.model_validate(value)
