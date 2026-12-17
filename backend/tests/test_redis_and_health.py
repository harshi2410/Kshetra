"""
Tests for optional Redis client service layer, health reporting, DB URL config,
and OCR capability detection without requiring a live Redis server.
"""

from __future__ import annotations

import importlib
import sys
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from app.core import redis_client
from app.core.config import Settings, settings
from app.engine.land_plan_intel import detect_ocr_capabilities
from app.main import app


def test_redis_module_does_not_connect_on_import(monkeypatch):
    monkeypatch.setattr(settings, "REDIS_URL", "redis://127.0.0.1:6399/0")
    fresh_service = redis_client.RedisService()
    assert fresh_service._client is None


def test_health_reports_redis_disabled_when_unconfigured(monkeypatch):
    monkeypatch.setattr(settings, "REDIS_URL", None)
    redis_client.close_redis_client()

    with TestClient(app) as client:
        resp = client.get("/health")

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "online"
    assert body["database"] == "ok"
    assert body["redis"] == {
        "configured": False,
        "status": "disabled",
        "available": False,
    }


def test_health_stays_online_when_optional_redis_is_unreachable(monkeypatch):
    monkeypatch.setattr(settings, "REDIS_URL", "redis://secretuser:secretpass@127.0.0.1:6399/0")
    monkeypatch.setattr(settings, "REDIS_CONNECT_TIMEOUT_SECONDS", 0.25)
    monkeypatch.setattr(settings, "REDIS_SOCKET_TIMEOUT_SECONDS", 0.25)
    redis_client.close_redis_client()

    with TestClient(app) as client:
        resp = client.get("/health")

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "online"
    assert body["redis"]["configured"] is True
    assert body["redis"]["status"] == "unavailable"
    assert body["redis"]["available"] is False
    # Never expose Redis credentials in health output
    assert "secretpass" not in str(body)
    assert "secretuser" not in str(body)
    redis_client.close_redis_client()


def test_redis_ping_ok_and_clean_shutdown(monkeypatch):
    fake_client = MagicMock()
    fake_client.ping.return_value = True

    fake_redis_mod = MagicMock()
    fake_redis_mod.Redis.from_url.return_value = fake_client

    monkeypatch.setattr(redis_client, "HAS_REDIS_LIB", True)
    monkeypatch.setattr(redis_client, "redis", fake_redis_mod)
    monkeypatch.setattr(settings, "REDIS_URL", "redis://redis:6379/0")
    redis_client.close_redis_client()

    with TestClient(app) as client:
        resp = client.get("/health")

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "online"
    assert body["redis"] == {
        "configured": True,
        "status": "ok",
        "available": True,
    }
    fake_client.ping.assert_called_once()
    fake_client.close.assert_called_once()


def test_database_url_construction_for_docker_postgres():
    docker_settings = Settings(
        _env_file=None,
        DATABASE_URL=None,
        POSTGRES_SERVER="postgres",
        POSTGRES_PORT=5432,
        POSTGRES_USER="kshetra",
        POSTGRES_PASSWORD="dev_password",
        POSTGRES_DB="kshetra_dev",
    )
    assert (
        docker_settings.get_database_url()
        == "postgresql://kshetra:dev_password@postgres:5432/kshetra_dev"
    )


def test_ocr_capability_detection_returns_expected_shape():
    caps = detect_ocr_capabilities()
    assert isinstance(caps, dict)
    assert "tesseractAvailable" in caps
    assert "tesseractBinaryFound" in caps
    assert "anyOcrAvailable" in caps
    assert isinstance(caps["supportedLanguages"], list)


def test_redis_cache_invalidation_and_rate_limit_graceful_fallback(monkeypatch):
    # Fake in-memory Redis dict to verify cache hit, O(1) namespace invalidation, and rate limit
    kv = {}

    class FakeRedis:
        def get(self, k):
            return kv.get(k)

        def set(self, k, v, ex=None):
            kv[k] = v
            return True

        def delete(self, k):
            kv.pop(k, None)
            return 1

        def incr(self, k):
            kv[k] = str(int(kv.get(k, 0)) + 1)
            return int(kv[k])

        def expire(self, k, s):
            return True

        def ping(self):
            return True

        def close(self):
            pass

    fake = FakeRedis()
    monkeypatch.setattr(redis_client.redis_service, "get_client", lambda: fake)

    assert redis_client.redis_service.set_json("kshetra:test:item", {"ok": True}, ttl_seconds=30) is True
    assert redis_client.redis_service.get_json("kshetra:test:item") == {"ok": True}

    v1 = redis_client.redis_service.get_namespace_version("projects:abc")
    v2 = redis_client.redis_service.bump_namespace_version("projects:abc")
    assert v2 > v1 or v2 == 1

    ok1, rem1 = redis_client.redis_service.check_rate_limit("user1", max_requests=2, window_seconds=60)
    ok2, rem2 = redis_client.redis_service.check_rate_limit("user1", max_requests=2, window_seconds=60)
    ok3, rem3 = redis_client.redis_service.check_rate_limit("user1", max_requests=2, window_seconds=60)
    assert (ok1, rem1) == (True, 1)
    assert (ok2, rem2) == (True, 0)
    assert (ok3, rem3) == (False, 0)

    # When Redis is unavailable, rate limiter fails open without crashing
    monkeypatch.setattr(redis_client.redis_service, "get_client", lambda: None)
    assert redis_client.redis_service.check_rate_limit("user1", max_requests=2, window_seconds=60) == (True, 2)
    assert redis_client.redis_service.get_json("kshetra:test:item") is None


def test_conversation_store_redis_write_through_and_hydration(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage
    from app.agent.memory import InMemoryConversationStore

    kv = {}

    class FakeRedis:
        def get(self, k):
            return kv.get(k)

        def set(self, k, v, ex=None):
            kv[k] = v
            return True

        def delete(self, k):
            kv.pop(k, None)
            return 1

    fake = FakeRedis()
    monkeypatch.setattr(redis_client.redis_service, "get_client", lambda: fake)

    store1 = InMemoryConversationStore(persist_to_redis=True)
    store1.append_turn(
        "user-a",
        "conv-1",
        HumanMessage(content="List my projects"),
        AIMessage(content="Found 1 project."),
        context_update={"activeProject": {"id": "p1", "name": "Sahyadri"}},
    )

    # Simulate fresh process / worker restart by creating a new store instance
    store2 = InMemoryConversationStore(persist_to_redis=True)
    hist = store2.get_history("user-a", "conv-1")
    ctx = store2.get_context("user-a", "conv-1")
    assert len(hist) == 2
    assert hist[0].content == "List my projects"
    assert hist[1].content == "Found 1 project."
    assert ctx["activeProject"]["id"] == "p1"

    # Strict user isolation: user-b cannot hydrate user-a's conversation
    assert store2.get_history("user-b", "conv-1") == []

    store2.clear_thread("user-a", "conv-1")
    store3 = InMemoryConversationStore(persist_to_redis=True)
    assert store3.get_history("user-a", "conv-1") == []
