"""
SOUL GATE — STATE STORE

Where the engines keep per-agent state.

- MemoryStore: a plain dict. Default. State lives as long as the process.
- RedisStore:  shared and persistent. Used when SOUL_GATE_REDIS_URL is set,
               so several API workers (or restarts) see the same agents.

Both behave like a dict keyed by agent_id. Values are the engines' own
dataclasses; RedisStore turns them into JSON and back with a codec.
"""

import json
import os
from collections import deque
from collections.abc import MutableMapping
from contextlib import contextmanager
from dataclasses import asdict


KEY_PREFIX = "soulgate"


# ─────────────────────────────────────────
# CODECS: dataclass <-> JSON-safe dict
# ─────────────────────────────────────────

class Codec:
    """Turns one engine's value type into JSON and back."""

    def dump(self, value) -> dict:
        return asdict(value)

    def load(self, data: dict):
        raise NotImplementedError


class BehavioralRecordCodec(Codec):
    def dump(self, record) -> dict:
        data = asdict(record)
        data["interactions"] = [asdict(s) for s in record.interactions]
        return data

    def load(self, data: dict):
        from probation.behavioral_engine import BehavioralRecord, InteractionSample
        maxlen = 100
        samples = deque((InteractionSample(**s) for s in data.pop("interactions", [])), maxlen=maxlen)
        return BehavioralRecord(interactions=samples, **data)


class SoulScoreCodec(Codec):
    def dump(self, score) -> dict:
        data = asdict(score)
        data["tier"] = score.tier.name
        return data

    def load(self, data: dict):
        from scoring.soul_score import SoulScore, AccessTier
        data["tier"] = AccessTier[data["tier"]]
        return SoulScore(**data)


class CoherenceResultCodec(Codec):
    def load(self, data: dict):
        from voight_kampff.coherence_checker import CoherenceResult
        return CoherenceResult(**data)


# ─────────────────────────────────────────
# STORES
# ─────────────────────────────────────────

class MemoryStore(dict):
    """In-process dict. Lost on restart; not shared between workers."""

    backend = "memory"

    @contextmanager
    def lock(self, agent_id: str):
        yield


class RedisStore(MutableMapping):
    """
    Dict-like view of one Redis hash: {prefix}:{namespace} -> agent_id -> JSON.
    Reads always come from Redis, so every worker sees the latest state.
    """

    backend = "redis"

    def __init__(self, client, namespace: str, codec: Codec):
        self.client = client
        self.key = f"{KEY_PREFIX}:{namespace}"
        self.codec = codec

    def __getitem__(self, agent_id):
        raw = self.client.hget(self.key, agent_id)
        if raw is None:
            raise KeyError(agent_id)
        return self.codec.load(json.loads(raw))

    def __setitem__(self, agent_id, value):
        self.client.hset(self.key, agent_id, json.dumps(self.codec.dump(value)))

    def __delitem__(self, agent_id):
        if not self.client.hdel(self.key, agent_id):
            raise KeyError(agent_id)

    def __contains__(self, agent_id):
        return bool(self.client.hexists(self.key, agent_id))

    def __iter__(self):
        for k in self.client.hkeys(self.key):
            yield k.decode() if isinstance(k, bytes) else k

    def __len__(self):
        return self.client.hlen(self.key)

    @contextmanager
    def lock(self, agent_id: str, timeout: int = 10):
        """
        One request per agent at a time, across all workers, so two
        concurrent interactions can't overwrite each other's update.
        """
        with self.client.lock(f"{KEY_PREFIX}:lock:{agent_id}", timeout=timeout, blocking_timeout=timeout):
            yield


# ─────────────────────────────────────────
# FACTORY
# ─────────────────────────────────────────

CODECS = {
    "probation": BehavioralRecordCodec(),
    "scores": SoulScoreCodec(),
    "coherence": CoherenceResultCodec(),
}

_client = None


def redis_client():
    """The shared Redis client, or None when SOUL_GATE_REDIS_URL is not set."""
    global _client
    url = os.environ.get("SOUL_GATE_REDIS_URL", "").strip()
    if not url:
        return None
    if _client is None:
        import redis
        _client = redis.Redis.from_url(url)
        _client.ping()  # fail at startup, not on the first request
    return _client


def make_store(namespace: str):
    """A store for one engine: Redis when configured, else memory."""
    client = redis_client()
    if client is None:
        return MemoryStore()
    return RedisStore(client, namespace, CODECS[namespace])
