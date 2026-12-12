from datetime import datetime, timezone
from alembic.script import ScriptDirectory
from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import text
from sqlalchemy.orm import Session
from app.core.config import is_in_memory_sqlite_url, settings
from app.database.migration_runner import get_alembic_config
from app.database.session import get_db
from app.schemas.health import HealthCheckResponse

router = APIRouter()


def _check_database_readiness(db: Session) -> tuple[bool, str, str]:
    """Verify database connectivity and Alembic multi-head schema readiness."""
    try:
        db.execute(text("SELECT 1"))
    except Exception:
        return False, "unhealthy", "connectivity_failed"

    bind = db.get_bind()
    if bind is not None and is_in_memory_sqlite_url(bind.url):
        return True, "connected", "in_memory_bypass"

    try:
        expected_heads = set(ScriptDirectory.from_config(get_alembic_config()).get_heads())
        rows = db.execute(text("SELECT version_num FROM alembic_version")).fetchall()
        applied_heads = {row[0] for row in rows}
    except Exception:
        return False, "schema_not_ready", "alembic_version_unavailable"

    if not expected_heads or applied_heads != expected_heads:
        return False, "schema_not_ready", "alembic_head_mismatch"

    return True, "connected", "at_head"


@router.get(
    "/health/live",
    response_model=HealthCheckResponse,
    status_code=status.HTTP_200_OK,
    summary="Process Liveness Check",
    description="Lightweight process liveness probe that does not query the database.",
)
def get_liveness() -> HealthCheckResponse:
    return HealthCheckResponse(
        status="alive",
        service=settings.PROJECT_NAME,
        version=settings.VERSION,
        timestamp=datetime.now(timezone.utc),
        database="not_checked",
        details={
            "environment": settings.ENVIRONMENT,
            "docs_url": "/docs",
        },
    )


@router.get(
    "/health/ready",
    response_model=HealthCheckResponse,
    status_code=status.HTTP_200_OK,
    summary="Service Readiness Check",
    description="Verifies database connectivity and Alembic schema readiness, returning 503 if not ready.",
)
def get_readiness(response: Response, db: Session = Depends(get_db)) -> HealthCheckResponse:
    is_ready, db_status, schema_state = _check_database_readiness(db)
    if not is_ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return HealthCheckResponse(
        status="ok" if is_ready else "degraded",
        service=settings.PROJECT_NAME,
        version=settings.VERSION,
        timestamp=datetime.now(timezone.utc),
        database=db_status,
        details={
            "environment": settings.ENVIRONMENT,
            "schema_readiness": schema_state,
            "supported_nodes_count": 7,
            "docs_url": "/docs",
        },
    )


@router.get(
    "/health",
    response_model=HealthCheckResponse,
    status_code=status.HTTP_200_OK,
    summary="Service Health Check",
    description="Returns backend operational status and SQLite database/schema readiness verification.",
)
def get_health(response: Response, db: Session = Depends(get_db)) -> HealthCheckResponse:
    return get_readiness(response=response, db=db)
