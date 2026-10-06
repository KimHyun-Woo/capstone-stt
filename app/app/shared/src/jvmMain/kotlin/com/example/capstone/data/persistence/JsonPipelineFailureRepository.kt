package com.example.capstone.data.persistence

import com.example.capstone.data.file.writeAtomically
import com.example.capstone.domain.model.*
import com.example.capstone.domain.repository.PipelineFailureRepository
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import java.nio.file.Files
import java.nio.file.Path

/** Latest failed call, including failures before a Transcript exists. It is never resumed automatically. */
class JsonPipelineFailureRepository(private val directory: Path) : PipelineFailureRepository {
    private val mutex = Mutex()
    private val path get() = directory.resolve("latest.json")
    private val json = Json { prettyPrint = true; encodeDefaults = true; ignoreUnknownKeys = true }

    override suspend fun save(failure: PipelineFailure) = withContext(Dispatchers.IO) {
        mutex.withLock {
            val text = json.encodeToString(FailureDocument.from(failure))
            writeAtomically(path) { Files.writeString(it, text, Charsets.UTF_8) }
        }
    }

    override suspend fun latest(): PipelineFailure? = withContext(Dispatchers.IO) {
        mutex.withLock {
            if (!Files.exists(path)) return@withLock null
            val document = json.decodeFromString<FailureDocument>(Files.readString(path, Charsets.UTF_8))
            require(document.schemaVersion == "1.0") { "지원하지 않는 오류 저장 버전: ${document.schemaVersion}" }
            document.toDomain()
        }
    }

    override suspend fun clear() = withContext(Dispatchers.IO) {
        mutex.withLock { Files.deleteIfExists(path); Unit }
    }
}

@Serializable
private data class FailureDocument(
    @SerialName("schema_version") val schemaVersion: String,
    val transcriptId: String,
    val audio: FailureAudioData,
    val operation: String,
    val error: FailureInfoData,
    val requestId: String?,
) {
    fun toDomain() = PipelineFailure(transcriptId, audio.toDomain(), PipelineOperation.valueOf(operation),
        FailureInfo(error.code, error.message, error.retryable), requestId)

    companion object {
        fun from(value: PipelineFailure) = FailureDocument("1.0", value.transcriptId,
            FailureAudioData.from(value.audio), value.operation.name,
            FailureInfoData(value.error.code, value.error.message, value.error.retryable), value.requestId)
    }
}

@Serializable private data class FailureInfoData(val code: String?, val message: String, val retryable: Boolean?)
@Serializable private data class FailureAudioData(
    val id: String, val fileRef: String, val displayName: String,
    val sizeBytes: Long?, val sha256: String?, val durationMs: Long?,
) {
    fun toDomain() = AudioAsset(id, FileRef(fileRef), displayName, sizeBytes, sha256, durationMs)
    companion object {
        fun from(value: AudioAsset) = FailureAudioData(value.id, value.file.value, value.displayName,
            value.sizeBytes, value.sha256, value.durationMs)
    }
}
