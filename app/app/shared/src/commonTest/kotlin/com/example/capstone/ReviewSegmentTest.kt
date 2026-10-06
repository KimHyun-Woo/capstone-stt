package com.example.capstone

import com.example.capstone.application.*
import com.example.capstone.data.mock.*
import com.example.capstone.data.persistence.InMemoryTranscriptRepository
import com.example.capstone.domain.model.*
import com.example.capstone.domain.repository.TranscriptRepository
import com.example.capstone.domain.service.*
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.test.runTest
import kotlin.test.*

class ReviewSegmentTest {
    @Test fun confirmsAlternateCandidateAndOriginalWithoutLosingCandidatesOrOtherSelections() = runTest {
        val repo = InMemoryTranscriptRepository()
        val initial = completed(repo)
        val alternate = initial.candidates.first().copy(id = "alternate", text = "다른 FeFET 표현")
        repo.save(initial.copy(candidates = initial.candidates + alternate))
        val review = ReviewSegmentUseCase(MockTranscriptMergeService(0), repo)
        val applied = review("review-test", "s-2", alternate.id)
        assertEquals("다른 FeFET 표현", applied.merged!!.segments[1].text)
        assertEquals(SegmentSelection("s-2", alternate.id, SelectionOrigin.USER), applied.selections.find { it.segmentId == "s-2" })
        assertEquals(initial.selections[1], applied.selections.find { it.segmentId == "s-3" })
        val original = review("review-test", "s-2", null)
        assertEquals(initial.transcript.segments[1].originalText, original.merged!!.segments[1].text)
        assertEquals(SegmentSelection("s-2", null, SelectionOrigin.USER), original.selections.find { it.segmentId == "s-2" })
        assertEquals(applied.candidates, original.candidates)
        assertEquals(initial.transcript, original.transcript)
        val reapplied = review("review-test", "s-2", initial.candidates.first().id)
        assertEquals("FeFET 소자의 특성을 설명합니다.", reapplied.merged!!.segments[1].text)
        assertEquals(reapplied, repo.latest())
    }

    @Test fun rejectsCrossSegmentAndMissingCandidatesNonReviewAndPartialResults() = runTest {
        val repo = InMemoryTranscriptRepository()
        val initial = completed(repo)
        val review = ReviewSegmentUseCase(MockTranscriptMergeService(0), repo)
        assertFailsWith<IllegalArgumentException> { review("review-test", "s-2", initial.candidates[1].id) }
        assertFailsWith<IllegalArgumentException> { review("review-test", "s-2", "missing") }
        assertFailsWith<IllegalArgumentException> { review("review-test", "s-1", null) }
        assertFailsWith<IllegalArgumentException> { review("review-test", "missing", null) }
        assertEquals(initial, repo.latest())
        repo.save(initial.copy(merged = null))
        assertFailsWith<IllegalArgumentException> { review("review-test", "s-2", null) }
        assertFailsWith<IllegalArgumentException> { initial.copy(merged = null, selections = listOf(SegmentSelection("s-2", null, SelectionOrigin.AUTOMATIC))).validate() }
    }

    @Test fun mergeFailureInvalidResponseAndSaveFailureLeavePreviousSnapshotIntact() = runTest {
        val repo = InMemoryTranscriptRepository()
        val initial = completed(repo)
        assertFailsWith<IllegalStateException> {
            ReviewSegmentUseCase(TranscriptMergeService { error("B 실패") }, repo)("review-test", "s-2", null)
        }
        assertFailsWith<IllegalArgumentException> {
            ReviewSegmentUseCase(TranscriptMergeService { initial.merged!! }, repo)("review-test", "s-2", null)
        }
        val failedSave = object : TranscriptRepository by repo {
            override suspend fun save(snapshot: TranscriptSnapshot): Unit = error("저장 실패")
        }
        assertFailsWith<IllegalStateException> {
            ReviewSegmentUseCase(MockTranscriptMergeService(0), failedSave)("review-test", "s-2", null)
        }
        assertEquals(initial, repo.latest())
    }

    @Test fun cancellationBeforeMergeCompletesDoesNotCommitSelection() = runTest {
        val repo = InMemoryTranscriptRepository()
        val initial = completed(repo)
        val entered = CompletableDeferred<Unit>()
        val review = ReviewSegmentUseCase(TranscriptMergeService { entered.complete(Unit); awaitCancellation() }, repo)
        val job = launch { review("review-test", "s-2", null) }
        entered.await()
        job.cancelAndJoin()
        assertEquals(initial, repo.latest())
    }

    private suspend fun completed(repo: InMemoryTranscriptRepository) = ProcessAudioUseCase(
        MockTranscriptionService(0), MockCorrectionService(0), MockTranscriptMergeService(0), repo
    )(TranscriptionRequest("review-test", MockAudio.asset)).toList().last().snapshot!!
}
