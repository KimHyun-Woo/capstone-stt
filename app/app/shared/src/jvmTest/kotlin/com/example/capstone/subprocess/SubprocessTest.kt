package com.example.capstone.subprocess

import com.example.capstone.createWav
import com.example.capstone.ref
import com.example.capstone.withTempDirectory
import com.example.capstone.data.file.DesktopFileService
import com.example.capstone.data.persistence.SnapshotJsonTranscriptRepository
import com.example.capstone.data.subprocess.*
import com.example.capstone.domain.service.TranscriptionRequest
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.toList
import kotlinx.serialization.KSerializer
import kotlinx.serialization.json.*
import java.nio.file.Files
import java.nio.file.Path
import kotlin.test.*

class SubprocessTest {
    @Test fun userReviewKeepsV1MergeTransportAndBFormattingForOriginalAndCandidate() = runBlocking {
        withTempDirectory { root ->
            val files = DesktopFileService(root)
            val audio = files.importAudio(createWav(root.resolve("input.wav")).ref())
            val repo = SnapshotJsonTranscriptRepository(root.resolve("transcripts"))
            val pipeline = SubprocessPipeline(client(), client(), files::resolveAudio)
            val initial = pipeline.createUseCase(repo)(TranscriptionRequest("review-v1", audio)).toList().last().snapshot!!
            val review = com.example.capstone.application.ReviewSegmentUseCase(pipeline.merger, repo)
            val original = review("review-v1", "s-2", null)
            assertEquals("패팻 소자입니다.", original.merged!!.segments[1].text)
            assertTrue(original.merged!!.text.contains("\n"))
            assertEquals(initial.candidates, original.candidates)
            val applied = review("review-v1", "s-2", initial.candidates.first().id)
            assertEquals("FeFET 소자입니다.", applied.merged!!.segments[1].text)
            assertEquals(com.example.capstone.domain.model.SelectionOrigin.USER, applied.selections.find { it.segmentId == "s-2" }!!.origin)
        }
    }

    @Test fun fullPipelineUsesRealProcessesAndPersistsOriginalAndCorrections() = runBlocking {
        withTempDirectory { root ->
            val files = DesktopFileService(root.resolve("managed"))
            val audio = files.importAudio(createWav(root.resolve("입력 음성.wav")).ref())
            val repository = SnapshotJsonTranscriptRepository(root.resolve("transcripts"))
            val logs = mutableListOf<String>()
            val b = client(reportLog = { _, text, _ -> logs.add(text) })
            val c = client("verify-context-terms", reportLog = { _, text, _ -> logs.add(text) })
            val snapshot = SubprocessPipeline(b, c, files::resolveAudio).createUseCase(repository)
                .invoke(TranscriptionRequest("process-pipeline", audio), terms = listOf("FeFET", "RAG")).toList().last().snapshot!!
            assertEquals(3, snapshot.transcript.segments.size)
            assertEquals("패팻 소자입니다.", snapshot.transcript.segments[1].originalText)
            assertEquals("fixture_review", snapshot.transcript.segments[1].reviewDecision.reasons.single())
            assertEquals("fixture_score", snapshot.transcript.segments[1].confidence!!.kind)
            assertNull(snapshot.transcript.segments[2].confidence)
            assertEquals(2, snapshot.candidates.size)
            val merged = assertNotNull(snapshot.merged)
            assertTrue(merged.text.contains("FeFET"))
            assertTrue(merged.text.contains("RAG"))
            assertTrue(merged.text.contains("\n")) // B owns aggregate formatting.
            assertEquals(snapshot, SnapshotJsonTranscriptRepository(root.resolve("transcripts")).latest())
            assertEquals(3, logs.size)
            assertTrue(logs.all { it.contains("진단 로그") })
        }
    }

    @Test fun partialCorrectionFailureKeepsFailedOriginalAndMergesOtherCandidate() = runBlocking {
        withTempDirectory { root ->
            val files = DesktopFileService(root)
            val audio = files.importAudio(createWav(root.resolve("input.wav")).ref())
            val repo = SnapshotJsonTranscriptRepository(root.resolve("transcripts"))
            val snapshot = SubprocessPipeline(client(), client("partial-failure"), files::resolveAudio)
                .createUseCase(repo)(TranscriptionRequest("partial", audio)).toList().last().snapshot!!
            assertEquals(1, snapshot.candidates.size)
            assertEquals("s-3", snapshot.correctionFailures.single().segmentId)
            assertEquals("CORRECTION_FAILED", snapshot.correctionFailures.single().code)
            assertEquals("교정 불가", snapshot.correctionFailures.single().message)
            assertEquals(true, snapshot.correctionFailures.single().retryable)
            assertEquals(snapshot, SnapshotJsonTranscriptRepository(root.resolve("transcripts")).latest())
            val merged = assertNotNull(snapshot.merged)
            assertEquals("레이그 교정을 적용합니다.", merged.segments[2].text)
            assertEquals("FeFET 소자입니다.", merged.segments[1].text)
        }
    }

    @Test fun invalidCorrectionResponseFallsBackToOriginalWithoutChangingSegments() = runBlocking {
        withTempDirectory { root ->
            val files = DesktopFileService(root)
            val audio = files.importAudio(createWav(root.resolve("input.wav")).ref())
            val repo = SnapshotJsonTranscriptRepository(root.resolve("transcripts"))
            val snapshot = SubprocessPipeline(client(), client("wrong-segment"), files::resolveAudio)
                .createUseCase(repo)(TranscriptionRequest("invalid-c", audio)).toList().last().snapshot!!
            assertEquals(2, snapshot.correctionFailures.size)
            assertTrue(snapshot.candidates.isEmpty())
            assertEquals(snapshot.transcript.segments.map { it.originalText }, snapshot.merged!!.segments.map { it.text })
        }
    }

    @Test fun invalidMergeFailsAndLeavesOriginalAndCandidatesStored() = runBlocking {
        withTempDirectory { root ->
            val files = DesktopFileService(root)
            val audio = files.importAudio(createWav(root.resolve("input.wav")).ref())
            val repo = SnapshotJsonTranscriptRepository(root.resolve("transcripts"))
            val pipeline = SubprocessPipeline(client(), client(), files::resolveAudio, client("bad-merge"))
            val error = assertFailsWith<ProtocolException> { pipeline.createUseCase(repo)(TranscriptionRequest("bad-merge", audio)).toList() }
            assertEquals(ProtocolFailure.INVALID_PAYLOAD, error.failure)
            val saved = repo.find("bad-merge")!!
            assertEquals(2, saved.candidates.size)
            assertEquals("패팻 소자입니다.", saved.transcript.segments[1].originalText)
            assertNull(saved.merged)
        }
    }

    @Test fun unchangedCorrectionOutcomeKeepsOriginal() = runBlocking {
        withTempDirectory { root ->
            val files = DesktopFileService(root)
            val audio = files.importAudio(createWav(root.resolve("input.wav")).ref())
            val snapshot = SubprocessPipeline(client(), client("unchanged"), files::resolveAudio)
                .createUseCase(SnapshotJsonTranscriptRepository(root.resolve("transcripts")))
                .invoke(TranscriptionRequest("unchanged", audio)).toList().last().snapshot!!
            assertTrue(snapshot.candidates.isEmpty() && snapshot.correctionFailures.isEmpty())
        }
    }

    @Test fun rejectsResponseVersionAndAllCorrelationFields() = runBlocking {
        listOf("wrong-version", "wrong-request", "wrong-transcript", "wrong-operation").forEach { mode ->
            val error = assertFailsWith<ProtocolException> { client(mode).execute("correct", "t", correctInput()) }
            assertEquals(ProtocolFailure.IDENTITY_MISMATCH, error.failure, mode)
        }
    }

    @Test fun rejectsMalformedJsonStdoutLogsAndMultipleResults() = runBlocking {
        listOf("invalid-json", "stdout-log", "multiple-json").forEach { mode ->
            val error = assertFailsWith<ProtocolException> { client(mode).execute("correct", "t", correctInput()) }
            assertEquals(ProtocolFailure.INVALID_JSON, error.failure, mode)
        }
    }

    @Test fun distinguishesRemoteErrorExitFailureAndMalformedEnvelope() = runBlocking {
        listOf("remote-error" to ProtocolFailure.REMOTE_ERROR, "exit-error" to ProtocolFailure.NON_ZERO_EXIT,
            "missing-producer" to ProtocolFailure.INVALID_ENVELOPE).forEach { (mode, expected) ->
            assertEquals(expected, assertFailsWith<ProtocolException> { client(mode).execute("correct", "t", correctInput()) }.failure)
        }
    }

    @Test fun drainsLargeStderrSeparatelyAndCapsRetainedLogs() = runBlocking {
        var truncated = false
        var logSize = 0
        val reply = client("stderr-flood", ProcessLimits(timeoutMs = 10000, maxLogBytes = 128),
            reportLog = { _, text, wasTruncated -> logSize = text.toByteArray(Charsets.UTF_8).size; truncated = wasTruncated })
            .execute("correct", "t", correctInput())
        assertNotNull(reply.payload["outcomes"])
        assertTrue(truncated)
        // Retained bytes may end inside a UTF-8 character and decode as a replacement character.
        assertTrue(logSize <= 130)
    }

    @Test fun rejectsOversizedStdoutAndInvalidUtf8() = runBlocking {
        assertEquals(ProcessFailure.RESULT_TOO_LARGE, assertFailsWith<ProcessException> {
            client("stdout-flood", ProcessLimits(timeoutMs = 10000, maxResultBytes = 1024)).execute("correct", "t", correctInput())
        }.failure)
        assertEquals(ProcessFailure.IO_FAILED, assertFailsWith<ProcessException> {
            client("invalid-utf8").execute("correct", "t", correctInput())
        }.failure)
    }

    @Test fun rejectsRequestLimitBeforeLaunchAndReportsMissingExecutable() = runBlocking {
        val command = ProcessCommand(listOf("capstone-nonexistent-executable-9287"))
        assertEquals(ProcessFailure.REQUEST_TOO_LARGE, assertFailsWith<ProcessException> {
            JvmProcessRunner(ProcessLimits(maxRequestBytes = 4)).exchange(command, "0123456789")
        }.failure)
        assertEquals(ProcessFailure.START_FAILED, assertFailsWith<ProcessException> { JvmProcessRunner().exchange(command, "{}") }.failure)
    }

    @Test fun timeoutKillsChildEvenWhenItDoesNotReadLargeStdin() = runBlocking {
        withTempDirectory { root ->
            val pid = root.resolve("timeout.pid")
            val error = assertFailsWith<ProcessException> {
                JvmProcessRunner(ProcessLimits(timeoutMs = 2000)).exchange(command("stdin-block", pid), "x".repeat(3 * 1024 * 1024))
            }
            assertEquals(ProcessFailure.TIMEOUT, error.failure)
            assertTrue(Files.exists(pid))
            assertDead(Files.readString(pid).toLong())
        }
    }

    @Test fun cancellationKillsParentAndObservedDescendant() = runBlocking {
        withTempDirectory { root ->
            val pid = root.resolve("parent.pid")
            val childPid = Path.of(pid.toString() + ".child")
            val job = async(Dispatchers.Default) { JvmProcessRunner(ProcessLimits(timeoutMs = 30000)).exchange(command("spawn-child", pid), "{}") }
            try {
                awaitFile(childPid)
                job.cancel()
                assertFailsWith<CancellationException> { job.await() }
                assertDead(Files.readString(pid).toLong())
                assertDead(Files.readString(childPid).toLong())
            } finally { job.cancelAndJoin() }
        }
    }

    @Test fun pipelineCancellationDuringCorrectionPreservesSavedOriginal() = runBlocking {
        withTempDirectory { root ->
            val files = DesktopFileService(root)
            val audio = files.importAudio(createWav(root.resolve("input.wav")).ref())
            val repo = SnapshotJsonTranscriptRepository(root.resolve("transcripts"))
            val pid = root.resolve("correction.pid")
            val pipeline = SubprocessPipeline(client(), JsonSubprocessClient(command("hang", pid)), files::resolveAudio)
            val job = async(Dispatchers.Default) { pipeline.createUseCase(repo)(TranscriptionRequest("cancelled", audio)).toList() }
            try {
                awaitFile(pid)
                job.cancel()
                assertFailsWith<CancellationException> { job.await() }
                assertDead(Files.readString(pid).toLong())
                val saved = repo.find("cancelled")!!
                assertEquals(3, saved.transcript.segments.size)
                assertTrue(saved.candidates.isEmpty() && saved.correctionFailures.isEmpty())
                assertNull(saved.merged)
            } finally { job.cancelAndJoin() }
        }
    }

    @Test fun realProcessWholeErrorsAreDurableBeforeTranscriptAndDuringCorrectionAndMerge() = runBlocking {
        for (operation in listOf(com.example.capstone.domain.model.PipelineOperation.TRANSCRIBE,
            com.example.capstone.domain.model.PipelineOperation.CORRECT,
            com.example.capstone.domain.model.PipelineOperation.MERGE)) {
            withTempDirectory { root ->
                val files = DesktopFileService(root)
                val audio = files.importAudio(createWav(root.resolve("input.wav")).ref())
                val repo = SnapshotJsonTranscriptRepository(root.resolve("transcripts"))
                val errors = com.example.capstone.data.persistence.JsonPipelineFailureRepository(root.resolve("errors"))
                val pipeline = SubprocessPipeline(
                    client(if (operation == com.example.capstone.domain.model.PipelineOperation.TRANSCRIBE) "remote-error" else "success"),
                    client(if (operation == com.example.capstone.domain.model.PipelineOperation.CORRECT) "remote-error" else "success"),
                    files::resolveAudio,
                    client(if (operation == com.example.capstone.domain.model.PipelineOperation.MERGE) "remote-error" else "success"),
                )
                val run = pipeline.createUseCase(repo, errors)(TranscriptionRequest("whole-error", audio))
                if (operation == com.example.capstone.domain.model.PipelineOperation.CORRECT) {
                    val saved = run.toList().last().snapshot!!
                    assertTrue(saved.correctionFailures.all { it.code == "MODEL_UNAVAILABLE" && it.retryable == false })
                } else {
                    assertEquals(ProtocolFailure.REMOTE_ERROR, assertFailsWith<ProtocolException> { run.toList() }.failure)
                }
                val restored = com.example.capstone.data.persistence.JsonPipelineFailureRepository(root.resolve("errors")).latest()!!
                assertEquals(operation, restored.operation)
                assertEquals("whole-error", restored.transcriptId)
                assertEquals("MODEL_UNAVAILABLE", restored.error.code)
                assertEquals("모델이 없습니다.", restored.error.message)
                assertEquals(false, restored.error.retryable)
                assertNotNull(restored.requestId)
                if (operation == com.example.capstone.domain.model.PipelineOperation.TRANSCRIBE) assertNull(repo.latest())
                if (operation == com.example.capstone.domain.model.PipelineOperation.MERGE) {
                    assertNull(repo.latest()!!.merged)
                    assertEquals(2, repo.latest()!!.candidates.size)
                }
            }
        }
    }
    private fun correctInput() = buildJsonObject { put("targets", JsonArray(emptyList())); put("terms", JsonArray(emptyList())) }
    private fun client(mode: String = "success", limits: ProcessLimits = ProcessLimits(timeoutMs = 10000),
        reportLog: (String, String, Boolean) -> Unit = { _, _, _ -> }) = JsonSubprocessClient(command(mode), JvmProcessRunner(limits), reportLog)

    private fun command(mode: String, pid: Path? = null): ProcessCommand {
        val classes = listOf(FixtureWorker::class.java, Json::class.java, KSerializer::class.java, Unit::class.java)
        val classpath = classes.map { Path.of(it.protectionDomain.codeSource.location.toURI()).toString() }.distinct()
            .joinToString(java.io.File.pathSeparator)
        return ProcessCommand(listOf(FixtureWorker.javaExecutable(), "-cp", classpath, FixtureWorker::class.java.name, mode) +
            listOfNotNull(pid?.toString()))
    }

    private suspend fun awaitFile(path: Path) = withTimeout(15000) { while (!Files.exists(path) || Files.size(path) == 0L) delay(10) }
    private suspend fun assertDead(pid: Long) {
        withTimeout(3000) { while (ProcessHandle.of(pid).map { it.isAlive }.orElse(false)) delay(10) }
        assertFalse(ProcessHandle.of(pid).map { it.isAlive }.orElse(false))
    }
}
