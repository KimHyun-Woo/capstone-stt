"""Windows current-user DPAPI; deliberately no plaintext fallback."""

import ctypes
import os
from ctypes import wintypes

from stt_service.domain.models import ServiceError


class Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


class WindowsSecrets:
    available = os.name == "nt"

    def _convert(self, data: bytes, decrypt=False):
        if not self.available:
            raise ServiceError(
                "CREDENTIAL_UNAVAILABLE", "이 서버는 Windows 계정용 DPAPI 보관을 지원하지 않습니다."
            )
        crypt = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        pointer = ctypes.POINTER(Blob)
        crypt.CryptProtectData.argtypes = [
            pointer,
            wintypes.LPCWSTR,
            pointer,
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            pointer,
        ]
        crypt.CryptUnprotectData.argtypes = [
            pointer,
            ctypes.c_void_p,
            pointer,
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            pointer,
        ]
        crypt.CryptProtectData.restype = crypt.CryptUnprotectData.restype = wintypes.BOOL
        kernel.LocalFree.argtypes = [ctypes.c_void_p]
        kernel.LocalFree.restype = ctypes.c_void_p
        buffer = ctypes.create_string_buffer(data)
        source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
        result = Blob()
        function = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
        if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
            raise ServiceError(
                "CREDENTIAL_UNAVAILABLE", "저장한 인증을 현재 Windows 계정에서 사용할 수 없습니다."
            )
        try:
            return ctypes.string_at(result.data, result.size)
        finally:
            if result.data:
                ctypes.memset(result.data, 0, result.size)
                kernel.LocalFree(result.data)

    def seal(self, data):
        return self._convert(data)

    def open(self, data):
        return self._convert(data, decrypt=True)
