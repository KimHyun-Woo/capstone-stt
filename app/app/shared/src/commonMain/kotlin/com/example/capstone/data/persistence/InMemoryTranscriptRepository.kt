package com.example.capstone.data.persistence

import com.example.capstone.domain.model.TranscriptSnapshot
import com.example.capstone.domain.model.validate
import com.example.capstone.domain.repository.TranscriptRepository
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

/** Session-only storage; Snapshot JSON and Room will implement the same core contract. */
class InMemoryTranscriptRepository : TranscriptRepository {
    private val mutex = Mutex()
    private val snapshots = mutableMapOf<String, TranscriptSnapshot>()
    private var latestId: String? = null

    override suspend fun save(snapshot: TranscriptSnapshot) = mutex.withLock {
        snapshot.validate()
        val previous = snapshots[snapshot.transcript.id]
        require(previous == null || previous.transcript == snapshot.transcript) {
            "이미 저장한 원본 전사 결과는 변경할 수 없습니다."
        }
        snapshots[snapshot.transcript.id] = snapshot.detached()
        latestId = snapshot.transcript.id
    }

    override suspend fun find(transcriptId: String): TranscriptSnapshot? = mutex.withLock {
        snapshots[transcriptId]?.detached()
    }

    override suspend fun latest(): TranscriptSnapshot? = mutex.withLock { snapshots[latestId]?.detached() }

    // A caller may pass a MutableList through a read-only List reference. Keep private copies.
    private fun TranscriptSnapshot.detached() = copy(
        transcript = transcript.copy(segments = transcript.segments.map {
            it.copy(reviewDecision = it.reviewDecision.copy(reasons = it.reviewDecision.reasons.toList()))
        }),
        candidates = candidates.toList(),
        selections = selections.toList(),
        correctionFailures = correctionFailures.toList(),
        merged = merged?.let { it.copy(segments = it.segments.toList()) },
    )
}
