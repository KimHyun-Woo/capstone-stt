"""Private per-PC launcher settings. Setup probes dependencies, never loads model weights."""

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import tomllib
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import portalocker
from pydantic import BaseModel, ConfigDict, Field

from stt_service.adapters.db.store import MIN_SQLITE_VERSION
from stt_service.adapters.engines.process import exchange
from stt_service.config import DEFAULT_MAX_DURATION_MS
from stt_service.domain.local_engine import (
    EngineConfig,
    ResidentEngineConfig,
    V1EngineConfig,
    V2EngineConfig,
    load_engine_config,
)


class LauncherError(RuntimeError):
    pass


class LauncherConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[1] = 1
    mode: Literal["mock", "local", "resident"]
    port: int = Field(ge=1024, le=65535, strict=True)
    web_python: Path
    lock_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    ffprobe: Path
    ffmpeg: Path
    engine_profile: Path | None = None
    configured_at: str


def service_root(path: Path) -> Path:
    root = path.resolve()
    if str(root).startswith("\\\\"):
        raise LauncherError("로컬 디스크에 clone한 폴더에서 실행해 주세요.")
    try:
        project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
        if project["project"]["name"] != "capstone-stt-web-service":
            raise ValueError("Wrong project")
    except (OSError, ValueError, KeyError) as exc:
        raise LauncherError("web-service 폴더를 확인해 주세요.") from exc
    if not (root / "var").resolve().is_relative_to(root):
        raise LauncherError("var 폴더는 현재 web-service 폴더 안에 있어야 합니다.")
    return root


def atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".part", delete=False) as output:
            temporary = Path(output.name)
            output.write(json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8"))
            output.flush()
            os.fsync(output.fileno())
        deadline = time.monotonic() + 2
        while True:
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                # Windows readers may briefly hold a handle without FILE_SHARE_DELETE.
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.02)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def lock_file(root: Path, name: str):
    folder = root / "var/runtime"
    folder.mkdir(parents=True, exist_ok=True)
    return portalocker.Lock(
        str(folder / name), mode="a+b", timeout=0, flags=portalocker.LOCK_EX | portalocker.LOCK_NB
    )


def dependency_hash(root: Path) -> str:
    return hashlib.sha256((root / "uv.lock").read_bytes()).hexdigest()


def load_config(root: Path) -> LauncherConfig:
    try:
        return LauncherConfig.model_validate_json((root / "var/launcher.json").read_bytes())
    except (OSError, ValueError) as exc:
        raise LauncherError("최초 설정이 필요합니다. setup.bat를 먼저 실행해 주세요.") from exc


def check_runtime(root: Path, config: LauncherConfig) -> None:
    if (
        not ((3, 13, 13) <= sys.version_info[:3] < (3, 14, 0))
        or sqlite3.sqlite_version_info < MIN_SQLITE_VERSION
    ):
        raise LauncherError("웹 Python·SQLite 버전을 맞추려면 setup.bat를 다시 실행해 주세요.")
    if config.web_python.resolve() != Path(
        sys.executable
    ).resolve() or config.lock_sha256 != dependency_hash(root):
        raise LauncherError("설치 경로나 의존성이 바뀌었습니다. setup.bat를 다시 실행해 주세요.")
    if not config.ffprobe.is_file() or not config.ffmpeg.is_file():
        raise LauncherError("FFmpeg·ffprobe가 없습니다. setup.bat를 다시 실행해 주세요.")


def validate_model_folder(path: Path) -> None:
    try:
        config = json.loads((path / "config.json").read_text(encoding="utf-8"))
        if (
            config.get("model_type") != "whisper"
            or not (path / "preprocessor_config.json").is_file()
        ):
            raise ValueError("Not a Whisper model folder")
        weights = (
            "model.safetensors",
            "model.safetensors.index.json",
            "pytorch_model.bin",
            "pytorch_model.bin.index.json",
        )
        if not any((path / name).is_file() for name in weights):
            raise ValueError("No local weights")
    except (OSError, ValueError, TypeError) as exc:
        raise LauncherError(
            "config.json·전처리 설정·가중치가 있는 로컬 Whisper 모델 폴더를 선택해 주세요."
        ) from exc


GPU_PROBE = """
import json, sys
import torch, transformers, numpy, scipy, soundfile
{engine_import}
ok = bool(torch.cuda.is_available())
print(json.dumps({'python':sys.version.split()[0], 'torch':torch.__version__,
 'transformers':transformers.__version__, 'cuda':torch.version.cuda,
 'cuda_available':ok, 'gpu':torch.cuda.get_device_name(0) if ok else None}))
"""


def validate_gpu_probe(result: dict) -> dict:
    if (
        not isinstance(result, dict)
        or result.get("cuda_available") is not True
        or not result.get("gpu")
    ):
        raise LauncherError("CUDA를 사용할 수 있는 GPU 추론 환경이 필요합니다.")
    if (
        result.get("transformers") != "5.17.0"
        or str(result.get("torch", "")).split("+", 1)[0] != "2.11.0"
    ):
        raise LauncherError(
            "팀 STT 기준인 torch 2.11.0·Transformers 5.17.0 환경을 선택해 주세요. 기존 환경을 자동 변경하지 않습니다."
        )
    if not str(result.get("python", "")).startswith("3.13."):
        raise LauncherError("팀 기준 Python 3.13 추론 환경을 선택해 주세요.")
    return result


V2_GPU_PROBE = GPU_PROBE.replace(
    "{engine_import}",
    "from transcription_pipeline.runtime import Settings\n"
    "s = Settings()\n"
    "assert s.pyannote_model.is_file() and s.whisper_model.is_dir()\n"
    "assert (s.whisper_model / 'model.safetensors').is_file()",
)


def probe_inference(profile: EngineConfig, *, cancelled=None) -> dict:
    environment = os.environ.copy()
    environment.pop("PYTHONPATH", None)
    environment.pop("PYTHONHOME", None)
    environment.update(profile.environment)
    environment.update(
        PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1"
    )
    engine_import = (
        "import transcription_pipeline.worker"
        if isinstance(profile, ResidentEngineConfig)
        else "import silero_vad"
    )
    script = (
        V2_GPU_PROBE
        if isinstance(profile, V2EngineConfig)
        else GPU_PROBE.replace("{engine_import}", engine_import)
    )
    try:
        raw = exchange(
            (profile.command[0], "-X", "utf8", "-c", script),
            cwd=profile.working_directory,
            environment=environment,
            body=b"",
            timeout=90,
            max_stdout=65536,
            cancelled=cancelled,
        )
        result = json.loads(raw)
        return validate_gpu_probe(result)
    except LauncherError:
        raise
    except Exception as exc:
        raise LauncherError(
            "GPU 추론 환경 확인에 실패했습니다. 지정한 Python의 torch·CUDA·Transformers·STT 의존성을 확인해 주세요. 모델은 다운로드하지 않았습니다."
        ) from exc


def validate_resident_paths(assets: Path, tools: Path) -> None:
    if not assets.is_absolute() or not tools.is_absolute():
        raise LauncherError("상주 엔진의 모델·FFmpeg 폴더는 절대 경로로 지정해 주세요.")
    if not (assets / "pyannote-segmentation-3.0/model.pt").is_file():
        raise LauncherError(
            "상주 엔진의 VAD 모델이 없습니다. speech2text-v2/setup.ps1을 확인해 주세요."
        )
    whisper = assets / "whisper-large-v3-turbo"
    validate_model_folder(whisper)
    if not all(
        (whisper / name).is_file()
        for name in ("model.safetensors", "generation_config.json", "tokenizer.json")
    ):
        raise LauncherError("Whisper large-v3-turbo에 필요한 모델·토크나이저 파일이 없습니다.")
    if not all((tools / name).is_file() for name in ("ffmpeg.exe", "ffprobe.exe")):
        raise LauncherError("상주 엔진의 FFmpeg 폴더에서 ffmpeg.exe와 ffprobe.exe가 필요합니다.")


def validate_profile(profile: EngineConfig) -> EngineConfig:
    if not Path(profile.command[0]).is_file() or not profile.working_directory.is_dir():
        raise ValueError("Engine Python/working directory missing")
    if isinstance(profile, ResidentEngineConfig):
        validate_resident_paths(
            Path(profile.environment.get("STTP_ASSET_ROOT", "")),
            Path(profile.environment.get("STTP_FFMPEG_DIR", "")),
        )
    elif isinstance(profile, V2EngineConfig):
        asset_root = Path(profile.environment.get("STTP_ASSET_ROOT", ""))
        if (
            not asset_root.is_absolute()
            or not (asset_root / "pyannote-segmentation-3.0/model.pt").is_file()
        ):
            raise ValueError("V2 VAD asset missing")
        validate_model_folder(asset_root / "whisper-large-v3-turbo")
    else:
        validate_model_folder(Path(profile.environment.get("CAPSTONE_STT_MODEL", "")))
    return profile


def load_profile(config: LauncherConfig) -> EngineConfig | None:
    if config.mode == "mock":
        return None
    try:
        if config.engine_profile is None:
            raise ValueError("No profile")
        profile = load_engine_config(config.engine_profile.read_bytes())
        if (config.mode == "resident") != isinstance(profile, ResidentEngineConfig):
            raise ValueError("Launcher and engine protocol differ")
        return validate_profile(profile)
    except (OSError, ValueError, KeyError) as exc:
        raise LauncherError(
            "로컬 실행체 설정을 확인하거나 setup.bat를 다시 실행해 주세요."
        ) from exc


def _path_input(value: str | None, label: str, default: Path | None, no_input: bool) -> Path:
    if value:
        return Path(os.path.expandvars(value.strip().strip('"'))).expanduser().resolve()
    if no_input:
        if default is None:
            raise LauncherError(f"{label} 경로를 지정해 주세요.")
        return default.resolve()
    answer = input(f"{label}" + (f" [{default}]" if default else "") + ": ").strip().strip('"')
    if not answer and default is not None:
        return default.resolve()
    if not answer:
        raise LauncherError(f"{label} 경로가 필요합니다.")
    return Path(os.path.expandvars(answer)).expanduser().resolve()


def _engine_code_revision(repo: Path, engine: Path) -> str:
    try:
        completed = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=5,
        )
        head = completed.stdout.strip().lower()
        if completed.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", head):
            return head
    except (OSError, subprocess.SubprocessError):
        pass
    digest = hashlib.sha1()
    package = engine / "transcription_pipeline"
    for path in sorted(package.rglob("*.py")):
        rel = path.relative_to(engine).as_posix()
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes().replace(b"\r\n", b"\n"))
        digest.update(b"\0")
    return digest.hexdigest()


def _engine_assets_revision(engine: Path) -> str:
    manifest = engine / "assets-manifest.json"
    if not manifest.is_file():
        raise LauncherError("speech2text-v2/assets-manifest.json 파일이 없습니다.")
    return hashlib.sha256(manifest.read_bytes()).hexdigest()


def _engine_package_version(engine: Path) -> str:
    pyproject = engine / "pyproject.toml"
    if pyproject.is_file():
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
            version = data.get("project", {}).get("version")
            if isinstance(version, str) and version.strip():
                return version.strip()
        except (OSError, ValueError):
            pass
    return "0.2.0rc2"


def _read_engine_runtime_defaults(engine: Path) -> dict[str, str]:
    cache = engine / ".cache/runtime-config.json"
    if not cache.is_file():
        return {}
    try:
        defaults = json.loads(cache.read_text(encoding="utf-8-sig"))
        if not isinstance(defaults, dict) or any(
            not isinstance(defaults.get(key, ""), str) for key in ("asset_root", "ffmpeg_dir")
        ):
            raise ValueError("Invalid engine settings")
        return defaults
    except (OSError, ValueError):
        return {}


def _v2_profile(
    root, saved, *, repo_root, inference_python, asset_root, ffmpeg_dir, no_input
) -> V2EngineConfig:
    repo = _path_input(
        repo_root,
        "speech2text-v2가 포함된 저장소 폴더",
        saved.working_directory.parent if saved else root.parent,
        no_input,
    )
    engine = repo / "speech2text-v2"
    if not (engine / "transcription_pipeline/worker.py").is_file():
        raise LauncherError("저장소에 speech2text-v2 실행 코드가 없습니다.")
    if saved and saved.working_directory != engine:
        saved = None
    defaults = _read_engine_runtime_defaults(engine)
    environment = saved.environment if saved else {}
    python = _path_input(
        inference_python,
        "speech2text-v2 추론 Python 실행 파일",
        Path(saved.command[0]) if saved else engine / ".venv/Scripts/python.exe",
        no_input,
    )
    if not python.is_file() or python.resolve() == Path(sys.executable).resolve():
        raise LauncherError("speech2text-v2/setup.ps1로 준비한 별도의 추론 Python을 지정해 주세요.")
    assets = _path_input(
        asset_root,
        "VAD와 Whisper 폴더를 포함한 모델 자산 루트",
        Path(environment.get("STTP_ASSET_ROOT") or defaults.get("asset_root") or engine / "models"),
        no_input,
    )
    tools = _path_input(
        ffmpeg_dir,
        "엔진 FFmpeg·ffprobe 실행 파일 폴더",
        Path(
            environment.get("STTP_FFMPEG_DIR") or defaults.get("ffmpeg_dir") or root / "var/tools"
        ),
        no_input,
    )
    validate_resident_paths(assets, tools)
    values = saved.model_dump() if saved else {"max_duration_ms": DEFAULT_MAX_DURATION_MS}
    values.update(
        provider="v2",
        command=(str(python), "-X", "utf8", "-m", "transcription_pipeline"),
        working_directory=engine,
        environment=environment | {"STTP_ASSET_ROOT": str(assets), "STTP_FFMPEG_DIR": str(tools)},
        language="ko",
        package_version=_engine_package_version(engine),
        model_version=values.get("model_version") or "whisper-large-v3-turbo",
        code_revision=_engine_code_revision(repo, engine),
        assets_revision=_engine_assets_revision(engine),
    )
    return V2EngineConfig.model_validate(values)


def _resident_profile(
    root, saved, *, repo_root, inference_python, asset_root, ffmpeg_dir, no_input
):
    repo = _path_input(
        repo_root,
        "speech2text-v2가 포함된 팀 저장소 폴더",
        saved.working_directory.parent if saved else root.parent,
        no_input,
    )
    engine = repo / "speech2text-v2"
    if not (engine / "transcription_pipeline/worker.py").is_file():
        raise LauncherError("팀 저장소에 speech2text-v2 실행 코드가 없습니다.")
    if saved and saved.working_directory != engine:
        saved = None
    defaults = _read_engine_runtime_defaults(engine)
    environment = saved.environment if saved else {}
    python = _path_input(
        inference_python,
        "상주 엔진 Python 실행 파일",
        Path(saved.command[0]) if saved else engine / ".venv/Scripts/python.exe",
        no_input,
    )
    if not python.is_file() or python.resolve() == Path(sys.executable).resolve():
        raise LauncherError("speech2text-v2/setup.ps1로 준비한 별도의 추론 Python을 지정해 주세요.")
    assets = _path_input(
        asset_root,
        "VAD와 Whisper 폴더를 포함한 모델 자산 루트",
        Path(environment.get("STTP_ASSET_ROOT") or defaults.get("asset_root") or engine / "models"),
        no_input,
    )
    tools = _path_input(
        ffmpeg_dir,
        "엔진 FFmpeg·ffprobe 실행 파일 폴더",
        Path(
            environment.get("STTP_FFMPEG_DIR") or defaults.get("ffmpeg_dir") or root / "var/tools"
        ),
        no_input,
    )
    validate_resident_paths(assets, tools)
    values = saved.model_dump() if saved else {"max_duration_ms": DEFAULT_MAX_DURATION_MS}
    values.update(
        command=(str(python), "-X", "utf8", "-m", "transcription_pipeline"),
        working_directory=engine,
        environment=environment | {"STTP_ASSET_ROOT": str(assets), "STTP_FFMPEG_DIR": str(tools)},
    )
    return ResidentEngineConfig.model_validate(values)


def guard_pending_jobs(root: Path, mode: str, profile) -> None:
    database = root / "var/service.sqlite3"
    if not database.is_file():
        return
    try:
        with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as connection:
            tables = {
                row[0]
                for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            if "jobs" not in tables:
                return
            rows = connection.execute(
                "SELECT settings_snapshot_json FROM jobs WHERE pipeline_mode='local' AND status='queued'"
            ).fetchall()
        if rows and (mode == "mock" or profile is None):
            raise LauncherError(
                "대기 중인 로컬 작업이 있습니다. 기존 로컬 설정으로 작업을 마친 뒤 Mock으로 변경해 주세요."
            )
        if any(
            json.loads(row[0]).get("local_engine_revision") != profile.fingerprint for row in rows
        ):
            raise LauncherError(
                "대기 작업의 실행체 설정이 다릅니다. 접수 당시 profile을 유지해 주세요."
            )
    except (sqlite3.Error, ValueError) as exc:
        raise LauncherError(
            "저장된 작업 상태를 확인할 수 없습니다. DB를 삭제하지 말고 설정을 확인해 주세요."
        ) from exc


def configure(
    root: Path,
    *,
    mode: str = "ask",
    port: int = 0,
    no_input: bool = False,
    inference_python: str | None = None,
    model_path: str | None = None,
    repo_root: str | None = None,
    asset_root: str | None = None,
    ffmpeg_dir: str | None = None,
    engine_profile: str | None = None,
    probe=probe_inference,
) -> LauncherConfig:
    root = service_root(root)
    try:
        with lock_file(root, "setup.lock"), lock_file(root, "launcher.lock"):
            previous = None
            try:
                previous = load_config(root)
            except LauncherError:
                pass
            if mode == "ask":
                default_mode = "mock"
                if previous:
                    if previous.mode == "local":
                        default_mode = "local"
                        if previous.engine_profile and previous.engine_profile.is_file():
                            try:
                                prev_profile = load_engine_config(
                                    previous.engine_profile.read_bytes()
                                )
                                if isinstance(prev_profile, V2EngineConfig):
                                    default_mode = "v2"
                            except (OSError, ValueError):
                                pass
                    else:
                        default_mode = previous.mode
                mode = default_mode
                if not no_input:
                    modes = {"1": "mock", "2": "v2", "3": "resident", "4": "local"}
                    default = next(number for number, value in modes.items() if value == mode)
                    answer = (
                        input(
                            f"실행 모드 (1 Mock / 2 v2 GPU [권장] / 3 이전 상주 GPU / 4 기존 v1) [{default}]: "
                        ).strip()
                        or default
                    )
                    if answer not in modes:
                        raise LauncherError("1, 2, 3, 4 중 하나를 선택해 주세요.")
                    mode = modes[answer]
            launcher_mode = "local" if mode == "v2" else mode
            profile = None
            gpu = None
            profile_path = root / "var/local-engine.json"
            if mode == "v2":
                if model_path:
                    raise LauncherError("v2 엔진 모델 위치는 -AssetRoot로 지정해 주세요.")
                if engine_profile:
                    source = Path(engine_profile).resolve()
                    if not source.is_file():
                        raise LauncherError("지정한 로컬 실행체 설정 파일이 없습니다.")
                    try:
                        candidate = load_engine_config(source.read_bytes())
                    except ValueError:
                        raise LauncherError(
                            "지정한 로컬 실행체 설정이 올바르지 않습니다."
                        ) from None
                    if not isinstance(candidate, V2EngineConfig):
                        raise LauncherError("v2 모드에는 provider='v2' 프로필을 지정해 주세요.")
                    profile = validate_profile(candidate)
                else:
                    saved = None
                    if profile_path.is_file():
                        try:
                            loaded = load_engine_config(profile_path.read_bytes())
                            if isinstance(loaded, V2EngineConfig):
                                saved = loaded
                        except (OSError, ValueError):
                            pass
                    profile = _v2_profile(
                        root,
                        saved,
                        repo_root=repo_root,
                        inference_python=inference_python,
                        asset_root=asset_root,
                        ffmpeg_dir=ffmpeg_dir,
                        no_input=no_input,
                    )
            elif mode == "local":
                source = Path(engine_profile).resolve() if engine_profile else profile_path
                if source.is_file():
                    try:
                        candidate = load_engine_config(source.read_bytes())
                    except ValueError:
                        if engine_profile:
                            raise LauncherError(
                                "지정한 로컬 실행체 설정이 올바르지 않습니다."
                            ) from None
                        candidate = None
                    if engine_profile or isinstance(candidate, V2EngineConfig):
                        if isinstance(candidate, ResidentEngineConfig):
                            raise LauncherError(
                                "이전 상주 프로필은 -Mode resident로 실행해 주세요."
                            )
                        profile = validate_profile(candidate)
                elif engine_profile:
                    raise LauncherError("지정한 로컬 실행체 설정 파일이 없습니다.")
            if mode == "local" and profile is None:
                old_profile = None
                if profile_path.is_file():
                    try:
                        old_profile = V1EngineConfig.model_validate_json(profile_path.read_bytes())
                    except ValueError:
                        pass
                repo_default = (
                    root.parent
                    if (root.parent / "midterm_eval/adapters/b_worker.py").is_file()
                    else old_profile.working_directory.parent
                    if old_profile
                    else None
                )
                repo = _path_input(repo_root, "팀 저장소 폴더", repo_default, no_input)
                bridge = repo / "midterm_eval/adapters/b_worker.py"
                if not all(
                    (repo / name).is_file()
                    for name in (
                        "midterm_eval/adapters/b_worker.py",
                        "midterm_eval/adapters/stt_runner.py",
                        "midterm_eval/adapters/contract.py",
                        "speech2text/main.py",
                    )
                ):
                    raise LauncherError("팀 STT bridge가 포함된 저장소 폴더를 선택해 주세요.")
                python = _path_input(
                    inference_python,
                    "기존 GPU 추론 Python 실행 파일",
                    Path(old_profile.command[0]) if old_profile else None,
                    no_input,
                )
                model = _path_input(
                    model_path,
                    "로컬 Whisper 모델 폴더",
                    Path(old_profile.environment["CAPSTONE_STT_MODEL"])
                    if old_profile and "CAPSTONE_STT_MODEL" in old_profile.environment
                    else None,
                    no_input,
                )
                if not python.is_file():
                    raise LauncherError("추론 Python 실행 파일이 없습니다.")
                validate_model_folder(model)
                values = (
                    old_profile.model_dump()
                    if old_profile
                    else json.loads(
                        (root / "local-engine.example.json").read_text(encoding="utf-8")
                    )
                )
                # Replace the former 30-minute example default when setup is rerun.
                # Pending jobs are checked before the changed profile is written.
                if values.get("max_duration_ms") == 1_800_000:
                    values["max_duration_ms"] = DEFAULT_MAX_DURATION_MS
                values.update(
                    command=(str(python), "-X", "utf8", str(bridge)),
                    working_directory=repo / "speech2text",
                )
                values["environment"] = values.get("environment", {}) | {
                    "CAPSTONE_STT_MODEL": str(model)
                }
                values["environment"].pop("CONDA_PREFIX", None)
                values["environment"].pop("PATH", None)
                if (python.parent / "conda-meta").is_dir():
                    prefix = python.parent
                    dll_paths = [prefix, prefix / "Library/bin", prefix / "Scripts"]
                    values["environment"]["CONDA_PREFIX"] = str(prefix)
                    values["environment"]["PATH"] = (
                        os.pathsep.join(str(path) for path in dll_paths if path.is_dir())
                        + os.pathsep
                        + os.environ.get("PATH", "")
                    )
                profile = V1EngineConfig.model_validate(values)
            elif mode == "resident":
                if model_path:
                    raise LauncherError("상주 엔진 모델 위치는 -AssetRoot로 지정해 주세요.")
                profile_path = root / "var/resident-engine.json"
                saved = None
                if profile_path.is_file():
                    try:
                        saved = load_engine_config(profile_path.read_bytes())
                    except ValueError:
                        pass
                profile = _resident_profile(
                    root,
                    saved if isinstance(saved, ResidentEngineConfig) else None,
                    repo_root=repo_root,
                    inference_python=inference_python,
                    asset_root=asset_root,
                    ffmpeg_dir=ffmpeg_dir,
                    no_input=no_input,
                )
            if profile:
                print("GPU 환경·패키지 확인 중… 모델 가중치는 로드하지 않습니다.", flush=True)
                gpu = validate_gpu_probe(probe(profile))
            config = LauncherConfig(
                mode=launcher_mode,
                port=port or (previous.port if previous else 8000),
                web_python=Path(sys.executable).resolve(),
                lock_sha256=dependency_hash(root),
                ffprobe=root / "var/tools/ffprobe.exe",
                ffmpeg=root / "var/tools/ffmpeg.exe",
                engine_profile=profile_path if profile else None,
                configured_at=datetime.now(timezone.utc).isoformat(),
            )
            check_runtime(root, config)
            guard_pending_jobs(root, launcher_mode, profile)
            if profile:
                atomic_json(profile_path, profile.model_dump(mode="json"))
            atomic_json(root / "var/launcher.json", config.model_dump(mode="json"))
            atomic_json(
                root / "var/setup-result.json",
                {
                    "mode": launcher_mode,
                    "provider": profile.provider if profile else "mock",
                    "web_python": sys.version.split()[0],
                    "sqlite": sqlite3.sqlite_version,
                    "gpu_probe": gpu,
                    "actual_model_inference": False,
                },
            )
            label = "LOCAL (V2)" if isinstance(profile, V2EngineConfig) else launcher_mode.upper()
            print(f"설정 완료: {label} / http://127.0.0.1:{config.port}", flush=True)
            return config
    except (portalocker.exceptions.LockException, PermissionError) as exc:
        raise LauncherError(
            "설정 또는 앱이 실행 중입니다. stop.bat로 종료한 뒤 다시 설정해 주세요."
        ) from exc
