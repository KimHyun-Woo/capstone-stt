import argparse
from contextlib import redirect_stdout
import signal
import sys

from .errors import PipelineError
from .runner import run
from .runtime import Cancellation


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise PipelineError("INVALID_ARGUMENTS", message)


def main(argv=None):
    parser = Parser(description="Transcribe one local audio file into timestamped Korean JSON.", allow_abbrev=False)
    parser.add_argument("--audio-path", required=True)
    parser.add_argument("--output-path", required=True)
    cancellation, handlers = Cancellation(), {}
    try:
        args = parser.parse_args(argv)
        for signum in (signal.SIGINT, signal.SIGTERM):
            handlers[signum] = signal.signal(signum, lambda *_: cancellation.request())
        # Some third-party model loaders print progress to stdout.
        with redirect_stdout(sys.stderr):
            run(args.audio_path, args.output_path, cancellation=cancellation)
        return 0
    except PipelineError as error:
        print(f"{error.code}: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("CANCELLED: Transcription was interrupted.", file=sys.stderr)
        return 1
    except Exception as error:
        print(f"UNEXPECTED_ERROR: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    finally:
        for signum, previous in handlers.items():
            signal.signal(signum, previous)


if __name__ == "__main__":
    raise SystemExit(main())
