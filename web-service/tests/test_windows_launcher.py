import json
import os
import shutil
import socket
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
from conftest import wave_bytes
from test_media_integration import FFMPEG, FFPROBE
from test_worker_process import wait_for

from stt_service.adapters.worker_lock import WorkerAlreadyRunning, WorkerLock
from stt_service.windows_config import (
    LauncherError,
    atomic_json,
    configure,
    load_config,
    load_profile,
    validate_gpu_probe,
)
from stt_service.windows_launcher import run

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows launcher")
FAKE_GPU = {
    "python": "3.13.13",
    "torch": "2.11.0+cu128",
    "transformers": "5.17.0",
    "cuda_available": True,
    "gpu": "TEST DOUBLE",
}


def make_root(tmp_path):
    root = tmp_path / "한글 공백 web-service"
    root.mkdir()
    for name in ("pyproject.toml", "uv.lock", ".python-version", "local-engine.example.json"):
        shutil.copyfile(ROOT / name, root / name)
    return root


def configure_mock(root, port):
    tools = root / "var/tools"
    tools.mkdir(parents=True)
    for name in ("ffprobe.exe", "ffmpeg.exe"):
        (tools / name).write_bytes(b"fake path for configuration-only test")
    config = configure(root, mode="mock", port=port, no_input=True)
    if FFPROBE and FFMPEG:
        config = config.model_copy(update={"ffprobe": Path(FFPROBE), "ffmpeg": Path(FFMPEG)})
        atomic_json(root / "var/launcher.json", config.model_dump(mode="json"))
    return config


def free_port():
    with socket.socket() as candidate:
        candidate.bind(("127.0.0.1", 0))
        return candidate.getsockname()[1]


def cli(root, command, *args):
    return [
        sys.executable,
        "-X",
        "utf8",
        "-m",
        "stt_service.windows_launcher",
        "--root",
        str(root),
        command,
        *args,
    ]


@contextmanager
def manager(root, *, harness=False):
    environment = os.environ.copy()
    environment.update(PYTHONUTF8="1", PYTHONPATH=str(ROOT / "src"))
    command = (
        [sys.executable, "-X", "utf8", str(ROOT / "tests/launcher_harness.py"), str(root)]
        if harness
        else cli(root, "run", "--no-browser")
    )
    with (root / "manager-test.log").open("wb") as log:
        process = subprocess.Popen(
            command,
            cwd=ROOT,
            env=environment,
            stdout=log,
            stderr=log,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        try:

            def ready():
                if process.poll() is not None:
                    pytest.fail(
                        (root / "manager-test.log").read_text(encoding="utf-8", errors="replace")
                    )
                path = root / "var/runtime/launcher-state.json"
                return (
                    path.is_file()
                    and json.loads(path.read_text(encoding="utf-8")).get("phase") == "running"
                )

            wait_for(ready, timeout=15)
            state = json.loads(
                (root / "var/runtime/launcher-state.json").read_text(encoding="utf-8")
            )
            yield process, state
        finally:
            if process.poll() is None:
                subprocess.run(
                    cli(root, "stop"),
                    env=environment,
                    capture_output=True,
                    timeout=35,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=10)


def stop_cli(root):
    return subprocess.run(
        cli(root, "stop"),
        capture_output=True,
        timeout=35,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )


def test_mock_setup_is_private_and_preserves_existing_data(tmp_path):
    root = make_root(tmp_path)
    config = configure_mock(root, 8123)
    assert config.mode == "mock" and config.engine_profile is None
    data = root / "var/preserve-me.txt"
    data.write_text("existing data", encoding="utf-8")
    again = configure(root, no_input=True)
    assert again.port == 8123 and again.mode == "mock"
    assert data.read_text(encoding="utf-8") == "existing data"
    assert load_config(root) == again
    assert not (root / "var/local-engine.json").exists()


@pytest.mark.parametrize(
    "changes",
    [{"cuda_available": False}, {"transformers": "0.0"}, {"torch": "0.0"}, {"python": "3.14.0"}],
)
def test_gpu_probe_requires_team_environment(changes):
    with pytest.raises(LauncherError):
        validate_gpu_probe(FAKE_GPU | changes)


def test_failed_local_setup_does_not_replace_mock_settings(tmp_path):
    root = make_root(tmp_path)
    configure_mock(root, 8124)
    before = (root / "var/launcher.json").read_bytes()
    with pytest.raises(LauncherError):
        configure(root, mode="local", no_input=True)
    assert (root / "var/launcher.json").read_bytes() == before


@pytest.mark.media
@pytest.mark.skipif(not FFPROBE or not FFMPEG, reason="media tools required")
def test_resident_launcher_uses_engine_setup_and_reuses_process_after_wav_and_m4a(tmp_path):
    root = make_root(tmp_path)
    port = free_port()
    configure_mock(root, port)
    repo = tmp_path / "팀 저장소"
    engine = repo / "speech2text-v2"
    module = engine / "transcription_pipeline"
    module.mkdir(parents=True)
    (module / "worker.py").touch()
    fixture_path = ROOT / "tests/resident_fixture.py"
    audit = tmp_path / "requests.jsonl"
    (module / "__main__.py").write_text(
        "import runpy, sys\n"
        f"sys.argv += ['success', {str(audit)!r}]\n"
        f"runpy.run_path({str(fixture_path)!r}, run_name='__main__')\n",
        encoding="utf-8",
    )
    assets = tmp_path / "모델 폴더"
    vad = assets / "pyannote-segmentation-3.0"
    whisper = assets / "whisper-large-v3-turbo"
    vad.mkdir(parents=True)
    whisper.mkdir()
    (vad / "model.pt").touch()
    (whisper / "config.json").write_text('{"model_type":"whisper"}', encoding="utf-8")
    for name in (
        "preprocessor_config.json",
        "generation_config.json",
        "tokenizer.json",
        "model.safetensors",
    ):
        (whisper / name).touch()
    tools = Path(FFMPEG).parent
    atomic_json(
        engine / ".cache/runtime-config.json", {"asset_root": str(assets), "ffmpeg_dir": str(tools)}
    )
    config = configure(
        root,
        mode="resident",
        repo_root=str(repo),
        no_input=True,
        inference_python=sys._base_executable,
        probe=lambda _: FAKE_GPU,
    )
    selected = load_profile(config)
    assert config.engine_profile.name == "resident-engine.json"
    assert selected.working_directory == engine
    assert selected.environment == {"STTP_ASSET_ROOT": str(assets), "STTP_FFMPEG_DIR": str(tools)}
    assert selected.command[1:] == ("-X", "utf8", "-m", "transcription_pipeline")
    config = config.model_copy(update={"ffprobe": Path(FFPROBE), "ffmpeg": Path(FFMPEG)})
    atomic_json(root / "var/launcher.json", config.model_dump(mode="json"))
    wav = tmp_path / "input.wav"
    wav.write_bytes(wave_bytes(1))
    m4a = tmp_path / "input.m4a"
    subprocess.run(
        [FFMPEG, "-nostdin", "-v", "error", "-i", str(wav), "-c:a", "aac", str(m4a)],
        check=True,
        capture_output=True,
        timeout=10,
    )
    paths = []
    with (
        manager(root, harness=True),
        httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as api,
    ):
        settings = api.get("/v1/admin/settings").json()
        assert settings["local_stt_provider"] == "resident"
        for audio in (wav, m4a):
            response = api.post("/v1/jobs", files={"file": (audio.name, audio.read_bytes())})
            assert response.status_code == 202, response.text
            path = response.headers["location"]
            wait_for(lambda: api.get(path).json()["status"] == "completed", timeout=15)
            assert api.get(path).json()["outcome"] == "success"
            assert api.get(path + "/transcript?format=txt").text == "합성 문장 확인"
            paths.append(path)
        requests = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines()]
        assert len(requests) == 2 and requests[0]["pid"] == requests[1]["pid"]
    with (
        manager(root, harness=True),
        httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as api,
    ):
        for path in paths:
            assert api.get(path + "/transcript").json()["text"] == "합성 문장 확인"
    assert len(audit.read_text(encoding="utf-8").splitlines()) == 2


def test_local_setup_and_queued_job_keep_the_original_profile(tmp_path):
    from conftest import StubInspector
    from fastapi.testclient import TestClient

    from stt_service.config import RuntimeConfig
    from stt_service.main import create_app

    root = make_root(tmp_path)
    configure_mock(root, 8125)
    repo = tmp_path / "synthetic-team"
    for name in (
        "midterm_eval/adapters/b_worker.py",
        "midterm_eval/adapters/stt_runner.py",
        "midterm_eval/adapters/contract.py",
        "speech2text/main.py",
    ):
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# test fixture, never executed", encoding="utf-8")
    model = tmp_path / "synthetic-model"
    model.mkdir()
    (model / "config.json").write_text('{"model_type":"whisper"}', encoding="utf-8")
    (model / "preprocessor_config.json").write_text("{}", encoding="utf-8")
    (model / "model.safetensors").write_bytes(b"not real weights; never loaded")
    config = configure(
        root,
        mode="local",
        no_input=True,
        inference_python=sys.executable,
        model_path=str(model),
        repo_root=str(repo),
        probe=lambda _: FAKE_GPU,
    )
    profile = load_profile(config)
    assert profile.max_duration_ms == 10800000
    legacy = profile.model_copy(update={"max_duration_ms": 1800000})
    atomic_json(config.engine_profile, legacy.model_dump(mode="json"))
    configure(root, mode="local", no_input=True, probe=lambda _: FAKE_GPU)
    profile = load_profile(load_config(root))
    assert profile.max_duration_ms == 10800000
    assert profile.command[0] == str(Path(sys.executable).resolve())
    app = create_app(RuntimeConfig(data_dir=root / "var", local_engine=profile), StubInspector())
    with TestClient(app, base_url="http://127.0.0.1") as api:
        revision = api.get("/v1/admin/settings").json()["revision"]
        assert (
            api.patch(
                "/v1/admin/settings",
                json={"expected_revision": revision, "local_stt_provider": "v1"},
            ).status_code
            == 200
        )
        assert (
            api.post("/v1/jobs", files={"file": ("synthetic.wav", wave_bytes())}).status_code == 202
        )
    before = (root / "var/launcher.json").read_bytes()
    shutil.copytree(model, model.parent / "other-model")
    with pytest.raises(LauncherError, match="대기"):
        configure(root, mode="mock", no_input=True)
    with pytest.raises(LauncherError, match="대기"):
        configure(
            root,
            mode="local",
            no_input=True,
            model_path=str(model.parent / "other-model"),
            probe=lambda _: FAKE_GPU,
        )
    assert (root / "var/launcher.json").read_bytes() == before
    assert load_profile(load_config(root)).fingerprint == profile.fingerprint


def test_cancelled_probe_process_is_stopped_promptly(tmp_path):
    import time

    from stt_service.adapters.engines.process import exchange
    from stt_service.domain.models import ServiceError

    started = time.monotonic()
    with pytest.raises(ServiceError) as raised:
        exchange(
            (sys.executable, "-c", "import time; time.sleep(30)"),
            cwd=tmp_path,
            environment=os.environ.copy(),
            body=b"",
            timeout=60,
            max_stdout=1024,
            cancelled=lambda: time.monotonic() - started > 0.2,
        )
    assert raised.value.info.code == "ENGINE_CANCELLED"
    assert time.monotonic() - started < 5


@pytest.mark.media
@pytest.mark.skipif(not FFPROBE or not FFMPEG, reason="media tools required")
def test_launcher_start_duplicate_stop_and_persisted_restart(tmp_path):
    root = make_root(tmp_path)
    config = configure_mock(root, free_port())
    with (
        manager(root) as (process, state),
        httpx.Client(base_url=f"http://127.0.0.1:{config.port}", trust_env=False) as api,
    ):
        duplicate = subprocess.run(
            cli(root, "run", "--no-browser"),
            capture_output=True,
            timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        assert duplicate.returncode == 0
        assert (
            json.loads((root / "var/runtime/launcher-state.json").read_text(encoding="utf-8"))[
                "run_id"
            ]
            == state["run_id"]
        )
        accepted = api.post("/v1/jobs", files={"file": ("fixture.wav", wave_bytes())})
        assert accepted.status_code == 202
        path = accepted.headers["location"]
        wait_for(lambda: api.get(path).json()["status"] == "completed")
        transcript = api.get(path + "/transcript").json()
        with pytest.raises(LauncherError):
            configure(root, mode="mock", no_input=True)
        stopped = stop_cli(root)
        assert stopped.returncode == 0, stopped.stderr.decode("utf-8", errors="replace")
        process.wait(timeout=10)
    assert not (root / "var/runtime/launcher-state.json").exists()
    with (
        manager(root),
        httpx.Client(base_url=f"http://127.0.0.1:{config.port}", trust_env=False) as api,
    ):
        assert api.get(path + "/transcript").json() == transcript
        assert api.get(path + "/transcript?format=txt").content == transcript["text"].encode(
            "utf-8"
        )


def test_occupied_port_does_not_stop_foreign_listener(tmp_path):
    root = make_root(tmp_path)
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        config = configure_mock(root, listener.getsockname()[1])
        with pytest.raises(LauncherError, match="포트"):
            run(root, no_browser=True)
        with socket.create_connection(("127.0.0.1", config.port), timeout=1):
            pass
        assert not (root / "var/runtime/launcher-state.json").exists()


def test_manual_worker_is_not_adopted_or_stopped(tmp_path):
    root = make_root(tmp_path)
    configure_mock(root, free_port())
    lock = WorkerLock(root / "var")
    lock.acquire()
    try:
        with pytest.raises(LauncherError, match="별도로"):
            run(root, no_browser=True)
        with pytest.raises(WorkerAlreadyRunning):
            WorkerLock(root / "var").acquire()
    finally:
        lock.release()


def test_changed_dependency_lock_requires_setup(tmp_path):
    root = make_root(tmp_path)
    configure_mock(root, free_port())
    with (root / "uv.lock").open("a", encoding="utf-8") as lock:
        lock.write("\n# dependency lock changed\n")
    with pytest.raises(LauncherError, match="setup.bat"):
        run(root, no_browser=True)


@pytest.mark.media
@pytest.mark.skipif(not FFPROBE or not FFMPEG, reason="media tools required")
def test_browser_opens_after_api_and_worker_are_ready(tmp_path, monkeypatch):
    root = make_root(tmp_path)
    configure_mock(root, free_port())
    opened = []

    def browser(url):
        with httpx.Client(trust_env=False) as api:
            assert api.get(url + "/healthz").json()["worker_available"] is True
        state = json.loads((root / "var/runtime/launcher-state.json").read_text(encoding="utf-8"))
        assert state["phase"] == "running"
        (root / f"var/runtime/launcher-stop-{state['run_id']}").write_text(
            state["run_id"], encoding="ascii"
        )
        opened.append(url)
        return True

    monkeypatch.setattr("stt_service.windows_launcher.webbrowser.open", browser)
    assert run(root) == 0 and len(opened) == 1


@pytest.mark.media
@pytest.mark.skipif(not FFPROBE or not FFMPEG, reason="media tools required")
def test_manager_hard_exit_closes_owned_api_and_worker(tmp_path):
    import win32api
    import win32con
    import win32event

    root = make_root(tmp_path)
    configure_mock(root, free_port())
    with manager(root) as (process, state):
        handles = [
            win32api.OpenProcess(win32con.SYNCHRONIZE, False, state[name])
            for name in ("api_pid", "worker_pid")
        ]
        try:
            process.terminate()
            process.wait(timeout=10)
            for handle in handles:
                assert win32event.WaitForSingleObject(handle, 5000) == win32event.WAIT_OBJECT_0
        finally:
            for handle in handles:
                handle.Close()
    assert stop_cli(root).returncode == 0
    with manager(root):
        pass


@pytest.mark.media
@pytest.mark.skipif(not FFPROBE or not FFMPEG, reason="media tools required")
def test_launcher_stop_closes_nested_engine_and_recovers_interrupted_job(tmp_path):
    import pywintypes
    import win32api
    import win32con
    import win32event
    from test_local_v1 import profile

    root = make_root(tmp_path)
    config = configure_mock(root, free_port())
    model = root / "fake-model"
    model.mkdir()
    (model / "config.json").write_text('{"model_type":"whisper"}', encoding="utf-8")
    (model / "preprocessor_config.json").write_text("{}", encoding="utf-8")
    (model / "model.safetensors").write_bytes(b"synthetic structure only, never loaded")
    marker = root / "engine-child.pid"
    engine = profile(root, "child_sleep", marker, timeout_seconds=30).model_copy(
        update={"environment": {"CAPSTONE_STT_MODEL": str(model)}}
    )
    profile_path = root / "var/local-engine.json"
    atomic_json(profile_path, engine.model_dump(mode="json"))
    config = config.model_copy(update={"mode": "local", "engine_profile": profile_path})
    atomic_json(root / "var/launcher.json", config.model_dump(mode="json"))
    with (
        manager(root, harness=True) as (process, _),
        httpx.Client(base_url=f"http://127.0.0.1:{config.port}", trust_env=False) as api,
    ):
        accepted = api.post("/v1/jobs", files={"file": ("fixture.wav", wave_bytes(1))})
        assert accepted.status_code == 202
        path = accepted.headers["location"]
        wait_for(marker.exists)
        child_id = int(marker.read_text(encoding="utf-8"))
        assert stop_cli(root).returncode == 0
        process.wait(timeout=10)
        try:
            handle = win32api.OpenProcess(win32con.SYNCHRONIZE, False, child_id)
        except pywintypes.error as error:
            assert error.args[0] == 87
        else:
            try:
                assert win32event.WaitForSingleObject(handle, 5000) == win32event.WAIT_OBJECT_0
            finally:
                handle.Close()
    marker_time = marker.stat().st_mtime_ns
    with (
        manager(root, harness=True),
        httpx.Client(base_url=f"http://127.0.0.1:{config.port}", trust_env=False) as api,
    ):
        assert api.get(path).json()["error"]["code"] == "WORKER_INTERRUPTED"
        timing = api.get(path).json()["timings"]
        stage = next(s for s in timing["stages"] if s["stage"] == "local_transcription")
        assert stage["status"] == "interrupted" and stage["elapsed_ms"] is None
        assert timing["worker_elapsed_ms"] is None
        assert marker.stat().st_mtime_ns == marker_time


def _make_fake_v2_repo(tmp_path: Path, tools_dir: Path) -> tuple[Path, Path, Path]:
    tools_dir.mkdir(parents=True, exist_ok=True)
    for name in ("ffmpeg.exe", "ffprobe.exe"):
        (tools_dir / name).write_bytes(b"placeholder")
    repo = tmp_path / "팀 저장소"
    engine = repo / "speech2text-v2"
    module = engine / "transcription_pipeline"
    module.mkdir(parents=True)
    (module / "worker.py").write_text("# v2 worker\n", encoding="utf-8")
    (engine / "pyproject.toml").write_text(
        '[project]\nname = "sttp-transcription"\nversion = "0.2.0rc2"\n',
        encoding="utf-8",
    )
    manifest = engine / "assets-manifest.json"
    manifest.write_text('{"schema": 1, "assets": []}\n', encoding="utf-8")
    assets = tmp_path / "v2 모델"
    vad = assets / "pyannote-segmentation-3.0"
    whisper = assets / "whisper-large-v3-turbo"
    vad.mkdir(parents=True)
    whisper.mkdir()
    (vad / "model.pt").write_bytes(b"vad")
    (whisper / "config.json").write_text('{"model_type":"whisper"}', encoding="utf-8")
    for name in (
        "preprocessor_config.json",
        "generation_config.json",
        "tokenizer.json",
        "model.safetensors",
    ):
        (whisper / name).write_bytes(b"placeholder")
    atomic_json(
        engine / ".cache/runtime-config.json",
        {"asset_root": str(assets), "ffmpeg_dir": str(tools_dir)},
    )
    return repo, assets, manifest


def test_v2_setup_builds_profile_from_engine_runtime_config(tmp_path):
    import hashlib

    from stt_service.domain.local_engine import V2EngineConfig

    root = make_root(tmp_path)
    tools = root / "var/tools"
    repo, assets, manifest = _make_fake_v2_repo(tmp_path, tools)
    config = configure(
        root,
        mode="v2",
        port=8130,
        repo_root=str(repo),
        no_input=True,
        inference_python=sys._base_executable,
        probe=lambda _: FAKE_GPU,
    )
    assert config.mode == "local"
    assert config.engine_profile == root / "var/local-engine.json"
    profile = load_profile(config)
    assert isinstance(profile, V2EngineConfig)
    assert profile.provider == "v2"
    assert profile.package_version == "0.2.0rc2"
    assert profile.working_directory == (repo / "speech2text-v2").resolve()
    assert profile.environment == {
        "STTP_ASSET_ROOT": str(assets.resolve()),
        "STTP_FFMPEG_DIR": str(tools.resolve()),
    }
    assert profile.assets_revision == hashlib.sha256(manifest.read_bytes()).hexdigest()
    assert len(profile.code_revision) == 40
    setup_result = json.loads((root / "var/setup-result.json").read_text(encoding="utf-8"))
    assert setup_result["mode"] == "local"
    assert setup_result["provider"] == "v2"


def test_v2_interactive_prompt_and_validation_errors(tmp_path, monkeypatch):
    from stt_service.domain.local_engine import V2EngineConfig

    root = make_root(tmp_path)
    tools = root / "var/tools"
    repo, _, manifest = _make_fake_v2_repo(tmp_path, tools)
    answers = iter(["2", str(repo), sys._base_executable, "", ""])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    config = configure(root, mode="ask", port=8131, probe=lambda _: FAKE_GPU)
    assert isinstance(load_profile(config), V2EngineConfig)

    # Re-running interactive ask should default to option 2 (v2) when pressing Enter.
    seen_prompts = []

    def accept_defaults(prompt=""):
        seen_prompts.append(prompt)
        return ""

    monkeypatch.setattr("builtins.input", accept_defaults)
    reconfigured = configure(root, mode="ask", port=8132, probe=lambda _: FAKE_GPU)
    assert "[2]" in seen_prompts[0]
    assert reconfigured.port == 8132
    assert isinstance(load_profile(reconfigured), V2EngineConfig)

    # Passing -ModelPath to v2 mode should guide the user to -AssetRoot.
    with pytest.raises(LauncherError, match="-AssetRoot"):
        configure(
            root,
            mode="v2",
            model_path=str(tmp_path),
            no_input=True,
            probe=lambda _: FAKE_GPU,
        )

    # Missing assets-manifest.json should fail clearly.
    manifest.unlink()
    with pytest.raises(LauncherError, match="assets-manifest.json"):
        configure(
            root,
            mode="v2",
            repo_root=str(repo),
            no_input=True,
            inference_python=sys._base_executable,
            probe=lambda _: FAKE_GPU,
        )
