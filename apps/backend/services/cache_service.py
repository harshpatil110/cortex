import logging
import threading
import time
from typing import Any, Optional

logger = logging.getLogger(__name__)


class CacheService:
    """
    Minimal in-process TTL cache.

    Replaces the Redis-backed cache. Single-user local prototype means a single
    process, so an in-memory store is sufficient. The public API (get/set/delete)
    is unchanged so callers keep working.
    """

    def __init__(self, max_entries: int = 1024):
        self._store: dict[str, tuple[float, Any]] = {}
        self._max_entries = max(1, max_entries)
        self._lock = threading.Lock()

    async def get(self, key: str) -> Optional[Any]:
        with self._lock:
            item = self._store.get(key)
            if item is None:
                return None
            expires_at, value = item
            if time.monotonic() >= expires_at:
                self._store.pop(key, None)
                return None
            return value

    async def set(self, key: str, value: Any, ttl: int = 300):
        with self._lock:
            now = time.monotonic()
            for expired in [
                k for k, (expiry, _) in self._store.items() if expiry <= now
            ]:
                self._store.pop(expired, None)
            self._store.pop(key, None)
            if len(self._store) >= self._max_entries:
                self._store.pop(next(iter(self._store)))
            self._store[key] = (now + ttl, value)

    async def delete(self, key: str):
        with self._lock:
            self._store.pop(key, None)

    async def invalidate_memories(self, user_id: str):
        prefix = f"memories:{user_id}:"
        with self._lock:
            for key in [k for k in self._store if k.startswith(prefix)]:
                self._store.pop(key, None)

    async def invalidate_search(self, user_id: str):
        prefix = f"search:{user_id}:"
        with self._lock:
            for key in [k for k in self._store if k.startswith(prefix)]:
                self._store.pop(key, None)


cache_service = CacheService()
