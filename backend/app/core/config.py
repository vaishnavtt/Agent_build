import re
from pathlib import Path
from typing import List, Optional, Union
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL, make_url

BACKEND_DIR = Path(__file__).resolve().parents[2]
PROJECT_ROOT = BACKEND_DIR.parent

_WINDOWS_SLASH_DRIVE_RE = re.compile(r"^/[A-Za-z]:[/\\]")


def is_in_memory_sqlite_url(database_url: Union[str, URL]) -> bool:
    """Return True if the given SQLAlchemy URL points to an in-memory SQLite database."""
    parsed = make_url(database_url) if isinstance(database_url, str) else database_url
    if not parsed.drivername.startswith("sqlite"):
        return False
    db = parsed.database
    if db in (None, "", ":memory:"):
        return True
    if isinstance(db, str) and db.startswith("file::memory:"):
        return True
    return parsed.query.get("mode") == "memory"


def resolve_database_url(
    database_url: Union[str, URL],
    base_dir: Optional[Path] = None,
) -> str:
    """Normalize SQLAlchemy database URLs consistently across Windows paths and working directories.

    - Preserves non-SQLite URLs and in-memory SQLite URLs.
    - Handles Windows absolute paths with spaces, backslashes, percent-encoded colons/spaces,
      and 4-slash drive URLs (e.g. ``sqlite:////C:/...``).
    - Resolves relative SQLite paths against ``base_dir`` (defaulting to ``PROJECT_ROOT``).
    """
    parsed = make_url(database_url.strip()) if isinstance(database_url, str) else database_url

    if not parsed.drivername.startswith("sqlite") or is_in_memory_sqlite_url(parsed):
        return parsed.render_as_string(hide_password=False)

    db_path = parsed.database or ""
    if _WINDOWS_SLASH_DRIVE_RE.match(db_path):
        db_path = db_path[1:]

    is_win_drive = bool(re.match(r"^[A-Za-z]:[/\\]", db_path))
    path_obj = Path(db_path)

    if path_obj.is_absolute() or is_win_drive:
        resolved_path = path_obj.resolve()
    else:
        anchor = (base_dir or PROJECT_ROOT).resolve()
        resolved_path = (anchor / path_obj).resolve()

    return parsed.set(database=resolved_path.as_posix()).render_as_string(hide_password=False)


class Settings(BaseSettings):
    """Application runtime settings and environment variables."""

    PROJECT_NAME: str = "AgentForge AI"
    VERSION: str = "1.0.0"
    API_V1_PREFIX: str = "/api/v1"
    ENVIRONMENT: str = "development"
    DEBUG: bool = True

    # Database Configuration (SQLite default anchored to PROJECT_ROOT)
    DATABASE_URL: str = Field(default="sqlite:///./agentforge.db", validate_default=True)

    # CORS configuration
    BACKEND_CORS_ORIGINS: List[str] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
    ]

    # Logging
    LOG_LEVEL: str = "INFO"

    # Supabase Authentication Configuration
    SUPABASE_URL: str = ""
    SUPABASE_JWT_ISSUER: str = ""
    SUPABASE_JWKS_URL: str = ""
    SUPABASE_JWT_AUDIENCE: str = "authenticated"
    SUPABASE_JWT_ALGORITHM: str = "ES256"
    SUPABASE_JWKS_CACHE_TTL_SECONDS: int = 300
    SUPABASE_JWKS_TIMEOUT_SECONDS: float = 5.0
    AUTH_ADMIN_IDENTITIES: List[str] = Field(default_factory=list)

    # AI Configuration (Member 2 provider settings; GEMINI_DIAGNOSIS_MODEL preserved empty by default for M6)
    GEMINI_API_KEY: str = ""
    GEMINI_DEFAULT_MODEL: str = "gemini-2.5-flash"
    GEMINI_REQUEST_TIMEOUT_SECONDS: int = 30
    GEMINI_MAX_RETRIES: int = 2
    GEMINI_DIAGNOSIS_MODEL: str = ""
    SUPPORTED_GEMINI_MODELS: List[str] = [
        "gemini-2.5-flash",
        "gemini-2.5-pro",
        "gemini-2.0-flash",
        "gemini-1.5-pro",
        "gemini-1.5-flash",
    ]

    # Execution Engine Configuration (Member 5 & Member 6)
    DEFAULT_TIMEOUT_SECONDS: int = 300
    AUTO_REPAIR_MAX_ATTEMPTS: int = 3

    model_config = SettingsConfigDict(
        env_file=(str(PROJECT_ROOT / ".env"), str(BACKEND_DIR / ".env")),
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    @field_validator("DATABASE_URL", mode="after")
    @classmethod
    def normalize_database_url(cls, v: str) -> str:
        return resolve_database_url(v, base_dir=PROJECT_ROOT)


settings = Settings()
