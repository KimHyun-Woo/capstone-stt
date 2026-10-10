package com.example.capstone.subprocess

import com.example.capstone.data.subprocess.*
import com.example.capstone.domain.model.*
import com.example.capstone.domain.service.*
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.*
import kotlin.test.*

class CorrectionPayloadTest {
    private val segment = Segment(
        "s-2", 4200, 8300, "패팻 소자의 특성을 설명합니다.",
        Confidence(0.51, "stt_score"), ReviewDecision(true, listOf("low_confidence")),
    )

    @Test fun emitsTeamTargetsContextAndTermsContractWithOriginalMetadata() = runTest {
        val request = CorrectionRequest(
            "tr-001",
            listOf(CorrectionTarget(segment,
                listOf(SegmentContext("s-1", "오늘은 차세대 메모리 소자에 대해 알아보겠습니다.")),
                listOf(SegmentContext("s-3", "이 소자의 동작 특성을 측정해 보겠습니다.")))),
            listOf("FeFET", "RRAM", "FinFET"),
        )
        val sent = invokeAndCapture(request)
        assertEquals("1.0", sent.getValue("schema_version").jsonPrimitive.content)
        assertEquals("request-001", sent.getValue("request_id").jsonPrimitive.content)
        assertEquals("tr-001", sent.getValue("transcript_id").jsonPrimitive.content)
        assertEquals("correct", sent.getValue("operation").jsonPrimitive.content)
        val expected = Json.parseToJsonElement("""
            {
              "terms": ["FeFET", "RRAM", "FinFET"],
              "targets": [{
                "segment": {
                  "segment_id": "s-2", "start_ms": 4200, "end_ms": 8300,
                  "original_text": "패팻 소자의 특성을 설명합니다.",
                  "confidence": {"value": 0.51, "kind": "stt_score"},
                  "review": {"required": true, "reasons": ["low_confidence"]}
                },
                "context_before": [{"segment_id": "s-1", "text": "오늘은 차세대 메모리 소자에 대해 알아보겠습니다."}],
                "context_after": [{"segment_id": "s-3", "text": "이 소자의 동작 특성을 측정해 보겠습니다."}]
              }]
            }
        """.trimIndent())
        assertEquals(expected, sent.getValue("payload"))
    }

    @Test fun emptyContextsAndVocabularyAreExplicitArraysWithNullConfidence() = runTest {
        val sent = invokeAndCapture(CorrectionRequest("tr-empty",
            listOf(CorrectionTarget(segment.copy(confidence = null)))))
        val payload = sent.getValue("payload").jsonObject
        assertEquals(setOf("targets", "terms"), payload.keys)
        assertEquals(JsonArray(emptyList()), payload.getValue("terms"))
        val target = payload.getValue("targets").jsonArray.single().jsonObject
        assertEquals(JsonArray(emptyList()), target.getValue("context_before"))
        assertEquals(JsonArray(emptyList()), target.getValue("context_after"))
        assertEquals(JsonNull, target.getValue("segment").jsonObject.getValue("confidence"))
    }

    private suspend fun invokeAndCapture(request: CorrectionRequest): JsonObject {
        var captured: JsonObject? = null
        val runner = ProcessRunner { _, text ->
            val sent = Json.parseToJsonElement(text).jsonObject
            captured = sent
            val response = buildJsonObject {
                listOf("schema_version", "request_id", "transcript_id", "operation").forEach { put(it, sent.getValue(it)) }
                put("status", "success")
                put("producer", buildJsonObject { put("model_version", "test-c"); put("config_version", "test-config") })
                put("payload", buildJsonObject { put("outcomes", buildJsonArray {
                    request.targets.forEach { target ->
                        add(buildJsonObject { put("segment_id", target.segment.id); put("status", "unchanged") })
                    }
                }) })
            }
            ProcessResult(0, response.toString(), "", false)
        }
        val service = SubprocessCorrectionService(
            JsonSubprocessClient(ProcessCommand(listOf("fixture")), runner, newRequestId = { "request-001" }))
        assertEquals(request.targets.map { CorrectionOutcome.Unchanged(it.segment.id) }, service.correct(request))
        return assertNotNull(captured)
    }
}
