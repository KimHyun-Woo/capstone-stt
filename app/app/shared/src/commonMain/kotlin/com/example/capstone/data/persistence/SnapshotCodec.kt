package com.example.capstone.data.persistence

import com.example.capstone.domain.model.*
import kotlinx.serialization.Serializable
import kotlinx.serialization.SerialName
import kotlinx.serialization.json.Json

/** Storage schema only. B/C transport has a separate protocol and version. */
internal object SnapshotCodec {
    private val json = Json { prettyPrint = true; encodeDefaults = true; ignoreUnknownKeys = true }

    fun encode(snapshot: TranscriptSnapshot): String {
        snapshot.validate()
        return json.encodeToString(SnapshotDocument.from(snapshot))
    }

    fun decode(text: String): TranscriptSnapshot {
        val document = json.decodeFromString<SnapshotDocument>(text)
        require(document.schemaVersion in setOf("1.0", "1.1", "1.2")) { "지원하지 않는 저장 버전: ${document.schemaVersion}" }
        require(document.schemaVersion != "1.0" || document.selections.all { it.candidateId != null }) {
            "원본 확정 선택에는 저장 버전 1.1이 필요합니다."
        }
        require(document.schemaVersion == "1.2" || document.failures.all { it.code == null && it.retryable == null }) {
            "구조화된 오류에는 저장 버전 1.2가 필요합니다."
        }
        return document.toDomain().also { it.validate() }
    }
}

@Serializable
private data class SnapshotDocument(
    @SerialName("schema_version") val schemaVersion: String,
    val transcript: TranscriptData,
    val candidates: List<CandidateData>,
    val selections: List<SelectionData>,
    val failures: List<FailureData>,
    val merged: MergeData?,
) {
    fun toDomain() = TranscriptSnapshot(
        transcript.toDomain(),
        candidates.map { CorrectionCandidate(it.id, it.segmentId, it.text, CandidateSource.valueOf(it.source), it.modelVersion) },
        selections.map { SegmentSelection(it.segmentId, it.candidateId, SelectionOrigin.valueOf(it.origin)) },
        failures.map { CorrectionFailure(it.segmentId, it.message, it.code, it.retryable) },
        merged?.let { MergedTranscript(it.segments.map { row -> MergedSegment(row.segmentId, row.text) }, it.text) },
    )

    companion object {
        fun from(value: TranscriptSnapshot) = SnapshotDocument(
            when {
                value.correctionFailures.any { it.code != null || it.retryable != null } -> "1.2"
                value.selections.any { it.candidateId == null } -> "1.1"
                else -> "1.0"
            }, TranscriptData.from(value.transcript),
            value.candidates.map { CandidateData(it.id, it.segmentId, it.text, it.source.name, it.modelVersion) },
            value.selections.map { SelectionData(it.segmentId, it.candidateId, it.origin.name) },
            value.correctionFailures.map { FailureData(it.segmentId, it.message, it.code, it.retryable) },
            value.merged?.let { MergeData(it.segments.map { row -> MergeRowData(row.segmentId, row.text) }, it.text) },
        )
    }
}

@Serializable
private data class TranscriptData(val id: String, val audio: AudioData, val segments: List<SegmentData>, val modelVersion: String) {
    fun toDomain() = Transcript(id, audio.toDomain(), segments.map { it.toDomain() }, modelVersion)
    companion object {
        fun from(value: Transcript) = TranscriptData(value.id, AudioData.from(value.audio), value.segments.map { SegmentData.from(it) }, value.modelVersion)
    }
}

@Serializable
private data class AudioData(
    val id: String, val fileRef: String, val displayName: String,
    val sizeBytes: Long?, val sha256: String?, val durationMs: Long?,
) {
    fun toDomain() = AudioAsset(id, FileRef(fileRef), displayName, sizeBytes, sha256, durationMs)
    companion object {
        fun from(value: AudioAsset) = AudioData(value.id, value.file.value, value.displayName, value.sizeBytes, value.sha256, value.durationMs)
    }
}

@Serializable
private data class SegmentData(
    val id: String, val startMs: Long, val endMs: Long, val originalText: String,
    val confidence: ConfidenceData?, val review: ReviewData,
) {
    fun toDomain() = Segment(id, startMs, endMs, originalText,
        confidence?.let { Confidence(it.value, it.kind) }, ReviewDecision(review.required, review.reasons))
    companion object {
        fun from(value: Segment) = SegmentData(value.id, value.startMs, value.endMs, value.originalText,
            value.confidence?.let { ConfidenceData(it.value, it.kind) },
            ReviewData(value.reviewDecision.required, value.reviewDecision.reasons))
    }
}

@Serializable private data class ConfidenceData(val value: Double, val kind: String)
@Serializable private data class ReviewData(val required: Boolean, val reasons: List<String>)
@Serializable private data class CandidateData(val id: String, val segmentId: String, val text: String, val source: String, val modelVersion: String)
@Serializable private data class SelectionData(val segmentId: String, val candidateId: String?, val origin: String)
@Serializable private data class FailureData(
    val segmentId: String, val message: String,
    val code: String? = null, val retryable: Boolean? = null,
)
@Serializable private data class MergeRowData(val segmentId: String, val text: String)
@Serializable private data class MergeData(val segments: List<MergeRowData>, val text: String)
