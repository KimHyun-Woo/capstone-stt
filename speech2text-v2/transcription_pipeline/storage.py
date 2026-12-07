"""Owned temporary resources and no-overwrite publication on the output volume."""

import json
import os
from pathlib import Path
import shutil
import tempfile

from .contracts import validate_document
from .errors import PipelineError
from .runtime import Cancellation


def preflight(audio_path, output_path):
    # Resolve the parent, not the final component: an existing/dangling output
    # symlink is a collision too and must never be followed or replaced.
    try:
        source = Path(audio_path).resolve(strict=True)
        if not source.is_file():
            raise PipelineError("INVALID_INPUT", "audio_path must name a regular audio file.")
        if source.suffix.lower() not in (".mp3", ".flac", ".wav"):
            raise PipelineError("UNSUPPORTED_FORMAT", "Supported extensions are .mp3, .flac, and .wav.")
        output = Path(os.path.abspath(output_path))
        if os.path.lexists(output):
            raise PipelineError("OUTPUT_EXISTS", f"Output path already exists: {output}")
        parent = output.parent.resolve(strict=True)
        if not parent.is_dir():
            raise PipelineError("OUTPUT_PARENT_MISSING", "Output parent must be an existing directory.")
        output = parent / output.name
        if os.path.lexists(output):
            raise PipelineError("OUTPUT_EXISTS", f"Output path already exists: {output}")
        return source, output
    except PipelineError:
        raise
    except (OSError, ValueError) as error:
        raise PipelineError("INVALID_PATH", str(error)) from error


def publish_no_replace(staging: Path, output: Path):
    """Windows rename refuses replacement; POSIX uses atomic hard-link creation.

    Never fall back to copying into the final path or an overwriting rename.
    Both names are on the same volume because staging is under output.parent.
    """
    try:
        if os.name == "nt":
            os.rename(staging, output)
        else:
            os.link(staging, output)
    except OSError as error:
        if isinstance(error, FileExistsError) or os.path.lexists(output):
            raise PipelineError("OUTPUT_EXISTS", f"Output path already exists: {output}") from error
        raise PipelineError("OUTPUT_SAVE_FAILED", str(error)) from error


class Workspace:
    def __init__(self, output_path, warning):
        self.output = Path(output_path)
        self.warning = warning
        self.path = None
        self.committed = False

    def __enter__(self):
        try:
            self.path = Path(tempfile.mkdtemp(prefix=".stt-work-", dir=self.output.parent)).resolve()
        except OSError as error:
            raise PipelineError("WORKSPACE_FAILED", str(error)) from error
        return self

    def publish(self, document, sample_count, cancellation=None):
        cancellation = cancellation or Cancellation()
        validate_document(document, sample_count)
        staging = self.path / "result.json"
        try:
            with staging.open("x", encoding="utf-8", newline="\n") as stream:
                json.dump(document, stream, ensure_ascii=False, allow_nan=False, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            # Check the complete bytes after close; publication happens last.
            stored = json.loads(staging.read_text(encoding="utf-8"))
            validate_document(stored, sample_count)
            if stored != document:
                raise PipelineError("OUTPUT_SAVE_FAILED", "Staged result differs from the validated result.")
            cancellation.check()
            publish_no_replace(staging, self.output)
            # Cancellation is cooperative, so SIGINT cannot raise between the
            # publication operation and this assignment.
            self.committed = True
        except (OSError, ValueError) as error:
            raise PipelineError("OUTPUT_SAVE_FAILED", str(error)) from error

    def cleanup(self):
        path = self.path
        if path is None or not os.path.lexists(path):
            return
        if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
            raise PipelineError("CLEANUP_REFUSED", "Owned workspace was replaced by a link.")
        if path.resolve() != path or path.parent != self.output.parent or not path.name.startswith(".stt-work-"):
            raise PipelineError("CLEANUP_REFUSED", "Workspace is outside its recorded ownership boundary.")
        # Python's rmtree does not traverse Windows directory junctions.
        shutil.rmtree(path)

    def __exit__(self, exc_type, exc, traceback):
        try:
            self.cleanup()
        except Exception as error:
            # Cleanup never masks the primary error and cannot retract a commit.
            self.warning(f"CLEANUP_WARNING: {error}")
        return False
