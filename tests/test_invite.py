"""Pasted meeting-invite data: parsing, storing and use in the pipeline."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from meeting_minutes import invite as inv
from meeting_minutes.config import AppConfig
from meeting_minutes.invite import (
    InviteData,
    InvitePerson,
    apply_to_meeting,
    candidate_names,
    extract_invite,
    merge_attendees,
    normalize_name,
    parse_attendee_list,
    render_prompt_block,
    render_rename_context,
)
from meeting_minutes.language import read_sidecar, update_sidecar

OUTLOOK_TO_LINE = (
    "Hofkens, Jurgen <jurgen.hofkens@example.com>; Pape, Johannes <johannes.pape@example.com>; "
    '"Alice Martin" <alice.martin@partner.io>; bob.stone@example.com'
)


# --- plain-code parsing --------------------------------------------------------


@pytest.mark.parametrize("raw,expected", [
    ("Hofkens, Jurgen", "Jurgen Hofkens"),
    ("Van der Berg, Anna", "Van der Berg, Anna"),  # multi-word surname: leave as is
    ("  Alice   Martin (Guest) ", "Alice Martin"),
    ('"Bob Stone"', "Bob Stone"),
])
def test_normalize_name(raw, expected):
    assert normalize_name(raw) == expected


def test_outlook_attendee_line_is_parsed_without_llm():
    people = parse_attendee_list(OUTLOOK_TO_LINE)
    assert [p.name for p in people] == ["Jurgen Hofkens", "Johannes Pape", "Alice Martin", "Bob Stone"]
    assert people[0].email == "jurgen.hofkens@example.com"
    assert people[3].email == "bob.stone@example.com"


def test_duplicate_addresses_listed_once():
    people = parse_attendee_list("A B <a@x.com>; a@x.com; A B <A@X.com>")
    assert len(people) == 1


def test_invite_prose_is_not_mistaken_for_a_list():
    body = ("Hi all, let's review the Q3 pipeline and agree the partner plan. "
            "Please bring your forecasts. Contact jurgen.hofkens@example.com with questions.")
    assert parse_attendee_list(body) is None


def test_empty_text_is_not_a_list():
    assert parse_attendee_list("   ") is None


# --- extraction ----------------------------------------------------------------


def test_attendee_text_needs_no_api_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    data = asyncio.run(extract_invite(AppConfig(), text=OUTLOOK_TO_LINE))
    assert data.source == "text" and len(data.attendees) == 4


def test_screenshot_goes_to_claude_and_is_normalised(monkeypatch):
    seen = {}

    async def fake_call(config, kind, *, text, image, media_type):
        seen.update(kind=kind, image=image, media_type=media_type)
        return {"title": "Novus deep dive", "start": "2027-01-05T09:30", "end": "2027-01-05T10:30",
                "organizer": {"name": "Ligato, Giada", "email": None},
                "attendees": [{"name": "Hofkens, Jurgen", "email": "j@x.com"}, {"name": " ", "email": None}],
                "location": None, "agenda": "Deep dive\nQ&A"}

    monkeypatch.setattr(inv, "_call_claude", fake_call)
    data = asyncio.run(extract_invite(AppConfig(), image=b"png", media_type="image/png"))
    assert seen == {"kind": "invite", "image": b"png", "media_type": "image/png"}
    assert data.source == "image" and data.title == "Novus deep dive"
    assert data.organizer.name == "Giada Ligato"
    assert [p.name for p in data.attendees] == ["Jurgen Hofkens"]  # blank name dropped
    assert data.names() == ["Giada Ligato", "Jurgen Hofkens"]


def test_screenshot_without_key_explains(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="Anthropic API key"):
        asyncio.run(extract_invite(AppConfig(), image=b"x", media_type="image/png"))


@pytest.mark.parametrize("kwargs,msg", [
    ({}, "Paste a screenshot"),
    ({"image": b"x", "media_type": "application/pdf"}, "Unsupported image"),
    ({"image": b"x" * (5 * 1024 * 1024 + 1), "media_type": "image/png"}, "larger than 5 MB"),
])
def test_bad_input_is_rejected(kwargs, msg):
    with pytest.raises(ValueError, match=msg):
        asyncio.run(extract_invite(AppConfig(), **kwargs))


def test_schema_is_strict_for_structured_outputs():
    def check(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node["additionalProperties"] is False
                assert set(node["required"]) == set(node["properties"])
            for v in node.values():
                check(v)
        elif isinstance(node, list):
            for v in node:
                check(v)
    check(inv._SCHEMA)


def test_vision_model_follows_config():
    cfg = AppConfig()
    cfg.generation.llm.primary_provider = "anthropic"
    cfg.generation.llm.model = "claude-opus-5-5"
    assert inv._vision_model(cfg) == "claude-opus-5-5"
    cfg.generation.llm.primary_provider = "openai"
    assert inv._vision_model(cfg) == inv.DEFAULT_VISION_MODEL


# --- storing on a meeting --------------------------------------------------------


def _invite(**kw):
    base = dict(title="Partner QBR", attendees=[InvitePerson(name="Alice Martin")],
                organizer=InvitePerson(name="Jurgen Hofkens"), agenda="Pipeline review")
    base.update(kw)
    return InviteData(**base)


def test_apply_invite_sets_title_only_when_none(tmp_path: Path):
    apply_to_meeting(tmp_path, "m1", _invite())
    assert read_sidecar(tmp_path, "m1")["title"] == "Partner QBR"
    update_sidecar(tmp_path, "m2", title="My own title")
    apply_to_meeting(tmp_path, "m2", _invite())
    assert read_sidecar(tmp_path, "m2")["title"] == "My own title"
    apply_to_meeting(tmp_path, "m3", _invite(), use_title=False)
    assert "title" not in read_sidecar(tmp_path, "m3")


def test_names_never_touch_the_diarization_speaker_list(tmp_path: Path):
    update_sidecar(tmp_path, "m1", speakers=["Jurgen"], speakers_complete=True)
    apply_to_meeting(tmp_path, "m1", _invite())
    apply_to_meeting(tmp_path, "m1", InviteData(kind="participants",
                                                attendees=[InvitePerson(name="Alice Martin")]))
    side = read_sidecar(tmp_path, "m1")
    assert side["speakers"] == ["Jurgen"] and side["speakers_complete"] is True


def test_participant_lists_merge_and_keep_the_invite(tmp_path: Path):
    apply_to_meeting(tmp_path, "m1", _invite())
    for names in (["Alice Martin", "Bob Stone"], ["bob stone", "Chen Li"]):
        apply_to_meeting(tmp_path, "m1", InviteData(
            kind="participants", attendees=[InvitePerson(name=n) for n in names]))
    side = read_sidecar(tmp_path, "m1")
    assert side["participants"] == ["Alice Martin", "Bob Stone", "Chen Li"]
    assert side["invite"]["title"] == "Partner QBR"


def test_candidate_names_put_joined_people_first(tmp_path: Path):
    apply_to_meeting(tmp_path, "m1", _invite())
    apply_to_meeting(tmp_path, "m1", InviteData(kind="participants",
                                                attendees=[InvitePerson(name="Chen Li")]))
    assert candidate_names(read_sidecar(tmp_path, "m1")) == ["Chen Li", "Jurgen Hofkens", "Alice Martin"]


def test_prompt_and_rename_blocks(tmp_path: Path):
    assert render_prompt_block({}) == "" and render_rename_context({}) == ""
    apply_to_meeting(tmp_path, "m1", _invite(start="2027-01-05T09:30"))
    apply_to_meeting(tmp_path, "m1", InviteData(kind="participants",
                                                attendees=[InvitePerson(name="Chen Li")]))
    side = read_sidecar(tmp_path, "m1")
    block = render_prompt_block(side)
    assert "Partner QBR" in block and "Pipeline review" in block and "Joined the call: Chen Li" in block
    assert "not from the agenda" in block  # the transcript stays the record
    ctx = render_rename_context(side)
    assert "joined the call" in ctx and "not all may have joined" in ctx


# --- API -------------------------------------------------------------------------


@pytest.fixture
def api(tmp_path, monkeypatch):
    from meeting_minutes.api.deps import get_config, get_storage
    from meeting_minutes.api.routes import invite as route

    class _Storage:
        def get_meeting(self, mid):
            return object() if mid == "m1" else None

    app = FastAPI()
    app.include_router(route.router)
    cfg = AppConfig(data_dir=str(tmp_path))
    app.dependency_overrides[get_config] = lambda: cfg
    app.dependency_overrides[get_storage] = lambda: _Storage()
    scheduled = []
    from meeting_minutes import regen
    monkeypatch.setattr(regen, "schedule_background_regen", lambda c, mid: scheduled.append(mid))
    return TestClient(app), tmp_path, scheduled


def test_parse_endpoint_with_attendee_text(api):
    c, _, _ = api
    r = c.post("/api/invite/parse", data={"kind": "invite", "text": OUTLOOK_TO_LINE})
    assert r.status_code == 200, r.text
    assert len(r.json()["attendees"]) == 4


def test_parse_endpoint_rejects_empty(api):
    c, _, _ = api
    assert c.post("/api/invite/parse", data={"kind": "invite"}).status_code == 422


def test_apply_and_read_back(api):
    c, data_dir, scheduled = api
    body = {"invite": _invite().model_dump(), "use_title": True, "regenerate": True}
    r = c.post("/api/meetings/m1/invite", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["regen_status"] is None and scheduled == []  # no transcript yet
    (data_dir / "transcripts").mkdir()
    (data_dir / "transcripts" / "m1.json").write_text("{}")
    r = c.post("/api/meetings/m1/invite", json=body)
    assert r.json()["regen_status"] == "processing" and scheduled == ["m1"]
    got = c.get("/api/meetings/m1/invite").json()
    assert got["invite"]["title"] == "Partner QBR"


def test_apply_unknown_meeting_is_404(api):
    c, _, _ = api
    r = c.post("/api/meetings/nope/invite", json={"invite": _invite().model_dump()})
    assert r.status_code == 404


# --- end to end: what reaches the model -------------------------------------------


async def test_pipeline_uses_the_pasted_invite(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from meeting_minutes.pipeline import PipelineOrchestrator
    from meeting_minutes.system2 import llm_client, router, speaker_rename
    from tests.test_system2.test_prompt_transcript import seg, write_transcript

    write_transcript(
        tmp_path,
        [seg(0, "SPEAKER_00", "Let's go through the pipeline."), seg(5, "SPEAKER_01", "Sure.")],
        {"SPEAKER_00": None, "SPEAKER_01": None},
    )
    apply_to_meeting(tmp_path, "m1", _invite(title="Zoom Interview for SE - 1234"), use_title=False)
    apply_to_meeting(tmp_path, "m1", InviteData(kind="participants",
                                                attendees=[InvitePerson(name="Chen Li")]))
    sent = {}

    async def classify(self, **kwargs):
        sent["calendar_title"] = kwargs["calendar_title"]
        return "interview", 0.9, ""

    async def rename(**kwargs):
        sent["rename_context"] = kwargs["roster"]
        return {}

    async def structured(self, prompt, system_prompt="", tool_definition=None):
        sent["prompt"] = prompt
        return SimpleNamespace(
            provider="x", model="x", input_tokens=1, output_tokens=1, cost_usd=0.0, text="",
            processing_time_seconds=1.0,
            structured_data={
                "title": "T", "summary": "S", "sentiment": "neutral", "participants": [],
                "discussion_points": [], "decisions": [], "action_items": [],
                "risks_and_concerns": [], "follow_ups": [], "parking_lot": [], "key_topics": [],
            },
        )

    monkeypatch.setattr(router.PromptRouter, "classify_with_llm", classify)
    monkeypatch.setattr(speaker_rename, "infer_speaker_names", rename)
    monkeypatch.setattr(llm_client.LLMClient, "generate_structured", structured)
    monkeypatch.setattr("meeting_minutes.pipeline._record_successful_model", lambda *a: None)
    config = AppConfig(data_dir=str(tmp_path))
    config.storage.sqlite_path = str(tmp_path / "m.db")
    await PipelineOrchestrator(config).run_generation("m1")

    assert sent["calendar_title"] == "Zoom Interview for SE - 1234"
    assert "Chen Li" in sent["rename_context"] and "Alice Martin" in sent["rename_context"]
    assert "## Meeting Invite" in sent["prompt"] and "Pipeline review" in sent["prompt"]
    # Nobody could be matched to a voice: who joined is still a participant,
    # who was only invited is not.
    minutes = json.loads((tmp_path / "minutes" / "m1.json").read_text())
    assert minutes["metadata"]["attendees"] == ["Chen Li"]


def test_apply_participants_replace_overwrites_stored_list(tmp_path):
    apply_to_meeting(tmp_path, "m1", InviteData(kind="participants", attendees=[
        InvitePerson(name="Matthias Wasser"), InvitePerson(name="Jurgen Hofkens")]))
    sidecar = apply_to_meeting(tmp_path, "m1", InviteData(kind="participants", attendees=[
        InvitePerson(name="Rodney"), InvitePerson(name="Jurgen Hofkens")]), replace=True)
    assert sidecar["participants"] == ["Rodney", "Jurgen Hofkens"]


def test_transcript_sample_adds_later_lines_naming_people():
    from meeting_minutes.system2.speaker_rename import build_transcript_sample

    segments = [{"start": i, "speaker": "SPEAKER_00", "text": "filler " * 20} for i in range(60)]
    segments.append({"start": 1820, "speaker": "SPEAKER_00", "text": "thanks Rodney, really appreciate it"})
    sample = build_transcript_sample(segments, max_chars=500, names=["Rodney", "Jurgen Hofkens"])
    assert "[30:20] SPEAKER_00: thanks Rodney" in sample
    assert "thanks Rodney" not in build_transcript_sample(segments, max_chars=500)


def test_roster_alone_reaches_the_rename_prompt():
    import asyncio
    from types import SimpleNamespace

    from meeting_minutes.system2.speaker_rename import infer_speaker_names

    calls = []

    class FakeLLM:
        async def generate(self, prompt, system_prompt=""):
            calls.append(prompt)
            return SimpleNamespace(text='{"SPEAKER_00": "Jurgen Hofkens", "SPEAKER_01": "Rodney"}')

    mapping = asyncio.run(infer_speaker_names(
        llm=FakeLLM(), current_labels=["SPEAKER_00", "SPEAKER_01"],
        transcript_sample="SPEAKER_00: thanks Rodney", external_notes="",
        roster="## People who joined the call\n- Rodney\n- Jurgen Hofkens",
        recorder_name="Jurgen Hofkens",
    ))
    assert mapping == {"SPEAKER_00": "Jurgen Hofkens", "SPEAKER_01": "Rodney"}
    assert "D. Who was in the meeting" in calls[0]
    assert "recorded by Jurgen Hofkens" in calls[0]


@pytest.mark.parametrize("known,joined,expected", [
    (["SPEAKER_00", "SPEAKER_01"], [], ["SPEAKER_00", "SPEAKER_01"]),
    (["SPEAKER_00", "SPEAKER_01"], ["Alice Martin", "Bob Stone"], ["Alice Martin", "Bob Stone"]),
    (["Alice", "SPEAKER_01"], ["Alice Martin", "Bob Stone"], ["Alice", "Bob Stone"]),
    (["Alice"], ["Alice Martin", "Alice Jones"], ["Alice", "Alice Jones"]),
    (["Alice Martin"], ["Alice", "Alice Martin"], ["Alice Martin", "Alice"]),
    (["alice martin"], ["Alice Martin", "Alice Jones"], ["alice martin", "Alice Jones"]),
])
def test_joined_people_become_attendees(known, joined, expected):
    assert merge_attendees(known, {"participants": joined}) == expected


def test_invited_people_do_not_become_attendees(tmp_path):
    side = apply_to_meeting(tmp_path, "m1", _invite())
    assert merge_attendees(["SPEAKER_00"], side) == ["SPEAKER_00"]
