package com.example.capstone.domain.model

/** null retryable means unknown (legacy storage or a local failure), never an inferred false. */
data class FailureInfo(val code: String?, val message: String, val retryable: Boolean?) {
    init {
        require(code == null || code.isNotBlank())
        require(message.isNotBlank())
    }
}

enum class PipelineOperation { TRANSCRIBE, CORRECT, MERGE }

/** A failed call can exist before any Transcript. This is diagnostic data, not a durable Job. */
data class PipelineFailure(
    val transcriptId: String,
    val audio: AudioAsset,
    val operation: PipelineOperation,
    val error: FailureInfo,
    val requestId: String? = null,
) {
    init {
        require(transcriptId.isNotBlank())
        require(requestId == null || requestId.isNotBlank())
    }
}
