from dataclasses import dataclass
from typing import Any


@dataclass(slots=True)
class TokenUsage:
    """Tokens the chat model reported for the calls made while preparing an answer."""

    prompt_tokens: int = 0
    completion_tokens: int = 0

    def add(self, message: Any) -> None:
        usage = getattr(message, "usage_metadata", None)
        if usage:
            self.prompt_tokens += int(usage.get("input_tokens") or 0)
            self.completion_tokens += int(usage.get("output_tokens") or 0)


class UsageCountingModel:
    """Wraps a chat model so every completed ``ainvoke`` adds its usage to ``usage``.

    The pipeline's helper calls (routing check, query rewrite, reformulation) all go through
    ``ainvoke``. A call that is cancelled or times out before the model answers reports no
    usage and adds nothing.
    """

    def __init__(self, model: Any, usage: TokenUsage) -> None:
        self._model = model
        self.usage = usage

    async def ainvoke(self, messages: Any, **kwargs: Any) -> Any:
        response = await self._model.ainvoke(messages, **kwargs)
        self.usage.add(response)
        return response
