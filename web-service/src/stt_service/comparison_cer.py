"""Generate paired CER evidence offline for one saved result and UTF-8 reference."""
import argparse
import hashlib
import os
import tempfile
from pathlib import Path

from stt_service.application.comparison import CerEvidence
from stt_service.domain.results import PipelineResult
from stt_service.hybrid_eval import edit_distance, normalize, split_reference


def build_report(result_path: Path, reference: Path) -> CerEvidence:
    raw = result_path.read_bytes()
    result = PipelineResult.model_validate_json(raw)
    ref_bytes = reference.read_bytes()
    ref = normalize(ref_bytes.decode("utf-8-sig"))
    local = [normalize(s.local_text) for s in result.segments]
    final = [normalize(s.text) for s in result.segments]
    pieces = split_reference(ref, local)
    def errors(texts):
        if not texts:
            return len(ref)
        return sum(edit_distance(text, part) for text, part in zip(texts, pieces, strict=True))
    return CerEvidence(
        job_id=result.job_id, result_sha256=hashlib.sha256(raw).hexdigest(),
        reference_sha256=hashlib.sha256(ref_bytes).hexdigest(),
        rule="alnum-lower-local-alignment-v1", reference_chars=len(ref),
        local_errors=errors(local), final_errors=errors(final),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("result", type=Path)
    parser.add_argument("reference", type=Path)
    args = parser.parse_args()
    report = build_report(args.result, args.reference)
    target = args.result.with_name("comparison-cer.json")
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
        name = Path(tmp.name)
    try:
        name.write_text(report.model_dump_json(indent=2), encoding="utf-8")
        os.replace(name, target)
    finally:
        name.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
