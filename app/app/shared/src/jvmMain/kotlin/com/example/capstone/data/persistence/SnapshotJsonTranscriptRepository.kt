package com.example.capstone.data.persistence

import com.example.capstone.data.file.writeAtomically
import com.example.capstone.domain.model.TranscriptSnapshot
import com.example.capstone.domain.model.validate
import com.example.capstone.domain.repository.TranscriptRepository
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import java.nio.file.Files
import java.nio.file.Path

class SnapshotJsonTranscriptRepository(private val directory: Path) : TranscriptRepository {
    private val mutex = Mutex()

    override suspend fun save(snapshot: TranscriptSnapshot) = withContext(Dispatchers.IO) {
        mutex.withLock {
            snapshot.validate()
            val path = pathFor(snapshot.transcript.id)
            if (Files.exists(path)) {
                require(read(path).transcript == snapshot.transcript) { "원본 전사 구간은 변경할 수 없습니다." }
            }
            val text = SnapshotCodec.encode(snapshot)
            writeAtomically(path) { Files.writeString(it, text, Charsets.UTF_8) }
        }
    }

    override suspend fun find(transcriptId: String): TranscriptSnapshot? = withContext(Dispatchers.IO) {
        mutex.withLock { pathFor(transcriptId).let { if (Files.exists(it)) read(it) else null } }
    }

    override suspend fun latest(): TranscriptSnapshot? = withContext(Dispatchers.IO) {
        mutex.withLock {
            if (!Files.exists(directory)) return@withLock null
            val newest = Files.list(directory).use { files ->
                files.filter { Files.isRegularFile(it) && it.fileName.toString().endsWith(".json") }
                    .max(compareBy<Path> { Files.getLastModifiedTime(it).toMillis() }.thenBy { it.fileName.toString() })
                    .orElse(null)
            }
            newest?.let { read(it) }
        }
    }

    private fun pathFor(id: String): Path {
        require(id.matches(Regex("[A-Za-z0-9_-]{1,128}"))) { "잘못된 전사 식별자입니다." }
        return directory.resolve("$id.json")
    }

    private fun read(path: Path): TranscriptSnapshot {
        try {
            return SnapshotCodec.decode(Files.readString(path, Charsets.UTF_8)).also {
                require(path.fileName.toString() == "${it.transcript.id}.json") { "저장 파일의 식별자가 일치하지 않습니다." }
            }
        } catch (error: Exception) {
            throw IllegalStateException("저장 결과를 읽을 수 없습니다 (${path.fileName}): ${error.message}", error)
        }
    }
}
