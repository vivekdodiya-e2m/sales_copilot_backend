from __future__ import annotations

import os
import sys
from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

BACKEND_DIR = Path(__file__).resolve().parent.parent
SEED_DIR = BACKEND_DIR / "seed"
for p in (str(BACKEND_DIR), str(SEED_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from load_seed import seed_database  # noqa: E402, type: ignore[import-not-found]

from app.config import get_settings  # noqa: E402
from app.database import Base, create_db_engine, get_db  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture()
def db_session(tmp_path: Path) -> Generator[Session, None, None]:
    """Provide a clean seeded database session (uses PostgreSQL in CI or SQLite locally)."""
    env_db_url = os.environ.get("DATABASE_URL", "")
    if env_db_url.startswith("postgresql"):
        test_url = env_db_url
    else:
        test_url = f"sqlite:///{tmp_path / 'test_salespilot.db'}"

    engine = create_db_engine(test_url)
    TestingSessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)

    if not test_url.startswith("postgresql"):
        Base.metadata.create_all(bind=engine)

    db = TestingSessionLocal()
    try:
        seed_database(db, force_reset=True)
        yield db
    finally:
        db.close()
        engine.dispose()


@pytest.fixture()
def client(db_session: Session) -> Generator[TestClient, None, None]:
    def override_get_db():
        try:
            yield db_session
        finally:
            pass

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture()
def auth_headers(client: TestClient) -> dict[str, str]:
    settings = get_settings()
    resp = client.post(
        "/v1/auth/login",
        json={"email": settings.demo_user_email, "password": settings.demo_user_password},
    )
    assert resp.status_code == 200, resp.text
    token = resp.json()["accessToken"]
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def mcp_headers() -> dict[str, str]:
    settings = get_settings()
    return {
        "Authorization": f"Bearer {settings.default_mcp_token_seed}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
