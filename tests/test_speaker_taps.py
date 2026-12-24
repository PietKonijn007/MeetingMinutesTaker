"""Tapping who is talking during the recording names the voices afterwards."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from meeting_minutes.api.deps import get_config
from meeting_minutes.api.routes import recording
from meeting_minutes.api.routes.meetings import apply_speaker_mapping
from meeting_minutes.config import AppConfig, RecordingConfig
from meeting_minutes.language import read_sidecar, update_sidecar
from meeting_minutes.models import DiarizationResult, DiarizationSegment
from meeting_minutes.system1.capture import AudioCaptureEngine
from meeting_minutes.system1.speaker_taps import add_tap, match_taps, name_speakers


def talk(*turns):
    """turns: (voice, start, end)"""
    return DiarizationResult(
        meeting_id="m1", num_speakers=len({t[0] for t in turns}),
        segments=[DiarizationSegment(speaker=v, start=s, end=e) for v, s, e in turns],
    )


def taps(*pairs):
    return [{"at": at, "name": name} for at, name in pairs]


TWO = talk(("A", 0, 20), ("B", 20, 40), ("A", 40, 60))


@pytest.mark.parametrize("tapped,names,sure", [
    ([(10, "Alice"), (30, "Bob")], {"A": "Alice", "B": "Bob"}, {"A", "B"}),
    ([(21.1, "Bob")], {"B": "Bob"}, set()),  # early tap: mostly Bob, a bit of Alice
    ([(20.1, "Bob")], {}, set()),  # just at the change of speaker: could be either
    ([(70, "Alice")], {}, set()),  # silence
    ([(10, "Alice"), (12, "Bob")], {}, set()),  # contradicting
    ([(10, "Alice"), (12, "Alice"), (14, "Bob")], {"A": "Alice"}, set()),  # one mistake
    ([(10, "Alice"), (50, "Alice"), (30, "Alice")], {"A": "Alice"}, {"A"}),  # one mistimed
    ([(10, "Alice"), (12, "Alice"), (30, "Alice"), (35, "Alice")],
     {"A": "Alice", "B": "Alice"}, {"A", "B"}),  # one person split in two voices
])
def test_match_taps(tapped, names, sure):
    assert match_taps(TWO, taps(*tapped)) == (names, sure)


def test_typed_names_fill_the_voices_that_were_not_tapped():
    result = talk(("A", 0, 20), ("B", 20, 40), ("C", 40, 60))
    names, _ = name_speakers(result, {
        "speakers": ["Alice", "Bob", "Chen"], "speaker_taps": taps((10, "Chen Li")),
    })
    assert names == {"A": "Chen Li", "B": "Alice", "C": "Bob"}
    assert [s.speaker for s in result.segments] == ["Chen Li", "Alice", "Bob"]


def test_without_taps_names_go_in_speaking_order():
    names, sure = name_speakers(talk(("B", 5, 9), ("A", 0, 5)), {"speakers": "Alice, Bob"})
    assert names == {"A": "Alice", "B": "Bob"} and sure == set()


def test_corrected_name_also_holds_for_the_taps(tmp_path):
    (tmp_path / "transcripts").mkdir()
    (tmp_path / "transcripts" / "m1.json").write_text(
        '{"transcript": {"segments": [{"speaker": "Alice", "text": "x"}]}, "speakers": []}'
    )
    add_tap(tmp_path, "m1", "Alice", 3)
    apply_speaker_mapping(tmp_path, "m1", {"Alice": "Bob"})
    assert read_sidecar(tmp_path, "m1")["speaker_taps"] == taps((3, "Bob"))


def test_taps_survive_the_form_being_saved_at_the_same_time(tmp_path):
    with ThreadPoolExecutor(8) as pool:
        for i in range(60):
            pool.submit(add_tap, tmp_path, "m1", f"P{i}", i)
            pool.submit(update_sidecar, tmp_path, "m1", notes=f"note {i}")
    assert len(read_sidecar(tmp_path, "m1")["speaker_taps"]) == 60


def test_position_follows_the_audio_not_the_clock(tmp_path):
    streams = {}

    class Stream:
        def __init__(self, callback, **_):
            streams["callback"] = callback

        def start(self): ...
        def stop(self): ...
        def close(self): ...

    engine = AudioCaptureEngine(RecordingConfig(sample_rate=16000), output_dir=tmp_path,
                                _stream_factory=Stream)
    engine.start()
    try:
        assert engine.recorded_seconds() == 0
        for _ in range(5):
            streams["callback"](np.zeros((8000, 1), dtype="float32"), 8000, None, None)
        assert engine.recorded_seconds() == 2.5
    finally:
        engine.stop()


def test_tap_endpoints(tmp_path, monkeypatch):
    class Engine:
        def recorded_seconds(self):
            return 12.345

        def is_recording(self):
            return True

    monkeypatch.setitem(recording._current_recording, "state", "recording")
    monkeypatch.setitem(recording._current_recording, "meeting_id", "m1")
    monkeypatch.setitem(recording._current_recording, "engine", Engine())
    app = FastAPI()
    app.include_router(recording.router)
    app.dependency_overrides[get_config] = lambda: AppConfig(data_dir=str(tmp_path))
    client = TestClient(app)
    url = "/api/recording/speaker-taps/m1"

    assert client.get(url).json() == {"taps": []}
    client.post(url, json={"name": "Alice"})
    client.post(url, json={"name": " Bob "})
    saved = client.get(url).json()["taps"]
    assert [t["name"] for t in saved] == ["Alice", "Bob"]
    assert saved[0]["at"] == pytest.approx(12.345, abs=0.01)
    assert [t["name"] for t in client.delete(f"{url}/last").json()["taps"]] == ["Alice"]
    assert client.post(url, json={"name": "  "}).status_code == 422
    assert client.post("/api/recording/speaker-taps/other", json={"name": "A"}).status_code == 409
