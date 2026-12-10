"""WebSocket endpoint streaming real events from the EventManager.

/ws            -> all events
/ws/{project}  -> events for one project
"""
from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.orchestration.event_manager import GLOBAL_CHANNEL, event_manager

logger = logging.getLogger(__name__)
router = APIRouter()

HEARTBEAT_SECONDS = 25


async def _stream(ws: WebSocket, channel: str) -> None:
    await ws.accept()
    queue = event_manager.subscribe(channel)
    try:
        await ws.send_json({"event_type": "ws.connected", "message": "Live connection established",
                            "data": {"channel": channel}})

        async def pump():
            while True:
                try:
                    payload = await asyncio.wait_for(queue.get(), timeout=HEARTBEAT_SECONDS)
                except asyncio.TimeoutError:
                    payload = {"event_type": "ws.heartbeat"}
                await ws.send_json(payload)

        async def drain_client():
            while True:  # we ignore client messages but must read to detect disconnects
                await ws.receive_text()

        done, pending = await asyncio.wait(
            {asyncio.create_task(pump()), asyncio.create_task(drain_client())},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for t in pending:
            t.cancel()
        for t in done:
            exc = t.exception()
            if exc and not isinstance(exc, WebSocketDisconnect):
                logger.debug("WebSocket closed: %r", exc)
    except WebSocketDisconnect:
        pass
    finally:
        event_manager.unsubscribe(queue, channel)


@router.websocket("/ws")
async def ws_all(ws: WebSocket):
    await _stream(ws, GLOBAL_CHANNEL)


@router.websocket("/ws/{project_id}")
async def ws_project(ws: WebSocket, project_id: str):
    await _stream(ws, project_id)
