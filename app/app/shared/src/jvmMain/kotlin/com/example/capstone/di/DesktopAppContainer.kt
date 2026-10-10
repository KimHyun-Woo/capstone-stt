package com.example.capstone.di

import com.example.capstone.application.*
import com.example.capstone.data.file.DesktopFileService
import com.example.capstone.data.mock.MockCorrectionService
import com.example.capstone.data.mock.JsonMockTranscriptionService
import com.example.capstone.data.mock.MockTranscriptMergeService
import com.example.capstone.data.persistence.SnapshotJsonTranscriptRepository
import com.example.capstone.data.persistence.JsonPipelineFailureRepository
import com.example.capstone.presentation.transcription.TranscriptionViewModel
import java.nio.file.Path

class DesktopAppContainer(val dataDirectory: Path = defaultDataDirectory()) {
    val files = DesktopFileService(dataDirectory)
    val repository = SnapshotJsonTranscriptRepository(dataDirectory.resolve("transcripts"))
    val failures = JsonPipelineFailureRepository(dataDirectory.resolve("errors"))
    private val merger = MockTranscriptMergeService()
    fun createViewModel() = TranscriptionViewModel(
        ProcessAudioUseCase(JsonMockTranscriptionService(), MockCorrectionService(), merger, repository, failures),
        audio = null,
        importAudio = ImportAudioUseCase(files), exportTranscript = ExportTranscriptUseCase(repository, files),
        loadLatest = LoadLatestTranscriptUseCase(repository), storageLabel = "JSON 저장",
        reviewSegment = ReviewSegmentUseCase(merger, repository, failures),
        loadLatestFailure = LoadLatestFailureUseCase(failures),
    )

    companion object {
        fun defaultDataDirectory(): Path = System.getProperty("capstone.dataDir")?.let { Path.of(it) }
            ?: Path.of(System.getenv("LOCALAPPDATA") ?: System.getProperty("user.home"), "Capstone")
    }
}
