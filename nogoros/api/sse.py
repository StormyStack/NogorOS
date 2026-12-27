from __future__ import annotations

import asyncio
import json
from typing import AsyncGenerator, Callable, Optional, Set

from nogoros.config import settings


class SseHub:
    """Manages connected browser SSE streams with 20s heartbeat for Azure 230s LB idle timeout."""

    def __init__(self) -> None:
        self._queues: Set[asyncio.Queue] = set()
        self._on_count_change: Optional[Callable[[int], None]] = None

    def set_count_listener(self, cb: Callable[[int], None]) -> None:
        self._on_count_change = cb

    @property
    def client_count(self) -> int:
        return len(self._queues)

    def broadcast(self, event: str, payload: dict) -> None:
        frame = f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
        stale = []
        for q in list(self._queues):
            try:
                q.put_nowait(frame)
            except asyncio.QueueFull:
                stale.append(q)
        for q in stale:
            self._queues.discard(q)

    async def subscribe(self) -> AsyncGenerator[str, None]:
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=250)
        self._queues.add(q)
        if self._on_count_change:
            self._on_count_change(len(self._queues))

        try:
            yield f"event: connected\ndata: {json.dumps({'clients': len(self._queues)})}\n\n"
            while True:
                try:
                    frame = await asyncio.wait_for(
                        q.get(), timeout=float(settings.sse_heartbeat_sec)
                    )
                    yield frame
                except asyncio.TimeoutError:
                    # 20s keep-alive comment prevents Azure Load Balancer 230s TCP idle reset
                    yield ": keepalive\n\n"
        finally:
            self._queues.discard(q)
            if self._on_count_change:
                self._on_count_change(len(self._queues))


sse_hub = SseHub()
