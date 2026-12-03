"""In-process shared road cache with single-flight refresh and bounded retries."""
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from threading import Lock
import time

class Unavailable(Exception):
    pass

@dataclass
class Snapshot:
    items: list
    collected: datetime
    expires: datetime

class RoadCache:
    def __init__(self, fetch, ttl=300, retry=60, clock=time.monotonic,
                 wall=lambda: datetime.now(timezone.utc)):
        self.fetch = fetch
        self.ttl = ttl
        self.retry = retry
        self.clock = clock
        self.wall = wall
        self.guard = Lock()
        self.upstream = Lock()
        self.entries = {}
        self.locks = {}
        self.retry_after = {}
        self.global_retry = 0.0

    def get(self, key):
        with self.guard:
            lock = self.locks.setdefault(key, Lock())
        with lock:
            current = self.clock()
            entry = self.entries.get(key)
            if entry and current < entry[0]:
                return entry[1]
            if current < self.retry_after.get(key, 0):
                raise Unavailable('Road refresh cooling down')
            # Serialise upstream refreshes across different motorways too.
            # Refuse work rather than creating an unbounded pending queue.
            if not self.upstream.acquire(blocking=False):
                raise Unavailable('Another road is refreshing; retry shortly')
            try:
                if self.clock() < self.global_retry:
                    raise Unavailable('Provider cooling down')
                now = self.wall()
                try:
                    items = self.fetch(key, now)
                except Exception as exc:
                    self.retry_after[key] = self.clock() + self.retry
                    self.global_retry = self.clock() + self.retry
                    raise Unavailable('Provider unavailable') from exc
                snap = Snapshot(items, now, now + timedelta(seconds=self.ttl))
                self.entries[key] = (current + self.ttl, snap)
                return snap
            finally:
                self.upstream.release()
