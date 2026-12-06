"""The `ModelProvider` base class every concrete provider extends."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import ClassVar, TypeVar

from pydantic import BaseModel, ValidationError

from marginal.providers.errors import ProviderAPIError, ProviderResponseError

_Response = TypeVar("_Response")


class ModelProvider(ABC):
    """A callable LLM backend, resolved from one `provider` value in `models:`.

    A subclass makes the SDK calls; this class turns the SDK's errors into
    `ProviderAPIError` and records each response's token usage, so every
    provider reports both the same way.
    """

    # The `provider` value, used in error messages.
    _name: ClassVar[str]
    # The SDK's base error, raised as `ProviderAPIError` instead.
    _api_error: ClassVar[type[Exception]]

    @abstractmethod
    async def generate(self, prompt: str, **kwargs: object) -> str:
        """Generate a single text completion for `prompt`."""

    @abstractmethod
    async def generate_structured(
        self, prompt: str, schema: type[BaseModel], *, effort: str | None = None, **kwargs: object
    ) -> BaseModel:
        """Generate a completion validated against `schema`.

        `effort` ("low" to "max") asks for less or more thinking where the API
        has such a setting; a provider without one ignores it.
        """

    # Declared without `async` on purpose: concrete implementations are async
    # generator functions (`async def ...: yield ...`), which return an
    # AsyncIterator directly when called rather than a coroutine to await.
    @abstractmethod
    def stream(self, prompt: str, **kwargs: object) -> AsyncIterator[str]:
        """Stream a text completion for `prompt` as it's generated."""

    @abstractmethod
    def _usage(self, response: object) -> dict[str, int | None]:
        """The tokens an SDK response used, keyed as in `USAGE_KEYS`; None
        where it doesn't say."""

    @contextmanager
    def _api_errors(self) -> Iterator[None]:
        """Raise the SDK's errors inside the block as `ProviderAPIError`."""
        try:
            yield
        except self._api_error as exc:
            raise ProviderAPIError(self._name, str(exc), getattr(exc, "status_code", None)) from exc

    async def _send(self, request: Awaitable[_Response]) -> _Response:
        """Await one SDK call and record the tokens its response used."""
        with self._api_errors():
            response = await request
        record_usage(self._usage(response))
        return response


async def retry_once_on_validation_error(
    provider: str, attempt: Callable[[], Awaitable[BaseModel]]
) -> BaseModel:
    """Await `attempt()`, calling it once more if its output fails schema validation.

    A second `ValidationError` becomes a `ProviderResponseError`; any other
    error from `attempt` propagates on the first try, unretried.
    """
    validation_error: ValidationError | None = None
    for _ in range(2):
        try:
            return await attempt()
        except ValidationError as exc:
            validation_error = exc
    raise ProviderResponseError(
        f"{provider} structured output failed schema validation after retrying once: "
        f"{validation_error}"
    ) from validation_error


# The tokens a model call used, keyed as Pydantic's genai-prices counts them:
# `input_tokens` is the whole prompt, cache reads and writes included; the
# cache counts say how much of it was priced at a cache rate, and
# `cache_write_1h_tokens` how much of `cache_write_tokens` is kept for an hour.
# `output_tokens` includes thinking.
# Here, not in `ollama.py`: `marginal doctor` reads it without the `openai` package.
DEFAULT_OLLAMA_BASE_URL = "http://localhost:11434/v1"

USAGE_KEYS = (
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "cache_write_1h_tokens",
)

# Tokens summed over every model call since the last `reset_usage()`. A count
# stays None once any call didn't report it (e.g. an Ollama server that omits
# usage), since a partial sum would understate the cost. Held in a context
# variable, so reviews in different threads or asyncio tasks keep their own
# totals; tasks a review starts share its dict, so their calls count too.
_usage: ContextVar[dict[str, int | None]] = ContextVar("marginal_usage")


def _zero() -> dict[str, int | None]:
    return dict.fromkeys(USAGE_KEYS, 0)


def _totals() -> dict[str, int | None]:
    totals = _usage.get(None)
    if totals is None:
        totals = _zero()
        _usage.set(totals)
    return totals


def reset_usage() -> None:
    _usage.set(_zero())


def record_usage(call: dict[str, int | None]) -> None:
    """Add one call's tokens to the totals. A cache count the provider
    doesn't report is 0, but a missing input or output count makes that
    total unknown."""
    totals = _totals()
    for key in USAGE_KEYS:
        value = call.get(key, None if key in ("input_tokens", "output_tokens") else 0)
        total = totals[key]
        totals[key] = None if value is None or total is None else total + value


def anthropic_usage(fields: dict[str, object]) -> dict[str, int | None]:
    """The Messages API's `usage`, as a dict, keyed as in `USAGE_KEYS`. Its
    `input_tokens` leaves out cache reads and writes, so they're added back."""
    uncached = fields.get("input_tokens")
    read = fields.get("cache_read_input_tokens") or 0
    write = fields.get("cache_creation_input_tokens") or 0
    by_span = fields.get("cache_creation") or {}
    if not isinstance(by_span, dict):
        by_span = vars(by_span)
    return {
        "input_tokens": None if uncached is None else uncached + read + write,
        "output_tokens": fields.get("output_tokens"),
        "cache_read_tokens": read,
        "cache_write_tokens": write,
        "cache_write_1h_tokens": by_span.get("ephemeral_1h_input_tokens") or 0,
    }


def usage() -> dict[str, int | None]:
    """The tokens used since the last `reset_usage()`, keyed as in `USAGE_KEYS`."""
    return dict(_totals())
