package com.example.capstone

import com.example.capstone.application.ExportTranscriptUseCase
import com.example.capstone.application.ProcessAudioUseCase
import com.example.capstone.data.mock.JsonMockTranscriptionService
import com.example.capstone.data.mock.MockCorrectionService
import com.example.capstone.data.mock.MockTranscriptMergeService
import com.example.capstone.data.persistence.SnapshotJsonTranscriptRepository
import com.example.capstone.di.DesktopAppContainer
import com.example.capstone.domain.service.TranscriptionRequest
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.test.runTest
import java.nio.file.Files
import kotlin.test.*

class JsonMockTranscriptTest {
    @Test fun packagedLongFixtureCompletesCorrectionPersistenceAndExport() = runTest {
        withTempDirectory { root ->
            val container = DesktopAppContainer(root.resolve("data"))
            val audio = container.files.importAudio(createWav(root.resolve("스크롤 확인.wav")).ref())
            val updates = ProcessAudioUseCase(JsonMockTranscriptionService(0), MockCorrectionService(0),
                MockTranscriptMergeService(0), container.repository)(TranscriptionRequest("long-json", audio)).toList()
            val snapshot = assertNotNull(updates.last().snapshot)
            assertEquals(audio, snapshot.transcript.audio)
            assertTrue(snapshot.transcript.segments.size >= 30)
            assertEquals(11, snapshot.transcript.segments.count { it.reviewDecision.required })
            assertEquals(10, snapshot.candidates.size)
            assertTrue(snapshot.correctionFailures.isEmpty())
            assertNull(snapshot.transcript.segments.single { it.id == "s-25" }.confidence)
            assertTrue(snapshot.transcript.segments.single { it.id == "s-32" }.originalText.contains("패팻과 레이그"))
            val merged = assertNotNull(snapshot.merged)
            assertTrue(merged.segments.single { it.segmentId == "s-32" }.text.contains("FeFET과 RAG"))
            assertEquals(snapshot.transcript.segments.single { it.id == "s-24" }.originalText,
                merged.segments.single { it.segmentId == "s-24" }.text)
            assertTrue(merged.text.length > 2500)
            assertEquals(snapshot, SnapshotJsonTranscriptRepository(root.resolve("data/transcripts")).latest())
            val export = root.resolve("긴 전사.txt")
            ExportTranscriptUseCase(container.repository, container.files)("long-json", export.ref())
            assertEquals(merged.text + "\n", Files.readString(export, Charsets.UTF_8))
        }
    }
}
