from __future__ import annotations

import asyncio
from typing import Any, Callable, Coroutine, Optional


class PreGenQueue:
    """
    1-Turn Asynchronous Lookahead Buffer.
    Pre-generates Turn T+1 in the background while Turn T is displayed, masking
    multi-provider failovers and network latency so conversation flow has 0ms stutter.
    """

    def __init__(
        self, producer: Callable[[], Coroutine[Any, Any, Optional[dict]]]
    ) -> None:
        self._producer = producer
        self._ready_turn: Optional[dict] = None
        self._inflight_task: Optional[asyncio.Task] = None
        self._lock = asyncio.Lock()

    def warm_next(self) -> None:
        if self._ready_turn is None and (
            self._inflight_task is None or self._inflight_task.done()
        ):
            self._inflight_task = asyncio.create_task(self._fill())

    async def _fill(self) -> None:
        try:
            item = await self._producer()
            if item is not None:
                self._ready_turn = item
        except Exception as exc:
            print(f"[PreGenQueue Warning] Background lookahead failed: {exc}")

    async def pop_or_generate(self) -> Optional[dict]:
        async with self._lock:
            if self._ready_turn is not None:
                item = self._ready_turn
                self._ready_turn = None
                return item

            if self._inflight_task is not None and not self._inflight_task.done():
                try:
                    await self._inflight_task
                except Exception:
                    pass
                if self._ready_turn is not None:
                    item = self._ready_turn
                    self._ready_turn = None
                    return item

            return await self._producer()

    def invalidate(self) -> None:
        self._ready_turn = None
        if self._inflight_task and not self._inflight_task.done():
            self._inflight_task.cancel()
        self._inflight_task = None
