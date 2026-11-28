from fastapi.testclient import TestClient

from jarvis.core.config import Settings
from jarvis.main import create_app


def make_client(tmp_path, ollama_url: str) -> TestClient:
    settings = Settings(
        data_dir=tmp_path,
        ollama_base_url=ollama_url,
        ollama_timeout_seconds=0.5,
        frontend_dist=tmp_path / "no-dist",
    )
    return TestClient(create_app(settings))


def test_health_degraded_when_ollama_down(tmp_path):
    with make_client(tmp_path, "http://127.0.0.1:9") as client:  # port 9: nothing listens
        body = client.get("/api/health").json()
    assert body["status"] == "degraded"
    assert body["database"]["ok"] is True
    assert body["ollama"]["ok"] is False
    assert body["app"] == "JARVIS"


def test_ping(tmp_path):
    with make_client(tmp_path, "http://127.0.0.1:9") as client:
        assert client.get("/api/ping").json() == {"pong": True}


def test_database_created_and_versioned(tmp_path):
    with make_client(tmp_path, "http://127.0.0.1:9") as client:
        body = client.get("/api/health").json()
    assert (tmp_path / "jarvis.db").exists()
    assert body["database"]["schema_version"] == 4
