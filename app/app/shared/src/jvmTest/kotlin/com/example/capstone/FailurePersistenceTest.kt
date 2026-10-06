package com.example.capstone

import com.example.capstone.application.*
import com.example.capstone.data.mock.*
import com.example.capstone.data.persistence.*
import com.example.capstone.domain.model.*
import com.example.capstone.domain.repository.PipelineFailureRepository
import com.example.capstone.domain.service.*
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.*
import java.nio.file.Files
import kotlin.test.*

class FailurePersistenceTest {
    private val info = FailureInfo("MODEL_UNAVAILABLE", "모델이 없습니다.", false)

    @Test fun transcriptionFailureSurvivesRestartWithoutFabricatingOrOverwritingATranscript() = runTest {
        withTempDirectory { root ->
            val repo = SnapshotJsonTranscriptRepository(root.resolve("transcripts"))
            val errors = JsonPipelineFailureRepository(root.resolve("errors"))
            val before = ProcessAudioUseCase(MockTranscriptionService(0), MockCorrectionService(0),
                MockTranscriptMergeService(0), repo)(TranscriptionRequest("old", MockAudio.asset)).toList().last().snapshot!!
            val thrown = ServiceException(info, requestId = "request-b")
            val useCase = ProcessAudioUseCase(TranscriptionService { throw thrown }, MockCorrectionService(0),
                MockTranscriptMergeService(0), repo, errors)
            assertSame(thrown, assertFailsWith<ServiceException> { useCase(TranscriptionRequest("failed", MockAudio.asset)).toList() })
            val restarted = JsonPipelineFailureRepository(root.resolve("errors"))
            assertEquals(PipelineFailure("failed", MockAudio.asset, PipelineOperation.TRANSCRIBE, info, "request-b"), restarted.latest())
            assertNull(repo.find("failed"))
            assertEquals(before, repo.latest())
            assertTrue(Files.readString(root.resolve("errors/latest.json")).contains("\"retryable\": false"))
            restarted.clear()
            assertNull(restarted.latest())
        }
    }

    @Test fun wholeCorrectionFailurePreservesRawDiagnosticsInEveryTargetAndCompletesOriginalMerge() = runTest {
        withTempDirectory { root ->
            val repo = SnapshotJsonTranscriptRepository(root.resolve("transcripts"))
            val errors = JsonPipelineFailureRepository(root.resolve("errors"))
            val useCase = ProcessAudioUseCase(MockTranscriptionService(0),
                CorrectionService { throw ServiceException(info, requestId = "request-c") },
                MockTranscriptMergeService(0), repo, errors)
            val saved = useCase(TranscriptionRequest("c-fail", MockAudio.asset)).toList().last().snapshot!!
            assertEquals(listOf(info, info), saved.correctionFailures.map { it.errorInfo })
            assertEquals(saved.transcript.segments.map { it.originalText }, saved.merged!!.segments.map { it.text })
            assertEquals(saved, SnapshotJsonTranscriptRepository(root.resolve("transcripts")).latest())
            val failure = JsonPipelineFailureRepository(root.resolve("errors")).latest()!!
            assertEquals(PipelineOperation.CORRECT, failure.operation)
            assertEquals(info, failure.error)
            assertEquals("request-c", failure.requestId)
        }
    }

    @Test fun structuredSegmentFailuresAndOriginalConfirmationRoundTripInStorageVersion12() = runTest {
        withTempDirectory { root ->
            val repo = SnapshotJsonTranscriptRepository(root)
            val correction = CorrectionService { request ->
                request.targets.map { CorrectionOutcome.Failed(it.segment.id, "추론 실패", "INFERENCE_FAILED", true) }
            }
            val initial = ProcessAudioUseCase(MockTranscriptionService(0), correction,
                MockTranscriptMergeService(0), repo)(TranscriptionRequest("segments", MockAudio.asset)).toList().last().snapshot!!
            val saved = ReviewSegmentUseCase(MockTranscriptMergeService(0), repo)("segments", "s-2", null)
            assertEquals(initial.correctionFailures, saved.correctionFailures)
            assertEquals(saved, SnapshotJsonTranscriptRepository(root).latest())
            assertTrue(Files.readString(root.resolve("segments.json")).contains("\"schema_version\": \"1.2\""))
            assertEquals(true, saved.correctionFailures.first().retryable)
            assertNull(saved.selections.single().candidateId)
        }
    }

    @Test fun legacyMessageOnlyErrorsInVersions10And11RemainUnknownRatherThanFalse() = runTest {
        withTempDirectory { root ->
            val repo = SnapshotJsonTranscriptRepository(root)
            val correction = CorrectionService { request -> request.targets.map { CorrectionOutcome.Failed(it.segment.id, "과거 오류") } }
            val initial = ProcessAudioUseCase(MockTranscriptionService(0), correction,
                MockTranscriptMergeService(0), repo)(TranscriptionRequest("legacy", MockAudio.asset)).toList().last().snapshot!!
            fun stripNewFields() {
                val path = root.resolve("legacy.json")
                val document = Json.parseToJsonElement(Files.readString(path)).jsonObject
                val failures = document.getValue("failures").jsonArray.map {
                    JsonObject(it.jsonObject.filterKeys { key -> key != "code" && key != "retryable" })
                }
                Files.writeString(path, JsonObject(document + ("failures" to JsonArray(failures))).toString())
            }
            stripNewFields()
            assertEquals(initial, SnapshotJsonTranscriptRepository(root).latest())
            val confirmed = ReviewSegmentUseCase(MockTranscriptMergeService(0), repo)("legacy", "s-2", null)
            stripNewFields()
            val restored = SnapshotJsonTranscriptRepository(root).latest()!!
            assertEquals(confirmed, restored)
            assertTrue(restored.correctionFailures.all { it.code == null && it.retryable == null && it.message == "과거 오류" })
        }
    }

    @Test fun failedReviewKeepsPreviousResultAndStoresWholeMergeError() = runTest {
        val repo = InMemoryTranscriptRepository()
        val errors = InMemoryPipelineFailureRepository()
        val before = ProcessAudioUseCase(MockTranscriptionService(0), MockCorrectionService(0),
            MockTranscriptMergeService(0), repo)(TranscriptionRequest("review-fail", MockAudio.asset)).toList().last().snapshot!!
        val error = ServiceException(FailureInfo("MERGE_FAILED", "병합 실패", true), requestId = "request-merge")
        val review = ReviewSegmentUseCase(TranscriptMergeService { throw error }, repo, errors)
        assertSame(error, assertFailsWith<ServiceException> { review("review-fail", "s-2", null) })
        assertEquals(before, repo.latest())
        assertEquals(error.errorInfo, errors.latest()!!.error)
        assertEquals(PipelineOperation.MERGE, errors.latest()!!.operation)
        ReviewSegmentUseCase(MockTranscriptMergeService(0), repo, errors)("review-fail", "s-2", null)
        assertNull(errors.latest())
    }

    @Test fun cancellationIsNotRecordedAndNewRunClearsPreviousWholeError() = runTest {
        val repo = InMemoryTranscriptRepository()
        val errors = InMemoryPipelineFailureRepository()
        errors.save(PipelineFailure("old-failure", MockAudio.asset, PipelineOperation.TRANSCRIBE, info))
        val cancelled = ProcessAudioUseCase(TranscriptionService { throw CancellationException() },
            MockCorrectionService(0), MockTranscriptMergeService(0), repo, errors)
        assertFailsWith<CancellationException> { cancelled(TranscriptionRequest("cancelled", MockAudio.asset)).toList() }
        assertNull(errors.latest())
        assertNull(repo.find("cancelled"))
    }

    @Test fun diagnosticStorageFailureDoesNotMaskTheOriginalServiceError() = runTest {
        val broken = object : PipelineFailureRepository {
            override suspend fun save(failure: PipelineFailure): Unit = error("오류 저장 실패")
            override suspend fun latest(): PipelineFailure? = null
            override suspend fun clear() {}
        }
        val original = ServiceException(info)
        val useCase = ProcessAudioUseCase(TranscriptionService { throw original }, MockCorrectionService(0),
            MockTranscriptMergeService(0), InMemoryTranscriptRepository(), broken)
        val caught = assertFailsWith<ServiceException> { useCase(TranscriptionRequest("failed", MockAudio.asset)).toList() }
        assertSame(original, caught)
        assertEquals("오류 저장 실패", caught.suppressedExceptions.single().message)
    }

    @Test fun corruptOrUnsupportedWholeErrorFileIsReportedAndNotOverwrittenDuringRead() = runTest {
        withTempDirectory { root ->
            val errors = JsonPipelineFailureRepository(root)
            errors.save(PipelineFailure("failed", MockAudio.asset, PipelineOperation.MERGE, info))
            val path = root.resolve("latest.json")
            val future = Files.readString(path).replace("\"1.0\"", "\"99.0\"")
            Files.writeString(path, future)
            assertFailsWith<IllegalArgumentException> { errors.latest() }
            assertEquals(future, Files.readString(path))
            Files.writeString(path, "{corrupt")
            assertFails { errors.latest() }
            assertEquals("{corrupt", Files.readString(path))
        }
    }
}
