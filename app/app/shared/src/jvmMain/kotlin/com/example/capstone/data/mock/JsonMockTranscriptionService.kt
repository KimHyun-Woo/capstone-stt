package com.example.capstone.data.mock

import com.example.capstone.domain.model.*
import com.example.capstone.domain.service.TranscriptionRequest
import com.example.capstone.domain.service.TranscriptionService
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json

/** Editable Desktop fixture; does not transcribe the selected audio. */
class JsonMockTranscriptionService(private val delayMs: Long = 900) : TranscriptionService {
    override suspend fun transcribe(request: TranscriptionRequest): Transcript {
        delay(delayMs)
        val fixture = withContext(Dispatchers.IO) {
            val input = checkNotNull(javaClass.getResourceAsStream("/mock/scroll-transcript.json")) {
                "Mock 전사 JSON을 찾을 수 없습니다."
            }
            input.bufferedReader(Charsets.UTF_8).use { Json.decodeFromString<MockTranscriptData>(it.readText()) }
        }
        require(fixture.schemaVersion == "1.0") { "지원하지 않는 Mock JSON 버전입니다." }
        require(fixture.modelVersion.isNotBlank()) { "Mock 모델 버전이 비어 있습니다." }
        return Transcript(request.transcriptId, request.audio, fixture.segments.map { segment ->
            Segment(segment.id, segment.startMs, segment.endMs, segment.text,
                segment.confidence?.let { Confidence(it.value, it.kind) },
                ReviewDecision(segment.review.required, segment.review.reasons))
        }, fixture.modelVersion)
    }
}

@Serializable private data class MockTranscriptData(
    @SerialName("schema_version") val schemaVersion: String,
    @SerialName("model_version") val modelVersion: String,
    val segments: List<MockSegmentData>,
)
@Serializable private data class MockSegmentData(
    @SerialName("segment_id") val id: String,
    @SerialName("start_ms") val startMs: Long,
    @SerialName("end_ms") val endMs: Long,
    @SerialName("original_text") val text: String,
    val confidence: MockConfidenceData?,
    val review: MockReviewData,
)
@Serializable private data class MockConfidenceData(val value: Double, val kind: String)
@Serializable private data class MockReviewData(val required: Boolean, val reasons: List<String> = emptyList())
