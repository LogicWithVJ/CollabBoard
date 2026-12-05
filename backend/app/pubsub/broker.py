"""Redis Pub/Sub and in-memory Pub/Sub brokers for horizontal scaling."""

from __future__ import annotations

import asyncio
import logging
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable

import redis.asyncio as aioredis

from app.config import Settings
from app.models import PubSubEnvelope

logger = logging.getLogger(__name__)

MessageHandler = Callable[[PubSubEnvelope], Awaitable[None]]

CHANNEL_PREFIX = "collabboard:room:"
SNAPSHOT_PREFIX = "collabboard:snapshot:"


class PubSubBroker(ABC):
    """Abstract Pub/Sub and optional snapshot persistence layer."""

    backend_name: str = "base"

    @abstractmethod
    async def start(self, handler: MessageHandler) -> None:
        """Start listening for incoming envelopes."""

    @abstractmethod
    async def stop(self) -> None:
        """Gracefully close subscriptions and connections."""

    @abstractmethod
    async def publish(self, envelope: PubSubEnvelope) -> None:
        """Publish an envelope to the room's channel."""

    @abstractmethod
    async def save_snapshot(self, room_id: str, snapshot_json: str) -> None:
        """Persist the latest room snapshot."""

    @abstractmethod
    async def load_snapshot(self, room_id: str) -> str | None:
        """Load a previously persisted room snapshot if available."""


class MemoryBus:
    """Shared in-process Pub/Sub bus useful for single-node dev and multi-instance tests."""

    def __init__(self) -> None:
        self._subscribers: set[Callable[[PubSubEnvelope], Awaitable[None]]] = set()
        self._snapshots: dict[str, str] = {}

    def subscribe(self, handler: MessageHandler) -> None:
        self._subscribers.add(handler)

    def unsubscribe(self, handler: MessageHandler) -> None:
        self._subscribers.discard(handler)

    async def publish(self, envelope: PubSubEnvelope) -> None:
        for sub in list(self._subscribers):
            await sub(envelope)

    def save_snapshot(self, room_id: str, snapshot_json: str) -> None:
        self._snapshots[room_id] = snapshot_json

    def load_snapshot(self, room_id: str) -> str | None:
        return self._snapshots.get(room_id)


class InMemoryPubSubBroker(PubSubBroker):
    """In-memory Pub/Sub broker backed by ``MemoryBus``."""

    backend_name = "memory"

    def __init__(self, bus: MemoryBus | None = None) -> None:
        self._bus = bus or MemoryBus()
        self._handler: MessageHandler | None = None

    async def start(self, handler: MessageHandler) -> None:
        self._handler = handler
        self._bus.subscribe(handler)

    async def stop(self) -> None:
        if self._handler is not None:
            self._bus.unsubscribe(self._handler)
            self._handler = None

    async def publish(self, envelope: PubSubEnvelope) -> None:
        await self._bus.publish(envelope)

    async def save_snapshot(self, room_id: str, snapshot_json: str) -> None:
        self._bus.save_snapshot(room_id, snapshot_json)

    async def load_snapshot(self, room_id: str) -> str | None:
        return self._bus.load_snapshot(room_id)


class RedisPubSubBroker(PubSubBroker):
    """Production Redis Pub/Sub broker using ``redis.asyncio``."""

    backend_name = "redis"

    def __init__(self, redis_url: str, snapshot_ttl_seconds: int = 86400) -> None:
        self._redis_url = redis_url
        self._snapshot_ttl = snapshot_ttl_seconds
        self._client: aioredis.Redis | None = None
        self._pubsub: aioredis.client.PubSub | None = None
        self._listen_task: asyncio.Task[None] | None = None
        self._handler: MessageHandler | None = None
        self._stopping = False

    async def connect_and_ping(self) -> None:
        self._client = aioredis.from_url(self._redis_url, decode_responses=True)
        await self._client.ping()

    async def start(self, handler: MessageHandler) -> None:
        self._handler = handler
        self._stopping = False
        if self._client is None:
            await self.connect_and_ping()
        assert self._client is not None
        self._pubsub = self._client.pubsub(ignore_subscribe_messages=True)
        await self._pubsub.psubscribe(f"{CHANNEL_PREFIX}*")
        self._listen_task = asyncio.create_task(self._listen_loop(), name="redis-pubsub-listener")

    async def _listen_loop(self) -> None:
        assert self._pubsub is not None
        while not self._stopping:
            try:
                async for message in self._pubsub.listen():
                    if self._stopping:
                        break
                    if message.get("type") not in ("pmessage", "message"):
                        continue
                    raw_data = message.get("data")
                    if not isinstance(raw_data, str):
                        continue
                    try:
                        envelope = PubSubEnvelope.model_validate_json(raw_data)
                        if self._handler is not None:
                            await self._handler(envelope)
                    except Exception:
                        logger.exception("Failed to process Redis Pub/Sub message")
            except asyncio.CancelledError:
                break
            except Exception:
                if self._stopping:
                    break
                logger.exception("Redis Pub/Sub listener error; retrying in 1s")
                await asyncio.sleep(1.0)

    async def stop(self) -> None:
        self._stopping = True
        if self._listen_task is not None:
            self._listen_task.cancel()
            try:
                await self._listen_task
            except asyncio.CancelledError:
                pass
            self._listen_task = None
        if self._pubsub is not None:
            try:
                await self._pubsub.punsubscribe(f"{CHANNEL_PREFIX}*")
                await self._pubsub.aclose()
            except Exception:
                pass
            self._pubsub = None
        if self._client is not None:
            try:
                await self._client.aclose()
            except Exception:
                pass
            self._client = None

    async def publish(self, envelope: PubSubEnvelope) -> None:
        if self._client is None:
            return
        channel = f"{CHANNEL_PREFIX}{envelope.room_id}"
        await self._client.publish(channel, envelope.model_dump_json())

    async def save_snapshot(self, room_id: str, snapshot_json: str) -> None:
        if self._client is None:
            return
        key = f"{SNAPSHOT_PREFIX}{room_id}"
        await self._client.setex(key, self._snapshot_ttl, snapshot_json)

    async def load_snapshot(self, room_id: str) -> str | None:
        if self._client is None:
            return None
        return await self._client.get(f"{SNAPSHOT_PREFIX}{room_id}")


async def create_broker(settings: Settings) -> PubSubBroker:
    """Create and verify the configured Pub/Sub broker."""
    if settings.pubsub_mode == "memory":
        logger.info("Using InMemoryPubSubBroker (COLLABBOARD_PUBSUB_MODE=memory)")
        return InMemoryPubSubBroker()

    redis_broker = RedisPubSubBroker(
        redis_url=settings.redis_url,
        snapshot_ttl_seconds=settings.snapshot_ttl_seconds,
    )
    try:
        await redis_broker.connect_and_ping()
        logger.info("Connected to Redis Pub/Sub at %s", settings.redis_url)
        return redis_broker
    except Exception as exc:
        await redis_broker.stop()
        if settings.pubsub_mode == "redis":
            raise RuntimeError(
                f"Failed to connect to Redis at {settings.redis_url}: {exc}"
            ) from exc
        logger.warning(
            "Redis unavailable at %s (%s); falling back to InMemoryPubSubBroker",
            settings.redis_url,
            exc,
        )
        return InMemoryPubSubBroker()
