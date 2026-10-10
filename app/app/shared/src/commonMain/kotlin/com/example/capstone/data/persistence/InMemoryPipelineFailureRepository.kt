package com.example.capstone.data.persistence

import com.example.capstone.domain.model.PipelineFailure
import com.example.capstone.domain.repository.PipelineFailureRepository
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

class InMemoryPipelineFailureRepository : PipelineFailureRepository {
    private val mutex = Mutex()
    private var failure: PipelineFailure? = null
    override suspend fun save(failure: PipelineFailure) = mutex.withLock { this.failure = failure }
    override suspend fun latest(): PipelineFailure? = mutex.withLock { failure }
    override suspend fun clear() = mutex.withLock { failure = null }
}
