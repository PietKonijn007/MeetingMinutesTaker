"""The language chosen at recording start must reach the pipeline."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from meeting_minutes.api.deps import get_config, get_db_session
from meeting_minutes.api.routes import recording as rec_module
from meeting_minutes.config import AppConfig
from meeting_minutes.language import get_meeting_language
from meeting_minutes.system3.db import Base


@pytest.fixture
def client(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)

    def _session():
        s = Session()
        try:
            yield s
        finally:
            s.close()

    class _FakeEngine:
        def __init__(self, *a, **kw):
            self._on = False

        def start(self):
            self._on = True
            return "meeting-xyz"

        def is_recording(self):
            return self._on

        def stop(self):
            self._on = False
            res = MagicMock()
            res.audio_file = str(tmp_path / "x.flac")
            res.duration_seconds = 1.0
            return res

    import meeting_minutes.system1.capture as capture
    monkeypatch.setattr(capture, "AudioCaptureEngine", _FakeEngine)
    # Don't run the real pipeline when the recording stops.
    monkeypatch.setattr(rec_module, "_ensure_pipeline_worker", lambda: None)
    rec_module._current_recording.update(
        {"state": "idle", "meeting_id": None, "start_time": None, "engine": None, "language": None}
    )

    app = FastAPI()
    app.include_router(rec_module.router)
    app.dependency_overrides[get_config] = lambda: AppConfig(data_dir=str(tmp_path))
    app.dependency_overrides[get_db_session] = _session
    return TestClient(app), tmp_path


def test_start_persists_chosen_language(client):
    c, data_dir = client
    r = c.post("/api/recording/start", json={"language": "fr"})
    assert r.status_code == 200, r.text
    assert get_meeting_language(data_dir, "meeting-xyz") == "fr"


def test_start_without_language_means_auto(client):
    c, data_dir = client
    assert c.post("/api/recording/start", json={}).status_code == 200
    assert get_meeting_language(data_dir, "meeting-xyz") is None


def test_stop_keeps_language_when_notes_are_saved(client):
    """Saving notes at stop used to overwrite the whole sidecar."""
    c, data_dir = client
    c.post("/api/recording/start", json={"language": "fr"})
    r = c.post("/api/recording/stop", json={"notes": "agenda", "title": "Weekly"})
    assert r.status_code == 200, r.text
    data = json.loads((data_dir / "notes" / "meeting-xyz.json").read_text())
    assert data["language"] == "fr"
    assert data["notes"] == "agenda" and data["title"] == "Weekly"


def test_stop_can_correct_the_language(client):
    c, data_dir = client
    c.post("/api/recording/start", json={"language": "en"})
    assert c.post("/api/recording/stop", json={"language": "fr"}).status_code == 200
    assert get_meeting_language(data_dir, "meeting-xyz") == "fr"


def test_stop_can_reset_language_to_auto(client):
    c, data_dir = client
    c.post("/api/recording/start", json={"language": "fr"})
    c.post("/api/recording/stop", json={"language": "auto"})
    assert get_meeting_language(data_dir, "meeting-xyz") is None


def _live_status(app_client):
    """First message a page gets after connecting."""
    from meeting_minutes.api.ws import router as ws_router
    from meeting_minutes.api.ws_tokens import issue_token

    if not any(getattr(r, "path", "") == "/ws/recording" for r in app_client.app.routes):
        app_client.app.include_router(ws_router)
    app_client.app.state.session_factory = MagicMock()
    with app_client.websocket_connect(f"/ws/recording?token={issue_token()[0]}") as ws:
        return ws.receive_json()["recording"]


def test_live_status_has_the_language_in_use(client, monkeypatch):
    """A page opened while recording shows the language it will be transcribed in."""
    from meeting_minutes.api import job_view

    monkeypatch.setattr(job_view, "pipeline_jobs_view", lambda session, recent: [])
    c, _ = client
    c.post("/api/recording/start", json={"language": "fr"})
    assert _live_status(c)["language"] == "fr"
    c.put("/api/recording/draft/meeting-xyz", json={"language": "nl"})
    assert _live_status(c)["language"] == "nl"
    c.put("/api/recording/draft/meeting-xyz", json={"notes": "hello"})
    assert _live_status(c)["language"] == "nl"
    c.put("/api/recording/draft/meeting-xyz", json={"language": "auto"})
    assert _live_status(c)["language"] is None


def test_live_status_is_not_outdated_by_loading_the_jobs(client, monkeypatch):
    """A stop during the job query was reported as still recording, after which
    the page announced an automatic stop."""
    from meeting_minutes.api import job_view

    def _stopped_meanwhile(session, recent):
        rec_module._clear_current_recording()
        return []

    monkeypatch.setattr(job_view, "pipeline_jobs_view", _stopped_meanwhile)
    c, _ = client
    c.post("/api/recording/start", json={})
    assert _live_status(c)["state"] == "idle"


def test_typed_text_can_be_read_back_while_recording(client):
    """A second tab loads it, instead of saving its own empty form over it."""
    c, _ = client
    empty = {"title": "", "notes": "", "speakers": "", "speakers_complete": True,
             "instructions": "", "meeting_type": ""}
    assert c.get("/api/recording/draft/meeting-xyz").status_code == 409
    c.post("/api/recording/start", json={"language": "fr"})
    assert c.get("/api/recording/draft/meeting-xyz").json() == empty
    typed = {"title": "Weekly", "notes": "# Agenda", "speakers": "Ann, Bob",
             "speakers_complete": False, "instructions": "short", "meeting_type": "team_meeting"}
    c.put("/api/recording/draft/meeting-xyz", json=typed)
    assert c.get("/api/recording/draft/meeting-xyz").json() == typed
    assert c.get("/api/recording/draft/other").status_code == 409


def test_stopping_from_another_page_keeps_what_was_typed(client):
    c, data_dir = client
    c.post("/api/recording/start", json={"language": "fr"})
    c.put("/api/recording/draft/meeting-xyz", json={"title": "Weekly", "notes": "agenda"})
    assert c.post("/api/recording/stop", json={}).status_code == 200
    data = json.loads((data_dir / "notes" / "meeting-xyz.json").read_text())
    assert (data["title"], data["notes"], data["language"]) == ("Weekly", "agenda", "fr")
