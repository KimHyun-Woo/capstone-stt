package com.example.capstone.presentation.file

import com.example.capstone.domain.model.FileRef

/** Presentation boundary. Null means the user closed the dialog without selecting a file. */
interface FilePicker {
    suspend fun pickAudio(): FileRef?
    suspend fun pickTextDestination(suggestedName: String): FileRef?
}
