"""`ModelProvider` backed by the Anthropic Messages API."""

from __future__ import annotations

from collections.abc import AsyncIterator

import anthropic
from pydantic import BaseModel

from marginal.providers.base import ModelProvider, anthropic_usage, retry_once_on_validation_error
from marginal.providers.credentials import require_env
from marginal.providers.errors import ProviderResponseError

DEFAULT_MAX_TOKENS = 4096
# On the newest Claude models thinking is always on and counts toward
# max_tokens, so structured output needs room for it before the tool call.
STRUCTURED_MAX_TOKENS = 16_000
_STRUCTURED_OUTPUT_TOOL = "emit_structured_output"


def _find_tool_input(response: object, tool_name: str) -> dict | None:
    for block in response.content:
        if getattr(block, "type", None) == "tool_use" and block.name == tool_name:
            return block.input
    return None


# Anthropic's strict tool use compiles `input_schema` into a grammar and
# rejects the whole request with a 400 if the schema uses a keyword outside
# its supported subset. Two lists, not one denylist of keywords known to be
# rejected -- a denylist alone only protects against keywords someone already
# thought to list (v0.2.3 shipped broken exactly this way, missing
# `uniqueItems`). A keyword that's neither confirmed-supported nor
# confirmed-unsupported raises immediately, in a test, the moment a schema
# uses it, rather than silently shipping something unvetted to production.
#
# Confirmed unsupported (Anthropic's docs, plus `minimum`/`maximum`
# reproduced live in production) -- deliberately stripped from the wire
# schema. Pydantic still enforces the same bound locally when the response
# is validated, so only the server-side guarantee for that bound is lost.
_STRICT_MODE_STRIPPED_KEYWORDS = frozenset(
    {
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "minLength",
        "maxLength",
        "maxItems",
        "uniqueItems",
    }
)

# Confirmed supported -- left as-is.
_STRICT_MODE_ALLOWED_KEYWORDS = frozenset(
    {
        "type",
        "properties",
        "required",
        "items",
        "enum",
        "$ref",
        "$defs",
        "additionalProperties",
        "anyOf",
        "description",
        "title",
    }
)


def _strict_input_schema(schema: type[BaseModel]) -> dict:
    """`schema`'s JSON schema, adapted to what strict tool use accepts.

    Raises `ValueError` if the schema uses a keyword in neither
    `_STRICT_MODE_ALLOWED_KEYWORDS` nor `_STRICT_MODE_STRIPPED_KEYWORDS` --
    add it to one of them only after confirming, against Anthropic's
    strict-tool-use docs, which one it actually belongs in.
    """
    return _adapt_node(schema.model_json_schema())


# `$defs` maps arbitrary type names to schemas; `properties` maps arbitrary
# field names to schemas. Their keys are names chosen by our own models, not
# JSON Schema keywords, so they're exempt from the keyword checks below --
# only their *values* are schema nodes that need adapting/validating.
_NAME_KEYED_CONTAINERS = frozenset({"$defs", "properties"})


def _adapt_node(node: object) -> object:
    if isinstance(node, list):
        return [_adapt_node(item) for item in node]
    if not isinstance(node, dict):
        return node
    nullable_type = _nullable_type(node)
    if nullable_type is not None:
        return {"type": [nullable_type, "null"]}
    unrecognized = node.keys() - _STRICT_MODE_ALLOWED_KEYWORDS - _STRICT_MODE_STRIPPED_KEYWORDS
    if unrecognized:
        raise ValueError(
            f"schema uses keyword(s) {sorted(unrecognized)!r} not vetted against "
            "Anthropic's strict tool use -- confirm support before allowlisting them"
        )
    if "additionalProperties" in node and node["additionalProperties"] is not False:
        raise ValueError(
            "strict tool use requires additionalProperties: false wherever it "
            f"appears, got {node['additionalProperties']!r}"
        )
    return {
        key: _adapt_value(key, value)
        for key, value in node.items()
        if key not in _STRICT_MODE_STRIPPED_KEYWORDS
    }


def _adapt_value(key: str, value: object) -> object:
    if key in _NAME_KEYED_CONTAINERS and isinstance(value, dict):
        return {name: _adapt_node(sub_schema) for name, sub_schema in value.items()}
    return _adapt_node(value)


def _nullable_type(node: dict) -> str | None:
    """The bare type of pydantic's `X | None` rendering, or None if `node` isn't one.

    Pydantic renders an optional field as `anyOf: [{type: X}, {type: "null"}]`;
    the single-type-array form `{"type": [X, "null"]}` is the one Anthropic's
    docs describe for a nullable field, so it's the safer shape to send.
    """
    branches = node.get("anyOf")
    if not isinstance(branches, list) or len(branches) != 2:
        return None
    types = [branch.get("type") for branch in branches if isinstance(branch, dict)]
    if len(types) != 2 or None in types or "null" not in types:
        return None
    return next(candidate for candidate in types if candidate != "null")


class AnthropicProvider(ModelProvider):
    """`ModelProvider` for a single Claude model."""

    _name = "anthropic"
    _api_error = anthropic.APIError

    def __init__(
        self,
        model: str,
        *,
        base_url: str | None = None,
        client: anthropic.AsyncAnthropic | None = None,
    ) -> None:
        self._model = model
        self._client = client or anthropic.AsyncAnthropic(
            api_key=require_env("ANTHROPIC_API_KEY", provider="anthropic"), base_url=base_url
        )

    def _usage(self, response: object) -> dict[str, int | None]:
        usage = getattr(response, "usage", None)
        return anthropic_usage(vars(usage) if usage is not None else {})

    async def generate(self, prompt: str, **kwargs: object) -> str:
        response = await self._send(
            self._client.messages.create(
                model=self._model,
                max_tokens=kwargs.pop("max_tokens", DEFAULT_MAX_TOKENS),
                messages=[{"role": "user", "content": prompt}],
                **kwargs,
            )
        )
        return "".join(
            block.text for block in response.content if getattr(block, "type", None) == "text"
        )

    async def generate_structured(
        self, prompt: str, schema: type[BaseModel], *, effort: str | None = None, **kwargs: object
    ) -> BaseModel:
        max_tokens = kwargs.pop("max_tokens", STRUCTURED_MAX_TOKENS)
        if effort is not None:
            # `output_config` isn't a typed parameter in the oldest anthropic
            # SDK marginal supports, so it goes in the raw request body.
            extra_body = {**(kwargs.get("extra_body") or {}), "output_config": {"effort": effort}}
            kwargs["extra_body"] = extra_body
        input_schema = _strict_input_schema(schema)

        async def attempt() -> BaseModel:
            response = await self._send(
                self._client.messages.create(
                    model=self._model,
                    max_tokens=max_tokens,
                    messages=[{"role": "user", "content": prompt}],
                    tools=[
                        {
                            "name": _STRUCTURED_OUTPUT_TOOL,
                            "description": "Return the requested structured output.",
                            "input_schema": input_schema,
                            "strict": True,
                        }
                    ],
                    # The newest Claude models reject a forced tool_choice
                    # ("tool" or "any"), so the tool is asked for in `system`.
                    tool_choice={"type": "auto"},
                    system=f"Answer only by calling the {_STRUCTURED_OUTPUT_TOOL} tool.",
                    **kwargs,
                )
            )
            # A refusal won't change on a retry, so it fails the call at once.
            if getattr(response, "stop_reason", None) == "refusal":
                raise ProviderResponseError(f"{self._name} model declined to answer (refusal)")
            # A reply without the tool call validates as None, which fails like
            # malformed input and so gets the same single retry.
            return schema.model_validate(_find_tool_input(response, _STRUCTURED_OUTPUT_TOOL))

        return await retry_once_on_validation_error(self._name, attempt)

    async def stream(self, prompt: str, **kwargs: object) -> AsyncIterator[str]:
        with self._api_errors():
            response = await self._client.messages.create(
                model=self._model,
                max_tokens=kwargs.pop("max_tokens", DEFAULT_MAX_TOKENS),
                messages=[{"role": "user", "content": prompt}],
                stream=True,
                **kwargs,
            )
            async for event in response:
                if event.type == "content_block_delta" and event.delta.type == "text_delta":
                    yield event.delta.text
