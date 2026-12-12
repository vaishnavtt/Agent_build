import logging
from pathlib import Path
from typing import Generator, Optional
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker, Session
from app.core.config import PROJECT_ROOT, is_in_memory_sqlite_url, resolve_database_url, settings
from app.database.base import Base

logger = logging.getLogger(__name__)

# Normalize database URL at engine initialization
_resolved_database_url = resolve_database_url(settings.DATABASE_URL)
DATABASE_URL = _resolved_database_url

# SQLite requires check_same_thread=False for multi-threaded FastAPI workers
connect_args = {"check_same_thread": False} if _resolved_database_url.startswith("sqlite") else {}

engine = create_engine(
    _resolved_database_url,
    connect_args=connect_args,
    echo=False,  # Never leak SQL queries or bound parameters to stdout
)


@event.listens_for(Engine, "connect")
def set_sqlite_pragma(dbapi_connection, connection_record):
    """Enable SQLite foreign key enforcement and WAL concurrency on every connection."""
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
    except Exception:
        pass
    finally:
        cursor.close()


SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def get_db() -> Generator[Session, None, None]:
    """Dependency yielding a SQLAlchemy session per request, ensuring proper closure."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db(target_engine: Optional[Engine] = None) -> None:
    """Initialize database schema via Alembic migrations (fail-closed for persistent DBs)."""
    active_engine = target_engine or engine
    # Ensure all models are imported on Base.metadata before migrations or in-memory create_all
    import app.models  # noqa: F401

    base_dir = Path.cwd() if target_engine is not None else PROJECT_ROOT
    target_url = resolve_database_url(active_engine.url, base_dir=base_dir)
    if is_in_memory_sqlite_url(target_url):
        Base.metadata.create_all(bind=active_engine)
        return

    from app.database.migration_runner import run_migrations

    run_migrations(target_url=target_url, base_dir=base_dir)
