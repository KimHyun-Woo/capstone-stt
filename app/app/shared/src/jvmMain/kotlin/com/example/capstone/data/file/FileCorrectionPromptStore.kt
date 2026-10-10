package com.example.capstone.data.file

import com.example.capstone.domain.service.CorrectionPromptStore
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.nio.file.Files
import java.nio.file.Path

/**
 * [userFile] is what C reads through `--prompt-file`; it is seeded from the team default
 * ([defaultFile], correction/prompts/default.txt) so the editor opens with text the user can delete and rewrite.
 */
class FileCorrectionPromptStore(private val userFile: Path, private val defaultFile: Path) : CorrectionPromptStore {
    /** Copy the default once; an existing user copy is never overwritten. */
    fun seed() {
        if (Files.exists(userFile) || !Files.isRegularFile(defaultFile)) return
        Files.createDirectories(userFile.toAbsolutePath().parent)
        Files.writeString(userFile, readDefault())
    }

    override suspend fun load(): String = withContext(Dispatchers.IO) {
        seed()
        if (Files.isRegularFile(userFile)) Files.readString(userFile).removePrefix("﻿").trimEnd() else readDefault()
    }

    override suspend fun save(text: String) {
        require(text.isNotBlank()) { "교정 지시문이 비어 있습니다." }
        withContext(Dispatchers.IO) {
            writeAtomically(userFile) { Files.writeString(it, text.trimEnd() + "\n") }
        }
    }

    override suspend fun defaultText(): String = withContext(Dispatchers.IO) { readDefault() }

    private fun readDefault(): String = Files.readString(defaultFile).removePrefix("﻿").trimEnd()
}
