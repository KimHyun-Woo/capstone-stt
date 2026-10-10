package com.example.capstone.di

import com.example.capstone.application.*
import com.example.capstone.data.file.DesktopFileService
import com.example.capstone.data.mock.MockCorrectionService
import com.example.capstone.data.mock.JsonMockTranscriptionService
import com.example.capstone.data.mock.MockTranscriptMergeService
import com.example.capstone.data.persistence.SnapshotJsonTranscriptRepository
import com.example.capstone.data.persistence.JsonPipelineFailureRepository
import com.example.capstone.data.subprocess.JsonSubprocessClient
import com.example.capstone.data.subprocess.JvmProcessRunner
import com.example.capstone.data.subprocess.ProcessLimits
import com.example.capstone.data.subprocess.SubprocessPipeline
import com.example.capstone.domain.service.TranscriptMergeService
import com.example.capstone.presentation.transcription.TranscriptionViewModel
import java.nio.file.Path

class DesktopAppContainer(
    val dataDirectory: Path = defaultDataDirectory(),
    realConfig: RealPipelineConfig? = RealPipelineConfig.fromEnv(),
) {
    val files = DesktopFileService(dataDirectory)
    val repository = SnapshotJsonTranscriptRepository(dataDirectory.resolve("transcripts"))
    val failures = JsonPipelineFailureRepository(dataDirectory.resolve("errors"))

    /** CAPSTONE_PIPELINE=real이면 실제 STT·교정 subprocess, 아니면 null (Mock). */
    private val real: SubprocessPipeline? = realConfig?.let { config ->
        val runner = JvmProcessRunner(ProcessLimits(timeoutMs = config.timeoutMs))
        // 모듈의 stderr 로그를 콘솔에 남겨 실패 원인을 볼 수 있게 한다
        val log: (String, String, Boolean) -> Unit = { operation, text, _ ->
            if (text.isNotBlank()) System.err.println("[$operation] ${text.trimEnd()}")
        }
        SubprocessPipeline(
            JsonSubprocessClient(config.sttCommand, runner, log),
            JsonSubprocessClient(config.correctionCommand, runner, log),
            files::resolveAudio,
        )
    }
    val modeLabel: String = if (real != null) "실제 STT·교정" else "Mock STT · 고정 샘플 결과"
    private val merger: TranscriptMergeService = real?.merger ?: MockTranscriptMergeService()

    fun createViewModel() = TranscriptionViewModel(
        real?.createUseCase(repository, failures)
            ?: ProcessAudioUseCase(JsonMockTranscriptionService(), MockCorrectionService(), merger, repository, failures),
        audio = null,
        importAudio = ImportAudioUseCase(files), exportTranscript = ExportTranscriptUseCase(repository, files),
        loadLatest = LoadLatestTranscriptUseCase(repository), storageLabel = "$modeLabel · JSON 저장",
        reviewSegment = ReviewSegmentUseCase(merger, repository, failures),
        loadLatestFailure = LoadLatestFailureUseCase(failures),
    )

    companion object {
        fun defaultDataDirectory(): Path = System.getProperty("capstone.dataDir")?.let { Path.of(it) }
            ?: Path.of(System.getenv("LOCALAPPDATA") ?: System.getProperty("user.home"), "Capstone")
    }
}
