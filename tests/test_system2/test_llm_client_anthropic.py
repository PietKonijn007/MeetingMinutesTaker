"""Anthropic provider parsing and tool_choice handling (Claude 5-era models).

Mocks ``anthropic.AsyncAnthropic`` so no network call is made.
"""

from __future__ import annotations

from types import SimpleNamespace

import anthropic
import httpx
import pytest

from meeting_minutes.config import LLMConfig
from meeting_minutes.system2 import llm_client as llm_mod
from meeting_minutes.system2.llm_client import LLMClient

TOOL = {
    "name": "record_meeting_minutes",
    "description": "Record minutes",
    "input_schema": {"type": "object", "properties": {"title": {"type": "string"}}},
}


def _thinking():
    return SimpleNamespace(type="thinking", thinking="", signature="sig")


def _text(t):
    return SimpleNamespace(type="text", text=t)


def _tool_use(data):
    return SimpleNamespace(type="tool_use", id="tu_1", name=TOOL["name"], input=data)


def _message(*blocks, stop_reason="end_turn"):
    return SimpleNamespace(
        content=list(blocks),
        stop_reason=stop_reason,
        usage=SimpleNamespace(input_tokens=10, output_tokens=5),
    )


class _FakeStream:
    def __init__(self, result):
        self._result = result

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get_final_message(self):
        if isinstance(self._result, Exception):
            raise self._result
        return self._result


class _FakeClient:
    """Records every ``messages.stream`` kwargs and replays queued results."""

    def __init__(self, results):
        self.calls: list[dict] = []
        self._results = list(results)
        self.messages = SimpleNamespace(stream=self._stream)

    def _stream(self, **kwargs):
        self.calls.append(kwargs)
        return _FakeStream(self._results.pop(0))


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    holder = {}

    def install(*results):
        client = _FakeClient(results)
        monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda **kw: client)
        holder["client"] = client
        return client

    return install


def _client(model="claude-opus-5-5"):
    return LLMClient(LLMConfig(primary_provider="anthropic", model=model, fallback_provider=None))


def _bad_request(msg):
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    resp = httpx.Response(400, request=req)
    return anthropic.BadRequestError(msg, response=resp, body=None)


async def test_text_skips_leading_thinking_block(fake):
    fake(_message(_thinking(), _text("Hello "), _text("world")))
    text, tin, tout = await _client()._call_anthropic("hi", "", "claude-opus-5-5")
    assert text == "Hello world"
    assert (tin, tout) == (10, 5)


async def test_structured_uses_auto_tool_choice_on_opus_5_5(fake):
    client = fake(_message(_thinking(), _tool_use({"title": "Weekly sync"}), stop_reason="tool_use"))
    resp = await _client()._call_anthropic_structured("p", "sys", "claude-opus-5-5", TOOL)

    assert resp.structured_data == {"title": "Weekly sync"}
    kwargs = client.calls[0]
    assert kwargs["tool_choice"]["type"] == "auto"
    assert kwargs["tool_choice"].get("disable_parallel_tool_use") is True
    assert "record_meeting_minutes" in kwargs["system"]
    assert "temperature" not in kwargs


async def test_structured_keeps_forced_tool_choice_on_older_models(fake):
    client = fake(_message(_tool_use({"title": "x"}), stop_reason="tool_use"))
    resp = await _client("claude-sonnet-4-6")._call_anthropic_structured(
        "p", "sys", "claude-sonnet-4-6", TOOL
    )
    assert resp.structured_data == {"title": "x"}
    assert client.calls[0]["tool_choice"] == {"type": "tool", "name": TOOL["name"]}
    assert client.calls[0]["system"] == "sys"


async def test_structured_retries_with_auto_when_forced_is_rejected(fake):
    client = fake(
        _bad_request('tool_choice: type "tool" and "any" are not supported for this model.'),
        _message(_tool_use({"title": "y"}), stop_reason="tool_use"),
    )
    resp = await _client("claude-future-model")._call_anthropic_structured(
        "p", "", "claude-future-model", TOOL
    )
    assert resp.structured_data == {"title": "y"}
    assert [c["tool_choice"]["type"] for c in client.calls] == ["tool", "auto"]


async def test_structured_accepts_json_text_when_model_skips_tool(fake):
    fake(_message(_thinking(), _text('```json\n{"title": "From text"}\n```')))
    resp = await _client()._call_anthropic_structured("p", "", "claude-opus-5-5", TOOL)
    assert resp.structured_data["title"] == "From text"


async def test_structured_raises_when_no_tool_and_no_json(fake):
    fake(_message(_thinking(), _text("I cannot do that.")))
    with pytest.raises(RuntimeError, match="tool_use"):
        await _client()._call_anthropic_structured("p", "", "claude-opus-5-5", TOOL)


async def test_generate_structured_no_fallback_needed_on_opus_5_5(fake):
    client = fake(_message(_thinking(), _tool_use({"title": "ok"}), stop_reason="tool_use"))
    resp = await _client().generate_structured("p", "sys", tool_definition=TOOL)
    assert resp.provider == "anthropic"
    assert resp.structured_data == {"title": "ok"}
    assert len(client.calls) == 1


async def test_json_mode_unparseable_raises_instead_of_none(monkeypatch):
    c = LLMClient(LLMConfig(primary_provider="openai_compatible", model="m", fallback_provider=None))

    async def fake_local(prompt, system, model):
        return "not json at all", 1, 1

    monkeypatch.setattr(c, "_call_openai_compatible_local", fake_local)
    with pytest.raises(RuntimeError, match="parseable JSON"):
        await c._generate_structured_via_json("p", "s", "openai_compatible", "m", TOOL)


def test_supports_forced_tool_choice():
    assert not llm_mod._supports_forced_tool_choice("claude-opus-5-5")
    assert not llm_mod._supports_forced_tool_choice("claude-sonnet-5-5")
    assert llm_mod._supports_forced_tool_choice("claude-opus-4-7")
    assert llm_mod._supports_forced_tool_choice("claude-sonnet-4-6")


@pytest.mark.parametrize(
    "model,expected",
    [
        ("claude-sonnet-5-5", False),
        ("claude-opus-5-5", False),
        ("claude-haiku-5-5", False),
        ("claude-fable-5-2", False),
        ("claude-sonnet-5-6", False),  # future Claude 5 point release
        ("claude-opus-4-7", False),
        ("claude-sonnet-4-6", True),
        ("claude-haiku-4-5-20251001", True),
    ],
)
def test_accepts_temperature(model, expected):
    assert llm_mod._accepts_temperature(model) is expected


async def test_text_call_omits_temperature_on_sonnet_5_5(fake):
    """Sonnet 5.5 rejects `temperature` with a 400 ("deprecated for this model")."""
    client = fake(_message(_thinking(), _text("ok")))
    text, _, _ = await _client("claude-sonnet-5-5")._call_anthropic("hi", "", "claude-sonnet-5-5")
    assert text == "ok"
    assert "temperature" not in client.calls[0]


async def test_structured_call_omits_temperature_on_sonnet_5_5(fake):
    client = fake(_message(_tool_use({"title": "t"}), stop_reason="tool_use"))
    await _client("claude-sonnet-5-5")._call_anthropic_structured(
        "p", "sys", "claude-sonnet-5-5", TOOL
    )
    assert "temperature" not in client.calls[0]


async def test_older_models_still_get_temperature(fake):
    client = fake(_message(_text("ok")))
    await _client("claude-sonnet-4-6")._call_anthropic("hi", "", "claude-sonnet-4-6")
    assert client.calls[0]["temperature"] == pytest.approx(0.2)


@pytest.mark.parametrize(
    "model,expected",
    [("claude-opus-5-5", True), ("claude-haiku-5-5", True), ("claude-sonnet-4-6", True),
     ("claude-haiku-4-5-20251001", False), ("claude-sonnet-4-5", False)],
)
def test_accepts_effort(model, expected):
    assert llm_mod._accepts_effort(model) is expected


async def test_effort_sent_only_when_configured(fake):
    client = fake(_message(_text("a")), _message(_text("b")))
    await _client("claude-opus-5-5")._call_anthropic("hi", "", "claude-opus-5-5")
    assert "output_config" not in client.calls[0]
    c = LLMClient(LLMConfig(primary_provider="anthropic", model="claude-opus-5-5",
                            fallback_provider=None, effort="low"))
    await c._call_anthropic("hi", "", "claude-opus-5-5")
    assert client.calls[1]["output_config"] == {"effort": "low"}


async def test_structured_call_sends_effort(fake):
    client = fake(_message(_tool_use({"title": "t"}), stop_reason="tool_use"))
    c = LLMClient(LLMConfig(primary_provider="anthropic", model="claude-opus-5-5",
                            fallback_provider=None, effort="medium"))
    await c._call_anthropic_structured("p", "sys", "claude-opus-5-5", TOOL)
    assert client.calls[0]["output_config"] == {"effort": "medium"}
