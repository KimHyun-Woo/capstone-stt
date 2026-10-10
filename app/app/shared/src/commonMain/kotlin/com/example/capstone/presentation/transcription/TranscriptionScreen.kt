package com.example.capstone.presentation.transcription

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.focusable
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.setValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.input.key.*
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.Dp
import com.example.capstone.application.ProcessingStage

private val MetadataWidth = 168.dp

@Composable
fun TranscriptionScreen(
    state: TranscriptionUiState, onStart: () -> Unit, onCancel: () -> Unit,
    onPickAudio: () -> Unit = {}, onRestore: () -> Unit = {}, onExport: () -> Unit = {}, pickerOpen: Boolean = false,
    scrollbars: TranscriptScrollbars? = null,
    onReview: (segmentId: String, candidateId: String?) -> Unit = { _, _ -> },
    onEditPrompt: () -> Unit = {}, onSavePrompt: (String) -> Unit = {}, onClosePrompt: () -> Unit = {},
) {
    state.promptEditor?.let { PromptEditorDialog(it, state.isBusy, onSavePrompt, onClosePrompt) }
    val scrollbarGutter = if (scrollbars == null) 0.dp else 12.dp
    var query by rememberSaveable { mutableStateOf("") }
    var reviewOnly by rememberSaveable { mutableStateOf(false) }
    val searchFocus = remember { FocusRequester() }
    val screenFocus = remember { FocusRequester() }
    val listState = rememberLazyListState()
    val visibleRows = remember(state.rows, query, reviewOnly) { filterTranscriptRows(state.rows, query, reviewOnly) }
    LaunchedEffect(query, reviewOnly) { listState.scrollToItem(0) }
    LaunchedEffect(screenFocus) { screenFocus.requestFocus() }
    Column(Modifier.fillMaxSize().background(MaterialTheme.colorScheme.surface).onPreviewKeyEvent { event ->
        if (event.type == KeyEventType.KeyDown && event.isCtrlPressed && event.key == Key.F) {
            searchFocus.requestFocus()
            true
        } else false
    }.focusRequester(screenFocus).focusable()) {
        WorkToolbar(state, onStart, onCancel, onPickAudio, onRestore, onExport, pickerOpen, onEditPrompt)
        HorizontalDivider()
        ProcessingStatusLine(state)
        val fraction = state.progressFraction
        if (state.isProcessing && fraction != null) {
            LinearProgressIndicator(progress = { fraction }, modifier = Modifier.fillMaxWidth().height(4.dp))
        } else if (state.isBusy) {
            LinearProgressIndicator(Modifier.fillMaxWidth().height(2.dp))
        } else {
            HorizontalDivider()
        }
        // While running: progress and remaining time. After a run: time taken. Before: predicted time.
        (state.progressLabel ?: state.estimateLabel)?.let { label ->
            Text(label, Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 5.dp),
                style = MaterialTheme.typography.bodySmall,
                fontWeight = if (state.isProcessing) FontWeight.Medium else FontWeight.Normal,
                color = if (state.isProcessing) MaterialTheme.colorScheme.onSurface else MaterialTheme.colorScheme.onSurfaceVariant)
            HorizontalDivider()
        }
        state.fileMessage?.let { message ->
            Text((if (state.fileError) "파일 오류 · " else "") + message,
                modifier = Modifier.fillMaxWidth().background(MaterialTheme.colorScheme.surfaceVariant)
                    .padding(horizontal = 12.dp, vertical = 6.dp),
                style = MaterialTheme.typography.bodySmall)
            HorizontalDivider()
        }
        state.audioDetails?.let { details ->
            Text(details, Modifier.padding(horizontal = 12.dp, vertical = 5.dp),
                style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        if (state.status == ProcessingStatus.FAILED || state.status == ProcessingStatus.PARTIAL_FAILURE) {
            state.message?.let { message ->
                Text(
                    message,
                    modifier = Modifier.fillMaxWidth()
                        .background(MaterialTheme.colorScheme.surfaceVariant)
                        .padding(horizontal = 12.dp, vertical = 6.dp),
                    style = MaterialTheme.typography.bodySmall,
                    fontWeight = FontWeight.Medium,
                )
                HorizontalDivider()
            }
        }
        TranscriptHeader(state, visibleRows.size)
        TranscriptFilterBar(query, { query = it }, reviewOnly, { reviewOnly = it }, searchFocus,
            onReset = { query = ""; reviewOnly = false })
        HorizontalDivider()
        TranscriptColumns(scrollbarGutter)
        if (visibleRows.isEmpty()) {
            Box(Modifier.weight(1f).fillMaxWidth(), contentAlignment = Alignment.Center) {
                Text(
                    when {
                        state.rows.isNotEmpty() -> "검색·필터에 맞는 구간이 없습니다."
                        state.isProcessing -> "전사 결과 대기 중"
                        state.fileActionsAvailable && !state.hasAudio -> "WAV 파일을 끌어놓거나 파일 선택"
                        else -> "전사 구간 없음"
                    },
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        } else {
            Box(Modifier.weight(1f).fillMaxWidth()) {
                LazyColumn(Modifier.fillMaxSize().padding(end = scrollbarGutter), state = listState) {
                    items(visibleRows, key = { it.id }) { row ->
                        TranscriptRow(row, state.canReview && !pickerOpen, onReview)
                        HorizontalDivider()
                    }
                }
                scrollbars?.List(listState, Modifier.align(Alignment.CenterEnd).fillMaxHeight()
                    .padding(horizontal = 2.dp, vertical = 4.dp))
            }
        }
        state.mergedText?.let { MergedResult(it, state, scrollbars) }
    }
}

@Composable
private fun WorkToolbar(
    state: TranscriptionUiState, onStart: () -> Unit, onCancel: () -> Unit,
    onPickAudio: () -> Unit, onRestore: () -> Unit, onExport: () -> Unit, pickerOpen: Boolean,
    onEditPrompt: () -> Unit,
) {
    Row(
        Modifier.fillMaxWidth().background(MaterialTheme.colorScheme.background)
            .padding(horizontal = 12.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text("음성 전사", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
        VerticalDivider(Modifier.height(20.dp))
        Text(
            state.audioName, modifier = Modifier.weight(1f),
            style = MaterialTheme.typography.bodyMedium,
            maxLines = 1, overflow = TextOverflow.Ellipsis,
        )
        CompositionLocalProvider(LocalMinimumInteractiveComponentSize provides 0.dp) {
            if (state.fileActionsAvailable) {
                ToolButton("파일 선택", onPickAudio, !state.isBusy && !pickerOpen)
                ToolButton("최근 결과", onRestore, !state.isBusy && !pickerOpen)
                ToolButton("TXT 저장", onExport, state.canExport && !pickerOpen)
            }
            if (state.promptEditable) ToolButton("교정 지시문", onEditPrompt, !state.isBusy && !pickerOpen)
            Button(
                onClick = onStart, enabled = state.canStart && !pickerOpen,
                shape = RoundedCornerShape(6.dp), modifier = Modifier.height(34.dp),
                contentPadding = PaddingValues(horizontal = 14.dp, vertical = 4.dp),
            ) {
                Text(if (state.status == ProcessingStatus.IDLE) "전사 실행" else "다시 실행")
            }
            if (state.isProcessing) {
                OutlinedButton(
                    onClick = onCancel, enabled = state.status != ProcessingStatus.CANCELLING,
                    shape = RoundedCornerShape(6.dp), modifier = Modifier.height(34.dp),
                    contentPadding = PaddingValues(horizontal = 12.dp, vertical = 4.dp),
                ) { Text("취소") }
            }
        }
    }
}

@Composable
private fun PromptEditorDialog(
    editor: PromptEditorUiState, busy: Boolean, onSave: (String) -> Unit, onClose: () -> Unit,
) {
    var draft by remember(editor.text) { mutableStateOf(editor.text) }
    AlertDialog(
        onDismissRequest = onClose,
        title = { Text("교정 지시문 (LLM 프롬프트)") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("교정 모델에게 주는 지시문입니다. 지우고 새로 써도 됩니다. 저장하면 다음 전사부터 적용됩니다.\n" +
                    "모델에는 이 지시문 뒤에 용어 목록과 '앞 문장 / 교정할 문장 / 뒤 문장'이 자동으로 붙습니다.",
                    style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                OutlinedTextField(draft, { draft = it }, Modifier.fillMaxWidth().height(380.dp),
                    textStyle = MaterialTheme.typography.bodyMedium,
                    isError = editor.error != null,
                    supportingText = { Text(editor.error ?: "${draft.length}자") })
            }
        },
        confirmButton = {
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                TextButton(onClick = { draft = "" }, enabled = !busy && draft.isNotEmpty()) { Text("모두 지우기") }
                TextButton(onClick = { draft = editor.defaultText }, enabled = !busy && draft != editor.defaultText) { Text("기본값 넣기") }
                Button(onClick = { onSave(draft) }, enabled = !busy && draft != editor.text) { Text("저장") }
            }
        },
        dismissButton = { TextButton(onClick = onClose, enabled = !busy) { Text("취소") } },
        modifier = Modifier.widthIn(min = 640.dp, max = 820.dp),
    )
}

@Composable
private fun ToolButton(label: String, action: () -> Unit, enabled: Boolean) {
    OutlinedButton(onClick = action, enabled = enabled, shape = RoundedCornerShape(6.dp),
        modifier = Modifier.height(34.dp), contentPadding = PaddingValues(horizontal = 10.dp, vertical = 4.dp)) {
        Text(label)
    }
}

@Composable
private fun ProcessingStatusLine(state: TranscriptionUiState) {
    Row(
        Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text(statusLabel(state), style = MaterialTheme.typography.bodySmall, modifier = Modifier.weight(1f))
        Text(state.storageLabel, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
}

@Composable
private fun TranscriptHeader(state: TranscriptionUiState, visibleCount: Int) {
    Column(Modifier.fillMaxWidth().background(MaterialTheme.colorScheme.background)) {
        Row(
            Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 7.dp),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text("전사 구간", style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold)
            Text("표시 $visibleCount/${state.rows.size} · 검토 ${state.confirmedCount}/${state.reviewCount} 확정 · 보정 ${state.correctedCount}",
                style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        HorizontalDivider()
    }
}

@Composable
private fun TranscriptColumns(scrollbarGutter: Dp) {
    Column(Modifier.fillMaxWidth().background(MaterialTheme.colorScheme.background)) {
        Row(
            Modifier.fillMaxWidth().padding(start = 12.dp, end = 12.dp + scrollbarGutter, top = 6.dp, bottom = 6.dp),
            horizontalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            ColumnLabel("시간 / STT 점수", Modifier.width(MetadataWidth))
            ColumnLabel("원본 STT", Modifier.weight(1f))
            ColumnLabel("교정 / 현재 결과", Modifier.weight(1f))
        }
        HorizontalDivider()
    }
}

@Composable
private fun TranscriptFilterBar(
    query: String, onQuery: (String) -> Unit, reviewOnly: Boolean, onReview: (Boolean) -> Unit,
    searchFocus: FocusRequester, onReset: () -> Unit,
) {
    Row(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 6.dp),
        horizontalArrangement = Arrangement.spacedBy(12.dp), verticalAlignment = Alignment.CenterVertically) {
        BasicTextField(
            value = query, onValueChange = onQuery, singleLine = true,
            textStyle = MaterialTheme.typography.bodyMedium.copy(color = MaterialTheme.colorScheme.onSurface),
            cursorBrush = SolidColor(MaterialTheme.colorScheme.primary),
            modifier = Modifier.weight(1f).focusRequester(searchFocus)
                .semantics { contentDescription = "전사 텍스트 검색" }
                .onPreviewKeyEvent { event ->
                    if (event.type == KeyEventType.KeyDown && event.key == Key.Escape && query.isNotEmpty()) {
                        onQuery("")
                        true
                    } else false
                }
                .border(1.dp, MaterialTheme.colorScheme.outlineVariant, RoundedCornerShape(4.dp))
                .padding(horizontal = 10.dp, vertical = 7.dp),
            decorationBox = { inner ->
                Box {
                    if (query.isEmpty()) Text("원본·교정 텍스트 검색 (Ctrl+F)",
                        style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    inner()
                }
            },
        )
        CompositionLocalProvider(LocalMinimumInteractiveComponentSize provides 0.dp) {
            Row(Modifier.toggleable(reviewOnly, role = Role.Checkbox, onValueChange = onReview)
                .padding(horizontal = 4.dp, vertical = 6.dp),
                verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                Checkbox(reviewOnly, onCheckedChange = null, modifier = Modifier.size(20.dp))
                Text("검토 필요만", style = MaterialTheme.typography.bodySmall)
            }
            OutlinedButton(onClick = onReset, enabled = query.isNotEmpty() || reviewOnly,
                modifier = Modifier.height(30.dp), shape = RoundedCornerShape(4.dp),
                contentPadding = PaddingValues(horizontal = 10.dp, vertical = 3.dp)) {
                Text("초기화", style = MaterialTheme.typography.bodySmall)
            }
        }
    }
}

@Composable
private fun ColumnLabel(text: String, modifier: Modifier) {
    Text(text, modifier, style = MaterialTheme.typography.labelMedium,
        color = MaterialTheme.colorScheme.onSurfaceVariant)
}

@Composable
private fun TranscriptRow(row: SegmentRowUiModel, reviewEnabled: Boolean, onReview: (String, String?) -> Unit) {
    val background = if (row.needsReview && !row.confirmed) MaterialTheme.colorScheme.primary.copy(alpha = 0.035f)
        else MaterialTheme.colorScheme.surface
    Row(
        Modifier.fillMaxWidth().background(background).padding(horizontal = 12.dp, vertical = 10.dp),
        horizontalArrangement = Arrangement.spacedBy(16.dp),
        verticalAlignment = Alignment.Top,
    ) {
        Column(Modifier.width(MetadataWidth), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(row.timeRange, style = MaterialTheme.typography.bodySmall, fontFamily = FontFamily.Monospace)
            Text(row.confidenceLabel, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            if (row.needsReview) {
                Text(
                    if (row.confirmed) "검토 확정" else "검토 필요",
                    modifier = Modifier.border(1.dp, MaterialTheme.colorScheme.primary.copy(alpha = 0.3f), RoundedCornerShape(3.dp))
                        .padding(horizontal = 5.dp, vertical = 1.dp),
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.primary,
                )
            }
        }
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            SelectionContainer { Text(row.originalText, style = MaterialTheme.typography.bodyMedium) }
            if (row.needsReview && row.reviewReason.isNotBlank()) {
                Text(row.reviewReason, style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            SelectionContainer {
                Text(row.currentText, style = MaterialTheme.typography.bodyMedium,
                    fontWeight = if (row.hasCorrection) FontWeight.Medium else FontWeight.Normal)
            }
            Text(
                when {
                    row.confirmed && row.hasCorrection -> "확정 · 교정 후보 적용"
                    row.confirmed -> "확정 · 원본 유지"
                    row.correctionError != null -> "교정 실패 · 원본 유지: ${row.correctionError}"
                    row.hasCorrection -> "자동 보정 · 미확정"
                    row.needsReview -> "검토 대상 · 원본 유지"
                    else -> "원본 유지"
                },
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            if (row.confirmed && row.correctionError != null) {
                Text("교정 실패 기록: ${row.correctionError}", style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            if (row.needsReview) ReviewActions(row, reviewEnabled, onReview)
        }
    }
}

@Composable
private fun ReviewActions(row: SegmentRowUiModel, enabled: Boolean, onReview: (String, String?) -> Unit) {
    var chosenId by remember(row.id, row.candidates, row.selectedCandidateId) {
        mutableStateOf(row.selectedCandidateId ?: row.candidates.firstOrNull()?.id)
    }
    var menuOpen by remember { mutableStateOf(false) }
    val chosen = row.candidates.find { it.id == chosenId }
    if (chosen != null && chosen.id != row.selectedCandidateId) {
        Text("교정 후보", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        SelectionContainer { Text(chosen.text, style = MaterialTheme.typography.bodyMedium) }
    }
    CompositionLocalProvider(LocalMinimumInteractiveComponentSize provides 0.dp) {
        Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
            if (row.candidates.size > 1) {
                Box {
                    ReviewButton("후보 선택 (${row.candidates.size})", enabled) { menuOpen = true }
                    DropdownMenu(expanded = menuOpen && enabled, onDismissRequest = { menuOpen = false }) {
                        row.candidates.forEachIndexed { index, candidate ->
                            DropdownMenuItem(text = {
                                Text("${index + 1}. ${candidate.text}", modifier = Modifier.widthIn(max = 360.dp),
                                    maxLines = 3, overflow = TextOverflow.Ellipsis)
                            }, onClick = { chosenId = candidate.id; menuOpen = false })
                        }
                    }
                }
            }
            if (chosen != null) ReviewButton("후보 적용",
                enabled && !(row.confirmed && row.selectedCandidateId == chosen.id)) { onReview(row.id, chosen.id) }
            ReviewButton("원본 유지", enabled && !(row.confirmed && row.selectedCandidateId == null)) { onReview(row.id, null) }
        }
    }
}

@Composable
private fun ReviewButton(label: String, enabled: Boolean, action: () -> Unit) {
    OutlinedButton(onClick = action, enabled = enabled, shape = RoundedCornerShape(4.dp),
        modifier = Modifier.height(28.dp), contentPadding = PaddingValues(horizontal = 8.dp, vertical = 2.dp)) {
        Text(label, style = MaterialTheme.typography.bodySmall)
    }
}

@Composable
private fun MergedResult(text: String, state: TranscriptionUiState, scrollbars: TranscriptScrollbars?) {
    val scrollState = rememberScrollState()
    val scrollbarGutter = if (scrollbars == null) 0.dp else 12.dp
    HorizontalDivider()
    Column(
        Modifier.fillMaxWidth().background(MaterialTheme.colorScheme.background)
            .padding(horizontal = 12.dp, vertical = 10.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            Text("병합 결과", style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold)
            Text(
                "${text.length}자 · 보정 ${state.correctedCount} · 검토 미확정 ${state.pendingReviewCount}",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        Box(Modifier.fillMaxWidth().heightIn(max = 140.dp)) {
            Box(Modifier.fillMaxWidth().padding(end = scrollbarGutter).verticalScroll(scrollState)) {
                SelectionContainer { Text(text, style = MaterialTheme.typography.bodyMedium) }
            }
            Box(Modifier.matchParentSize(), contentAlignment = Alignment.CenterEnd) {
                scrollbars?.Text(scrollState, Modifier.fillMaxHeight().padding(horizontal = 2.dp, vertical = 2.dp))
            }
        }
    }
}

private fun statusLabel(state: TranscriptionUiState): String = state.fileActivity ?: when (state.status) {
    ProcessingStatus.IDLE -> "대기"
    ProcessingStatus.CANCELLING -> "취소 중"
    ProcessingStatus.COMPLETED -> "완료"
    ProcessingStatus.PARTIAL_FAILURE -> "완료 · 일부 교정 실패"
    ProcessingStatus.FAILED -> "처리 실패"
    ProcessingStatus.CANCELLED -> "취소됨"
    ProcessingStatus.RESTORED_PARTIAL -> "복원 · 중간 결과 (다시 실행 가능)"
    ProcessingStatus.RUNNING -> when (state.stage) {
        ProcessingStage.TRANSCRIBING -> "전사 중 · 1/4"
        ProcessingStage.CORRECTING -> "검토 구간 교정 중 · 2/4"
        ProcessingStage.MERGING -> "병합 중 · 3/4"
        ProcessingStage.SAVING -> "결과 저장 중 · 4/4"
        else -> "준비 중"
    }
}
