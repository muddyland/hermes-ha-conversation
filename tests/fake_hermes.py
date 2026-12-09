"""A fake Hermes API server (OpenAI-compatible /v1) for tests, built on aiohttp."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aiohttp import web

API_KEY = "test-api-key-123"


def sse(event: str, data: dict[str, Any]) -> bytes:
    """Encode one SSE frame the way Hermes does (``event:`` line, ``data: <json>``, blank line)."""
    return f"event: {event}\ndata: {json.dumps(data)}\n\n".encode()


def text_delta(delta: str, *, item_id: str = "msg_final", output_index: int = 1) -> bytes:
    """A ``response.output_text.delta`` frame."""
    return sse(
        "response.output_text.delta",
        {
            "type": "response.output_text.delta",
            "item_id": item_id,
            "output_index": output_index,
            "content_index": 0,
            "delta": delta,
        },
    )


def message_added(item_id: str = "msg_final", output_index: int = 1) -> bytes:
    """``response.output_item.added`` for the (final) assistant message item."""
    return sse(
        "response.output_item.added",
        {
            "type": "response.output_item.added",
            "output_index": output_index,
            "item": {"id": item_id, "type": "message", "status": "in_progress", "role": "assistant", "content": []},
        },
    )


def commentary_item(text: str, *, item_id: str = "msg_commentary_1", output_index: int = 0) -> list[bytes]:
    """A commentary message as Hermes emits it: one completed item, sent as added + done."""
    item = {
        "id": item_id,
        "status": "completed",
        "phase": "commentary",
        "type": "message",
        "role": "assistant",
        "content": [{"type": "output_text", "text": text}],
    }
    return [
        sse(event, {"type": event, "output_index": output_index, "item": item})
        for event in ("response.output_item.added", "response.output_item.done")
    ]


def function_call(name: str, arguments: str, *, call_id: str = "call_1", output_index: int = 1) -> list[bytes]:
    """A tool call as Hermes reports it: a ``function_call`` item, sent as added + done."""
    return [
        sse(
            event,
            {
                "type": event,
                "output_index": output_index,
                "item": {
                    "id": f"fc_{call_id}",
                    "type": "function_call",
                    "status": status,
                    "name": name,
                    "call_id": call_id,
                    "arguments": arguments,
                },
            },
        )
        for event, status in (("response.output_item.added", "in_progress"), ("response.output_item.done", "completed"))
    ]


def function_call_output(output: Any, *, call_id: str = "call_1", output_index: int = 2) -> list[bytes]:
    """A tool result: a ``function_call_output`` item, sent as added + done.

    ``output`` is a string, or Hermes's list of ``input_text`` parts.
    """
    item = {"id": f"fco_{call_id}", "type": "function_call_output", "call_id": call_id, "output": output}
    return [
        sse(event, {"type": event, "output_index": output_index, "item": item})
        for event in ("response.output_item.added", "response.output_item.done")
    ]


def recorded_stream(name: str = "voice_tool_call.sse") -> list[bytes]:
    """A stream captured from a real Hermes, one frame per list item.

    ``voice_tool_call.sse``: a Claude model says "Let me look that up." as normal text on message item 0,
    runs ``web_search`` (the tool output is shortened), then adds the answer to the same message item.
    """
    raw = (Path(__file__).parent / "fixtures" / name).read_bytes()
    return [frame + b"\n\n" for frame in raw.split(b"\n\n") if frame.strip()]


def completed(text: str = "", status: str = "completed") -> bytes:
    """The terminal ``response.<status>`` frame with the final message in ``output``."""
    output = [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}]
    return sse(
        f"response.{status}",
        {"type": f"response.{status}", "response": {"id": "resp_1", "status": status, "output": output}},
    )


def failed(message: str) -> bytes:
    """A ``response.failed`` frame."""
    return sse(
        "response.failed",
        {
            "type": "response.failed",
            "response": {"id": "resp_1", "status": "failed", "output": [], "error": {"message": message}},
        },
    )


def simple_stream(*deltas: str) -> list[bytes]:
    """A minimal successful stream with the given text deltas."""
    return [
        sse("response.created", {"type": "response.created", "response": {"id": "resp_1", "status": "in_progress"}}),
        message_added(),
        *(text_delta(d) for d in deltas),
        completed("".join(deltas)),
    ]


@dataclass
class FakeHermes:
    """Configurable fake Hermes server. Set the attributes, then point a client at ``url``."""

    models: list[str] = field(default_factory=lambda: ["hermes-agent"])
    models_status: int = 200
    responses_status: int = 200
    stream: list[bytes] = field(default_factory=lambda: simple_stream("Hello", " there."))
    json_body: dict[str, Any] | None = None
    raw_json_body: str | None = None  # sent as application/json exactly as given, valid or not
    redirect_to: str | None = None  # answer every request with a 307 to this address
    stall_after: int | None = None  # after this many stream chunks, go silent (connection stays open)
    chunk_delay: float = 0.0
    requests: list[dict[str, Any]] = field(default_factory=list)
    headers: list[dict[str, str]] = field(default_factory=list)
    url: str = ""

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/v1/models", self._models)
        app.router.add_post("/v1/responses", self._responses)
        return app

    def _auth_ok(self, request: web.Request) -> bool:
        self.headers.append(dict(request.headers))
        if self.redirect_to:
            raise web.HTTPTemporaryRedirect(self.redirect_to)
        return request.headers.get("Authorization") == f"Bearer {API_KEY}"

    async def _models(self, request: web.Request) -> web.StreamResponse:
        if not self._auth_ok(request):
            return web.json_response({"error": {"message": "Invalid API key"}}, status=401)
        if self.models_status != 200:
            return web.json_response({"error": {"message": "boom"}}, status=self.models_status)
        return web.json_response({"object": "list", "data": [{"id": m, "object": "model"} for m in self.models]})

    async def _responses(self, request: web.Request) -> web.StreamResponse:
        if not self._auth_ok(request):
            return web.json_response({"error": {"message": "Invalid API key"}}, status=401)
        self.requests.append(await request.json())
        if self.responses_status != 200:
            return web.json_response({"error": {"message": "boom"}}, status=self.responses_status)
        if self.raw_json_body is not None:
            return web.Response(text=self.raw_json_body, content_type="application/json")
        if self.json_body is not None:
            return web.json_response(self.json_body)
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache"})
        await resp.prepare(request)
        for sent, chunk in enumerate(self.stream):
            if sent == self.stall_after:
                await asyncio.sleep(30)
            if self.chunk_delay:
                await asyncio.sleep(self.chunk_delay)
            await resp.write(chunk)
        await resp.write_eof()
        return resp
