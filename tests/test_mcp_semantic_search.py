"""The semantic_search tool, through a real MCP client with a fake model."""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from sqlalchemy import text

from meeting_minutes.system3.db import ActionItemORM, MeetingORM, PersonORM, get_session_factory

SERVER = """
import os, sys
from meeting_minutes.embeddings import EmbeddingEngine
W = ["slow", "budget"]
def embed(self, texts):
    return [[1.0 if i < 2 and W[i] in t.lower() else 0.0 for i in range(384)] for t in texts]
def query(self, q):
    if os.environ.get("BROKEN"):
        raise RuntimeError("no model")
    print("library noise on stdout")
    return embed(self, [q.replace("scaling", "slow")])[0]
EmbeddingEngine.embed_texts, EmbeddingEngine.embed_query = embed, query
if sys.argv[1:] == ["index"]:
    from pathlib import Path
    from meeting_minutes.system3.db import get_session_factory
    from meeting_minutes.config import AppConfig
    with get_session_factory("sqlite:///m.db")() as s:
        for m in ("m1", "m2"):
            EmbeddingEngine(AppConfig()).index_meeting(m, s, Path("."))
else:
    from meeting_minutes.mcp_server.server import main
    main()
"""


@pytest.fixture
def server(tmp_path):
    import subprocess

    (tmp_path / "config").mkdir()
    (tmp_path / "minutes").mkdir()
    (tmp_path / "config" / "config.yaml").write_text(
        f"data_dir: {tmp_path}\nstorage:\n  sqlite_path: {tmp_path / 'm.db'}\n"
    )
    with get_session_factory(f"sqlite:///{tmp_path / 'm.db'}")() as s:
        try:
            s.execute(text("SELECT vec_version()"))
        except Exception:
            pytest.skip("sqlite-vec not available")
        for mid, title, month in (("m1", "Platform sync", 1), ("m2", "Finance", 3)):
            s.add(MeetingORM(meeting_id=mid, title=title, meeting_type="standup", date=datetime(2026, month, 1)))
        s.flush()
        finance = s.get(MeetingORM, "m2")
        finance.attendees.append(PersonORM(person_id="p", name="Ann Lee"))
        s.add(ActionItemORM(
            action_item_id="a", meeting_id="m2", description="Check the budget", owner="Bob",
            proposal_state="confirmed",
        ))
        s.commit()
    for mid, month, summary in (("m1", 1, "The system got slow under load"), ("m2", 3, "The budget was approved")):
        (tmp_path / "minutes" / f"{mid}.json").write_text(json.dumps({
            "metadata": {"date": f"2026-0{month}-01"}, "meeting_type": "standup", "summary": summary,
        }))
    (tmp_path / "server.py").write_text(SERVER)
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).parents[1] / "src")}
    subprocess.run([sys.executable, "server.py", "index"], cwd=tmp_path, env=env, check=True)

    def parameters(**extra):
        return StdioServerParameters(
            command=sys.executable, args=["server.py"], cwd=str(tmp_path), env={**env, **extra}
        )
    return parameters


async def test_finds_passages_by_meaning(server):
    async with stdio_client(server()) as (read, write), ClientSession(read, write) as client:
        await client.initialize()
        assert "semantic_search" in {t.name for t in (await client.list_tools()).tools}

        async def ask(**args):
            return (await client.call_tool("semantic_search", args)).content[0].text

        answer = await ask(query="scaling problems", limit=1)
        assert "**Platform sync** (standup, 2026-01-01) — summary" in answer
        assert "`m1`" in answer and "The system got slow under load" in answer and "Finance" not in answer

        assert "— confirmed action" in await ask(query="budget", kinds=["action_item"])
        by_person = await ask(query="scaling", person="ann")
        assert "Finance" in by_person and "Platform" not in by_person
        assert "Platform" not in await ask(query="scaling", after="2026-02-01")
        assert "No passages found" in await ask(query="scaling", before="2025-01-01")
        assert "Invalid 'after' date" in await ask(query="x", after="last week")
        assert "Please give" in await ask(query="  ")


async def test_other_tools_work_without_the_model(server):
    async with stdio_client(server(BROKEN="1")) as (read, write), ClientSession(read, write) as client:
        await client.initialize()
        answer = await client.call_tool("semantic_search", {"query": "x"})
        assert "semantic search is unavailable: no model" in answer.content[0].text
        meetings = await client.call_tool("list_meetings", {})
        assert "Platform sync" in meetings.content[0].text
