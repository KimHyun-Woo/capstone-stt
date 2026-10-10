package com.example.capstone.domain.repository

import com.example.capstone.domain.model.PipelineFailure

/** Latest whole-call diagnostic only; no persistent processing queue or automatic resume. */
interface PipelineFailureRepository {
    suspend fun save(failure: PipelineFailure)
    suspend fun latest(): PipelineFailure?
    suspend fun clear()
}
