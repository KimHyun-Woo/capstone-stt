package com.example.capstone.presentation.transcription

import androidx.compose.foundation.ScrollState
import androidx.compose.foundation.ScrollbarStyle
import androidx.compose.foundation.VerticalScrollbar
import androidx.compose.foundation.background
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.foundation.rememberScrollbarAdapter
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp

/** Compose Desktop adapters synchronize both wheel scrolling and draggable thumbs. */
object DesktopTranscriptScrollbars : TranscriptScrollbars {
    @Composable override fun List(state: LazyListState, modifier: Modifier) {
        if (state.canScrollForward || state.canScrollBackward) {
            VerticalScrollbar(rememberScrollbarAdapter(state), track(modifier), style = style())
        }
    }

    @Composable override fun Text(state: ScrollState, modifier: Modifier) {
        if (state.maxValue > 0) {
            VerticalScrollbar(rememberScrollbarAdapter(state), track(modifier), style = style())
        }
    }

    @Composable private fun track(modifier: Modifier) = modifier.background(
        MaterialTheme.colorScheme.onSurface.copy(alpha = 0.04f), RoundedCornerShape(2.dp))

    @Composable private fun style() = ScrollbarStyle(
        minimalHeight = 24.dp, thickness = 8.dp, shape = RoundedCornerShape(2.dp),
        hoverDurationMillis = 120,
        unhoverColor = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.45f),
        hoverColor = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.8f),
    )
}
