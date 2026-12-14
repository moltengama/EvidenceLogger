"""Bus de eventos en memoria para SSE (publicable desde cualquier hilo)."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from typing import Any


class EventBus:
    def __init__(self, queue_size: int = 1000):
        self._subs: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = set()
        self._lock = threading.Lock()
        self._queue_size = queue_size
        self._next_id = 0

    def subscribe(self) -> asyncio.Queue:
        loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue(self._queue_size)
        with self._lock:
            self._subs.add((loop, q))
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        with self._lock:
            self._subs = {s for s in self._subs if s[1] is not q}

    @property
    def subscribers(self) -> int:
        with self._lock:
            return len(self._subs)

    def publish(self, event: str, data: Any) -> None:
        with self._lock:
            self._next_id += 1
            item = {"id": self._next_id, "event": event, "data": data, "ts": time.time()}
            subs = list(self._subs)
        for loop, q in subs:
            try:
                loop.call_soon_threadsafe(_put, q, item)
            except RuntimeError:  # loop cerrado
                self.unsubscribe(q)


def _put(q: asyncio.Queue, item: dict) -> None:
    try:
        q.put_nowait(item)
    except asyncio.QueueFull:  # cliente lento: se descarta el evento
        pass


def format_sse(item: dict) -> str:
    data = json.dumps(item["data"], ensure_ascii=False, default=str)
    return f"id: {item['id']}\nevent: {item['event']}\ndata: {data}\n\n"
