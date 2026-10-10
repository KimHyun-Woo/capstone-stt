package com.example.capstone.di

import com.example.capstone.application.*
import com.example.capstone.data.file.DesktopFileService
import com.example.capstone.data.file.FileCorrectionPromptStore
import com.example.capstone.data.mock.MockCorrectionService
import com.example.capstone.data.mock.JsonMockTranscriptionService
import com.example.capstone.data.mock.MockTranscriptMergeService
import com.example.capstone.data.persistence.SnapshotJsonTranscriptRepository
import com.example.capstone.data.persistence.JsonPipelineFailureRepository
import com.example.capstone.data.persistence.JsonSpeedProfileStore
import com.example.capstone.data.subprocess.JsonSubprocessClient
import com.example.capstone.data.subprocess.JvmProcessRunner
import com.example.capstone.data.subprocess.PROGRESS_PREFIX
import com.example.capstone.data.subprocess.ProcessLimits
import com.example.capstone.data.subprocess.SubprocessPipeline
import com.example.capstone.data.subprocess.parseProgressLine
import com.example.capstone.domain.service.TranscriptMergeService
import com.example.capstone.presentation.transcription.TranscriptionViewModel
import kotlinx.coroutines.flow.MutableSharedFlow
import java.nio.file.Files
import java.nio.file.Path

class DesktopAppContainer(
    val dataDirectory: Path = defaultDataDirectory(),
    realConfig: RealPipelineConfig? = RealPipelineConfig.fromEnv(),
) {
    val files = DesktopFileService(dataDirectory)
    val repository = SnapshotJsonTranscriptRepository(dataDirectory.resolve("transcripts"))
    val failures = JsonPipelineFailureRepository(dataDirectory.resolve("errors"))

    /** 실제 모듈이 stderr로 알리는 진행률 (STT 조각·교정 구간). Mock에서는 비어 있다. */
    private val progress = MutableSharedFlow<StageProgress>(extraBufferCapacity = 64)

    /** 이 PC의 처리 속도 기록 (실제 모드만). 첫 실행 전에는 GPU 유무에 따른 기본값. */
    private val speedProfiles: SpeedProfileStore? = realConfig?.let {
        JsonSpeedProfileStore(dataDirectory.resolve("speed_profile.json"), if (hasNvidiaGpu()) GPU_DEFAULT else CPU_DEFAULT)
    }

    /** 교정 지시문: 사용자 사본(앱 데이터 폴더)을 C가 --prompt-file로 읽는다. 처음엔 팀 기본 지시문으로 채운다. */
    private val promptStore: FileCorrectionPromptStore? = realConfig?.let {
        FileCorrectionPromptStore(dataDirectory.resolve(PROMPT_FILE_NAME), it.defaultPromptFile)
            .also { store -> runCatching { store.seed() } }
    }

    /** CAPSTONE_PIPELINE=real이면 실제 STT·교정 subprocess, 아니면 null (Mock). */
    private val real: SubprocessPipeline? = realConfig?.copy(promptFile = dataDirectory.resolve(PROMPT_FILE_NAME))?.let { config ->
        val runner = JvmProcessRunner(ProcessLimits(timeoutMs = config.timeoutMs)) { line ->
            parseProgressLine(line)?.let { progress.tryEmit(it) }
        }
        // 모듈의 stderr 로그를 콘솔에 남겨 실패 원인을 볼 수 있게 한다 (진행률 줄은 제외)
        val log: (String, String, Boolean) -> Unit = { operation, text, _ ->
            val lines = text.lineSequence().filterNot { it.startsWith(PROGRESS_PREFIX) }.joinToString("\n").trimEnd()
            if (lines.isNotBlank()) System.err.println("[$operation] $lines")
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
        progressEvents = progress, speedProfiles = speedProfiles, correctionPrompt = promptStore,
    )

    companion object {
        /** setup_pc.ps1도 같은 이름으로 기본 지시문을 복사해 둔다. */
        const val PROMPT_FILE_NAME = "correction_prompt.txt"

        /** GPU 없는 노트북(Iris Xe) 파일럿 실측: 음성인식 약 4.5배, 교정 약 0.6배 (2026-10-10, 클립 2개). */
        val CPU_DEFAULT = SpeedProfile(transcribeRtf = 4.5, correctRtf = 0.6, startupSeconds = 15.0, measured = false)

        /** NVIDIA GPU 기본값은 실측 전 추정. 첫 실행이 끝나면 이 PC 기록으로 바뀐다. */
        val GPU_DEFAULT = SpeedProfile(transcribeRtf = 0.4, correctRtf = 0.15, startupSeconds = 15.0, measured = false)

        /** NVIDIA 드라이버가 설치한 nvidia-smi가 있으면 GPU PC로 본다 (파일 확인만, 실행하지 않음). */
        fun hasNvidiaGpu(): Boolean = listOfNotNull(
            System.getenv("SystemRoot")?.let { Path.of(it, "System32", "nvidia-smi.exe") },
            Path.of("C:\\Program Files\\NVIDIA Corporation\\NVSMI\\nvidia-smi.exe"),
            Path.of("/usr/bin/nvidia-smi"),
        ).any { Files.isRegularFile(it) }

        fun defaultDataDirectory(): Path = System.getProperty("capstone.dataDir")?.let { Path.of(it) }
            ?: Path.of(System.getenv("LOCALAPPDATA") ?: System.getProperty("user.home"), "Capstone")
    }
}
