"""Database session management with PostgreSQL Row-Level Security (RLS) context helpers."""

from __future__ import annotations

import uuid
from collections.abc import Generator
from contextlib import contextmanager

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings

_settings = get_settings()

engine = create_engine(
    _settings.database_url,
    pool_pre_ping=True,
    pool_size=_settings.db_pool_size,
    max_overflow=_settings.db_max_overflow,
    future=True,
)

SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False, class_=Session)


def set_tenant_context(db: Session, org_id: uuid.UUID | str | None) -> None:
    """Bind the PostgreSQL session variable used by Row-Level Security policies."""
    value = str(org_id) if org_id else ""
    db.execute(text("SELECT set_config('app.current_org_id', :org_id, true)"), {"org_id": value})


def set_user_context(db: Session, user_id: uuid.UUID | str | None) -> None:
    value = str(user_id) if user_id else ""
    db.execute(text("SELECT set_config('app.current_user_id', :user_id, true)"), {"user_id": value})


def clear_rls_context(db: Session) -> None:
    db.execute(text("SELECT set_config('app.current_org_id', '', true)"))
    db.execute(text("SELECT set_config('app.current_user_id', '', true)"))


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def session_scope(org_id: uuid.UUID | str | None = None) -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        if org_id:
            set_tenant_context(db, org_id)
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
