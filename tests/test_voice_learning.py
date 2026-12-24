"""Naming a speaker teaches the app that voice; the next meeting recognises it."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from meeting_minutes.api.deps import get_config, get_db_session
from meeting_minutes.api.routes import meetings, people
from meeting_minutes.api.routes.meetings import apply_speaker_mapping
from meeting_minutes.config import AppConfig
from meeting_minutes.models import (
    AudioRecordingResult,
    DiarizationResult,
    DiarizationSegment,
    TranscriptionResult,
    TranscriptSegment,
)
from meeting_minutes.pipeline import PipelineOrchestrator
from meeting_minutes.system1 import speaker_identity as si
from meeting_minutes.system1.diarize import DiarizationEngine
from meeting_minutes.system1.output import TranscriptJSONWriter
from meeting_minutes.system3.db import MeetingORM, PersonORM, VoiceSampleORM, get_session_factory
from meeting_minutes.system3.storage import StorageEngine

ALICE = np.array([1, 0.1, 0, 0], dtype=np.float32)
BOB = np.array([0, 0.1, 1, 0], dtype=np.float32)


@pytest.fixture
def app(tmp_path):
    config = AppConfig(data_dir=str(tmp_path))
    config.storage.sqlite_path = str(tmp_path / "m.db")
    session = get_session_factory(f"sqlite:///{tmp_path / 'm.db'}")()
    api = FastAPI()
    api.include_router(meetings.router)
    api.include_router(people.router)
    api.dependency_overrides[get_config] = lambda: config
    api.dependency_overrides[get_db_session] = lambda: session
    yield TestClient(api), session, config, tmp_path
    session.close()


def process(app, mid, embeddings, typed=()):
    """What the pipeline does with a diarized recording, up to the transcript."""
    _, session, config, tmp_path = app
    if session.get(MeetingORM, mid) is None:
        session.add(MeetingORM(meeting_id=mid, title=mid, created_at=datetime.now(timezone.utc)))
        session.commit()
    turns = [DiarizationSegment(start=i * 10, end=i * 10 + 8, speaker=c) for i, c in enumerate(embeddings)]
    diarization = DiarizationResult(meeting_id=mid, segments=turns, num_speakers=len(turns))
    names = DiarizationEngine.apply_speaker_names(diarization, list(typed))
    voices = si.meeting_voices(embeddings, diarization.segments, names)
    suggestions = PipelineOrchestrator(config)._spk1_process(meeting_id=mid, voices=voices)
    now = datetime.now(timezone.utc)
    TranscriptJSONWriter().write(
        meeting_id=mid,
        recording=AudioRecordingResult(
            meeting_id=mid, audio_file="x.flac", start_time=now, end_time=now,
            duration_seconds=60, sample_rate=16000, recording_device="x",
        ),
        transcription=TranscriptionResult(
            meeting_id=mid, full_text="hello", language="en", transcription_engine="x",
            transcription_model="x", processing_time_seconds=1,
            segments=[TranscriptSegment(id=i, start=t.start, end=t.end, text="hello")
                      for i, t in enumerate(turns)],
        ),
        diarization=diarization, output_dir=tmp_path / "transcripts",
        speaker_suggestions=suggestions, voices=voices,
    )
    return suggestions


def name(app, mid, mapping):
    response = app[0].patch(f"/api/meetings/{mid}/transcript/speakers",
                            json={"mapping": mapping, "regenerate": False})
    assert response.status_code == 200, response.text
    return response.json()["spk1"]


def learned(app):
    """{person name: number of confirmed samples}"""
    out = {}
    for sample in app[1].query(VoiceSampleORM).filter_by(confirmed=True):
        person = app[1].get(PersonORM, sample.person_id).name
        out[person] = out.get(person, 0) + 1
    return out


def test_naming_a_speaker_is_enough_to_be_recognised_next_time(app):
    process(app, "m1", {"SPEAKER_00": ALICE, "SPEAKER_01": BOB})
    assert name(app, "m1", {"SPEAKER_00": "Alice"})["confirmed"] == 1
    assert learned(app) == {"Alice": 1}

    suggestions = process(app, "m2", {"SPEAKER_00": BOB, "SPEAKER_01": ALICE * 0.9})
    assert suggestions["SPEAKER_01"]["suggested_name"] == "Alice"
    assert suggestions["SPEAKER_01"]["suggestion_tier"] == "high"
    assert suggestions["SPEAKER_00"]["suggested_name"] is None


def test_correcting_a_name_moves_the_voice(app):
    process(app, "m1", {"SPEAKER_00": ALICE})
    name(app, "m1", {"SPEAKER_00": "Bob"})
    name(app, "m1", {"Bob": "Alice"})
    assert learned(app) == {"Alice": 1}


def test_automatic_names_are_learned_only_when_the_user_saves_them(app):
    process(app, "m1", {"SPEAKER_00": ALICE, "SPEAKER_01": BOB})
    apply_speaker_mapping(app[3], "m1", {"SPEAKER_00": "Alice"})
    assert learned(app) == {}
    name(app, "m1", {"Alice": "Alice", "SPEAKER_01": "Bob"})
    assert learned(app) == {"Alice": 1, "Bob": 1}


def test_names_typed_before_recording_are_learned_when_saved(app):
    process(app, "m1", {"SPEAKER_00": ALICE, "SPEAKER_01": BOB}, typed=["Bob", "Alice"])
    assert learned(app) == {}  # speaking order is a guess
    name(app, "m1", {"Bob": "Alice", "Alice": "Bob"})
    assert learned(app) == {"Alice": 1, "Bob": 1}
    samples = {s.cluster_id: app[1].get(PersonORM, s.person_id).name
               for s in app[1].query(VoiceSampleORM).filter_by(confirmed=True)}
    assert samples == {"SPEAKER_00": "Alice", "SPEAKER_01": "Bob"}


def test_a_clear_tap_teaches_the_voice(app):
    _, _, config, tmp_path = app
    process(app, "m1", {"SPEAKER_00": ALICE})
    voices = meetings._stored_voices(tmp_path / "transcripts" / "m1.json")
    voices[0].label = "Alice"
    PipelineOrchestrator(config)._spk1_process(meeting_id="m1", voices=voices, sure={"SPEAKER_00"})
    app[1].expire_all()
    assert learned(app) == {"Alice": 1}


def test_one_person_split_in_two_voices(app):
    process(app, "m1", {"SPEAKER_00": ALICE, "SPEAKER_01": ALICE * 0.8})
    assert name(app, "m1", {"SPEAKER_00": "Alice", "SPEAKER_01": "Alice"})["confirmed"] == 2
    name(app, "m1", {"Alice": "Bob"})
    assert learned(app) == {"Bob": 2}


def test_renaming_one_speaker_keeps_the_suggestion_for_another(app):
    process(app, "m1", {"SPEAKER_00": ALICE})
    name(app, "m1", {"SPEAKER_00": "Alice"})
    process(app, "m2", {"SPEAKER_00": ALICE, "SPEAKER_01": BOB})
    apply_speaker_mapping(app[3], "m2", {"SPEAKER_01": "Bob"})
    speakers = json.loads((app[3] / "transcripts" / "m2.json").read_text())["speakers"]
    assert {s["label"]: s.get("suggested_name") for s in speakers} == {"SPEAKER_00": "Alice", "Bob": None}


def test_short_and_invalid_voices_are_not_kept():
    turns = [DiarizationSegment(start=0, end=3, speaker="SPEAKER_00")]
    assert si.meeting_voices({"SPEAKER_00": ALICE}, turns) == []


def test_older_transcript_can_still_be_named(app):
    process(app, "m1", {"SPEAKER_00": ALICE})
    path = app[3] / "transcripts" / "m1.json"
    data = json.loads(path.read_text())
    del data["voices"]
    path.write_text(json.dumps(data))
    assert name(app, "m1", {"SPEAKER_00": "Alice"})["confirmed"] == 0


def test_merging_people_keeps_the_voice(app):
    process(app, "m1", {"SPEAKER_00": ALICE})
    name(app, "m1", {"SPEAKER_00": "Alice"})
    alice = app[1].query(PersonORM).filter_by(name="Alice").one().person_id
    app[1].add(PersonORM(person_id="p-full", name="Alice Martin"))
    app[1].commit()
    response = app[0].post(f"/api/people/{alice}/merge", json={"target_id": "p-full"})
    assert response.status_code == 200, response.text
    assert learned(app) == {"Alice Martin": 1}


def test_deleting_a_meeting_deletes_its_voices(app):
    process(app, "m1", {"SPEAKER_00": ALICE})
    name(app, "m1", {"SPEAKER_00": "Alice"})
    StorageEngine(app[1]).delete_meeting("m1")
    assert learned(app) == {}
