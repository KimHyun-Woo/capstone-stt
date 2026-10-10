package com.example.capstone.data.subprocess

import com.example.capstone.domain.model.FailureInfo
import com.example.capstone.domain.service.ServiceException
import kotlinx.coroutines.*
import java.io.ByteArrayOutputStream
import java.io.InputStream
import java.nio.ByteBuffer
import java.nio.charset.CodingErrorAction
import java.nio.file.Path
import java.util.concurrent.*

data class ProcessCommand(val arguments: List<String>, val workingDirectory: Path? = null) {
    init { require(arguments.isNotEmpty() && arguments.all { it.isNotBlank() }) }
}

data class ProcessLimits(
    val timeoutMs: Long = 120_000,
    val maxRequestBytes: Int = 8 * 1024 * 1024,
    val maxResultBytes: Int = 8 * 1024 * 1024,
    val maxLogBytes: Int = 64 * 1024,
) {
    init { require(timeoutMs > 0 && maxRequestBytes > 0 && maxResultBytes > 0 && maxLogBytes > 0) }
}

data class ProcessResult(val exitCode: Int, val stdout: String, val stderr: String, val logTruncated: Boolean)
enum class ProcessFailure { START_FAILED, TIMEOUT, REQUEST_TOO_LARGE, RESULT_TOO_LARGE, IO_FAILED }
class ProcessException(val failure: ProcessFailure, message: String, cause: Throwable? = null) :
    ServiceException(FailureInfo("PROCESS_${failure.name}", message, null), cause)

/** Single-result transport boundary. NDJSON can later use a separate event reader. */
fun interface ProcessRunner {
    suspend fun exchange(command: ProcessCommand, requestJson: String): ProcessResult
}

/** [onStderrLine] sees each stderr line as it arrives (progress events); the retained log is unchanged. */
class JvmProcessRunner(
    private val limits: ProcessLimits = ProcessLimits(),
    private val onStderrLine: ((String) -> Unit)? = null,
) : ProcessRunner {
    override suspend fun exchange(command: ProcessCommand, requestJson: String): ProcessResult = withContext(Dispatchers.IO) {
        val request = requestJson.toByteArray(Charsets.UTF_8)
        if (request.size > limits.maxRequestBytes) throw ProcessException(ProcessFailure.REQUEST_TOO_LARGE, "모듈 요청 크기 제한을 초과했습니다.")
        currentCoroutineContext().ensureActive()
        // Explicit arguments, no shell interpolation or stderr/stdout redirection.
        val process = try {
            ProcessBuilder(command.arguments).apply { command.workingDirectory?.let { directory(it.toFile()) } }.start()
        } catch (error: Exception) {
            throw ProcessException(ProcessFailure.START_FAILED, "모듈 프로세스를 실행할 수 없습니다.", error)
        }
        val children = mutableSetOf<ProcessHandle>()
        val executor = Executors.newFixedThreadPool(3) { task -> Thread(task, "capstone-process-io").apply { isDaemon = true } }
        try {
            val stdout = executor.submit(Callable { capture(process.inputStream, limits.maxResultBytes, strict = true) })
            val stderr = executor.submit(Callable { capture(process.errorStream, limits.maxLogBytes, strict = false, onStderrLine) })
            val stdin = executor.submit(Callable {
                process.outputStream.use { it.write(request); it.flush() } // EOF marks the complete request.
            })
            val result = withTimeoutOrNull(limits.timeoutMs) {
                while (process.isAlive) {
                    process.descendants().use { stream -> stream.forEach { children.add(it) } }
                    if (stdout.isDone) stdout.checkedGet()
                    if (stderr.isDone) stderr.checkedGet()
                    delay(10)
                }
                // Readers must drain through EOF even after the process exits.
                while (!stdout.isDone || !stderr.isDone || !stdin.isDone) {
                    if (stdout.isDone) stdout.checkedGet()
                    if (stderr.isDone) stderr.checkedGet()
                    delay(10)
                }
                val code = process.exitValue()
                // A failing child may close stdin early; report its exit rather than a broken pipe.
                if (code == 0) stdin.checkedGet()
                val output = stdout.checkedGet()
                val log = stderr.checkedGet()
                val decoded = try {
                    Charsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT)
                        .onUnmappableCharacter(CodingErrorAction.REPORT).decode(ByteBuffer.wrap(output.bytes)).toString()
                } catch (error: Exception) {
                    throw ProcessException(ProcessFailure.IO_FAILED, "모듈 stdout이 UTF-8이 아닙니다.", error)
                }
                ProcessResult(code, decoded, log.bytes.toString(Charsets.UTF_8), log.truncated)
            }
            result ?: throw ProcessException(ProcessFailure.TIMEOUT, "모듈 응답 제한 시간(${limits.timeoutMs}ms)을 초과했습니다.")
        } finally {
            // Kill before closing pipes: closing a pipe being read by another thread can block.
            runCatching { process.descendants().use { stream -> stream.forEach { children.add(it) } } }
            children.forEach { child -> runCatching { if (child.isAlive) child.destroyForcibly() } }
            if (process.isAlive) process.destroyForcibly()
            runCatching { process.waitFor(2, TimeUnit.SECONDS) }
            runCatching { process.outputStream.close() }
            runCatching { process.inputStream.close() }
            runCatching { process.errorStream.close() }
            executor.shutdownNow()
        }
    }

    private data class Capture(val bytes: ByteArray, val truncated: Boolean)
    private fun capture(stream: InputStream, limit: Int, strict: Boolean, onLine: ((String) -> Unit)? = null): Capture = stream.use {
        val kept = ByteArrayOutputStream(minOf(limit, 8192))
        val buffer = ByteArray(8192)
        val line = ByteArrayOutputStream()
        fun emitLine() {
            // A faulty listener must not stop draining the child's stderr.
            runCatching { onLine?.invoke(line.toString(Charsets.UTF_8).trimEnd('\r')) }
            line.reset()
        }
        var truncated = false
        while (true) {
            val count = it.read(buffer)
            if (count < 0) break
            if (onLine != null) for (index in 0 until count) {
                val byte = buffer[index]
                if (byte == '\n'.code.toByte()) emitLine() else if (line.size() < MAX_LINE_BYTES) line.write(byte.toInt())
            }
            val room = limit - kept.size()
            if (count > room) {
                if (strict) throw ProcessException(ProcessFailure.RESULT_TOO_LARGE, "모듈 stdout 크기 제한을 초과했습니다.")
                truncated = true
            }
            kept.write(buffer, 0, minOf(count, room))
        }
        if (line.size() > 0) emitLine()
        Capture(kept.toByteArray(), truncated)
    }

    private companion object { const val MAX_LINE_BYTES = 4096 }

    private fun <T> Future<T>.checkedGet(): T = try { get() } catch (error: ExecutionException) {
        val cause = error.cause
        if (cause is ProcessException) throw cause
        throw ProcessException(ProcessFailure.IO_FAILED, "모듈 입출력에 실패했습니다.", cause ?: error)
    }
}
