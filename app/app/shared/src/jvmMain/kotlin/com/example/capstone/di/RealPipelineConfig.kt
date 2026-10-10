package com.example.capstone.di

import com.example.capstone.data.subprocess.ProcessCommand
import java.nio.file.Files
import java.nio.file.Path

/**
 * 실제 STT(B)·교정(C) 실행체 설정. 앱을 그냥 실행해도 저장소와 파이썬 가상환경을 자동으로 찾아 실제 모드로 켠다.
 * 찾지 못하면 null → 기존 Mock (팀원 PC에 파이썬 환경이 없어도 앱은 그대로 동작).
 *
 * 환경 변수로 덮어쓸 수 있다:
 * - CAPSTONE_PIPELINE: mock이면 강제로 Mock, real이면 아래 경로가 없을 때 오류
 * - CAPSTONE_PYTHON: 파이썬 실행 파일 (기본: 저장소/.venv-eval의 python)
 * - CAPSTONE_REPO: 저장소 루트 (기본: 실행 위치에서 위로 올라가며 midterm_eval/adapters/b_worker.py가 있는 폴더)
 * - CAPSTONE_TIMEOUT_MS: 작업별 제한 시간 (기본 8시간 — GPU 없는 노트북은 1시간 녹음 전사에 4~5시간 걸림)
 * - CAPSTONE_GLOSSARY: 교정 용어 목록 파일 (선택)
 */
data class RealPipelineConfig(
    val python: Path, val repo: Path, val timeoutMs: Long, val glossary: Path?,
    /** 사용자가 앱에서 편집하는 교정 지시문 (없으면 C가 기본 지시문 사용). */
    val promptFile: Path? = null,
) {
    val sttCommand: ProcessCommand
        get() = ProcessCommand(listOf(python.toString(), "-X", "utf8", worker(repo).toString()), repo.resolve("speech2text"))

    val correctionCommand: ProcessCommand
        get() = ProcessCommand(
            listOf(python.toString(), "-X", "utf8", repo.resolve("correction").resolve("main.py").toString()) +
                (promptFile?.let { listOf("--prompt-file", it.toString()) } ?: emptyList()) +
                (glossary?.let { listOf("--glossary", it.toString()) } ?: emptyList()),
            repo.resolve("correction"),
        )

    /** 팀 기본 지시문 — 사용자 사본의 초기값이자 '기본값 넣기'의 내용. */
    val defaultPromptFile: Path get() = repo.resolve("correction").resolve("prompts").resolve("default.txt")

    companion object {
        const val DEFAULT_TIMEOUT_MS = 8 * 60 * 60 * 1000L

        private fun worker(repo: Path): Path = repo.resolve("midterm_eval").resolve("adapters").resolve("b_worker.py")

        /** 실행 위치에서 위로 올라가며 저장소 루트를 찾는다. */
        fun findRepo(start: Path): Path? {
            var dir: Path? = start.toAbsolutePath().normalize()
            while (dir != null) {
                if (Files.isRegularFile(worker(dir))) return dir
                dir = dir.parent
            }
            return null
        }

        fun venvPython(repo: Path): Path? = listOf(
            repo.resolve(".venv-eval").resolve("Scripts").resolve("python.exe"),
            repo.resolve(".venv-eval").resolve("bin").resolve("python"),
        ).firstOrNull { Files.isRegularFile(it) }

        fun fromEnv(
            env: (String) -> String? = { System.getenv(it) },
            workingDirectory: Path = Path.of(System.getProperty("user.dir")),
        ): RealPipelineConfig? {
            val mode = env("CAPSTONE_PIPELINE")?.trim()?.lowercase()
            if (mode == "mock") return null
            val repo = env("CAPSTONE_REPO")?.trim()?.takeIf { it.isNotEmpty() }?.let { Path.of(it) } ?: findRepo(workingDirectory)
            val python = env("CAPSTONE_PYTHON")?.trim()?.takeIf { it.isNotEmpty() }?.let { Path.of(it) } ?: repo?.let(::venvPython)
            val usable = repo != null && python != null && Files.isRegularFile(python) && Files.isRegularFile(worker(repo))
            if (!usable) {
                // real을 명시했는데 경로가 없으면 조용히 Mock으로 가지 않고 알린다
                require(mode != "real") { "실제 모드 설정을 찾을 수 없습니다: 저장소=$repo, 파이썬=$python" }
                return null
            }
            val timeoutMs = env("CAPSTONE_TIMEOUT_MS")?.trim()?.toLongOrNull()?.takeIf { it > 0 } ?: DEFAULT_TIMEOUT_MS
            val glossary = env("CAPSTONE_GLOSSARY")?.trim()?.takeIf { it.isNotEmpty() }?.let { Path.of(it) }
            return RealPipelineConfig(python!!, repo!!, timeoutMs, glossary)
        }
    }
}
