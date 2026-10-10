package com.example.capstone.di

import com.example.capstone.application.ProcessAudioUseCase
import com.example.capstone.application.ReviewSegmentUseCase
import com.example.capstone.data.mock.*
import com.example.capstone.data.persistence.InMemoryTranscriptRepository
import com.example.capstone.data.persistence.InMemoryPipelineFailureRepository
import com.example.capstone.presentation.transcription.TranscriptionViewModel

/** Composition root for the first demo. */
class MockAppContainer {
    val repository = InMemoryTranscriptRepository()
    val failures = InMemoryPipelineFailureRepository()
    private val merger = MockTranscriptMergeService()
    private val processAudio = ProcessAudioUseCase(
        MockTranscriptionService(), MockCorrectionService(), merger, repository, failures,
    )
    fun createViewModel() = TranscriptionViewModel(processAudio, MockAudio.asset,
        storageLabel = "Mock STT · 고정 샘플 결과 · 메모리 보관",
        reviewSegment = ReviewSegmentUseCase(merger, repository, failures))
}
