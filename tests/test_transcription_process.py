"""Transcription in a child process, sleep handling and the job list (issue #68)."""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest
import soundfile as sf

from meeting_minutes import keep_awake as awake_mod
from meeting_minutes import pipeline_jobs as jobs
from meeting_minutes import transcription_process as tp
from meeting_minutes.api.job_view import pipeline_jobs_view
from meeting_minutes.config import AppConfig
from meeting_minutes.pipeline import PipelineOrchestrator
from meeting_minutes.pipeline_state import Stage, mark_failed, mark_running, mark_succeeded
from meeting_minutes.pipeline_supervisor import PipelineSupervisor
from meeting_minutes.system3.db import MeetingORM, PipelineJobORM, get_session_factory

CHILD = Path(__file__).with_name("transcription_child.py")


@pytest.fixture
def config(tmp_path):
    cfg = AppConfig(data_dir=str(tmp_path))
    cfg.storage.sqlite_path = str(tmp_path / "m.db")
    cfg.diarization.enabled = False
    cfg.notifications.enabled = False
    (tmp_path / "recordings").mkdir()
    sf.write(str(tmp_path / "recordings" / "m1.flac"), np.zeros(16000), 16000)
    return cfg


@pytest.fixture
def factory(config):
    return get_session_factory(f"sqlite:///{config.storage.sqlite_path}")


@pytest.fixture
def child(monkeypatch):
    def use(mode):
        monkeypatch.setattr(tp, "_command", lambda: [sys.executable, str(CHILD), mode])
    return use


def child_pids(tmp_path):
    return [int(p) for p in (tmp_path / "recordings" / "m1.pid").read_text().split()]


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def short_limit(monkeypatch, seconds=1.0):
    """Shorten the limits the child reports (real ones are minutes)."""
    real = tp.json.loads

    def loads(raw, *args, **kwargs):
        message = real(raw, *args, **kwargs)
        if isinstance(message, dict) and "limit" in message and message["progress"] != "loading speech model":
            message["limit"] = seconds
        return message

    monkeypatch.setattr(tp, "json", MagicMock(loads=loads, dumps=tp.json.dumps))


async def test_result_and_progress_reach_the_parent(config, child, tmp_path):
    child("ok")
    o = PipelineOrchestrator(config)
    seen = []
    o._report_progress = lambda note, limit=None: seen.append((note, limit))
    path = await o.run_transcription("m1")
    assert path == tmp_path / "transcripts" / "m1.json" and path.exists()
    assert seen == [("loading speech model", 3900), ("transcribed 0:30 of 1:00", 900)]
    assert child_pids(tmp_path) != [os.getpid()]


async def test_hung_transcription_is_stopped(config, child, tmp_path, monkeypatch):
    child("hang")
    short_limit(monkeypatch)
    with pytest.raises(tp.TranscriptionStalledError, match="transcribed 0:30 of 1:00"):
        await PipelineOrchestrator(config).run_transcription("m1")
    assert not any(alive(pid) for pid in child_pids(tmp_path))


async def test_hung_transcription_goes_to_the_retry_queue_after_one_try(
    config, factory, child, tmp_path, monkeypatch
):
    child("hang")
    short_limit(monkeypatch)
    with pytest.raises(tp.TranscriptionStalledError):
        await PipelineOrchestrator(config).run_full_pipeline("m1")
    with factory() as s:
        assert jobs.get_job(s, "m1").status == "retry_wait"
    assert len(child_pids(tmp_path)) == 1


async def test_hung_diarization_continues_without_speakers(config, child, tmp_path, monkeypatch):
    child("hang-diarize")
    short_limit(monkeypatch)
    config.diarization.enabled = True
    path = await PipelineOrchestrator(config).run_transcription("m1")
    assert path.exists() and len(child_pids(tmp_path)) == 2
    assert config.diarization.enabled is True


async def test_crash_is_reported_and_survived(config, child):
    child("crash")
    with pytest.raises(RuntimeError, match="ended unexpectedly"):
        await PipelineOrchestrator(config).run_transcription("m1")


async def test_error_type_survives_so_it_is_not_retried(config, child):
    child("missing-key")
    with pytest.raises(PermissionError, match="model is gated") as info:
        await PipelineOrchestrator(config).run_transcription("m1")
    assert jobs.is_permanent_error(info.value)


async def test_cancelling_stops_the_child(config, child, tmp_path):
    child("hang")
    task = asyncio.create_task(PipelineOrchestrator(config).run_transcription("m1"))
    while not (tmp_path / "recordings" / "m1.pid").exists():
        await asyncio.sleep(0.05)
    await asyncio.sleep(0.2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not any(alive(pid) for pid in child_pids(tmp_path))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
def test_child_exits_when_the_server_is_killed(config, tmp_path):
    script = f"""
import asyncio, sys
from meeting_minutes import transcription_process as tp
from meeting_minutes.config import AppConfig
tp._command = lambda: [sys.executable, {str(CHILD)!r}, "hang"]
cfg = AppConfig.model_validate_json({config.model_dump_json()!r})
asyncio.run(tp.run(cfg, "m1", None, None, lambda *a: None))
"""
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).parents[1] / "src")}
    server = subprocess.Popen([sys.executable, "-c", script], env=env)
    pid_file = tmp_path / "recordings" / "m1.pid"
    try:
        for _ in range(300):
            if pid_file.exists() and pid_file.read_text().strip():
                break
            time.sleep(0.1)
    finally:
        server.send_signal(signal.SIGKILL)
        server.wait()
    pid = child_pids(tmp_path)[0]
    for _ in range(50):
        if not alive(pid):
            return
        time.sleep(0.1)
    os.kill(pid, signal.SIGKILL)
    pytest.fail("orphaned transcription kept running")


# -- sleep -------------------------------------------------------------------


def test_keep_awake_only_while_working(monkeypatch):
    popen = MagicMock()
    monkeypatch.setattr(awake_mod.subprocess, "Popen", popen)
    monkeypatch.setattr(awake_mod.sys, "platform", "darwin")
    with awake_mod.keep_awake():
        assert popen.call_args[0][0][:2] == ["/usr/bin/caffeinate", "-i"]
        popen.return_value.terminate.assert_not_called()
    popen.return_value.terminate.assert_called_once()
    popen.reset_mock()
    with awake_mod.keep_awake(enabled=False):
        pass
    popen.assert_not_called()


def test_time_asleep_is_not_a_stall(config, factory, monkeypatch):
    notify = MagicMock()
    monkeypatch.setattr("meeting_minutes.notifications.notify_pipeline_stalled", notify)
    now = datetime.now(timezone.utc)
    with factory() as s:
        s.add(PipelineJobORM(
            meeting_id="m1", status="running", owner=jobs._new_owner(), heartbeat_at=now,
            progress_at=now - timedelta(hours=8), stall_after_seconds=600,
            attempts=0, queued_at=now, updated_at=now,
        ))
        s.commit()
        sup = PipelineSupervisor(factory, lambda: config, MagicMock())
        sup._last_wake = now - timedelta(minutes=5)
        sup._report_stalls(config, s)
        notify.assert_not_called()
        sup._last_wake = now - timedelta(minutes=11)
        sup._report_stalls(config, s)
        notify.assert_called_once()


# -- job list ------------------------------------------------------------------


def test_job_list_shows_every_unfinished_state(factory):
    with factory() as s:
        s.add(MeetingORM(meeting_id="run", title="Weekly sync"))
        for mid in ("run", "wait", "retry", "failed", "old-failure", "finished"):
            jobs.enqueue(s, mid)
        mark_running(s, "run", Stage.TRANSCRIBE)
        for mid in ("retry", "failed"):
            mark_succeeded(s, mid, Stage.TRANSCRIBE)
            mark_succeeded(s, mid, Stage.DIARIZE)
            mark_failed(s, mid, Stage.GENERATE, "offline")

        def edit(mid, **values):
            s.query(PipelineJobORM).filter_by(meeting_id=mid).update(values)

        now = datetime.now(timezone.utc)
        edit("run", status="running", progress_note="transcribed 1:00 of 9:00")
        edit("retry", status="retry_wait", attempts=1, last_error="offline",
             next_attempt_at=now + timedelta(minutes=5))
        edit("failed", status="failed", last_error="no key")
        edit("old-failure", status="failed", updated_at=now - timedelta(days=30))
        edit("finished", status="succeeded")
        s.commit()
        recent = {
            "finished": {"step": "done", "started_at": time.time() - 5},
            "run": {"step": "transcribing", "started_at": time.time()},
        }
        view = {j["meeting_id"]: j for j in pipeline_jobs_view(s, recent)}

    assert set(view) == {"run", "wait", "retry", "failed", "finished"}
    assert (view["run"]["title"], view["run"]["detail"]) == ("Weekly sync", "transcribed 1:00 of 9:00")
    assert (view["wait"]["status"], view["wait"]["step"]) == ("queued", "transcribing")
    assert (view["retry"]["step"], view["retry"]["error"]) == ("generating", "offline")
    assert view["retry"]["next_attempt_at"].endswith("+00:00")
    assert view["failed"]["error"] == "no key"
    assert view["finished"]["status"] == "succeeded"
