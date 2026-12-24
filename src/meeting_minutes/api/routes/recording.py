"""Recording control endpoints."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from meeting_minutes.api.deps import get_config, get_db_session
from meeting_minutes.api.schemas import (
    AudioDeviceResponse,
    PipelineJobStatus,
    RecordingStartRequest,
    RecordingStartResponse,
    RecordingStatusResponse,
    RecordingStopRequest,
)
from meeting_minutes.config import AppConfig
from meeting_minutes.recording_state import clear_recording_state, write_recording_state

logger = logging.getLogger(__name__)

router = APIRouter(tags=["recording"])

# ---------------------------------------------------------------------------
# State: one active recording, many concurrent pipeline jobs
# ---------------------------------------------------------------------------

# Lock to prevent PortAudio device re-scan from racing with stream operations
_audio_lock = threading.Lock()

# Current recording (only one at a time)
_current_recording: dict = {
    "state": "idle",        # "idle" | "recording"
    "meeting_id": None,
    "start_time": None,
    "engine": None,
    "language": None,
    "stopping": False,        # being saved right now
    "stops_in": None,         # seconds until an automatic stop, once warned
    "silence_warned": False,
}

# Live progress of pipeline jobs, for the UI only. The queue itself is the
# ``pipeline_jobs`` table; the supervisor runs one job at a time from it
# (Whisper large-v3 uses ~10GB RAM, two concurrent would thrash).
# { meeting_id: { "step": "transcribing", "progress": 0.5, "error": None, "started_at": time.time() } }
_pipeline_jobs: dict[str, dict] = {}


@router.post("/api/recording/start", response_model=RecordingStartResponse)
def start_recording(
    config: Annotated[AppConfig, Depends(get_config)],
    session: Annotated[Session, Depends(get_db_session)],
    body: RecordingStartRequest = RecordingStartRequest(),
):
    """Start recording audio. Optionally override audio device and language."""
    try:
        # Only check if we're currently recording — don't care about pipeline jobs
        if _current_recording["state"] == "recording":
            eng = _current_recording.get("engine")
            if eng and eng.is_recording():
                raise HTTPException(status_code=409, detail="Already recording")

        from meeting_minutes.system1.capture import AudioCaptureEngine

        # Override config with request values if provided
        rec_config = config.recording.model_copy()
        if body.audio_device:
            rec_config.audio_device = body.audio_device

        from meeting_minutes.language import normalize_language, set_meeting_language

        language = normalize_language(body.language)

        data_dir = Path(config.data_dir).expanduser()
        recordings_dir = data_dir / "recordings"
        recordings_dir.mkdir(parents=True, exist_ok=True)

        logger.info("Starting recording — device: %s", rec_config.audio_device)

        # Serialize PortAudio access with list_audio_devices / auto_detect_device.
        # Those endpoints call sd._terminate() + sd._initialize() under
        # _audio_lock to pick up newly-plugged Bluetooth/USB devices; opening a
        # stream during that window raises "Error querying device -1" /
        # "Could not obtain stream info" and surfaces to the user as a "Failed
        # to start recording" toast.
        #
        # IMPORTANT: flip _current_recording["state"] to "recording" INSIDE
        # the lock, *before* releasing. list_audio_devices gates on this
        # state (under the same lock) and skips _terminate() when we're
        # recording. If we released the lock while state was still "idle",
        # a list-refresh would acquire the lock, see idle, and wipe out the
        # live PortAudio stream — silencing the recording without any
        # error, and only detectable via a zero-byte/silent FLAC at stop
        # time.
        with _audio_lock:
            # PortAudio reads the device list once, when the server starts,
            # and the UI's 3-second device poll doesn't re-read it. After
            # devices come and go (AirPods, monitors, Zoom's virtual device)
            # it opens a device by an outdated index and fails with
            # "Internal PortAudio error -9986". Re-read it now: no stream is
            # open yet, and the lock keeps the device poll out.
            if _current_recording["state"] != "recording":
                try:
                    import sounddevice as sd

                    sd._terminate()
                    sd._initialize()
                except Exception as exc:  # noqa: BLE001 - recording may still work
                    logger.warning("Could not refresh the audio device list: %s", exc)
            engine = AudioCaptureEngine(
                rec_config,
                output_dir=recordings_dir,
                app_config=config,
                planned_minutes=body.planned_minutes,
            )
            meeting_id = engine.start()

            _current_recording["state"] = "recording"
            _current_recording["meeting_id"] = meeting_id
            _current_recording["start_time"] = time.time()
            _current_recording["engine"] = engine
            _current_recording["language"] = language

        # Persist the choice with the meeting so the pipeline (possibly in a
        # later process) transcribes in this language. Written on every start,
        # including "auto" (None), so a stale value can never leak across.
        try:
            set_meeting_language(data_dir, meeting_id, language)
        except OSError as exc:
            logger.warning("Could not save language for %s: %s", meeting_id, exc)

        # Create a stub MeetingORM row so attachments can be linked
        # during recording. The pipeline's upsert_meeting will fill in
        # title, date, duration, etc. after transcription completes.
        from datetime import datetime, timezone
        from meeting_minutes.system3.db import MeetingORM
        if session.get(MeetingORM, meeting_id) is None:
            stub = MeetingORM(
                meeting_id=meeting_id,
                status="recording",
                created_at=datetime.now(timezone.utc),
            )
            session.add(stub)
            session.commit()

        # Also write state file for CLI interop
        write_recording_state(meeting_id)

        logger.info("Recording started — meeting: %s", meeting_id)
        return RecordingStartResponse(meeting_id=meeting_id, status="recording")

    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Recording start error: %s: %s", type(exc).__name__, exc, exc_info=True)
        raise HTTPException(status_code=500, detail=str(exc))


def _save_form(config: AppConfig, meeting_id: str, body: RecordingStopRequest) -> None:
    """Store what the user typed next to the recording (the notes sidecar).

    The pipeline reads it to enhance the transcript and apply the chosen type.
    ``None`` leaves a field as it is, an empty string clears it. Merged into
    the sidecar, which already holds the language chosen at start.
    """
    from meeting_minutes.language import normalize_language, read_sidecar, update_sidecar

    data_dir = Path(config.data_dir).expanduser()
    fields: dict = {}
    for key, value in (
        ("notes", body.notes),
        ("instructions", body.instructions),
        ("meeting_type", body.meeting_type),
        ("title", body.title),
    ):
        if value is not None:
            fields[key] = value if key in ("notes", "instructions") else value.strip()
    if body.speakers is not None:
        fields["speakers"] = [s.strip() for s in body.speakers.split(",") if s.strip()]
        # Diarization speaker-count hint; meaningless without names.
        if fields["speakers"] and body.speakers_complete is not None:
            fields["speakers_complete"] = bool(body.speakers_complete)
    # Nothing typed and nothing stored: don't create empty entries.
    stored = read_sidecar(data_dir, meeting_id)
    fields = {k: v for k, v in fields.items() if v not in ("", []) or stored.get(k)}
    language = (body.language or "").strip()
    if language:
        # Lets the user correct the language while recording ("auto" clears it).
        fields["language"] = normalize_language(language)
    if fields:
        update_sidecar(data_dir, meeting_id, **fields)
        logger.info("Saved notes for meeting %s: %s", meeting_id, ", ".join(sorted(fields)))


async def finish_recording(
    config: AppConfig, session: Session, body: RecordingStopRequest | None = None
):
    """Stop the active recording, save it and queue it for processing."""
    engine = _current_recording["engine"]
    meeting_id = _current_recording["meeting_id"]
    _current_recording["stopping"] = True
    try:
        # Writing the FLAC takes a moment; don't block the event loop.
        result = await asyncio.get_running_loop().run_in_executor(None, engine.stop)
    finally:
        # Also on failure: the safety copy is then picked up by recovery.
        _clear_current_recording()
        clear_recording_state()
    if body is not None:
        _save_form(config, meeting_id, body)
    queue_pipeline(session, meeting_id)
    return meeting_id, result


def _clear_current_recording() -> None:
    _current_recording.update(
        state="idle", meeting_id=None, start_time=None, engine=None, language=None,
        stopping=False, stops_in=None, silence_warned=False,
    )


@router.post("/api/recording/stop")
async def stop_recording(
    config: Annotated[AppConfig, Depends(get_config)],
    session: Annotated[Session, Depends(get_db_session)],
    body: RecordingStopRequest = RecordingStopRequest(),
):
    """Stop recording and trigger the pipeline. Optionally include notes and speaker names."""
    if _current_recording["state"] != "recording" or _current_recording.get("stopping"):
        raise HTTPException(status_code=409, detail="Not currently recording")
    if _current_recording["engine"] is None:
        raise HTTPException(status_code=500, detail="Recording engine not available")
    try:
        meeting_id, result = await finish_recording(config, session, body)
    except Exception as exc:
        logger.error("Failed to stop recording: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to stop recording: {exc}")
    return {
        "status": "processing",
        "meeting_id": meeting_id,
        "audio_file": result.audio_file,
        "duration_seconds": result.duration_seconds,
    }


@router.get("/api/recording/draft/{meeting_id}")
def read_draft(meeting_id: str, config: Annotated[AppConfig, Depends(get_config)]):
    """What has been typed for the running recording, for a page that doesn't
    have it: without it, such a page would save its empty form over it."""
    if active_recording_id() != meeting_id:
        raise HTTPException(status_code=409, detail="This recording has ended")
    from meeting_minutes.language import read_sidecar

    saved = read_sidecar(Path(config.data_dir).expanduser(), meeting_id)
    return {
        "title": saved.get("title") or "",
        "notes": saved.get("notes") or "",
        "speakers": ", ".join(saved.get("speakers") or []),
        "speakers_complete": saved.get("speakers_complete", True),
        "instructions": saved.get("instructions") or "",
        "meeting_type": saved.get("meeting_type") or "",
    }


@router.put("/api/recording/draft/{meeting_id}")
def save_draft(
    meeting_id: str,
    body: RecordingStopRequest,
    config: Annotated[AppConfig, Depends(get_config)],
):
    """Save what has been typed so far, so it survives an automatic stop or a
    crash. Refused once that recording has ended."""
    if active_recording_id() != meeting_id:
        raise HTTPException(status_code=409, detail="This recording has ended")
    _save_form(config, meeting_id, body)
    if (body.language or "").strip():
        from meeting_minutes.language import normalize_language

        _current_recording["language"] = normalize_language(body.language)
    return {"status": "saved"}


class SpeakerTap(BaseModel):
    name: str = Field(min_length=1, max_length=200)


@router.get("/api/recording/speaker-taps/{meeting_id}")
def list_speaker_taps(meeting_id: str, config: Annotated[AppConfig, Depends(get_config)]):
    from meeting_minutes.language import read_sidecar

    saved = read_sidecar(Path(config.data_dir).expanduser(), meeting_id)
    return {"taps": saved.get("speaker_taps") or []}


@router.post("/api/recording/speaker-taps/{meeting_id}")
def tap_speaker(
    meeting_id: str, body: SpeakerTap, config: Annotated[AppConfig, Depends(get_config)],
):
    """This person is talking now."""
    from meeting_minutes.system1.speaker_taps import add_tap

    engine = _current_recording["engine"]
    if active_recording_id() != meeting_id or engine is None:
        raise HTTPException(status_code=409, detail="This recording has ended")
    at = engine.recorded_seconds()
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="A name is needed")
    return {"taps": add_tap(Path(config.data_dir).expanduser(), meeting_id, name, at)}


@router.delete("/api/recording/speaker-taps/{meeting_id}/last")
def undo_speaker_tap(meeting_id: str, config: Annotated[AppConfig, Depends(get_config)]):
    from meeting_minutes.system1.speaker_taps import undo_tap

    if active_recording_id() != meeting_id:
        raise HTTPException(status_code=409, detail="This recording has ended")
    return {"taps": undo_tap(Path(config.data_dir).expanduser(), meeting_id)}


@router.post("/api/recording/keep")
def keep_recording():
    """Keep recording after a silence warning: start counting again."""
    engine = _current_recording["engine"]
    if active_recording_id() is None or engine is None:
        raise HTTPException(status_code=409, detail="Not currently recording")
    engine.reset_silence()
    _current_recording.update(stops_in=None, silence_warned=False)
    return {"status": "recording"}


# How long before an automatic stop the user is warned.
SILENCE_WARNING_SECONDS = 120


async def check_recording(config: AppConfig, session_factory) -> None:
    """Warn about silence, and stop when it lasts or the disk is full."""
    from meeting_minutes.notifications import notify_recording

    meeting_id = active_recording_id()
    engine = _current_recording["engine"]
    if meeting_id is None or engine is None or _current_recording.get("stopping"):
        return

    reason = None
    limit = config.recording.stop_after_silence_minutes * 60
    if not engine.is_recording():
        reason = "The disk is almost full."
    elif limit:
        left = limit - engine.silent_seconds()
        warning = min(SILENCE_WARNING_SECONDS, limit / 2)
        if left <= 0:
            reason = f"Nothing was heard for {config.recording.stop_after_silence_minutes} minutes."
        elif left <= warning:
            _current_recording["stops_in"] = left
            if not _current_recording.get("silence_warned"):
                _current_recording["silence_warned"] = True
                notify_recording(
                    meeting_id, "Still recording?",
                    f"It has been quiet for a while. Recording stops in {max(1, round(left / 60))} min.",
                    config=config.notifications,
                )
        else:
            _current_recording.update(stops_in=None, silence_warned=False)
    if reason is None:
        return

    logger.warning("Stopping recording %s automatically: %s", meeting_id, reason)
    with session_factory() as session:
        await finish_recording(config, session)
    notify_recording(
        meeting_id, "Recording stopped", f"{reason} The meeting is being processed.",
        config=config.notifications,
    )


async def watch_recording(load_config, session_factory, interval: float = 2.0) -> None:
    """Background task of the server; see :func:`check_recording`."""
    while True:
        await asyncio.sleep(interval)
        if active_recording_id() is None:
            continue
        try:
            await check_recording(load_config(), session_factory)
        except Exception:  # noqa: BLE001 - keep watching
            logger.exception("Could not check the running recording")


@router.post("/api/recording/cancel")
async def cancel_recording(
    config: Annotated[AppConfig, Depends(get_config)],
    session: Annotated[Session, Depends(get_db_session)],
):
    """Cancel an in-flight recording: discard the audio, skip the pipeline.

    Unlike /stop this does NOT trigger transcription/generation/indexing and
    leaves no meeting record behind. The FLAC the engine writes on stop is
    deleted, along with any autosave file and any user-notes sidecar that
    might already have been written.
    """
    if _current_recording["state"] != "recording" or _current_recording.get("stopping"):
        raise HTTPException(status_code=409, detail="Not currently recording")

    engine = _current_recording["engine"]
    if engine is None:
        raise HTTPException(status_code=500, detail="Recording engine not available")

    meeting_id = _current_recording["meeting_id"]

    # Stop the engine to release the PortAudio stream. engine.stop() writes a
    # FLAC as a side-effect; we delete it immediately below. We still call
    # stop() (rather than fishing out an internal abort path) because it
    # cleanly tears down the stream + autosave timer + watchdog thread.
    audio_file_path: str | None = None
    _current_recording["stopping"] = True
    try:
        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(None, engine.stop)
        audio_file_path = result.audio_file
    except Exception as exc:
        logger.warning("engine.stop() failed during cancel for %s: %s", meeting_id, exc)
        # Remove the safety copy before recovery can bring the recording back.
        for leftover in (Path(config.data_dir).expanduser() / "recordings").glob(f"{meeting_id}*"):
            leftover.unlink(missing_ok=True)
    finally:
        _clear_current_recording()

    # Clean up the watchdog state file (mirrors stop_recording).
    clear_recording_state()

    # Delete the FLAC the engine just wrote, the autosave file, and any
    # notes sidecar. missing_ok=True makes this safe if any are absent.
    deleted: list[str] = []
    if audio_file_path:
        try:
            p = Path(audio_file_path)
            if p.exists():
                p.unlink()
                deleted.append(p.name)
        except Exception as exc:
            logger.warning("Failed to delete cancelled audio %s: %s", audio_file_path, exc)

    data_dir = Path(config.data_dir).expanduser()
    notes_file = data_dir / "notes" / f"{meeting_id}.json"
    try:
        if notes_file.exists():
            notes_file.unlink()
            deleted.append(notes_file.name)
    except Exception as exc:
        logger.warning("Failed to delete notes sidecar %s: %s", notes_file, exc)

    # Remove the stub MeetingORM row (and cascade-delete any attachments
    # added during this recording session).
    from meeting_minutes.system3.db import MeetingORM
    stub = session.get(MeetingORM, meeting_id)
    if stub is not None:
        session.delete(stub)
        session.commit()

    logger.info("Cancelled recording %s (deleted: %s)", meeting_id, ", ".join(deleted) or "nothing")

    return {
        "status": "cancelled",
        "meeting_id": meeting_id,
        "deleted": deleted,
    }


def queue_pipeline(session: Session, meeting_id: str, from_stage=None) -> None:
    """Save the meeting as waiting to be processed and wake the supervisor."""
    from meeting_minutes.pipeline_jobs import enqueue

    enqueue(session, meeting_id, from_stage)
    _pipeline_jobs[meeting_id] = {
        "step": "queued",
        "progress": 0.0,
        "error": None,
        "started_at": time.time(),
    }
    _ensure_pipeline_worker()


def _ensure_pipeline_worker():
    """Let the supervisor pick up newly queued work right away."""
    from meeting_minutes.pipeline_supervisor import wake_active

    wake_active()


def active_recording_id() -> str | None:
    """Meeting being recorded right now, if any."""
    if _current_recording["state"] != "recording":
        return None
    return _current_recording["meeting_id"]


async def run_pipeline_job(meeting_id: str, from_stage, first_run: bool, config: AppConfig):
    """Run or resume one meeting's pipeline, tracking progress for the UI."""
    job = _pipeline_jobs[meeting_id] = {
        "step": "queued",
        "progress": 0.0,
        "error": None,
        "started_at": time.time(),
    }
    try:
        from meeting_minutes.pipeline import PipelineOrchestrator

        orchestrator = PipelineOrchestrator(config)

        # Hook into pipeline steps for progress tracking
        _orig_transcribe = orchestrator.run_transcription
        _orig_generate = orchestrator.run_generation
        _orig_ingest = orchestrator.run_ingestion

        async def _tracked_transcribe(mid):
            job["step"] = "transcribing"
            job["progress"] = 0.0
            result = await _orig_transcribe(mid)
            job["progress"] = 1.0
            return result

        async def _tracked_generate(mid):
            job["step"] = "generating"
            job["progress"] = 0.0
            result = await _orig_generate(mid)
            job["progress"] = 1.0
            return result

        async def _tracked_ingest(mid):
            job["step"] = "indexing"
            job["progress"] = 0.0
            await _orig_ingest(mid)
            job["progress"] = 1.0

        orchestrator.run_transcription = _tracked_transcribe
        orchestrator.run_generation = _tracked_generate
        orchestrator.run_ingestion = _tracked_ingest

        # Run the FULL pipeline (includes backup, Obsidian export, retention)
        if first_run and from_stage is None:
            await orchestrator.run_full_pipeline(meeting_id)
        else:
            await orchestrator.resume_from(meeting_id, from_stage=from_stage)

        # Done
        job["step"] = "done"
        job["finished_at"] = time.time()
    except asyncio.CancelledError:
        job["step"] = "error"
        job["error"] = "Interrupted — resumes when the server starts again"
        raise
    except Exception as exc:
        job["step"] = "error"
        job["error"] = str(exc)
        logger.error("Pipeline error for meeting %s: %s: %s", meeting_id, type(exc).__name__, exc, exc_info=True)

    # Keep the result visible for a minute, unless a retry has replaced it.
    def _forget():
        if _pipeline_jobs.get(meeting_id) is job:
            del _pipeline_jobs[meeting_id]

    asyncio.get_running_loop().call_later(60, _forget)


@router.get("/api/recording/preflight")
def recording_preflight(
    config: Annotated[AppConfig, Depends(get_config)],
    planned_minutes: int | None = None,
):
    """Return a disk-space preflight result (DSK-1).

    The frontend calls this before starting a recording; the response drives
    the warning modal tier and copy.
    """
    from meeting_minutes.system1.capture import preflight_disk_check

    result = preflight_disk_check(config, planned_minutes=planned_minutes)
    return result.to_dict()


@router.get("/api/recording/status", response_model=RecordingStatusResponse)
def recording_status():
    """Get current recording state including live audio level."""
    engine = _current_recording.get("engine")
    actual_state = _current_recording["state"]

    # If we think we're recording, verify the engine agrees
    if actual_state == "recording" and engine and not engine.is_recording():
        actual_state = "idle"

    elapsed = None
    audio_level = 0.0
    if actual_state == "recording" and _current_recording["start_time"]:
        elapsed = time.time() - _current_recording["start_time"]
        if engine and hasattr(engine, "get_audio_level"):
            audio_level = engine.get_audio_level()

    return RecordingStatusResponse(
        state=actual_state,
        meeting_id=_current_recording["meeting_id"],
        elapsed_seconds=round(elapsed, 1) if elapsed else None,
        audio_level=round(audio_level, 3),
    )


@router.get("/api/pipelines", response_model=list[PipelineJobStatus])
def list_pipelines(session: Annotated[Session, Depends(get_db_session)]):
    """Meetings that are waiting, running, retrying, failed or just finished."""
    from meeting_minutes.api.job_view import pipeline_jobs_view

    return pipeline_jobs_view(session, _pipeline_jobs)


@router.get("/api/languages")
def list_languages():
    """List supported transcription languages."""
    return [
        {"code": "auto", "name": "Auto-detect"},
        {"code": "en", "name": "English"},
        {"code": "nl", "name": "Dutch"},
        {"code": "fr", "name": "French"},
        {"code": "de", "name": "German"},
        {"code": "es", "name": "Spanish"},
        {"code": "it", "name": "Italian"},
        {"code": "pt", "name": "Portuguese"},
        {"code": "ja", "name": "Japanese"},
        {"code": "zh", "name": "Chinese"},
        {"code": "ko", "name": "Korean"},
        {"code": "ru", "name": "Russian"},
        {"code": "ar", "name": "Arabic"},
        {"code": "hi", "name": "Hindi"},
        {"code": "sv", "name": "Swedish"},
        {"code": "da", "name": "Danish"},
        {"code": "no", "name": "Norwegian"},
        {"code": "fi", "name": "Finnish"},
        {"code": "pl", "name": "Polish"},
        {"code": "tr", "name": "Turkish"},
        {"code": "uk", "name": "Ukrainian"},
        {"code": "cs", "name": "Czech"},
        {"code": "el", "name": "Greek"},
        {"code": "he", "name": "Hebrew"},
        {"code": "th", "name": "Thai"},
        {"code": "vi", "name": "Vietnamese"},
        {"code": "id", "name": "Indonesian"},
    ]


@router.get("/api/auto-detect-device")
def auto_detect_device():
    """Auto-detect the best capture device for meeting recording."""
    from meeting_minutes.system1.capture import auto_select_capture_device
    # auto_select_capture_device opens short probe streams to each candidate
    # device; serialize with list_audio_devices so the probe can't race with
    # a PortAudio _terminate()/_initialize() refresh (same race as start).
    with _audio_lock:
        device = auto_select_capture_device()
    return {"device": device, "auto": True}


@router.get("/api/audio-devices", response_model=list[AudioDeviceResponse])
def list_audio_devices(refresh: bool = False):
    """List all available audio devices (input, output, and bidirectional).

    By default this just enumerates what PortAudio already knows about —
    cheap and safe to call while a recording is active.

    Pass ``?refresh=true`` (wired to the UI's Refresh button) to force a
    full PortAudio ``_terminate() + _initialize()`` cycle; that picks up
    newly-plugged Bluetooth/USB devices (AirPods, headsets, etc.) that
    weren't present at startup.

    Why this is opt-in: the UI polls this endpoint every 3 s while idle so
    the device dropdown stays fresh. Previously every poll forced a
    re-scan, which:
      - corrupted PortAudio state if a recording stream was mid-open
        (PR #16), and
      - silently killed the live stream when the state check raced with
        start_recording (PR #17).
    Gating the re-scan behind an explicit flag removes both races entirely
    for the hot path.
    """
    try:
        import sounddevice as sd

        if refresh:
            # Hard-reset PortAudio — but ONLY when not recording.
            # Calling _terminate() during an active stream crashes PortAudio
            # or silently kills the stream so the FLAC ends up empty.
            # The state check must be INSIDE _audio_lock to avoid racing
            # with start_recording flipping state.
            with _audio_lock:
                if _current_recording["state"] != "recording":
                    sd._terminate()
                    sd._initialize()

        devices = sd.query_devices()
        result = []
        for i, d in enumerate(devices):
            inp = d["max_input_channels"]
            out = d["max_output_channels"]
            if inp == 0 and out == 0:
                continue
            if inp > 0 and out > 0:
                dev_type = "input/output"
            elif inp > 0:
                dev_type = "input"
            else:
                dev_type = "output"
            result.append(
                AudioDeviceResponse(
                    index=i,
                    name=d["name"],
                    max_input_channels=inp,
                    max_output_channels=out,
                    default_sample_rate=d["default_samplerate"],
                    type=dev_type,
                )
            )
        return result
    except Exception as exc:
        # sounddevice may not be available in all environments
        logger.warning("Failed to list audio devices: %s", exc)
        return []
