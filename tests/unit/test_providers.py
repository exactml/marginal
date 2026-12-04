import asyncio
import contextlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import anthropic
import openai
import pytest
from pydantic import BaseModel, Field

from marginal.config import ModelSpec
from marginal.providers import (
    MissingCredentialsError,
    ProviderAPIError,
    ProviderResponseError,
    UnknownProviderError,
    get_provider,
)
from marginal.providers.anthropic import AnthropicProvider, _strict_input_schema
from marginal.providers.base import record_usage, reset_usage, usage
from marginal.providers.credentials import require_env
from marginal.providers.ollama import OllamaProvider
from marginal.providers.openai import OpenAIProvider, _strict_schema
from marginal.review.schema import FindingsResponse, RecheckResponse


class Verdict(BaseModel):
    approved: bool
    reason: str


def _sdk_error(exc_cls: type[Exception], message: str) -> Exception:
    """Build an SDK exception instance without its real (heavier) constructor args."""
    error = exc_cls.__new__(exc_cls)
    Exception.__init__(error, message)
    return error


# -- credentials --------------------------------------------------------


def test_require_env_returns_value_when_set(monkeypatch):
    monkeypatch.setenv("SOME_API_KEY", "secret")

    assert require_env("SOME_API_KEY", provider="acme") == "secret"


def test_require_env_raises_when_missing(monkeypatch):
    monkeypatch.delenv("SOME_API_KEY", raising=False)

    with pytest.raises(MissingCredentialsError, match="SOME_API_KEY"):
        require_env("SOME_API_KEY", provider="acme")


@pytest.mark.parametrize("value", ["", "  "])
def test_require_env_says_when_the_variable_is_set_but_empty(monkeypatch, value):
    monkeypatch.setenv("SOME_API_KEY", value)

    with pytest.raises(MissingCredentialsError, match="SOME_API_KEY, but it is empty"):
        require_env("SOME_API_KEY", provider="acme")


# -- factory --------------------------------------------------------------


def test_get_provider_rejects_unsupported_provider():
    spec = ModelSpec(provider="google", model="gemini")

    with pytest.raises(UnknownProviderError, match="google"):
        get_provider(spec)


def test_get_provider_reports_missing_anthropic_credential(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    spec = ModelSpec(provider="anthropic", model="claude-sonnet")

    with pytest.raises(MissingCredentialsError, match="ANTHROPIC_API_KEY"):
        get_provider(spec)


def test_get_provider_reports_missing_openai_credential(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    spec = ModelSpec(provider="openai", model="codex")

    with pytest.raises(MissingCredentialsError, match="OPENAI_API_KEY"):
        get_provider(spec)


def test_get_provider_resolves_anthropic(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    spec = ModelSpec(provider="anthropic", model="claude-sonnet")

    provider = get_provider(spec)

    assert isinstance(provider, AnthropicProvider)


def test_get_provider_resolves_openai(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    spec = ModelSpec(provider="openai", model="codex")

    provider = get_provider(spec)

    assert isinstance(provider, OpenAIProvider)


def test_get_provider_passes_base_url_to_the_sdk_client(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")

    openai_provider = get_provider(
        ModelSpec(provider="openai", model="codex", base_url="http://gpu-box:8000/v1")
    )
    anthropic_provider = get_provider(
        ModelSpec(provider="anthropic", model="claude-sonnet", base_url="http://proxy:9000")
    )

    assert str(openai_provider._client.base_url) == "http://gpu-box:8000/v1/"
    assert str(anthropic_provider._client.base_url) == "http://proxy:9000"


# -- AnthropicProvider ------------------------------------------------------


def _anthropic_provider(client):
    return AnthropicProvider("claude-sonnet", client=client)


async def test_anthropic_generate_joins_text_blocks():
    client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock()))
    client.messages.create.return_value = SimpleNamespace(
        content=[
            SimpleNamespace(type="text", text="hello "),
            SimpleNamespace(type="text", text="world"),
        ]
    )
    provider = _anthropic_provider(client)

    result = await provider.generate("say hi")

    assert result == "hello world"
    _, kwargs = client.messages.create.call_args
    assert kwargs["model"] == "claude-sonnet"
    assert kwargs["max_tokens"] == 4096
    assert kwargs["messages"] == [{"role": "user", "content": "say hi"}]


async def test_anthropic_generate_structured_validates_tool_input():
    client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock()))
    client.messages.create.return_value = SimpleNamespace(
        content=[
            SimpleNamespace(
                type="tool_use",
                name="emit_structured_output",
                input={"approved": True, "reason": "looks good"},
            )
        ]
    )
    provider = _anthropic_provider(client)

    result = await provider.generate_structured("review this", Verdict)

    assert result == Verdict(approved=True, reason="looks good")


async def test_anthropic_generate_structured_requests_strict_tool_use():
    client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock()))
    client.messages.create.return_value = SimpleNamespace(
        content=[
            SimpleNamespace(
                type="tool_use",
                name="emit_structured_output",
                input={"approved": True, "reason": "looks good"},
            )
        ]
    )
    provider = _anthropic_provider(client)

    await provider.generate_structured("review this", Verdict)

    _, kwargs = client.messages.create.call_args
    assert kwargs["tools"][0]["strict"] is True


async def test_anthropic_generate_structured_sends_effort_in_output_config():
    client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock()))
    client.messages.create.return_value = _anthropic_tool_response({"approved": True, "reason": ""})

    await _anthropic_provider(client).generate_structured(
        "review this", Verdict, effort="low", extra_body={"metadata": {"user_id": "u"}}
    )

    _, kwargs = client.messages.create.call_args
    assert kwargs["extra_body"] == {
        "metadata": {"user_id": "u"},
        "output_config": {"effort": "low"},
    }


async def test_anthropic_generate_structured_sends_no_effort_unless_asked():
    client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock()))
    client.messages.create.return_value = _anthropic_tool_response({"approved": True, "reason": ""})

    await _anthropic_provider(client).generate_structured("review this", Verdict)

    _, kwargs = client.messages.create.call_args
    assert "extra_body" not in kwargs
    assert "output_config" not in kwargs


class Scored(BaseModel):
    score: float = Field(ge=0.0, le=1.0)
    tags: list[str] = Field(max_length=3)
    note: int | None = None


async def test_anthropic_generate_structured_strips_keywords_strict_mode_rejects():
    client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock()))
    client.messages.create.return_value = SimpleNamespace(
        content=[
            SimpleNamespace(
                type="tool_use",
                name="emit_structured_output",
                input={"score": 0.9, "tags": ["a"], "note": None},
            )
        ]
    )
    provider = _anthropic_provider(client)

    await provider.generate_structured("review this", Scored)

    _, kwargs = client.messages.create.call_args
    sent_schema = json.dumps(kwargs["tools"][0]["input_schema"])
    # Strict tool use rejects a request outright (400, before any generation)
    # if the schema uses any of these -- confirmed live in production.
    for forbidden in ("minimum", "maximum", "maxItems", "anyOf"):
        assert forbidden not in sent_schema, f"{forbidden!r} leaked into the strict schema"


async def test_anthropic_generate_structured_still_enforces_stripped_bounds_locally():
    """Stripping `minimum`/`maximum` from the wire schema must not stop
    pydantic from rejecting an out-of-bounds value in the response -- the
    server-side guarantee is gone, but the client-side check must stay."""
    client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock()))
    client.messages.create.return_value = SimpleNamespace(
        content=[
            SimpleNamespace(
                type="tool_use",
                name="emit_structured_output",
                input={"score": 1.5, "tags": ["a"], "note": None},
            )
        ]
    )
    provider = _anthropic_provider(client)

    with pytest.raises(ProviderResponseError, match="failed schema validation"):
        await provider.generate_structured("review this", Scored)


async def test_anthropic_generate_structured_findings_response_schema_is_strict_compatible():
    """Regression test for the schema that once broke production: strict
    tool use rejected `FindingsResponse` outright over keywords it doesn't
    support (`minimum`/`maximum` from a bounded field, back when findings had
    a confidence, and `maxItems` from `FindingsResponse.findings`'
    `max_length`). It must stay free of them as `Finding` changes."""
    client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock()))
    client.messages.create.return_value = SimpleNamespace(
        content=[
            SimpleNamespace(
                type="tool_use",
                name="emit_structured_output",
                input={"findings": []},
            )
        ]
    )
    provider = _anthropic_provider(client)

    await provider.generate_structured("review this", FindingsResponse)

    _, kwargs = client.messages.create.call_args
    sent_schema = json.dumps(kwargs["tools"][0]["input_schema"])
    for forbidden in ("minimum", "maximum", "maxItems", "anyOf"):
        assert forbidden not in sent_schema, f"{forbidden!r} leaked into the strict schema"


class Unique(BaseModel):
    tags: set[str]


def test_strict_input_schema_strips_unique_items():
    schema = _strict_input_schema(Unique)

    assert "uniqueItems" not in json.dumps(schema)


class Pattern(BaseModel):
    code: str = Field(pattern=r"^[A-Z]+$")


def test_strict_input_schema_raises_on_an_unvetted_keyword():
    with pytest.raises(ValueError, match="pattern"):
        _strict_input_schema(Pattern)


async def test_anthropic_generate_structured_wraps_validation_error():
    client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock()))
    client.messages.create.return_value = SimpleNamespace(
        content=[
            SimpleNamespace(
                type="tool_use",
                name="emit_structured_output",
                input={"parameter name": "CHANGELOG.md"},
            )
        ]
    )
    provider = _anthropic_provider(client)

    with pytest.raises(ProviderResponseError, match="failed schema validation"):
        await provider.generate_structured("review this", Verdict)


async def test_anthropic_generate_structured_raises_after_two_replies_without_tool_use():
    client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock()))
    client.messages.create.return_value = SimpleNamespace(
        content=[SimpleNamespace(type="text", text="not a tool call")]
    )
    provider = _anthropic_provider(client)

    with pytest.raises(ProviderResponseError):
        await provider.generate_structured("review this", Verdict)

    assert client.messages.create.call_count == 2


async def test_anthropic_generate_structured_retries_a_reply_without_tool_use():
    client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock()))
    client.messages.create.side_effect = [
        SimpleNamespace(content=[SimpleNamespace(type="text", text="Here are the findings:")]),
        _anthropic_tool_response({"approved": True, "reason": "looks good"}),
    ]
    provider = _anthropic_provider(client)

    result = await provider.generate_structured("review this", Verdict)

    assert result == Verdict(approved=True, reason="looks good")
    assert client.messages.create.call_count == 2


async def test_anthropic_generate_structured_asks_for_the_tool_without_forcing_it():
    # Claude Opus 5.5 and Fable 5.1 reject tool_choice "tool" and "any" with a 400.
    client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock()))
    client.messages.create.return_value = _anthropic_tool_response(
        {"approved": True, "reason": "looks good"}
    )
    provider = _anthropic_provider(client)

    await provider.generate_structured("review this", Verdict)

    _, kwargs = client.messages.create.call_args
    assert kwargs["tool_choice"] == {"type": "auto"}
    assert "emit_structured_output" in kwargs["system"]
    assert kwargs["max_tokens"] == 16_000


def _anthropic_tool_response(tool_input: object) -> SimpleNamespace:
    return SimpleNamespace(
        content=[SimpleNamespace(type="tool_use", name="emit_structured_output", input=tool_input)]
    )


async def test_anthropic_generate_structured_retries_once_after_validation_error():
    client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock()))
    client.messages.create.side_effect = [
        _anthropic_tool_response({"approved": "not-a-bool"}),
        _anthropic_tool_response({"approved": True, "reason": "fixed on retry"}),
    ]
    provider = _anthropic_provider(client)

    result = await provider.generate_structured("review this", Verdict)

    assert result == Verdict(approved=True, reason="fixed on retry")
    assert client.messages.create.call_count == 2


async def test_anthropic_generate_structured_fails_after_two_invalid_attempts():
    client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock()))
    client.messages.create.side_effect = [
        _anthropic_tool_response({"parameter name": "CHANGELOG.md"}),
        _anthropic_tool_response({"parameter name": "CHANGELOG.md"}),
    ]
    provider = _anthropic_provider(client)

    with pytest.raises(ProviderResponseError, match="after retrying once"):
        await provider.generate_structured("review this", Verdict)

    assert client.messages.create.call_count == 2


async def test_anthropic_stream_yields_only_text_deltas():
    events = [
        SimpleNamespace(type="message_start"),
        SimpleNamespace(
            type="content_block_delta", delta=SimpleNamespace(type="text_delta", text="he")
        ),
        SimpleNamespace(
            type="content_block_delta", delta=SimpleNamespace(type="text_delta", text="llo")
        ),
        SimpleNamespace(type="message_stop"),
    ]

    async def event_stream():
        for event in events:
            yield event

    client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock()))
    client.messages.create.return_value = event_stream()
    provider = _anthropic_provider(client)

    chunks = [chunk async for chunk in provider.stream("say hi")]

    assert chunks == ["he", "llo"]


async def test_anthropic_generate_wraps_sdk_api_error():
    client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock()))
    client.messages.create.side_effect = _sdk_error(anthropic.APIError, "rate limited")
    provider = _anthropic_provider(client)

    with pytest.raises(ProviderAPIError, match="rate limited"):
        await provider.generate("say hi")


async def test_anthropic_generate_structured_wraps_sdk_api_error():
    client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock()))
    client.messages.create.side_effect = _sdk_error(anthropic.APIError, "bad request")
    provider = _anthropic_provider(client)

    with pytest.raises(ProviderAPIError, match="bad request"):
        await provider.generate_structured("review this", Verdict)


async def test_anthropic_api_error_keeps_the_http_status():
    client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock()))
    error = _sdk_error(anthropic.BadRequestError, "effort: not supported")
    error.status_code = 400
    client.messages.create.side_effect = error
    provider = _anthropic_provider(client)

    with pytest.raises(ProviderAPIError) as raised:
        await provider.generate_structured("review this", Verdict)
    assert raised.value.status == 400


async def test_anthropic_stream_wraps_sdk_api_error():
    client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock()))
    client.messages.create.side_effect = _sdk_error(anthropic.APIError, "connection reset")
    provider = _anthropic_provider(client)

    with pytest.raises(ProviderAPIError, match="connection reset"):
        async for _ in provider.stream("say hi"):
            pass


async def test_anthropic_stream_wraps_sdk_api_error_mid_iteration():
    async def failing_stream():
        yield SimpleNamespace(
            type="content_block_delta", delta=SimpleNamespace(type="text_delta", text="he")
        )
        raise _sdk_error(anthropic.APIError, "connection reset mid-stream")

    client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock()))
    client.messages.create.return_value = failing_stream()
    provider = _anthropic_provider(client)

    chunks = []
    with pytest.raises(ProviderAPIError, match="connection reset mid-stream"):
        async for chunk in provider.stream("say hi"):
            chunks.append(chunk)

    assert chunks == ["he"]


# -- OpenAIProvider -----------------------------------------------------


def _openai_provider(client):
    return OpenAIProvider("codex", client=client)


async def test_openai_generate_returns_message_content():
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock())))
    client.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="hello world"))]
    )
    provider = _openai_provider(client)

    result = await provider.generate("say hi")

    assert result == "hello world"
    _, kwargs = client.chat.completions.create.call_args
    assert kwargs["model"] == "codex"
    assert kwargs["messages"] == [{"role": "user", "content": "say hi"}]


async def test_openai_generate_structured_parses_json_content():
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock())))
    client.chat.completions.create.return_value = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content='{"approved": false, "reason": "missing tests"}')
            )
        ]
    )
    provider = _openai_provider(client)

    result = await provider.generate_structured("review this", Verdict)

    assert result == Verdict(approved=False, reason="missing tests")


async def test_openai_generate_structured_sends_effort_as_reasoning_effort():
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock())))
    client.chat.completions.create.return_value = _openai_content_response(
        '{"approved": true, "reason": "ok"}'
    )

    await _openai_provider(client).generate_structured("review this", Verdict, effort="low")

    _, kwargs = client.chat.completions.create.call_args
    assert kwargs["reasoning_effort"] == "low"
    assert "effort" not in kwargs


async def test_openai_generate_structured_sends_no_effort_unless_asked():
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock())))
    client.chat.completions.create.return_value = _openai_content_response(
        '{"approved": true, "reason": "ok"}'
    )

    await _openai_provider(client).generate_structured("review this", Verdict)

    _, kwargs = client.chat.completions.create.call_args
    assert "reasoning_effort" not in kwargs


def _rejected(message: str) -> Exception:
    error = _sdk_error(openai.APIError, message)
    error.status_code = 400
    return error


async def test_openai_runs_a_model_without_reasoning_at_its_default_effort():
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock())))
    client.chat.completions.create.side_effect = [
        _rejected("Unsupported parameter: 'reasoning_effort' is not supported with this model."),
        _openai_content_response('{"approved": true, "reason": "ok"}'),
    ]

    result = await OpenAIProvider("gpt-4o", client=client).generate_structured(
        "review this", Verdict, effort="low"
    )

    assert result == Verdict(approved=True, reason="ok")
    first, second = client.chat.completions.create.call_args_list
    assert first.kwargs["reasoning_effort"] == "low"
    assert "reasoning_effort" not in second.kwargs


async def test_openai_raises_any_other_bad_request():
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock())))
    client.chat.completions.create.side_effect = _rejected("Invalid schema for response_format")

    with pytest.raises(ProviderAPIError):
        await _openai_provider(client).generate_structured("review this", Verdict, effort="low")

    assert client.chat.completions.create.call_count == 1


async def test_ollama_generate_structured_ignores_effort():
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock())))
    client.chat.completions.create.return_value = _openai_content_response(
        '{"approved": true, "reason": "ok"}'
    )

    await OllamaProvider("qwen3", client=client).generate_structured(
        "review this", Verdict, effort="high"
    )

    _, kwargs = client.chat.completions.create.call_args
    assert "reasoning_effort" not in kwargs


async def test_openai_generate_structured_wraps_validation_error():
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock())))
    client.chat.completions.create.return_value = SimpleNamespace(
        choices=[
            SimpleNamespace(message=SimpleNamespace(content='{"parameter name": "CHANGELOG.md"}'))
        ]
    )
    provider = _openai_provider(client)

    with pytest.raises(ProviderResponseError, match="failed schema validation"):
        await provider.generate_structured("review this", Verdict)


async def test_openai_generate_structured_raises_on_empty_content():
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock())))
    client.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=None))]
    )
    provider = _openai_provider(client)

    with pytest.raises(ProviderResponseError):
        await provider.generate_structured("review this", Verdict)

    assert client.chat.completions.create.call_count == 1


def _objects(node):
    """Every object schema in `node`, nested ones included."""
    if isinstance(node, dict):
        if node.get("type") == "object":
            yield node
        for value in node.values():
            yield from _objects(value)
    elif isinstance(node, list):
        for item in node:
            yield from _objects(item)


@pytest.mark.parametrize("schema", [FindingsResponse, RecheckResponse])
async def test_openai_generate_structured_sends_a_strict_mode_schema(schema):
    """OpenAI's strict mode rejects an object whose `required` leaves out a
    property, such as one with a default: a re-check failed on it in production."""
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock())))
    client.chat.completions.create.return_value = _openai_content_response(
        '{"findings": [], "results": []}'
    )
    with contextlib.suppress(ProviderResponseError):
        await _openai_provider(client).generate_structured("review this", schema)

    _, kwargs = client.chat.completions.create.call_args
    sent = kwargs["response_format"]["json_schema"]["schema"]
    objects = list(_objects(sent))
    assert objects
    for obj in objects:
        assert set(obj["required"]) == set(obj["properties"]), obj.get("title")
        assert obj["additionalProperties"] is False, obj.get("title")


def _openai_content_response(content: str) -> SimpleNamespace:
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])


async def test_openai_generate_structured_retries_once_after_validation_error():
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock())))
    client.chat.completions.create.side_effect = [
        _openai_content_response('{"approved": "not-a-bool"}'),
        _openai_content_response('{"approved": true, "reason": "fixed on retry"}'),
    ]
    provider = _openai_provider(client)

    result = await provider.generate_structured("review this", Verdict)

    assert result == Verdict(approved=True, reason="fixed on retry")
    assert client.chat.completions.create.call_count == 2


async def test_openai_generate_structured_fails_after_two_invalid_attempts():
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock())))
    client.chat.completions.create.side_effect = [
        _openai_content_response('{"parameter name": "CHANGELOG.md"}'),
        _openai_content_response('{"parameter name": "CHANGELOG.md"}'),
    ]
    provider = _openai_provider(client)

    with pytest.raises(ProviderResponseError, match="after retrying once"):
        await provider.generate_structured("review this", Verdict)

    assert client.chat.completions.create.call_count == 2


async def test_openai_stream_yields_only_non_empty_deltas():
    chunks_in = [
        SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="he"))]),
        SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=None))]),
        SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="llo"))]),
    ]

    async def chunk_stream():
        for chunk in chunks_in:
            yield chunk

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock())))
    client.chat.completions.create.return_value = chunk_stream()
    provider = _openai_provider(client)

    chunks = [chunk async for chunk in provider.stream("say hi")]

    assert chunks == ["he", "llo"]


async def test_openai_generate_wraps_sdk_api_error():
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock())))
    client.chat.completions.create.side_effect = _sdk_error(openai.APIError, "rate limited")
    provider = _openai_provider(client)

    with pytest.raises(ProviderAPIError, match="rate limited"):
        await provider.generate("say hi")


async def test_openai_generate_structured_wraps_sdk_api_error():
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock())))
    client.chat.completions.create.side_effect = _sdk_error(openai.APIError, "bad request")
    provider = _openai_provider(client)

    with pytest.raises(ProviderAPIError, match="bad request"):
        await provider.generate_structured("review this", Verdict)


async def test_openai_stream_wraps_sdk_api_error():
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock())))
    client.chat.completions.create.side_effect = _sdk_error(openai.APIError, "connection reset")
    provider = _openai_provider(client)

    with pytest.raises(ProviderAPIError, match="connection reset"):
        async for _ in provider.stream("say hi"):
            pass


async def test_openai_stream_wraps_sdk_api_error_mid_iteration():
    async def failing_stream():
        yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="he"))])
        raise _sdk_error(openai.APIError, "connection reset mid-stream")

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock())))
    client.chat.completions.create.return_value = failing_stream()
    provider = _openai_provider(client)

    chunks = []
    with pytest.raises(ProviderAPIError, match="connection reset mid-stream"):
        async for chunk in provider.stream("say hi"):
            chunks.append(chunk)

    assert chunks == ["he"]


# -- OllamaProvider -----------------------------------------------------------


def test_get_provider_resolves_ollama_without_any_api_key(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    provider = get_provider(ModelSpec(provider="ollama", model="qwen2.5-coder"))

    assert isinstance(provider, OllamaProvider)
    assert str(provider._client.base_url) == "http://localhost:11434/v1/"


def test_get_provider_points_ollama_at_the_configured_base_url():
    spec = ModelSpec(provider="ollama", model="qwen2.5-coder", base_url="http://gpu-box:11434/v1")

    provider = get_provider(spec)

    assert str(provider._client.base_url) == "http://gpu-box:11434/v1/"


def test_ollama_never_sends_the_openai_api_key(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-real-cloud-key")

    provider = get_provider(ModelSpec(provider="ollama", model="qwen2.5-coder"))

    assert provider._client.api_key == "ollama"


async def test_ollama_generate_structured_sends_a_json_schema_response_format():
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock())))
    client.chat.completions.create.return_value = _openai_content_response(
        '{"approved": true, "reason": "fine"}'
    )
    provider = OllamaProvider("qwen2.5-coder", client=client)

    result = await provider.generate_structured("review this", Verdict)

    assert result == Verdict(approved=True, reason="fine")
    _, kwargs = client.chat.completions.create.call_args
    assert kwargs["model"] == "qwen2.5-coder"
    # Ollama maps `json_schema.schema` onto its own grammar-constrained `format`.
    assert kwargs["response_format"]["type"] == "json_schema"
    assert kwargs["response_format"]["json_schema"]["schema"] == _strict_schema(Verdict)


async def test_ollama_errors_name_the_ollama_provider():
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock())))
    client.chat.completions.create.side_effect = _sdk_error(openai.APIError, "connection refused")
    provider = OllamaProvider("qwen2.5-coder", client=client)

    with pytest.raises(ProviderAPIError, match="connection refused") as excinfo:
        await provider.generate("say hi")

    assert excinfo.value.provider == "ollama"


# -- token usage --------------------------------------------------------


def _tokens(input_tokens, output_tokens, **cache):
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "cache_write_1h_tokens": 0,
    } | cache


async def test_anthropic_usage_adds_cache_reads_and_writes_to_the_prompt():
    client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock()))
    response = _anthropic_tool_response({"approved": True, "reason": "ok"})
    # The Messages API's `input_tokens` leaves out the cached part of the prompt.
    response.usage = SimpleNamespace(
        input_tokens=100,
        output_tokens=10,
        cache_read_input_tokens=2_000,
        cache_creation_input_tokens=300,
        cache_creation=SimpleNamespace(ephemeral_5m_input_tokens=0, ephemeral_1h_input_tokens=300),
    )
    client.messages.create.return_value = response
    reset_usage()

    await _anthropic_provider(client).generate_structured("review this", Verdict)

    assert usage() == _tokens(
        2_400, 10, cache_read_tokens=2_000, cache_write_tokens=300, cache_write_1h_tokens=300
    )


async def test_openai_usage_reads_the_cached_part_of_the_prompt():
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock())))
    client.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="hi"))],
        usage=SimpleNamespace(
            prompt_tokens=5_000,
            completion_tokens=3,
            prompt_tokens_details=SimpleNamespace(cached_tokens=4_096),
        ),
    )
    reset_usage()

    await _openai_provider(client).generate("say hi")

    assert usage() == _tokens(5_000, 3, cache_read_tokens=4_096)


async def test_anthropic_usage_is_summed_across_a_validation_retry():
    client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock()))
    invalid = _anthropic_tool_response({"approved": "not-a-bool"})
    valid = _anthropic_tool_response({"approved": True, "reason": "ok"})
    invalid.usage = SimpleNamespace(input_tokens=100, output_tokens=10)
    valid.usage = SimpleNamespace(input_tokens=120, output_tokens=15)
    client.messages.create.side_effect = [invalid, valid]
    reset_usage()

    await _anthropic_provider(client).generate_structured("review this", Verdict)

    assert usage() == _tokens(220, 25)


async def test_openai_usage_reads_prompt_and_completion_tokens():
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock())))
    client.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="hi"))],
        usage=SimpleNamespace(prompt_tokens=7, completion_tokens=3),
    )
    reset_usage()

    await _openai_provider(client).generate("say hi")
    await _openai_provider(client).generate("say hi")

    assert usage() == _tokens(14, 6)


async def test_usage_is_null_once_a_call_reports_none():
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock())))
    client.chat.completions.create.side_effect = [
        SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="hi"))],
            usage=SimpleNamespace(prompt_tokens=7, completion_tokens=3),
        ),
        # An Ollama server that omits usage.
        SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="hi"))], usage=None
        ),
    ]
    provider = OllamaProvider("llama3", client=client)
    reset_usage()

    await provider.generate("say hi")
    await provider.generate("say hi")

    assert usage() == _tokens(None, None)


async def test_concurrent_reviews_keep_their_own_usage():
    async def review(tokens: int) -> dict[str, int | None]:
        reset_usage()
        await asyncio.sleep(0)  # let the other review record in between
        record_usage({"input_tokens": tokens, "output_tokens": tokens})
        await asyncio.sleep(0)
        return usage()

    first, second = await asyncio.gather(review(5), review(7))

    assert first == _tokens(5, 5)
    assert second == _tokens(7, 7)


def test_usage_recorded_inside_asyncio_run_reaches_the_caller():
    async def call_model() -> None:
        record_usage({"input_tokens": 3, "output_tokens": 2})

    reset_usage()
    asyncio.run(call_model())

    assert usage() == _tokens(3, 2)
