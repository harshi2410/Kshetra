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
    reloaded = importlib.reload(redis_client)
    assert reloaded.redis_service._client is None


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
