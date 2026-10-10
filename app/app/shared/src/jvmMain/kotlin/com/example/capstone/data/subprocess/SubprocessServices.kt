package com.example.capstone.data.subprocess

import com.example.capstone.application.ProcessAudioUseCase
import com.example.capstone.domain.model.*
import com.example.capstone.domain.repository.TranscriptRepository
import com.example.capstone.domain.repository.PipelineFailureRepository
import com.example.capstone.domain.service.*
import kotlinx.serialization.json.decodeFromJsonElement
import java.nio.file.Files
import java.nio.file.Path

class SubprocessTranscriptionService(
    private val client: JsonSubprocessClient, private val resolveAudio: (FileRef) -> Path,
) : TranscriptionService {
    override suspend fun transcribe(request: TranscriptionRequest): Transcript {
        val path = resolveAudio(request.audio.file)
        require(Files.isRegularFile(path) && Files.isReadable(path)) { "가져온 음성 파일을 읽을 수 없습니다." }
        val reply = client.execute("transcribe", request.transcriptId,
            TranscribePayload(path.toAbsolutePath().toString(), request.audio.id).toPayload())
        return decodePayload("transcribe") {
            val payload = wireJson.decodeFromJsonElement<TranscriptPayload>(reply.payload)
            Transcript(request.transcriptId, request.audio, payload.segments.map { it.toDomain() }, reply.producer.modelVersion)
        }
    }
}

class SubprocessCorrectionService(private val client: JsonSubprocessClient) : CorrectionService {
    override suspend fun correct(request: CorrectionRequest): List<CorrectionOutcome> {
        val reply = client.execute("correct", request.transcriptId, CorrectPayload(request.targets.map { it.toWire() }, request.terms).toPayload())
        return decodePayload("correct") {
            val outcomes = wireJson.decodeFromJsonElement<CorrectionsPayload>(reply.payload).outcomes.map { it.toDomain() }
            require(outcomes.map { it.segmentId }.toSet() == request.targets.map { it.segment.id }.toSet() && outcomes.size == request.targets.size)
            val candidates = outcomes.filterIsInstance<CorrectionOutcome.Corrected>().flatMap { row ->
                require(row.candidates.all { it.segmentId == row.segmentId })
                row.candidates
            }
            require(candidates.map { it.id }.distinct().size == candidates.size)
            outcomes
        }
    }
}

/** Separate B merge contract, even when B uses the same executable for both operations. */
class SubprocessTranscriptMergeService(private val client: JsonSubprocessClient) : TranscriptMergeService {
    override suspend fun merge(request: MergeRequest): MergedTranscript {
        val snapshot = TranscriptSnapshot(request.transcript, request.candidates, request.selections)
        snapshot.validate()
        val reply = client.execute("merge", request.transcript.id,
            MergePayload(request.transcript.segments.map { it.toWire() }, request.candidates.map { it.toWire() },
                // v1 uses absence of a candidate selection to preserve original text.
                request.selections.filter { it.candidateId != null }.map { it.toWire() }).toPayload())
        return decodePayload("merge") {
            val payload = wireJson.decodeFromJsonElement<MergedPayload>(reply.payload)
            MergedTranscript(payload.segments.map { MergedSegment(it.segmentId, it.text) }, payload.text).also {
                snapshot.copy(merged = it).validate()
            }
        }
    }
}

/** Injection seam for real B/C commands; the Desktop default remains Mock. */
class SubprocessPipeline(
    bClient: JsonSubprocessClient, cClient: JsonSubprocessClient, resolveAudio: (FileRef) -> Path,
    mergeClient: JsonSubprocessClient = bClient,
) {
    val transcription: TranscriptionService = SubprocessTranscriptionService(bClient, resolveAudio)
    val correction: CorrectionService = SubprocessCorrectionService(cClient)
    val merger: TranscriptMergeService = SubprocessTranscriptMergeService(mergeClient)
    fun createUseCase(repository: TranscriptRepository, failures: PipelineFailureRepository? = null) =
        ProcessAudioUseCase(transcription, correction, merger, repository, failures)
}
