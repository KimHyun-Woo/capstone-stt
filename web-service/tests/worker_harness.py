"""Test-only blocking pipeline for process termination and lock tests."""

import sys
import time
from pathlib import Path

from stt_service.adapters.engines.mock import MockPipeline
from stt_service.config import RuntimeConfig
from stt_service.worker import Worker


class BlockingPipeline(MockPipeline):
    def process(self, context):
        marker, release = map(Path, sys.argv[1:3])
        marker.write_text(str(context.job_id), encoding="utf-8")
        while not release.exists():
            time.sleep(0.05)
        return super().process(context)


if __name__ == "__main__":
    Worker(RuntimeConfig.from_env(), pipeline=BlockingPipeline()).run()
