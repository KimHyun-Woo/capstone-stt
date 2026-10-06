package com.example.capstone.presentation.file

import androidx.compose.runtime.Composable
import com.example.capstone.domain.model.FileRef

/** Platform presentation slot; native drop events never enter Application or Domain. */
interface AudioDropArea {
    @Composable
    fun Content(enabled: Boolean, onFile: (FileRef) -> Unit, onError: (String) -> Unit, content: @Composable () -> Unit)
}
