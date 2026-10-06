package com.example.capstone.domain.service

import com.example.capstone.domain.model.FailureInfo

/** Platform adapters expose structured diagnostics without leaking their JSON types into core. */
open class ServiceException(
    val errorInfo: FailureInfo,
    cause: Throwable? = null,
    val requestId: String? = null,
) : Exception(errorInfo.message, cause)

fun Throwable.toFailureInfo(): FailureInfo =
    (this as? ServiceException)?.errorInfo
        ?: FailureInfo(null, message?.takeIf { it.isNotBlank() } ?: "작업에 실패했습니다.", null)
