package com.example.capstone

import com.example.capstone.di.RealPipelineConfig
import java.nio.file.Files
import kotlin.test.*

class RealPipelineConfigTest {
    @Test fun withoutEnvironmentTheMockPipelineIsKept() {
        assertNull(RealPipelineConfig.fromEnv { null })
        assertNull(RealPipelineConfig.fromEnv { if (it == "CAPSTONE_PIPELINE") "mock" else null })
    }

    @Test fun realPipelineBuildsSttAndCorrectionCommands() {
        val root = Files.createTempDirectory("capstone-real")
        try {
            val python = Files.createFile(root.resolve("python.exe"))
            Files.createDirectories(root.resolve("midterm_eval").resolve("adapters"))
            Files.createFile(root.resolve("midterm_eval").resolve("adapters").resolve("b_worker.py"))
            val env = mapOf("CAPSTONE_PIPELINE" to "real", "CAPSTONE_PYTHON" to python.toString(),
                "CAPSTONE_REPO" to root.toString(), "CAPSTONE_GLOSSARY" to "terms.txt")
            val config = assertNotNull(RealPipelineConfig.fromEnv { env[it] })
            assertEquals(1_800_000L, config.timeoutMs)
            assertEquals(python.toString(), config.sttCommand.arguments.first())
            assertTrue(config.sttCommand.arguments.last().endsWith("b_worker.py"))
            assertEquals(root.resolve("speech2text"), config.sttCommand.workingDirectory)
            assertEquals(listOf("--glossary", "terms.txt"), config.correctionCommand.arguments.takeLast(2))
            assertEquals(root.resolve("correction"), config.correctionCommand.workingDirectory)
            assertFailsWith<IllegalArgumentException> {
                RealPipelineConfig.fromEnv { (env + ("CAPSTONE_REPO" to root.resolve("없음").toString()))[it] }
            }
        } finally {
            root.toFile().deleteRecursively()
        }
    }
}
