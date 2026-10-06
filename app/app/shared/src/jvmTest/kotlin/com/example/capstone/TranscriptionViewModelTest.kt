package com.example.capstone

import androidx.lifecycle.ViewModelStore
import com.example.capstone.application.ProcessAudioUseCase
import com.example.capstone.data.mock.*
import com.example.capstone.data.persistence.InMemoryTranscriptRepository
import com.example.capstone.domain.service.TranscriptionService
import com.example.capstone.presentation.transcription.ProcessingStatus
import com.example.capstone.presentation.transcription.TranscriptionViewModel
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.*
import kotlin.test.*

@OptIn(ExperimentalCoroutinesApi::class)
class TranscriptionViewModelTest {
    @Test
    fun duplicateClicksRunOnceAndResultIsMappedForComparison() = runTest {
        Dispatchers.setMain(StandardTestDispatcher(testScheduler))
        val store = ViewModelStore()
        try {
            var calls = 0
            val useCase = ProcessAudioUseCase(TranscriptionService {
                calls++
                MockTranscriptionService(100).transcribe(it)
            }, MockCorrectionService(100), MockTranscriptMergeService(100), InMemoryTranscriptRepository())
            val model = TranscriptionViewModel(useCase, MockAudio.asset) { "viewmodel-test" }
            store.put("subject", model)
            model.start()
            model.start()
            advanceUntilIdle()
            assertEquals(1, calls)
            assertEquals(ProcessingStatus.COMPLETED, model.state.value.status)
            assertEquals(4, model.state.value.rows.size)
            assertEquals(2, model.state.value.correctedCount)
            assertEquals("패팻 소자의 특성을 설명합니다.", model.state.value.rows[1].originalText)
            assertEquals("FeFET 소자의 특성을 설명합니다.", model.state.value.rows[1].currentText)
        } finally {
            store.clear()
            Dispatchers.resetMain()
        }
    }

    @Test
    fun immediateCancellationFinishesAndAllowsAnotherRun() = runTest {
        Dispatchers.setMain(StandardTestDispatcher(testScheduler))
        val store = ViewModelStore()
        try {
            var sequence = 0
            val model = TranscriptionViewModel(ProcessAudioUseCase(MockTranscriptionService(100),
                MockCorrectionService(100), MockTranscriptMergeService(100), InMemoryTranscriptRepository()),
                MockAudio.asset) { "cancel-test-${++sequence}" }
            store.put("subject", model)
            model.start()
            model.cancel()
            advanceUntilIdle()
            assertEquals(ProcessingStatus.CANCELLED, model.state.value.status)
            assertFalse(model.state.value.isProcessing)
            model.start()
            advanceUntilIdle()
            assertEquals(ProcessingStatus.COMPLETED, model.state.value.status)
        } finally {
            store.clear()
            Dispatchers.resetMain()
        }
    }
}
