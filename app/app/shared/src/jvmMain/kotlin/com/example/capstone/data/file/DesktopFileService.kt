package com.example.capstone.data.file

import com.example.capstone.domain.model.AudioAsset
import com.example.capstone.domain.model.FileRef
import com.example.capstone.domain.service.FileService
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withContext
import java.net.URI
import java.nio.file.Files
import java.nio.file.Path
import java.security.MessageDigest
import java.util.UUID
import javax.sound.sampled.AudioFormat
import javax.sound.sampled.AudioSystem

class DesktopFileService(private val dataDirectory: Path) : FileService {
    override suspend fun importAudio(source: FileRef): AudioAsset = withContext(Dispatchers.IO) {
        val input = source.toLocalPath()
        require(Files.isRegularFile(input) && Files.isReadable(input)) { "음성 파일을 읽을 수 없습니다." }
        require(input.fileName.toString().endsWith(".wav", ignoreCase = true)) { "현재 PCM WAV 파일만 지원합니다." }
        val id = UUID.randomUUID().toString()
        val relative = "audio/$id.wav"
        val target = dataDirectory.resolve(relative)
        val digest = MessageDigest.getInstance("SHA-256")
        var bytes = 0L
        var duration = 0L
        writeAtomically(target) { temporary ->
            // Validate the copied bytes, so metadata and the managed asset always agree.
            Files.newInputStream(input).use { stream ->
                Files.newOutputStream(temporary).use { output ->
                    val buffer = ByteArray(64 * 1024)
                    while (true) {
                        currentCoroutineContext().ensureActive()
                        val count = stream.read(buffer)
                        if (count < 0) break
                        output.write(buffer, 0, count)
                        digest.update(buffer, 0, count)
                        bytes += count
                    }
                }
            }
            require(bytes > 0) { "빈 음성 파일입니다." }
            duration = pcmDuration(temporary)
        }
        AudioAsset(id, FileRef("managed:$relative"), input.fileName.toString(), bytes,
            digest.digest().joinToString("") { "%02x".format(it) }, duration)
    }

    override suspend fun writeText(destination: FileRef, text: String) = withContext(Dispatchers.IO) {
        writeAtomically(destination.toLocalPath()) { temporary -> Files.writeString(temporary, text, Charsets.UTF_8) }
    }

    /** Used by future B adapters; managed references cannot escape the audio directory. */
    fun resolveAudio(reference: FileRef): Path {
        require(reference.value.startsWith("managed:audio/")) { "관리되는 음성 참조가 아닙니다." }
        val audioRoot = dataDirectory.resolve("audio").toAbsolutePath().normalize()
        val path = dataDirectory.resolve(reference.value.removePrefix("managed:")).toAbsolutePath().normalize()
        require(path.startsWith(audioRoot) && path != audioRoot) { "잘못된 음성 참조입니다." }
        return path
    }

    private suspend fun pcmDuration(path: Path): Long {
        try {
            require(AudioSystem.getAudioFileFormat(path.toFile()).type == javax.sound.sampled.AudioFileFormat.Type.WAVE) {
                "WAV 컨테이너가 아닙니다. PCM WAV를 선택해 주세요."
            }
            AudioSystem.getAudioInputStream(path.toFile()).use { stream ->
                val format = stream.format
                require(format.encoding == AudioFormat.Encoding.PCM_SIGNED || format.encoding == AudioFormat.Encoding.PCM_UNSIGNED) {
                    "압축 WAV는 아직 지원하지 않습니다. PCM WAV를 선택해 주세요."
                }
                require(format.frameRate.isFinite() && format.frameRate > 0 && format.frameSize in 1..65536 && stream.frameLength > 0) { "WAV 음성 정보가 올바르지 않습니다." }
                var readBytes = 0L
                val buffer = ByteArray(format.frameSize * maxOf(1, 65536 / format.frameSize))
                while (true) {
                    currentCoroutineContext().ensureActive()
                    val count = stream.read(buffer)
                    if (count < 0) break
                    readBytes += count
                }
                require(readBytes == stream.frameLength * format.frameSize) { "WAV 음성 데이터가 잘렸습니다." }
                return (stream.frameLength * 1000.0 / format.frameRate).toLong().coerceAtLeast(1)
            }
        } catch (error: javax.sound.sampled.UnsupportedAudioFileException) {
            throw IllegalArgumentException("지원하지 않거나 손상된 WAV 파일입니다.", error)
        }
    }
}

internal fun FileRef.toLocalPath(): Path {
    val uri = URI(value)
    require(uri.scheme == "file") { "로컬 파일 참조가 아닙니다." }
    return Path.of(uri).toAbsolutePath().normalize()
}
