"""Recordings survive crashes, restarts and full disks (issue #60)."""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import numpy as np
import pytest
import soundfile as sf

from meeting_minutes.api.routes import recording as rec
from meeting_minutes.config import AppConfig, RecordingConfig
from meeting_minutes.pipeline_supervisor import PipelineSupervisor
from meeting_minutes.system1 import capture
from meeting_minutes.system1.capture import AudioCaptureEngine
from meeting_minutes.system1.safety_copy import SafetyCopy, recover_interrupted
from meeting_minutes.system3.db import MeetingORM, PipelineJobORM, get_session_factory

RATE = 16000


def tone(seconds, level=0.3):
    return (level * np.sin(np.arange(int(RATE * seconds)) * 0.2)).astype("float32").reshape(-1, 1)


@pytest.fixture
def engine(tmp_path):
    holder = {}

    def factory(**kwargs):
        holder["feed"] = lambda audio: kwargs["callback"](audio, len(audio), None, None)
        return MagicMock()

    e = AudioCaptureEngine(RecordingConfig(), output_dir=tmp_path, _stream_factory=factory)
    e._autosave_interval = 3600  # tests save by hand
    e.start()
    e.feed = holder["feed"]
    yield e
    if not e._stopped:
        e.stop()


def abandon(engine):
    """What a crash leaves behind: an unlocked safety copy."""
    engine._stopped = True
    engine._recording = False
    engine._autosave_stop.set()
    engine._safety_copy.keep()


# -- safety copy -----------------------------------------------------------------


def test_copy_grows_while_recording_and_goes_away_after(engine, tmp_path):
    engine.feed(tone(1))
    engine._save_new_audio()
    copy = next(tmp_path.glob("*.recording.wav"))
    size = copy.stat().st_size
    engine.feed(tone(1))
    engine._save_new_audio()
    assert copy.stat().st_size == size + RATE * 2
    engine.feed(tone(0.5))
    result = engine.stop()
    assert sf.info(result.audio_file).duration == 2.5
    assert [p.name for p in tmp_path.iterdir()] == [Path(result.audio_file).name]


def test_interrupted_recording_is_recovered(engine, tmp_path):
    audio = tone(12)
    engine.feed(audio)
    engine._save_new_audio()
    abandon(engine)
    copy = next(tmp_path.glob("*.recording.wav"))
    with open(copy, "ab") as f:
        f.write(b"\x01")  # cut off in the middle of a sample
    ended = time.time() - 3600
    os.utime(copy, (ended, ended))

    found = recover_interrupted(tmp_path, 7)
    assert [(f.meeting_id, f.seconds) for f in found] == [(engine._meeting_id, 12.0)]
    assert abs(found[0].started_at.timestamp() - (ended - 12)) < 1
    final = tmp_path / f"{engine._meeting_id}.flac"
    saved, rate = sf.read(str(final), dtype="float32")
    assert rate == RATE and np.allclose(saved, audio.reshape(-1), atol=1e-3)
    assert abs(final.stat().st_mtime - ended) < 1
    assert not copy.exists() and recover_interrupted(tmp_path, 7) == []


def test_running_recording_is_not_touched(engine, tmp_path):
    engine.feed(tone(12))
    engine._save_new_audio()
    assert recover_interrupted(tmp_path, 7) == []
    assert len(list(tmp_path.glob("*.recording.wav"))) == 1


def test_what_recovery_leaves_alone(tmp_path):
    def copy(name, seconds):
        c = SafetyCopy(tmp_path, name, RATE)
        c.append(tone(seconds))
        c.keep()
        return c.path

    old, short, active, done = copy("old", 12), copy("short", 2), copy("active", 12), copy("done", 12)
    (tmp_path / "broken.recording.wav").write_bytes(b"RI")
    (tmp_path / "done.flac").write_bytes(b"final")
    past = time.time() - 30 * 86400
    os.utime(old, (past, past))
    assert recover_interrupted(tmp_path, 7, exclude="active") == []
    assert old.exists() and short.exists() and active.exists() and not done.exists()
    assert (tmp_path / "done.flac").read_bytes() == b"final"


def test_autosave_of_an_older_version_is_recovered(tmp_path):
    sf.write(str(tmp_path / "m_autosave.flac"), tone(12), RATE)
    assert [f.meeting_id for f in recover_interrupted(tmp_path, 7)] == ["m"]


def test_failed_save_keeps_the_copy(engine, tmp_path, monkeypatch):
    engine.feed(tone(12))
    monkeypatch.setattr(capture, "write_flac", MagicMock(side_effect=OSError("disk full")))
    with pytest.raises(RuntimeError, match="disk full"):
        engine.stop()
    monkeypatch.undo()
    assert [f.seconds for f in recover_interrupted(tmp_path, 7)] == [12.0]


def test_audio_is_saved_after_the_disk_watchdog_stopped_it(engine):
    engine.feed(tone(1))
    engine._recording = False  # what the watchdog does
    assert sf.info(engine.stop().audio_file).duration == 1
    with pytest.raises(RuntimeError):
        engine.stop()


def test_supervisor_queues_a_recovered_recording(tmp_path):
    config = AppConfig(data_dir=str(tmp_path))
    config.notifications.enabled = False
    (tmp_path / "recordings").mkdir()
    c = SafetyCopy(tmp_path / "recordings", "m1", RATE)
    c.append(tone(12))
    c.keep()
    factory = get_session_factory(f"sqlite:///{tmp_path / 'm.db'}")
    chosen, _ = PipelineSupervisor(factory, lambda: config, AsyncMock())._scan(config, busy=False)
    assert chosen.meeting_id == "m1" and chosen.first_run
    with factory() as s:
        assert s.get(MeetingORM, "m1").status == "recording"


# -- silence ---------------------------------------------------------------------


def test_silence_is_measured_from_the_audio(engine):
    for audio, expected in (
        (tone(3), 0), (tone(4, level=0.0005), 4), (np.zeros((RATE * 2, 1), "float32"), 6),
        (np.concatenate([np.zeros((RATE * 5, 1), "float32"), tone(1, level=0.02)]), 0),
        (tone(2, level=0), 2),
    ):
        engine.feed(audio)
        engine._save_new_audio()
        assert engine.silent_seconds() == expected
    engine.reset_silence()
    assert engine.silent_seconds() == 0


def test_disconnected_device_counts_as_silence(engine):
    engine._last_audio_at -= 30
    engine._save_new_audio()
    assert 30 <= engine.silent_seconds() < 31


@pytest.fixture
def running(tmp_path, monkeypatch):
    """A recording in the API with a controllable engine."""
    config = AppConfig(data_dir=str(tmp_path))
    factory = get_session_factory(f"sqlite:///{tmp_path / 'm.db'}")
    fake = SimpleNamespace(silence=0.0, on=True, stopped=0)
    fake.is_recording = lambda: fake.on
    fake.silent_seconds = lambda: fake.silence
    fake.reset_silence = lambda: setattr(fake, "silence", 0.0)

    def stop():
        fake.stopped += 1
        return SimpleNamespace(audio_file="x", duration_seconds=1)

    fake.stop = stop
    notify = MagicMock()
    monkeypatch.setattr("meeting_minutes.notifications.notify_recording", notify)
    monkeypatch.setattr(rec, "clear_recording_state", lambda: None)
    rec._clear_current_recording()
    rec._current_recording.update(state="recording", meeting_id="m1", engine=fake)
    yield SimpleNamespace(config=config, factory=factory, engine=fake, notify=notify)
    rec._clear_current_recording()
    rec._pipeline_jobs.clear()


def jobs(factory):
    with factory() as s:
        return [j.meeting_id for j in s.query(PipelineJobORM)]


async def test_silence_warns_once_then_stops_and_processes(running):
    check = lambda: rec.check_recording(running.config, running.factory)  # noqa: E731
    running.engine.silence = 12 * 60
    await check()
    running.notify.assert_not_called()
    running.engine.silence = 13.5 * 60
    await check()
    await check()
    running.notify.assert_called_once()
    assert rec._current_recording["stops_in"] == 90

    rec.keep_recording()
    assert rec._current_recording["stops_in"] is None
    await check()
    assert running.engine.stopped == 0

    running.engine.silence = 15 * 60
    await check()
    assert running.engine.stopped == 1 and rec.active_recording_id() is None
    assert jobs(running.factory) == ["m1"]


async def test_silence_stop_can_be_turned_off(running):
    running.config.recording.stop_after_silence_minutes = 0
    running.engine.silence = 99999
    await rec.check_recording(running.config, running.factory)
    assert running.engine.stopped == 0


async def test_full_disk_saves_and_processes(running):
    running.engine.on = False
    await rec.check_recording(running.config, running.factory)
    assert running.engine.stopped == 1 and jobs(running.factory) == ["m1"]


def test_draft_is_saved_cleared_and_refused_afterwards(running, tmp_path):
    from fastapi import HTTPException

    from meeting_minutes.api.schemas import RecordingStopRequest as Form

    sidecar = tmp_path / "notes" / "m1.json"
    rec.save_draft("m1", Form(title="", notes="", speakers=""), running.config)
    assert not sidecar.exists()
    rec.save_draft("m1", Form(title=" T ", notes="one", speakers="Ann, Bob", speakers_complete=True), running.config)
    rec.save_draft("m1", Form(notes=""), running.config)
    assert json.loads(sidecar.read_text()) == {
        "title": "T", "notes": "", "speakers": ["Ann", "Bob"], "speakers_complete": True,
    }
    with pytest.raises(HTTPException):
        rec.save_draft("other", Form(notes="x"), running.config)


def test_old_setting_does_not_shorten_the_limit():
    config = AppConfig(recording={"auto_stop_silence_minutes": 5})
    assert config.recording.stop_after_silence_minutes == 15


# -- the real server ---------------------------------------------------------------


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
@pytest.mark.parametrize("how", [signal.SIGTERM, signal.SIGKILL])
def test_server_ended_during_a_recording(tmp_path, how):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.yaml").write_text(
        f"data_dir: {tmp_path}\nstorage: {{sqlite_path: {tmp_path / 'm.db'}}}\n"
        "backup: {enabled: false}\nnotifications: {enabled: false}\n"
    )
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {
        **os.environ, "PYTHONPATH": str(Path(__file__).parents[1] / "src"), "HOME": str(tmp_path),
        "MM_API_KEY": "",
    }
    api = f"http://127.0.0.1:{port}/api"

    def serve():
        process = subprocess.Popen(
            [sys.executable, str(Path(__file__).with_name("recording_server.py")), str(port)],
            cwd=tmp_path, env=env,
        )
        for _ in range(300):
            try:
                httpx.get(f"{api}/recording/status")
                return process
            except httpx.TransportError:
                time.sleep(0.1)
        process.kill()
        pytest.fail("server did not start")

    server = serve()
    try:
        mid = httpx.post(f"{api}/recording/start", json={}).json()["meeting_id"]
        httpx.put(f"{api}/recording/draft/{mid}", json={"notes": "my notes"}).raise_for_status()
        time.sleep(6)
        server.send_signal(how)
        server.wait(timeout=20)
        audio = tmp_path / "recordings" / f"{mid}.flac"
        assert audio.exists() is (how == signal.SIGTERM)
        server = serve()
        for _ in range(100):
            if (tmp_path / "processed.txt").exists():
                break
            time.sleep(0.1)
        assert (tmp_path / "processed.txt").read_text().split() == [mid]
        assert sf.info(str(audio)).duration > 30
        assert json.loads((tmp_path / "notes" / f"{mid}.json").read_text())["notes"] == "my notes"
        assert [p.name for p in audio.parent.iterdir()] == [audio.name]
    finally:
        server.kill()
        server.wait()
