"""Smoke tests for the API."""

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_local_access_precedes_business_handlers():
    for path, method in [
        ("/api/v1/conversations", "GET"),
        ("/api/v1/conversations", "POST"),
        ("/api/v1/conversations/test", "DELETE"),
    ]:
        assert (
            client.request(method, path, headers={"Origin": "https://outside.invalid"}).status_code
            == 403
        )
    assert client.get("/health", headers={"Host": "outside.invalid"}).status_code == 403
    assert client.get("/health", headers={"Origin": "http://localhost:5173"}).status_code == 200


def test_health_endpoint() -> None:
    response = client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
