"""Plan the exact ranges of a CLOVA request on the original and clip timelines."""

from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass

from .clova import CLOVA_MAX_CLIP_MS, CLOVA_UNIT_MS, ClovaTarget, estimated_clova_units
from .transcript_v2 import V2Region

MODES = ("individual", "continuous", "concatenated")


@dataclass(frozen=True)
class ClipPiece:
    segment_id: str | None  # None denotes retained gap audio.
    start_ms: int
    end_ms: int
    clip_start_ms: int

    @property
    def clip_end_ms(self) -> int:
        return self.clip_start_ms + self.end_ms - self.start_ms


@dataclass(frozen=True)
class BatchClip:
    pieces: tuple[ClipPiece, ...]

    @property
    def duration_ms(self) -> int:
        return self.pieces[-1].clip_end_ms

    @property
    def estimated_units(self) -> int:
        return estimated_clova_units(self.duration_ms)

    def source_range(self, start_ms: int, end_ms: int) -> tuple[str, int, int] | None:
        """Map a nonempty [start, end) to one segment, or return None if ambiguous."""
        if not 0 <= start_ms < end_ms <= self.duration_ms:
            raise ValueError("클립 시각 범위를 확인하세요.")
        for p in self.pieces:
            if p.clip_start_ms <= start_ms and end_ms <= p.clip_end_ms and p.segment_id is not None:
                offset = p.start_ms - p.clip_start_ms
                return p.segment_id, start_ms + offset, end_ms + offset
        return None


def plan_clips(
    mode: str,
    segment_ids: Sequence[str],
    targets: Sequence[ClovaTarget],
    vad_regions: Sequence[V2Region],
    *,
    max_gap_ms: int = 1000,
    max_clip_ms: int = CLOVA_MAX_CLIP_MS,
) -> list[BatchClip]:
    if mode not in MODES:
        raise ValueError("지원하지 않는 전송 방식입니다.")
    if max_gap_ms < 0 or max_clip_ms < CLOVA_UNIT_MS:
        raise ValueError("묶음 간격은 0 이상, 묶음 길이 상한은 15초 이상이어야 합니다.")
    if any(t.duration_ms > max_clip_ms for t in targets):
        raise ValueError("선택한 단일 구간이 요청 길이 상한을 초과합니다.")
    selected = {t.segment_id: t for t in targets}
    if len(selected) != len(targets) or len(set(segment_ids)) != len(segment_ids):
        raise ValueError("구간 ID가 중복됐습니다.")
    if selected.keys() - set(segment_ids):
        raise ValueError("선택한 구간이 원본 전사에 없습니다.")

    # V2Document validates VAD order. No VAD evidence means no positive silence gap
    # may be included in a continuous clip.
    vad_ends = [r.end_sec for r in vad_regions]

    def contains_speech(start_ms: int, end_ms: int) -> bool:
        i = bisect_right(vad_ends, start_ms / 1000)
        return i < len(vad_regions) and vad_regions[i].start_sec < end_ms / 1000

    groups: list[list[ClipPiece]] = []
    previous = None
    for segment_id in segment_ids:
        current = selected.get(segment_id)
        if current is None:
            previous = None
            continue
        position = 0
        if previous is not None and mode != "individual":
            gap = current.start_ms - previous.end_ms
            retained = gap if mode == "continuous" else 0
            clip_end = groups[-1][-1].clip_end_ms
            if (
                0 <= gap <= max_gap_ms
                and clip_end + retained + current.duration_ms <= max_clip_ms
                and (
                    not retained
                    or (vad_regions and not contains_speech(previous.end_ms, current.start_ms))
                )
            ):
                if retained:
                    groups[-1].append(ClipPiece(None, previous.end_ms, current.start_ms, clip_end))
                position = clip_end + retained
        if position == 0:
            groups.append([])
        groups[-1].append(ClipPiece(segment_id, current.start_ms, current.end_ms, position))
        previous = current
    return [BatchClip(tuple(pieces)) for pieces in groups]
