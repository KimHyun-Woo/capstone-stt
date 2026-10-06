package com.example.capstone.application

import com.example.capstone.domain.model.FileRef
import com.example.capstone.domain.repository.TranscriptRepository
import com.example.capstone.domain.service.FileService

/** File selection happens in Presentation/Platform before this use case is invoked. */
class ImportAudioUseCase(private val files: FileService) {
    suspend operator fun invoke(source: FileRef) = files.importAudio(source)
}

class ExportTranscriptUseCase(private val repository: TranscriptRepository, private val files: FileService) {
    suspend operator fun invoke(transcriptId: String, destination: FileRef) {
        val snapshot = requireNotNull(repository.find(transcriptId)) { "저장된 전사 결과를 찾을 수 없습니다." }
        val merged = requireNotNull(snapshot.merged) { "병합이 완료된 결과만 내보낼 수 있습니다." }
        files.writeText(destination, merged.text + "\n")
    }
}

class LoadLatestTranscriptUseCase(private val repository: TranscriptRepository) {
    suspend operator fun invoke() = repository.latest()
}
