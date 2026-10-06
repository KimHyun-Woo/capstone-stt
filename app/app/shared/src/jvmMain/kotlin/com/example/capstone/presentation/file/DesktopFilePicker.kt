package com.example.capstone.presentation.file

import com.example.capstone.domain.model.FileRef
import com.sun.jna.Native
import com.sun.jna.Platform
import kotlinx.coroutines.asCoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.awt.Component
import java.awt.Dialog
import java.awt.FileDialog
import java.awt.Frame
import java.awt.Window
import java.io.File
import java.util.concurrent.Executors
import javax.swing.JOptionPane
import javax.swing.SwingUtilities

/** Modern Windows shell dialogs; AWT native dialogs on other desktop platforms. */
class DesktopFilePicker(private val parent: Component? = null) : FilePicker {
    private var audioDirectory: String? = null
    private var exportDirectory: String? = null

    override suspend fun pickAudio(): FileRef? = withContext(Dispatchers.Main) {
        val selected = selectFile("음성 파일 선택 · PCM WAV", FileDialog.LOAD, "*.wav", audioDirectory)
            ?: return@withContext null
        audioDirectory = selected.parent
        selected.toRef()
    }

    override suspend fun pickTextDestination(suggestedName: String): FileRef? = withContext(Dispatchers.Main) {
        val selected = selectFile("전사 텍스트 내보내기", FileDialog.SAVE, suggestedName, exportDirectory ?: audioDirectory)
            ?: return@withContext null
        exportDirectory = selected.parent
        if (Platform.isWindows()) return@withContext selected.toRef()
        val target = if (selected.name.endsWith(".txt", true)) selected else File(selected.parentFile, "${selected.name}.txt")
        // The OS confirmed overwrites of the selected path. Appending .txt may target a different file.
        if (target != selected && target.exists() && JOptionPane.showConfirmDialog(parent,
                "${target.name} 파일을 덮어쓰시겠습니까?", "파일 내보내기",
                JOptionPane.YES_NO_OPTION) != JOptionPane.YES_OPTION) return@withContext null
        target.toRef()
    }

    private suspend fun selectFile(title: String, mode: Int, suggestedName: String, initialDirectory: String?): File? {
        val owner = parent as? Window ?: parent?.let { SwingUtilities.getWindowAncestor(it) }
        if (Platform.isWindows()) {
            val handle = owner?.takeIf { it.isDisplayable }?.let { Native.getWindowPointer(it) }
            return Executors.newSingleThreadExecutor { task ->
                Thread(task, "windows-file-dialog").apply { isDaemon = true }
            }.asCoroutineDispatcher().use { dispatcher ->
                withContext(dispatcher) {
                    WindowsFileDialog.select(handle, mode == FileDialog.SAVE, suggestedName, initialDirectory)
                }
            }
        }
        val dialog = when (owner) {
            is Dialog -> FileDialog(owner, title, mode)
            is Frame -> FileDialog(owner, title, mode)
            else -> FileDialog(null as Frame?, title, mode)
        }
        try {
            dialog.isMultipleMode = false
            initialDirectory?.let { dialog.directory = it }
            dialog.file = suggestedName
            // Some Windows peers ignore FilenameFilter; FileService remains the authoritative WAV check.
            dialog.setFilenameFilter { _, name -> name.endsWith(if (mode == FileDialog.LOAD) ".wav" else ".txt", true) }
            dialog.isVisible = true
            val name = dialog.file ?: return null // Closing/cancelling a native dialog selects nothing.
            return File(dialog.directory, name)
        } finally {
            dialog.dispose()
        }
    }

    private fun File.toRef() = FileRef(toPath().toAbsolutePath().toUri().toString())
}
