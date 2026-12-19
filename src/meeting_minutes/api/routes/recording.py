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


@router.post("/api/recording/stop")
async def stop_recording(
    config: Annotated[AppConfig, Depends(get_config)],
    session: Annotated[Session, Depends(get_db_session)],
    body: RecordingStopRequest = RecordingStopRequest(),
):
    """Stop recording and trigger the pipeline. Optionally include notes and speaker names."""
    if _current_recording["state"] != "recording":
        raise HTTPException(status_code=409, detail="Not currently recording")

    engine = _current_recording["engine"]
    if engine is None:
        raise HTTPException(status_code=500, detail="Recording engine not available")

    meeting_id = _current_recording["meeting_id"]

    try:
        # Run stop (which writes the FLAC file) in a thread to avoid blocking
        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(None, engine.stop)
    except Exception as exc:
        _current_recording["state"] = "idle"
        _current_recording["engine"] = None
        raise HTTPException(status_code=500, detail=f"Failed to stop recording: {exc}")

    # Reset recording state immediately so a new recording can start
    _current_recording["state"] = "idle"
    _current_recording["meeting_id"] = None
    _current_recording["start_time"] = None
    _current_recording["engine"] = None
    _current_recording["language"] = None

    # Clean up state file
    clear_recording_state()

    # Save user notes, speaker names, instructions, and meeting-type override
    # alongside the recording. Any of these fields being populated triggers a
    # notes-file write; the pipeline later reads this file to enhance the
    # transcript and to apply the user's template override (if any).
    user_meeting_type = (body.meeting_type or "").strip() or None
    user_title = (body.title or "").strip() or None
    stop_language = (body.language or "").strip() or None
    if (
        body.notes or body.speakers or body.instructions
        or user_meeting_type or user_title or stop_language
    ):
        from meeting_minutes.language import normalize_language, update_sidecar

        data_dir = Path(config.data_dir).expanduser()
        # Merge into the existing sidecar: it already holds the language chosen
        # at start, and overwriting it would silently drop that choice.
        notes_data = {}
        if body.notes:
            notes_data["notes"] = body.notes
        if body.speakers:
            notes_data["speakers"] = [s.strip() for s in body.speakers.split(",") if s.strip()]
            # Diarization speaker-count hint (see DiarizationConfig.kwargs_from_sidecar).
            # Only persisted when actual names were typed — otherwise there's
            # nothing to anchor the count to.
            if body.speakers_complete is not None:
                notes_data["speakers_complete"] = bool(body.speakers_complete)
        if body.instructions:
            notes_data["instructions"] = body.instructions
        if user_meeting_type:
            notes_data["meeting_type"] = user_meeting_type
        if user_title:
            notes_data["title"] = user_title
        if stop_language:
            # Lets the user correct the language at stop time ("auto" clears it).
            notes_data["language"] = normalize_language(stop_language)
        update_sidecar(data_dir, meeting_id, **notes_data)
        logger.info(
            "Saved user notes for meeting %s (%d chars, %d speakers, type=%s, title=%s, language=%s)",
            meeting_id,
            len(body.notes or ""),
            len(notes_data.get("speakers", [])),
            user_meeting_type or "auto",
            user_title or "auto",
            stop_language or "unchanged",
        )

    queue_pipeline(session, meeting_id)

    return {
        "status": "processing",
        "meeting_id": meeting_id,
        "audio_file": result.audio_file,
        "duration_seconds": result.duration_seconds,
    }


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
    if _current_recording["state"] != "recording":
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
    try:
        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(None, engine.stop)
        audio_file_path = result.audio_file
    except Exception as exc:
        logger.warning("engine.stop() failed during cancel for %s: %s", meeting_id, exc)
    finally:
        _current_recording["state"] = "idle"
        _current_recording["meeting_id"] = None
        _current_recording["start_time"] = None
        _current_recording["engine"] = None
        _current_recording["language"] = None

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
    audio_dir = data_dir / "audio"
    autosave_file = audio_dir / f"{meeting_id}_autosave.flac"
    try:
        if autosave_file.exists():
            autosave_file.unlink()
            deleted.append(autosave_file.name)
    except Exception as exc:
        logger.warning("Failed to delete autosave %s: %s", autosave_file, exc)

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
def list_pipelines():
    """Return all active/recent pipeline jobs."""
    now = time.time()
    result = []
    for mid, job in _pipeline_jobs.items():
        result.append(
            PipelineJobStatus(
                meeting_id=mid,
                step=job["step"],
                progress=job["progress"],
                error=job.get("error"),
                started_at=job["started_at"],
                elapsed_seconds=round(now - job["started_at"], 1),
            )
        )
    return result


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
