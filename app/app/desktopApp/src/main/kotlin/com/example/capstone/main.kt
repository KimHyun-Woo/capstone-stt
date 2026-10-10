package com.example.capstone

import androidx.compose.ui.window.Window
import androidx.compose.ui.window.application
import androidx.compose.ui.window.rememberWindowState
import androidx.compose.ui.unit.dp
import androidx.compose.runtime.remember
import com.example.capstone.di.DesktopAppContainer
import com.example.capstone.presentation.file.DesktopFilePicker
import com.example.capstone.presentation.file.DesktopAudioDropArea
import com.example.capstone.presentation.transcription.DesktopTranscriptScrollbars
import javax.swing.UIManager

fun main() {
    runCatching { UIManager.setLookAndFeel(UIManager.getSystemLookAndFeelClassName()) }
    application {
        val container = remember { DesktopAppContainer() }
        Window(
            onCloseRequest = ::exitApplication,
            title = "Capstone · 음성 전사 (${container.modeLabel})",
            state = rememberWindowState(width = 1120.dp, height = 840.dp),
        ) {
            val filePicker = remember(window) { DesktopFilePicker(window) }
            App(container::createViewModel, filePicker, restoreOnOpen = true, audioDropArea = DesktopAudioDropArea,
                scrollbars = DesktopTranscriptScrollbars)
        }
    }
}
