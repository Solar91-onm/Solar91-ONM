"""Process-local overload protection. No request body buffering or untrusted IP headers.

Use a shared edge limiter for a multi-instance deployment; this is the last line
of defence protecting each worker and its database pool.
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from math import ceil
from threading import Lock
from time import monotonic

from starlette.responses import JSONResponse

from app.core.observability import request_stats


class TokenBuckets:
    def __init__(self, max_keys: int = 4096, clock=monotonic):
        self.max_keys = max_keys
        self.clock = clock
        self.buckets = OrderedDict()
        self.lock = Lock()

    def take(self, key: str, per_minute: int, burst: int) -> int:
        """Zero = allowed; otherwise Retry-After in seconds."""
        with self.lock:
            now = self.clock()
            tokens, last = self.buckets.pop(key, (float(burst), now))
            tokens = min(burst, tokens + max(0, now - last) * per_minute / 60)
            wait = 0 if tokens >= 1 else max(1, ceil((1 - tokens) * 60 / per_minute))
            self.buckets[key] = (tokens - (not wait), now)
            while len(self.buckets) > self.max_keys:
                self.buckets.popitem(last=False)
            return wait


# The guard the running worker is using. `add_middleware` constructs the instance lazily while
# building the stack, so nothing else holds a reference to it; the authenticated operations
# endpoint needs one to read queue depth. One worker builds one guard.
_current: "TrafficGuard | None" = None


def current_guard() -> "TrafficGuard | None":
    return _current


class TrafficGuard:
    def __init__(self, app, *, max_active: int = 20, ip_per_minute: int = 600,
                 ip_burst: int = 100, global_per_minute: int = 1800, global_burst: int = 150,
                 max_queue: int = 0, queue_seconds: float = 0.0):
        self.app = app
        self.max_active = max_active
        self.ip_per_minute = ip_per_minute
        self.ip_burst = ip_burst
        self.global_per_minute = global_per_minute
        self.global_burst = global_burst
        self.by_ip = TokenBuckets()
        self.total = TokenBuckets(max_keys=1)
        self.active = 0
        self.active_reads = 0
        self.read_limit = max(1, max_active - max(1, max_active // 5))
        # Requests waiting for a slot, oldest first. Reads and writes queue separately so a burst of
        # page loads cannot hold up a save. max_queue bounds each line; 0 rejects as soon as it is full.
        self.max_queue = max_queue
        self.queue_seconds = queue_seconds
        self.waiting_reads: deque[asyncio.Future] = deque()
        self.waiting_writes: deque[asyncio.Future] = deque()
        global _current
        _current = self

    def _has_room(self, read: bool) -> bool:
        return self.active < self.max_active and not (read and self.active_reads >= self.read_limit)

    def _take(self, read: bool) -> None:
        self.active += 1
        if read:
            self.active_reads += 1

    def _release(self, read: bool) -> None:
        self.active -= 1
        if read:
            self.active_reads -= 1
        # Hand free slots straight to whoever is waiting, writes first. The slot is taken here, on
        # their behalf, so a request arriving in between cannot jump the line.
        for waiting, is_read in ((self.waiting_writes, False), (self.waiting_reads, True)):
            while waiting and self._has_room(is_read):
                self._take(is_read)
                waiting.popleft().set_result(None)

    async def _admit(self, read: bool) -> bool:
        """Take a slot, waiting up to queue_seconds for one. False = still full: reject.

        No await between the check and the take: there is one event loop per worker.
        """
        waiting = self.waiting_reads if read else self.waiting_writes
        if not waiting and self._has_room(read):
            self._take(read)
            return True
        if len(waiting) >= self.max_queue or self.queue_seconds <= 0:
            return False
        turn = asyncio.get_running_loop().create_future()
        waiting.append(turn)
        try:
            await asyncio.wait({turn}, timeout=self.queue_seconds)
        except asyncio.CancelledError:
            if turn.done():
                self._release(read)  # the slot arrived as this request went away: pass it on
            else:
                waiting.remove(turn)
            raise
        if turn.done():
            return True
        waiting.remove(turn)
        return False

    def snapshot(self) -> dict:
        """What this worker is doing right now. Counters only: no paths, users or plants."""
        return {
            'active': self.active,
            'active_reads': self.active_reads,
            'max_active': self.max_active,
            'read_limit': self.read_limit,
            'queued_reads': len(self.waiting_reads),
            'queued_writes': len(self.waiting_writes),
            'max_queue': self.max_queue,
            'queue_seconds': self.queue_seconds,
        }

    async def __call__(self, scope, receive, send):
        if (scope['type'] != 'http' or not scope.get('path', '').startswith('/api/')
                or scope.get('method') == 'OPTIONS'):
            return await self.app(scope, receive, send)
        # ASGI client address only; configure trusted proxy handling in Uvicorn at the edge.
        peer = (scope.get('client') or ('unknown', 0))[0]
        wait = self.by_ip.take(peer, self.ip_per_minute, self.ip_burst)
        if not wait:
            wait = self.total.take('all', self.global_per_minute, self.global_burst)
        if wait:
            response = JSONResponse({'detail': 'Too many requests. Please try again shortly.'},
                                    status_code=429, headers={'Retry-After': str(wait), 'Cache-Control': 'no-store'})
            return await response(scope, receive, send)
        # Do not cancel an in-progress write to make room for another request.
        read = scope.get('method') in {'GET', 'HEAD'}
        admit_started = monotonic()
        admitted = await self._admit(read)
        # Time spent queued is reported separately from time spent working: a slow request that
        # waited 4 s for a slot and then took 200 ms is a capacity problem, not a slow query, and
        # the two used to be indistinguishable in the log line.
        waited_ms = (monotonic() - admit_started) * 1000.0
        if waited_ms >= 1.0:
            stats = request_stats()
            if stats is not None:
                stats['queue_wait_ms'] = stats.get('queue_wait_ms', 0.0) + waited_ms
        if not admitted:
            response = JSONResponse({'detail': 'The server is busy. Please try again shortly.'},
                                    status_code=503, headers={'Retry-After': '3', 'Cache-Control': 'no-store', 'X-Solar91-Overload': '1'})
            return await response(scope, receive, send)
        try:
            await self.app(scope, receive, send)
        finally:
            self._release(read)
