"""Run the loop through the real Anthropic SDK with a mocked HTTP layer.

Checks what actually goes over the wire (beta header, fallbacks, effort,
thinking blocks sent back unchanged) without calling the API.
"""

import json

import httpx2
from anthropic import AsyncAnthropic

from core.agent import REFUSAL_FALLBACK_BETA, Agent
from core.tools import ToolRegistry


def _message(id: str, stop_reason: str, content: list, inp: int, out: int) -> dict:
    return {
        "id": id,
        "type": "message",
        "role": "assistant",
        "model": "claude-sonnet-5-5",
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "content": content,
        "usage": {"input_tokens": inp, "output_tokens": out},
    }


async def test_wire_format(settings) -> None:
    reg = ToolRegistry()

    @reg.register(
        description="Add.",
        input_schema={"type": "object", "properties": {"a": {"type": "number"}, "b": {"type": "number"}}},
    )
    def add(a: float, b: float) -> float:
        return a + b

    replies = [
        _message(
            "msg_1",
            "tool_use",
            [
                {"type": "thinking", "thinking": "", "signature": "sig-1"},
                {"type": "tool_use", "id": "tu_1", "name": "add", "input": {"a": 2, "b": 3}},
            ],
            10,
            5,
        ),
        _message("msg_2", "end_turn", [{"type": "text", "text": "5"}], 20, 2),
    ]
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(200, json=replies[len(requests) - 1])

    client = AsyncAnthropic(
        api_key="test-key", http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    )
    settings.anthropic_effort = "medium"
    result = await Agent(name="t", registry=reg, tool_names=["add"], client=client, settings=settings).run("2+3?")

    assert result.text == "5"
    second = requests[1]
    assert second.url.path == "/v1/messages"
    assert REFUSAL_FALLBACK_BETA in second.headers["anthropic-beta"]
    body = json.loads(second.content)
    assert body["fallbacks"] == "default"
    assert body["output_config"] == {"effort": "medium"}
    assert body["tools"][0]["name"] == "add"
    assistant = body["messages"][1]["content"]
    assert assistant[0] == {"type": "thinking", "thinking": "", "signature": "sig-1"}
    assert body["messages"][2]["content"] == [{"type": "tool_result", "tool_use_id": "tu_1", "content": "5"}]
