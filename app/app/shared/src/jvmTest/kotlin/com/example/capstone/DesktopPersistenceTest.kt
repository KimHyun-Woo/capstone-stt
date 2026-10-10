package com.example.capstone

import com.example.capstone.application.ExportTranscriptUseCase
import com.example.capstone.application.ImportAudioUseCase
import com.example.capstone.application.ProcessAudioUseCase
import com.example.capstone.data.file.DesktopFileService
import com.example.capstone.data.file.writeAtomically
import com.example.capstone.data.mock.*
import com.example.capstone.data.persistence.SnapshotJsonTranscriptRepository
import com.example.capstone.domain.model.*
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.test.runTest
import java.io.ByteArrayInputStream
import java.nio.file.Files
import java.nio.file.Path
import java.nio.file.attribute.FileTime
import javax.sound.sampled.*
import kotlin.test.*

class DesktopPersistenceTest {
    @Test
    fun importsRealPcmWavIntoManagedStorageWithMetadata() = runTest {
        withTempDirectory { root ->
            val input = createWav(root.resolve("강의 음성.wav"))
            val files = DesktopFileService(root.resolve("data"))
            val asset = ImportAudioUseCase(files)(input.ref())
            assertEquals("강의 음성.wav", asset.displayName)
            assertEquals(1000L, asset.durationMs)
            assertEquals(Files.size(input), asset.sizeBytes)
            assertEquals(64, asset.sha256?.length)
            assertContentEquals(Files.readAllBytes(input), Files.readAllBytes(files.resolveAudio(asset.file)))
            Files.delete(input)
            assertTrue(Files.isRegularFile(files.resolveAudio(asset.file)))
            assertFailsWith<IllegalArgumentException> { files.resolveAudio(FileRef("managed:audio/../../outside.wav")) }
        }
    }

    @Test
    fun rejectsUnsupportedCorruptAndTruncatedAudioWithoutCommittingAsset() = runTest {
        withTempDirectory { root ->
            val files = DesktopFileService(root.resolve("data"))
            val unsupported = Files.writeString(root.resolve("sound.mp3"), "not audio")
            assertFailsWith<IllegalArgumentException> { files.importAudio(unsupported.ref()) }
            val corrupt = Files.writeString(root.resolve("sound.wav"), "not audio")
            assertFailsWith<IllegalArgumentException> { files.importAudio(corrupt.ref()) }
            val disguised = root.resolve("aiff-disguised.wav")
            AudioInputStream(ByteArrayInputStream(ByteArray(32000)), AudioFormat(16000f, 16, 1, true, true), 16000).use {
                AudioSystem.write(it, AudioFileFormat.Type.AIFF, disguised.toFile())
            }
            assertFailsWith<IllegalArgumentException> { files.importAudio(disguised.ref()) }
            val valid = createWav(root.resolve("truncated.wav"))
            Files.write(valid, Files.readAllBytes(valid).dropLast(100).toByteArray())
            assertFailsWith<IllegalArgumentException> { files.importAudio(valid.ref()) }
            Files.list(root.resolve("data/audio")).use { assertEquals(0L, it.count()) }
        }
    }

    @Test
    fun pipelineRoundTripsAcrossRepositoryInstancesAndExportsUtf8() = runTest {
        withTempDirectory { root ->
            val files = DesktopFileService(root.resolve("data"))
            val audio = files.importAudio(createWav(root.resolve("실제 입력.wav")).ref())
            val repository = SnapshotJsonTranscriptRepository(root.resolve("data/transcripts"))
            val expected = ProcessAudioUseCase(MockTranscriptionService(0), MockCorrectionService(0),
                MockTranscriptMergeService(0), repository)(com.example.capstone.domain.service.TranscriptionRequest("round-trip", audio))
                .toList().last().snapshot!!
            val restarted = SnapshotJsonTranscriptRepository(root.resolve("data/transcripts"))
            assertEquals(expected, restarted.latest())
            assertEquals(expected, restarted.find("round-trip"))
            assertTrue(Files.readString(root.resolve("data/transcripts/round-trip.json")).contains("\"schema_version\": \"1.0\""))
            val export = root.resolve("한국어 결과.txt")
            ExportTranscriptUseCase(restarted, files)("round-trip", export.ref())
            assertEquals(expected.merged!!.text + "\n", Files.readString(export, Charsets.UTF_8))
            assertEquals("패팻 소자의 특성을 설명합니다.", expected.transcript.segments[1].originalText)
        }
    }

    @Test
    fun rejectsOriginalMutationInvalidLinksAndUnsafeIdsKeepingPreviousSnapshot() = runTest {
        withTempDirectory { root ->
            val repository = SnapshotJsonTranscriptRepository(root)
            val original = original("safe-id")
            repository.save(original)
            val changed = original.copy(transcript = original.transcript.copy(segments = original.transcript.segments.map {
                it.copy(originalText = "overwritten")
            }))
            assertFailsWith<IllegalArgumentException> { repository.save(changed) }
            assertFailsWith<IllegalArgumentException> { repository.save(original.copy(selections = listOf(SegmentSelection("s-1", "missing", SelectionOrigin.AUTOMATIC)))) }
            assertFailsWith<IllegalArgumentException> { repository.find("../escape") }
            assertEquals(original, repository.find("safe-id"))
        }
    }

    @Test
    fun restoresPartialAndFailedCorrectionSnapshotsAndRefusesIncompleteExport() = runTest {
        withTempDirectory { root ->
            val repository = SnapshotJsonTranscriptRepository(root.resolve("transcripts"))
            val partial = original("partial").copy(correctionFailures = listOf(CorrectionFailure("s-2", "C 응답 실패")))
            repository.save(partial)
            assertEquals(partial, SnapshotJsonTranscriptRepository(root.resolve("transcripts")).latest())
            val destination = Files.writeString(root.resolve("existing.txt"), "기존 파일")
            assertFailsWith<IllegalArgumentException> { ExportTranscriptUseCase(repository, DesktopFileService(root))("partial", destination.ref()) }
            assertEquals("기존 파일", Files.readString(destination))
        }
    }

    @Test
    fun reportsCorruptOrFutureVersionWithoutReplacingIt() = runTest {
        withTempDirectory { root ->
            val repository = SnapshotJsonTranscriptRepository(root)
            assertNull(repository.latest())
            repository.save(original("valid"))
            val future = root.resolve("valid.json")
            val unsupported = Files.readString(future).replace("\"1.0\"", "\"99.0\"")
            Files.writeString(future, unsupported)
            assertFailsWith<IllegalStateException> { repository.latest() }
            assertFailsWith<IllegalStateException> { repository.save(original("valid")) }
            assertEquals(unsupported, Files.readString(future))
            Files.writeString(future, "{corrupt")
            assertFailsWith<IllegalStateException> { repository.find("valid") }
            assertEquals("{corrupt", Files.readString(future))
        }
    }

    @Test
    fun latestUsesMostRecentlySavedSnapshotAndIgnoresTemporaryFiles() = runTest {
        withTempDirectory { root ->
            val repository = SnapshotJsonTranscriptRepository(root)
            val first = original("first")
            val second = original("second")
            repository.save(first)
            repository.save(second)
            Files.setLastModifiedTime(root.resolve("first.json"), FileTime.fromMillis(1000))
            Files.setLastModifiedTime(root.resolve("second.json"), FileTime.fromMillis(2000))
            Files.writeString(root.resolve(".capstone-unfinished.tmp"), "unfinished")
            assertEquals(second, repository.latest())
        }
    }

    @Test
    fun failedAndCancelledAtomicWritePreservePreviousFileAndCleanTemporaryFiles() = runTest {
        withTempDirectory { root ->
            val target = Files.writeString(root.resolve("result.txt"), "기존 결과")
            assertFailsWith<IllegalStateException> { writeAtomically(target) {
                Files.writeString(it, "중간 데이터")
                error("write failed")
            } }
            assertFailsWith<CancellationException> { writeAtomically(target) {
                Files.writeString(it, "중간 데이터")
                throw CancellationException("cancelled")
            } }
            assertEquals("기존 결과", Files.readString(target))
            Files.list(root).use { assertEquals(1L, it.count()) }
        }
    }

    private suspend fun original(id: String) = TranscriptSnapshot(MockTranscriptionService(0)
        .transcribe(com.example.capstone.domain.service.TranscriptionRequest(id, MockAudio.asset)))
}

internal fun createWav(path: Path): Path {
    val format = AudioFormat(16000f, 16, 1, true, false)
    AudioInputStream(ByteArrayInputStream(ByteArray(32000)), format, 16000).use {
        AudioSystem.write(it, AudioFileFormat.Type.WAVE, path.toFile())
    }
    return path
}

internal fun Path.ref() = FileRef(toAbsolutePath().toUri().toString())

internal suspend fun withTempDirectory(block: suspend (Path) -> Unit) {
    val root = Files.createTempDirectory("capstone-test-")
    try {
        block(root)
    } finally {
        // Delete only this test-owned directory, using paths discovered beneath it.
        Files.walk(root).use { stream -> stream.sorted(Comparator.reverseOrder()).forEach { Files.deleteIfExists(it) } }
    }
}
