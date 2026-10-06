package com.example.capstone

import com.example.capstone.presentation.transcription.SegmentRowUiModel
import com.example.capstone.presentation.transcription.filterTranscriptRows
import kotlin.test.*

class TranscriptListFilterTest {
    private val rows = listOf(
        row("s-1", "오늘 강의 소개", "오늘 강의 소개", false),
        row("s-2", "패팻 소자 특성", "FeFET 소자 특성", true),
        row("s-3", "RAG 문서 소개", "RAG 문서 소개", false),
        row("s-4", "소음이 있는 구간", "소음이 있는 구간", true),
    )

    @Test fun searchFindsOriginalAndCorrectionWithCaseAndOuterWhitespaceIgnored() {
        assertEquals(listOf("s-2"), filterTranscriptRows(rows, "패팻", false).map { it.id })
        assertEquals(listOf("s-2"), filterTranscriptRows(rows, "  fEfEt  ", false).map { it.id })
        assertEquals(listOf("s-1", "s-3"), filterTranscriptRows(rows, "소개", false).map { it.id })
    }

    @Test fun reviewFilterIncludesUnchangedReviewTargetsAndCombinesWithSearch() {
        assertEquals(listOf("s-2", "s-4"), filterTranscriptRows(rows, "", true).map { it.id })
        assertEquals(listOf("s-2"), filterTranscriptRows(rows, "소자", true).map { it.id })
        assertTrue(filterTranscriptRows(rows, "RAG", true).isEmpty())
    }

    @Test fun emptyOrUnmatchedQueryDoesNotRemoveOrModifySourceRows() {
        val before = rows.toList()
        assertEquals(rows, filterTranscriptRows(rows, " \t ", false))
        assertTrue(filterTranscriptRows(rows, "존재하지 않는 문장", false).isEmpty())
        assertTrue(filterTranscriptRows(emptyList(), "단어", true).isEmpty())
        assertEquals(before, rows)
        assertEquals("패팻 소자 특성", rows[1].originalText)
    }

    private fun row(id: String, original: String, current: String, review: Boolean) =
        SegmentRowUiModel(id, "00:00.0 - 00:04.0", original, current, "STT 점수 0.9", review, "", original != current, null)
}
