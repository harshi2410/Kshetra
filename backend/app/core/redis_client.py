"""
Optional, lazy-initialized Redis connection/service layer for Kshetra.

Design guarantees:
- No Redis connection is opened at module import time.
- Connection and socket operations use bounded timeouts.
- Missing `redis` package, unset `REDIS_URL`, or unreachable Redis servers are
  handled gracefully without crashing application startup or requests.
- Credentials in `REDIS_URL` are never logged or returned in status payloads.
"""

from __future__ import annotations

import json
import logging
import threading
from typing import Any, Dict, Optional, Tuple

from app.core.config import settings

logger = logging.getLogger(__name__)

try:
    import redis  # type: ignore[import-untyped]
    from redis.exceptions import RedisError  # type: ignore[import-untyped]
    HAS_REDIS_LIB = True
except ImportError:
    redis = None  # type: ignore[assignment]

    class RedisError(Exception):  # type: ignore[no-redef]
        """Fallback exception type when redis package is not installed."""

    HAS_REDIS_LIB = False


class RedisService:
    """Thread-safe, lazy-initialized optional Redis client manager."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._client: Optional[Any] = None
        self._configured_url: Optional[str] = None

    @staticmethod
    def _normalized_url() -> Optional[str]:
        raw = (settings.REDIS_URL or "").strip()
        return raw or None

    def is_configured(self) -> bool:
        return self._normalized_url() is not None

    def _close_locked(self) -> None:
        if self._client is not None:
            try:
                self._client.close()
            except Exception as exc:
                logger.debug("Ignoring error while closing Redis client: %s", type(exc).__name__)
            finally:
                self._client = None
                self._configured_url = None

    def get_client(self) -> Optional[Any]:
        """Return a lazily constructed Redis client, or None if disabled/unavailable."""
        url = self._normalized_url()
        if not url or not HAS_REDIS_LIB:
            with self._lock:
                if self._client is not None:
                    self._close_locked()
            return None

        with self._lock:
            if self._client is not None and self._configured_url == url:
                return self._client

            if self._client is not None:
                self._close_locked()

            try:
                connect_timeout = max(0.2, float(settings.REDIS_CONNECT_TIMEOUT_SECONDS or 2.0))
                socket_timeout = max(0.2, float(settings.REDIS_SOCKET_TIMEOUT_SECONDS or 2.0))
                self._client = redis.Redis.from_url(
                    url,
                    socket_connect_timeout=connect_timeout,
                    socket_timeout=socket_timeout,
                    decode_responses=True,
                    health_check_interval=30,
                )
                self._configured_url = url
                return self._client
            except Exception as exc:
                logger.warning("Failed to initialize Redis client (%s)", type(exc).__name__)
                self._client = None
                self._configured_url = None
                return None

    def ping(self) -> Dict[str, Any]:
        """Check Redis connectivity without raising or exposing credentials."""
        url = self._normalized_url()
        if not url:
            return {
                "configured": False,
                "status": "disabled",
                "available": False,
            }

        if not HAS_REDIS_LIB:
            return {
                "configured": True,
                "status": "unavailable",
                "available": False,
                "detail": "redis client dependency is not installed",
            }

        client = self.get_client()
        if client is None:
            return {
                "configured": True,
                "status": "unavailable",
                "available": False,
                "detail": "invalid or uninitialized Redis configuration",
            }

        try:
            ok = bool(client.ping())
            return {
                "configured": True,
                "status": "ok" if ok else "unavailable",
                "available": ok,
            }
        except (RedisError, OSError, TimeoutError, Exception) as exc:
            logger.warning("Redis ping failed (%s)", type(exc).__name__)
            return {
                "configured": True,
                "status": "unavailable",
                "available": False,
                "detail": type(exc).__name__,
            }

    def get_json(self, key: str) -> Optional[Any]:
        """Fetch and JSON-decode a cached key safely, returning None on miss or failure."""
        client = self.get_client()
        if client is None:
            return None
        try:
            raw = client.get(key)
            if not raw:
                return None
            return json.loads(raw)
        except Exception as exc:
            logger.debug("Redis cache read skipped (%s)", type(exc).__name__)
            return None

    def set_json(self, key: str, value: Any, ttl_seconds: int = 30) -> bool:
        """JSON-encode and store a key with TTL, returning False safely on failure."""
        client = self.get_client()
        if client is None:
            return False
        try:
            payload = json.dumps(value, ensure_ascii=False, default=str)
            client.set(key, payload, ex=max(1, int(ttl_seconds)))
            return True
        except Exception as exc:
            logger.debug("Redis cache write skipped (%s)", type(exc).__name__)
            return False

    def delete_key(self, key: str) -> bool:
        """Delete a single Redis key safely."""
        client = self.get_client()
        if client is None:
            return False
        try:
            client.delete(key)
            return True
        except Exception as exc:
            logger.debug("Redis key delete skipped (%s)", type(exc).__name__)
            return False

    def get_namespace_version(self, namespace: str) -> int:
        """Return the current O(1) invalidation version token for a cache namespace."""
        client = self.get_client()
        if client is None:
            return 1
        try:
            val = client.get(f"kshetra:nsver:{namespace}")
            return int(val) if val is not None else 1
        except Exception:
            return 1

    def bump_namespace_version(self, namespace: str) -> int:
        """Atomically increment a namespace version token to invalidate stale cached entries."""
        client = self.get_client()
        if client is None:
            return 0
        try:
            return int(client.incr(f"kshetra:nsver:{namespace}"))
        except Exception as exc:
            logger.debug("Redis namespace bump skipped (%s)", type(exc).__name__)
            return 0

    def check_rate_limit(
        self,
        bucket: str,
        *,
        max_requests: int = 60,
        window_seconds: int = 60,
    ) -> Tuple[bool, int]:
        """
        Fixed-window Redis rate limiter.
        Returns `(allowed, remaining)`. Fails open when Redis is unconfigured or unavailable.
        """
        client = self.get_client()
        if client is None:
            return True, max_requests
        key = f"kshetra:rl:{bucket}"
        try:
            count = int(client.incr(key))
            if count == 1:
                client.expire(key, max(1, int(window_seconds)))
            remaining = max(0, int(max_requests) - count)
            return count <= int(max_requests), remaining
        except Exception as exc:
            logger.debug("Redis rate limit failed open (%s)", type(exc).__name__)
            return True, max_requests

    def close(self) -> None:
        """Cleanly close the Redis client and release pooled connections."""
        with self._lock:
            self._close_locked()


redis_service = RedisService()


def get_redis_client() -> Optional[Any]:
    return redis_service.get_client()


def ping_redis() -> Dict[str, Any]:
    return redis_service.ping()


def close_redis_client() -> None:
    redis_service.close()
