"""Actions, filters, notes and resources, through a real MCP client."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from sqlalchemy import text
from typer.testing import CliRunner

from meeting_minutes.system3.db import (
    ActionItemORM, AnnotationORM, DecisionORM, MeetingORM, MinutesORM, PersonORM, get_session_factory,
)
from meeting_minutes.system3.storage import MeetingFilters, StorageEngine, matching_names

YESTERDAY = (date.today() - timedelta(days=1)).isoformat()
MARKDOWN = "# New sync\n\n## Action Items\n\n- [ ] Send report — Owner: Sarah Chen\n\n## Decisions\n\n- Go\n"


@pytest.fixture
def db(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "minutes").mkdir()
    (tmp_path / "config" / "config.yaml").write_text(
        f"data_dir: {tmp_path}\nstorage:\n  sqlite_path: {tmp_path / 'm.db'}\n"
    )
    factory = get_session_factory(f"sqlite:///{tmp_path / 'm.db'}")
    with factory() as s:
        sarah, bob = PersonORM(person_id="p1", name="Sarah Chen"), PersonORM(person_id="p2", name="Bob Stone")
        for mid, when, people in (
            ("old", datetime(2026, 1, 5, 10), [bob]), ("new", datetime(2026, 3, 2, 14), [sarah, bob]),
        ):
            s.add(MeetingORM(meeting_id=mid, title=f"{mid.title()} sync", meeting_type="standup", date=when, attendees=people))
            s.add(MinutesORM(meeting_id=mid, summary="S", markdown_content=MARKDOWN))
            s.add(DecisionORM(decision_id=f"d-{mid}", meeting_id=mid, description=f"Decision {mid}", made_by="Sarah Chen"))
            s.execute(
                text("INSERT INTO meetings_fts(meeting_id, title, transcript_text, minutes_text) VALUES (:m, :m, '', 'words')"),
                {"m": mid},
            )
        for aid, status, state, owner, due in (
            ("a-open", "open", "confirmed", "Sarah Chen", YESTERDAY),
            ("a-busy", "in_progress", "confirmed", "Bob Stone", "next week"),
            ("a-done", "done", "confirmed", "Sarah Chen", YESTERDAY),
            ("a-prop", "open", "proposed", "SPEAKER_01", None),
            ("a-prop2", "done", "proposed", "Bob Stone", None),
            ("a-rej", "open", "rejected", "Bob Stone", None),
        ):
            s.add(ActionItemORM(
                action_item_id=aid, meeting_id="new", description=f"Task {aid}", owner=owner,
                status=status, proposal_state=state, due_date=due,
            ))
        s.commit()
    (tmp_path / "minutes" / "new.md").write_text(MARKDOWN)
    (tmp_path / "minutes" / "new.json").write_text(json.dumps({"meeting_id": "new", "action_items": []}))
    return tmp_path, factory


@asynccontextmanager
async def connect(root, start="main()"):
    server = StdioServerParameters(
        command=sys.executable,
        args=["-c", f"from meeting_minutes.mcp_server.server import main; {start}"],
        cwd=str(root),
        env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[1] / "src")},
    )
    async with stdio_client(server) as (read, write), ClientSession(read, write) as client:
        hello = await client.initialize()

        async def ask(tool, error=False, **args):
            result = await client.call_tool(tool, args)
            answer = result.content[0].text
            assert result.isError == error, answer
            return answer

        ask.client, ask.instructions = client, hello.instructions
        yield ask


def ids(answer):
    return {word.strip("`") for word in answer.split() if word.startswith("`a-")}


async def test_lists_and_filters(db):
    async with connect(db[0]) as ask:
        default = await ask("list_action_items")
        assert ids(default) == {"a-open", "a-busy"}
        assert "OVERDUE" in default and "2 more wait for review" in default and "New sync (2026-03-02)" in default
        assert ids(await ask("list_action_items", proposal_state="proposed")) == {"a-prop", "a-prop2"}
        assert len(ids(await ask("list_action_items", proposal_state="all"))) == 6
        assert ids(await ask("list_action_items", status="all")) == {"a-open", "a-busy", "a-done"}
        assert ids(await ask("list_action_items", status="done")) == {"a-done"}
        assert ids(await ask("list_action_items", overdue=True)) == {"a-open"}
        assert ids(await ask("list_action_items", owner="sarah")) == {"a-open"}
        assert ids(await ask("list_action_items", meeting_id="old")) == set()
        assert "Known names: Bob Stone, SPEAKER_01, Sarah Chen" in await ask("list_action_items", error=True, owner="Zed")

        decisions = await ask("list_decisions", made_by="chen")
        assert decisions.index("Decision new") < decisions.index("Decision old")
        assert "Decision new" not in await ask("list_decisions", before="2026-01-05")

        assert "Old sync" not in await ask("list_meetings", person="sarah")
        assert "Found 2 meetings" in await ask("list_meetings", person="Bob", before="2026-03-02")
        assert "`new`" in await ask("search", query="words before:2026-03-02")
        await ask("list_meetings", error=True, after="yesterday")
        await ask("get_meeting", error=True, meeting_id="nope")

        for uri, expected in (("meetings://recent", "New sync"), ("meetings://actions/open", "Task a-open")):
            assert expected in (await ask.client.read_resource(uri)).contents[0].text


async def test_review_add_and_update(db):
    root, factory = db

    def stored(item_id):
        with factory() as s:
            i = s.get(ActionItemORM, item_id)
            return i.proposal_state, i.status, i.description, i.owner, i.due_date

    untouched = stored("a-prop")
    async with connect(root) as ask:
        good = {"action_item_id": "a-prop", "decision": "confirm", "owner": "bob", "due_date": "2027-01-10"}
        for bad in (
            {"action_item_id": "nope", "decision": "reject"},
            {"action_item_id": "a-prop2", "decision": "confirm", "due_date": "next friday"},
            {"action_item_id": "a-prop2", "decision": "confirm", "description": " "},
            {"action_item_id": "a-prop2", "decision": "maybe"},
            good,
        ):
            await ask("review_action_items", error=True, reviews=[good, bad])
            assert stored("a-prop") == untouched

        answer = await ask("review_action_items", reviews=[
            {**good, "description": "Call the client"}, {"action_item_id": "a-prop2", "decision": "reject"},
        ])
        assert "0 action items still wait for review" in answer
        assert stored("a-prop") == ("confirmed", "open", "Call the client", "Bob Stone", "2027-01-10")
        assert stored("a-prop2")[0] == "rejected"

        added = await ask("add_action_item", meeting_id="new", description="Book a room", owner="Zoë")
        assert "Book a room @Zoë" in added and "State: confirmed" in added
        await ask("add_action_item", error=True, meeting_id="nope", description="x")
        await ask("add_action_item", error=True, meeting_id="new", description="x", colour="red")

        await ask("update_action_item", action_item_id="a-open", status="done", due_date="")
        assert stored("a-open")[1] == "done" and stored("a-open")[4] is None
        await ask("update_action_item", error=True, action_item_id="a-open", due_date="soon")
        await ask("update_action_item", error=True, action_item_id="a-open")

        # The minutes, and what search and the app read, follow every change.
        minutes = (root / "minutes" / "new.md").read_text()
        assert "- [ ] Call the client — Owner: Bob Stone (Due: 2027-01-10)" in minutes
        assert "- [x] Task a-open" in minutes and "Book a room" in minutes and "a-prop2" not in minutes
        assert len(json.loads((root / "minutes" / "new.json").read_text())["action_items"]) == 7
        assert "Call the client" in await ask("get_meeting", meeting_id="new")
        assert "`new`" in await ask("search", query="room")


CHANGES = {
    "review_action_items": {"reviews": [{"action_item_id": "a-prop", "decision": "confirm"}]},
    "add_action_item": {"meeting_id": "new", "description": "x"},
    "update_action_item": {"action_item_id": "a-open", "status": "done"},
    "post_note": {"meeting_id": "new", "content": "x"},
    "resolve_note": {"note_id": "n"},
}
READS = {
    "list_meetings": {}, "get_meeting": {"meeting_id": "new"}, "search": {"query": "words"},
    "list_action_items": {"proposal_state": "all"}, "list_decisions": {}, "list_notes": {}, "list_series": {},
    "one_on_one_prep": {"person": "Sarah"},
}


def everything_stored(root):
    """The whole database and every minutes file."""
    with sqlite3.connect(root / "m.db") as raw:
        tables = [t for (t,) in raw.execute("SELECT name FROM sqlite_master WHERE type='table' AND sql NOT LIKE '%vec0%'")]
        rows = {t: raw.execute(f'SELECT * FROM "{t}"').fetchall() for t in tables}
    return rows, {f.name: f.read_text() for f in (root / "minutes").iterdir()}


@pytest.mark.parametrize("how", ["setting", "option"])
async def test_read_only(db, how):
    root, factory = db
    with factory() as s:
        s.add(AnnotationORM(annotation_id="n", meeting_id="new", content="Hi", created_at=datetime(2026, 3, 2)))
        s.commit()
    if how == "setting":
        with open(root / "config" / "config.yaml", "a") as f:
            f.write("mcp:\n  read_only: true\n")
    before = everything_stored(root)
    async with connect(root, "main(read_only=True)" if how == "option" else "main()") as ask:
        assert "read-only" in ask.instructions
        offered = {t.name for t in (await ask.client.list_tools()).tools}
        assert offered == {*READS, "get_transcript", "semantic_search"}
        for tool, args in READS.items():
            await ask(tool, **args)
        assert "New sync" in (await ask.client.read_resource("meetings://recent")).contents[0].text
        for tool, args in CHANGES.items():
            assert "read-only" in await ask(tool, error=True, **args)
    assert everything_stored(root) == before


async def test_read_only_setting_reaches_an_open_session(db):
    root, _ = db
    config = root / "config" / "config.yaml"
    writable = config.read_text()
    async with connect(root) as ask:
        assert ask.instructions is None
        tools = {t.name: t.annotations.readOnlyHint for t in (await ask.client.list_tools()).tools}
        assert {name for name, reads in tools.items() if not reads} == set(CHANGES)
        config.write_text(writable + "mcp:\n  read_only: true\n")
        before = everything_stored(root)
        await ask("post_note", error=True, meeting_id="new", content="x")
        assert everything_stored(root) == before
        config.write_text(writable)
        await ask("post_note", meeting_id="new", content="x")
        assert everything_stored(root) != before


async def test_notes_can_be_resolved(db):
    root, factory = db
    async with connect(root) as ask:
        await ask("post_note", meeting_id="new", content="Check the budget", label="question")
        with factory() as s:
            note_id = s.query(AnnotationORM).one().annotation_id
        assert note_id in await ask("list_notes")
        await ask("resolve_note", note_id=note_id)
        assert "No notes found" in await ask("list_notes")
        await ask("resolve_note", note_id=note_id, resolved=False)
        assert note_id in await ask("list_notes", meeting_id="new")
        await ask("resolve_note", error=True, note_id="nope")


def test_notes_api(db):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from meeting_minutes.api.deps import get_db_session
    from meeting_minutes.api.routes.notes import router

    app = FastAPI()
    app.include_router(router)
    _, factory = db
    with factory() as session:
        session.add(AnnotationORM(
            annotation_id="n", meeting_id="new", content="Hi", created_at=datetime(2026, 3, 2, tzinfo=timezone.utc),
        ))
        session.commit()
        app.dependency_overrides[get_db_session] = lambda: session
        client = TestClient(app)
        assert client.get("/api/meetings/new/notes").json() == [{
            "note_id": "n", "content": "Hi", "label": None,
            "created_at": "2026-03-02T00:00:00+00:00", "resolved": False,
        }]
        assert client.patch("/api/notes/n", json={"resolved": True}).json()["resolved"] is True
        assert client.get("/api/meetings/old/notes").json() == []
        assert client.patch("/api/notes/x", json={"resolved": True}).status_code == 404

        StorageEngine(session).delete_meeting("new")
        assert session.query(AnnotationORM).count() == 0


def test_attendee_filter_counts_and_pages(db):
    with db[1]() as s:
        storage = StorageEngine(s)
        assert [m.meeting_id for m in storage.list_meetings(filters=MeetingFilters(attendee="Sarah"))] == ["new"]
        assert storage.count_meetings(MeetingFilters(attendee="Sarah")) == 1
        assert storage.count_meetings(MeetingFilters(attendee="nobody")) == 0
        assert storage.count_meetings() == 2


def test_matching_names():
    names = ["Sarah Chen", "Joanna Park", "Ann Lee", None]
    assert matching_names(names, "chen") == ["Sarah Chen"]
    assert matching_names(names, "Chen, Sarah") == ["Sarah Chen"]
    assert matching_names(names, "ann") == ["Ann Lee"]
    assert matching_names(names, " ") == []


def test_mcp_command_uses_the_config_of_the_installation(tmp_path, monkeypatch):
    """Not the one of the project that the client happens to be opened in."""
    import meeting_minutes.mcp_server.server as server
    from meeting_minutes.system3 import cli

    monkeypatch.chdir(tmp_path)
    install = tmp_path / "install"
    (install / "config").mkdir(parents=True)
    (install / "config" / "config.yaml").write_text("{}")
    monkeypatch.setattr(cli, "__file__", str(install / "src" / "meeting_minutes" / "system3" / "cli.py"))
    started_in = []
    monkeypatch.setattr(server, "main", lambda read_only: started_in.append((Path.cwd(), read_only)))
    assert CliRunner().invoke(cli.app, ["mcp"]).exit_code == 0
    assert CliRunner().invoke(cli.app, ["mcp", "--read-only"]).exit_code == 0
    assert started_in == [(install.resolve(), False), (install.resolve(), True)]
