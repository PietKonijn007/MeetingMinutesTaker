"""Reviewed action items survive regeneration (issue #56)."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from meeting_minutes.config import AppConfig
from meeting_minutes.models import ActionItem, LLMUsage, MinutesJSON, MinutesMetadata
from meeting_minutes.pipeline import PipelineOrchestrator
from meeting_minutes.system3.action_merge import reviewed_items, reviewed_items_guide, similarity
from meeting_minutes.system3.db import ActionItemORM, ActionItemOriginORM, get_session_factory
from meeting_minutes.system3.storage import StorageEngine

MD = "# T\n\n## Summary\n\nS\n\n## Decisions\n\n- none\n"


@pytest.fixture
def env(tmp_path):
    config = AppConfig(data_dir=str(tmp_path))
    config.storage.sqlite_path = str(tmp_path / "m.db")
    (tmp_path / "minutes").mkdir()
    return PipelineOrchestrator(config), get_session_factory(f"sqlite:///{tmp_path / 'm.db'}"), tmp_path


async def generate(env, *actions, meeting_id="m1"):
    """Write minutes as the LLM step would, then ingest them."""
    orchestrator, _, root = env
    minutes = MinutesJSON(
        meeting_id=meeting_id, generated_at=datetime.now(timezone.utc), meeting_type="standup",
        metadata=MinutesMetadata(title="T", date="2026-01-01", duration="30 minutes", attendees=["Jon"]),
        summary="S", sections=[], decisions=[], key_topics=[], minutes_markdown=MD,
        action_items=[ActionItem(description=d, owner=o) for d, o in actions],
        llm=LLMUsage(provider="p", model="m", tokens_used={}, cost_usd=0, processing_time_seconds=1),
        structured_data={},
    )
    (root / "minutes" / f"{meeting_id}.json").write_text(minutes.model_dump_json())
    (root / "minutes" / f"{meeting_id}.md").write_text(MD)
    await orchestrator.run_ingestion(meeting_id)


def edit(env, current, /, **values):
    with env[1]() as s:
        item = s.query(ActionItemORM).filter_by(description=current).one()
        StorageEngine(s).update_action_item(item.action_item_id, **values)


def stored(env, meeting_id="m1"):
    with env[1]() as s:
        return sorted(
            (i.description, i.owner, i.proposal_state, i.status)
            for i in s.query(ActionItemORM).filter_by(meeting_id=meeting_id)
        )


async def test_reviewed_items_survive_and_new_ones_are_proposed(env):
    await generate(env, ("Send deck", "Jon"), ("Book the room", "Ann"), ("Call Acme", "Ann"), ("Old idea", None))
    edit(env, "Send deck", description="Send deck to the CFO by email", due_date="2026-02-01",
         proposal_state="confirmed", status="done")
    edit(env, "Book the room", proposal_state="rejected")
    edit(env, "Call Acme", proposal_state="confirmed")
    with env[1]() as s:
        ids = {i.description: i.action_item_id for i in reviewed_items(s, "m1")}

    # "Call Acme" is not extracted this time; "Old idea" was never reviewed.
    await generate(env, ("Send the deck", "Jon"), ("Book a room", "Ann"), ("Hire a tester", "Jon"))

    assert stored(env) == [
        ("Book the room", "Ann", "rejected", "open"),
        ("Call Acme", "Ann", "confirmed", "open"),
        ("Hire a tester", "Jon", "proposed", "open"),
        ("Send deck to the CFO by email", "Jon", "confirmed", "done"),
    ]
    with env[1]() as s:
        assert {i.description: i.action_item_id for i in reviewed_items(s, "m1")} == ids
        assert s.get(ActionItemORM, ids["Send deck to the CFO by email"]).due_date == "2026-02-01"
        assert s.query(ActionItemOriginORM).count() == 4

    before = stored(env)
    await env[0].run_ingestion("m1")  # e.g. mm repair
    assert stored(env) == before


async def test_files_and_search_match_the_database(env):
    await generate(env, ("Send deck", "Jon"))
    edit(env, "Send deck", proposal_state="confirmed")
    await generate(env, ("Send the deck", "Jon"), ("Hire a tester", None))
    root = env[2]
    saved = json.loads((root / "minutes" / "m1.json").read_text())["action_items"]
    assert sorted((a["description"], a["proposal_state"]) for a in saved) == [
        ("Hire a tester", "proposed"), ("Send deck", "confirmed"),
    ]
    markdown = (root / "minutes" / "m1.md").read_text()
    assert "Send deck" in markdown and "Hire a tester" not in markdown


async def test_edited_proposal_is_kept_as_a_proposal(env):
    await generate(env, ("Send deck", "Jon"))
    edit(env, "Send deck", description="Send the final slides")
    await generate(env, ("Send deck", "Jon"))
    assert stored(env) == [("Send the final slides", "Jon", "proposed", "open")]


async def test_naming_a_speaker_updates_the_owner(env):
    await generate(env, ("Send deck", "SPEAKER_00"))
    edit(env, "Send deck", proposal_state="confirmed")
    await generate(env, ("Send deck", "Alice"))
    assert stored(env) == [("Send deck", "Alice", "confirmed", "open")]


async def test_same_task_for_two_people(env):
    await generate(env, ("Review the contract", "Ann"), ("Review the contract", "Jon"))
    with env[1]() as s:
        s.query(ActionItemORM).filter_by(owner="Jon").update({"proposal_state": "confirmed"})
        s.commit()
    await generate(env, ("Review the contract", "Ann"), ("Review the contract", "Jon"))
    assert stored(env) == [
        ("Review the contract", "Ann", "proposed", "open"),
        ("Review the contract", "Jon", "confirmed", "open"),
    ]


async def test_other_meetings_are_untouched(env):
    await generate(env, ("Send deck", "Jon"))
    edit(env, "Send deck", proposal_state="confirmed")
    await generate(env, ("Send deck", "Jon"), meeting_id="m2")
    assert stored(env, "m2") == [("Send deck", "Jon", "proposed", "open")]
    with env[1]() as s:
        StorageEngine(s).delete_meeting("m1")
        assert s.query(ActionItemOriginORM).filter_by(meeting_id="m1").count() == 0


async def test_items_from_before_this_feature(env):
    """No stored original wording: match on the current text."""
    await generate(env, ("Send deck", "Jon"), ("Book room", "Ann"))
    edit(env, "Send deck", proposal_state="confirmed")
    with env[1]() as s:
        s.query(ActionItemOriginORM).delete()
        s.commit()
    await generate(env, ("Send the deck", "Jon"), ("Book room", "Ann"))
    assert stored(env) == [
        ("Book room", "Ann", "proposed", "open"), ("Send deck", "Jon", "confirmed", "open"),
    ]


@pytest.mark.parametrize("a,b,same", [
    ("Send the deck to Bob", "Send deck to Bob.", True),
    ("Schedule a follow-up with Acme", "Schedule follow-up meeting with Acme", True),
    ("Stuur de presentatie naar Jan", "Stuur presentatie naar Jan", True),
    ("Send deck to Bob", "Send deck to Carol", False),
    ("Review Q3 budget", "Review Q4 budget", False),
    ("Call Acme", "Email Acme", False),
    ("", "", False),
])
def test_similarity(a, b, same):
    assert (similarity(a, b) >= 0.75) is same


async def test_llm_is_told_about_reviewed_items(env):
    await generate(env, ("Send deck", "Jon"), ("Book room", "Ann"), ("Untouched", None))
    assert env[0]._reviewed_actions_guide("m1") == ""
    edit(env, "Send deck", proposal_state="confirmed")
    edit(env, "Book room", proposal_state="rejected")
    guide = env[0]._reviewed_actions_guide("m1")
    accepted, rejected = guide.split("The user rejected")
    assert "- Send deck" in accepted and "- Book room" in rejected and "Untouched" not in guide
    assert reviewed_items_guide([]) == ""
