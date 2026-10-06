package com.example.capstone.application

import com.example.capstone.domain.model.*
import com.example.capstone.domain.repository.TranscriptRepository
import com.example.capstone.domain.repository.PipelineFailureRepository
import kotlinx.coroutines.CancellationException
import com.example.capstone.domain.service.MergeRequest
import com.example.capstone.domain.service.TranscriptMergeService
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive

/** Re-merge through B's contract; commit only after the complete result is validated. */
class ReviewSegmentUseCase(
    private val merger: TranscriptMergeService,
    private val repository: TranscriptRepository,
    private val failureRepository: PipelineFailureRepository? = null,
) {
    suspend operator fun invoke(transcriptId: String, segmentId: String, candidateId: String?): TranscriptSnapshot {
        val previous = requireNotNull(repository.find(transcriptId)) { "저장된 전사 결과를 찾을 수 없습니다." }
        previous.validate()
        require(previous.merged != null) { "병합이 완료된 결과만 검토할 수 있습니다." }
        val segment = requireNotNull(previous.transcript.segments.find { it.id == segmentId }) { "검토 구간을 찾을 수 없습니다." }
        require(segment.reviewDecision.required) { "검토 대상 구간이 아닙니다." }
        require(candidateId == null || previous.candidates.any { it.id == candidateId && it.segmentId == segmentId }) {
            "현재 구간의 교정 후보가 아닙니다."
        }
        val selection = SegmentSelection(segmentId, candidateId, SelectionOrigin.USER)
        if (previous.selections.find { it.segmentId == segmentId } == selection) return previous
        failureRepository?.clear()
        val updated = previous.copy(
            selections = previous.selections.filterNot { it.segmentId == segmentId } + selection,
            merged = null,
        )
        val result = try {
            val merged = merger.merge(MergeRequest(updated.transcript, updated.candidates, updated.selections))
            updated.copy(merged = merged).also { it.validate() }
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (error: Exception) {
            failureRepository.record(transcriptId, previous.transcript.audio, PipelineOperation.MERGE, error)
            throw error
        }
        currentCoroutineContext().ensureActive()
        repository.save(result)
        return result
    }
}
