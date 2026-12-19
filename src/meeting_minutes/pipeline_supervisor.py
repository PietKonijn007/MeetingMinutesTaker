"""Runs queued meetings one at a time and recovers interrupted ones.

Lives inside the API server. Each check is a few small queries on
``pipeline_jobs``; between checks the loop only compares clocks, so an idle
supervisor costs next to nothing. See ``pipeline_jobs.py`` for the rules.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Awaitable, Callable

from sqlalchemy.orm import Session

from meeting_minutes import pipeline_jobs as jobs
from meeting_minutes.config import AppConfig
from meeting_minutes.pipeline_jobs import JobStatus
from meeting_minutes.pipeline_state import Stage, get_stages, reset_interrupted
from meeting_minutes.system3.db import PipelineJobORM

logger = logging.getLogger("meeting_minutes.pipeline")

POLL_SECONDS = 15
# Wall clock running this far ahead of the monotonic clock means we slept.
WAKE_JUMP_SECONDS = 30
# After waking, other processes need a moment to renew their heartbeats.
WAKE_GRACE_SECONDS = 60

# (meeting_id, from_stage, is_first_run, config)
Runner = Callable[[str, "Stage | None", bool, AppConfig], Awaitable[None]]


@dataclass
class _NextJob:
    meeting_id: str
    from_stage: Stage | None
    first_run: bool


class PipelineSupervisor:
    def __init__(
        self,
        session_factory: Callable[[], Session],
        load_config: Callable[[], AppConfig],
        runner: Runner,
        active_recording: Callable[[], str | None] = lambda: None,
        poll_seconds: float = POLL_SECONDS,
    ) -> None:
        self._factory = session_factory
        self._load_config = load_config
        self._runner = runner
        self._active_recording = active_recording
        self._poll = poll_seconds
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake = asyncio.Event()
        self._main: asyncio.Task | None = None
        self._job: asyncio.Task | None = None
        self._stall_reported: set[str] = set()
        self._grace_until = 0.0
        self._last_wake: datetime | None = None
        self._next_scan = 0.0

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._main = asyncio.create_task(self._run(), name="pipeline-supervisor")

    async def stop(self) -> None:
        """Stop, handing any running job back to the queue for next time."""
        for task in (self._main, self._job):
            if task is not None and not task.done():
                task.cancel()
                await asyncio.wait({task}, timeout=10)

    def wake(self) -> None:
        """Check for work now. Safe to call from any thread."""
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._wake.set)

    # -- loop --------------------------------------------------------------

    async def _run(self) -> None:
        wall, mono = time.time(), time.monotonic()
        while True:
            # time.monotonic() stands still while the machine sleeps.
            slept = (time.time() - wall) - (time.monotonic() - mono)
            wall, mono = time.time(), time.monotonic()
            if slept > WAKE_JUMP_SECONDS:
                logger.info("Woke after ~%.0fs asleep — checking unfinished meetings", slept)
                self._grace_until = mono + WAKE_GRACE_SECONDS
                self._last_wake = jobs._now()
                self._next_scan = 0.0

            if self._wake.is_set() or mono >= self._next_scan:
                self._wake.clear()
                try:
                    await self.check()
                except Exception:  # noqa: BLE001 - the supervisor must survive
                    logger.exception("Pipeline check failed; will try again")
                    self._next_scan = time.monotonic() + 60
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self._poll)
            except asyncio.TimeoutError:
                pass

    async def check(self) -> None:
        """One pass: recover, report stuck jobs, start the next one."""
        config = self._load_config()
        busy = self._job is not None and not self._job.done()
        job, delay = await asyncio.to_thread(self._scan, config, busy)
        self._next_scan = time.monotonic() + delay
        if job is not None:
            self._job = asyncio.create_task(self._execute(job, config))
            self._job.add_done_callback(lambda _t: self._wake.set())

    async def _execute(self, job: _NextJob, config: AppConfig) -> None:
        try:
            await self._runner(job.meeting_id, job.from_stage, job.first_run, config)
        except jobs.JobBusyError as exc:
            logger.info("%s", exc)
        except Exception as exc:  # noqa: BLE001 - outcome is on the job row
            logger.error("Pipeline run failed for %s: %s", job.meeting_id, exc)
        await asyncio.to_thread(self._postpone_if_untouched, job.meeting_id)

    def _postpone_if_untouched(self, meeting_id: str) -> None:
        """A run normally records its outcome. If it ended before it could even
        claim the job, wait a little instead of starting it again nonstop."""
        with self._factory() as session:
            job = jobs.get_job(session, meeting_id)
            due = jobs.as_utc(job.next_attempt_at) if job is not None else None
            if job is None or job.status not in (
                JobStatus.QUEUED.value, JobStatus.RETRY_WAIT.value
            ) or (due is not None and due > jobs._now()):
                return
            job.next_attempt_at = jobs._now() + timedelta(minutes=1)
            session.commit()

    def _scan(self, config: AppConfig, busy: bool) -> tuple[_NextJob | None, float]:
        """Database half of a check; runs in a worker thread."""
        cfg = config.pipeline
        recording = self._active_recording()
        with self._factory() as session:
            for meeting_id, status in jobs.recover_dead_jobs(
                session,
                cfg.retry_delays_minutes,
                trust_heartbeat=time.monotonic() >= self._grace_until,
            ):
                logger.warning("Recovered interrupted meeting %s → %s", meeting_id, status.value)
                if status == JobStatus.FAILED:
                    self._notify_gave_up(config, session, meeting_id)

            live = {
                row[0]
                for row in session.query(PipelineJobORM.meeting_id).filter_by(
                    status=JobStatus.RUNNING.value
                )
            }
            reset_interrupted(session, exclude=live)
            self._recover_recordings(config, session, recording)
            adopted = jobs.adopt_orphans(
                session,
                Path(config.data_dir).expanduser(),
                cfg.adopt_unfinished_days,
                exclude=recording,
            )
            if adopted:
                logger.info("Queued %d unfinished meeting(s): %s", len(adopted), ", ".join(adopted))

            self._report_stalls(config, session)

            chosen = None
            if not busy and not jobs.other_job_running(session):
                # Retries are heavy and can wait; don't compete with a recording.
                row = jobs.next_due(session, allow_retries=recording is None)
                if row is not None:
                    from_stage = Stage(row.from_stage) if row.from_stage else None
                    if from_stage is None and row.attempts:
                        jobs.settle_existing_minutes(session, row)
                    chosen = _NextJob(
                        row.meeting_id, from_stage, not get_stages(session, row.meeting_id)
                    )
            return chosen, self._delay(config, session, recording is not None)

    @staticmethod
    def _recover_recordings(config: AppConfig, session: Session, recording: str | None) -> None:
        """Save and queue recordings that were cut off by a crash."""
        from meeting_minutes.notifications import notify_recording
        from meeting_minutes.system1.safety_copy import recover_interrupted
        from meeting_minutes.system3.db import MeetingORM

        for found in recover_interrupted(
            Path(config.data_dir).expanduser() / "recordings",
            config.pipeline.adopt_unfinished_days,
            exclude=recording,
        ):
            if session.get(MeetingORM, found.meeting_id) is None:
                session.add(MeetingORM(
                    meeting_id=found.meeting_id, status="recording", created_at=found.started_at
                ))
                session.commit()
            jobs.enqueue(session, found.meeting_id)
            minutes = max(1, round(found.seconds / 60))
            logger.warning(
                "Recovered an interrupted recording: %s (%d min)", found.meeting_id, minutes
            )
            notify_recording(
                found.meeting_id, "Recording recovered",
                f"{minutes} min of an interrupted recording was saved and is being processed.",
                config=config.notifications,
            )

    @staticmethod
    def _delay(config: AppConfig, session: Session, recording: bool) -> float:
        """Seconds until the next check: sooner while work is unfinished."""
        pending = session.query(PipelineJobORM.next_attempt_at).filter(
            PipelineJobORM.status.in_([
                JobStatus.QUEUED.value, JobStatus.RUNNING.value, JobStatus.RETRY_WAIT.value,
            ])
        ).all()
        if not pending:
            return config.pipeline.supervisor_idle_interval_seconds
        delay = float(config.pipeline.supervisor_interval_seconds)
        if not recording:
            now = jobs._now()
            for (due,) in pending:
                if due is not None and jobs.as_utc(due) > now:
                    delay = min(delay, (jobs.as_utc(due) - now).total_seconds())
        return max(delay, 1.0)

    # -- notifications -----------------------------------------------------

    def _report_stalls(self, config: AppConfig, session: Session) -> None:
        """Tell the user once per run about a job that stopped progressing.

        A hung transcription is stopped by its parent process and retried. This
        covers the rest: work inside this process that can't be interrupted, so
        the fix is a restart, after which the job resumes by itself.
        """
        if time.monotonic() < self._grace_until:
            return
        now = jobs._now()
        for job in session.query(PipelineJobORM).filter_by(status=JobStatus.RUNNING.value):
            since = jobs.as_utc(job.progress_at)
            if since is not None and self._last_wake is not None:
                since = max(since, self._last_wake)  # time asleep doesn't count
            limit = timedelta(seconds=job.stall_after_seconds or jobs.DEFAULT_STALL_SECONDS)
            if since is None or now - since <= limit or job.owner in self._stall_reported:
                continue
            self._stall_reported.add(job.owner)
            minutes = int((now - since).total_seconds() // 60)
            logger.error(
                "Meeting %s has made no progress for %d min (last: %s). "
                "Restart the server to resume it.",
                job.meeting_id, minutes, job.progress_note or "stage started",
            )
            from meeting_minutes.notifications import notify_pipeline_stalled

            notify_pipeline_stalled(
                job.meeting_id, _title(session, job.meeting_id), minutes,
                config=config.notifications,
            )

    @staticmethod
    def _notify_gave_up(config: AppConfig, session: Session, meeting_id: str) -> None:
        from meeting_minutes.notifications import notify_pipeline_failed

        job = jobs.get_job(session, meeting_id)
        notify_pipeline_failed(
            meeting_id,
            _title(session, meeting_id),
            stage=job.attempt_stage or "pipeline",
            error=f"{job.last_error} {job.attempts} times",
            config=config.notifications,
        )


def _title(session: Session, meeting_id: str) -> str:
    from meeting_minutes.system3.db import MeetingORM

    meeting = session.get(MeetingORM, meeting_id)
    return (meeting.title if meeting else None) or f"Meeting {meeting_id[:8]}"


# The server's supervisor, so request handlers can wake it after queueing work.
_active: PipelineSupervisor | None = None


def set_active(supervisor: PipelineSupervisor | None) -> None:
    global _active
    _active = supervisor


def wake_active() -> None:
    if _active is not None:
        _active.wake()
