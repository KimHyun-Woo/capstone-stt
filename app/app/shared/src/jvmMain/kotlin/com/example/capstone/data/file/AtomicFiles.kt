package com.example.capstone.data.file

import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import java.nio.channels.FileChannel
import java.nio.file.AtomicMoveNotSupportedException
import java.nio.file.Files
import java.nio.file.Path
import java.nio.file.StandardCopyOption.ATOMIC_MOVE
import java.nio.file.StandardCopyOption.REPLACE_EXISTING
import java.nio.file.StandardOpenOption.WRITE

/** Keep the previous file intact until a fully written temporary file is ready. */
internal suspend fun writeAtomically(target: Path, write: suspend (Path) -> Unit) {
    val parent = target.toAbsolutePath().parent
    Files.createDirectories(parent)
    val temporary = Files.createTempFile(parent, ".capstone-", ".tmp")
    try {
        write(temporary)
        FileChannel.open(temporary, WRITE).use { it.force(true) }
        currentCoroutineContext().ensureActive()
        try {
            Files.move(temporary, target, ATOMIC_MOVE, REPLACE_EXISTING)
        } catch (_: AtomicMoveNotSupportedException) {
            Files.move(temporary, target, REPLACE_EXISTING)
        }
    } finally {
        Files.deleteIfExists(temporary)
    }
}
