package com.example.capstone.application

import com.example.capstone.domain.model.*
import com.example.capstone.domain.repository.TranscriptRepository
import com.example.capstone.domain.repository.PipelineFailureRepository
import com.example.capstone.domain.service.*
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flow

enum class ProcessingStage { TRANSCRIBING, CORRECTING, MERGING, SAVING, COMPLETED }

data class ProcessingUpdate(
    val stage: ProcessingStage,
    val snapshot: TranscriptSnapshot? = null,
)

/** One collection runs one pipeline. UI recomposition must not collect this directly. */
class ProcessAudioUseCase(
    private val transcription: TranscriptionService,
    private val correction: CorrectionService,
    private val merger: TranscriptMergeService,
    private val repository: TranscriptRepository,
    private val failureRepository: PipelineFailureRepository? = null,
) {
    operator fun invoke(
        request: TranscriptionRequest,
        terms: List<String> = emptyList(),
    ): Flow<ProcessingUpdate> {
        // Capture per-run vocabulary before the caller can mutate its list.
        val correctionTerms = terms.toList()
        return flow {
            var operation = PipelineOperation.TRANSCRIBE
            failureRepository?.clear()
            try {
                emit(ProcessingUpdate(ProcessingStage.TRANSCRIBING))
                val original = transcription.transcribe(request)
                require(original.id == request.transcriptId && original.audio == request.audio) {
                    "전사 응답이 현재 요청과 일치하지 않습니다."
                }
                currentCoroutineContext().ensureActive()
                var snapshot = TranscriptSnapshot(original)
                repository.save(snapshot)

                val correctionTargets = original.segments.mapIndexedNotNull { index, segment ->
                    if (!segment.reviewDecision.required) return@mapIndexedNotNull null
                    fun contextAt(position: Int) = original.segments.getOrNull(position)?.let {
                        SegmentContext(it.id, it.originalText)
                    }?.let { listOf(it) } ?: emptyList()
                    CorrectionTarget(segment, contextAt(index - 1), contextAt(index + 1))
                }
                val targets = correctionTargets.map { it.segment }
                if (targets.isNotEmpty()) {
                    operation = PipelineOperation.CORRECT
                    emit(ProcessingUpdate(ProcessingStage.CORRECTING, snapshot))
                    val outcomes = try {
                        correction.correct(CorrectionRequest(original.id, correctionTargets, correctionTerms)).also {
                            validateCorrection(targets, it)
                        }
                    } catch (cancelled: CancellationException) {
                        throw cancelled
                    } catch (error: Exception) {
                        failureRepository.record(request.transcriptId, request.audio, PipelineOperation.CORRECT, error)
                        val info = error.toFailureInfo()
                        targets.map { CorrectionOutcome.Failed(it.id, info.message, info.code, info.retryable) }
                    }
                    currentCoroutineContext().ensureActive()
                    val candidates = outcomes.filterIsInstance<CorrectionOutcome.Corrected>()
                        .flatMap { it.candidates }
                    val selections = outcomes.filterIsInstance<CorrectionOutcome.Corrected>().map {
                        // MVP policy: use the provider's first candidate, without treating it as user-confirmed.
                        SegmentSelection(it.segmentId, it.candidates.first().id, SelectionOrigin.AUTOMATIC)
                    }
                    snapshot = snapshot.copy(
                        candidates = candidates,
                        selections = selections,
                        correctionFailures = outcomes.filterIsInstance<CorrectionOutcome.Failed>().map {
                            CorrectionFailure(it.segmentId, it.message, it.code, it.retryable)
                        },
                    )
                    repository.save(snapshot)
                }

                operation = PipelineOperation.MERGE
                emit(ProcessingUpdate(ProcessingStage.MERGING, snapshot))
                val merged = merger.merge(MergeRequest(original, snapshot.candidates, snapshot.selections))
                snapshot.copy(merged = merged).validate()
                currentCoroutineContext().ensureActive()
                snapshot = snapshot.copy(merged = merged)
                emit(ProcessingUpdate(ProcessingStage.SAVING, snapshot))
                repository.save(snapshot)
                emit(ProcessingUpdate(ProcessingStage.COMPLETED, snapshot))
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Exception) {
                failureRepository.record(request.transcriptId, request.audio, operation, error)
                throw error
            }
        }
    }

    private fun validateCorrection(targets: List<Segment>, outcomes: List<CorrectionOutcome>) {
        require(outcomes.map { it.segmentId }.toSet() == targets.map { it.id }.toSet() &&
            outcomes.size == targets.size) { "교정 응답의 구간이 요청과 일치하지 않습니다." }
        val candidates = outcomes.filterIsInstance<CorrectionOutcome.Corrected>().flatMap { outcome ->
            require(outcome.candidates.isNotEmpty()) { "교정 후보가 비어 있습니다." }
            require(outcome.candidates.all { it.segmentId == outcome.segmentId && it.id.isNotBlank() }) {
                "교정 후보의 구간 식별자가 올바르지 않습니다."
            }
            outcome.candidates
        }
        require(candidates.map { it.id }.distinct().size == candidates.size) { "교정 후보 ID가 중복되었습니다." }
    }

}
