"""Windows setup/run/stop entry point used by the batch files in web-service/."""

import argparse
import json
import os
import socket
import subprocess
import sys
import time
import uuid
import webbrowser
from contextlib import ExitStack
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

import portalocker

from stt_service.adapters.engines.process import ProcessGroup
from stt_service.adapters.worker_lock import WorkerAlreadyRunning, WorkerLock
from stt_service.domain.local_engine import engine_provider
from stt_service.windows_config import (
    LauncherConfig,
    LauncherError,
    atomic_json,
    check_runtime,
    configure,
    guard_pending_jobs,
    load_config,
    load_profile,
    lock_file,
    probe_inference,
    service_root,
)


def _state(root: Path) -> dict | None:
    try:
        value = json.loads((root / "var/runtime/launcher-state.json").read_text(encoding="utf-8"))
        uuid.UUID(value["run_id"])
        if (
            value["root"] != str(root)
            or not isinstance(value["port"], int)
            or not 1024 <= value["port"] <= 65535
        ):
            return None
        return value
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _url(state: dict) -> str:
    return f"http://127.0.0.1:{state['port']}"


def _busy(root: Path) -> bool:
    lock = lock_file(root, "launcher.lock")
    try:
        lock.acquire()
    except (portalocker.exceptions.LockException, PermissionError):
        return True
    else:
        lock.release()
        return False


def _environment(root: Path, config: LauncherConfig) -> dict[str, str]:
    environment = os.environ.copy()
    environment.pop("PYTHONHOME", None)
    environment.pop("PYTHONPATH", None)
    environment.pop("STT_LOCAL_ENGINE_CONFIG", None)
    if (root / "src/stt_service").is_dir():
        environment["PYTHONPATH"] = str(root / "src")
    environment.update(
        PYTHONUTF8="1",
        PYTHONDONTWRITEBYTECODE="1",
        STT_DATA_DIR=str(root / "var"),
        STT_FFPROBE=str(config.ffprobe),
        STT_FFMPEG=str(config.ffmpeg),
    )
    if config.engine_profile is not None and config.mode != "mock":
        environment["STT_LOCAL_ENGINE_CONFIG"] = str(config.engine_profile)
    return environment


def _request(opener, url: str, path: str, patch: dict | None = None) -> dict:
    request = Request(
        url + path,
        data=json.dumps(patch).encode() if patch is not None else None,
        method="PATCH" if patch is not None else "GET",
        headers={"Content-Type": "application/json"} if patch is not None else {},
    )
    with opener.open(request, timeout=1) as response:
        return json.loads(response.read(1024 * 1024))


def run(
    root: Path, *, no_browser: bool = False, startup_timeout: float = 30, probe=probe_inference
) -> int:
    root = service_root(root)
    config = load_config(root)
    check_runtime(root, config)
    setup_guard = lock_file(root, "setup.lock")
    manager_lock = lock_file(root, "launcher.lock")
    try:
        setup_guard.acquire()
    except (portalocker.exceptions.LockException, PermissionError) as exc:
        raise LauncherError("setup.bat가 실행 중입니다. 설정이 끝난 뒤 실행해 주세요.") from exc
    try:
        manager_lock.acquire()
    except (portalocker.exceptions.LockException, PermissionError):
        setup_guard.release()
        existing = _state(root)
        if existing is None:
            raise LauncherError("이미 실행 또는 설정 중입니다. 기존 실행 창을 확인해 주세요.")
        print(f"이미 실행 중입니다: {_url(existing)}", flush=True)
        if not no_browser and existing.get("phase") == "running":
            _open_browser(_url(existing))
        return 0
    setup_guard.release()
    state = {
        "root": str(root),
        "run_id": str(uuid.uuid4()),
        "manager_pid": os.getpid(),
        "port": config.port,
        "mode": config.mode,
        "phase": "starting",
    }
    state_path = root / "var/runtime/launcher-state.json"
    marker = root / f"var/runtime/launcher-stop-{state['run_id']}"
    groups = []
    children = []
    try:
        atomic_json(state_path, state)
        profile = load_profile(config)
        guard_pending_jobs(root, config.mode, profile)
        if profile is not None:
            print("GPU 추론 환경 확인 중…", flush=True)
            try:
                probe(profile, cancelled=marker.is_file)
            except Exception:
                if marker.is_file():
                    raise InterruptedError("Stop requested")
                raise
        with socket.socket() as port_check:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                port_check.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            try:
                port_check.bind(("127.0.0.1", config.port))
            except OSError as exc:
                raise LauncherError(
                    f"포트 {config.port}가 사용 중입니다. 기존 서버를 종료하거나 setup.bat -Port 번호로 변경해 주세요."
                ) from exc
        # A manually started worker must not be adopted or stopped by this launcher.
        worker_lock = WorkerLock(root / "var")
        try:
            worker_lock.acquire()
        except WorkerAlreadyRunning as exc:
            raise LauncherError(
                "별도로 실행한 워커가 있습니다. 해당 워커를 종료한 뒤 실행해 주세요."
            ) from exc
        else:
            worker_lock.release()
        atomic_json(state_path, state)
        environment = _environment(root, config)
        logs = root / "var/logs"
        logs.mkdir(parents=True, exist_ok=True)
        opener = build_opener(ProxyHandler({}))
        url = _url(state)

        def stopped():
            return marker.is_file()

        def ready(api, *, worker=None):
            deadline = time.monotonic() + startup_timeout
            while time.monotonic() < deadline:
                if stopped():
                    raise InterruptedError("Stop requested")
                if api.poll() is not None or worker is not None and worker.poll() is not None:
                    raise LauncherError(
                        "API 또는 워커가 종료됐습니다. var/logs의 로그를 확인해 주세요."
                    )
                try:
                    health = _request(opener, url, "/healthz")
                    if health.get("service") == "ok" and (
                        worker is None or health.get("worker_available") is True
                    ):
                        return
                except (URLError, TimeoutError, ValueError):
                    pass
                time.sleep(0.1)
            raise LauncherError("서버 시작 시간을 초과했습니다. var/logs의 로그를 확인해 주세요.")

        with ExitStack() as stack:

            def start(module, name, *arguments):
                log = stack.enter_context((logs / f"{name}.log").open("ab"))
                process = subprocess.Popen(
                    [str(config.web_python), "-X", "utf8", "-m", module, *arguments],
                    cwd=root,
                    env=environment,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=log,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                    start_new_session=os.name != "nt",
                )
                children.append(process)
                groups.append(ProcessGroup(process))
                state[f"{name}_pid"] = process.pid
                atomic_json(state_path, state)
                return process

            api = start("stt_service.main", "api", "--port", str(config.port))
            ready(api)
            settings = _request(opener, url, "/v1/admin/settings")
            provider = engine_provider(profile) or "mock"
            if settings["local_stt_provider"] != provider:
                _request(
                    opener,
                    url,
                    "/v1/admin/settings",
                    {"expected_revision": settings["revision"], "local_stt_provider": provider},
                )
            worker = start("stt_service.worker", "worker")
            ready(api, worker=worker)
            state["phase"] = "running"
            atomic_json(state_path, state)
            print(
                f"실행 중: {url} / {config.mode.upper()}\n종료: stop.bat 또는 이 창에서 Ctrl+C. 브라우저를 닫아도 서버는 계속 실행됩니다.",
                flush=True,
            )
            if not no_browser:
                _open_browser(url)
            while not stopped():
                if api.poll() is not None or worker.poll() is not None:
                    raise LauncherError(
                        "API 또는 워커가 중단됐습니다. var/logs의 로그를 확인해 주세요."
                    )
                time.sleep(0.2)
    except (KeyboardInterrupt, InterruptedError):
        pass
    finally:
        # No PID from disk is killed; these are only processes created by this run.
        try:
            for group in reversed(groups):
                group.close()
            for process in children:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=10)
        finally:
            current = _state(root)
            if current and current.get("run_id") == state["run_id"]:
                state_path.unlink(missing_ok=True)
            marker.unlink(missing_ok=True)
            manager_lock.release()
    print(
        "API·워커를 종료했습니다. 처리 중이던 작업은 다음 실행 시 중단 상태로 기록됩니다.",
        flush=True,
    )
    return 0


def _open_browser(url):
    try:
        if not webbrowser.open(url):
            print(f"브라우저에서 직접 열어 주세요: {url}", flush=True)
    except Exception:
        print(f"브라우저에서 직접 열어 주세요: {url}", flush=True)


def stop(root: Path, *, timeout: float = 30) -> int:
    root = service_root(root)
    if not _busy(root):
        print("이 실행 도구로 실행 중인 앱이 없습니다.", flush=True)
        return 0
    state = _state(root)
    if state is None:
        raise LauncherError("실행 상태를 확인할 수 없습니다. 실행 창에서 Ctrl+C로 종료해 주세요.")
    marker = root / f"var/runtime/launcher-stop-{state['run_id']}"
    marker.write_text(state["run_id"], encoding="ascii")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _busy(root):
            print("종료했습니다. 저장된 결과와 대기 작업은 유지됩니다.", flush=True)
            return 0
        time.sleep(0.1)
    raise LauncherError(
        "종료 확인 시간이 지났습니다. 실행 창을 확인해 주세요. 다른 프로그램은 종료하지 않았습니다."
    )


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(description="Windows Capstone STT setup / run / stop")
    parser.add_argument("--root", required=True, type=Path)
    sub = parser.add_subparsers(dest="command", required=True)
    setup = sub.add_parser("setup")
    setup.add_argument(
        "--mode", choices=("ask", "mock", "v2", "local", "resident"), default="ask"
    )
    setup.add_argument("--port", type=int, default=0)
    setup.add_argument("--no-input", action="store_true")
    setup.add_argument("--inference-python")
    setup.add_argument("--model-path")
    setup.add_argument("--repo-root")
    setup.add_argument("--asset-root")
    setup.add_argument("--ffmpeg-dir")
    setup.add_argument("--engine-profile", help="준비한 v1/v2 로컬 실행체 JSON")
    run_parser = sub.add_parser("run")
    run_parser.add_argument("--no-browser", action="store_true")
    sub.add_parser("stop")
    args = parser.parse_args()
    try:
        if os.name != "nt":
            raise LauncherError("이 실행 도구는 Windows x64용입니다.")
        if args.command == "setup":
            configure(
                args.root,
                mode=args.mode,
                port=args.port,
                no_input=args.no_input,
                inference_python=args.inference_python,
                model_path=args.model_path,
                repo_root=args.repo_root,
                asset_root=args.asset_root,
                ffmpeg_dir=args.ffmpeg_dir,
                engine_profile=args.engine_profile,
            )
            return 0
        if args.command == "run":
            return run(args.root, no_browser=args.no_browser)
        return stop(args.root)
    except (LauncherError, OSError, ValueError) as exc:
        print(f"실행 도구 오류: {exc}", file=sys.stderr, flush=True)
        return 1
    except KeyboardInterrupt:
        print("설정을 취소했습니다.", file=sys.stderr, flush=True)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
