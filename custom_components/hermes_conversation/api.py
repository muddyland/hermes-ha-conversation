"""Client for the Hermes Agent API server (OpenAI-compatible ``/v1``).

Independent of Home Assistant: it only needs an ``aiohttp.ClientSession``.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import aiohttp

_LOGGER = logging.getLogger(__name__)

SENTENCE_ENDINGS = (".", "!", "?", "…", "。", "！", "？")
TERMINAL_OK = ("response.completed", "response.incomplete")
TERMINAL_ERROR = ("response.failed", "response.cancelled", "error")


class HermesError(Exception):
    """Base error talking to Hermes."""


class HermesAuthError(HermesError):
    """The API key was rejected (401/403)."""


class HermesConnectionError(HermesError):
    """Hermes could not be reached (network error, timeout or 5xx)."""


class HermesResponseError(HermesError):
    """Hermes answered, but with an error or something unexpected."""


@dataclass(frozen=True, slots=True)
class TextDelta:
    """A piece of reply text to speak."""

    text: str


@dataclass(frozen=True, slots=True)
class ToolCall:
    """Hermes started one of its own tools (a ``function_call`` output item)."""

    call_id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ToolOutput:
    """A Hermes tool finished (a ``function_call_output`` item); ``output`` is its text."""

    call_id: str
    name: str
    output: str


type StreamEvent = TextDelta | ToolCall | ToolOutput


def normalize_url(url: str) -> str:
    """Normalize a base URL: trim, lowercase scheme and host, drop trailing slashes."""
    parts = urlsplit(url.strip())
    path = parts.path.rstrip("/")
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, parts.query, ""))


class SSEParser:
    """Incremental Server-Sent Events parser.

    ``feed`` takes raw bytes (split anywhere) and returns complete ``(event, data)`` tuples.
    Comment lines (``: keepalive``) and ``id``/``retry`` fields are ignored.
    """

    def __init__(self) -> None:
        self._buffer = b""
        self._event: str | None = None
        self._data: list[str] = []

    def feed(self, chunk: bytes) -> list[tuple[str | None, str]]:
        """Add bytes, return the events completed by them."""
        self._buffer += chunk
        events: list[tuple[str | None, str]] = []
        while (newline := self._buffer.find(b"\n")) >= 0:
            raw, self._buffer = self._buffer[:newline], self._buffer[newline + 1 :]
            line = raw.removesuffix(b"\r").decode("utf-8", errors="replace")
            if not line:
                if self._data:
                    events.append((self._event, "\n".join(self._data)))
                self._event, self._data = None, []
                continue
            if line.startswith(":"):
                continue
            field, _, value = line.partition(":")
            value = value.removeprefix(" ")
            if field == "event":
                self._event = value
            elif field == "data":
                self._data.append(value)
        return events


def _message_text(item: dict[str, Any]) -> str:
    """Concatenate the output_text parts of a Responses ``message`` item."""
    return "".join(
        part.get("text") or ""
        for part in item.get("content") or []
        if isinstance(part, dict) and part.get("type") == "output_text"
    )


def _error_message(payload: dict[str, Any], default: str) -> str:
    """Find a human readable error message in an error/failed payload."""
    for candidate in (payload.get("response"), payload):
        if not isinstance(candidate, dict):
            continue
        error = candidate.get("error")
        if isinstance(error, dict) and error.get("message"):
            return str(error["message"])
        if isinstance(error, str) and error:
            return error
        if candidate.get("message"):
            return str(candidate["message"])
    return default


def _sentence_break(text: str) -> str:
    """What to put after spoken progress text so TTS treats it as its own sentence."""
    return "\n" if text.rstrip().endswith(SENTENCE_ENDINGS) else ".\n"


class ResponseStreamReader:
    """Turns Hermes Responses stream events into text to speak and tool events.

    Commentary items (``"phase": "commentary"``, text the model writes next to tool calls) are
    skipped unless ``speak_progress`` is set; then their text is emitted followed by a sentence
    break. ``done`` turns true at the terminal event.
    """

    def __init__(self, *, speak_progress: bool = False) -> None:
        self.speak_progress = speak_progress
        self.done = False
        self.text_emitted = False
        self._phase_by_id: dict[str, str | None] = {}
        self._phase_by_index: dict[int, str | None] = {}
        self._commentary_streamed: dict[str, str] = {}  # item key -> text streamed so far
        self._commentary_finished: set[str] = set()
        self._tool_names: dict[str, str] = {}  # call id -> tool name
        self._tool_outputs: set[str] = set()
        self._answer = ""  # answer text (not commentary) emitted so far

    def _phase(self, payload: dict[str, Any]) -> tuple[str, str | None]:
        """Return (item key, phase) for an event that references an output item."""
        item_id = payload.get("item_id")
        index = payload.get("output_index")
        if item_id is not None and item_id in self._phase_by_id:
            return str(item_id), self._phase_by_id[item_id]
        if index is not None and index in self._phase_by_index:
            return f"#{index}", self._phase_by_index[index]
        return str(item_id if item_id is not None else f"#{index}"), None

    def _remember_item(self, payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        item = payload.get("item") or {}
        phase = item.get("phase")
        if (item_id := item.get("id")) is not None:
            self._phase_by_id[item_id] = phase
        if (index := payload.get("output_index")) is not None:
            self._phase_by_index[index] = phase
        key = str(item_id) if item_id is not None else f"#{payload.get('output_index')}"
        return key, item

    def _emit(self, text: str) -> list[StreamEvent]:
        if not text:
            return []
        self.text_emitted = True
        return [TextDelta(text)]

    def _tool_item(self, item: dict[str, Any]) -> list[StreamEvent]:
        """Report a tool call or tool output once per call id (Hermes sends both added and done)."""
        call_id = str(item.get("call_id") or item.get("id") or "")
        if item.get("type") == "function_call":
            if call_id in self._tool_names:
                return []
            name = str(item.get("name") or "unknown")
            self._tool_names[call_id] = name
            return [ToolCall(call_id, name, _tool_arguments(item.get("arguments")))]
        if call_id in self._tool_outputs:
            return []
        self._tool_outputs.add(call_id)
        return [ToolOutput(call_id, self._tool_names.get(call_id, "unknown"), _tool_output(item.get("output")))]

    def _finish_commentary(self, key: str, text: str) -> list[StreamEvent]:
        """Speak a commentary item once: whatever was not streamed yet, then a sentence break."""
        if key in self._commentary_finished or not self.speak_progress:
            return []
        self._commentary_finished.add(key)
        streamed = self._commentary_streamed.pop(key, "")
        full = text if text.startswith(streamed) else streamed
        rest = full[len(streamed) :]
        if not full.strip():
            return []
        return self._emit(rest + _sentence_break(full))

    def _close_open_commentary(self) -> list[StreamEvent]:
        out: list[StreamEvent] = []
        for key, streamed in list(self._commentary_streamed.items()):
            out += self._finish_commentary(key, streamed)
        return out

    def handle(self, event: str | None, data: str) -> list[StreamEvent]:
        """Handle one SSE event, return the text pieces and tool events it adds."""
        if self.done:
            return []
        try:
            payload = json.loads(data)
        except ValueError:
            _LOGGER.debug("Ignoring non-JSON SSE data for event %s", event)
            return []
        if not isinstance(payload, dict):
            return []
        event = event or payload.get("type")

        if event == "response.output_item.added" or event == "response.output_item.done":
            key, item = self._remember_item(payload)
            if item.get("type") in ("function_call", "function_call_output"):
                return self._tool_item(item)
            if item.get("phase") == "commentary" and item.get("type", "message") == "message":
                text = _message_text(item)
                if event == "response.output_item.done" or item.get("status") == "completed":
                    return self._finish_commentary(key, text)
            return []

        if event == "response.output_text.delta":
            delta = payload.get("delta") or ""
            key, phase = self._phase(payload)
            if phase == "commentary":
                if not self.speak_progress or key in self._commentary_finished:
                    return []
                self._commentary_streamed[key] = self._commentary_streamed.get(key, "") + delta
                return self._emit(delta)
            self._answer += delta
            return self._close_open_commentary() + self._emit(delta)

        if event in TERMINAL_OK:
            self.done = True
            out = self._close_open_commentary()
            # The final answer is normally streamed as deltas; speak whatever part of it was not.
            response = payload.get("response") or {}
            answer = output_text(response.get("output") or [], speak_progress=False)
            if answer.startswith(self._answer):
                out += self._emit(answer[len(self._answer) :])
            return out

        if event in TERMINAL_ERROR:
            self.done = True
            default = "Hermes cancelled the response" if event == "response.cancelled" else "Hermes reported an error"
            raise HermesResponseError(_error_message(payload, default))

        return []


def _tool_arguments(arguments: Any) -> dict[str, Any]:
    """Tool call arguments as a dict: Hermes sends a JSON string; anything else is kept as ``raw``."""
    if isinstance(arguments, dict):
        return arguments
    if not arguments:
        return {}
    try:
        parsed = json.loads(arguments)
    except TypeError, ValueError:
        parsed = None
    return parsed if isinstance(parsed, dict) else {"raw": str(arguments)}


def _tool_output(output: Any) -> str:
    """Tool output as text: a string, or the text of Hermes's ``input_text`` parts."""
    if isinstance(output, str):
        return output
    if isinstance(output, list):
        return "".join(part.get("text") or "" for part in output if isinstance(part, dict))
    return "" if output is None else json.dumps(output)


def output_text(output: list[Any], *, speak_progress: bool) -> str:
    """Text to speak from a complete Responses ``output`` list."""
    parts: list[str] = []
    for item in output:
        if not isinstance(item, dict) or item.get("type", "message") != "message":
            continue
        text = _message_text(item)
        if item.get("phase") == "commentary":
            if speak_progress and text.strip():
                parts.append(text + _sentence_break(text))
            continue
        parts.append(text)
    return "".join(parts)


class HermesClient:
    """Async client for one Hermes profile's API server."""

    def __init__(self, session: aiohttp.ClientSession, url: str, api_key: str, *, verify_ssl: bool = True) -> None:
        self._session = session
        self.url = normalize_url(url)
        self._api_key = api_key
        self._ssl = verify_ssl

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json, text/event-stream"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    @staticmethod
    async def _raise_for_status(resp: aiohttp.ClientResponse) -> None:
        if resp.status < 400:
            return
        body = (await resp.text())[:200]
        if resp.status in (401, 403):
            raise HermesAuthError(f"Hermes rejected the API key (HTTP {resp.status})")
        if resp.status >= 500:
            raise HermesConnectionError(f"Hermes is unavailable (HTTP {resp.status}): {body}")
        raise HermesResponseError(f"Unexpected answer from Hermes (HTTP {resp.status}): {body}")

    async def async_get_models(self, timeout: float = 10) -> list[str]:
        """Return the model ids served by the profile (``GET /models``)."""
        try:
            async with self._session.get(
                f"{self.url}/models",
                headers=self._headers(),
                ssl=self._ssl,
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as resp:
                await self._raise_for_status(resp)
                try:
                    payload = await resp.json(content_type=None)
                    return [str(model["id"]) for model in payload["data"]]
                except (ValueError, KeyError, TypeError) as err:
                    raise HermesResponseError(f"Unexpected /models payload: {err}") from err
        except TimeoutError as err:
            raise HermesConnectionError("Timed out talking to Hermes") from err
        except aiohttp.ClientError as err:
            raise HermesConnectionError(f"Cannot connect to Hermes: {err}") from err

    async def async_stream_response(
        self,
        *,
        model: str,
        text: str,
        conversation: str,
        instructions: str | None,
        speak_progress: bool = False,
        timeout: float = 120,
    ) -> AsyncIterator[StreamEvent]:
        """Send one user turn (``POST /responses``) and yield the reply as it streams.

        Yields ``TextDelta`` for text to speak and ``ToolCall``/``ToolOutput`` for the tools Hermes runs
        on its side, in stream order.
        """
        body: dict[str, Any] = {
            "model": model,
            "input": text,
            "conversation": conversation,
            "instructions": instructions,
            "stream": True,
            "store": True,
        }
        reader = ResponseStreamReader(speak_progress=speak_progress)
        try:
            async with self._session.post(
                f"{self.url}/responses",
                json=body,
                headers=self._headers(),
                ssl=self._ssl,
                # aiohttp only enforces this while awaiting its own I/O, never across our yields.
                timeout=aiohttp.ClientTimeout(total=timeout, sock_connect=min(timeout, 15)),
            ) as resp:
                await self._raise_for_status(resp)
                if resp.content_type == "application/json":
                    payload = await resp.json()
                    if payload.get("status") in ("failed", "cancelled") or payload.get("error"):
                        raise HermesResponseError(_error_message(payload, "Hermes reported an error"))
                    if reply := output_text(payload.get("output") or [], speak_progress=speak_progress):
                        yield TextDelta(reply)
                    return
                parser = SSEParser()
                async for chunk in resp.content.iter_any():
                    for event, data in parser.feed(chunk):
                        for piece in reader.handle(event, data):
                            yield piece
                    if reader.done:
                        return
        except TimeoutError as err:
            raise HermesConnectionError(f"Timed out waiting for Hermes after {timeout:g}s") from err
        except aiohttp.ClientError as err:
            raise HermesConnectionError(f"Cannot connect to Hermes: {err}") from err
        if not reader.text_emitted:
            raise HermesConnectionError("Hermes closed the stream without an answer")
        _LOGGER.warning("Hermes closed the stream before response.completed; using the partial answer")
