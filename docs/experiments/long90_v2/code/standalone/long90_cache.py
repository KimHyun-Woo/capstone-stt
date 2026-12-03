"""Local content fingerprints and same-volume atomic cache publication."""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import time
from uuid import uuid4


def file_stamp(path: Path) -> tuple[int, ...]:
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def file_digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def fingerprint(value) -> str:
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


@contextmanager
def staged_path(path: Path):
    """Yield an unused path (required by the Whisper CLI) on the destination volume."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{uuid4().hex}{path.suffix}")
    try:
        yield temp
    finally:
        temp.unlink(missing_ok=True)


def atomic_replace(temp: Path, path: Path) -> None:
    """Atomically replace destination with retry for transient Windows file locks."""
    for retry in range(5):
        try:
            temp.replace(path)
            break
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32) or retry == 4:
                raise
            time.sleep(0.01 * 2**retry)


def write_text_atomic(path: Path, text: str) -> None:
    with staged_path(path) as temp:
        with temp.open("x", encoding="utf-8") as stream:
            stream.write(text)
        atomic_replace(temp, path)


def write_json(path: Path, value, *, indent: int | None = None) -> None:
    with staged_path(path) as temp:
        with temp.open("x", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=indent)
        atomic_replace(temp, path)


def read_entry(path: Path) -> dict | None:
    try:
        entry = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None
    if not isinstance(entry, dict) or entry.get("request") != path.stem:
        return None
    result = entry.get("result")
    if isinstance(result, dict) and entry.get("checksum") == fingerprint(result):
        return result
    return None


def write_entry(path: Path, result: dict) -> None:
    write_json(path, {"request": path.stem, "checksum": fingerprint(result), "result": result})
