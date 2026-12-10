"""Event bus: every real backend event is persisted to ActivityLog and fanned out
to WebSocket subscribers. The dashboard never fabricates messages; it only renders
what is published here.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.database.database import session_scope
from app.database.repositories import ActivityRepository

logger = logging.getLogger(__name__)

GLOBAL_CHANNEL = "*"


@dataclass
class Event:
    event_type: str
    message: str
    project_id: str | None = None
    agent_id: str | None = None
    level: str = "info"
    data: dict[str, Any] = field(default_factory=dict)
    id: int | None = None
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> dict:
        return asdict(self)


class EventManager:
    def __init__(self, queue_size: int = 500):
        self._subscribers: dict[str, set[asyncio.Queue]] = {}
        self._queue_size = queue_size

    def subscribe(self, channel: str = GLOBAL_CHANNEL) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=self._queue_size)
        self._subscribers.setdefault(channel, set()).add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue, channel: str = GLOBAL_CHANNEL) -> None:
        self._subscribers.get(channel, set()).discard(q)

    def subscriber_count(self) -> int:
        return sum(len(s) for s in self._subscribers.values())

    async def publish(self, event: Event, *, persist: bool = True) -> Event:
        if persist:
            try:
                with session_scope() as db:
                    row = ActivityRepository(db).add(
                        project_id=event.project_id, agent_id=event.agent_id, event_type=event.event_type,
                        level=event.level, message=event.message, data=event.data or None,
                    )
                    event.id = row.id
                    event.created_at = row.created_at.isoformat()
            except Exception:  # never let logging failure break the workflow
                logger.exception("Failed to persist event %s", event.event_type)

        channels = [GLOBAL_CHANNEL] + ([event.project_id] if event.project_id else [])
        payload = event.to_dict()
        for ch in channels:
            for q in list(self._subscribers.get(ch, ())):
                if q.full():  # slow consumer: drop oldest rather than block producers
                    try:
                        q.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                q.put_nowait(payload)
        return event

    async def emit(self, event_type: str, message: str, **kwargs) -> Event:
        return await self.publish(Event(event_type=event_type, message=message, **kwargs))


event_manager = EventManager()
