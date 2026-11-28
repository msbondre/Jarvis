"""Test-wide setup."""

import pytest


@pytest.fixture(autouse=True)
def _allow_the_test_client_host(monkeypatch):
    """Starlette's TestClient sends `Host: testserver`. The security tests override this explicitly."""
    monkeypatch.setenv("JARVIS_ALLOWED_HOSTS", '["testserver"]')
