package com.example.capstone.di

import com.example.capstone.data.subprocess.ProcessCommand
import java.nio.file.Files
import java.nio.file.Path

/**
 * 환경 변수로 실제 STT(B)·교정(C) 실행체를 켠다. CAPSTONE_PIPELINE=real이 아니면 null → 기존 Mock 그대로.
 *
 * - CAPSTONE_PYTHON: 파이썬 실행 파일 (STT·교정 의존성이 설치된 가상환경)
 * - CAPSTONE_REPO: 저장소 루트 (speech2text/, correction/, midterm_eval/adapters/b_worker.py가 있는 곳)
 * - CAPSTONE_TIMEOUT_MS: 작업별 제한 시간 (기본 30분 — GPU 없는 PC에서 긴 녹음 전사용)
 * - CAPSTONE_GLOSSARY: 교정 용어 목록 파일 (선택)
 *
 * 실행 예: midterm_eval/scripts/run_app_real.ps1
 */
data class RealPipelineConfig(val python: Path, val repo: Path, val timeoutMs: Long, val glossary: Path?) {
    val sttCommand: ProcessCommand
        get() = ProcessCommand(
            listOf(python.toString(), "-X", "utf8", repo.resolve("midterm_eval").resolve("adapters").resolve("b_worker.py").toString()),
            repo.resolve("speech2text"),
        )

    val correctionCommand: ProcessCommand
        get() = ProcessCommand(
            listOf(python.toString(), "-X", "utf8", repo.resolve("correction").resolve("main.py").toString()) +
                (glossary?.let { listOf("--glossary", it.toString()) } ?: emptyList()),
            repo.resolve("correction"),
        )

    companion object {
        fun fromEnv(env: (String) -> String? = { System.getenv(it) }): RealPipelineConfig? {
            if (env("CAPSTONE_PIPELINE")?.trim()?.lowercase() != "real") return null
            val python = Path.of(requireNotNull(env("CAPSTONE_PYTHON")) { "CAPSTONE_PYTHON(파이썬 실행 파일 경로)이 필요합니다." })
            val repo = Path.of(requireNotNull(env("CAPSTONE_REPO")) { "CAPSTONE_REPO(저장소 경로)가 필요합니다." })
            require(Files.isRegularFile(python)) { "파이썬을 찾을 수 없습니다: $python" }
            require(Files.isRegularFile(repo.resolve("midterm_eval").resolve("adapters").resolve("b_worker.py"))) {
                "저장소 경로가 올바르지 않습니다: $repo"
            }
            val timeoutMs = env("CAPSTONE_TIMEOUT_MS")?.trim()?.toLongOrNull()?.takeIf { it > 0 } ?: 1_800_000L
            val glossary = env("CAPSTONE_GLOSSARY")?.trim()?.takeIf { it.isNotEmpty() }?.let { Path.of(it) }
            return RealPipelineConfig(python, repo, timeoutMs, glossary)
        }
    }
}
