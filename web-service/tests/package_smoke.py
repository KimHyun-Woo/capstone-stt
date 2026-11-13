"""Run with a wheel-only Python environment; uses only stdlib + installed service.

Synthetic WAV, loopback API, separate installed worker, API restart, packaged UI.
No models or external STT calls. Service code must come from the installed wheel.
"""

import argparse
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import wave
from contextlib import contextmanager
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

import stt_service


def verify(
    work_dir: Path, ffprobe: Path, *, local_fixture: bool = False, ffmpeg: Path | None = None
) -> dict:
    work_dir = work_dir.resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    assert Path(stt_service.__file__).resolve().is_relative_to(Path(sys.prefix).resolve()), (
        "Run using a fresh environment with the wheel installed, not an editable checkout."
    )
    suffix = ".exe" if os.name == "nt" else ""
    scripts = Path(sys.executable).parent
    api_cli, worker_cli = scripts / f"stt-api{suffix}", scripts / f"stt-worker{suffix}"
    assert api_cli.is_file() and worker_cli.is_file()
    with socket.socket() as candidate:
        candidate.bind(("127.0.0.1", 0))
        port = candidate.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    opener = build_opener(ProxyHandler({}))

    def request(path, body=None, *, method="GET", headers=None):
        req = Request(base + path, data=body, method=method, headers=headers or {})
        try:
            with opener.open(req, timeout=5) as response:
                return response.status, response.read()
        except HTTPError as error:
            return error.code, error.read()

    with tempfile.TemporaryDirectory(prefix="wheel-run-", dir=work_dir) as folder:
        run_root = Path(folder).resolve()
        assert run_root.parent == work_dir
        environment = os.environ.copy()
        environment.pop("PYTHONPATH", None)
        environment.update(
            STT_DATA_DIR=str(run_root / "data"), STT_FFPROBE=str(ffprobe.resolve()), PYTHONUTF8="1"
        )
        environment.pop("STT_LOCAL_ENGINE_CONFIG", None)
        if local_fixture:
            from stt_service.domain.local_engine import V1EngineConfig

            assert ffmpeg is not None
            profile = V1EngineConfig(
                command=(
                    sys.executable,
                    "-X",
                    "utf8",
                    str(Path(__file__).with_name("v1_fixture.py").resolve()),
                    "success",
                ),
                working_directory=run_root,
                max_duration_ms=60000,
            )
            profile_path = run_root / "fixture-profile.json"
            profile_path.write_text(profile.model_dump_json(), encoding="utf-8")
            environment.update(
                STT_LOCAL_ENGINE_CONFIG=str(profile_path), STT_FFMPEG=str(ffmpeg.resolve())
            )
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

        @contextmanager
        def server():
            with (work_dir / "installed-api.log").open("ab") as log:
                process = subprocess.Popen(
                    [str(api_cli), "--port", str(port)],
                    cwd=run_root,
                    env=environment,
                    stdout=log,
                    stderr=log,
                    creationflags=flags,
                )
                try:
                    deadline = time.monotonic() + 15
                    while True:
                        assert process.poll() is None, (
                            "Installed API exited; inspect installed-api.log"
                        )
                        try:
                            if request("/healthz")[0] == 200:
                                break
                        except (URLError, TimeoutError):
                            pass
                        assert time.monotonic() < deadline, "Installed API startup timed out"
                        time.sleep(0.05)
                    yield
                finally:
                    if process.poll() is None:
                        if os.name == "nt":
                            # Windows console-script launchers keep a Python child.
                            # terminate() kills only the launcher and leaks that API.
                            stopped = subprocess.run(
                                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                                capture_output=True,
                                timeout=10,
                                creationflags=flags,
                            )
                            if stopped.returncode and process.poll() is None:
                                raise RuntimeError("Could not stop the installed API process tree")
                        else:
                            process.terminate()
                    process.wait(timeout=10)
                    # Verify the child stopped before temporary SQLite cleanup.
                    deadline = time.monotonic() + 5
                    while True:
                        try:
                            with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                                pass
                        except OSError:
                            break
                        if time.monotonic() >= deadline:
                            raise RuntimeError("Installed API child still holds the test port")
                        time.sleep(0.05)

        with server():
            revision = 1
            if local_fixture:
                status, value = request(
                    "/v1/admin/settings",
                    json.dumps(
                        {"expected_revision": revision, "local_stt_provider": "v1"}
                    ).encode(),
                    method="PATCH",
                    headers={"Content-Type": "application/json"},
                )
                assert status == 200 and json.loads(value)["pipeline_mode"] == "local"
                revision += 1
            for path in (
                "/",
                "/settings",
                "/docs",
                "/static/app.js",
                "/static/common.js",
                "/static/jobs.js",
                "/static/job.js",
                "/static/settings.js",
                "/static/style.css",
            ):
                assert request(path)[0] == 200, path
            buffer = io.BytesIO()
            with wave.open(buffer, "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(16000)
                wav.writeframes(bytes(16000 * 16 * 2))
            boundary = "p5-wheel-smoke-boundary"
            body = (
                f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="fixture.wav"\r\nContent-Type: audio/wav\r\n\r\n'.encode()
                + buffer.getvalue()
                + f"\r\n--{boundary}--\r\n".encode()
            )
            status, body = request(
                "/v1/jobs",
                body,
                method="POST",
                headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            )
            assert status == 202, body
            accepted = json.loads(body)
            path = accepted["status_url"]
            assert json.loads(request(path)[1])["status"] == "queued"
            assert request(f"/jobs/{accepted['job_id']}")[0] == 200
            worker = subprocess.run(
                [str(worker_cli), "--once"],
                cwd=run_root,
                env=environment,
                capture_output=True,
                timeout=15,
                creationflags=flags,
            )
            (work_dir / "installed-worker.log").write_bytes(worker.stdout + worker.stderr)
            assert worker.returncode == 0, "Installed worker failed; inspect installed-worker.log"
            job = json.loads(request(path)[1])
            assert job["outcome"] == "success" and job["cost"]["actual_external_request_count"] == 0
            assert job["cost"]["hybrid_estimated_amount"] is None
            transcript = request(path + "/transcript")[1]
            segments = request(path + "/segments")[1]
            txt = request(path + "/transcript?format=txt")[1]
            assert txt == json.loads(transcript)["text"].encode("utf-8")
            status, body = request(
                "/v1/admin/settings",
                json.dumps({"expected_revision": revision, "budget_ratio": 0}).encode(),
                method="PATCH",
                headers={"Content-Type": "application/json"},
            )
            assert status == 200 and json.loads(body)["revision"] == revision + 1
        with server():
            assert json.loads(request(path)[1]) == job
            assert request(path + "/transcript")[1] == transcript
            assert request(path + "/segments")[1] == segments
            assert request(path + "/transcript?format=txt")[1] == txt
            assert json.loads(request("/v1/admin/settings")[1])["revision"] == revision + 1
            assert job["pipeline_mode"] == ("local" if local_fixture else "mock")
    summary = {
        "installed_wheel_smoke": "passed",
        "python": sys.version.split()[0],
        "outside_checkout_cwd": True,
        "cli_api_and_worker": True,
        "mock_only": not local_fixture,
        "synthetic_only": True,
        "pipeline_mode": "local" if local_fixture else "mock",
        "actual_inference": False,
        "api_restart_persists_job_result_settings": True,
    }
    (work_dir / "installed-smoke.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", required=True, type=Path)
    parser.add_argument("--ffprobe", required=True, type=Path)
    parser.add_argument("--local-fixture", action="store_true")
    parser.add_argument("--ffmpeg", type=Path)
    args = parser.parse_args()
    if args.local_fixture and args.ffmpeg is None:
        parser.error("--local-fixture requires --ffmpeg")
    print(
        json.dumps(
            verify(
                args.work_dir, args.ffprobe, local_fixture=args.local_fixture, ffmpeg=args.ffmpeg
            )
        )
    )
