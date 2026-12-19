"""MCP clients must be able to read whole transcripts, minutes and notes."""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from meeting_minutes.mcp_server.tools import PART_CHARS, _split_text
from meeting_minutes.system3.db import (
    AnnotationORM, MeetingORM, MinutesORM, TranscriptORM, get_session_factory,
)


@pytest.mark.parametrize("text", [
    "", "short", "x" * 250, "word " * 100, "One. Two three. " * 40, "Alice: hello there\n" * 50,
])
def test_split_loses_nothing(text):
    pieces = _split_text(text, 100)
    assert all(len(p) <= 100 for p in pieces)
    assert "".join("".join(pieces).split()) == "".join(text.split())


def test_split_prefers_line_ends():
    assert all(p.endswith("there") for p in _split_text("Alice: hello there\n" * 50, 100))


@pytest.fixture
def installation(tmp_path):
    """A data directory plus a server started exactly like an MCP client does."""
    (tmp_path / "config").mkdir()
    (tmp_path / "transcripts").mkdir()
    (tmp_path / "config" / "config.yaml").write_text(
        f"data_dir: {tmp_path}\nstorage:\n  sqlite_path: {tmp_path / 'm.db'}\n"
    )
    long_text = " ".join(f"word{i}" for i in range(14000))
    with get_session_factory(f"sqlite:///{tmp_path / 'm.db'}")() as s:
        for mid, text in (("long", long_text), ("labelled", "Hi. Hello."), ("short", "Just this.")):
            s.add(MeetingORM(meeting_id=mid, title=mid, meeting_type="standup"))
            s.add(TranscriptORM(meeting_id=mid, full_text=text))
        s.add(MinutesORM(meeting_id="short", summary="S", markdown_content="m" * 9000 + " END"))
        s.add(MinutesORM(
            meeting_id="long", summary="S", markdown_content=" ".join(f"min{i}" for i in range(8000)),
        ))
        s.add(AnnotationORM(
            annotation_id="b", meeting_id="long", content="x " + " ".join(f"remark{i}" for i in range(8000)),
            author="mcp", created_at=datetime.now(timezone.utc), resolved=False,
        ))
        s.add(AnnotationORM(
            annotation_id="a", meeting_id="short", content="n" * 500 + " END", author="mcp",
            created_at=datetime.now(timezone.utc), resolved=False,
        ))
        s.commit()
    now = datetime.now(timezone.utc).isoformat()
    (tmp_path / "transcripts" / "labelled.json").write_text(json.dumps({
        "schema_version": "1.0", "meeting_id": "labelled",
        "metadata": {
            "timestamp_start": now, "timestamp_end": now, "duration_seconds": 9, "language": "en",
            "transcription_engine": "x", "transcription_model": "x", "audio_file": "x",
            "recording_device": "x",
        },
        "speakers": [{"label": "SPEAKER_00", "name": "Alice"}, {"label": "SPEAKER_01", "name": "Bob"}],
        "transcript": {"full_text": "Hi. Hello.", "segments": [
            {"id": 0, "start": 0, "end": 2, "speaker": "SPEAKER_00", "text": "Hi.", "words": []},
            {"id": 1, "start": 3, "end": 5, "speaker": "SPEAKER_01", "text": "Hello.", "words": []},
        ]},
        "processing": {"created_at": now, "processing_time_seconds": 1, "pipeline_version": "x"},
    }))
    return tmp_path, long_text


async def test_whole_transcript_through_a_real_client(installation):
    root, long_text = installation
    server = StdioServerParameters(
        command=sys.executable,
        args=["-c", "from meeting_minutes.mcp_server.server import main; main()"],
        cwd=str(root),
        env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[1] / "src")},
    )
    async with stdio_client(server) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        async def call(tool, **args):
            result = await client.call_tool(tool, args)
            return result.content[0].text

        async def read_all(tool, prefix):
            words, part = [], 1
            while True:
                answer = await call(tool, meeting_id="long", part=part)
                assert len(answer) < PART_CHARS + 500
                words += [w for w in answer.split() if w.startswith(prefix)]
                if f"part={part + 1}" not in answer:
                    assert "This is the end." in answer
                    return words, part
                part += 1

        assert await read_all("get_transcript", "word") == (long_text.split(), 4)
        assert "there are 4 part(s)" in await call("get_transcript", meeting_id="long", part=5)
        assert "part 1 of 4" in await call("get_transcript", meeting_id="long")
        assert await read_all("get_meeting", "min") == ([f"min{i}" for i in range(8000)], 2)
        assert await read_all("list_notes", "remark") == ([f"remark{i}" for i in range(8000)], 3)

        assert (await call("get_transcript", meeting_id="labelled")).endswith(
            "[00:00] Alice: Hi.\n[00:03] Bob: Hello."
        )
        assert await call("get_transcript", meeting_id="short") == "# Transcript: short\n\nJust this."
        assert " END" in await call("get_meeting", meeting_id="short")
        assert " END" in await call("list_notes", meeting_id="short")
