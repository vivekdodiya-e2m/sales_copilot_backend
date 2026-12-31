from __future__ import annotations

from fastapi.testclient import TestClient

from app.config import get_settings


def test_health_endpoint_returns_db_and_ai_status(client: TestClient):
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["database"]["connected"] is True
    assert body["ai"]["provider"] == "cerebras"
    assert body["ai"]["model"] == get_settings().cerebras_model


def test_protected_routes_require_jwt(client: TestClient):
    assert client.get("/v1/deals").status_code == 401
    assert client.get("/v1/contacts").status_code == 401
    assert client.get("/v1/followups").status_code == 401
    assert client.get("/v1/workspace/bootstrap").status_code == 401
    assert client.get("/v1/mcp/config").status_code == 401


def test_login_rejects_wrong_password(client: TestClient):
    settings = get_settings()
    resp = client.post(
        "/v1/auth/login",
        json={"email": settings.demo_user_email, "password": "wrong-password"},
    )
    assert resp.status_code == 401


def test_login_me_and_logout_flow(client: TestClient, auth_headers: dict[str, str]):
    me = client.get("/v1/auth/me", headers=auth_headers)
    assert me.status_code == 200
    profile = me.json()
    assert profile["email"] == get_settings().demo_user_email
    assert profile["role"] == "admin"

    out = client.post("/v1/auth/logout", headers=auth_headers)
    assert out.status_code == 200
    assert out.json()["loggedOut"] is True
