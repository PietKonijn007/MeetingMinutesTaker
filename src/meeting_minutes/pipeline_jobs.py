"""Durable pipeline jobs: queue, lease, heartbeat and retry policy.

One ``pipeline_jobs`` row per meeting says whether its pipeline still has work
to do. ``pipeline_stages`` keeps recording *what* has been done; this table
records *who is doing it now* and *when to try again*, so unfinished work
survives a crash, a restart or a closed laptop.

Whoever runs a pipeline (server or CLI) holds a :class:`JobLease`. Claiming is
a single conditional UPDATE, so a meeting is never processed by two runners.
"""

from __future__ import annotations

import logging
import os
import re
import socket
import sys
import threading
import uuid
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Callable

from sqlalchemy import or_, update
from sqlalchemy.orm import Session

from meeting_minutes.pipeline_state import Stage, Status, get_stages, mark_succeeded
from meeting_minutes.system3.db import MeetingORM, MinutesORM, PipelineJobORM, PipelineStageORM

logger = logging.getLogger("meeting_minutes.pipeline")

HEARTBEAT_SECONDS = 15
# A lease whose owner we cannot check directly is dead after this long.
LEASE_STALE_SECONDS = 300
# Stages without measurable progress (LLM call, diarization) get a time budget.
DEFAULT_STALL_SECONDS = 60 * 60

# Without these the meeting has no minutes. Embed/export are best-effort.
CORE_STAGES = (Stage.TRANSCRIBE, Stage.DIARIZE, Stage.GENERATE, Stage.INGEST)
BEST_EFFORT_STAGES = (Stage.EMBED, Stage.EXPORT)


class JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    RETRY_WAIT = "retry_wait"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class JobBusyError(RuntimeError):
    """Another live process is already working on this meeting."""


class JobLeaseLostError(RuntimeError):
    """This runner no longer owns the job (meeting deleted or taken over)."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(value: datetime | None) -> datetime | None:
    """SQLite hands back naive datetimes; ours are always UTC."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


# ---------------------------------------------------------------------------
# Error classification
# ---------------------------------------------------------------------------

_PERMANENT_TEXT = re.compile(
    r"environment variable not set|not installed|authentication_error|"
    r"(invalid|incorrect) (x-)?api[- ]key|error code: 40[13]|credit balance|"
    r"permission denied|encryption key",
    re.IGNORECASE,
)
_BOTH_PROVIDERS = re.compile(r"Primary: (.*); Fallback: (.*)", re.DOTALL)


def is_permanent_error(exc: BaseException) -> bool:
    """True when retrying cannot help until the user changes something."""
    from meeting_minutes.system2.llm_client import ContextWindowExceededError

    if isinstance(
        exc, (FileNotFoundError, PermissionError, ImportError, ContextWindowExceededError)
    ):
        return True
    text = str(exc)
    both = _BOTH_PROVIDERS.search(text)
    if both:
        # Either provider recovering is enough. In particular, an outage of the
        # primary plus an unconfigured fallback is temporary.
        return all(_PERMANENT_TEXT.search(part) for part in both.groups())
    return bool(_PERMANENT_TEXT.search(text))


# ---------------------------------------------------------------------------
# Owner identity and liveness
# ---------------------------------------------------------------------------


def _new_owner() -> str:
    return f"{socket.gethostname()}|{os.getpid()}|{uuid.uuid4().hex}"


def _owner_process_gone(owner: str | None) -> bool:
    """True only when we are *sure* the owning process has exited."""
    if not owner:
        return True
    host, _, rest = owner.partition("|")
    pid_text, _, _ = rest.partition("|")
    # os.kill(pid, 0) terminates the process on Windows; rely on heartbeats.
    if sys.platform == "win32" or host != socket.gethostname() or not pid_text.isdigit():
        return False
    try:
        os.kill(int(pid_text), 0)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    return False


def _lease_is_dead(job: PipelineJobORM, now: datetime, trust_heartbeat: bool = True) -> bool:
    if _owner_process_gone(job.owner):
        return True
    if not trust_heartbeat:
        return False
    beat = as_utc(job.heartbeat_at)
    return beat is None or now - beat > timedelta(seconds=LEASE_STALE_SECONDS)


# ---------------------------------------------------------------------------
# Queue operations
# ---------------------------------------------------------------------------


def get_job(session: Session, meeting_id: str) -> PipelineJobORM | None:
    return session.get(PipelineJobORM, meeting_id, populate_existing=True)


def enqueue(
    session: Session, meeting_id: str, from_stage: Stage | None = None
) -> PipelineJobORM:
    """Save a meeting as waiting to be processed, with a fresh retry budget."""
    now = _now()
    job = get_job(session, meeting_id)
    if job is None:
        job = PipelineJobORM(meeting_id=meeting_id)
        session.add(job)
    elif job.status == JobStatus.RUNNING.value and not _lease_is_dead(job, now):
        raise JobBusyError(f"Meeting {meeting_id} is already being processed")
    job.status = JobStatus.QUEUED.value
    job.from_stage = from_stage.value if from_stage else None
    job.owner = None
    job.heartbeat_at = None
    job.attempts = 0
    job.attempt_stage = None
    job.next_attempt_at = None
    job.last_error = None
    job.queued_at = now
    job.updated_at = now
    session.commit()
    return job


def unfinished_stage(session: Session, meeting_id: str) -> Stage | None:
    """First stage after capture that is neither succeeded nor skipped."""
    states = {s.stage: s.status for s in get_stages(session, meeting_id)}
    for stage in CORE_STAGES + BEST_EFFORT_STAGES:
        if states.get(stage) not in (Status.SUCCEEDED, Status.SKIPPED):
            return stage
    return None


def _mark_stages_interrupted(session: Session, meeting_id: str) -> None:
    now = _now()
    session.query(PipelineStageORM).filter_by(
        meeting_id=meeting_id, status=Status.RUNNING.value
    ).update({
        "status": Status.FAILED.value,
        "last_error": "interrupted",
        "last_error_at": now,
        "finished_at": now,
    })


def _record_failure(
    session: Session,
    job: PipelineJobORM,
    stage: Stage,
    error: str,
    *,
    permanent: bool,
    retry_delays_minutes: list[float],
) -> JobStatus:
    """Schedule the next attempt, or give up. Budget is per stage."""
    now = _now()
    if job.attempt_stage != stage.value:
        job.attempt_stage = stage.value
        job.attempts = 0
    job.attempts = (job.attempts or 0) + 1
    job.owner = None
    job.heartbeat_at = None
    job.last_error = error[:2000]
    job.updated_at = now

    if not permanent and job.attempts <= len(retry_delays_minutes):
        job.status = JobStatus.RETRY_WAIT.value
        job.next_attempt_at = now + timedelta(
            minutes=retry_delays_minutes[job.attempts - 1]
        )
    else:
        job.next_attempt_at = None
        # The minutes exist once the core stages are done; a missing search
        # index or vault copy must not be reported as a failed meeting.
        job.status = (
            JobStatus.SUCCEEDED if stage in BEST_EFFORT_STAGES else JobStatus.FAILED
        ).value
    return JobStatus(job.status)


def recover_dead_jobs(
    session: Session,
    retry_delays_minutes: list[float],
    trust_heartbeat: bool = True,
) -> list[tuple[str, JobStatus]]:
    """Reschedule running jobs whose owner died. Counts as a failed attempt, so
    a meeting that crashes the server every time is eventually given up on."""
    now = _now()
    recovered: list[tuple[str, JobStatus]] = []
    running = session.query(PipelineJobORM).filter_by(status=JobStatus.RUNNING.value).all()
    for job in running:
        if not _lease_is_dead(job, now, trust_heartbeat):
            continue
        stage = unfinished_stage(session, job.meeting_id)
        if stage is None:
            job.status = JobStatus.SUCCEEDED.value
            job.owner = None
            continue
        _mark_stages_interrupted(session, job.meeting_id)
        status = _record_failure(
            session, job, stage, "interrupted",
            permanent=False, retry_delays_minutes=retry_delays_minutes,
        )
        if status == JobStatus.RETRY_WAIT and job.attempts == 1:
            # Nothing is wrong with the meeting itself: resume right away.
            job.next_attempt_at = now
        recovered.append((job.meeting_id, status))
    session.commit()
    return recovered


def adopt_orphans(
    session: Session,
    data_dir: Path,
    max_age_days: int,
    exclude: str | None = None,
) -> list[str]:
    """Queue recent meetings that were left unfinished without a job row.

    Covers work interrupted before this table existed and a crash between
    writing the audio and saving the job. Meetings that already have minutes
    are left alone, so reviewed action items are never regenerated.
    """
    if max_age_days <= 0:
        return []
    cutoff = _now() - timedelta(days=max_age_days)
    has_job = session.query(PipelineJobORM.meeting_id)
    has_minutes = session.query(MinutesORM.meeting_id)

    interrupted = (
        session.query(PipelineStageORM.meeting_id)
        .filter(
            PipelineStageORM.status == Status.FAILED.value,
            PipelineStageORM.last_error.like("%interrupted%"),
            PipelineStageORM.stage.in_([s.value for s in CORE_STAGES]),
            PipelineStageORM.started_at >= cutoff,
            PipelineStageORM.meeting_id.notin_(has_job),
            PipelineStageORM.meeting_id.notin_(has_minutes),
        )
    )
    has_stages = session.query(PipelineStageORM.meeting_id)
    never_started = (
        session.query(MeetingORM.meeting_id)
        .filter(
            MeetingORM.status == "recording",
            MeetingORM.created_at >= cutoff,
            MeetingORM.meeting_id.notin_(has_job),
            MeetingORM.meeting_id.notin_(has_minutes),
            MeetingORM.meeting_id.notin_(has_stages),
        )
    )
    def has(folder: str, name: str) -> bool:
        return (data_dir / folder / name).exists()

    # Without source files (e.g. a deleted meeting) there is nothing to finish.
    candidates = {
        mid for (mid,) in interrupted
        if has("recordings", f"{mid}.flac") or has("transcripts", f"{mid}.json")
    } | {
        # The final FLAC only appears once the recording was stopped cleanly.
        mid for (mid,) in never_started if has("recordings", f"{mid}.flac")
    }
    candidates.discard(exclude)  # type: ignore[arg-type]
    for meeting_id in sorted(candidates):
        enqueue(session, meeting_id)
    return sorted(candidates)


def other_job_running(session: Session) -> bool:
    return (
        session.query(PipelineJobORM.meeting_id)
        .filter_by(status=JobStatus.RUNNING.value)
        .first()
        is not None
    )


def next_due(session: Session, allow_retries: bool = True) -> PipelineJobORM | None:
    """Next job to run. First attempts go before retries."""
    query = session.query(PipelineJobORM).filter(
        PipelineJobORM.status.in_([JobStatus.QUEUED.value, JobStatus.RETRY_WAIT.value]),
        or_(PipelineJobORM.next_attempt_at.is_(None), PipelineJobORM.next_attempt_at <= _now()),
    )
    if not allow_retries:
        query = query.filter(PipelineJobORM.status == JobStatus.QUEUED.value)
    return query.order_by(PipelineJobORM.attempts, PipelineJobORM.queued_at).first()


def settle_existing_minutes(session: Session, job: PipelineJobORM) -> bool:
    """Don't regenerate minutes that appeared since the job was queued.

    If the user regenerated by hand while a retry was pending, running the
    generate stage again would throw away their reviewed action items.
    """
    minutes = session.get(MinutesORM, job.meeting_id)
    generated = as_utc(minutes.generated_at) if minutes else None
    if generated is None or generated < as_utc(job.queued_at):
        return False
    for stage in CORE_STAGES:
        mark_succeeded(session, job.meeting_id, stage)
    return True


# ---------------------------------------------------------------------------
# Lease
# ---------------------------------------------------------------------------


class JobLease:
    """Exclusive right to process one meeting, kept alive by a heartbeat."""

    def __init__(
        self,
        session_factory: Callable[[], Session],
        meeting_id: str,
        retry_delays_minutes: list[float],
        heartbeat_seconds: float = HEARTBEAT_SECONDS,
    ) -> None:
        self._factory = session_factory
        self.meeting_id = meeting_id
        self.owner = _new_owner()
        self._delays = retry_delays_minutes
        self._interval = heartbeat_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._progress: tuple[str, datetime, int] | None = None

    def acquire(self) -> None:
        now = _now()
        with self._factory() as session:
            job = get_job(session, self.meeting_id)
            if job is None:
                enqueue(session, self.meeting_id)
                job = get_job(session, self.meeting_id)
            if job.status in (JobStatus.FAILED.value, JobStatus.SUCCEEDED.value):
                # Only a manual resume claims a finished job: start counting anew.
                job.attempts = 0
                session.flush()
            claimable = PipelineJobORM.status != JobStatus.RUNNING.value
            if job.status == JobStatus.RUNNING.value and _lease_is_dead(job, now):
                claimable = PipelineJobORM.owner == job.owner
            claimed = session.execute(
                update(PipelineJobORM)
                .where(PipelineJobORM.meeting_id == self.meeting_id, claimable)
                .values(
                    status=JobStatus.RUNNING.value,
                    owner=self.owner,
                    heartbeat_at=now,
                    progress_at=now,
                    progress_note=None,
                    stall_after_seconds=DEFAULT_STALL_SECONDS,
                    next_attempt_at=None,
                    from_stage=None,
                    updated_at=now,
                )
                .execution_options(synchronize_session=False)
            ).rowcount
            session.commit()
        if claimed != 1:
            raise JobBusyError(f"Meeting {self.meeting_id} is already being processed")
        self._thread = threading.Thread(
            target=self._beat, name=f"lease-{self.meeting_id[:8]}", daemon=True
        )
        self._thread.start()

    def _beat(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                if not self._write_heartbeat():
                    return
            except Exception as exc:  # noqa: BLE001 - e.g. database locked
                logger.warning("Heartbeat failed for %s: %s", self.meeting_id, exc)

    def _write_heartbeat(self) -> bool:
        values: dict = {"heartbeat_at": _now()}
        with self._lock:
            if self._progress:
                note, at, stall_after = self._progress
                values.update(
                    progress_note=note, progress_at=at, stall_after_seconds=stall_after
                )
                self._progress = None
        with self._factory() as session:
            count = session.execute(
                update(PipelineJobORM)
                .where(
                    PipelineJobORM.meeting_id == self.meeting_id,
                    PipelineJobORM.owner == self.owner,
                )
                .values(**values)
                .execution_options(synchronize_session=False)
            ).rowcount
            session.commit()
        return count == 1

    def report_progress(self, note: str, stall_after_seconds: int = DEFAULT_STALL_SECONDS) -> None:
        """Note real progress. Cheap: saved with the next heartbeat."""
        with self._lock:
            self._progress = (note, _now(), stall_after_seconds)

    def ensure_owned(self) -> None:
        """Called before each stage so a lost lease stops us writing results."""
        if not self._write_heartbeat():
            raise JobLeaseLostError(f"No longer processing meeting {self.meeting_id}")

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)

    def _owned_job(self, session: Session) -> PipelineJobORM | None:
        job = get_job(session, self.meeting_id)
        return job if job is not None and job.owner == self.owner else None

    def finish(self, error: BaseException | None = None) -> JobStatus | None:
        """Record the outcome. Returns None when the lease was already lost."""
        self.stop()
        with self._factory() as session:
            job = self._owned_job(session)
            if job is None:
                return None
            stage = unfinished_stage(session, self.meeting_id)
            if error is not None:
                status = _record_failure(
                    session, job, stage or Stage.EXPORT, str(error) or type(error).__name__,
                    permanent=is_permanent_error(error), retry_delays_minutes=self._delays,
                )
            elif stage in BEST_EFFORT_STAGES:
                row = session.get(PipelineStageORM, (self.meeting_id, stage.value))
                message = (row.last_error if row else None) or "did not finish"
                status = _record_failure(
                    session, job, stage, f"{stage.value}: {message}",
                    permanent=False, retry_delays_minutes=self._delays,
                )
            else:
                status = JobStatus.SUCCEEDED
                job.status = status.value
                job.owner = None
                job.heartbeat_at = None
                job.last_error = None
                job.updated_at = _now()
            session.commit()
            return status

    def release(self) -> None:
        """Hand the job back unfinished (shutdown). Doesn't use up a retry."""
        self.stop()
        with self._factory() as session:
            job = self._owned_job(session)
            if job is None:
                return
            _mark_stages_interrupted(session, self.meeting_id)
            job.status = JobStatus.QUEUED.value
            job.owner = None
            job.heartbeat_at = None
            job.updated_at = _now()
            session.commit()
