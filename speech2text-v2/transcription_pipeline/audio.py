"""FFprobe/FFmpeg conversion and bounded-memory standard WAV access."""

import json
import os
from pathlib import Path
import shutil
import subprocess

from .errors import PipelineError
from .runtime import Cancellation, RATE


def run_process(arguments, cancellation=None):
    cancellation = cancellation or Cancellation()
    cancellation.check()
    flags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
    try:
        process = subprocess.Popen(arguments, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, creationflags=flags)
    except OSError as error:
        raise PipelineError("TOOL_FAILED", f"Cannot start {arguments[0]}: {error}") from error
    try:
        while True:
            cancellation.check()
            try:
                stdout, stderr = process.communicate(timeout=0.25)
                break
            except subprocess.TimeoutExpired:
                continue
    except BaseException:
        if process.poll() is None:
            process.kill()
        process.communicate()
        raise
    cancellation.check()
    if process.returncode != 0:
        detail = stderr.decode("utf-8", errors="replace").strip()[-4000:]
        raise PipelineError("AUDIO_DECODE_FAILED", f"{Path(arguments[0]).name} exited {process.returncode}: {detail}")
    return stdout


def standard_sample_count(wav_path, *, check_samples=False):
    import numpy as np
    import soundfile as sf

    try:
        with sf.SoundFile(wav_path) as stream:
            if stream.format not in ("WAV", "WAVEX", "RF64") or stream.subtype != "FLOAT" or stream.channels != 1 or stream.samplerate != RATE:
                raise PipelineError("INVALID_STANDARD_AUDIO", "Expected mono 16 kHz float32 PCM WAV.")
            count = stream.frames
            if count <= 0:
                raise PipelineError("EMPTY_AUDIO", "Audio contains no decodable samples.")
            if check_samples:
                read_count = 0
                for block in stream.blocks(blocksize=RATE * 60, dtype="float32", always_2d=False):
                    if not np.isfinite(block).all():
                        raise PipelineError("INVALID_AUDIO_SAMPLES", "Audio contains nonfinite samples.")
                    read_count += len(block)
                if read_count != count:
                    raise PipelineError("AUDIO_READ_FAILED", "Decoded WAV frame count does not match its header.")
            return count
    except (OSError, sf.LibsndfileError) as error:
        raise PipelineError("AUDIO_READ_FAILED", str(error)) from error


def convert_audio(audio_path, workdir, cancellation=None):
    cancellation = cancellation or Cancellation()
    tool_path = os.environ.get("STTP_FFMPEG_DIR")
    ffprobe, ffmpeg = shutil.which("ffprobe", path=tool_path), shutil.which("ffmpeg", path=tool_path)
    if not ffprobe or not ffmpeg:
        raise PipelineError("TOOL_MISSING", "ffprobe and ffmpeg must be available on PATH.")
    source, destination = Path(audio_path), Path(workdir) / "standard.wav"
    raw = run_process([ffprobe, "-v", "error", "-select_streams", "a:0", "-show_entries",
                       "stream=index,codec_name,sample_rate,channels:format=format_name", "-of", "json", str(source)], cancellation)
    try:
        probe = json.loads(raw)
        streams = probe["streams"]
        container = probe["format"]["format_name"]
        if not streams or container not in ("mp3", "flac", "wav"):
            raise ValueError("Expected an MP3, FLAC, or WAV container with an audio stream.")
        if int(streams[0]["sample_rate"]) <= 0 or int(streams[0]["channels"]) <= 0:
            raise ValueError("Invalid source sample rate or channel count.")
    except (KeyError, ValueError, TypeError) as error:
        raise PipelineError("INVALID_AUDIO", f"FFprobe validation failed: {error}") from error
    try:
        run_process([ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-xerror", "-err_detect", "explode",
                     "-i", str(source), "-map", "0:a:0", "-vn", "-sn", "-dn", "-ar", str(RATE), "-ac", "1",
                     "-c:a", "pcm_f32le", "-rf64", "auto", "-n", str(destination)], cancellation)
        standard_sample_count(destination, check_samples=True)
        cancellation.check()
    except BaseException:
        # This exact path is owned by the caller's fresh work directory.
        try:
            destination.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return destination


def read_chunk(stream, chunk):
    import numpy as np

    pieces = []
    for span in chunk.spans:
        stream.seek(span.start_sample)
        audio = stream.read(span.length, dtype="float32", always_2d=False)
        if len(audio) != span.length or not np.isfinite(audio).all():
            raise PipelineError("AUDIO_READ_FAILED", "A source span could not be read completely.")
        pieces.append(audio)
    return np.ascontiguousarray(np.concatenate(pieces))
