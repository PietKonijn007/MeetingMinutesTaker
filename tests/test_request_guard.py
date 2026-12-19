"""Requests sent to the local server by other websites are refused."""

from __future__ import annotations

import pytest
from fastapi import FastAPI, WebSocket
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from meeting_minutes.api.request_guard import RequestGuardMiddleware, hostname_of
from meeting_minutes.config import APIConfig

OWN = "http://localhost:8080"


def _make_app(**guard_options) -> FastAPI:
    guard_options.setdefault("allowed_origins", APIConfig().cors_origins)
    app = FastAPI()
    app.add_middleware(RequestGuardMiddleware, **guard_options)

    @app.get("/api/meetings")
    def meetings():
        return {"meetings": []}

    @app.post("/api/recording/start")
    def start():
        return {"status": "recording"}

    @app.delete("/api/meetings/{meeting_id}")
    def delete(meeting_id: str):
        return {"status": "deleted"}

    @app.websocket("/ws/recording")
    async def ws(websocket: WebSocket):
        await websocket.accept()
        await websocket.send_text("connected")
        await websocket.close()

    return app


def _client(**guard_options) -> TestClient:
    return TestClient(_make_app(**guard_options), base_url=OWN)


# --- Host ------------------------------------------------------------------


@pytest.mark.parametrize(
    "host",
    [
        "localhost:8080",
        "localhost",
        "LOCALHOST:8080",
        "localhost.:8080",
        "127.0.0.1:8080",
        "[::1]:8080",
        "192.168.1.20:8080",  # reached by IP address from another device
        "app.localhost:8080",
    ],
)
def test_this_machine_is_reachable_under_its_own_names(host):
    assert _client().get("/api/meetings", headers={"Host": host}).status_code == 200


@pytest.mark.parametrize(
    "host",
    [
        "attacker.example:8080",  # DNS rebinding: their name, our address
        "attacker.example",
        "localhost.attacker.example:8080",
        "127.0.0.1.attacker.example:8080",
        "[::1",
    ],
)
def test_other_host_names_are_refused(host):
    response = _client().get("/api/meetings", headers={"Host": host})
    assert response.status_code == 400
    assert "allowed_hosts" in response.json()["detail"]


def test_refused_host_cannot_change_anything_either():
    response = _client().post("/api/recording/start", headers={"Host": "attacker.example:8080"})
    assert response.status_code == 400


def test_configured_host_name_is_accepted():
    client = _client(allowed_hosts=["MyMac.local"])
    assert client.get("/api/meetings", headers={"Host": "mymac.local:8080"}).status_code == 200
    assert client.get("/api/meetings", headers={"Host": "other.local:8080"}).status_code == 400


def test_host_of_a_configured_origin_is_accepted():
    client = _client(allowed_origins=["https://minutes.example.org"])
    response = client.get("/api/meetings", headers={"Host": "minutes.example.org"})
    assert response.status_code == 200


def test_star_turns_the_host_check_off():
    client = _client(allowed_hosts=["*"])
    assert client.get("/api/meetings", headers={"Host": "anything.example"}).status_code == 200


@pytest.mark.parametrize(
    "header, expected",
    [
        ("localhost:8080", "localhost"),
        ("Example.COM", "example.com"),
        ("example.com.:443", "example.com"),
        ("[::1]:8080", "::1"),
        ("[::1]", "::1"),
        ("10.0.0.5", "10.0.0.5"),
        ("", None),
        ("[::1", None),
    ],
)
def test_hostname_of(header, expected):
    assert hostname_of(header) == expected


# --- Origin ----------------------------------------------------------------


def test_request_without_origin_passes():
    """curl, the CLI and scripts send no Origin."""
    assert _client().post("/api/recording/start").status_code == 200


@pytest.mark.parametrize(
    "origin",
    [
        "http://localhost:8080",  # the app's own page
        "http://localhost:3000",  # the dev server, in the default cors_origins
        "http://127.0.0.1:3000",
    ],
)
def test_own_pages_may_change_state(origin):
    response = _client().post("/api/recording/start", headers={"Origin": origin})
    assert response.status_code == 200


def test_page_served_from_an_ip_address_is_its_own_origin():
    response = _client().post(
        "/api/recording/start",
        headers={"Host": "192.168.1.20:8080", "Origin": "http://192.168.1.20:8080"},
    )
    assert response.status_code == 200


@pytest.mark.parametrize("origin", ["https://evil.example", "http://localhost:9999", "null"])
@pytest.mark.parametrize("method, path", [
    ("POST", "/api/recording/start"),
    ("DELETE", "/api/meetings/abc"),
])
def test_other_sites_cannot_change_state(origin, method, path):
    response = _client().request(method, path, headers={"Origin": origin})
    assert response.status_code == 403
    assert "Cross-site" in response.json()["detail"]


def test_cross_site_request_without_origin_is_refused():
    response = _client().post("/api/recording/start", headers={"Sec-Fetch-Site": "cross-site"})
    assert response.status_code == 403


def test_same_origin_request_without_origin_passes():
    response = _client().post("/api/recording/start", headers={"Sec-Fetch-Site": "same-origin"})
    assert response.status_code == 200


def test_reading_is_left_to_cors():
    """A cross-site GET gets an answer the browser will not hand to the page."""
    response = _client().get("/api/meetings", headers={"Origin": "https://evil.example"})
    assert response.status_code == 200


# --- WebSocket -------------------------------------------------------------
# The test client always addresses WebSockets to "testserver", so the Host
# header is given explicitly.


def test_websocket_from_own_page_connects():
    headers = {"Host": "localhost:8080", "Origin": OWN}
    with _client().websocket_connect("/ws/recording", headers=headers) as ws:
        assert ws.receive_text() == "connected"


def test_websocket_without_origin_connects():
    with _client().websocket_connect("/ws/recording", headers={"Host": "localhost:8080"}) as ws:
        assert ws.receive_text() == "connected"


def test_websocket_from_another_site_is_refused():
    headers = {"Host": "localhost:8080", "Origin": "https://evil.example"}
    with pytest.raises(WebSocketDisconnect):
        with _client().websocket_connect("/ws/recording", headers=headers):
            pass


def test_websocket_for_another_host_is_refused():
    headers = {"Host": "attacker.example:8080", "Origin": "http://attacker.example:8080"}
    with pytest.raises(WebSocketDisconnect):
        with _client().websocket_connect("/ws/recording", headers=headers):
            pass
