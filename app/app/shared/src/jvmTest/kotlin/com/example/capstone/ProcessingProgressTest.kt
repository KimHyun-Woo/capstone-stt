package com.example.capstone

import androidx.lifecycle.ViewModelStore
import com.example.capstone.application.*
import com.example.capstone.data.mock.*
import com.example.capstone.data.persistence.InMemoryTranscriptRepository
import com.example.capstone.data.persistence.JsonSpeedProfileStore
import com.example.capstone.data.subprocess.JvmProcessRunner
import com.example.capstone.data.subprocess.ProcessCommand
import com.example.capstone.data.subprocess.ProcessLimits
import com.example.capstone.data.subprocess.parseProgressLine
import com.example.capstone.domain.service.TranscriptionService
import com.example.capstone.presentation.transcription.TranscriptionViewModel
import com.example.capstone.subprocess.FixtureWorker
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.*
import kotlinx.serialization.json.Json
import java.nio.file.Files
import java.nio.file.Path
import kotlin.test.*

@OptIn(ExperimentalCoroutinesApi::class)
class ProcessingProgressTest {
    private val profile = SpeedProfile(transcribeRtf = 1.0, correctRtf = 0.5, startupSeconds = 10.0, measured = false)

    @Test fun parsesOnlyWellFormedProgressLines() {
        assertEquals(StageProgress(ProcessingStage.TRANSCRIBING, 3, 12),
            parseProgressLine("@@progress {\"stage\": \"transcribe\", \"done\": 3, \"total\": 12}"))
        assertEquals(StageProgress(ProcessingStage.CORRECTING, 0, 4),
            parseProgressLine("@@progress {\"stage\":\"correct\",\"done\":0,\"total\":4}"))
        listOf("INFO 교정 시작", "@@progress {broken", "@@progress {\"stage\": \"merge\", \"done\": 1, \"total\": 1}",
            "@@progress {\"stage\": \"correct\", \"done\": 5, \"total\": 2}").forEach { assertNull(parseProgressLine(it), it) }
    }

    @Test fun runnerStreamsStderrLinesAndKeepsTheLog() = runBlocking {
        val lines = mutableListOf<String>()
        val classes = listOf(FixtureWorker::class.java, Json::class.java, kotlinx.serialization.KSerializer::class.java, Unit::class.java)
        val classpath = classes.map { Path.of(it.protectionDomain.codeSource.location.toURI()).toString() }.distinct()
            .joinToString(java.io.File.pathSeparator)
        val command = ProcessCommand(listOf(FixtureWorker.javaExecutable(), "-cp", classpath, FixtureWorker::class.java.name, "progress"))
        val request = """{"schema_version":"1.0","request_id":"r","transcript_id":"t","operation":"correct",""" +
            """"payload":{"targets":[],"terms":[]}}"""
        val result = JvmProcessRunner(ProcessLimits(timeoutMs = 10000)) { synchronized(lines) { lines.add(it) } }
            .exchange(command, request)
        assertEquals(0, result.exitCode)
        val progress = synchronized(lines) { lines.mapNotNull(::parseProgressLine) }
        assertEquals(listOf(0, 1, 2), progress.map { it.done })
        assertTrue(result.stderr.contains("@@progress"))
    }

    @Test fun beforeProgressTheProfilePredictsAndChunksTakeOver() {
        val tracker = ProcessingTracker(audioSeconds = 100.0, profile = profile, startedAt = 0.0)
        // Planned: 10 s startup + 100 s STT + 50 s correction.
        assertEquals(160.0, tracker.estimate(0.0).remainingSeconds, 1e-9)
        assertEquals(155.0, tracker.estimate(5.0).remainingSeconds, 1e-9)
        tracker.onProgress(StageProgress(ProcessingStage.TRANSCRIBING, 0, 10), 20.0)
        // 2 of 10 chunks in 40 s → 20 s per chunk → 160 s of STT left, then correction from the profile.
        tracker.onProgress(StageProgress(ProcessingStage.TRANSCRIBING, 2, 10), 60.0)
        val running = tracker.estimate(60.0)
        assertEquals(160.0 + 50.0, running.remainingSeconds, 1e-9)
        assertEquals(StageProgress(ProcessingStage.TRANSCRIBING, 2, 10), running.progress)
        assertEquals(60.0 / (60.0 + 210.0), running.fraction.toDouble(), 1e-6)
        // Remaining time counts down between events.
        assertEquals(200.0, tracker.estimate(70.0).remainingSeconds, 1e-9)

        tracker.onStage(ProcessingStage.CORRECTING, 220.0)
        tracker.onProgress(StageProgress(ProcessingStage.CORRECTING, 0, 4), 221.0)
        tracker.onProgress(StageProgress(ProcessingStage.CORRECTING, 1, 4), 231.0)
        assertEquals(30.0, tracker.estimate(231.0).remainingSeconds, 1e-9)
        // A stale event from the previous stage is ignored.
        tracker.onProgress(StageProgress(ProcessingStage.TRANSCRIBING, 10, 10), 232.0)
        assertEquals(ProcessingStage.CORRECTING, tracker.estimate(232.0).stage)

        tracker.onStage(ProcessingStage.MERGING, 260.0)
        assertEquals(0.0, tracker.estimate(260.0).remainingSeconds)
        assertTrue(tracker.estimate(260.0).fraction < 1f)
        assertEquals(RunTiming(100.0, startupSeconds = 20.0, transcribeSeconds = 200.0, correctSeconds = 40.0), tracker.timing())
    }

    @Test fun profileLearnsFromRunsAndIgnoresAFirstDownload() {
        val first = profile.updatedWith(RunTiming(100.0, startupSeconds = 600.0, transcribeSeconds = 300.0, correctSeconds = 20.0))
        assertEquals(SpeedProfile(3.0, 0.2, 10.0, measured = true), first)
        val second = first.updatedWith(RunTiming(100.0, startupSeconds = 20.0, transcribeSeconds = 100.0, correctSeconds = null))
        assertEquals(SpeedProfile(2.0, 0.2, 15.0, measured = true), second)
        assertEquals(15.0 + 60 * 2.2, second.totalSeconds(60.0), 1e-9)
    }

    @Test fun storeFallsBackToDefaultAndRoundTrips() {
        val dir = Files.createTempDirectory("speed-profile")
        val store = JsonSpeedProfileStore(dir.resolve("speed_profile.json"), profile)
        assertEquals(profile, store.load())
        Files.writeString(dir.resolve("speed_profile.json"), "{broken")
        assertEquals(profile, store.load())
        val learned = SpeedProfile(0.3, 0.1, 12.0, measured = true)
        store.save(learned)
        assertEquals(learned, store.load())
    }

    @Test fun viewModelShowsEstimateProgressAndRecordsSpeed() = runTest {
        Dispatchers.setMain(StandardTestDispatcher(testScheduler))
        val viewModels = ViewModelStore()
        try {
            var now = 0.0
            var saved: SpeedProfile? = null
            val store = object : SpeedProfileStore {
                override fun load() = saved ?: profile
                override fun save(profile: SpeedProfile) { saved = profile }
            }
            val events = MutableSharedFlow<StageProgress>(extraBufferCapacity = 8)
            val release = CompletableDeferred<Unit>()
            val useCase = ProcessAudioUseCase(TranscriptionService {
                release.await()
                MockTranscriptionService(0).transcribe(it)
            }, MockCorrectionService(0), MockTranscriptMergeService(0), InMemoryTranscriptRepository())
            val audio = MockAudio.asset.copy(durationMs = 60_000)
            val model = TranscriptionViewModel(useCase, audio, progressEvents = events, speedProfiles = store,
                clockSeconds = { now }) { "progress-test" }
            viewModels.put("subject", model)
            runCurrent()
            // 10 s + 60 s × 1.5
            assertEquals("예상 처리 시간 약 2분 (첫 실행 · 기본값 추정, 실행 후 이 PC 기록으로 보정)", model.state.value.estimateLabel)

            model.start()
            runCurrent()
            assertEquals("0% · 음성 인식 모델 준비 중 · 경과 0초 · 남은 시간 약 2분", model.state.value.progressLabel)
            now = 10.0
            events.emit(StageProgress(ProcessingStage.TRANSCRIBING, 0, 4))
            runCurrent()
            now = 40.0
            events.emit(StageProgress(ProcessingStage.TRANSCRIBING, 2, 4))
            runCurrent()
            // 15 s per chunk → 30 s of STT + 30 s of correction left.
            assertEquals(40f / 100f, model.state.value.progressFraction!!, 1e-6f)
            assertEquals("40% · 음성 인식 2/4 조각 · 경과 40초 · 남은 시간 약 1분", model.state.value.progressLabel)

            now = 70.0
            release.complete(Unit)
            advanceUntilIdle()
            assertNull(model.state.value.progressFraction)
            assertEquals("걸린 시간 2분", model.state.value.progressLabel)
            val learned = assertNotNull(saved)
            assertTrue(learned.measured)
            assertEquals(1.0, learned.transcribeRtf, 1e-9) // (70 − 10) s of STT for 60 s of audio
        } finally {
            viewModels.clear()
            Dispatchers.resetMain()
        }
    }
}
