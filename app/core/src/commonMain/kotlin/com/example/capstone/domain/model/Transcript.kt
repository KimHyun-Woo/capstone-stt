package com.example.capstone.domain.model

/** Opaque platform-owned reference. Core never interprets it as a filesystem path. */
data class FileRef(val value: String) {
    init { require(value.isNotBlank()) }
}

data class AudioAsset(
    val id: String,
    val file: FileRef,
    val displayName: String,
    val sizeBytes: Long? = null,
    val sha256: String? = null,
    val durationMs: Long? = null,
) {
    init {
        require(id.isNotBlank() && displayName.isNotBlank())
        require(sizeBytes == null || sizeBytes > 0)
        require(durationMs == null || durationMs > 0)
    }
}

data class ReviewDecision(val required: Boolean, val reasons: List<String> = emptyList())

data class Confidence(val value: Double, val kind: String) {
    init {
        require(value.isFinite())
        require(kind.isNotBlank())
    }
}

/** Original STT output: corrections are stored separately, never copied into this model. */
data class Segment(
    val id: String,
    val startMs: Long,
    val endMs: Long,
    val originalText: String,
    val confidence: Confidence?,
    val reviewDecision: ReviewDecision,
) {
    init {
        require(id.isNotBlank())
        require(startMs >= 0 && endMs > startMs)
    }
}

data class Transcript(
    val id: String,
    val audio: AudioAsset,
    val segments: List<Segment>,
    val modelVersion: String,
) {
    init {
        require(id.isNotBlank())
        require(segments.map { it.id }.distinct().size == segments.size)
        require(segments.zipWithNext().all { (a, b) -> a.startMs <= b.startMs })
    }
}

enum class CandidateSource { LOCAL_LLM, CLOUD_STT, USER }

data class CorrectionCandidate(
    val id: String,
    val segmentId: String,
    val text: String,
    val source: CandidateSource,
    val modelVersion: String,
)

enum class SelectionOrigin { AUTOMATIC, USER }

data class SegmentSelection(
    val segmentId: String,
    /** null means the user explicitly confirmed the original text. */
    val candidateId: String?,
    val origin: SelectionOrigin,
)

data class CorrectionFailure(
    val segmentId: String,
    val message: String,
    val code: String? = null,
    val retryable: Boolean? = null,
) {
    val errorInfo: FailureInfo get() = FailureInfo(code, message, retryable)
}

data class MergedSegment(val segmentId: String, val text: String)

/** B owns the ordering/formatting of this derived result. */
data class MergedTranscript(val segments: List<MergedSegment>, val text: String)

data class TranscriptSnapshot(
    val transcript: Transcript,
    val candidates: List<CorrectionCandidate> = emptyList(),
    val selections: List<SegmentSelection> = emptyList(),
    val correctionFailures: List<CorrectionFailure> = emptyList(),
    val merged: MergedTranscript? = null,
)
