package com.example.capstone.data.subprocess

import com.example.capstone.domain.model.*
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.encodeToJsonElement

internal inline fun <reified T> T.toPayload(): JsonObject = wireJson.encodeToJsonElement(this).jsonObject

@Serializable internal data class TranscribePayload(
    @SerialName("audio_path") val audioPath: String,
    @SerialName("audio_id") val audioId: String,
    val language: String = "ko",
)
@Serializable internal data class TranscriptPayload(val segments: List<SegmentData>)
@Serializable internal data class SegmentData(
    @SerialName("segment_id") val segmentId: String,
    @SerialName("start_ms") val startMs: Long,
    @SerialName("end_ms") val endMs: Long,
    @SerialName("original_text") val originalText: String,
    val confidence: ConfidenceData?, val review: ReviewData,
) {
    fun toDomain() = Segment(segmentId, startMs, endMs, originalText,
        confidence?.let { Confidence(it.value, it.kind) }, ReviewDecision(review.required, review.reasons))
}
@Serializable internal data class ConfidenceData(val value: Double, val kind: String)
@Serializable internal data class ReviewData(val required: Boolean, val reasons: List<String> = emptyList())
internal fun Segment.toWire() = SegmentData(id, startMs, endMs, originalText,
    confidence?.let { ConfidenceData(it.value, it.kind) }, ReviewData(reviewDecision.required, reviewDecision.reasons))

@Serializable internal data class CorrectPayload(
    val targets: List<CorrectionTargetData>,
    val terms: List<String>,
)
@Serializable internal data class CorrectionTargetData(
    val segment: SegmentData,
    @SerialName("context_before") val contextBefore: List<SegmentContextData>,
    @SerialName("context_after") val contextAfter: List<SegmentContextData>,
)
@Serializable internal data class SegmentContextData(
    @SerialName("segment_id") val segmentId: String,
    val text: String,
)
internal fun com.example.capstone.domain.service.CorrectionTarget.toWire() = CorrectionTargetData(
    segment.toWire(),
    contextBefore.map { SegmentContextData(it.segmentId, it.text) },
    contextAfter.map { SegmentContextData(it.segmentId, it.text) },
)
@Serializable internal data class CorrectionsPayload(val outcomes: List<OutcomeData>)
@Serializable internal data class OutcomeData(
    @SerialName("segment_id") val segmentId: String, val status: String,
    val candidates: List<CandidateData> = emptyList(), val error: RemoteError? = null,
) {
    fun toDomain(): com.example.capstone.domain.service.CorrectionOutcome {
        return when (status) {
            "corrected" -> {
                require(candidates.isNotEmpty() && error == null)
                com.example.capstone.domain.service.CorrectionOutcome.Corrected(segmentId, candidates.map { it.toDomain() })
            }
            "unchanged" -> {
                require(candidates.isEmpty() && error == null)
                com.example.capstone.domain.service.CorrectionOutcome.Unchanged(segmentId)
            }
            "failed" -> {
                require(candidates.isEmpty() && error != null && error.code.isNotBlank() && error.message.isNotBlank())
                com.example.capstone.domain.service.CorrectionOutcome.Failed(segmentId, error.message, error.code, error.retryable)
            }
            else -> error("알 수 없는 교정 상태: $status")
        }
    }
}
@Serializable internal data class CandidateData(
    @SerialName("candidate_id") val candidateId: String,
    @SerialName("segment_id") val segmentId: String,
    val text: String, val source: String,
    @SerialName("model_version") val modelVersion: String,
) {
    fun toDomain(): CorrectionCandidate {
        require(candidateId.isNotBlank() && modelVersion.isNotBlank())
        val origin = when (source) {
            "local_llm" -> CandidateSource.LOCAL_LLM
            "cloud_stt" -> CandidateSource.CLOUD_STT
            "user" -> CandidateSource.USER
            else -> error("알 수 없는 후보 출처: $source")
        }
        return CorrectionCandidate(candidateId, segmentId, text, origin, modelVersion)
    }
}
internal fun CorrectionCandidate.toWire() = CandidateData(id, segmentId, text, source.name.lowercase(), modelVersion)
@Serializable internal data class SelectionData(
    @SerialName("segment_id") val segmentId: String,
    @SerialName("candidate_id") val candidateId: String, val origin: String,
)
internal fun SegmentSelection.toWire() = SelectionData(segmentId, requireNotNull(candidateId), origin.name.lowercase())
@Serializable internal data class MergePayload(
    val segments: List<SegmentData>, val candidates: List<CandidateData>, val selections: List<SelectionData>,
)
@Serializable internal data class MergedPayload(val segments: List<MergedSegmentData>, val text: String)
@Serializable internal data class MergedSegmentData(@SerialName("segment_id") val segmentId: String, val text: String)
