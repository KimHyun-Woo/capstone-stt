package com.example.capstone.domain.service

import com.example.capstone.domain.model.AudioAsset
import com.example.capstone.domain.model.FileRef

interface FileService {
    suspend fun importAudio(source: FileRef): AudioAsset
    suspend fun writeText(destination: FileRef, text: String)
}
