package com.example.capstone.application

import com.example.capstone.domain.model.*
import com.example.capstone.domain.repository.PipelineFailureRepository
import com.example.capstone.domain.service.ServiceException
import com.example.capstone.domain.service.toFailureInfo
import kotlinx.coroutines.CancellationException

/** Do not replace the original service exception when diagnostic storage also fails. */
internal suspend fun PipelineFailureRepository?.record(
    transcriptId: String,
    audio: AudioAsset,
    operation: PipelineOperation,
    error: Exception,
) {
    if (this == null || error is CancellationException) return
    try {
        save(PipelineFailure(transcriptId, audio, operation, error.toFailureInfo(), (error as? ServiceException)?.requestId))
    } catch (cancelled: CancellationException) {
        throw cancelled
    } catch (storage: Exception) {
        error.addSuppressed(storage)
    }
}

class LoadLatestFailureUseCase(private val repository: PipelineFailureRepository) {
    suspend operator fun invoke() = repository.latest()
}
