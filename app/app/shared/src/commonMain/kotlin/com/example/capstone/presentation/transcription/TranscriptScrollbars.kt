package com.example.capstone.presentation.transcription

import androidx.compose.foundation.ScrollState
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier

/** Presentation slot for platform scrollbar widgets, using the screen's existing scroll states. */
interface TranscriptScrollbars {
    @Composable fun List(state: LazyListState, modifier: Modifier)
    @Composable fun Text(state: ScrollState, modifier: Modifier)
}
