package com.example.capstone

import androidx.lifecycle.ViewModelStore
import com.example.capstone.application.*
import com.example.capstone.data.file.DesktopFileService
import com.example.capstone.data.mock.*
import com.example.capstone.data.persistence.*
import com.example.capstone.domain.model.*
import com.example.capstone.domain.repository.TranscriptRepository
import com.example.capstone.domain.service.*
import com.example.capstone.presentation.transcription.*
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.test.*
import java.nio.file.Files
import kotlin.test.*

@OptIn(ExperimentalCoroutinesApi::class)
class ReviewWorkflowTest {
    @Test fun originalConfirmationSurvivesJsonRestartAndExportsWholeUpdatedResult() = runTest {
        withTempDirectory { root ->
            val repo = SnapshotJsonTranscriptRepository(root)
            val initial = pipeline(repo)(TranscriptionRequest("review-saved", MockAudio.asset)).toList().last().snapshot!!
            assertTrue(Files.readString(root.resolve("review-saved.json")).contains("\"schema_version\": \"1.0\""))
            val review = ReviewSegmentUseCase(MockTranscriptMergeService(0), repo)
            val saved = review("review-saved", "s-2", null)
            assertTrue(Files.readString(root.resolve("review-saved.json")).contains("\"schema_version\": \"1.1\""))
            val restarted = SnapshotJsonTranscriptRepository(root)
            assertEquals(saved, restarted.latest())
            assertEquals(initial.transcript, saved.transcript)
            val destination = root.resolve("검토 결과.txt")
            ExportTranscriptUseCase(restarted, DesktopFileService(root))("review-saved", destination.ref())
            assertEquals(saved.merged!!.text + "\n", Files.readString(destination))
            assertTrue(saved.merged!!.text.contains("패팻"))
            assertTrue(saved.merged!!.text.contains("RAG"))
            val restored = assertNotNull(restarted.latest())
            assertEquals(initial.candidates, restored.candidates)
            val reapplied = ReviewSegmentUseCase(MockTranscriptMergeService(0), restarted)("review-saved", "s-2", restored.candidates.first().id)
            assertEquals(SelectionOrigin.USER, reapplied.selections.find { it.segmentId == "s-2" }!!.origin)
            assertTrue(reapplied.merged!!.text.contains("FeFET"))
        }
    }

    @Test fun viewModelBlocksDuplicateReviewExportAndRestartThenRestoresConfirmation() = runTest {
        Dispatchers.setMain(StandardTestDispatcher(testScheduler))
        val store = ViewModelStore()
        try {
            val repo = InMemoryTranscriptRepository()
            var merges = 0
            val gate = CompletableDeferred<Unit>()
            val merger = TranscriptMergeService { request -> merges++; gate.await(); MockTranscriptMergeService(0).merge(request) }
            var exports = 0
            val files = object : FileService {
                override suspend fun importAudio(source: FileRef) = MockAudio.asset
                override suspend fun writeText(destination: FileRef, text: String) { exports++ }
            }
            val model = TranscriptionViewModel(pipeline(repo), MockAudio.asset,
                exportTranscript = ExportTranscriptUseCase(repo, files), loadLatest = LoadLatestTranscriptUseCase(repo),
                reviewSegment = ReviewSegmentUseCase(merger, repo), newTranscriptId = { "review-ui" })
            store.put("model", model)
            model.start(); advanceUntilIdle()
            val before = model.state.value
            model.review("s-2", null)
            assertTrue(model.state.value.isBusy)
            assertFalse(model.state.value.canReview)
            model.review("s-3", null); model.start(); model.exportTo(FileRef("ignored"))
            assertEquals(before.rows, model.state.value.rows)
            gate.complete(Unit); advanceUntilIdle()
            assertEquals(1, merges); assertEquals(0, exports)
            assertEquals(1, model.state.value.confirmedCount)
            assertEquals(1, model.state.value.pendingReviewCount)
            val row = model.state.value.rows[1]
            assertTrue(row.confirmed); assertFalse(row.hasCorrection)
            assertEquals(row.originalText, row.currentText)
            assertEquals(1, row.candidates.size)
            assertTrue(model.state.value.canExport)
            model.restoreLatest(); advanceUntilIdle()
            assertTrue(model.state.value.rows[1].confirmed)
            assertEquals(row, model.state.value.rows[1])
        } finally { store.clear(); Dispatchers.resetMain() }
    }

    @Test fun viewModelSaveFailureKeepsPriorRowsMergedTextAndExportAvailable() = runTest {
        Dispatchers.setMain(StandardTestDispatcher(testScheduler))
        val store = ViewModelStore()
        try {
            val repo = InMemoryTranscriptRepository()
            val failedSave = object : TranscriptRepository by repo {
                override suspend fun save(snapshot: TranscriptSnapshot): Unit = error("검토 저장 실패")
            }
            val model = TranscriptionViewModel(pipeline(repo), MockAudio.asset,
                reviewSegment = ReviewSegmentUseCase(MockTranscriptMergeService(0), failedSave), newTranscriptId = { "review-fail" })
            store.put("model", model)
            model.start(); advanceUntilIdle()
            val before = model.state.value
            model.review("s-2", null); advanceUntilIdle()
            assertEquals(before.rows, model.state.value.rows)
            assertEquals(before.mergedText, model.state.value.mergedText)
            assertEquals("검토 저장 실패", model.state.value.fileMessage)
            assertTrue(model.state.value.fileError)
            assertTrue(model.state.value.canReview)
            assertTrue(model.state.value.canExport)
            assertEquals(before.mergedText, repo.latest()!!.merged!!.text)
        } finally { store.clear(); Dispatchers.resetMain() }
    }

    private fun pipeline(repo: TranscriptRepository) = ProcessAudioUseCase(
        MockTranscriptionService(0), MockCorrectionService(0), MockTranscriptMergeService(0), repo)
}
