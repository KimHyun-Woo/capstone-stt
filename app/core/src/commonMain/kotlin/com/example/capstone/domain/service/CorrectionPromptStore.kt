package com.example.capstone.domain.service

/**
 * The correction LLM's natural-language instructions, editable by the user.
 * The user's copy starts as the team default; terms and the sentence to correct are appended by C, not stored here.
 */
interface CorrectionPromptStore {
    suspend fun load(): String
    suspend fun save(text: String)
    suspend fun defaultText(): String
}
