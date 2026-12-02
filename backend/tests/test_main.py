"""Тест health-пробы приложения."""
from fastapi.testclient import TestClient

from backend.main import app


def test_healthz():
    client = TestClient(app)
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}
