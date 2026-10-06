package com.example.capstone.domain.repository

import com.example.capstone.domain.model.TranscriptSnapshot

interface TranscriptRepository {
    /** Replace derived results atomically, but reject changes to an existing original transcript. */
    suspend fun save(snapshot: TranscriptSnapshot)
    suspend fun find(transcriptId: String): TranscriptSnapshot?
    suspend fun latest(): TranscriptSnapshot?
}
