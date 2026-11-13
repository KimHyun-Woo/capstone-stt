"""Reject malformed final Mock output before publication; no real mapping policy."""

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_worker import LongInspector

from stt_service.adapters.engines.mock import MockPipeline
from stt_service.domain.models import ExecutionSettings
from stt_service.main import create_app
from stt_service.worker import Worker


class MalformedPipeline(MockPipeline):
    def __init__(self, defect):
        super().__init__()
        self.defect = defect

    def process(self, context):
        if self.defect == "over_budget":
            return super().process(
                context.model_copy(update={"settings": ExecutionSettings(budget_ratio=1)})
            )
        result = super().process(context)
        if self.defect == "foreign_job":
            result.job_id = uuid4()
        elif self.defect == "wrong_revision":
            result.settings_revision += 1
        elif self.defect == "duplicate_segment":
            result.segments[1].segment_id = result.segments[0].segment_id
        elif self.defect == "overlap":
            result.segments[1].start_ms -= 1
        elif self.defect == "missing_timeline":
            result.windows[0].timeline = []
        elif self.defect == "unknown_target":
            result.windows[0].target_segment_ids = ["not-in-the-local-transcript"]
        elif self.defect == "duplicate_target":
            result.windows.append(
                result.windows[0].model_copy(update={"window_id": "duplicate-target"})
            )
        elif self.defect == "shifted_time":
            result.windows[0].timeline[0].source_start_ms += 1
        elif self.defect == "altered_original":
            result.segments[0].original_text = "changed original"
        elif self.defect == "missing_segments":
            result.segments = []
        else:
            raise AssertionError(self.defect)
        return result


@pytest.mark.parametrize(
    "defect",
    [
        "foreign_job",
        "wrong_revision",
        "duplicate_segment",
        "overlap",
        "missing_timeline",
        "unknown_target",
        "duplicate_target",
        "shifted_time",
        "altered_original",
        "missing_segments",
        "over_budget",
    ],
)
def test_malformed_final_result_cannot_be_published(config, defect):
    with TestClient(create_app(config, LongInspector()), base_url="http://127.0.0.1") as client:
        location = client.post("/v1/jobs", files={"file": ("fixture.wav", b"fixture")}).headers[
            "location"
        ]
        with Worker(config, pipeline=MalformedPipeline(defect)) as worker:
            assert worker.run_once()
        job = client.get(location).json()
        assert job["outcome"] == "failure" and job["error"]["code"] == "MERGE_FAILED"
        for suffix in ("/transcript", "/segments", "/transcript?format=txt"):
            response = client.get(location + suffix)
            assert response.status_code == 409 and response.json()["error"]["code"] == "JOB_FAILED"
        folder = config.data_dir / "jobs" / job["job_id"]
        assert not (folder / "result.json").exists()
        assert not (folder / "result.txt").exists()
