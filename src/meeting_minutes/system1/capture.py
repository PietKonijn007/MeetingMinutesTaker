"""Audio capture engine using sounddevice and soundfile."""

from __future__ import annotations

import logging
import shutil
import threading
import time
import uuid
from collections import deque
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from meeting_minutes.config import AppConfig, RecordingConfig
from meeting_minutes.models import AudioRecordingResult
from meeting_minutes.system1.safety_copy import SafetyCopy, write_flac

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# DSK-1: disk-space preflight + mid-recording watchdog
# ---------------------------------------------------------------------------


PreflightTier = str  # "green" | "yellow" | "orange" | "red"


@dataclass
class PreflightResult:
    tier: PreflightTier
    free_bytes: int
    estimated_bytes: int
    planned_minutes: int
    data_dir: str
    message: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _estimate_recording_bytes(
    planned_minutes: int,
    sample_rate: int,
    compression_factor: float,
    channels: int = 1,
    bytes_per_sample: int = 2,
) -> int:
    """Upper-bound byte estimate for a FLAC recording of ``planned_minutes``.

    FLAC is lossless, so we start from raw PCM (16-bit mono by default) and
    scale by ``compression_factor`` — set > actual ratio so we reserve
    slack instead of running out.
    """
    seconds = planned_minutes * 60
    raw = seconds * sample_rate * bytes_per_sample * channels
    return int(raw * compression_factor)


def _tier_for(free_bytes: int, estimated_bytes: int) -> PreflightTier:
    if free_bytes >= 2 * estimated_bytes:
        return "green"
    if free_bytes >= 1.2 * estimated_bytes:
        return "yellow"
    if free_bytes >= estimated_bytes:
        return "orange"
    return "red"


_TIER_MESSAGE = {
    "green": "Plenty of free space.",
    "yellow": "Disk is getting tight. Consider freeing space.",
    "orange": "Recording may run out of disk space.",
    "red": "Recording will likely fail before completion.",
}


def preflight_disk_check(
    config: AppConfig,
    planned_minutes: int | None = None,
    *,
    _free_bytes_override: int | None = None,
) -> PreflightResult:
    """Compute the preflight tier for the configured ``data_dir`` partition.

    ``_free_bytes_override`` lets tests skip touching the real filesystem.
    """
    disk_cfg = config.disk
    planned = planned_minutes if planned_minutes is not None else disk_cfg.default_planned_minutes

    estimated = _estimate_recording_bytes(
        planned_minutes=planned,
        sample_rate=config.recording.sample_rate,
        compression_factor=disk_cfg.flac_compression_factor,
    )

    data_dir = Path(config.data_dir).expanduser()
    # Walk up until an existing ancestor is found — new installs may not
    # have the data_dir created yet.
    probe = data_dir
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent

    if _free_bytes_override is not None:
        free_bytes = _free_bytes_override
    else:
        try:
            free_bytes = shutil.disk_usage(str(probe)).free
        except Exception as exc:
            logger.warning("disk_usage probe failed: %s", exc)
            free_bytes = estimated * 10  # best-effort: don't block the user

    tier = _tier_for(free_bytes, estimated)

    return PreflightResult(
        tier=tier,
        free_bytes=free_bytes,
        estimated_bytes=estimated,
        planned_minutes=planned,
        data_dir=str(data_dir),
        message=_TIER_MESSAGE[tier],
    )


class CircularAudioBuffer:
    """Thread-safe circular buffer that retains the most recent N samples."""

    def __init__(self, capacity_frames: int, channels: int = 1) -> None:
        self._capacity = capacity_frames
        self._channels = channels
        self._buffer: deque = deque()
        self._lock = threading.Lock()
        self._total_frames: int = 0

    @property
    def total_frames(self) -> int:
        return self._total_frames

    def write(self, frames) -> None:  # frames: np.ndarray shape (N, channels)
        import numpy as np
        with self._lock:
            self._buffer.append(frames)
            self._total_frames += len(frames)
            # Trim to capacity: remove oldest chunks until within capacity
            current = sum(len(b) for b in self._buffer)
            while current > self._capacity and self._buffer:
                oldest = self._buffer[0]
                excess = current - self._capacity
                if len(oldest) <= excess:
                    # Remove whole chunk
                    self._buffer.popleft()
                    current -= len(oldest)
                else:
                    # Trim start of oldest chunk
                    self._buffer[0] = oldest[excess:]
                    current -= excess

    def read_all(self):
        """Return concatenated frames as a single numpy array."""
        import numpy as np  # lazy import

        with self._lock:
            if not self._buffer:
                return np.zeros((0, self._channels), dtype=np.float32)
            return np.concatenate(list(self._buffer), axis=0)

    def clear(self) -> None:
        with self._lock:
            self._buffer.clear()
            self._total_frames = 0


def _input_device_exists(device) -> bool:
    """Whether ``device`` (a name, index or None for the default) is an input that exists now."""
    if device is None:
        return True
    try:
        import sounddevice as sd

        sd.query_devices(device, kind="input")
        return True
    except Exception:  # noqa: BLE001 - ValueError for an unknown name, PortAudioError otherwise
        return False


def auto_select_capture_device() -> str | None:
    """Auto-detect the best capture device for meeting recording.

    Priority:
    1. MeetingCapture aggregate devices (BlackHole-based or Loopback-based)
       — prefer the one whose sub-devices are currently online
    2. Rogue Amoeba Loopback devices (self-contained virtual capture)
    3. Any aggregate/multi-channel device with BlackHole in it
    4. System default input device

    Returns the device name, or None if no suitable device found.
    """
    try:
        import sounddevice as sd

        devices = sd.query_devices()
        candidates = []

        for i, d in enumerate(devices):
            if d["max_input_channels"] <= 0:
                continue
            name = d["name"]
            channels = d["max_input_channels"]

            # Score: higher is better
            score = 0

            # Prefer devices with "MeetingCapture" or "Meeting Capture" in the name
            name_lower = name.lower()
            if "meetingcapture" in name_lower or "meeting capture" in name_lower:
                score += 100

            # Rogue Amoeba Loopback (self-contained virtual mic+system mix).
            # Skip if it's a BlackHole device that happens to have "loopback" in its name.
            if "loopback" in name_lower and "blackhole" not in name_lower:
                score += 90

            # Prefer aggregate/multi-channel devices (likely have BlackHole)
            if channels >= 2:
                score += 10

            # Prefer devices with "blackhole" in name (direct BlackHole input)
            if "blackhole" in name_lower:
                score += 5

            # Penalize raw hardware devices (no loopback)
            if channels == 1 and score < 90:
                score -= 5

            # Test if the device is actually functional by checking if it can be opened
            # (offline aggregate sub-devices cause open errors)
            if score >= 90:
                try:
                    test_stream = sd.InputStream(
                        device=i, channels=1, samplerate=d["default_samplerate"],
                        dtype="float32", blocksize=256,
                    )
                    test_stream.start()
                    test_stream.stop()
                    test_stream.close()
                    score += 50  # Device is online and functional
                except Exception:
                    score -= 200  # Device has offline sub-devices, skip it

            candidates.append((score, name, i))

        candidates.sort(key=lambda x: x[0], reverse=True)

        if candidates:
            best_score, best_name, best_idx = candidates[0]
            if best_score > 0:
                logger.info("Audio auto-selected: %s (score=%d)", best_name, best_score)
                return best_name

        # Fallback: system default
        try:
            default_info = sd.query_devices(None, kind="input")
            logger.info("Audio auto-selected default: %s", default_info['name'])
            return default_info["name"]
        except Exception as exc:
            logger.warning("Failed to query default audio device: %s", exc)
            return None

    except Exception as e:
        logger.warning("Audio auto-detect failed: %s", e)
        return None


# Loudness (RMS) of half a second that counts as sound: about -50 dBFS. Quiet
# rooms sit around -60, normal speech well above -40.
SOUND_RMS = 10 ** (-50 / 20)


def _has_sound(audio, sample_rate: int) -> bool:
    import numpy as np

    samples = audio.reshape(-1)
    window = max(1, sample_rate // 2)
    usable = len(samples) // window * window
    blocks = samples[:usable].reshape(-1, window) if usable else samples.reshape(1, -1)
    return bool(np.sqrt(np.mean(np.square(blocks), axis=1)).max() > SOUND_RMS)


class AudioCaptureEngine:
    """Record audio from configured audio device and save to FLAC."""

    def __init__(
        self,
        config: RecordingConfig,
        output_dir: Path | None = None,
        _stream_factory: Callable | None = None,
        app_config: AppConfig | None = None,
        planned_minutes: int | None = None,
        disk_usage_fn: Callable[[str], Any] | None = None,
    ) -> None:
        self._config = config
        self._app_config = app_config
        self._planned_minutes = planned_minutes
        self._disk_usage_fn = disk_usage_fn or shutil.disk_usage
        self._output_dir = output_dir or Path("recordings")
        self._stream_factory = _stream_factory  # injected for testing
        self._meeting_id: str | None = None
        self._recording = False
        self._start_time: datetime | None = None
        self._buffer: CircularAudioBuffer | None = None
        self._stream = None
        self._lock = threading.Lock()
        self._frames_lock = threading.Lock()  # protects _frames_list
        self._frames_list: list = []
        self._actual_sample_rate: int = config.sample_rate
        # Safety copy + silence tracking, both fed by one background thread
        self._autosave_interval = 5.0
        self._autosave_thread: threading.Thread | None = None
        self._autosave_stop = threading.Event()
        self._safety_copy: SafetyCopy | None = None
        self._frames_saved = 0
        self._samples_recorded = 0
        self._silent_seconds = 0.0
        self._last_audio_at = 0.0
        self._stopped = True

        # DSK-1 watchdog state
        self._watchdog_thread: threading.Thread | None = None
        self._watchdog_stop = threading.Event()
        self._watchdog_fired = False
        self._early_stop_reason: str | None = None
        self._on_graceful_stop: Callable[[str], None] | None = None

    def start(self) -> str:
        """Begin recording. Returns meeting_id."""
        with self._lock:
            if self._recording:
                raise RuntimeError("Already recording")

            self._meeting_id = str(uuid.uuid4())
            self._start_time = datetime.now(timezone.utc)
            self._frames_list = []
            # 10-minute circular buffer
            capacity = self._config.sample_rate * 60 * 10
            self._buffer = CircularAudioBuffer(capacity)
            self._frames_saved = 0
            self._samples_recorded = 0
            self._silent_seconds = 0.0
            self._stopped = False
            self._recording = True

        self._output_dir.mkdir(parents=True, exist_ok=True)
        self._start_stream()
        self._start_autosave()
        self._start_watchdog()
        return self._meeting_id

    # Back-compat alias — API uses ``start()``; older call sites used this.
    def start_recording(self) -> str:
        return self.start()

    def _start_stream(self) -> None:
        """Start the audio input stream (real or injected mock)."""
        import numpy as np  # lazy import

        def _callback(indata, frames, time, status):
            if status:
                logger.warning("Audio stream status: %s", status)
            if self._recording:
                data = indata.copy()
                buf = self._buffer
                if buf is not None:
                    buf.write(data)
                with self._frames_lock:
                    self._frames_list.append(data)
                    self._samples_recorded += len(data)

        if self._stream_factory is not None:
            self._stream = self._stream_factory(
                samplerate=self._config.sample_rate,
                channels=1,
                dtype="float32",
                callback=_callback,
            )
        else:
            try:
                import sounddevice as sd  # lazy import

                if self._config.audio_device == "auto":
                    # Auto-detect the best capture device
                    auto_device = auto_select_capture_device()
                    device = auto_device  # can be name or None (system default)
                else:
                    device = self._config.audio_device
                    if not _input_device_exists(device):
                        # E.g. a microphone name from another Mac ("MacBook
                        # Air Microphone" on a MacBook Pro), or a headset
                        # that isn't connected. Use the input chosen in
                        # macOS Sound settings: the auto picker can land on
                        # BlackHole, which carries no microphone at all.
                        logger.warning(
                            "Audio device %r not found — using the system default input",
                            device,
                        )
                        device = None

                # Query native sample rate and channel count
                try:
                    device_info = sd.query_devices(device, kind="input")
                    native_rate = int(device_info["default_samplerate"])
                    max_channels = int(device_info["max_input_channels"])
                    use_rate = native_rate
                    use_channels = max_channels if max_channels > 0 else 1
                    self._actual_sample_rate = use_rate
                    logger.info("Audio device: %s, rate: %dHz, channels: %d", device_info['name'], native_rate, use_channels)
                except Exception:
                    use_rate = self._config.sample_rate
                    use_channels = 1
                    self._actual_sample_rate = use_rate

                # Wrap the callback to mix multi-channel to mono
                if use_channels > 1:
                    orig_callback = _callback
                    def _callback(indata, frames, time, status):
                        mono = indata.mean(axis=1, keepdims=True)
                        orig_callback(mono, frames, time, status)

                # Try opening the stream with device fallback on macOS errors
                try:
                    self._stream = sd.InputStream(
                        samplerate=use_rate,
                        channels=use_channels,
                        dtype="float32",
                        device=device,
                        callback=_callback,
                        blocksize=1024,
                    )
                    self._stream.start()
                except Exception as stream_exc:
                    # Fallback: try default device if specified device fails
                    exc_str = str(stream_exc)
                    if device is not None and ("Invalid" in exc_str or "!obj" in exc_str or "PortAudio" in exc_str):
                        logger.warning("Audio device error: %s. Trying default device...", stream_exc)
                        try:
                            default_info = sd.query_devices(None, kind="input")
                            use_rate = int(default_info["default_samplerate"])
                            use_channels = int(default_info["max_input_channels"])
                            self._actual_sample_rate = use_rate
                            logger.info("Audio fallback: %s, rate: %dHz, channels: %d", default_info['name'], use_rate, use_channels)
                        except Exception:
                            use_rate = self._config.sample_rate
                            use_channels = 1
                            self._actual_sample_rate = use_rate

                        # Re-create mono mix callback for new channel count
                        if use_channels > 1:
                            base_cb = orig_callback if 'orig_callback' in dir() else _callback
                            def _callback(indata, frames, time, status):
                                mono = indata.mean(axis=1, keepdims=True)
                                base_cb(mono, frames, time, status)

                        self._stream = sd.InputStream(
                            samplerate=use_rate,
                            channels=use_channels,
                            dtype="float32",
                            callback=_callback,
                            blocksize=1024,
                        )
                        self._stream.start()
                    else:
                        raise
            except Exception as exc:
                self._recording = False
                raise RuntimeError(f"Failed to open audio stream: {exc}") from exc

    def _start_autosave(self) -> None:
        """Keep a crash-proof copy on disk and track how long it's been quiet."""
        self._last_audio_at = time.monotonic()
        self._autosave_stop.clear()

        def _loop() -> None:
            while not self._autosave_stop.wait(self._autosave_interval):
                self._save_new_audio()

        self._autosave_thread = threading.Thread(
            target=_loop, name="mm-safety-copy", daemon=True
        )
        self._autosave_thread.start()

    def _stop_autosave(self) -> None:
        self._autosave_stop.set()
        if self._autosave_thread is not None:
            self._autosave_thread.join(timeout=10)
            self._autosave_thread = None

    def _save_new_audio(self) -> None:
        """Append what was recorded since the last call to the safety copy."""
        import numpy as np

        with self._frames_lock:
            new = self._frames_list[self._frames_saved:]
        now = time.monotonic()
        if not new:
            # A disconnected device delivers nothing at all: that's silence too.
            self._silent_seconds += now - self._last_audio_at
            self._last_audio_at = now
            return
        self._last_audio_at = now
        audio = np.concatenate(new, axis=0)
        if _has_sound(audio, self._actual_sample_rate):
            self._silent_seconds = 0.0
        else:
            self._silent_seconds += len(audio) / self._actual_sample_rate
        try:
            if self._safety_copy is None:
                self._safety_copy = SafetyCopy(
                    self._output_dir, self._meeting_id, self._actual_sample_rate
                )
            self._safety_copy.append(audio)
            self._frames_saved += len(new)
        except Exception as exc:  # noqa: BLE001 - the recording itself goes on
            logger.warning("Could not write the safety copy: %s", exc)

    def recorded_seconds(self) -> float:
        """Position in the audio right now. Unlike the clock, it stays right
        when the device drops audio."""
        return self._samples_recorded / self._actual_sample_rate

    def silent_seconds(self) -> float:
        """How long nothing audible has been recorded."""
        return self._silent_seconds

    def reset_silence(self) -> None:
        """Start counting again (the user chose to keep recording)."""
        self._silent_seconds = 0.0

    # ------------------------------------------------------------------
    # DSK-1 watchdog
    # ------------------------------------------------------------------

    def set_graceful_stop_handler(self, fn: Callable[[str], None]) -> None:
        """Register a callback invoked when the watchdog triggers a stop.

        The callback receives the early-stop reason string. It runs on the
        watchdog thread — callers should be quick and thread-safe.
        """
        self._on_graceful_stop = fn

    @property
    def early_stop_reason(self) -> str | None:
        return self._early_stop_reason

    def _start_watchdog(self) -> None:
        """Spawn a daemon thread that polls free disk space."""
        if self._app_config is None:
            return  # preflight disabled — legacy call sites

        disk_cfg = self._app_config.disk
        interval = max(1, disk_cfg.watchdog_interval_seconds)
        factor = disk_cfg.watchdog_graceful_stop_factor
        planned = self._planned_minutes or disk_cfg.default_planned_minutes

        estimated_total = _estimate_recording_bytes(
            planned_minutes=planned,
            sample_rate=self._config.sample_rate,
            compression_factor=disk_cfg.flac_compression_factor,
        )
        recording_started_at = time.time()
        data_dir = str(Path(self._app_config.data_dir).expanduser())
        probe = data_dir
        while not Path(probe).exists() and Path(probe).parent != Path(probe):
            probe = str(Path(probe).parent)

        self._watchdog_stop.clear()

        def _loop() -> None:
            while not self._watchdog_stop.is_set():
                if self._watchdog_stop.wait(interval):
                    return
                if not self._recording:
                    return
                try:
                    free = self._disk_usage_fn(probe).free
                except Exception as exc:  # pragma: no cover — defensive
                    logger.warning("Watchdog disk_usage failed: %s", exc)
                    continue

                elapsed_seconds = time.time() - recording_started_at
                elapsed_minutes = elapsed_seconds / 60
                remaining_minutes = max(0.0, planned - elapsed_minutes)
                remaining_estimated = _estimate_recording_bytes(
                    planned_minutes=int(remaining_minutes) or 1,
                    sample_rate=self._config.sample_rate,
                    compression_factor=disk_cfg.flac_compression_factor,
                )

                if free < factor * remaining_estimated:
                    reason = (
                        f"Low disk: free={free} < {factor}*remaining_estimate="
                        f"{int(factor * remaining_estimated)}"
                    )
                    logger.warning("Watchdog triggering graceful stop — %s", reason)
                    self._watchdog_fired = True
                    self._early_stop_reason = reason
                    if self._on_graceful_stop is not None:
                        try:
                            self._on_graceful_stop(reason)
                        except Exception as cb_exc:  # pragma: no cover
                            logger.warning("Graceful-stop handler raised: %s", cb_exc)
                    else:
                        # Default path: flip the recording flag so the
                        # next stop() call closes cleanly. The actual FLAC
                        # write happens in stop() when the orchestrator
                        # notices recording == False.
                        self._recording = False
                    return

        self._watchdog_thread = threading.Thread(
            target=_loop, name="mm-disk-watchdog", daemon=True,
        )
        self._watchdog_thread.start()

    def _stop_watchdog(self) -> None:
        self._watchdog_stop.set()
        # Don't join — thread may be blocked on a shutil call. It's a daemon.

    def stop(self) -> AudioRecordingResult:
        """Stop recording. Write FLAC file. Return metadata."""
        import time as _time

        with self._lock:
            # Not ``_recording``: the disk watchdog clears that to end the
            # capture, and the audio still has to be saved then.
            if self._stopped:
                raise RuntimeError("Not recording")
            self._stopped = True
            self._recording = False  # callback checks this flag first

        self._stop_watchdog()
        end_time = datetime.now(timezone.utc)
        logger.info("Stopping audio stream...")

        # 1. Stop the stream using stop() (not abort()) to let the callback
        #    finish its current invocation, then close. This is safer than
        #    abort() which can corrupt state mid-callback.
        if self._stream is not None:
            try:
                if hasattr(self._stream, "stop"):
                    self._stream.stop()
                if hasattr(self._stream, "close"):
                    self._stream.close()
            except Exception as exc:
                logger.warning("Error closing audio stream: %s", exc)
            self._stream = None

        # 2. Small delay to ensure the callback thread has fully exited.
        #    PortAudio's stop() waits for the current callback to finish,
        #    but we add a tiny margin for safety. Skip for mock streams (tests).
        if not self._stream_factory:
            _time.sleep(0.05)

        self._stop_autosave()
        # The last seconds too, in case writing the final file fails.
        self._save_new_audio()

        logger.info("Audio stream closed. Writing audio file...")

        # 3. Now safe to access _frames_list — callback is stopped.
        #    Take the lock to be absolutely sure no straggler callback runs.
        import numpy as np  # lazy import

        sample_rate = self._actual_sample_rate

        with self._frames_lock:
            if self._frames_list:
                audio_data = np.concatenate(self._frames_list, axis=0)
            else:
                audio_data = np.zeros((sample_rate, 1), dtype=np.float32)
            # Free memory
            self._frames_list = []

        self._buffer = None

        logger.info("Audio: %d samples, %.1fs at %dHz", len(audio_data), len(audio_data)/sample_rate, sample_rate)

        audio_file = self._output_dir / f"{self._meeting_id}.flac"
        copy, self._safety_copy = self._safety_copy, None
        try:
            write_flac(audio_file, audio_data, sample_rate)
        except Exception as exc:
            if copy is not None:
                copy.keep()
            raise RuntimeError(f"Failed to write audio file: {exc}") from exc
        if copy is not None:
            copy.discard()

        logger.info("Audio saved: %s (%.0f KB)", audio_file.name, audio_file.stat().st_size / 1024)

        duration = (end_time - self._start_time).total_seconds()

        device_name = (
            self._config.audio_device
            if self._config.audio_device != "auto"
            else "default"
        )

        return AudioRecordingResult(
            meeting_id=self._meeting_id,
            audio_file=str(audio_file),
            start_time=self._start_time,
            end_time=end_time,
            duration_seconds=duration,
            sample_rate=sample_rate,
            recording_device=device_name,
            format=self._config.format,
        )

    def is_recording(self) -> bool:
        return self._recording

    def get_audio_level(self) -> float:
        """Return the current audio level (0.0–1.0) from recent frames.

        Uses peak amplitude (not RMS) for more responsive visualization,
        and applies logarithmic scaling for better perceptual mapping.
        """
        import numpy as np

        if not self._recording:
            return 0.0
        try:
            # Use the last few chunks for responsive but stable level
            with self._frames_lock:
                if not self._frames_list:
                    return 0.0
                recent_chunks = self._frames_list[-3:] if len(self._frames_list) >= 3 else self._frames_list[-1:]
            recent = np.concatenate(recent_chunks, axis=0)

            # Peak amplitude is more responsive than RMS for visualization
            peak = float(np.max(np.abs(recent)))

            # Logarithmic scaling: maps typical mic range to 0–1
            # Typical speech: peak 0.001–0.1, quiet room: 0.0001
            if peak < 1e-6:
                return 0.0

            import math
            # Map -60dB to 0dB range onto 0.0–1.0
            db = 20 * math.log10(max(peak, 1e-6))
            # -60dB = 0.0, 0dB = 1.0
            level = max(0.0, min(1.0, (db + 60) / 60))
            return level
        except Exception:
            return 0.0
