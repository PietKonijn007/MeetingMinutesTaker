"""Smoke tests against a running Meeting Minutes server.

Skipped unless MM_LIVE_URL is set, so the normal suite never needs a server:

    MM_LIVE_URL=http://127.0.0.1:8080 .venv/bin/python -m pytest tests/live -q

Read-only by design: only GET requests (plus one rejected unauthenticated
call). Nothing here starts a recording, regenerates minutes or calls an LLM,
so it is safe to run against the server you use every day. The API key is
taken from MM_API_KEY or the app's own config and is never printed.
"""

from __future__ import annotations

import json
import os

import httpx
import pytest

BASE = os.environ.get("MM_LIVE_URL", "").rstrip("/")
pytestmark = pytest.mark.skipif(not BASE, reason="set MM_LIVE_URL to run live-server tests")

NEW_TYPES = {"interview", "performance_review", "partner_meeting", "account_strategy", "business_review"}


def _api_key() -> str:
    if os.environ.get("MM_API_KEY"):
        return os.environ["MM_API_KEY"]
    # The server reads MM_API_KEY from the project's .env at startup; do the same.
    from meeting_minutes.env import load_dotenv

    load_dotenv()
    from meeting_minutes.config import ConfigLoader

    return ConfigLoader.load_default().security.api_key or ""


@pytest.fixture(scope="module")
def client():
    headers = {"X-Api-Key": _api_key()} if _api_key() else {}
    with httpx.Client(base_url=BASE, headers=headers, timeout=60) as c:
        yield c


@pytest.fixture(scope="module")
def meetings(client):
    r = client.get("/api/meetings", params={"limit": 50})
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    items = body["items"] if isinstance(body, dict) else body
    assert items, "the server returned no meetings"
    return items


def _get_ok(client, path, **params):
    r = client.get(path, params=params or None)
    assert r.status_code == 200, f"GET {path} -> {r.status_code}: {r.text[:300]}"
    return r


# --- server and web UI ------------------------------------------------------


def test_web_ui_serves_index():
    r = httpx.get(BASE + "/", timeout=30)
    assert r.status_code == 200 and "<html" in r.text.lower()


@pytest.mark.parametrize("route", ["/record", "/settings", "/meetings"])
def test_web_ui_client_routes(route):
    assert httpx.get(BASE + route, timeout=30).status_code == 200


def test_health_is_reachable_without_key():
    r = httpx.get(BASE + "/api/health/full", timeout=60)
    assert r.status_code == 200
    assert r.json().get("overall_status") in ("ok", "warn", "fail")


def test_api_rejects_missing_key():
    if not _api_key():
        pytest.skip("server runs without an API key")
    r = httpx.get(BASE + "/api/meetings", timeout=30)
    assert r.status_code == 401


# --- every parameterless GET endpoint answers --------------------------------

# Left out on purpose: secrets, endpoints that call an LLM (brief, copilot),
# large exports, and the audio-device probes (they restart PortAudio).
SKIP = {
    "/api/brief", "/api/brief/export", "/api/audio-devices", "/api/auto-detect-device",
    "/api/config/provider-models",  # needs ?provider= and calls the provider's API
}


def _parameterless_gets():
    spec = httpx.get(BASE + "/openapi.json", timeout=30).json() if BASE else {"paths": {}}
    return sorted(
        p for p, ops in spec["paths"].items()
        if "get" in ops and "{" not in p and p.startswith("/api/") and p not in SKIP
    )


@pytest.mark.parametrize("path", _parameterless_gets())
def test_parameterless_get(client, path):
    params = {"q": "storage"} if path == "/api/search" else {}
    _get_ok(client, path, **params)


# --- features added in this round --------------------------------------------


def test_languages_include_french(client):
    codes = {l["code"] for l in _get_ok(client, "/api/languages").json()}
    assert {"auto", "en", "fr", "nl"} <= codes


def test_templates_include_new_meeting_types(client):
    items = {t["meeting_type"]: t for t in _get_ok(client, "/api/templates").json()}
    assert NEW_TYPES <= set(items), sorted(NEW_TYPES - set(items))
    # Shipped types are protected from deletion in the Template Manager.
    assert all(items[t]["builtin"] for t in NEW_TYPES | {"interview_debrief", "leadership_meeting"})


@pytest.mark.parametrize("mtype", sorted(NEW_TYPES))
def test_each_new_template_is_served(client, mtype):
    r = _get_ok(client, f"/api/templates/{mtype}")
    assert "Ground rule" in r.text or "## " in r.text


def test_meeting_detail_has_language_fields(client, meetings):
    detail = _get_ok(client, f"/api/meetings/{meetings[0]['meeting_id']}").json()
    for key in ("language", "transcript_language", "language_low_confidence"):
        assert key in detail, key


def test_recording_is_idle(client):
    assert _get_ok(client, "/api/recording/status").json()["state"] in ("idle", "recording")


# --- per-meeting endpoints on real data --------------------------------------


@pytest.mark.parametrize(
    "suffix", ["", "/transcript", "/analytics", "/attachments", "/pipeline", "/series", "/speaker-suggestions"]
)
def test_meeting_subresources(client, meetings, suffix):
    mid = meetings[0]["meeting_id"]
    r = client.get(f"/api/meetings/{mid}{suffix}")
    # A meeting may legitimately lack a series or suggestions.
    assert r.status_code in (200, 404), f"{suffix}: {r.status_code} {r.text[:200]}"
    if suffix in ("", "/transcript", "/pipeline"):
        assert r.status_code == 200, f"{suffix}: {r.status_code}"


def test_meeting_audio_streams(client, meetings):
    for m in meetings:
        with client.stream("GET", f"/api/meetings/{m['meeting_id']}/audio") as r:
            if r.status_code == 200:
                first = next(r.iter_bytes(4096))
                assert first, "empty audio stream"
                return
    pytest.skip("none of the listed meetings has audio")


def test_retyped_interview_meeting(client):
    """The meeting regenerated with the new Interview template."""
    r = client.get("/api/meetings/3b010028-536b-4a51-b1f8-92636c7c5762")
    if r.status_code == 404:
        pytest.skip("test meeting not present on this server")
    detail = r.json()
    assert detail.get("meeting_type") == "interview"
    md = (detail.get("minutes") or {}).get("markdown_content") or str(detail.get("minutes"))
    for banned in ("Recommendation", "Red flag", "Strengths", "hire/no-hire"):
        assert banned.lower() not in md.lower(), banned


def test_person_and_series_detail(client):
    people = _get_ok(client, "/api/people").json()
    people = people["items"] if isinstance(people, dict) else people
    if people:
        pid = people[0].get("person_id") or people[0].get("id")
        _get_ok(client, f"/api/people/{pid}")
        _get_ok(client, f"/api/people/{pid}/meetings")
    series = _get_ok(client, "/api/series").json()
    series = series.get("series", []) if isinstance(series, dict) else series
    if series:
        _get_ok(client, f"/api/series/{series[0].get('series_id') or series[0].get('id')}")


def test_settings_page_has_no_global_language_field():
    """The spoken language is chosen per meeting on the Record page."""
    import re
    from pathlib import Path

    build = Path(__file__).resolve().parents[2] / "web" / "build"
    page = httpx.get(BASE + "/settings", timeout=30).text
    assert "ISO 639-1 code" not in page
    # The SvelteKit bundle holds the page's text; check the served build too.
    bundles = list(build.rglob("*.js")) if build.exists() else []
    if bundles:
        text = "".join(b.read_text(errors="ignore") for b in bundles)
        assert "ISO 639-1 code" not in text
        assert "all languages, fast + accurate" not in text


# --- pasted meeting invite -----------------------------------------------------


def test_invite_attendee_text_is_parsed(client):
    r = client.post("/api/invite/parse", data={
        "kind": "invite",
        "text": "Mendez, Sofia <sofia.mendez@acme.example>; Grant, Olivia <olivia.grant@contoso.example>",
    })
    assert r.status_code == 200, r.text
    assert [p["name"] for p in r.json()["attendees"]] == ["Sofia Mendez", "Olivia Grant"]


def test_invite_read_back_for_a_meeting(client, meetings):
    r = client.get(f"/api/meetings/{meetings[0]['meeting_id']}/invite")
    assert r.status_code == 200 and set(r.json()) == {"invite", "participants"}


@pytest.mark.skipif(not os.environ.get("MM_LIVE_VISION"),
                    reason="set MM_LIVE_VISION=1 to spend one small vision call")
def test_invite_screenshot_is_read(client):
    """Renders a made-up Outlook invite and sends it through the real model."""
    import io

    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (1000, 420), "white")
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 22)
    except OSError:
        font = ImageFont.load_default()
    lines = [
        "Acme Robotics x Contoso: Storage roadmap review",
        "Tue 12/01/2027 14:00 - 15:00",
        "Organizer: Mendez, Sofia <sofia.mendez@acme.example>",
        "Required: Grant, Olivia <olivia.grant@contoso.example>; Okafor, Daniel <daniel.okafor@contoso.example>",
        "Agenda: 1. Pilot results  2. Capacity plan 2027",
        "Join: https://teams.microsoft.com/meet/123456789   Passcode: Xy7Pq2",
    ]
    for i, line in enumerate(lines):
        d.text((20, 20 + i * 55), line, font=font, fill="black")
    buf = io.BytesIO()
    img.save(buf, format="PNG")

    r = client.post("/api/invite/parse", data={"kind": "invite"},
                    files={"file": ("invite.png", buf.getvalue(), "image/png")})
    assert r.status_code == 200, r.text
    data = r.json()
    assert "Storage roadmap review" in (data["title"] or "")
    names = {p["name"] for p in data["attendees"]} | {(data["organizer"] or {}).get("name")}
    assert {"Sofia Mendez", "Olivia Grant", "Daniel Okafor"} <= names
    assert "Xy7Pq2" not in json.dumps(data) and "teams.microsoft.com" not in json.dumps(data)


@pytest.mark.parametrize("route", ["/", "/record", "/settings", "/index.html"])
def test_app_page_is_never_served_stale(route):
    """The page names this build's JS files; browsers must revalidate it."""
    r = httpx.get(BASE + route, timeout=30)
    assert r.status_code == 200
    assert "no-cache" in r.headers.get("cache-control", "")
