"""`ModelProvider` backed by the OpenAI Chat Completions API."""

from __future__ import annotations

from collections.abc import AsyncIterator

import openai
from pydantic import BaseModel

from marginal.providers.base import ModelProvider, retry_once_on_validation_error
from marginal.providers.credentials import require_env
from marginal.providers.errors import ProviderAPIError, ProviderResponseError


def _strict_schema(schema: type[BaseModel]) -> dict:
    """`schema` as OpenAI's strict mode accepts it: every property in
    `required`, a field with a default made nullable. The SDK's public
    `pydantic_function_tool` does this conversion."""
    return openai.pydantic_function_tool(schema)["function"]["parameters"]


class OpenAIProvider(ModelProvider):
    """`ModelProvider` for a single OpenAI (or Codex) model."""

    _name = "openai"
    _api_error = openai.APIError
    # OpenAI's reasoning_effort takes marginal's effort names as they are.
    _sends_effort = True

    def __init__(
        self,
        model: str,
        *,
        base_url: str | None = None,
        client: openai.AsyncOpenAI | None = None,
    ) -> None:
        self._model = model
        self._client = client or openai.AsyncOpenAI(
            api_key=require_env("OPENAI_API_KEY", provider="openai"), base_url=base_url
        )

    def _usage(self, response: object) -> dict[str, int | None]:
        # `prompt_tokens` includes the cached ones, which OpenAI caches on its own.
        usage = getattr(response, "usage", None)
        details = getattr(usage, "prompt_tokens_details", None)
        return {
            "input_tokens": getattr(usage, "prompt_tokens", None),
            "output_tokens": getattr(usage, "completion_tokens", None),
            "cache_read_tokens": getattr(details, "cached_tokens", None) or 0,
        }

    async def generate(self, prompt: str, **kwargs: object) -> str:
        response = await self._send(
            self._client.chat.completions.create(
                model=self._model,
                messages=[{"role": "user", "content": prompt}],
                **kwargs,
            )
        )
        return response.choices[0].message.content or ""

    async def generate_structured(
        self, prompt: str, schema: type[BaseModel], *, effort: str | None = None, **kwargs: object
    ) -> BaseModel:
        if effort is not None and self._sends_effort:
            kwargs["reasoning_effort"] = effort

        async def attempt() -> BaseModel:
            response = await self._send(
                self._client.chat.completions.create(
                    model=self._model,
                    messages=[{"role": "user", "content": prompt}],
                    response_format={
                        "type": "json_schema",
                        "json_schema": {
                            "name": schema.__name__,
                            "schema": _strict_schema(schema),
                            "strict": True,
                        },
                    },
                    **kwargs,
                )
            )
            content = response.choices[0].message.content
            if content is None:
                raise ProviderResponseError(
                    f"{self._name} provider returned no structured-output content"
                )
            return schema.model_validate_json(content)

        try:
            return await retry_once_on_validation_error(self._name, attempt)
        except ProviderAPIError as exc:
            rejected = exc.status == 400 and "reasoning_effort" in exc.message
            if not rejected or "reasoning_effort" not in kwargs:
                raise
            # A model without reasoning, such as gpt-4o, rejects the parameter:
            # run it at its default rather than fail the call.
            del kwargs["reasoning_effort"]
            return await retry_once_on_validation_error(self._name, attempt)

    async def stream(self, prompt: str, **kwargs: object) -> AsyncIterator[str]:
        with self._api_errors():
            response = await self._client.chat.completions.create(
                model=self._model,
                messages=[{"role": "user", "content": prompt}],
                stream=True,
                **kwargs,
            )
            async for chunk in response:
                delta = chunk.choices[0].delta.content
                if delta:
                    yield delta
