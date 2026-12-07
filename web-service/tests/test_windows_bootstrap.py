"""Opt-in clean Windows install using checksum-verified archives already in a cache."""

import json
import os
import shutil
import subprocess

import httpx
import pytest
from conftest import wave_bytes
from test_windows_launcher import ROOT, free_port
from test_worker_process import wait_for

pytestmark = [
    pytest.mark.windows_bootstrap,
    pytest.mark.skipif(
        os.name != "nt" or os.getenv("STT_TEST_WINDOWS_BOOTSTRAP") != "1",
        reason="opt in with verified tool archives, Python and uv dependency caches",
    ),
]


def fresh_checkout(tmp_path):
    root = tmp_path / "새 설치 & 공백" / "web-service"
    root.mkdir(parents=True)
    for name in (
        "pyproject.toml",
        "uv.lock",
        ".python-version",
        "README.md",
        "local-engine.example.json",
        "llm.example.json",
        "vertex.example.json",
        "setup.bat",
        "run.bat",
        "stop.bat",
    ):
        shutil.copyfile(ROOT / name, root / name)
    shutil.copytree(ROOT / "windows", root / "windows")
    shutil.copytree(
        ROOT / "src", root / "src", ignore=shutil.ignore_patterns("__pycache__", "*.pyc")
    )
    return root


def batch(root, name, arguments="", **kwargs):
    environment = os.environ.copy()
    environment.pop("PYTHONPATH", None)
    environment.pop("PYTHONHOME", None)
    environment["STT_NO_PAUSE"] = "1"
    # /s /c strips the outer pair; the batch path remains quoted, including '&'.
    command = f'"{os.environ["COMSPEC"]}" /d /s /c ""{root / name}" {arguments}"'
    return subprocess.Popen(
        command,
        cwd=root.parent,
        env=environment,
        creationflags=subprocess.CREATE_NO_WINDOW,
        **kwargs,
    )


def test_clean_setup_batch_run_stop_and_reconfigure_guard(tmp_path):
    root = fresh_checkout(tmp_path)
    port = free_port()
    with (root / "setup-test.log").open("wb") as log:
        setup = batch(
            root, "setup.bat", f"-Mode mock -NoPrompt -Offline -Port {port}", stdout=log, stderr=log
        )
        assert setup.wait(timeout=120) == 0, (root / "setup-test.log").read_text(
            encoding="utf-8", errors="replace"
        )
    result = json.loads((root / "var/setup-result.json").read_text(encoding="utf-8"))
    assert result["mode"] == "mock" and result["actual_model_inference"] is False
    python = root / ".venv/Scripts/python.exe"
    packages = subprocess.check_output(
        [
            str(python),
            "-c",
            "import importlib.util; print(importlib.util.find_spec('torch')); print(importlib.util.find_spec('pytest'))",
        ],
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    assert packages.splitlines() == [b"None", b"None"]
    config_before = (root / "var/launcher.json").read_bytes()
    with (root / "run-test.log").open("wb") as log:
        runner = batch(root, "run.bat", "--no-browser", stdout=log, stderr=log)
        try:
            with httpx.Client(
                base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=3
            ) as api:

                def ready():
                    if runner.poll() is not None:
                        pytest.fail(
                            (root / "run-test.log").read_text(encoding="utf-8", errors="replace")
                        )
                    try:
                        return api.get("/healthz").json()["worker_available"]
                    except httpx.HTTPError:
                        return False

                wait_for(ready, timeout=20)
                duplicate = batch(root, "run.bat", "--no-browser", stdout=log, stderr=log)
                assert duplicate.wait(timeout=10) == 0
                reconfigure = batch(
                    root, "setup.bat", "-Mode mock -NoPrompt -Offline", stdout=log, stderr=log
                )
                assert reconfigure.wait(timeout=15) == 1
                assert (root / "var/launcher.json").read_bytes() == config_before
                submitted = api.post("/v1/jobs", files={"file": ("synthetic.wav", wave_bytes())})
                assert submitted.status_code == 202
                path = submitted.headers["location"]
                wait_for(lambda: api.get(path).json()["status"] == "completed")
                assert api.get(path + "/transcript?format=txt").status_code == 200
        finally:
            stopper = batch(root, "stop.bat", stdout=log, stderr=log)
            assert stopper.wait(timeout=35) == 0
            assert runner.wait(timeout=10) == 0
    assert not (root / "var/runtime/launcher-state.json").exists()
    with httpx.Client(trust_env=False) as api:
        with pytest.raises(httpx.HTTPError):
            api.get(f"http://127.0.0.1:{port}/healthz", timeout=1)


def test_setup_rejects_corrupt_archive_before_installation(tmp_path, monkeypatch):
    root = fresh_checkout(tmp_path)
    cache = tmp_path / "corrupt-cache"
    cache.mkdir()
    specification = json.loads((root / "windows/tools.json").read_text())
    (cache / specification["uv"]["archive"]).write_bytes(b"corrupt test fixture")
    monkeypatch.setenv("STT_SETUP_DOWNLOADS_DIR", str(cache))
    setup = batch(
        root,
        "setup.bat",
        "-Mode mock -NoPrompt -Offline",
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    output = setup.communicate(timeout=20)[0].decode("utf-8", errors="replace")
    assert setup.returncode == 1 and "SHA-256 mismatch" in output
    assert not (root / ".venv").exists()
    assert not (root / "var/launcher.json").exists()
