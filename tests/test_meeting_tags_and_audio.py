"""Tags are kept, and the audio player is only offered when there is audio."""

from __future__ import annotations

from datetime import datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from meeting_minutes.api.deps import get_config, get_db_session
from meeting_minutes.api.routes.meetings import router
from meeting_minutes.config import AppConfig, ConfigLoader
from meeting_minutes.system3.db import (
    MeetingORM,
    MeetingTagORM,
    TranscriptORM,
    get_session_factory,
)
from meeting_minutes.system3.storage import StorageEngine


@pytest.fixture
def setup(tmp_path, monkeypatch):
    config = AppConfig(data_dir=str(tmp_path / "data"))
    monkeypatch.setattr(ConfigLoader, "load_default", staticmethod(lambda: config))
    factory = get_session_factory(f"sqlite:///{tmp_path / 'test.db'}")
    audio = tmp_path / "data" / "recordings" / "m1.flac"
    audio.parent.mkdir(parents=True)
    audio.write_bytes(b"fLaC")
    with factory() as s:
        s.add(MeetingORM(
            meeting_id="m1", title="One", date=datetime(2026, 1, 5),
            transcript=TranscriptORM(full_text="hi", audio_file_path=str(audio)),
        ))
        s.commit()

    def _session():
        with factory() as s:
            yield s

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_config] = lambda: config
    app.dependency_overrides[get_db_session] = _session
    return TestClient(app), factory, audio


def _set_tags(client, tags):
    return client.patch("/api/meetings/m1", json={"tags": tags})


def test_tags_are_saved_cleaned_and_listed(setup):
    client, _, _ = setup
    r = _set_tags(client, ["  Project  X ", "client", "CLIENT", " "])
    assert r.status_code == 200, r.text
    assert r.json()["tags"] == ["client", "project x"]
    assert client.get("/api/meetings/m1").json()["tags"] == ["client", "project x"]
    assert client.get("/api/meetings").json()["items"][0]["tags"] == ["client", "project x"]


def test_tags_can_be_replaced_and_removed(setup):
    client, _, _ = setup
    _set_tags(client, ["a", "b"])
    assert _set_tags(client, ["b", "c"]).json()["tags"] == ["b", "c"]
    assert _set_tags(client, []).json()["tags"] == []


def test_other_changes_leave_tags_alone(setup):
    client, _, _ = setup
    _set_tags(client, ["a"])
    assert client.patch("/api/meetings/m1", json={"title": "Two"}).json()["tags"] == ["a"]


def test_overlong_tag_is_refused(setup):
    client, _, _ = setup
    assert _set_tags(client, ["x" * 51]).status_code == 400


def test_deleting_a_meeting_deletes_its_tags(setup):
    client, factory, _ = setup
    _set_tags(client, ["a"])
    with factory() as s:
        StorageEngine(s).delete_meeting("m1")
        assert s.query(MeetingTagORM).count() == 0


def test_audio_is_offered_only_while_the_file_exists(setup):
    client, _, audio = setup
    assert client.get("/api/meetings/m1").json()["has_audio"] is True
    assert client.get("/api/meetings/m1/audio").status_code == 200
    audio.unlink()  # as retention does, which leaves the path in the database
    assert client.get("/api/meetings/m1").json()["has_audio"] is False


def test_audio_outside_the_data_folder_is_not_offered(setup, tmp_path):
    client, factory, _ = setup
    other = tmp_path / "elsewhere.flac"
    other.write_bytes(b"fLaC")
    with factory() as s:
        s.get(TranscriptORM, "m1").audio_file_path = str(other)
        s.commit()
    assert client.get("/api/meetings/m1").json()["has_audio"] is False
