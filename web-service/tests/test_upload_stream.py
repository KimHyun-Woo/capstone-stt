from dataclasses import replace

import httpx
import pytest
from conftest import StubInspector
from starlette.formparsers import MultiPartParser
from starlette.requests import ClientDisconnect, Request

from stt_service.api.uploads import uploaded_file
from stt_service.main import create_app


@pytest.fixture
def anyio_backend():
    return "asyncio"


def multipart_parts(payload):
    return [
        b'--boundary\r\nContent-Disposition: form-data; name="file"; filename="x.wav"\r\n'
        b"Content-Type: audio/wav\r\n\r\n",
        payload,
        b"\r\n--boundary--\r\n",
    ]


@pytest.mark.anyio
async def test_stream_limit_without_length_stops_before_full_request(config, monkeypatch):
    config = replace(config, max_file_bytes=32)
    app = create_app(config, StubInspector())
    consumed = []
    closed_files = []
    original = MultiPartParser.on_headers_finished

    def track_spool(parser):
        original(parser)
        if parser._current_part.file:
            closed_files.append(parser._current_part.file.file)

    monkeypatch.setattr(MultiPartParser, "on_headers_finished", track_spool)

    async def body():
        for index, part in enumerate(multipart_parts(b"x" * 33)):
            consumed.append(index)
            yield part

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            response = await client.post(
                "/v1/jobs",
                content=body(),
                headers={"content-type": "multipart/form-data; boundary=boundary"},
            )
            assert response.status_code == 413
            assert consumed == [0, 1]
            assert (await client.get("/v1/jobs")).json()["items"] == []
    assert closed_files and all(file.closed for file in closed_files)
    assert not list((config.data_dir / "uploads").iterdir())


@pytest.mark.anyio
async def test_interrupted_and_truncated_upload_close_spools(config, monkeypatch):
    app = create_app(config, StubInspector())
    spools = []
    original = MultiPartParser.on_headers_finished

    def track(parser):
        original(parser)
        if parser._current_part.file:
            spools.append(parser._current_part.file.file)

    monkeypatch.setattr(MultiPartParser, "on_headers_finished", track)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            truncated = b"".join(multipart_parts(b"x")[:2])
            response = await client.post(
                "/v1/jobs",
                content=truncated,
                headers={"content-type": "multipart/form-data; boundary=boundary"},
            )
            assert response.status_code == 400

            messages = iter(
                [
                    {"type": "http.request", "body": multipart_parts(b"x")[0], "more_body": True},
                    {"type": "http.disconnect"},
                ]
            )

            async def receive():
                return next(messages)

            request = Request(
                {
                    "type": "http",
                    "method": "POST",
                    "path": "/v1/jobs",
                    "headers": [(b"content-type", b"multipart/form-data; boundary=boundary")],
                },
                receive=receive,
            )
            with pytest.raises(ClientDisconnect):
                async with uploaded_file(request, config):
                    pytest.fail("Disconnected file must not reach the application")
            assert (await client.get("/v1/jobs")).json()["items"] == []
    assert spools and all(spool.closed for spool in spools)


@pytest.mark.anyio
async def test_actual_body_limit_cannot_be_bypassed_with_small_declared_length(config):
    config = replace(config, max_file_bytes=32, multipart_overhead_bytes=256)
    app = create_app(config, StubInspector())

    async def stream():
        yield b"x" * 289

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            response = await client.post(
                "/v1/jobs",
                content=stream(),
                headers={
                    "content-type": "multipart/form-data; boundary=boundary",
                    "content-length": "1",
                },
            )
            assert response.status_code == 413
