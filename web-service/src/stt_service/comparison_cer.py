"""Generate paired CER evidence offline for one saved result and UTF-8 reference."""

import argparse
import hashlib
import os
import tempfile
from pathlib import Path

from stt_service.application.comparison import CerEvidence
from stt_service.domain.results import PipelineResult
from stt_service.hybrid_eval import normalize


def exact_edit_distance(a: str, b: str) -> int:
    """Exact Levenshtein distance via Myers' bit-parallel algorithm."""
    if len(a) < len(b):
        a, b = b, a
    if not b:
        return len(a)
    start = 0
    end_a, end_b = len(a), len(b)
    while start < end_b and a[start] == b[start]:
        start += 1
    while end_b > start and a[end_a - 1] == b[end_b - 1]:
        end_a -= 1
        end_b -= 1
    a, b = a[start:end_a], b[start:end_b]
    m = len(b)
    if not m:
        return len(a)
    peq: dict[str, int] = {}
    for index, ch in enumerate(b):
        peq[ch] = peq.get(ch, 0) | (1 << index)
    mask = (1 << m) - 1
    high_bit = 1 << (m - 1)
    pv = mask
    mv = 0
    score = m
    for ch in a:
        eq = peq.get(ch, 0)
        xv = eq | mv
        xh = ((((eq & pv) + pv) ^ pv) | eq) & mask
        ph = mv | (~(xh | pv) & mask)
        mh = pv & xh
        if ph & high_bit:
            score += 1
        elif mh & high_bit:
            score -= 1
        ph = ((ph << 1) | 1) & mask
        mh = (mh << 1) & mask
        pv = mh | (~(xv | ph) & mask)
        mv = ph & xv
    return score


def build_report(result_path: Path, reference: Path) -> CerEvidence:
    raw = result_path.read_bytes()
    result = PipelineResult.model_validate_json(raw)
    ref_bytes = reference.read_bytes()
    ref = normalize(ref_bytes.decode("utf-8-sig"))
    local = "".join(normalize(s.local_text) for s in result.segments)
    final = "".join(normalize(s.text) for s in result.segments)
    return CerEvidence(
        job_id=result.job_id,
        result_sha256=hashlib.sha256(raw).hexdigest(),
        reference_sha256=hashlib.sha256(ref_bytes).hexdigest(),
        rule="alnum-lower-whole-transcript-v2",
        reference_chars=len(ref),
        local_errors=exact_edit_distance(local, ref),
        final_errors=exact_edit_distance(final, ref),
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
