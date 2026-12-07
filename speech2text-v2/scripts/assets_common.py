"""Shared, standard-library-only asset verification and atomic publication."""
import hashlib
import os
from pathlib import Path, PurePosixPath


def asset_path(root, name):
    root = Path(root).resolve()
    relative = PurePosixPath(name)
    if relative.is_absolute() or ".." in relative.parts or "\\" in name or ":" in name:
        raise ValueError(f"Invalid asset path: {name}")
    path = (root / Path(*relative.parts)).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f"Asset path escapes root: {name}")
    return path


def sha256(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify_file(path, expected):
    if expected.get("text_newlines") == "lf":
        if Path(path).stat().st_size > expected["bytes"] * 2:
            raise ValueError(f"Wrong asset size: {Path(path).name}")
        data = Path(path).read_bytes().replace(b"\r\n", b"\n")
        if len(data) != expected["bytes"] or hashlib.sha256(data).hexdigest() != expected["sha256"]:
            raise ValueError(f"Wrong asset checksum: {Path(path).name}")
        return
    if Path(path).stat().st_size != expected["bytes"]:
        raise ValueError(f"Wrong asset size: {Path(path).name}")
    if sha256(path) != expected["sha256"]:
        raise ValueError(f"Wrong asset checksum: {Path(path).name}")


def publish(source, destination, expected):
    """Verify before publishing, and preserve an existing destination."""
    verify_file(source, expected)
    try:
        if os.name == "nt":
            os.rename(source, destination)
        else:
            os.link(source, destination)
    except FileExistsError:
        verify_file(destination, expected)
    # The caller owns its temporary source and removes its temporary directory.
