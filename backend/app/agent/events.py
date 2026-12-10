"""The session event log: everything the UI shows is an event row, replayable by id.

Streamed text (model deltas, command output) is coalesced into chunks so a long answer
is a few dozen rows, not thousands. Every other event flushes pending chunks first, so
order is preserved.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from sqlalchemy import select

from app.db.models import AgentEvent
from app.db.session import session_scope

DELTA_TYPES = {"assistant.delta", "reasoning.delta", "tool.output"}
FLUSH_CHARS = 600
FLUSH_SECONDS = 0.25
MAX_EVENT_TEXT = 20_000


def append_event(session_id: str, type_: str, data: dict[str, Any]) -> int:
    with session_scope() as db:
        event = AgentEvent(session_id=session_id, type=type_, data=data)
        db.add(event)
        db.flush()
        return event.id


def events_after(session_id: str, after: int, limit: int = 500) -> list[AgentEvent]:
    with session_scope() as db:
        rows = db.scalars(
            select(AgentEvent)
            .where(AgentEvent.session_id == session_id, AgentEvent.id > after)
            .order_by(AgentEvent.id)
            .limit(limit)
        ).all()
        db.expunge_all()
        return list(rows)


def last_event_id(session_id: str) -> int:
    with session_scope() as db:
        value = db.scalar(
            select(AgentEvent.id).where(AgentEvent.session_id == session_id).order_by(AgentEvent.id.desc()).limit(1)
        )
        return int(value or 0)


class EventSink:
    def __init__(self, session_id: str):
        self.session_id = session_id
        self._pending: dict[tuple[str, str], list[str]] = {}
        self._pending_size = 0
        self._last_flush = time.monotonic()
        self._lock = asyncio.Lock()

    async def emit(self, type_: str, data: dict[str, Any] | None = None) -> int:
        data = data or {}
        if type_ in DELTA_TYPES:
            key = (type_, str(data.get("callId") or ""))
            self._pending.setdefault(key, []).append(str(data.get("text") or ""))
            self._pending_size += len(str(data.get("text") or ""))
            if self._pending_size >= FLUSH_CHARS or time.monotonic() - self._last_flush >= FLUSH_SECONDS:
                await self.flush()
            return 0
        await self.flush()
        return await asyncio.to_thread(append_event, self.session_id, type_, data)

    async def flush(self) -> None:
        async with self._lock:
            if not self._pending:
                return
            pending, self._pending, self._pending_size = self._pending, {}, 0
            self._last_flush = time.monotonic()
            for (type_, call_id), chunks in pending.items():
                text = "".join(chunks)
                for start in range(0, len(text), MAX_EVENT_TEXT):
                    data: dict[str, Any] = {"text": text[start : start + MAX_EVENT_TEXT]}
                    if call_id:
                        data["callId"] = call_id
                    await asyncio.to_thread(append_event, self.session_id, type_, data)
