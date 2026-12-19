"""Queue, lease, retry and supervisor behaviour (issue #68)."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from meeting_minutes import pipeline_jobs as jobs
from meeting_minutes import pipeline_supervisor as sup_mod
from meeting_minutes.config import AppConfig
from meeting_minutes.pipeline import PipelineOrchestrator
from meeting_minutes.pipeline_jobs import JobBusyError, JobLease, JobStatus
from meeting_minutes.pipeline_state import Stage, Status, get_stages, mark_failed, mark_running, mark_succeeded
from meeting_minutes.pipeline_supervisor import PipelineSupervisor
from meeting_minutes.system3.db import MeetingORM, MinutesORM, PipelineJobORM, get_session_factory

DELAYS = [1, 5, 15]
DEAD_OWNER = "other-host|1|x"


def ago(**kw):
    return datetime.now(timezone.utc) - timedelta(**kw)


@pytest.fixture
def config(tmp_path):
    cfg = AppConfig(data_dir=str(tmp_path))
    cfg.storage.sqlite_path = str(tmp_path / "m.db")
    cfg.backup.enabled = False
    cfg.notifications.enabled = False
    return cfg


@pytest.fixture
def factory(config):
    return get_session_factory(f"sqlite:///{config.storage.sqlite_path}")


def job(factory, mid="m1"):
    with factory() as s:
        return jobs.get_job(s, mid)


def edit(factory, mid="m1", **values):
    with factory() as s:
        s.query(PipelineJobORM).filter_by(meeting_id=mid).update(values)
        s.commit()


def queue(factory, mid="m1", **values):
    with factory() as s:
        jobs.enqueue(s, mid)
    if values:
        edit(factory, mid, **values)


def orchestrator(config, **overrides):
    o = PipelineOrchestrator(config)
    o.run_transcription = AsyncMock(return_value="t")
    o.run_generation = AsyncMock(return_value="g")
    o.run_ingestion = AsyncMock()
    o._embed_meeting = MagicMock()
    o._export_to_obsidian_from_file = MagicMock()
    o._notify_failed = MagicMock()
    o._notify_complete = MagicMock()
    for name, value in overrides.items():
        setattr(o, name, value)
    return o


def supervisor(factory, config, runner=None, recording=lambda: None):
    return PipelineSupervisor(
        factory, lambda: config, runner or AsyncMock(), active_recording=recording, poll_seconds=0.02
    )


# -- lease -------------------------------------------------------------------


def test_only_one_runner_can_hold_a_meeting(factory):
    first, second = JobLease(factory, "m1", DELAYS), JobLease(factory, "m1", DELAYS)
    first.acquire()
    with pytest.raises(JobBusyError):
        second.acquire()
    with factory() as s, pytest.raises(JobBusyError):
        jobs.enqueue(s, "m1")
    first.finish()
    second.acquire()
    second.finish()


def test_heartbeat_saves_progress(factory):
    lease = JobLease(factory, "m1", DELAYS, heartbeat_seconds=0.02)
    lease.acquire()
    lease.report_progress("transcribed 1:00 of 2:00", 600)
    time.sleep(0.2)
    row = job(factory)
    lease.stop()
    assert (row.progress_note, row.stall_after_seconds) == ("transcribed 1:00 of 2:00", 600)


async def test_deleting_the_meeting_stops_the_run(config, factory):
    async def delete_then_return(mid):
        with factory() as s:
            s.query(PipelineJobORM).delete()
            s.commit()
        return "t"

    o = orchestrator(config, run_transcription=delete_then_return)
    with pytest.raises(jobs.JobLeaseLostError):
        await o.run_full_pipeline("m1")
    o.run_generation.assert_not_called()
    assert job(factory) is None


# -- retry policy --------------------------------------------------------------


async def test_temporary_failure_is_retried_then_given_up(config, factory):
    o = orchestrator(config, run_generation=AsyncMock(side_effect=ConnectionError("offline")))
    with factory() as s:
        for stage in (Stage.TRANSCRIBE, Stage.DIARIZE):
            mark_succeeded(s, "m1", stage)
    for attempt, minutes in enumerate(DELAYS, start=1):
        with pytest.raises(ConnectionError):
            await o.resume_from("m1")
        row = job(factory)
        assert (row.status, row.attempts) == ("retry_wait", attempt)
        wait = jobs.as_utc(row.next_attempt_at) - datetime.now(timezone.utc)
        assert timedelta(minutes=minutes - 0.2) < wait <= timedelta(minutes=minutes)
        o._notify_failed.assert_not_called()
    with pytest.raises(ConnectionError):
        await o.resume_from("m1")
    assert job(factory).status == "failed"
    o._notify_failed.assert_called_once()
    o.run_transcription.assert_not_called()

    # Resuming by hand gets a fresh set of retries.
    with pytest.raises(ConnectionError):
        await o.resume_from("m1")
    assert (job(factory).status, job(factory).attempts) == ("retry_wait", 1)


async def test_permanent_failure_is_reported_at_once(config, factory):
    error = RuntimeError("ANTHROPIC_API_KEY environment variable not set")
    o = orchestrator(config, run_generation=AsyncMock(side_effect=error))
    with factory() as s:
        for stage in (Stage.TRANSCRIBE, Stage.DIARIZE):
            mark_succeeded(s, "m1", stage)
    with pytest.raises(RuntimeError):
        await o.resume_from("m1")
    assert job(factory).status == "failed"
    o._notify_failed.assert_called_once()


@pytest.mark.parametrize("primary,fallback,permanent", [
    ("Connection error.", "OPENAI_API_KEY environment variable not set", False),
    ("ANTHROPIC_API_KEY environment variable not set", "Request timed out.", False),
    ("ANTHROPIC_API_KEY environment variable not set",
     "OPENAI_API_KEY environment variable not set", True),
])
def test_one_provider_able_to_recover_means_temporary(primary, fallback, permanent):
    exc = RuntimeError(
        f"Both primary (a) and fallback (b) providers failed. Primary: {primary}; Fallback: {fallback}"
    )
    assert jobs.is_permanent_error(exc) is permanent


async def test_search_index_failure_never_fails_the_meeting(config, factory):
    config.pipeline.retry_delays_minutes = []
    o = orchestrator(config, _embed_meeting=MagicMock(side_effect=RuntimeError("no model")))
    await o.run_full_pipeline("m1")
    row = job(factory)
    assert row.status == "succeeded" and "no model" in row.last_error
    o._notify_failed.assert_not_called()


async def test_shutdown_requeues_without_using_a_retry(config, factory):
    async def hang(mid):
        await asyncio.sleep(60)

    task = asyncio.create_task(orchestrator(config, run_transcription=hang).run_full_pipeline("m1"))
    while not (job(factory) and job(factory).status == "running"):
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    row = job(factory)
    assert (row.status, row.attempts, row.owner) == ("queued", 0, None)


# -- recovery --------------------------------------------------------------------


def test_dead_job_resumes_now_then_backs_off_then_gives_up(factory):
    with factory() as s:
        mark_running(s, "m1", Stage.TRANSCRIBE)
    queue(factory)
    seen = []
    for _ in range(4):
        edit(factory, status="running", owner=DEAD_OWNER, heartbeat_at=ago(hours=1))
        with factory() as s:
            seen += jobs.recover_dead_jobs(s, DELAYS)
        if len(seen) == 1:
            with factory() as s:
                assert jobs.next_due(s).meeting_id == "m1"
                assert get_stages(s, "m1")[0].last_error == "interrupted"
    assert [status for _, status in seen] == [JobStatus.RETRY_WAIT] * 3 + [JobStatus.FAILED]


def test_live_job_is_left_alone(factory):
    lease = JobLease(factory, "m1", DELAYS)
    lease.acquire()
    with factory() as s:
        assert jobs.recover_dead_jobs(s, DELAYS) == []
    lease.finish()


def test_stale_heartbeat_is_tolerated_just_after_wake(factory):
    queue(factory, status="running", owner=DEAD_OWNER, heartbeat_at=ago(hours=8))
    with factory() as s:
        assert jobs.recover_dead_jobs(s, DELAYS, trust_heartbeat=False) == []
        assert len(jobs.recover_dead_jobs(s, DELAYS)) == 1


def test_adopts_recent_unfinished_meetings_only(factory, tmp_path):
    (tmp_path / "recordings").mkdir()

    def meeting(s, mid, audio=True, created=None):
        s.add(MeetingORM(meeting_id=mid, status="recording", created_at=created or ago(hours=1)))
        if audio:
            (tmp_path / "recordings" / f"{mid}.flac").touch()

    with factory() as s:
        for mid in ("never-started", "interrupted", "has-minutes", "recording-now"):
            meeting(s, mid)
        meeting(s, "old", created=ago(days=30))
        meeting(s, "no-audio", audio=False)
        s.add(MinutesORM(meeting_id="has-minutes"))
        s.commit()
        for mid in ("interrupted", "has-minutes", "deleted"):
            mark_running(s, mid, Stage.GENERATE)
            mark_failed(s, mid, Stage.GENERATE, "interrupted")
        adopted = jobs.adopt_orphans(s, tmp_path, 7, exclude="recording-now")
        assert adopted == ["interrupted", "never-started"]
        assert jobs.adopt_orphans(s, tmp_path, 7, exclude="recording-now") == []


def test_retry_does_not_regenerate_minutes_made_by_hand(factory, config):
    with factory() as s:
        mark_failed(s, "m1", Stage.GENERATE, "offline")
    queue(factory, status="retry_wait", attempts=1, next_attempt_at=ago(minutes=1), queued_at=ago(hours=1))
    with factory() as s:
        s.add(MinutesORM(meeting_id="m1", generated_at=ago(minutes=5)))
        s.commit()
    chosen, _ = supervisor(factory, config)._scan(config, busy=False)
    assert chosen.meeting_id == "m1" and not chosen.first_run
    with factory() as s:
        assert jobs.unfinished_stage(s, "m1") == Stage.EMBED


# -- supervisor -----------------------------------------------------------------


def test_retries_wait_for_the_recording_but_new_meetings_do_not(factory, config):
    queue(factory, "retry", status="retry_wait", attempts=1, next_attempt_at=ago(minutes=1))
    sup = supervisor(factory, config, recording=lambda: "live")
    assert sup._scan(config, busy=False)[0] is None
    queue(factory, "new")
    assert sup._scan(config, busy=False)[0].meeting_id == "new"
    edit(factory, "new", status="succeeded")
    assert supervisor(factory, config)._scan(config, busy=False)[0].meeting_id == "retry"


def test_check_interval_follows_the_work(factory, config):
    sup = supervisor(factory, config)
    assert sup._scan(config, False)[1] == 900
    queue(factory, status="retry_wait", next_attempt_at=ago(seconds=-40))
    assert 30 < sup._scan(config, False)[1] <= 40
    queue(factory, status="retry_wait", next_attempt_at=ago(hours=-1))
    assert sup._scan(config, False)[1] == 120


def test_stuck_job_is_reported_once_and_slow_one_is_not(factory, config, monkeypatch):
    notify = MagicMock()
    monkeypatch.setattr("meeting_minutes.notifications.notify_pipeline_stalled", notify)
    lease = JobLease(factory, "m1", DELAYS)
    lease.acquire()
    sup = supervisor(factory, config)
    edit(factory, progress_at=ago(minutes=9), stall_after_seconds=600)
    sup._scan(config, True)
    notify.assert_not_called()
    edit(factory, progress_at=ago(minutes=11))
    sup._scan(config, True)
    sup._scan(config, True)
    notify.assert_called_once()
    assert job(factory).status == "running"
    lease.finish()


async def test_queued_meetings_run_one_at_a_time(factory, config):
    active, peak, done = 0, 0, []

    async def run(mid, from_stage, first_run, cfg):
        nonlocal active, peak
        with_lease = JobLease(factory, mid, DELAYS)
        with_lease.acquire()
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.03)
        active -= 1
        done.append(mid)
        with_lease.finish()

    sup = supervisor(factory, config, run)
    sup.start()
    for mid in ("a", "b", "c"):
        queue(factory, mid)
        sup.wake()
    for _ in range(200):
        if len(done) == 3:
            break
        await asyncio.sleep(0.02)
    await sup.stop()
    assert sorted(done) == ["a", "b", "c"] and peak == 1


async def test_run_that_never_starts_is_not_repeated_nonstop(factory, config):
    runner = AsyncMock(side_effect=ImportError("broken install"))
    sup = supervisor(factory, config, runner)
    queue(factory)
    sup.start()
    await asyncio.sleep(0.5)
    await sup.stop()
    assert runner.await_count == 1
    assert jobs.as_utc(job(factory).next_attempt_at) > datetime.now(timezone.utc)


async def test_wake_from_sleep_triggers_a_check(factory, config, monkeypatch):
    sup = supervisor(factory, config)
    checks = []

    async def check():
        checks.append(sup._grace_until > time.monotonic())
        sup._next_scan = time.monotonic() + 900

    sup.check = check
    offset = 0.0
    real_time = time.time
    monkeypatch.setattr(sup_mod.time, "time", lambda: real_time() + offset)
    sup.start()
    await asyncio.sleep(0.1)
    assert checks == [False]
    offset = 3600.0
    await asyncio.sleep(0.1)
    await sup.stop()
    assert checks == [False, True]


# -- real process kill ------------------------------------------------------------


@pytest.mark.parametrize("stage", ["transcribe", "generate", "ingest"])
def test_server_killed_mid_stage_finishes_after_restart(stage, factory, tmp_path):
    queue(factory)
    worker = Path(__file__).with_name("pipeline_kill_worker.py")
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).parents[1] / "src")}
    log = tmp_path / "log.txt"

    victim = subprocess.Popen([sys.executable, str(worker), str(tmp_path), stage], env=env)
    try:
        for _ in range(300):
            if log.exists() and f"start {stage}\n" in log.read_text():
                break
            time.sleep(0.1)
        else:
            pytest.fail("worker never reached the stage")
    finally:
        victim.kill()
        victim.wait()
    assert job(factory).status == "running"

    result = subprocess.run(
        [sys.executable, str(worker), str(tmp_path), ""],
        env=env, capture_output=True, text=True, timeout=60,
    )
    assert '"ok": true' in result.stdout, result.stderr
    lines = log.read_text().splitlines()
    for name in ("transcribe", "generate", "ingest"):
        assert lines.count(f"done {name}") == 1
    with factory() as s:
        assert all(st.status == Status.SUCCEEDED for st in get_stages(s, "m1"))
