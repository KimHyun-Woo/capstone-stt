"""Review a fixed synthetic-text Vertex test; sending requires an explicit CLI flag."""

import argparse
import json
import sys
from pathlib import Path
from uuid import uuid4

from stt_service.adapters.engines.vertex import VertexRiskAssessor
from stt_service.domain.llm import VertexRiskConfig
from stt_service.domain.models import ServiceError
from stt_service.windows_config import atomic_json

TEST_TEXT = "내일 회의는 오후 두 시에 시작합니다."


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Vertex synthetic text connection check (plan only by default)"
    )
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--allow-billable-request", action="store_true")
    args = parser.parse_args(argv)
    try:
        profile = VertexRiskConfig.model_validate_json(args.config.read_bytes())
        profile = profile.model_copy(
            update={
                "max_requests_per_job": 1,
                "max_output_tokens": min(profile.max_output_tokens, 512),
            }
        )
        plan = {
            "project_id": profile.project_id,
            "location": profile.location,
            "model": profile.model,
            "text": TEST_TEXT,
            "max_requests": 1,
            "max_output_tokens": profile.max_output_tokens,
            "credit_eligibility": "not_verified",
            "sending": args.allow_billable_request,
        }
        print(json.dumps(plan, ensure_ascii=False, indent=2), flush=True)
        if not args.allow_billable_request:
            return 0
        journal = args.config.parent / "vertex-check-usage.json"
        result = VertexRiskAssessor(profile).assess(
            uuid4(),
            [
                {
                    "segment_id": "check-1",
                    "local_text": TEST_TEXT,
                    "confidence": None,
                    "context_before": None,
                    "context_after": None,
                }
            ],
            on_usage=lambda usage: atomic_json(journal, usage.model_dump(mode="json")),
        )
        print(
            json.dumps(
                {"connection": "ok", "usage": result.run.external_usage.model_dump(mode="json")},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    except ServiceError as exc:
        print(f"{exc.info.code}: {exc.info.message}", file=sys.stderr)
        return 1
    except (OSError, ValueError):
        print("Vertex 설정 또는 사용 기록 파일을 확인해 주세요.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
