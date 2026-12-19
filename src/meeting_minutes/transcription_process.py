"""Run transcription and diarization in a separate process.

Whisper and pyannote run native code that cannot be interrupted from Python.
In a child process a hang can be ended by killing it, a crash doesn't take the
server down, and the model memory is returned when the meeting is done.

Protocol: the parent writes one JSON request line to stdin and keeps the pipe
open, so the child notices when the parent dies. The child answers with JSON
lines: ``progress`` messages, then one ``result`` or ``error``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Callable

from meeting_minutes.config import AppConfig

logger = logging.getLogger("meeting_minutes.pipeline")

# Starting Python and importing the ML libraries, before the first report.
STARTUP_LIMIT_SECONDS = 600

_EXCEPTIONS: dict[str, type[Exception]] = {
    "FileNotFoundError": FileNotFoundError,
    "PermissionError": PermissionError,
    "ImportError": ImportError,
    "ModuleNotFoundError": ImportError,
}


class TranscriptionStalledError(RuntimeError):
    """The child made no progress in time and was stopped."""

    def __init__(self, note: str, seconds: float) -> None:
        super().__init__(
            f"Transcription stopped after {seconds / 60:.0f} min without progress ({note})"
        )
        self.note = note


def _command() -> list[str]:
    return [sys.executable, "-m", "meeting_minutes.transcription_process"]


def _child_env() -> dict[str, str]:
    """Make sure the child imports this same copy of the package."""
    source = str(Path(__file__).resolve().parent.parent)
    inherited = os.environ.get("PYTHONPATH")
    return {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(filter(None, [source, inherited])),
    }


def _kill(proc: asyncio.subprocess.Process) -> None:
    try:
        if sys.platform == "win32":
            proc.kill()
        else:
            # The child leads its own group, so helpers like ffmpeg go too.
            os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


async def run(
    config: AppConfig,
    meeting_id: str,
    language: str | None,
    model: str | None,
    on_progress: Callable[[str, float], None],
) -> Path:
    """Transcribe in a child process; raises what went wrong there."""
    proc = await asyncio.create_subprocess_exec(
        *_command(),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        env=_child_env(),
        start_new_session=True,
    )
    note, limit = "starting", float(STARTUP_LIMIT_SECONDS)
    try:
        request = {
            # Via stdin, not arguments: the config can hold an encryption key.
            "config": config.model_dump(mode="json"),
            "meeting_id": meeting_id,
            "language": language,
            "model": model,
        }
        try:
            proc.stdin.write(json.dumps(request).encode() + b"\n")
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass  # It died already; the exit code below says how.

        while True:
            try:
                # The loop's clock stands still during sleep, so a closed
                # laptop doesn't count as a lack of progress.
                line = await asyncio.wait_for(proc.stdout.readline(), timeout=limit)
            except asyncio.TimeoutError:
                raise TranscriptionStalledError(note, limit) from None
            if not line:
                code = await proc.wait()
                raise RuntimeError(f"Transcription process ended unexpectedly (exit code {code})")
            message = json.loads(line)
            if "progress" in message:
                note, limit = message["progress"], float(message["limit"])
                on_progress(note, limit)
            elif "error" in message:
                raise _EXCEPTIONS.get(message["type"], RuntimeError)(message["error"])
            else:
                return Path(message["result"])
    finally:
        _kill(proc)
        await proc.wait()


# ---------------------------------------------------------------------------
# Child side
# ---------------------------------------------------------------------------


def _exit_with_parent() -> None:
    sys.stdin.buffer.read()  # returns only when the parent closes the pipe
    os._exit(1)


def _main() -> None:
    # Keep the real stdout for the protocol; anything libraries print goes to
    # stderr, where it ends up in the server log.
    channel = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    lock = threading.Lock()

    def send(message: dict) -> None:
        with lock:
            channel.write(json.dumps(message) + "\n")
            channel.flush()

    request = json.loads(sys.stdin.buffer.readline())
    threading.Thread(target=_exit_with_parent, daemon=True).start()

    last_sent = 0.0
    last_kind = ""

    def progress(note: str, limit: float) -> None:
        nonlocal last_sent, last_kind
        kind = note.split(" ", 1)[0]
        if kind == last_kind and time.monotonic() - last_sent < 1:
            return
        last_sent, last_kind = time.monotonic(), kind
        send({"progress": note, "limit": limit})

    try:
        from meeting_minutes.pipeline import PipelineOrchestrator

        orchestrator = PipelineOrchestrator(AppConfig(**request["config"]))
        orchestrator.progress_sink = progress
        path = asyncio.run(
            orchestrator.transcribe_here(
                request["meeting_id"], request["language"], request["model"]
            )
        )
        send({"result": str(path)})
    except BaseException as exc:  # noqa: BLE001 - reported to the parent
        logger.exception("Transcription failed")
        send({"error": (str(exc) or type(exc).__name__)[:4000], "type": type(exc).__name__})
    # Skip interpreter shutdown: native threads can hang it.
    os._exit(0)


if __name__ == "__main__":
    _main()
