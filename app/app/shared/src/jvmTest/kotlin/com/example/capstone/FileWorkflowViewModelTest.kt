package com.example.capstone

import androidx.lifecycle.ViewModelStore
import com.example.capstone.application.*
import com.example.capstone.data.mock.*
import com.example.capstone.data.persistence.InMemoryTranscriptRepository
import com.example.capstone.domain.model.*
import com.example.capstone.domain.service.*
import com.example.capstone.presentation.transcription.*
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.*
import kotlin.test.*

@OptIn(ExperimentalCoroutinesApi::class)
class FileWorkflowViewModelTest {
    @Test
    fun importPassesSelectedReferenceAndBlocksProcessingUntilComplete() = runTest {
        Dispatchers.setMain(StandardTestDispatcher(testScheduler))
        val store = ViewModelStore()
        try {
            val gate = CompletableDeferred<Unit>()
            var imports = 0
            var received: FileRef? = null
            val files = object : FileService {
                override suspend fun importAudio(source: FileRef): AudioAsset {
                    imports++
                    received = source
                    gate.await()
                    return MockAudio.asset.copy(displayName = "사용자 음성.wav")
                }
                override suspend fun writeText(destination: FileRef, text: String) = Unit
            }
            val repository = InMemoryTranscriptRepository()
            val model = TranscriptionViewModel(pipeline(repository), audio = null, importAudio = ImportAudioUseCase(files)) { "import-test" }
            store.put("model", model)
            assertFalse(model.state.value.canStart)
            val selected = FileRef("file:///chosen.wav")
            model.importFile(selected)
            model.importFile(selected)
            model.start()
            assertEquals(1, imports)
            assertEquals(selected, received)
            assertTrue(model.state.value.isBusy)
            gate.complete(Unit)
            advanceUntilIdle()
            assertEquals("사용자 음성.wav", model.state.value.audioName)
            assertTrue(model.state.value.canStart)
            model.start()
            advanceUntilIdle()
            assertEquals(ProcessingStatus.COMPLETED, model.state.value.status)
        } finally { store.clear(); Dispatchers.resetMain() }
    }

    @Test
    fun failedImportAndExportKeepExistingTranscriptVisible() = runTest {
        Dispatchers.setMain(StandardTestDispatcher(testScheduler))
        val store = ViewModelStore()
        try {
            val repository = InMemoryTranscriptRepository()
            val files = object : FileService {
                override suspend fun importAudio(source: FileRef): AudioAsset = error("손상된 음성")
                override suspend fun writeText(destination: FileRef, text: String): Unit = error("쓰기 실패")
            }
            val model = TranscriptionViewModel(pipeline(repository), MockAudio.asset,
                importAudio = ImportAudioUseCase(files), exportTranscript = ExportTranscriptUseCase(repository, files)) { "keep-result" }
            store.put("model", model)
            model.start()
            advanceUntilIdle()
            val before = model.state.value
            model.importFile(FileRef("broken"))
            advanceUntilIdle()
            assertEquals(before.rows, model.state.value.rows)
            assertEquals(before.audioName, model.state.value.audioName)
            assertTrue(model.state.value.fileError)
            assertFalse(model.state.value.isBusy)
            model.exportTo(FileRef("destination"))
            advanceUntilIdle()
            assertEquals(before.mergedText, model.state.value.mergedText)
            assertEquals("쓰기 실패", model.state.value.fileMessage)
            assertTrue(model.state.value.canExport)
        } finally { store.clear(); Dispatchers.resetMain() }
    }

    @Test
    fun restoresCompletedSnapshotAndExportsMergedTextThroughUseCase() = runTest {
        Dispatchers.setMain(StandardTestDispatcher(testScheduler))
        val store = ViewModelStore()
        try {
            val repository = InMemoryTranscriptRepository()
            pipeline(repository)(TranscriptionRequest("saved", MockAudio.asset)).collect {}
            var written: String? = null
            val files = object : FileService {
                override suspend fun importAudio(source: FileRef) = MockAudio.asset
                override suspend fun writeText(destination: FileRef, text: String) { written = text }
            }
            val model = TranscriptionViewModel(pipeline(repository), null, exportTranscript = ExportTranscriptUseCase(repository, files),
                loadLatest = LoadLatestTranscriptUseCase(repository))
            store.put("model", model)
            model.restoreLatest()
            advanceUntilIdle()
            assertEquals(ProcessingStatus.COMPLETED, model.state.value.status)
            assertEquals(4, model.state.value.rows.size)
            assertTrue(model.state.value.canExport)
            model.exportTo(FileRef("destination"))
            advanceUntilIdle()
            assertEquals(model.state.value.mergedText + "\n", written)
        } finally { store.clear(); Dispatchers.resetMain() }
    }

    @Test
    fun restoresIntermediateSnapshotWithoutClaimingCompletionOrExportability() = runTest {
        Dispatchers.setMain(StandardTestDispatcher(testScheduler))
        val store = ViewModelStore()
        try {
            val repository = InMemoryTranscriptRepository()
            repository.save(TranscriptSnapshot(MockTranscriptionService(0).transcribe(TranscriptionRequest("partial", MockAudio.asset))))
            val model = TranscriptionViewModel(pipeline(repository), null, loadLatest = LoadLatestTranscriptUseCase(repository))
            store.put("model", model)
            model.restoreLatest()
            advanceUntilIdle()
            assertEquals(ProcessingStatus.RESTORED_PARTIAL, model.state.value.status)
            assertEquals(4, model.state.value.rows.size)
            assertFalse(model.state.value.canExport)
            assertTrue(model.state.value.canStart)
        } finally { store.clear(); Dispatchers.resetMain() }
    }

    private fun pipeline(repository: InMemoryTranscriptRepository) = ProcessAudioUseCase(
        MockTranscriptionService(0), MockCorrectionService(0), MockTranscriptMergeService(0), repository)
}
