"""Persist immutable artifacts before advertising a completed stage."""

import hashlib
import json

from stt_service.adapters.db.models import CheckpointRow
from stt_service.domain.checkpoints import CheckpointStorageError
from stt_service.domain.models import utc_now


class CheckpointWriter:
    def __init__(self, store, files, job, worker_id):
        self.store, self.files, self.job, self.worker_id = store, files, job, worker_id
        self.normalized = None
        self.normalized_sha256 = None

    def ensure_capacity(self, additional_bytes):
        try:
            if self.files.capacity_check:
                self.files.capacity_check(self.job.job_id, additional_bytes)
        except Exception as exc:
            raise CheckpointStorageError("음성 처리 공간을 확보하지 못했습니다.") from exc

    def __call__(self, stage, unit_id, data, metadata):
        try:
            artifact = self.files.write_checkpoint(self.job.job_id, data)
            manifest = {
                "schema_version": "web-checkpoint-0.1",
                "input_sha256": self.job.sha256,
                "settings_sha256": hashlib.sha256(
                    self.job.settings_snapshot_json.encode("utf-8")
                ).hexdigest(),
                "metadata": metadata,
            }
            row = CheckpointRow(
                job_id=self.job.job_id,
                stage=stage,
                unit_id=unit_id,
                relative_path=artifact.relative_path,
                sha256=artifact.sha256,
                size_bytes=artifact.size_bytes,
                manifest_json=json.dumps(manifest, sort_keys=True, ensure_ascii=False),
                created_at=utc_now(),
            )
            self.store.record_checkpoint(row, self.worker_id)
            if stage == "normalized_audio":
                self.normalized_sha256 = artifact.sha256
                self.normalized = self.files.resolve(self.job.job_id, artifact.relative_path)
        except Exception as exc:
            # A DB commit may be ambiguous: retain the immutable artifact for diagnosis.
            raise CheckpointStorageError("단계 결과를 저장하지 못했습니다.") from exc
