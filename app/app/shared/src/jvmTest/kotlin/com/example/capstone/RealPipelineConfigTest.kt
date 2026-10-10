package com.example.capstone

import com.example.capstone.di.RealPipelineConfig
import java.nio.file.Files
import java.nio.file.Path
import kotlin.test.*

class RealPipelineConfigTest {
    private fun withRepo(block: (repo: Path, python: Path) -> Unit) {
        val repo = Files.createTempDirectory("capstone-real")
        try {
            Files.createDirectories(repo.resolve("midterm_eval").resolve("adapters"))
            Files.createFile(repo.resolve("midterm_eval").resolve("adapters").resolve("b_worker.py"))
            val scripts = Files.createDirectories(repo.resolve(".venv-eval").resolve("Scripts"))
            val python = Files.createFile(scripts.resolve("python.exe"))
            block(repo, python)
        } finally {
            repo.toFile().deleteRecursively()
        }
    }

    @Test fun mockIsKeptWhenForcedOrWhenNothingIsFound() {
        withRepo { repo, _ ->
            assertNull(RealPipelineConfig.fromEnv({ if (it == "CAPSTONE_PIPELINE") "mock" else null }, repo))
        }
        val empty = Files.createTempDirectory("capstone-empty")
        try {
            assertNull(RealPipelineConfig.fromEnv({ null }, empty))
            assertFailsWith<IllegalArgumentException> {
                RealPipelineConfig.fromEnv({ if (it == "CAPSTONE_PIPELINE") "real" else null }, empty)
            }
        } finally {
            empty.toFile().deleteRecursively()
        }
    }

    @Test fun repoAndVenvAreFoundFromTheAppFolder() = withRepo { repo, python ->
        val appDir = Files.createDirectories(repo.resolve("app").resolve("app").resolve("desktopApp"))
        val config = assertNotNull(RealPipelineConfig.fromEnv({ null }, appDir))
        assertEquals(repo.toAbsolutePath().normalize(), config.repo)
        assertEquals(python.toString(), config.sttCommand.arguments.first())
        assertTrue(config.sttCommand.arguments.last().endsWith("b_worker.py"))
        assertEquals(config.repo.resolve("speech2text"), config.sttCommand.workingDirectory)
        assertEquals(config.repo.resolve("correction"), config.correctionCommand.workingDirectory)
        assertEquals(RealPipelineConfig.DEFAULT_TIMEOUT_MS, config.timeoutMs)
    }

    @Test fun environmentOverridesGlossaryAndTimeout() = withRepo { repo, _ ->
        val env = mapOf("CAPSTONE_GLOSSARY" to "terms.txt", "CAPSTONE_TIMEOUT_MS" to "600000")
        val config = assertNotNull(RealPipelineConfig.fromEnv({ env[it] }, repo))
        assertEquals(listOf("--glossary", "terms.txt"), config.correctionCommand.arguments.takeLast(2))
        assertEquals(600_000L, config.timeoutMs)
    }
}
