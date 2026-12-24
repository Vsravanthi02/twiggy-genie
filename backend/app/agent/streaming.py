"""Server-Sent Events plumbing.

Event envelope (JSON in the `data:` line; the SSE `event:` line repeats `type`, `id:` is the per-conversation sequence number):
    {"type": "...", "conversation_id": "...", "turn_id": "t3", "seq": 17, "ts": "2026-...Z", "data": {...}}

A turn runs as its own task and writes events into an `EventSink`; the HTTP response merely reads from it. So a client that disconnects
never aborts a checkout half-way: the turn finishes, its events are kept for replay, and a retry with the same client_message_id
returns them again instead of repeating any action.
"""
import asyncio
import json
from collections.abc import AsyncIterator
from datetime import datetime, timezone

EVENT_TYPES = (
    "conversation_started", "assistant_delta", "tool_started", "tool_completed", "tool_error", "cart_updated", "confirmation_required",
    "high_value_confirmation_required", "order_placed", "approval_invalidated", "constraint_recorded", "usage", "error", "done",
)
KEEPALIVE_SECONDS = 15.0
_END = object()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def format_sse(event: dict) -> str:
    """One SSE frame. JSON never contains a raw newline, so a single `data:` line is always correct."""
    return f"id: {event['seq']}\nevent: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False, default=str, separators=(',', ':'))}\n\n"


class EventSink:
    """Collects a turn's events for the live stream and for replay."""

    def __init__(self, stored: list[dict]):
        self.stored = stored
        self._queue: asyncio.Queue = asyncio.Queue()
        self._closed = False

    def put(self, event: dict) -> None:
        self.stored.append(event)
        if not self._closed:
            self._queue.put_nowait(event)

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._queue.put_nowait(_END)

    async def stream(self) -> AsyncIterator[str]:
        """Yield SSE frames until the turn ends. A keepalive comment keeps proxies from closing an idle connection."""
        while True:
            try:
                item = await asyncio.wait_for(self._queue.get(), timeout=KEEPALIVE_SECONDS)
            except asyncio.TimeoutError:
                yield ": keepalive\n\n"
                continue
            if item is _END:
                return
            yield format_sse(item)


def replay(events: list[dict]) -> AsyncIterator[str]:
    async def gen():
        for event in events:
            yield format_sse(event)

    return gen()


def chunk_text(text: str, size: int = 48) -> list[str]:
    """Split text into small pieces at word boundaries so the client can render it incrementally."""
    pieces, current = [], ""
    for word in text.split(" "):
        candidate = word if not current else current + " " + word
        if len(candidate) > size and current:
            pieces.append(current + " ")
            current = word
        else:
            current = candidate
    if current:
        pieces.append(current)
    return pieces
