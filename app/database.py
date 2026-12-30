from collections.abc import Generator

from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    pass


def create_db_engine(database_url: str | None = None):
    settings = get_settings()
    url = database_url or settings.database_url
    connect_args: dict = {}
    engine_kwargs: dict = {"pool_pre_ping": True}

    if url.startswith("sqlite"):
        connect_args = {"check_same_thread": False}
    else:
        engine_kwargs.update({"pool_size": 5, "max_overflow": 10})

    return create_engine(url, connect_args=connect_args, **engine_kwargs)


engine = create_db_engine()
SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False, class_=Session)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def check_db_health(db: Session) -> dict:
    """Verify database connectivity and pgvector availability."""
    db.execute(text("SELECT 1"))
    pgvector_enabled = False
    dialect = db.bind.dialect.name if db.bind else "unknown"
    if dialect == "postgresql":
        row = db.execute(
            text("SELECT extname FROM pg_extension WHERE extname = 'vector'")
        ).fetchone()
        pgvector_enabled = row is not None
    return {"connected": True, "dialect": dialect, "pgvector_enabled": pgvector_enabled}
