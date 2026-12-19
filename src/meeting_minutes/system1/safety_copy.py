"""Safety copy of a running recording, and recovery after a crash.

While recording, new audio is appended to ``<meeting_id>.recording.wav`` every
few seconds. The file is plain 16-bit PCM, so whatever was written is readable
however the process ends. It is removed once the final FLAC is saved.

The recorder holds a lock on the file. The operating system drops that lock
when the process dies, which is how recovery tells a crash from a recording
that is still running, in this process or another.
"""

from __future__ import annotations

import logging
import os
import struct
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None

logger = logging.getLogger(__name__)

SUFFIX = ".recording.wav"
LEGACY_SUFFIX = "_autosave.flac"  # complete files written by older versions
_HEADER = struct.Struct("<4sI4s4sIHHIIHH4sI")
# Without file locks, a file untouched for this long is no longer being written.
_IDLE_SECONDS = 120
MIN_SECONDS = 10


def _try_lock(fd: int) -> bool:
    if fcntl is None:
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


class SafetyCopy:
    """Append-only copy of one recording (mono float32 in, PCM16 on disk)."""

    def __init__(self, directory: Path, meeting_id: str, sample_rate: int) -> None:
        self.path = directory / f"{meeting_id}{SUFFIX}"
        self._file = open(self.path, "wb")
        _try_lock(self._file.fileno())
        # Sizes are unknown up front; 0xFFFFFFFF means "until the end of the
        # file", which players accept and recovery ignores.
        self._file.write(_HEADER.pack(
            b"RIFF", 0xFFFFFFFF, b"WAVE", b"fmt ", 16, 1, 1,
            sample_rate, sample_rate * 2, 2, 16, b"data", 0xFFFFFFFF,
        ))

    def append(self, audio) -> None:
        import numpy as np

        samples = np.clip(audio.reshape(-1), -1.0, 1.0) * 32767
        self._file.write(samples.astype("<i2").tobytes())
        self._file.flush()
        os.fsync(self._file.fileno())

    def discard(self) -> None:
        """The final recording is saved; this copy is no longer needed."""
        self._file.close()
        self.path.unlink(missing_ok=True)

    def keep(self) -> None:
        """Saving failed: leave the copy behind for recovery."""
        self._file.close()


def write_flac(path: Path, audio, sample_rate: int) -> None:
    """Write then rename, so ``path`` is never a half-written file."""
    import soundfile as sf

    temporary = path.with_name(f".{path.name}.tmp")
    try:
        sf.write(str(temporary), audio, sample_rate, format="FLAC")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Recovery
# ---------------------------------------------------------------------------


@dataclass
class Recovered:
    meeting_id: str
    seconds: float
    started_at: datetime


def _read(path: Path):
    """Return (samples, sample_rate) of a safety copy."""
    import numpy as np

    if path.name.endswith(LEGACY_SUFFIX):
        import soundfile as sf

        return sf.read(str(path), dtype="float32")
    with open(path, "rb") as f:
        header = f.read(_HEADER.size)
        if len(header) < _HEADER.size:
            return np.zeros(0, dtype="int16"), 1
        sample_rate = _HEADER.unpack(header)[7]
        data = f.read()
    return np.frombuffer(data[: len(data) // 2 * 2], dtype="<i2"), sample_rate


def recover_interrupted(
    directory: Path, max_age_days: int, exclude: str | None = None
) -> list[Recovered]:
    """Turn safety copies without a living recorder into normal recordings."""
    recovered: list[Recovered] = []
    if max_age_days <= 0 or not directory.is_dir():
        return recovered
    for suffix in (SUFFIX, LEGACY_SUFFIX):
        for path in sorted(directory.glob(f"*{suffix}")):
            meeting_id = path.name[: -len(suffix)]
            if meeting_id == exclude:
                continue
            try:
                result = _recover_one(path, directory / f"{meeting_id}.flac", max_age_days)
            except Exception as exc:  # noqa: BLE001 - one bad file must not stop the rest
                logger.warning("Could not recover %s: %s", path.name, exc)
                continue
            if result is not None:
                seconds, ended = result
                recovered.append(Recovered(
                    meeting_id, seconds,
                    datetime.fromtimestamp(ended, timezone.utc) - timedelta(seconds=seconds),
                ))
    return recovered


def _recover_one(path: Path, final: Path, max_age_days: int) -> tuple[float, float] | None:
    with open(path, "rb") as handle:
        if not _try_lock(handle.fileno()):
            return None  # still recording
        written = path.stat().st_mtime
        age = time.time() - written
        if fcntl is None and age < _IDLE_SECONDS:
            return None
        if final.exists():
            path.unlink()  # the recording itself was saved
            return None
        if age > max_age_days * 86400:
            return None
        audio, sample_rate = _read(path)
        seconds = len(audio) / sample_rate
        if seconds < MIN_SECONDS:
            return None
        write_flac(final, audio, sample_rate)
        # The pipeline dates a meeting by when its audio ended.
        os.utime(final, (written, written))
        path.unlink()
        return seconds, written
