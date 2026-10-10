package com.example.capstone.presentation.transcription

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.example.capstone.application.ProcessAudioUseCase
import com.example.capstone.application.ImportAudioUseCase
import com.example.capstone.application.ExportTranscriptUseCase
import com.example.capstone.application.LoadLatestTranscriptUseCase
import com.example.capstone.application.LoadLatestFailureUseCase
import com.example.capstone.domain.model.FailureInfo
import com.example.capstone.domain.model.PipelineOperation
import com.example.capstone.domain.service.toFailureInfo
import com.example.capstone.application.ProcessingStage
import com.example.capstone.application.ReviewSegmentUseCase
import com.example.capstone.domain.model.AudioAsset
import com.example.capstone.domain.model.FileRef
import com.example.capstone.domain.model.TranscriptSnapshot
import com.example.capstone.domain.model.SelectionOrigin
import com.example.capstone.domain.service.TranscriptionRequest
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlin.uuid.ExperimentalUuidApi
import kotlin.uuid.Uuid

@OptIn(ExperimentalUuidApi::class)
class TranscriptionViewModel(
    private val processAudio: ProcessAudioUseCase,
    private var audio: AudioAsset?,
    private val importAudio: ImportAudioUseCase? = null,
    private val exportTranscript: ExportTranscriptUseCase? = null,
    private val loadLatest: LoadLatestTranscriptUseCase? = null,
    private val storageLabel: String = "메모리 보관",
    private val reviewSegment: ReviewSegmentUseCase? = null,
    private val loadLatestFailure: LoadLatestFailureUseCase? = null,
    private val newTranscriptId: () -> String = { Uuid.random().toString() },
) : ViewModel() {
    private val mutableState = MutableStateFlow(initialState())
    val state: StateFlow<TranscriptionUiState> = mutableState.asStateFlow()
    private var activeJob: Job? = null
    private var latestSnapshot: TranscriptSnapshot? = null

    fun start() {
        if (!mutableState.value.canStart) return
        val selectedAudio = audio ?: return
        latestSnapshot = null
        // Update before launch so rapid repeated clicks cannot enqueue another run.
        mutableState.value = initialState().copy(status = ProcessingStatus.RUNNING)
        activeJob = viewModelScope.launch(start = CoroutineStart.UNDISPATCHED) {
            try {
                processAudio(TranscriptionRequest(newTranscriptId(), selectedAudio)).collect { update ->
                    update.snapshot?.let { latestSnapshot = it }
                    mutableState.update { current ->
                        val snapshot = latestSnapshot
                        val completed = update.stage == ProcessingStage.COMPLETED
                        val partialFailure = snapshot?.correctionFailures?.isNotEmpty() == true
                        current.copy(
                            stage = update.stage,
                            rows = snapshot?.toRows() ?: emptyList(),
                            mergedText = snapshot?.merged?.text,
                            status = when {
                                !completed -> ProcessingStatus.RUNNING
                                partialFailure -> ProcessingStatus.PARTIAL_FAILURE
                                else -> ProcessingStatus.COMPLETED
                            },
                            message = when {
                                !completed -> null
                                partialFailure -> "일부 교정에 실패해 해당 구간의 원본을 유지했습니다."
                                else -> "처리가 완료되었습니다. 원본과 자동 보정 결과를 비교해 보세요."
                            },
                        )
                    }
                }
            } catch (cancelled: CancellationException) {
                mutableState.update { it.copy(status = ProcessingStatus.CANCELLED, message = "작업을 취소했습니다. 완료된 결과는 유지됩니다.") }
                throw cancelled
            } catch (error: Exception) {
                val info = error.toFailureInfo()
                mutableState.update { it.copy(status = ProcessingStatus.FAILED,
                    message = info.displayMessage(), processingError = info) }
            } finally {
                activeJob = null
            }
        }
    }

    fun cancel() {
        if (mutableState.value.status != ProcessingStatus.RUNNING) return
        mutableState.update { it.copy(status = ProcessingStatus.CANCELLING) }
        activeJob?.cancel()
    }

    fun importFile(source: FileRef) {
        val useCase = importAudio ?: return
        fileOperation("음성 가져오는 중") {
            val imported = useCase(source)
            audio = imported
            latestSnapshot = null
            mutableState.value = initialState().copy(fileActivity = "음성 가져오는 중", fileMessage = "음성 파일을 가져왔습니다.")
        }
    }

    fun restoreLatest() {
        val useCase = loadLatest ?: return
        fileOperation("최근 결과 읽는 중") {
            val failure = loadLatestFailure?.invoke()
            val stored = useCase()
            // Do not show an older successful transcript as the result of a failed new run.
            val snapshot = stored?.takeIf { failure == null || it.transcript.id == failure.transcriptId }
            if (snapshot == null && failure == null) {
                mutableState.update { it.copy(fileMessage = "저장된 결과가 없습니다.") }
                return@fileOperation
            }
            audio = snapshot?.transcript?.audio ?: failure!!.audio
            latestSnapshot = snapshot
            mutableState.value = initialState().copy(
                status = when {
                    failure != null && failure.operation != PipelineOperation.CORRECT -> ProcessingStatus.FAILED
                    snapshot?.merged == null -> ProcessingStatus.RESTORED_PARTIAL
                    snapshot.correctionFailures.isNotEmpty() -> ProcessingStatus.PARTIAL_FAILURE
                    else -> ProcessingStatus.COMPLETED
                },
                rows = snapshot?.toRows().orEmpty(), mergedText = snapshot?.merged?.text,
                message = failure?.error?.displayMessage(), processingError = failure?.error,
                fileActivity = "최근 결과 읽는 중", fileMessage = "최근 저장 결과를 복원했습니다.",
            )
        }
    }

    fun exportTo(destination: FileRef) {
        val useCase = exportTranscript ?: return
        val snapshot = latestSnapshot ?: return
        if (!mutableState.value.canExport) return
        fileOperation("TXT 내보내는 중") {
            useCase(snapshot.transcript.id, destination)
            mutableState.update { it.copy(fileMessage = "TXT 내보내기를 완료했습니다.") }
        }
    }

    fun reportFileError(message: String) {
        mutableState.update { it.copy(fileMessage = message, fileError = true) }
    }

    fun review(segmentId: String, candidateId: String?) {
        val useCase = reviewSegment ?: return
        val snapshot = latestSnapshot ?: return
        if (!mutableState.value.canReview) return
        fileOperation("검토 결과 병합·저장 중") {
            val saved = useCase(snapshot.transcript.id, segmentId, candidateId)
            latestSnapshot = saved
            mutableState.update { it.copy(
                rows = saved.toRows(), mergedText = saved.merged?.text,
                status = if (saved.correctionFailures.isNotEmpty()) ProcessingStatus.PARTIAL_FAILURE else ProcessingStatus.COMPLETED,
                processingError = null, message = null,
                fileMessage = if (candidateId == null) "원본 유지로 확정하고 저장했습니다." else "교정 후보를 적용하고 저장했습니다.",
            ) }
        }
    }

    private fun fileOperation(activity: String, operation: suspend () -> Unit) {
        if (mutableState.value.isBusy) return
        mutableState.update { it.copy(fileActivity = activity, fileMessage = null, fileError = false, fileFailure = null) }
        viewModelScope.launch(start = CoroutineStart.UNDISPATCHED) {
            try {
                operation()
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Exception) {
                val info = error.toFailureInfo()
                mutableState.update { it.copy(fileMessage = info.displayMessage(), fileError = true, fileFailure = info) }
            } finally {
                mutableState.update { it.copy(fileActivity = null) }
            }
        }
    }

    private fun initialState() = TranscriptionUiState(
        audioName = audio?.displayName ?: "음성 파일을 선택하세요",
        hasAudio = audio != null, fileActionsAvailable = importAudio != null,
        storageLabel = storageLabel,
        reviewActionsAvailable = reviewSegment != null,
        audioDetails = audio?.let { value ->
            listOfNotNull(value.durationMs?.let { "${it / 1000}.${(it % 1000) / 100}초" },
                value.sizeBytes?.let { "${it / 1024} KB" }, value.sha256?.let { "SHA-256 ${it.take(12)}…" })
                .joinToString(" · ").ifEmpty { null }
        },
    )

    private fun TranscriptSnapshot.toRows(): List<SegmentRowUiModel> {
        val byCandidateId = candidates.associateBy { it.id }
        val bySegmentId = selections.associateBy { it.segmentId }
        val failures = correctionFailures.associateBy { it.segmentId }
        val candidatesBySegment = candidates.groupBy { it.segmentId }
        return transcript.segments.map { segment ->
            val selection = bySegmentId[segment.id]
            val candidate = selection?.candidateId?.let { byCandidateId[it] }
            SegmentRowUiModel(
                segment.id, "${formatTime(segment.startMs)} – ${formatTime(segment.endMs)}",
                segment.originalText, candidate?.text ?: segment.originalText,
                segment.confidence?.let { "STT 점수 ${it.value}" } ?: "STT 점수 없음",
                segment.reviewDecision.required, segment.reviewDecision.reasons.joinToString(", "),
                candidate != null, failures[segment.id]?.errorInfo?.displayMessage(),
                candidatesBySegment[segment.id].orEmpty().map { CandidateUiModel(it.id, it.text) },
                selection?.candidateId, selection?.origin == SelectionOrigin.USER,
                correctionFailure = failures[segment.id]?.errorInfo,
            )
        }
    }

    private fun FailureInfo.displayMessage(): String {
        val prefix = code?.let { "[$it] " }.orEmpty()
        val retry = when (retryable) {
            true -> " · 재시도 가능"
            false -> " · 동일 요청 재시도 불가"
            null -> ""
        }
        return prefix + message + retry
    }

    private fun formatTime(ms: Long): String {
        val seconds = ms / 1000
        return "${(seconds / 60).toString().padStart(2, '0')}:${(seconds % 60).toString().padStart(2, '0')}.${(ms % 1000) / 100}"
    }
}
