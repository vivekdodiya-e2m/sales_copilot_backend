from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import check_db_health, get_db

router = APIRouter(tags=["health"])


@router.get("/health")
def health_check(db: Session = Depends(get_db)) -> dict:
    """Deployment healthcheck verifying API responsiveness, PostgreSQL, and pgvector."""
    settings = get_settings()
    try:
        db_status = check_db_health(db)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"status": "unhealthy", "database": "unreachable", "error": str(exc)},
        ) from exc

    return {
        "status": "ok",
        "service": "salespilot-backend",
        "version": "1.0.0",
        "environment": settings.app_env,
        "timestamp": datetime.now(UTC).isoformat(),
        "database": db_status,
        "ai": {
            "provider": "cerebras",
            "model": settings.cerebras_model,
            "configured": bool(settings.cerebras_api_key.strip()),
        },
    }
