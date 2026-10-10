package com.example.capstone

import com.example.capstone.application.ProcessAudioUseCase
import com.example.capstone.application.ProcessingStage
import com.example.capstone.data.mock.*
import com.example.capstone.data.persistence.InMemoryTranscriptRepository
import com.example.capstone.domain.model.*
import com.example.capstone.domain.service.*
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.flow.collect
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlin.test.*

@OptIn(ExperimentalCoroutinesApi::class)
class PipelineTest {
    private val request = TranscriptionRequest("test-transcript", MockAudio.asset)

    @Test
    fun onlyReviewTargetsAreCorrectedAndOriginalIsPreserved() = runTest {
        val repository = InMemoryTranscriptRepository()
        var receivedIds = emptyList<String>()
        val correction = CorrectionService {
            receivedIds = it.targets.map { target -> target.segment.id }
            MockCorrectionService(0).correct(it)
        }
        val updates = pipeline(repository, correction)(request).toList()
        val saved = assertNotNull(repository.find(request.transcriptId))
        assertEquals(listOf("s-2", "s-3"), receivedIds)
        assertEquals("패팻 소자의 특성을 설명합니다.", saved.transcript.segments[1].originalText)
        assertEquals("FeFET 소자의 특성을 설명합니다.", saved.merged!!.segments[1].text)
        assertEquals(2, saved.candidates.size)
        assertTrue(saved.selections.all { it.origin == SelectionOrigin.AUTOMATIC })
        assertEquals(ProcessingStage.COMPLETED, updates.last().stage)
    }

    @Test
    fun failedCorrectionUsesOriginalWhileOtherSegmentsComplete() = runTest {
        val repository = InMemoryTranscriptRepository()
        pipeline(repository, MockCorrectionService(0, setOf("s-2")))(request).toList()
        val saved = assertNotNull(repository.find(request.transcriptId))
        assertEquals(listOf("s-2"), saved.correctionFailures.map { it.segmentId })
        assertEquals(saved.transcript.segments[1].originalText, saved.merged!!.segments[1].text)
        assertEquals("참고 문서로 RAG 기반 교정을 수행합니다.", saved.merged!!.segments[2].text)
        assertEquals(1, saved.candidates.size)
    }

    @Test
    fun correctionProcessFailureStillProducesOriginalTranscript() = runTest {
        val repository = InMemoryTranscriptRepository()
        pipeline(repository, CorrectionService { error("모듈 실행 실패") })(request).toList()
        val saved = assertNotNull(repository.find(request.transcriptId))
        assertEquals(2, saved.correctionFailures.size)
        assertTrue(saved.candidates.isEmpty())
        assertEquals(saved.transcript.segments.map { it.originalText }, saved.merged!!.segments.map { it.text })
    }

    @Test
    fun unrelatedCorrectionResponseCannotAlterTheTranscript() = runTest {
        val repository = InMemoryTranscriptRepository()
        val correction = CorrectionService { listOf(CorrectionOutcome.Unchanged("unrelated-segment")) }
        pipeline(repository, correction)(request).toList()
        val saved = assertNotNull(repository.find(request.transcriptId))
        assertEquals(2, saved.correctionFailures.size)
        assertTrue(saved.selections.isEmpty())
        assertEquals(saved.transcript.segments.map { it.originalText }, saved.merged!!.segments.map { it.text })
    }

    @Test
    fun noReviewTargetsSkipsCorrection() = runTest {
        val repository = InMemoryTranscriptRepository()
        val transcription = TranscriptionService {
            val original = MockTranscriptionService(0).transcribe(it)
            original.copy(segments = original.segments.map { segment -> segment.copy(reviewDecision = ReviewDecision(false)) })
        }
        ProcessAudioUseCase(transcription, CorrectionService { fail("교정이 호출되면 안 됩니다.") },
            MockTranscriptMergeService(0), repository)(request).toList()
        assertNotNull(repository.find(request.transcriptId)?.merged)
    }

    @Test
    fun invalidMergePreservesStoredOriginalAndCandidates() = runTest {
        val repository = InMemoryTranscriptRepository()
        val useCase = ProcessAudioUseCase(MockTranscriptionService(0), MockCorrectionService(0),
            TranscriptMergeService { MergedTranscript(emptyList(), "잘못된 병합") }, repository)
        assertFailsWith<IllegalArgumentException> { useCase(request).toList() }
        val saved = assertNotNull(repository.find(request.transcriptId))
        assertEquals(4, saved.transcript.segments.size)
        assertEquals(2, saved.candidates.size)
        assertNull(saved.merged)
    }

    @Test
    fun cancellationDuringCorrectionKeepsOriginalWithoutCompletingMerge() = runTest {
        val repository = InMemoryTranscriptRepository()
        val job = launch { pipeline(repository, MockCorrectionService(10_000))(request).collect() }
        runCurrent()
        job.cancelAndJoin()
        val saved = assertNotNull(repository.find(request.transcriptId))
        assertEquals(4, saved.transcript.segments.size)
        assertTrue(saved.candidates.isEmpty())
        assertNull(saved.merged)
    }

    @Test
    fun repositoryRejectsOriginalOverwriteAndIsolatesMutableLists() = runTest {
        val repository = InMemoryTranscriptRepository()
        val original = MockTranscriptionService(0).transcribe(request)
        val callerSegments = original.segments.toMutableList()
        repository.save(TranscriptSnapshot(original.copy(segments = callerSegments)))
        callerSegments.clear()
        val saved = assertNotNull(repository.find(request.transcriptId))
        assertEquals(4, saved.transcript.segments.size)
        val altered = original.copy(segments = original.segments.map { it.copy(originalText = "덮어쓰기") })
        assertFailsWith<IllegalArgumentException> { repository.save(TranscriptSnapshot(altered)) }
        assertEquals(original, repository.find(request.transcriptId)?.transcript)
    }

    private fun pipeline(repository: InMemoryTranscriptRepository, correction: CorrectionService) =
        ProcessAudioUseCase(MockTranscriptionService(0), correction, MockTranscriptMergeService(0), repository)
}
