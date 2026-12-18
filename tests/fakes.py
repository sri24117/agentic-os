"""A scripted stand-in for the Anthropic client, so tests never call the real API."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any


def text_block(text: str) -> SimpleNamespace:
    return SimpleNamespace(type="text", text=text)


def tool_use_block(id: str, name: str, input: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(type="tool_use", id=id, name=name, input=input)


def response(
    *blocks: SimpleNamespace,
    stop_reason: str = "end_turn",
    model: str = "claude-sonnet-5-5",
    input_tokens: int = 100,
    output_tokens: int = 50,
    stop_details: Any = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        content=list(blocks),
        stop_reason=stop_reason,
        stop_details=stop_details,
        model=model,
        usage=SimpleNamespace(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_input_tokens=0,
            cache_creation_input_tokens=0,
        ),
    )


class _Messages:
    def __init__(self, owner: FakeClient) -> None:
        self._owner = owner

    async def create(self, **params: Any) -> Any:
        # Copy the message list: the loop keeps appending to the same list.
        snapshot = {**params, "messages": list(params["messages"])}
        self._owner.calls.append(snapshot)
        if not self._owner.script:
            raise AssertionError("FakeClient ran out of scripted responses")
        item = self._owner.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeClient:
    def __init__(self, *script: Any) -> None:
        self.script = list(script)
        self.calls: list[dict[str, Any]] = []
        self.messages = _Messages(self)
        self.beta = SimpleNamespace(messages=_Messages(self))
