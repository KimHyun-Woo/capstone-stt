package com.example.capstone

import androidx.lifecycle.ViewModelStore
import com.example.capstone.application.ProcessAudioUseCase
import com.example.capstone.data.file.FileCorrectionPromptStore
import com.example.capstone.data.mock.*
import com.example.capstone.data.persistence.InMemoryTranscriptRepository
import com.example.capstone.di.RealPipelineConfig
import com.example.capstone.presentation.transcription.TranscriptionViewModel
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.*
import java.nio.file.Files
import java.nio.file.Path
import kotlin.test.*

@OptIn(ExperimentalCoroutinesApi::class)
class PromptEditorTest {
    private fun defaults(): Pair<Path, Path> {
        val dir = Files.createTempDirectory("prompt-store")
        val default = dir.resolve("default.txt")
        Files.writeString(default, "﻿너는 교정기다.\n규칙을 지킨다.\n")
        return dir.resolve("app").resolve("correction_prompt.txt") to default
    }

    @Test fun seedsTheDefaultOnceAndKeepsUserEdits(): Unit = runBlocking {
        val (user, default) = defaults()
        val store = FileCorrectionPromptStore(user, default)
        store.seed()
        assertEquals("너는 교정기다.\n규칙을 지킨다.", store.load())
        store.save("고유명사만 고친다.")
        store.seed()
        assertEquals("고유명사만 고친다.", store.load())
        assertEquals("고유명사만 고친다.\n", Files.readString(user))
        assertEquals("너는 교정기다.\n규칙을 지킨다.", store.defaultText())
        assertFailsWith<IllegalArgumentException> { store.save("  ") }
    }

    @Test fun correctionCommandPassesThePromptFileBeforeTheGlossary() {
        val repo = Path.of("repo")
        val config = RealPipelineConfig(Path.of("python"), repo, 1000, Path.of("terms.txt"), Path.of("prompt.txt"))
        assertEquals(listOf("--prompt-file", "prompt.txt", "--glossary", "terms.txt"), config.correctionCommand.arguments.takeLast(4))
        assertEquals(repo.resolve("correction").resolve("prompts").resolve("default.txt"), config.defaultPromptFile)
        assertFalse("--prompt-file" in config.copy(promptFile = null).correctionCommand.arguments)
    }

    @Test fun viewModelEditsClearsRestoresAndSavesThePrompt() = runTest {
        Dispatchers.setMain(UnconfinedTestDispatcher(testScheduler))
        val viewModels = ViewModelStore()
        try {
            val (user, default) = defaults()
            val store = FileCorrectionPromptStore(user, default)
            val useCase = ProcessAudioUseCase(MockTranscriptionService(0), MockCorrectionService(0),
                MockTranscriptMergeService(0), InMemoryTranscriptRepository())
            val model = TranscriptionViewModel(useCase, MockAudio.asset, correctionPrompt = store) { "prompt-test" }
            viewModels.put("subject", model)
            assertTrue(model.state.value.promptEditable)

            // The store reads files on Dispatchers.IO, so wait for the state rather than virtual time.
            model.openPromptEditor()
            val editor = assertNotNull(model.state.first { it.promptEditor != null && it.fileActivity == null }.promptEditor)
            assertEquals("너는 교정기다.\n규칙을 지킨다.", editor.text)
            assertEquals(editor.text, editor.defaultText)

            // Cleared and saved empty: refused, editor stays open with the reason.
            model.savePrompt("")
            assertNotNull(model.state.value.promptEditor?.error)

            model.savePrompt("새 지시문: 용어 목록의 표기만 맞춘다.")
            model.state.first { it.promptEditor == null && it.fileActivity == null }
            assertEquals("새 지시문: 용어 목록의 표기만 맞춘다.", store.load())

            model.openPromptEditor()
            assertEquals("새 지시문: 용어 목록의 표기만 맞춘다.",
                model.state.first { it.promptEditor != null && it.fileActivity == null }.promptEditor?.text)
            model.closePromptEditor()
            assertNull(model.state.value.promptEditor)
        } finally {
            viewModels.clear()
            Dispatchers.resetMain()
        }
    }

    @Test fun mockModeHasNoPromptEditor() {
        val model = TranscriptionViewModel(ProcessAudioUseCase(MockTranscriptionService(0), MockCorrectionService(0),
            MockTranscriptMergeService(0), InMemoryTranscriptRepository()), MockAudio.asset)
        assertFalse(model.state.value.promptEditable)
        model.openPromptEditor()
        assertNull(model.state.value.promptEditor)
    }
}
