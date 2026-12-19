"""The LLM must see who said what (issue #55)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from meeting_minutes.config import AppConfig
from meeting_minutes.models import TranscriptSegment
from meeting_minutes.pipeline import PipelineOrchestrator
from meeting_minutes.system2 import llm_client, router
from meeting_minutes.system2.ingest import TranscriptIngester
from meeting_minutes.system2.prompt_transcript import render_labelled_transcript
from meeting_minutes.system2.transcript_parser import parse_uploaded_transcript


def seg(start, speaker, text, end=None):
    return TranscriptSegment(
        id=0, start=start, end=start + 3 if end is None else end, speaker=speaker, text=text
    )


def write_transcript(tmp_path, segments, speakers):
    path = tmp_path / "transcripts" / "m1.json"
    path.parent.mkdir(exist_ok=True)
    now = datetime.now(timezone.utc).isoformat()
    path.write_text(json.dumps({
        "schema_version": "1.0",
        "meeting_id": "m1",
        "metadata": {
            "timestamp_start": now, "timestamp_end": now, "duration_seconds": 60, "language": "en",
            "transcription_engine": "x", "transcription_model": "x", "audio_file": "x.flac",
            "recording_device": "x",
        },
        "speakers": [{"label": k, "name": v} for k, v in speakers.items()],
        "transcript": {
            "segments": [s.model_dump() for s in segments],
            "full_text": " ".join(s.text for s in segments),
        },
        "processing": {"created_at": now, "processing_time_seconds": 1, "pipeline_version": "x"},
    }))
    return path


def test_turns_are_merged_and_timestamped():
    text = render_labelled_transcript([
        seg(1, "Alice", "Hello."), seg(4, "Alice", "Shall we start?"),
        seg(8, "Bob", "Yes."), seg(9, "Bob", "  "), seg(3725, "Alice", "Thanks."),
    ])
    assert text == (
        "[00:01] Alice: Hello. Shall we start?\n[00:08] Bob: Yes.\n[1:02:05] Alice: Thanks."
    )


def test_long_turn_gets_fresh_timestamps():
    text = render_labelled_transcript([seg(t, "Alice", f"p{t}") for t in range(0, 130, 10)])
    assert [line[:7] for line in text.splitlines()] == ["[00:00]", "[01:00]", "[02:00]"]


def test_without_labels_or_times():
    assert render_labelled_transcript([seg(0, None, "Hello.")]) is None
    assert render_labelled_transcript([]) is None
    assert render_labelled_transcript([seg(0, "Alice", "Hi."), seg(0, None, "Hey.")]) == (
        "Alice: Hi.\nUnknown speaker: Hey."
    )


def test_names_are_resolved_and_short_replies_keep_their_speaker(tmp_path):
    data = TranscriptIngester().ingest(write_transcript(
        tmp_path,
        [seg(0, "SPEAKER_00", "Will you book it?"), seg(3, "SPEAKER_01", "Yes.", end=3.3),
         seg(4, "SPEAKER_02", "Good.")],
        {"SPEAKER_00": "Alice", "SPEAKER_01": "Bob", "SPEAKER_02": None},
    ))
    assert data.prompt_text == (
        "[00:00] Alice: Will you book it?\n[00:03] Bob: Yes.\n[00:04] SPEAKER_02: Good."
    )


def test_undiarized_transcript_is_unchanged(tmp_path):
    data = TranscriptIngester().ingest(write_transcript(tmp_path, [seg(0, None, "Hello.")], {}))
    assert data.labelled_text is None and data.prompt_text == "Hello."


@pytest.mark.parametrize("name,content,expected", [
    ("t.csv", "speaker,text\nAlice,Hi.\nBob,Hello.", "Alice: Hi.\nBob: Hello."),
    ("t.txt", "Alice: Hi.\nBob: Hello.", "Alice: Hi.\nBob: Hello."),
])
def test_uploaded_transcripts_still_work(tmp_path, name, content, expected):
    uploaded = parse_uploaded_transcript(content=content, filename=name, title="T", date="2026-01-01")
    path = tmp_path / "u.json"
    path.write_text(uploaded.model_dump_json())
    assert TranscriptIngester().ingest(path).prompt_text == expected


async def test_pipeline_sends_speakers_to_classifier_and_llm(tmp_path, monkeypatch):
    """End to end: what actually reaches the model."""
    write_transcript(
        tmp_path,
        [seg(0, "SPEAKER_00", "I will send the deck."), seg(5, "SPEAKER_01", "I will book the room.")],
        {"SPEAKER_00": "Alice", "SPEAKER_01": "Bob"},
    )
    sent = {}

    async def classify(self, **kwargs):
        sent["excerpt"] = kwargs["transcript_excerpt"]
        return "standup", 0.9, ""

    async def structured(self, prompt, system_prompt="", tool_definition=None):
        sent.update(prompt=prompt, system=system_prompt)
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
    monkeypatch.setattr(llm_client.LLMClient, "generate_structured", structured)
    monkeypatch.setattr("meeting_minutes.pipeline._record_successful_model", lambda *a: None)
    config = AppConfig(data_dir=str(tmp_path))
    config.storage.sqlite_path = str(tmp_path / "m.db")
    await PipelineOrchestrator(config).run_generation("m1")

    expected = "[00:00] Alice: I will send the deck.\n[00:05] Bob: I will book the room."
    assert expected in sent["prompt"] and sent["excerpt"] == expected
    assert "## Reading the transcript" in sent["system"]
