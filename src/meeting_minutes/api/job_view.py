"""What the web UI shows about meetings being processed.

Built from the saved jobs, so it survives a server restart. The in-memory
``_pipeline_jobs`` only adds meetings that finished a moment ago.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from meeting_minutes.pipeline_jobs import JobStatus, as_utc, unfinished_stage
from meeting_minutes.pipeline_state import Stage
from meeting_minutes.system3.db import MeetingORM, PipelineJobORM, PipelineStageORM

SHOW_FAILED_DAYS = 7

_STEPS = {
    Stage.TRANSCRIBE: "transcribing",
    Stage.DIARIZE: "transcribing",
    Stage.GENERATE: "generating",
    Stage.INGEST: "indexing",
    Stage.EMBED: "indexing",
    Stage.EXPORT: "indexing",
}


def pipeline_jobs_view(session: Session, recent: dict[str, dict]) -> list[dict]:
    now = datetime.now(timezone.utc)
    rows = (
        session.query(PipelineJobORM)
        .filter(PipelineJobORM.status != JobStatus.SUCCEEDED.value)
        .order_by(PipelineJobORM.queued_at)
        .all()
    )
    view: list[dict] = []
    shown: set[str] = set()
    for job in rows:
        updated = as_utc(job.updated_at)
        if job.status == JobStatus.FAILED.value and now - updated > timedelta(days=SHOW_FAILED_DAYS):
            continue
        stage = unfinished_stage(session, job.meeting_id)
        started = as_utc(job.queued_at)
        detail = None
        if job.status == JobStatus.RUNNING.value:
            stage_row = session.get(PipelineStageORM, (job.meeting_id, stage.value)) if stage else None
            started = as_utc(stage_row.started_at if stage_row else None) or updated
            if stage in (Stage.TRANSCRIBE, Stage.DIARIZE) and job.progress_note not in (
                None, Stage.TRANSCRIBE.value, Stage.DIARIZE.value,
            ):
                detail = job.progress_note
        due = as_utc(job.next_attempt_at)
        view.append({
            "meeting_id": job.meeting_id,
            "title": _title(session, job.meeting_id),
            "status": job.status,
            "step": _STEPS.get(stage, "indexing"),
            "progress": 0.0,
            "detail": detail,
            "error": job.last_error if job.status != JobStatus.RUNNING.value else None,
            "attempts": job.attempts or 0,
            "next_attempt_at": due.isoformat() if due else None,
            "started_at": started.timestamp(),
            "elapsed_seconds": round(max(0.0, (now - started).total_seconds()), 1),
        })
        shown.add(job.meeting_id)

    for meeting_id, job in list(recent.items()):
        if job["step"] != "done" or meeting_id in shown:
            continue
        view.append({
            "meeting_id": meeting_id,
            "title": _title(session, meeting_id),
            "status": JobStatus.SUCCEEDED.value,
            "step": "done",
            "progress": 1.0,
            "detail": None,
            "error": None,
            "attempts": 0,
            "next_attempt_at": None,
            "started_at": job["started_at"],
            "elapsed_seconds": round(
                (job.get("finished_at") or time.time()) - job["started_at"], 1
            ),
        })
    return view


def _title(session: Session, meeting_id: str) -> str | None:
    meeting = session.get(MeetingORM, meeting_id)
    return meeting.title if meeting else None
