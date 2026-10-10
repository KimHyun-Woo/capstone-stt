package com.example.capstone.data.subprocess

import com.example.capstone.domain.model.FailureInfo
import com.example.capstone.domain.service.ServiceException
import kotlinx.serialization.KSerializer
import kotlinx.serialization.SerializationException
import kotlinx.serialization.descriptors.PrimitiveKind
import kotlinx.serialization.descriptors.PrimitiveSerialDescriptor
import kotlinx.serialization.encoding.Decoder
import kotlinx.serialization.encoding.Encoder
import kotlinx.serialization.json.JsonDecoder
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import java.util.UUID

internal val wireJson = Json { encodeDefaults = true; ignoreUnknownKeys = true }
const val PIPELINE_SCHEMA_VERSION = "1.0"
enum class ProtocolFailure { NON_ZERO_EXIT, INVALID_JSON, IDENTITY_MISMATCH, INVALID_ENVELOPE, REMOTE_ERROR, INVALID_PAYLOAD }
class ProtocolException(
    val failure: ProtocolFailure,
    message: String,
    cause: Throwable? = null,
    errorInfo: FailureInfo = FailureInfo("PROTOCOL_${failure.name}", message, null),
    requestId: String? = null,
) : ServiceException(errorInfo, cause, requestId)

@Serializable
internal data class WireRequest(
    @SerialName("schema_version") val schemaVersion: String,
    @SerialName("request_id") val requestId: String,
    @SerialName("transcript_id") val transcriptId: String,
    val operation: String, val payload: JsonObject,
)

@Serializable
internal data class WireResponse(
    @SerialName("schema_version") val schemaVersion: String,
    @SerialName("request_id") val requestId: String,
    @SerialName("transcript_id") val transcriptId: String,
    val operation: String, val status: String,
    val producer: Producer? = null, val payload: JsonObject? = null, val error: RemoteError? = null,
)
@Serializable data class Producer(
    @SerialName("model_version") val modelVersion: String,
    @SerialName("config_version") val configVersion: String,
)
@Serializable internal data class RemoteError(
    val code: String, val message: String,
    @Serializable(with = StrictBooleanSerializer::class) val retryable: Boolean,
) {
    fun toDomain() = FailureInfo(code, message, retryable)
}
data class ProtocolReply(val payload: JsonObject, val producer: Producer)

/** Only the data adapter sees JSON. Log reporting is separate from result decoding. */
class JsonSubprocessClient(
    private val command: ProcessCommand,
    private val runner: ProcessRunner = JvmProcessRunner(),
    private val reportLog: (operation: String, text: String, truncated: Boolean) -> Unit = { _, _, _ -> },
    private val newRequestId: () -> String = { UUID.randomUUID().toString() },
) {
    suspend fun execute(operation: String, transcriptId: String, payload: JsonObject): ProtocolReply {
        require(operation in setOf("transcribe", "correct", "merge") && transcriptId.isNotBlank())
        val requestId = newRequestId().also { require(it.isNotBlank()) }
        val request = WireRequest(PIPELINE_SCHEMA_VERSION, requestId, transcriptId, operation, payload)
        val result = runner.exchange(command, wireJson.encodeToString(request))
        // Diagnostic sinks cannot corrupt a successful pipeline response.
        runCatching { reportLog(operation, result.stderr, result.logTruncated) }
        if (result.exitCode != 0) throw ProtocolException(ProtocolFailure.NON_ZERO_EXIT, "$operation 모듈이 종료 코드 ${result.exitCode}로 실패했습니다.")
        val response = try { wireJson.decodeFromString<WireResponse>(result.stdout) } catch (error: Exception) {
            throw ProtocolException(ProtocolFailure.INVALID_JSON, "$operation 모듈의 JSON 응답이 올바르지 않습니다.", error)
        }
        if (response.schemaVersion != PIPELINE_SCHEMA_VERSION || response.requestId != requestId ||
            response.transcriptId != transcriptId || response.operation != operation) {
            throw ProtocolException(ProtocolFailure.IDENTITY_MISMATCH, "$operation 응답 버전 또는 식별자가 요청과 일치하지 않습니다.")
        }
        if (response.status == "error") {
            val error = response.error
            if (error == null || error.code.isBlank() || error.message.isBlank() || response.payload != null) {
                throw ProtocolException(ProtocolFailure.INVALID_ENVELOPE, "$operation 모듈의 실패 응답 형식이 올바르지 않습니다.")
            }
            throw ProtocolException(ProtocolFailure.REMOTE_ERROR, error.message,
                errorInfo = error.toDomain(), requestId = requestId)
        }
        val producer = response.producer
        if (response.status != "success" || response.error != null || response.payload == null || producer == null ||
            producer.modelVersion.isBlank() || producer.configVersion.isBlank()) {
            throw ProtocolException(ProtocolFailure.INVALID_ENVELOPE, "$operation 모듈의 성공 응답 형식이 올바르지 않습니다.")
        }
        return ProtocolReply(response.payload, producer)
    }
}

internal inline fun <T> decodePayload(operation: String, block: () -> T): T = try { block() } catch (error: Exception) {
    throw ProtocolException(ProtocolFailure.INVALID_PAYLOAD, "$operation 모듈의 결과 내용이 계약과 일치하지 않습니다: ${error.message}", error)
}

/** JSON booleans only: do not let quoted "true"/"false" turn into retry permission. */
internal object StrictBooleanSerializer : KSerializer<Boolean> {
    override val descriptor = PrimitiveSerialDescriptor("StrictBoolean", PrimitiveKind.BOOLEAN)
    override fun serialize(encoder: Encoder, value: Boolean) = encoder.encodeBoolean(value)
    override fun deserialize(decoder: Decoder): Boolean {
        val element = (decoder as? JsonDecoder)?.decodeJsonElement()
            ?: throw SerializationException("retryable requires a JSON boolean")
        val primitive = element as? JsonPrimitive
            ?: throw SerializationException("retryable requires a JSON boolean")
        return if (!primitive.isString) primitive.booleanOrNull
            ?: throw SerializationException("retryable requires a JSON boolean")
        else throw SerializationException("retryable requires a JSON boolean")
    }
}
