"""Optional shared Valkey cache for reranker index/score results only."""

from __future__ import annotations

import json
from typing import Protocol

from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry

RerankValues = tuple[tuple[int, float], ...]


class RerankCache(Protocol):
    def get(self, key: str) -> RerankValues | None: ...

    def set(self, key: str, values: RerankValues, ttl_seconds: int) -> None: ...


def normalize_valkey_url(url: str) -> str:
    """Translate Aiven Valkey URI schemes to redis-py's compatible schemes."""

    if url.startswith("valkeys://"):
        return "rediss://" + url.removeprefix("valkeys://")
    if url.startswith("valkey://"):
        return "redis://" + url.removeprefix("valkey://")
    return url


class ValkeyRerankCache:
    """Fail-open cache containing no raw queries or source text."""

    def __init__(
        self,
        url: str,
        *,
        key_prefix: str,
        socket_timeout_seconds: float,
        client: Redis | None = None,
    ) -> None:
        self.key_prefix = key_prefix
        self.client = client or Redis.from_url(
            normalize_valkey_url(url),
            decode_responses=True,
            socket_connect_timeout=socket_timeout_seconds,
            socket_timeout=socket_timeout_seconds,
            retry=Retry(NoBackoff(), 0),
            health_check_interval=30,
        )

    def _key(self, key: str) -> str:
        return f"{self.key_prefix}:rerank:{key}"

    def ping(self) -> bool:
        try:
            return bool(self.client.ping())
        except RedisError:
            return False

    def get(self, key: str) -> RerankValues | None:
        try:
            raw = self.client.get(self._key(key))
            if not isinstance(raw, str):
                return None
            decoded = json.loads(raw)
            values = tuple((int(item[0]), float(item[1])) for item in decoded)
            if not values or any(index < 0 for index, _ in values):
                return None
            return values
        except (RedisError, TypeError, ValueError, json.JSONDecodeError):
            return None

    def set(self, key: str, values: RerankValues, ttl_seconds: int) -> None:
        if ttl_seconds < 1:
            return
        try:
            self.client.setex(self._key(key), ttl_seconds, json.dumps(values))
        except RedisError:
            return
