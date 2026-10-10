package com.example.capstone.data.persistence

import com.example.capstone.application.SpeedProfile
import com.example.capstone.application.SpeedProfileStore
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import java.nio.file.Files
import java.nio.file.Path
import java.nio.file.StandardCopyOption.REPLACE_EXISTING

/** This PC's measured speed, kept next to the transcripts. Unreadable or missing → [default]. */
class JsonSpeedProfileStore(private val path: Path, private val default: SpeedProfile) : SpeedProfileStore {
    @Serializable
    private data class Stored(
        val transcribeRtf: Double, val correctRtf: Double, val startupSeconds: Double, val measured: Boolean,
    )

    private val json = Json { ignoreUnknownKeys = true; prettyPrint = true }

    override fun load(): SpeedProfile = runCatching {
        val stored = json.decodeFromString<Stored>(Files.readString(path))
        SpeedProfile(stored.transcribeRtf, stored.correctRtf, stored.startupSeconds, stored.measured)
    }.getOrDefault(default)

    override fun save(profile: SpeedProfile) {
        Files.createDirectories(path.toAbsolutePath().parent)
        val temporary = Files.createTempFile(path.toAbsolutePath().parent, ".speed-", ".tmp")
        try {
            Files.writeString(temporary, json.encodeToString(
                Stored(profile.transcribeRtf, profile.correctRtf, profile.startupSeconds, profile.measured)))
            Files.move(temporary, path, REPLACE_EXISTING)
        } finally {
            Files.deleteIfExists(temporary)
        }
    }
}
