package com.example.capstone.data.subprocess

import com.example.capstone.application.ProcessingStage
import com.example.capstone.application.StageProgress
import kotlinx.serialization.Serializable

/** Workers write `@@progress {"stage": "transcribe", "done": 3, "total": 12}` lines to stderr. */
const val PROGRESS_PREFIX = "@@progress "

@Serializable
private data class ProgressLine(val stage: String, val done: Int, val total: Int)

/** Null for ordinary log lines and malformed progress: progress is display-only and never fails a run. */
fun parseProgressLine(line: String): StageProgress? {
    if (!line.startsWith(PROGRESS_PREFIX)) return null
    val event = runCatching { wireJson.decodeFromString<ProgressLine>(line.removePrefix(PROGRESS_PREFIX)) }.getOrNull()
        ?: return null
    val stage = when (event.stage) {
        "transcribe" -> ProcessingStage.TRANSCRIBING
        "correct" -> ProcessingStage.CORRECTING
        else -> return null
    }
    return runCatching { StageProgress(stage, event.done, event.total) }.getOrNull()
}
