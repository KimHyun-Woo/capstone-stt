package com.example.capstone

import com.example.capstone.application.ProcessAudioUseCase
import com.example.capstone.data.mock.MockAudio
import com.example.capstone.data.mock.MockTranscriptMergeService
import com.example.capstone.data.persistence.InMemoryTranscriptRepository
import com.example.capstone.domain.model.*
import com.example.capstone.domain.service.*
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.test.runTest
import kotlin.test.*

class CorrectionContextTest {
    private fun segment(id: String, index: Long, text: String, review: Boolean) =
        Segment(id, index * 1000, (index + 1) * 1000, text, null, ReviewDecision(review))

    @Test fun contextsUseAdjacentOriginalSegmentsIncludingNonReviewAndMultipleSentences() = runTest {
        val originals = listOf(
            segment("s-1", 0, "패팻 설명입니다. 다음 문장도 있습니다.", true),
            segment("s-2", 1, "레이그 설명입니다.", true),
            segment("s-3", 2, "검토가 필요 없는 문맥입니다.", false),
            segment("s-4", 3, "마지막 검토 구간입니다.", true),
        )
        var received: CorrectionRequest? = null
        val repo = InMemoryTranscriptRepository()
        val useCase = ProcessAudioUseCase(
            TranscriptionService { Transcript(it.transcriptId, it.audio, originals, "test-stt") },
            CorrectionService { request ->
                received = request
                request.targets.map { target ->
                    CorrectionOutcome.Corrected(target.segment.id, listOf(CorrectionCandidate(
                        "${target.segment.id}/candidate", target.segment.id, "교정 결과",
                        CandidateSource.LOCAL_LLM, "test-c",
                    )))
                }
            },
            MockTranscriptMergeService(0), repo,
        )
        useCase(TranscriptionRequest("contexts", MockAudio.asset), listOf("FeFET", "RAG")).toList()
        val request = assertNotNull(received)
        assertEquals("contexts", request.transcriptId)
        assertEquals(listOf("FeFET", "RAG"), request.terms)
        assertEquals(listOf(originals[0], originals[1], originals[3]), request.targets.map { it.segment })
        val first = request.targets[0]
        assertTrue(first.contextBefore.isEmpty())
        assertEquals(listOf(SegmentContext("s-2", originals[1].originalText)), first.contextAfter)
        val second = request.targets[1]
        assertEquals(listOf(SegmentContext("s-1", originals[0].originalText)), second.contextBefore)
        assertEquals(listOf(SegmentContext("s-3", originals[2].originalText)), second.contextAfter)
        val last = request.targets[2]
        assertEquals(listOf(SegmentContext("s-3", originals[2].originalText)), last.contextBefore)
        assertTrue(last.contextAfter.isEmpty())
        val saved = assertNotNull(repo.find("contexts"))
        assertEquals(originals, saved.transcript.segments)
        assertEquals("교정 결과", saved.merged!!.segments[0].text)
    }

    @Test fun singleReviewSegmentHasEmptyContextsAndDefaultVocabulary() = runTest {
        var received: CorrectionRequest? = null
        val original = segment("only", 0, "단독 구간입니다.", true)
        val useCase = ProcessAudioUseCase(
            TranscriptionService { Transcript(it.transcriptId, it.audio, listOf(original), "test-stt") },
            CorrectionService {
                received = it
                listOf(CorrectionOutcome.Unchanged("only"))
            },
            MockTranscriptMergeService(0), InMemoryTranscriptRepository(),
        )
        useCase(TranscriptionRequest("single", MockAudio.asset)).toList()
        val request = assertNotNull(received)
        assertEquals(original, request.targets.single().segment)
        assertTrue(request.targets.single().contextBefore.isEmpty())
        assertTrue(request.targets.single().contextAfter.isEmpty())
        assertTrue(request.terms.isEmpty())
    }

    @Test fun vocabularyIsCapturedPerRunAndDoesNotLeakIntoTheNextRun() = runTest {
        val vocabularies = mutableListOf<List<String>>()
        val original = segment("only", 0, "용어 설명입니다.", true)
        val useCase = ProcessAudioUseCase(
            TranscriptionService { Transcript(it.transcriptId, it.audio, listOf(original), "test-stt") },
            CorrectionService {
                vocabularies.add(it.terms)
                listOf(CorrectionOutcome.Unchanged("only"))
            },
            MockTranscriptMergeService(0), InMemoryTranscriptRepository(),
        )
        val terms = mutableListOf("FeFET", "한글 용어")
        val run = useCase(TranscriptionRequest("terms", MockAudio.asset), terms)
        terms.clear()
        run.toList()
        useCase(TranscriptionRequest("no-terms", MockAudio.asset)).toList()
        assertEquals(listOf(listOf("FeFET", "한글 용어"), emptyList()), vocabularies)
    }
}
