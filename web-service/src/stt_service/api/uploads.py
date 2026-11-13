from contextlib import asynccontextmanager

from asyncer import asyncify
from fastapi import Request
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from stt_service.config import RuntimeConfig
from stt_service.domain.models import ServiceError


class LimitedMultipartParser(MultiPartParser):
    """Starlette 1.10 extension: cap file bytes before spooling, not after parsing."""

    def __init__(self, *args, max_file_bytes: int, **kwargs):
        super().__init__(*args, max_files=1, max_fields=1, max_part_size=8192, **kwargs)
        self.max_file_bytes = max_file_bytes
        self.file_bytes = 0
        self.header_bytes = 0
        self.ended = False

    def on_part_begin(self) -> None:
        super().on_part_begin()
        self.file_bytes = 0
        self.header_bytes = 0

    def _header_count(self, size: int) -> None:
        self.header_bytes += size
        if self.header_bytes > 8192:
            raise MultiPartException("Multipart headers too large")

    def on_header_field(self, data: bytes, start: int, end: int) -> None:
        self._header_count(end - start)
        super().on_header_field(data, start, end)

    def on_header_value(self, data: bytes, start: int, end: int) -> None:
        self._header_count(end - start)
        super().on_header_value(data, start, end)

    def on_headers_finished(self) -> None:
        super().on_headers_finished()
        if self._current_part.field_name != "file" or self._current_part.file is None:
            raise ServiceError("INVALID_REQUEST", "file 필드에 음성 파일 하나를 지정해 주세요.")

    def on_part_data(self, data: bytes, start: int, end: int) -> None:
        self.file_bytes += end - start
        if self.file_bytes > self.max_file_bytes:
            raise ServiceError("UPLOAD_TOO_LARGE", "파일 크기가 상한을 넘었습니다.")
        super().on_part_data(data, start, end)

    def on_end(self) -> None:
        self.ended = True


@asynccontextmanager
async def uploaded_file(request: Request, config: RuntimeConfig):
    body_limit = config.max_file_bytes + config.multipart_overhead_bytes
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            length = int(declared)
        except ValueError as exc:
            raise ServiceError("INVALID_REQUEST", "잘못된 Content-Length입니다.") from exc
        if length < 0:
            raise ServiceError("INVALID_REQUEST", "잘못된 Content-Length입니다.")
        if length > body_limit:
            raise ServiceError("UPLOAD_TOO_LARGE", "요청 크기가 상한을 넘었습니다.")
    if not request.headers.get("content-type") and declared in (None, "0"):
        raise ServiceError("INVALID_REQUEST", "file 필드에 음성 파일 하나가 필요합니다.")
    if (
        request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        != "multipart/form-data"
    ):
        raise ServiceError("INVALID_MULTIPART", "multipart/form-data 요청이 필요합니다.")

    async def bounded_stream():
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > body_limit:
                raise ServiceError("UPLOAD_TOO_LARGE", "요청 크기가 상한을 넘었습니다.")
            for offset in range(0, len(chunk), config.chunk_bytes):
                yield chunk[offset : offset + config.chunk_bytes]

    parser = LimitedMultipartParser(
        request.headers, bounded_stream(), max_file_bytes=config.max_file_bytes
    )
    form = None
    try:
        form = await parser.parse()
        if not parser.ended:
            raise ServiceError("INVALID_MULTIPART", "완료되지 않은 multipart 요청입니다.")
        items = form.multi_items()
        if len(items) != 1 or items[0][0] != "file" or not isinstance(items[0][1], UploadFile):
            raise ServiceError("INVALID_REQUEST", "file 필드에 음성 파일 하나가 필요합니다.")
        file = items[0][1]
        if not file.filename:
            raise ServiceError("INVALID_REQUEST", "파일명이 필요합니다.")
        yield file
    except MultiPartException as exc:
        if "Too many files" in str(exc):
            raise ServiceError("INVALID_REQUEST", "파일 하나만 제출할 수 있습니다.") from exc
        raise ServiceError(
            "INVALID_MULTIPART", "multipart 구조·파일 개수·필드를 확인해 주세요."
        ) from exc
    finally:
        if form is not None:
            await form.close()
        # A truncated body can end without on_part_end, so that file is not in FormData.
        for spool in parser._files_to_close_on_error:
            if not spool.closed:
                await asyncify(spool.close)()
