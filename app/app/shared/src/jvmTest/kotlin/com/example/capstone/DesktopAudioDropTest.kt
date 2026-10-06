package com.example.capstone

import androidx.lifecycle.ViewModelStore
import com.example.capstone.application.ImportAudioUseCase
import com.example.capstone.application.ProcessAudioUseCase
import com.example.capstone.data.file.DesktopFileService
import com.example.capstone.data.mock.*
import com.example.capstone.data.persistence.InMemoryTranscriptRepository
import com.example.capstone.domain.model.FileRef
import com.example.capstone.presentation.file.handleAudioDrop
import com.example.capstone.presentation.transcription.TranscriptionViewModel
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.*
import kotlinx.coroutines.withTimeout
import java.awt.datatransfer.*
import java.io.File
import java.nio.file.Files
import kotlin.test.*

@OptIn(ExperimentalCoroutinesApi::class)
class DesktopAudioDropTest {
    @Test fun droppedWavUsesExistingImportAndPreservesOriginalFile() = runBlocking {
        Dispatchers.setMain(UnconfinedTestDispatcher())
        val store = ViewModelStore()
        try {
            withTempDirectory { root ->
                val input = createWav(root.resolve("한글 녹음 with spaces.WAV"))
                val files = DesktopFileService(root.resolve("managed"))
                val model = model(files)
                store.put("model", model)
                val accepted = handleAudioDrop(FileListTransfer(listOf(input.toFile())), !model.state.value.isBusy,
                    model::importFile, model::reportFileError)
                assertTrue(accepted)
                withTimeout(5000) { model.state.first { !it.isBusy && it.hasAudio } }
                assertEquals(input.fileName.toString(), model.state.value.audioName)
                assertFalse(model.state.value.fileError)
                assertTrue(Files.exists(input))
                Files.list(root.resolve("managed/audio")).use { stream ->
                    val copied = stream.findFirst().orElseThrow()
                    assertContentEquals(Files.readAllBytes(input), Files.readAllBytes(copied))
                }
            }
        } finally { store.clear(); Dispatchers.resetMain() }
    }

    @Test fun busyDropDoesNotReadNativeDataOrReplaceCurrentAudio() = runTest {
        Dispatchers.setMain(StandardTestDispatcher(testScheduler))
        val store = ViewModelStore()
        try {
            val repo = InMemoryTranscriptRepository()
            val model = TranscriptionViewModel(ProcessAudioUseCase(MockTranscriptionService(100), MockCorrectionService(100),
                MockTranscriptMergeService(100), repo), MockAudio.asset)
            store.put("model", model)
            model.start()
            var read = false
            val transfer = object : Transferable {
                override fun getTransferDataFlavors() = arrayOf(DataFlavor.javaFileListFlavor)
                override fun isDataFlavorSupported(flavor: DataFlavor) = true
                override fun getTransferData(flavor: DataFlavor): Any { read = true; error("Must not read while busy") }
            }
            var imported = false
            assertFalse(handleAudioDrop(transfer, !model.state.value.isBusy, { imported = true }, model::reportFileError))
            assertFalse(read || imported)
            assertEquals(MockAudio.asset.displayName, model.state.value.audioName)
            assertTrue(model.state.value.fileError)
            assertTrue(model.state.value.isProcessing)
            model.cancel()
            advanceUntilIdle()
        } finally { store.clear(); Dispatchers.resetMain() }
    }

    @Test fun rejectsMultipleFilesWrongExtensionAndNonFileContentWithoutImport() {
        var imported: FileRef? = null
        var message: String? = null
        val receive: (FileRef) -> Unit = { imported = it }
        val report: (String) -> Unit = { message = it }
        assertFalse(handleAudioDrop(FileListTransfer(listOf(File("a.wav"), File("b.wav"))), true, receive, report))
        assertTrue(message!!.contains("1개"))
        assertFalse(handleAudioDrop(FileListTransfer(listOf(File("audio.mp3"))), true, receive, report))
        assertTrue(message.contains("PCM WAV"))
        assertFalse(handleAudioDrop(StringSelection("file:///audio.wav"), true, receive, report))
        assertNull(imported)
    }

    @Test fun failedCopyNegotiationNeverImportsFile() {
        var imported = false
        var message: String? = null
        assertFalse(handleAudioDrop(FileListTransfer(listOf(File("a.wav"))), true, { imported = true }, { message = it }, acceptCopy = { false }))
        assertFalse(imported)
        assertTrue(message!!.contains("복사"))
    }

    @Test fun corruptDroppedWavReportsImportErrorWithoutSelectingAudio() = runBlocking {
        Dispatchers.setMain(UnconfinedTestDispatcher())
        val store = ViewModelStore()
        try {
            withTempDirectory { root ->
                val broken = Files.writeString(root.resolve("broken.wav"), "not audio")
                val model = model(DesktopFileService(root.resolve("managed")))
                store.put("model", model)
                assertTrue(handleAudioDrop(FileListTransfer(listOf(broken.toFile())), true, model::importFile, model::reportFileError))
                withTimeout(5000) { model.state.first { !it.isBusy && it.fileError } }
                assertFalse(model.state.value.hasAudio)
                assertTrue(Files.exists(broken))
            }
        } finally { store.clear(); Dispatchers.resetMain() }
    }

    private fun model(files: DesktopFileService) = TranscriptionViewModel(
        ProcessAudioUseCase(MockTranscriptionService(0), MockCorrectionService(0), MockTranscriptMergeService(0), InMemoryTranscriptRepository()),
        null, importAudio = ImportAudioUseCase(files),
    )
}

private class FileListTransfer(private val files: List<File>) : Transferable {
    override fun getTransferDataFlavors() = arrayOf(DataFlavor.javaFileListFlavor)
    override fun isDataFlavorSupported(flavor: DataFlavor) = flavor == DataFlavor.javaFileListFlavor
    override fun getTransferData(flavor: DataFlavor): Any {
        if (!isDataFlavorSupported(flavor)) throw UnsupportedFlavorException(flavor)
        return files
    }
}
