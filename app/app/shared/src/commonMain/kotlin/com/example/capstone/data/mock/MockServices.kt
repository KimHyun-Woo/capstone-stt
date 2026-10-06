package com.example.capstone.data.mock

import com.example.capstone.domain.model.*
import com.example.capstone.domain.service.*
import kotlinx.coroutines.delay

object MockAudio {
    val asset = AudioAsset("mock-audio", FileRef("mock://lecture"), "개인화 STT 강의 샘플.wav")
}

/** Fixture for B's complete STT response. No audio file is read. */
class MockTranscriptionService(private val delayMs: Long = 900) : TranscriptionService {
    override suspend fun transcribe(request: TranscriptionRequest): Transcript {
        delay(delayMs)
        return Transcript(request.transcriptId, request.audio, listOf(
            segment("s-1", 0, 4200, "오늘은 개인화 음성 인식 서비스를 살펴보겠습니다.", 0.96, false),
            segment("s-2", 4200, 8300, "패팻 소자의 특성을 설명합니다.", 0.51, true),
            segment("s-3", 8300, 12800, "참고 문서로 레이그 기반 교정을 수행합니다.", 0.63, true),
            segment("s-4", 12800, 16500, "검토가 끝나면 최종 전사 결과를 저장합니다.", 0.93, false),
        ), "mock-stt-v1")
    }

    private fun segment(id: String, start: Long, end: Long, text: String, confidence: Double, review: Boolean) =
        Segment(id, start, end, text, Confidence(confidence, "mock_normalized_score"),
            ReviewDecision(review, if (review) listOf("낮은 STT 신뢰도") else emptyList()))
}

class MockCorrectionService(
    private val delayMs: Long = 900,
    private val failingSegmentIds: Set<String> = emptySet(),
) : CorrectionService {
    override suspend fun correct(request: CorrectionRequest): List<CorrectionOutcome> {
        delay(delayMs)
        return request.targets.map { target ->
            val segment = target.segment
            if (segment.id in failingSegmentIds) {
                CorrectionOutcome.Failed(segment.id, "Mock 교정 실패")
            } else {
                val corrected = segment.originalText.replace("패팻", "FeFET").replace("레이그", "RAG")
                if (corrected == segment.originalText) CorrectionOutcome.Unchanged(segment.id)
                else CorrectionOutcome.Corrected(segment.id, listOf(CorrectionCandidate(
                    "${request.transcriptId}/${segment.id}/mock-llm-1", segment.id, corrected,
                    CandidateSource.LOCAL_LLM, "mock-correction-v1",
                )))
            }
        }
    }
}

/** Development substitute for B's merge implementation, behind its own contract. */
class MockTranscriptMergeService(private val delayMs: Long = 350) : TranscriptMergeService {
    override suspend fun merge(request: MergeRequest): MergedTranscript {
        delay(delayMs)
        TranscriptSnapshot(request.transcript, request.candidates, request.selections).validate()
        val candidates = request.candidates.associateBy { it.id }
        val selections = request.selections.associateBy { it.segmentId }
        require(candidates.size == request.candidates.size && selections.size == request.selections.size)
        val segmentIds = request.transcript.segments.map { it.id }.toSet()
        require(request.selections.all { it.segmentId in segmentIds })
        val segments = request.transcript.segments.map { segment ->
            val text = selections[segment.id]?.candidateId?.let { candidateId ->
                val candidate = candidates.getValue(candidateId)
                require(candidate.segmentId == segment.id)
                candidate.text
            } ?: segment.originalText
            MergedSegment(segment.id, text)
        }
        return MergedTranscript(segments, segments.joinToString(" ") { it.text })
    }
}
