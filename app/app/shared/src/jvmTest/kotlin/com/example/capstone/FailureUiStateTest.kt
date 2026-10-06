package com.example.capstone

import androidx.lifecycle.ViewModelStore
import com.example.capstone.application.*
import com.example.capstone.data.mock.*
import com.example.capstone.data.persistence.*
import com.example.capstone.domain.model.*
import com.example.capstone.domain.service.*
import com.example.capstone.presentation.transcription.*
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.test.*
import kotlin.test.*

@OptIn(ExperimentalCoroutinesApi::class)
class FailureUiStateTest {
    @Test fun failedNewTranscriptionRestoresItsErrorWithoutShowingAnOlderSuccessAndDoesNotAutoRetry() = runTest {
        Dispatchers.setMain(StandardTestDispatcher(testScheduler))
        val store = ViewModelStore()
        try {
            val repo = InMemoryTranscriptRepository()
            val errors = InMemoryPipelineFailureRepository()
            ProcessAudioUseCase(MockTranscriptionService(0), MockCorrectionService(0), MockTranscriptMergeService(0), repo)
                .invoke(TranscriptionRequest("old-success", MockAudio.asset)).toList()
            val info = FailureInfo("MODEL_UNAVAILABLE", "모델이 없습니다.", false)
            var calls = 0
            val useCase = ProcessAudioUseCase(TranscriptionService {
                calls++
                if (calls == 1) throw ServiceException(info)
                MockTranscriptionService(0).transcribe(it)
            }, MockCorrectionService(0), MockTranscriptMergeService(0), repo, errors)
            var sequence = 0
            val model = TranscriptionViewModel(useCase, MockAudio.asset,
                loadLatest = LoadLatestTranscriptUseCase(repo), loadLatestFailure = LoadLatestFailureUseCase(errors),
                newTranscriptId = { "failed-run-" + ++sequence })
            store.put("model", model)
            model.start(); advanceUntilIdle()
            assertEquals(1, calls)
            assertEquals(info, model.state.value.processingError)
            assertTrue(model.state.value.message!!.contains("[MODEL_UNAVAILABLE]"))
            assertEquals(ProcessingStatus.FAILED, model.state.value.status)
            val restored = TranscriptionViewModel(useCase, null, loadLatest = LoadLatestTranscriptUseCase(repo),
                loadLatestFailure = LoadLatestFailureUseCase(errors))
            store.put("restored", restored)
            restored.restoreLatest(); advanceUntilIdle()
            assertEquals(ProcessingStatus.FAILED, restored.state.value.status)
            assertEquals(info, restored.state.value.processingError)
            assertTrue(restored.state.value.rows.isEmpty())
            assertNull(restored.state.value.mergedText)
            assertTrue(restored.state.value.canStart)
            assertEquals(1, calls)
            model.start(); advanceUntilIdle()
            assertEquals(ProcessingStatus.COMPLETED, model.state.value.status)
            assertNull(model.state.value.processingError)
            assertNull(errors.latest())
            assertEquals(2, calls)
        } finally { store.clear(); Dispatchers.resetMain() }
    }

    @Test fun segmentErrorFieldsSurviveUiMappingAndResultRestore() = runTest {
        Dispatchers.setMain(StandardTestDispatcher(testScheduler))
        val store = ViewModelStore()
        try {
            val repo = InMemoryTranscriptRepository()
            val info = FailureInfo("INFERENCE_FAILED", "추론 실패", true)
            val useCase = ProcessAudioUseCase(MockTranscriptionService(0),
                CorrectionService { request -> request.targets.map {
                    CorrectionOutcome.Failed(it.segment.id, info.message, info.code, info.retryable)
                } }, MockTranscriptMergeService(0), repo)
            val model = TranscriptionViewModel(useCase, MockAudio.asset, loadLatest = LoadLatestTranscriptUseCase(repo),
                newTranscriptId = { "segment-ui" })
            store.put("model", model)
            model.start(); advanceUntilIdle()
            assertEquals(ProcessingStatus.PARTIAL_FAILURE, model.state.value.status)
            val rows = model.state.value.rows
            assertEquals(info, rows[1].correctionFailure)
            assertTrue(rows[1].correctionError!!.contains("재시도 가능"))
            assertEquals(rows[1].originalText, rows[1].currentText)
            model.restoreLatest(); advanceUntilIdle()
            assertEquals(rows, model.state.value.rows)
        } finally { store.clear(); Dispatchers.resetMain() }
    }

    @Test fun mergeErrorRestoresPartialRowsAndKeepsTypedDiagnostics() = runTest {
        Dispatchers.setMain(StandardTestDispatcher(testScheduler))
        val store = ViewModelStore()
        try {
            val repo = InMemoryTranscriptRepository()
            val errors = InMemoryPipelineFailureRepository()
            val info = FailureInfo("MERGE_FAILED", "병합 실패", true)
            val useCase = ProcessAudioUseCase(MockTranscriptionService(0), MockCorrectionService(0),
                TranscriptMergeService { throw ServiceException(info) }, repo, errors)
            val model = TranscriptionViewModel(useCase, MockAudio.asset, loadLatest = LoadLatestTranscriptUseCase(repo),
                loadLatestFailure = LoadLatestFailureUseCase(errors), newTranscriptId = { "merge-ui" })
            store.put("model", model)
            model.start(); advanceUntilIdle()
            assertEquals(info, model.state.value.processingError)
            val rows = model.state.value.rows
            model.restoreLatest(); advanceUntilIdle()
            assertEquals(ProcessingStatus.FAILED, model.state.value.status)
            assertEquals(info, model.state.value.processingError)
            assertEquals(rows, model.state.value.rows)
            assertNull(model.state.value.mergedText)
        } finally { store.clear(); Dispatchers.resetMain() }
    }
}
