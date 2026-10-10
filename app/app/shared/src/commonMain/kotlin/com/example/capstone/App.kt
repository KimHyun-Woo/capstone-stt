package com.example.capstone

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Shapes
import androidx.compose.material3.lightColorScheme
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.setValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.unit.dp
import androidx.lifecycle.viewmodel.compose.viewModel
import com.example.capstone.di.MockAppContainer
import com.example.capstone.presentation.transcription.TranscriptionScreen
import com.example.capstone.presentation.transcription.TranscriptionViewModel
import com.example.capstone.presentation.transcription.TranscriptScrollbars
import com.example.capstone.presentation.file.FilePicker
import com.example.capstone.presentation.file.AudioDropArea
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch

@Composable
fun App(
    createViewModel: () -> TranscriptionViewModel = { MockAppContainer().createViewModel() },
    filePicker: FilePicker? = null,
    restoreOnOpen: Boolean = false,
    audioDropArea: AudioDropArea? = null,
    scrollbars: TranscriptScrollbars? = null,
) {
    val transcriptionViewModel = viewModel { createViewModel() }
    val state by transcriptionViewModel.state.collectAsState()
    val scope = rememberCoroutineScope()
    var pickerOpen by remember { mutableStateOf(false) }
    LaunchedEffect(transcriptionViewModel, restoreOnOpen) {
        if (restoreOnOpen) transcriptionViewModel.restoreLatest()
    }
    fun pick(export: Boolean) {
        if (filePicker == null || pickerOpen || state.isBusy) return
        pickerOpen = true
        scope.launch {
            try {
                if (export) {
                    val name = state.audioName.substringBeforeLast('.', state.audioName) + ".txt"
                    filePicker.pickTextDestination(name)?.let(transcriptionViewModel::exportTo)
                } else {
                    filePicker.pickAudio()?.let(transcriptionViewModel::importFile)
                }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Exception) {
                transcriptionViewModel.reportFileError(error.message ?: "파일 선택에 실패했습니다.")
            } finally {
                pickerOpen = false
            }
        }
    }
    MaterialTheme(colorScheme = lightColorScheme(
        primary = Color(0xFF186B63), onPrimary = Color.White,
        primaryContainer = Color(0xFFE8F1EF), background = Color(0xFFF5F5F5),
        surface = Color.White, onSurface = Color(0xFF242424),
        onBackground = Color(0xFF242424), onSurfaceVariant = Color(0xFF656565),
        surfaceVariant = Color(0xFFF0F0F0), outline = Color(0xFF929292),
        outlineVariant = Color(0xFFDCDCDC), secondary = Color(0xFF186B63),
        tertiary = Color(0xFF186B63),
    ), shapes = Shapes(
        extraSmall = RoundedCornerShape(2.dp),
        small = RoundedCornerShape(4.dp),
        medium = RoundedCornerShape(6.dp),
        large = RoundedCornerShape(8.dp),
        extraLarge = RoundedCornerShape(8.dp),
    )) {
        val screen: @Composable () -> Unit = {
            TranscriptionScreen(state, transcriptionViewModel::start, transcriptionViewModel::cancel,
                onPickAudio = { pick(false) }, onRestore = transcriptionViewModel::restoreLatest,
                onExport = { pick(true) }, pickerOpen = pickerOpen, scrollbars = scrollbars,
                onReview = transcriptionViewModel::review,
                onEditPrompt = transcriptionViewModel::openPromptEditor,
                onSavePrompt = transcriptionViewModel::savePrompt,
                onClosePrompt = transcriptionViewModel::closePromptEditor)
        }
        if (audioDropArea == null) screen()
        else audioDropArea.Content(
            enabled = state.fileActionsAvailable && !state.isBusy && !pickerOpen,
            onFile = transcriptionViewModel::importFile, onError = transcriptionViewModel::reportFileError, content = screen,
        )
    }
}
