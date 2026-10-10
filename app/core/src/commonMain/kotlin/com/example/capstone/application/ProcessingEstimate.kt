package com.example.capstone.application

import kotlin.math.max

/** Worker-reported progress inside one stage, e.g. STT chunk 3 of 12 or correction target 2 of 5. */
data class StageProgress(val stage: ProcessingStage, val done: Int, val total: Int) {
    init { require(total >= 0 && done in 0..total) }
}

/**
 * This PC's speed, as seconds of processing per second of audio for each stage.
 * [startupSeconds] is the model load before the first STT chunk. [measured] is false until a real run finishes.
 */
data class SpeedProfile(
    val transcribeRtf: Double,
    val correctRtf: Double,
    val startupSeconds: Double,
    val measured: Boolean,
) {
    init { require(transcribeRtf > 0 && correctRtf >= 0 && startupSeconds >= 0) }

    fun totalSeconds(audioSeconds: Double) = startupSeconds + audioSeconds * (transcribeRtf + correctRtf)

    /** Blend a finished run into the profile. A long startup on the first run is usually the model download. */
    fun updatedWith(run: RunTiming): SpeedProfile {
        fun blend(old: Double, new: Double) = if (measured) (old + new) / 2 else new
        val transcribe = run.transcribeSeconds?.let { blend(transcribeRtf, it / run.audioSeconds) } ?: transcribeRtf
        val correct = run.correctSeconds?.let { blend(correctRtf, it / run.audioSeconds) } ?: correctRtf
        val startup = run.startupSeconds?.takeIf { it <= max(startupSeconds * 4, 60.0) }
            ?.let { blend(startupSeconds, it) } ?: startupSeconds
        return SpeedProfile(transcribe, correct, startup, measured = true)
    }
}

/** Stage durations of one finished run. Null means the stage did not run or had no progress events. */
data class RunTiming(
    val audioSeconds: Double,
    val startupSeconds: Double?,
    val transcribeSeconds: Double?,
    val correctSeconds: Double?,
)

interface SpeedProfileStore {
    fun load(): SpeedProfile
    fun save(profile: SpeedProfile)
}

data class ProcessingEstimate(
    val stage: ProcessingStage,
    val progress: StageProgress?,
    val elapsedSeconds: Double,
    val remainingSeconds: Double,
) {
    /** Share of the whole run that is done; never reaches 1 before the pipeline completes. */
    val fraction: Float get() = (elapsedSeconds / (elapsedSeconds + remainingSeconds).coerceAtLeast(1e-6))
        .coerceIn(0.0, 0.99).toFloat()
}

/**
 * Tracks one pipeline run. Before a stage reports progress the [profile] predicts its length;
 * once chunks finish, the observed time per chunk predicts the rest. Times are seconds on one monotonic clock.
 */
class ProcessingTracker(
    private val audioSeconds: Double,
    private val profile: SpeedProfile,
    private val startedAt: Double,
) {
    private var stage = ProcessingStage.TRANSCRIBING
    private val stageStart = mutableMapOf(ProcessingStage.TRANSCRIBING to startedAt)
    private val stageEnd = mutableMapOf<ProcessingStage, Double>()
    private val loopStart = mutableMapOf<ProcessingStage, Double>()
    private val latest = mutableMapOf<ProcessingStage, Pair<StageProgress, Double>>()

    fun onStage(next: ProcessingStage, at: Double) {
        if (next == stage) return
        stageEnd[stage] = at
        stage = next
        stageStart.getOrPut(next) { at }
    }

    fun onProgress(progress: StageProgress, at: Double) {
        if (progress.stage != stage) return
        if (progress.done == 0) loopStart.getOrPut(stage) { at }
        latest[stage] = progress to at
    }

    fun estimate(at: Double): ProcessingEstimate {
        val remaining = when (stage) {
            ProcessingStage.TRANSCRIBING -> remainingTranscribe(at) + audioSeconds * profile.correctRtf
            ProcessingStage.CORRECTING -> remainingInLoop(ProcessingStage.CORRECTING, at, audioSeconds * profile.correctRtf)
            else -> 0.0
        }
        return ProcessingEstimate(stage, latest[stage]?.first, at - startedAt, remaining)
    }

    fun timing(): RunTiming {
        val sttStart = stageStart.getValue(ProcessingStage.TRANSCRIBING)
        val sttLoop = loopStart[ProcessingStage.TRANSCRIBING]
        val sttEnd = stageEnd[ProcessingStage.TRANSCRIBING]
        val correctStart = stageStart[ProcessingStage.CORRECTING]
        val correctEnd = stageEnd[ProcessingStage.CORRECTING]
        return RunTiming(
            audioSeconds,
            startupSeconds = sttLoop?.let { it - sttStart },
            transcribeSeconds = if (sttEnd != null) sttEnd - (sttLoop ?: sttStart) else null,
            correctSeconds = if (correctStart != null && correctEnd != null) correctEnd - correctStart else null,
        )
    }

    private fun remainingTranscribe(at: Double): Double {
        val planned = audioSeconds * profile.transcribeRtf
        if (ProcessingStage.TRANSCRIBING !in loopStart) {
            // Still loading the model: expected startup left, then the whole audio.
            val loading = at - stageStart.getValue(ProcessingStage.TRANSCRIBING)
            return max(profile.startupSeconds - loading, 0.0) + planned
        }
        return remainingInLoop(ProcessingStage.TRANSCRIBING, at, planned)
    }

    private fun remainingInLoop(target: ProcessingStage, at: Double, planned: Double): Double {
        val begin = loopStart[target] ?: stageStart.getValue(target)
        val (progress, reportedAt) = latest[target] ?: return max(planned - (at - begin), 0.0)
        if (progress.done == 0 || progress.total == 0) return max(planned - (at - begin), 0.0)
        val perItem = (reportedAt - begin) / progress.done
        return max(perItem * (progress.total - progress.done) - (at - reportedAt), 0.0)
    }
}
