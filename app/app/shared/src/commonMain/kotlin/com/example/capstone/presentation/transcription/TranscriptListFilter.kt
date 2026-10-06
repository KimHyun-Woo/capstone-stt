package com.example.capstone.presentation.transcription

/** Display-only filtering. The full transcript, merge and export remain unchanged. */
internal fun filterTranscriptRows(
    rows: List<SegmentRowUiModel>, query: String, reviewOnly: Boolean,
): List<SegmentRowUiModel> {
    val term = query.trim()
    return rows.filter { row ->
        (!reviewOnly || row.needsReview) &&
            (term.isEmpty() || row.originalText.contains(term, ignoreCase = true) ||
                row.currentText.contains(term, ignoreCase = true))
    }
}
