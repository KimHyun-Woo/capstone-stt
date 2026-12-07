"""Model-free worker fixture, used only by subprocess protocol tests."""

import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from transcription_pipeline.errors import FatalWorkerError, PipelineError
from transcription_pipeline.storage import Workspace, preflight
from transcription_pipeline.worker import main


class StubSession:
    def __init__(self, *, cancellation, log):
        self.cancellation, self.log = cancellation, log
        self.poisoned = False
        print("PYTHON_LOG: 워커 시작", flush=True)
        os.write(1, b"NATIVE_LOG: startup\n")
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.GetStdHandle.argtypes = [wintypes.DWORD]
            kernel.GetStdHandle.restype = wintypes.HANDLE
            kernel.WriteFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                                         ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
            handle = kernel.GetStdHandle(wintypes.DWORD(-11).value)
            data = ctypes.create_string_buffer(b"WIN32_LOG: startup\n")
            count = wintypes.DWORD()
            assert kernel.WriteFile(handle, data, len(data.value), ctypes.byref(count), None)

    def run(self, audio_path, output_path):
        source, output = preflight(audio_path, output_path)
        if source.stem == "extension":
            import numpy as np
            assert np.zeros(1).shape == (1,)
        if source.stem == "noisy":
            for _ in range(64):
                os.write(1, b"NATIVE_NOISY " + b"x" * 4096 + b"\n")
        if source.stem == "fatal":
            self.poisoned = True
            raise FatalWorkerError("Injected unsafe model error")
        if source.stem == "broken":
            raise PipelineError("INVALID_AUDIO", "Injected file failure")
        if source.stem == "slow":
            time.sleep(2)
        print("PYTHON_LOG: processing", flush=True)
        os.write(1, b"NATIVE_LOG: processing\n")
        with Workspace(output, self.log) as workspace:
            workspace.publish({"vad_regions": [], "segments": []}, 1, self.cancellation)
        if source.stem == "lost_ack":
            os._exit(17)  # Test the real commit/acknowledgement gap.

    def finish_job(self):
        pass

    def close(self):
        print("PYTHON_LOG: closed", flush=True)


if __name__ == "__main__":
    raise SystemExit(main(session_factory=StubSession))
