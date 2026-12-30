"""Health-check and readiness endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Response
from sqlalchemy import text

from app.core.config import get_settings
from app.db.session import SessionLocal

router = APIRouter(tags=["health"])


@router.get("/health/live")
def liveness() -> dict:
    return {"status": "ok", "service": "datavision-ai"}


@router.get("/health/ready")
def readiness(response: Response) -> dict:
    settings = get_settings()
    db_ok = False
    try:
        with SessionLocal() as db:
            db.execute(text("SELECT 1"))
            db_ok = True
    except Exception:
        db_ok = False

    storage_ok = settings.storage_dir.exists() and settings.temp_dir.exists()
    ready = db_ok and storage_ok
    if not ready:
        response.status_code = 503
    return {
        "status": "ready" if ready else "degraded",
        "checks": {
            "database": "ok" if db_ok else "error",
            "storage": "ok" if storage_ok else "error",
        },
        "ai_provider": {
            "configured": settings.ai_provider,
            "groq_key_present": bool(settings.groq_api_key.strip()),
            "model": settings.groq_model,
        },
    }
