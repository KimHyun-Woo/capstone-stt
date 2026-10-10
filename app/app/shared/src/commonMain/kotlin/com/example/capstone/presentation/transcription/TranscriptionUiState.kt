package com.example.capstone.presentation.transcription

import com.example.capstone.application.ProcessingStage
import com.example.capstone.domain.model.FailureInfo

enum class ProcessingStatus { IDLE, RUNNING, CANCELLING, COMPLETED, PARTIAL_FAILURE, FAILED, CANCELLED, RESTORED_PARTIAL }

data class CandidateUiModel(val id: String, val text: String)

/** Open editor: [text] is the saved instructions, [defaultText] the team default for "기본값 넣기". */
data class PromptEditorUiState(val text: String, val defaultText: String, val error: String? = null)

data class SegmentRowUiModel(
    val id: String,
    val timeRange: String,
    val originalText: String,
    val currentText: String,
    val confidenceLabel: String,
    val needsReview: Boolean,
    val reviewReason: String,
    val hasCorrection: Boolean,
    val correctionError: String?,
    val candidates: List<CandidateUiModel> = emptyList(),
    val selectedCandidateId: String? = null,
    val confirmed: Boolean = false,
    val correctionFailure: FailureInfo? = null,
)

data class TranscriptionUiState(
    val audioName: String,
    val status: ProcessingStatus = ProcessingStatus.IDLE,
    val stage: ProcessingStage? = null,
    val rows: List<SegmentRowUiModel> = emptyList(),
    val mergedText: String? = null,
    val message: String? = null,
    val hasAudio: Boolean = true,
    val fileActionsAvailable: Boolean = false,
    val fileActivity: String? = null,
    val fileMessage: String? = null,
    val fileError: Boolean = false,
    val storageLabel: String = "메모리 보관",
    val audioDetails: String? = null,
    val reviewActionsAvailable: Boolean = false,
    val processingError: FailureInfo? = null,
    val fileFailure: FailureInfo? = null,
    /** Before a run: predicted total time for the selected audio on this PC. */
    val estimateLabel: String? = null,
    /** During a run: share done (0..1) and "단계 n/m · 경과 · 남은 시간" text. Null when not estimated (e.g. Mock). */
    val progressFraction: Float? = null,
    val progressLabel: String? = null,
    /** Real mode only: the correction LLM's instructions can be edited. */
    val promptEditable: Boolean = false,
    val promptEditor: PromptEditorUiState? = null,
) {
    val isProcessing: Boolean get() = status == ProcessingStatus.RUNNING || status == ProcessingStatus.CANCELLING
    val isBusy: Boolean get() = isProcessing || fileActivity != null
    val canStart: Boolean get() = hasAudio && !isBusy
    val canExport: Boolean get() = mergedText != null && !isBusy
    val reviewCount: Int get() = rows.count { it.needsReview }
    val correctedCount: Int get() = rows.count { it.hasCorrection }
    val confirmedCount: Int get() = rows.count { it.needsReview && it.confirmed }
    val pendingReviewCount: Int get() = reviewCount - confirmedCount
    val canReview: Boolean get() = reviewActionsAvailable && mergedText != null && !isBusy
}
