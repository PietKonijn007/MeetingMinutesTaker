"""Audio and attachments can be fetched without the API key header, and nothing else."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from meeting_minutes.api import file_tokens
from meeting_minutes.api.auth import ApiKeyMiddleware
from meeting_minutes.api.routes.security import router as security_router

KEY = {"X-Api-Key": "test-key"}
AUDIO = "/api/meetings/m-1/audio"


@pytest.fixture
def client():
    app = FastAPI()
    app.add_middleware(ApiKeyMiddleware, api_key=KEY["X-Api-Key"])
    app.include_router(security_router)

    @app.get("/api/meetings/{meeting_id}/audio")
    def audio(meeting_id: str):
        return {"audio": meeting_id}

    @app.delete("/api/meetings/{meeting_id}/audio")
    def delete_audio(meeting_id: str):
        return {"deleted": meeting_id}

    @app.get("/api/attachments/{attachment_id}/raw")
    def raw(attachment_id: str):
        return {"raw": attachment_id}

    @app.get("/api/meetings/{meeting_id}")
    def meeting(meeting_id: str):
        return {"meeting": meeting_id}

    return TestClient(app)


def _url(client, path=AUDIO):
    r = client.post("/api/security/file-token", json={"path": path}, headers=KEY)
    assert r.status_code == 200, r.text
    return r.json()["url"]


@pytest.mark.parametrize("path", [AUDIO, "/api/attachments/a-1/raw"])
def test_file_opens_with_its_token_again_and_again(client, path):
    assert client.get(path).status_code == 401
    url = _url(client, path)
    assert KEY["X-Api-Key"] not in url
    assert [client.get(url).status_code for _ in range(3)] == [200, 200, 200]


def test_asking_for_a_token_needs_the_key(client):
    assert client.post("/api/security/file-token", json={"path": AUDIO}).status_code == 401


@pytest.mark.parametrize("path", [
    "/api/meetings/m-1", "/api/config", "/api/meetings", "/api/meetings/m-1/audio/x",
    "/api/meetings/../config", "/api/meetings/a/b/audio", AUDIO + "\n", AUDIO + "?x=1", "",
])
def test_only_files_get_a_token(client, path):
    r = client.post("/api/security/file-token", json={"path": path}, headers=KEY)
    assert r.status_code == 400


def test_token_is_for_one_file_and_for_reading_only(client):
    token = _url(client).split("token=")[1]
    for other in ("/api/meetings/m-2/audio", "/api/attachments/m-1/raw", "/api/meetings/m-1"):
        assert client.get(f"{other}?token={token}").status_code == 401
    assert client.delete(f"{AUDIO}?token={token}").status_code == 401


def test_token_expires_and_cannot_be_extended(client, monkeypatch):
    expires, signature = _url(client).split("token=")[1].split(".")
    later = str(int(expires) + 1000)
    assert client.get(f"{AUDIO}?token={later}.{signature}").status_code == 401
    now = file_tokens.time.time()
    monkeypatch.setattr(file_tokens.time, "time", lambda: now + file_tokens.TTL_SECONDS + 1)
    assert client.get(f"{AUDIO}?token={expires}.{signature}").status_code == 401


@pytest.mark.parametrize("token", ["", ".", "x.y", "99999999999.", "99999999999.é", "²³.abc"])
def test_made_up_tokens_are_refused(client, token):
    assert client.get(AUDIO, params={"token": token}).status_code == 401
