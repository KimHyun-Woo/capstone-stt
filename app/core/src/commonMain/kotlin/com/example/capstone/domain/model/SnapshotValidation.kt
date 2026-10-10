package com.example.capstone.domain.model

/** Check links before storing or restoring a snapshot from a durable repository. */
fun TranscriptSnapshot.validate() {
    val segmentIds = transcript.segments.map { it.id }.toSet()
    val byCandidate = candidates.associateBy { it.id }
    require(byCandidate.size == candidates.size && candidates.all { it.id.isNotBlank() && it.segmentId in segmentIds }) {
        "보정 후보의 식별자 또는 구간 연결이 올바르지 않습니다."
    }
    require(selections.map { it.segmentId }.distinct().size == selections.size && selections.all {
        it.segmentId in segmentIds && (if (it.candidateId == null) it.origin == SelectionOrigin.USER
        else byCandidate[it.candidateId]?.segmentId == it.segmentId)
    }) { "보정 후보 선택 정보가 올바르지 않습니다." }
    require(correctionFailures.map { it.segmentId }.distinct().size == correctionFailures.size &&
        correctionFailures.all { it.segmentId in segmentIds }) { "교정 실패 구간 정보가 올바르지 않습니다." }
    correctionFailures.forEach { it.errorInfo }
    merged?.let { result ->
        require(result.segments.map { it.segmentId } == transcript.segments.map { it.id }) { "병합 구간이 원본과 일치하지 않습니다." }
        val bySelection = selections.associateBy { it.segmentId }
        transcript.segments.zip(result.segments).forEach { (original, current) ->
            val expected = bySelection[original.id]?.candidateId?.let { byCandidate.getValue(it).text } ?: original.originalText
            require(current.text == expected) { "병합 텍스트가 선택 결과와 일치하지 않습니다." }
        }
    }
}
