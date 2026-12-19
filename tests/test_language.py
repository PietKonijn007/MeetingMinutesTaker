"""Per-meeting transcription language: persistence, model choice, retranscribe."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from meeting_minutes.config import AppConfig, TranscriptionConfig
from meeting_minutes.language import (
    DEFAULT_MULTILINGUAL_MODEL,
    effective_language,
    get_meeting_language,
    is_english_only,
    minutes_language_instruction,
    normalize_language,
    resolve_model,
    set_meeting_language,
    update_sidecar,
)
from meeting_minutes.system1.transcribe import FasterWhisperEngine


# --- normalisation ---------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [(None, None), ("", None), ("auto", None), ("AUTO", None), ("und", None),
     ("fr", "fr"), ("FR", "fr"), ("fr-FR", "fr"), ("fr_BE", "fr"), (" nl ", "nl")],
)
def test_normalize_language(raw, expected):
    assert normalize_language(raw) == expected


# --- model resolution ------------------------------------------------------


@pytest.mark.parametrize(
    "name,expected",
    [("distil-large-v3", True), ("distil-medium.en", True), ("small.en", True),
     ("large-v3", False), ("medium", False), ("large-v3-turbo", False)],
)
def test_is_english_only(name, expected):
    assert is_english_only(name) is expected


def test_english_only_model_swapped_for_french():
    assert resolve_model("distil-large-v3", "fr") == DEFAULT_MULTILINGUAL_MODEL


def test_english_only_model_swapped_for_auto():
    # Auto-detect on an English-only model always answers "en" — the bug.
    assert resolve_model("distil-large-v3", None) == DEFAULT_MULTILINGUAL_MODEL


def test_english_only_model_kept_for_explicit_english():
    assert resolve_model("distil-large-v3", "en") == "distil-large-v3"


def test_multilingual_model_never_swapped():
    assert resolve_model("large-v3", "fr") == "large-v3"
    assert resolve_model("medium", None) == "medium"


def test_custom_multilingual_model_used():
    assert resolve_model("distil-large-v3", "fr", "large-v3-turbo") == "large-v3-turbo"


# --- persistence and precedence -------------------------------------------


def test_language_roundtrip(tmp_path: Path):
    set_meeting_language(tmp_path, "m1", "FR")
    assert get_meeting_language(tmp_path, "m1") == "fr"
    set_meeting_language(tmp_path, "m1", None)
    assert get_meeting_language(tmp_path, "m1") is None


def test_update_sidecar_keeps_other_keys(tmp_path: Path):
    update_sidecar(tmp_path, "m1", title="Weekly", speakers=["A", "B"])
    set_meeting_language(tmp_path, "m1", "fr")
    data = json.loads((tmp_path / "notes" / "m1.json").read_text())
    assert data == {"title": "Weekly", "speakers": ["A", "B"], "language": "fr"}


def test_missing_or_corrupt_sidecar_means_no_language(tmp_path: Path):
    assert get_meeting_language(tmp_path, "nope") is None
    (tmp_path / "notes").mkdir()
    (tmp_path / "notes" / "bad.json").write_text("{not json")
    assert get_meeting_language(tmp_path, "bad") is None


def test_effective_language_precedence(tmp_path: Path):
    set_meeting_language(tmp_path, "m1", "nl")
    assert effective_language("fr", tmp_path, "m1", "de") == "fr"   # argument wins
    assert effective_language(None, tmp_path, "m1", "de") == "nl"   # then meeting
    assert effective_language(None, tmp_path, "other", "de") == "de"  # then config
    assert effective_language(None, tmp_path, "other", "auto") is None


def test_auto_chosen_on_record_page_beats_config(tmp_path: Path):
    """Picking Auto-detect for a meeting must not fall back to a config language."""
    set_meeting_language(tmp_path, "m1", "auto")
    assert effective_language(None, tmp_path, "m1", "en") is None
    assert effective_language("fr", tmp_path, "m1", "en") == "fr"


# --- engine ---------------------------------------------------------------


def _mock_model(language="fr", probability=0.98):
    seg = MagicMock(id=0, start=0.0, end=2.0, text=" Bonjour.", words=[])
    info = MagicMock(language=language, language_probability=probability)
    model = MagicMock()
    model.transcribe = MagicMock(return_value=(iter([seg]), info))
    return model


def _engine(tmp_path, **cfg):
    engine = FasterWhisperEngine(TranscriptionConfig(**cfg))
    audio = tmp_path / "a.flac"
    audio.write_bytes(b"\x00" * 10)
    return engine, audio


def test_engine_passes_language_to_whisper(tmp_path: Path):
    engine, audio = _engine(tmp_path, whisper_model="large-v3")
    engine._model = _mock_model()
    result = engine.transcribe(audio, language="fr")
    assert engine._model.transcribe.call_args.kwargs["language"] == "fr"
    assert result.language == "fr"
    assert result.language_source == "user"
    assert result.language_probability is None  # user-chosen: nothing detected


def test_engine_override_beats_config_language(tmp_path: Path):
    engine, audio = _engine(tmp_path, whisper_model="large-v3", language="en")
    engine._model = _mock_model()
    engine.transcribe(audio, language="fr")
    assert engine._model.transcribe.call_args.kwargs["language"] == "fr"


def test_engine_uses_config_language_without_override(tmp_path: Path):
    engine, audio = _engine(tmp_path, whisper_model="large-v3", language="de")
    engine._model = _mock_model("de")
    result = engine.transcribe(audio)
    assert engine._model.transcribe.call_args.kwargs["language"] == "de"
    assert result.language_source == "config"


def test_engine_auto_reports_detection_confidence(tmp_path: Path):
    engine, audio = _engine(tmp_path, whisper_model="large-v3")
    engine._model = _mock_model("fr", 0.55)
    result = engine.transcribe(audio)
    assert engine._model.transcribe.call_args.kwargs["language"] is None
    assert result.language == "fr"
    assert result.language_source == "auto"
    assert result.language_probability == pytest.approx(0.55)


def test_engine_loads_multilingual_model_for_french(tmp_path: Path, monkeypatch):
    """The reported bug: distil-large-v3 + French must not use the distil model."""
    engine, audio = _engine(tmp_path, whisper_model="distil-large-v3")
    loaded = []

    def fake_load(name=None):
        loaded.append(name)
        engine._model = _mock_model()
        engine._model_name = name
        return engine._model

    monkeypatch.setattr(engine, "_load_model", fake_load)
    result = engine.transcribe(audio, language="fr")
    assert loaded == [DEFAULT_MULTILINGUAL_MODEL]
    assert result.transcription_model == DEFAULT_MULTILINGUAL_MODEL


def test_engine_keeps_distil_for_english(tmp_path: Path, monkeypatch):
    engine, audio = _engine(tmp_path, whisper_model="distil-large-v3")
    loaded = []

    def fake_load(name=None):
        loaded.append(name)
        engine._model = _mock_model("en")
        return engine._model

    monkeypatch.setattr(engine, "_load_model", fake_load)
    engine.transcribe(audio, language="en")
    assert loaded == ["distil-large-v3"]


def test_engine_reloads_when_model_changes(tmp_path: Path, monkeypatch):
    """A cached model must not be reused for a language it cannot handle."""
    import sys
    import types

    created = []

    class FakeWhisper:
        def __init__(self, name, **kw):
            created.append(name)

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=FakeWhisper))
    monkeypatch.setenv("HF_HOME", str(tmp_path))
    engine = FasterWhisperEngine(TranscriptionConfig(whisper_model="large-v3"))
    engine._load_model("large-v3")
    engine._load_model("large-v3")
    engine._load_model("medium")
    assert created == ["large-v3", "medium"]


# --- minutes language ------------------------------------------------------


def test_minutes_are_english_by_default():
    for config in (AppConfig(), AppConfig(generation={"output_language": None})):
        configured = config.generation.output_language
        for spoken in ("nl", "fr", "en", None):
            text = minutes_language_instruction(configured, None, spoken)
            assert "Write all minutes content in English" in text


async def test_english_instruction_reaches_the_llm(tmp_path, monkeypatch):
    """A Dutch meeting with default settings: what the model is told."""
    from types import SimpleNamespace

    from meeting_minutes.pipeline import PipelineOrchestrator
    from meeting_minutes.system2 import llm_client, router
    from meeting_minutes.system2.transcript_parser import parse_uploaded_transcript

    uploaded = parse_uploaded_transcript(
        content="Jan: Ik stuur de presentatie.", filename="t.txt", title="T", date="2026-01-01",
        language="nl",
    )
    (tmp_path / "transcripts").mkdir()
    (tmp_path / "transcripts" / f"{uploaded.meeting_id}.json").write_text(uploaded.model_dump_json())
    seen = {}

    async def classify(self, **kwargs):
        return "standup", 0.9, ""

    async def structured(self, prompt, system_prompt="", tool_definition=None):
        seen["system"] = system_prompt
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
    await PipelineOrchestrator(config).run_generation(uploaded.meeting_id)
    assert "Write all minutes content in English" in seen["system"]


def test_minutes_language_explicit_and_override():
    assert "English" in minutes_language_instruction("en", None, "fr")
    assert "French" in minutes_language_instruction("en", "fr", "nl")  # meeting wins


def test_minutes_language_follows_transcript():
    assert "French" in minutes_language_instruction("transcript", None, "fr")
    assert minutes_language_instruction("transcript", None, None) == ""


# --- pipeline: retranscribe ------------------------------------------------


def _orchestrator(tmp_path: Path):
    from meeting_minutes.pipeline import PipelineOrchestrator

    cfg = AppConfig(data_dir=str(tmp_path))
    return PipelineOrchestrator(cfg)


def test_retranscribe_backs_up_and_remembers_language(tmp_path: Path):
    orch = _orchestrator(tmp_path)
    (tmp_path / "transcripts").mkdir()
    (tmp_path / "transcripts" / "m1.json").write_text('{"old": true}')
    seen = {}

    async def fake_run(meeting_id, language=None, model=None):
        seen.update(language=language, model=model)
        path = tmp_path / "transcripts" / f"{meeting_id}.json"
        assert not path.exists()  # old transcript is out of the way
        path.write_text('{"new": true}')
        return path

    orch.run_transcription = fake_run
    asyncio.run(orch.retranscribe("m1", language="fr", model=None, regenerate=False))

    assert seen == {"language": "fr", "model": None}
    assert json.loads((tmp_path / "transcripts" / "m1.json").read_text()) == {"new": True}
    backups = list((tmp_path / "transcripts" / "backup").glob("m1.*.json"))
    assert len(backups) == 1 and json.loads(backups[0].read_text()) == {"old": True}
    assert get_meeting_language(tmp_path, "m1") == "fr"


def test_retranscribe_restores_old_transcript_on_failure(tmp_path: Path):
    orch = _orchestrator(tmp_path)
    (tmp_path / "transcripts").mkdir()
    (tmp_path / "transcripts" / "m1.json").write_text('{"old": true}')

    async def boom(meeting_id, language=None, model=None):
        raise RuntimeError("model download failed")

    orch.run_transcription = boom
    with pytest.raises(RuntimeError):
        asyncio.run(orch.retranscribe("m1", language="fr", regenerate=False))
    assert json.loads((tmp_path / "transcripts" / "m1.json").read_text()) == {"old": True}


def test_retranscribe_regenerates_minutes_by_default(tmp_path: Path):
    orch = _orchestrator(tmp_path)
    calls = []

    async def fake_run(meeting_id, language=None, model=None):
        return tmp_path / "t.json"

    async def fake_reprocess(meeting_id):
        calls.append(meeting_id)

    orch.run_transcription = fake_run
    orch.reprocess = fake_reprocess
    asyncio.run(orch.retranscribe("m1", language="fr"))
    assert calls == ["m1"]


# --- transcript metadata ---------------------------------------------------


def test_transcript_metadata_flags_low_confidence_auto_detection(tmp_path: Path):
    from datetime import datetime, timezone

    from meeting_minutes.models import AudioRecordingResult, TranscriptionResult
    from meeting_minutes.system1.output import TranscriptJSONWriter

    now = datetime.now(timezone.utc)
    rec = AudioRecordingResult(
        meeting_id="m", audio_file="a.flac", start_time=now, end_time=now,
        duration_seconds=1.0, sample_rate=16000, recording_device="mic",
    )

    def write(source, prob):
        result = TranscriptionResult(
            meeting_id="m", segments=[], full_text="", language="fr",
            language_probability=prob, language_source=source,
            transcription_engine="faster-whisper", transcription_model="large-v3",
            processing_time_seconds=1.0,
        )
        out = TranscriptJSONWriter().write("m", rec, result, None, tmp_path / source)
        return json.loads(out.read_text())["metadata"]

    low = write("auto", 0.5)
    assert low["language_low_confidence"] is True and low["language_probability"] == 0.5
    assert write("auto", 0.95)["language_low_confidence"] is False
    assert write("user", None)["language_low_confidence"] is False


def test_retranscribe_keeps_original_recording_time(tmp_path: Path):
    """Re-transcribing must not move the meeting to the day it was re-run."""
    orch = _orchestrator(tmp_path)
    tdir = tmp_path / "transcripts"
    tdir.mkdir()
    old_meta = {"timestamp_start": "2026-12-15T10:46:17Z", "timestamp_end": "2026-12-15T11:41:52Z",
                "recording_device": "MacBook Air Microphone", "language": "en"}
    (tdir / "m1.json").write_text(json.dumps({"metadata": old_meta}))

    async def fake_run(meeting_id, language=None, model=None):
        path = tdir / f"{meeting_id}.json"
        path.write_text(json.dumps({"metadata": {
            "timestamp_start": "2026-12-16T22:31:47Z", "timestamp_end": "2026-12-16T22:31:47Z",
            "recording_device": "auto", "language": "fr"}}))
        return path

    orch.run_transcription = fake_run
    asyncio.run(orch.retranscribe("m1", language="fr", regenerate=False))
    meta = json.loads((tdir / "m1.json").read_text())["metadata"]
    assert meta["timestamp_start"] == "2026-12-15T10:46:17Z"
    assert meta["timestamp_end"] == "2026-12-15T11:41:52Z"
    assert meta["recording_device"] == "MacBook Air Microphone"
    assert meta["language"] == "fr"  # the new transcription's own fields stay
