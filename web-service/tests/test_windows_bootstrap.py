"""Opt-in clean Windows install using checksum-verified archives already in a cache."""

import json
import os
import shutil
import subprocess
from pathlib import Path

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
INSTALL_LOCATION = Path("새 설치 & 공백") / "web-service"


def fresh_checkout(tmp_path):
    root = tmp_path / INSTALL_LOCATION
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


@pytest.mark.parametrize("long_path", [False, True], ids=["normal-path", "long-path"])
def test_clean_setup_batch_run_stop_and_reconfigure_guard(tmp_path, long_path):
    if long_path:
        # Keep the scripts reachable by cmd while the installed DLL paths exceed MAX_PATH.
        tmp_path /= "x" * max(1, 199 - len(str(tmp_path / INSTALL_LOCATION)))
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


def test_root_setup_resolves_relative_paths_before_delegating(tmp_path):
    root_setup = ROOT.parent / "setup.bat"
    if not root_setup.is_file():
        pytest.skip("repository-level setup.bat is required")
    root = tmp_path / "새 설치 & 공백"
    windows = root / "web-service/windows"
    windows.mkdir(parents=True)
    shutil.copyfile(root_setup, root / "setup.bat")
    shutil.copyfile(ROOT / "windows/root-setup.ps1", windows / "root-setup.ps1")
    (windows / "setup.ps1").write_text(
        """
param(
    [switch]$PrepareToolsOnly, [switch]$NoPrompt, [switch]$Offline,
    [string]$Mode, [string]$RepoRoot, [string]$InferencePython,
    [string]$AssetRoot, [string]$FFmpegDir
)
Set-Location -LiteralPath (Join-Path $PSScriptRoot '..')
if ($PrepareToolsOnly) { exit 0 }
@{
    inference_python = $InferencePython
    asset_root = $AssetRoot
    ffmpeg_dir = $FFmpegDir
} | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $RepoRoot 'paths.json') -Encoding UTF8
exit 0
""",
        encoding="ascii",
    )
    setup = batch(
        root,
        "setup.bat",
        r"-Mode v2 -Offline -NoPrompt -InferencePython .\tools\python.exe "
        r"-AssetRoot .\models -FFmpegDir .\tools",
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    output = setup.communicate(timeout=30)[0].decode("utf-8", errors="replace")
    assert setup.returncode == 0, output
    paths = json.loads((root / "paths.json").read_text(encoding="utf-8-sig"))
    assert paths == {
        "inference_python": str(root / "tools/python.exe"),
        "asset_root": str(root / "models"),
        "ffmpeg_dir": str(root / "tools"),
    }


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
