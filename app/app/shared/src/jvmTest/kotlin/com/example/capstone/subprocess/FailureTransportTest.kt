package com.example.capstone.subprocess

import com.example.capstone.data.subprocess.*
import com.example.capstone.domain.model.*
import com.example.capstone.domain.service.*
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.*
import kotlin.test.*

class FailureTransportTest {
    @Test fun wholeOperationErrorsKeepRawFieldsForEveryOperationAndBooleanValue() = runTest {
        for (operation in listOf("transcribe", "correct", "merge")) {
            for (retryable in listOf(true, false)) {
                val error = assertFailsWith<ProtocolException> {
                    client(buildJsonObject { put("code", "MODEL_UNAVAILABLE"); put("message", "모델이 없습니다."); put("retryable", retryable) })
                        .execute(operation, "test-transcript", buildJsonObject {})
                }
                assertEquals(ProtocolFailure.REMOTE_ERROR, error.failure)
                assertEquals(FailureInfo("MODEL_UNAVAILABLE", "모델이 없습니다.", retryable), error.errorInfo)
                assertEquals("fixed-request", error.requestId)
            }
        }
    }

    @Test fun segmentErrorsKeepCodeMessageAndBothRetryFlags() = runTest {
        for (retryable in listOf(true, false)) {
            val error = buildJsonObject { put("code", "INFERENCE_FAILED"); put("message", "추론 실패"); put("retryable", retryable) }
            val service = SubprocessCorrectionService(client(error, segment = true))
            val outcome = service.correct(request()).single() as CorrectionOutcome.Failed
            assertEquals("s-1", outcome.segmentId)
            assertEquals("INFERENCE_FAILED", outcome.code)
            assertEquals("추론 실패", outcome.message)
            assertEquals(retryable, outcome.retryable)
        }
    }

    @Test fun missingNullAndNonBooleanRetryFlagsAreRejectedForWholeAndSegmentErrors() = runTest {
        val malformed = listOf<JsonElement?>(null, JsonNull, JsonPrimitive("true"), JsonPrimitive(1))
        for (retry in malformed) {
            val error = buildJsonObject {
                put("code", "INFERENCE_FAILED"); put("message", "추론 실패")
                if (retry != null) put("retryable", retry)
            }
            assertFailsWith<ProtocolException> { client(error).execute("correct", "t", buildJsonObject {}) }
            assertFailsWith<ProtocolException> { SubprocessCorrectionService(client(error, segment = true)).correct(request()) }
        }
    }

    private fun request() = CorrectionRequest("t", listOf(CorrectionTarget(
        Segment("s-1", 0, 1000, "원문", null, ReviewDecision(true)))))

    private fun client(error: JsonObject, segment: Boolean = false): JsonSubprocessClient {
        val runner = ProcessRunner { _, text ->
            val request = Json.parseToJsonElement(text).jsonObject
            val response = buildJsonObject {
                listOf("schema_version", "request_id", "transcript_id", "operation").forEach { put(it, request.getValue(it)) }
                if (segment) {
                    put("status", "success")
                    put("producer", buildJsonObject { put("model_version", "c-v1"); put("config_version", "config-v1") })
                    put("payload", buildJsonObject { put("outcomes", buildJsonArray {
                        add(buildJsonObject { put("segment_id", "s-1"); put("status", "failed"); put("error", error) })
                    }) })
                } else {
                    put("status", "error"); put("error", error)
                }
            }
            ProcessResult(0, response.toString(), "", false)
        }
        return JsonSubprocessClient(ProcessCommand(listOf("fixture")), runner, newRequestId = { "fixed-request" })
    }
}
