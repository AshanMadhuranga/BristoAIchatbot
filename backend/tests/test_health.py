from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_health():
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "bristo-api"}


def test_allowed_origin():
    response = client.get("/api/v1/health", headers={"Origin": "http://localhost:5173"})
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"


def test_untrusted_origin():
    response = client.get(
        "/api/v1/health", headers={"Origin": "https://untrusted.invalid"}
    )
    assert "access-control-allow-origin" not in response.headers
