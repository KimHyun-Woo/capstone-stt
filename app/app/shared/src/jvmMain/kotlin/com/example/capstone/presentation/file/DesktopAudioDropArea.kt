package com.example.capstone.presentation.file

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.draganddrop.dragAndDropTarget
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.Modifier
import androidx.compose.ui.draganddrop.DragAndDropEvent
import androidx.compose.ui.draganddrop.DragAndDropTarget
import androidx.compose.ui.draganddrop.awtTransferable
import androidx.compose.ui.unit.dp
import com.example.capstone.domain.model.FileRef
import java.awt.datatransfer.DataFlavor
import java.awt.datatransfer.Transferable
import java.awt.dnd.DnDConstants
import java.awt.dnd.DropTargetDropEvent
import java.io.File

object DesktopAudioDropArea : AudioDropArea {
    @OptIn(ExperimentalComposeUiApi::class)
    @Composable
    override fun Content(enabled: Boolean, onFile: (FileRef) -> Unit, onError: (String) -> Unit, content: @Composable () -> Unit) {
        val currentEnabled by rememberUpdatedState(enabled)
        val currentOnFile by rememberUpdatedState(onFile)
        val currentOnError by rememberUpdatedState(onError)
        var hovering by remember { mutableStateOf(false) }
        val target = remember {
            object : DragAndDropTarget {
                override fun onEntered(event: DragAndDropEvent) { hovering = true }
                override fun onExited(event: DragAndDropEvent) { hovering = false }
                override fun onEnded(event: DragAndDropEvent) { hovering = false }
                override fun onDrop(event: DragAndDropEvent): Boolean {
                    hovering = false
                    return try {
                        handleAudioDrop(event.awtTransferable, currentEnabled, currentOnFile, currentOnError) {
                            val native = event.nativeEvent as? DropTargetDropEvent
                            if (native == null || native.sourceActions and DnDConstants.ACTION_COPY == 0) false
                            else {
                                // Override a source's MOVE request so successful import never deletes the original.
                                native.acceptDrop(DnDConstants.ACTION_COPY)
                                true
                            }
                        }
                    } catch (_: Exception) {
                        currentOnError("드롭한 파일을 읽을 수 없습니다. 파일 선택으로 다시 시도해 주세요.")
                        false
                    }
                }
            }
        }
        val color = if (enabled) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.outline
        Box(Modifier.fillMaxSize().dragAndDropTarget(
            shouldStartDragAndDrop = { event ->
                runCatching { event.awtTransferable.isDataFlavorSupported(DataFlavor.javaFileListFlavor) }.getOrDefault(false)
            }, target = target,
        ).then(if (hovering) Modifier.border(2.dp, color) else Modifier)) {
            content()
            if (hovering) {
                Text(
                    if (enabled) "WAV 파일 1개를 놓아 가져오기" else "현재 작업이 끝난 후 파일을 놓아 주세요",
                    modifier = Modifier.align(Alignment.TopCenter).padding(top = 56.dp)
                        .background(MaterialTheme.colorScheme.surface, RoundedCornerShape(4.dp))
                        .border(1.dp, color, RoundedCornerShape(4.dp))
                        .padding(horizontal = 12.dp, vertical = 7.dp),
                    style = MaterialTheme.typography.bodySmall,
                )
            }
        }
    }
}

/** Uses the same import callback as the picker; actual file/header checks run in FileService on IO. */
internal fun handleAudioDrop(
    transferable: Transferable, enabled: Boolean, onFile: (FileRef) -> Unit, onError: (String) -> Unit,
    acceptCopy: () -> Boolean = { true },
): Boolean {
    if (!enabled) { onError("현재 작업이 끝난 후 파일을 가져와 주세요."); return false }
    if (!transferable.isDataFlavorSupported(DataFlavor.javaFileListFlavor)) return false
    val files = try { transferable.getTransferData(DataFlavor.javaFileListFlavor) as? List<*> } catch (_: Exception) {
        onError("드롭한 파일을 읽을 수 없습니다. 파일 선택으로 다시 시도해 주세요.")
        return false
    }
    val file = files?.singleOrNull() as? File
    if (file == null) { onError("WAV 파일을 한 번에 1개만 놓아 주세요."); return false }
    if (!file.name.endsWith(".wav", ignoreCase = true)) { onError("현재 PCM WAV 파일만 지원합니다."); return false }
    if (!acceptCopy()) { onError("파일을 복사로 가져올 수 없습니다. 파일 선택을 사용해 주세요."); return false }
    onFile(FileRef(file.toPath().toAbsolutePath().toUri().toString()))
    return true
}
