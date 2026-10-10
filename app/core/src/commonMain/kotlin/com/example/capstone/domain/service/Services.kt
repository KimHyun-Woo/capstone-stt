package com.example.capstone.domain.service

import com.example.capstone.domain.model.*

data class TranscriptionRequest(val transcriptId: String, val audio: AudioAsset)

fun interface TranscriptionService {
    /** B returns confidence and review decisions with the immutable original segments. */
    suspend fun transcribe(request: TranscriptionRequest): Transcript
}

/** Context always references B's immutable original text, never correction candidates. */
data class SegmentContext(val segmentId: String, val text: String)

data class CorrectionTarget(
    val segment: Segment,
    val contextBefore: List<SegmentContext> = emptyList(),
    val contextAfter: List<SegmentContext> = emptyList(),
)

data class CorrectionRequest(
    val transcriptId: String,
    val targets: List<CorrectionTarget>,
    val terms: List<String> = emptyList(),
)

sealed interface CorrectionOutcome {
    val segmentId: String

    data class Corrected(
        override val segmentId: String,
        val candidates: List<CorrectionCandidate>,
    ) : CorrectionOutcome

    data class Unchanged(override val segmentId: String) : CorrectionOutcome
    data class Failed(
        override val segmentId: String,
        val message: String,
        val code: String? = null,
        val retryable: Boolean? = null,
    ) : CorrectionOutcome
}

fun interface CorrectionService {
    suspend fun correct(request: CorrectionRequest): List<CorrectionOutcome>
}

data class MergeRequest(
    val transcript: Transcript,
    val candidates: List<CorrectionCandidate>,
    val selections: List<SegmentSelection>,
)

fun interface TranscriptMergeService {
    /** B's boundary; unselected/failed segments must retain their original text. */
    suspend fun merge(request: MergeRequest): MergedTranscript
}
