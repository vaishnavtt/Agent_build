from pathlib import Path
from typing import Optional, Union
from alembic import command
from alembic.config import Config
from sqlalchemy.engine import URL
from app.core.config import BACKEND_DIR, PROJECT_ROOT, resolve_database_url, settings
from app.core.logging import logger, redact_sensitive_text


def get_alembic_config(
    target_url: Optional[Union[str, URL]] = None,
    base_dir: Optional[Path] = None,
) -> Config:
    """Resolve and configure Alembic Config object safely across Windows paths."""
    backend_ini = (BACKEND_DIR / "alembic.ini").resolve()
    root_ini = (PROJECT_ROOT / "alembic.ini").resolve()

    ini_path = backend_ini if backend_ini.exists() else root_ini
    if not ini_path.exists():
        raise FileNotFoundError(
            f"Alembic configuration file not found at '{backend_ini}' or '{root_ini}'."
        )

    cfg = Config(str(ini_path))

    if target_url is not None:
        url = resolve_database_url(target_url, base_dir=base_dir or Path.cwd())
    else:
        url = resolve_database_url(settings.DATABASE_URL, base_dir=PROJECT_ROOT)

    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    cfg.attributes["sqlalchemy_url"] = url
    return cfg


def run_migrations(
    target_url: Optional[Union[str, URL]] = None,
    base_dir: Optional[Path] = None,
) -> None:
    """Execute all pending Alembic migrations up to head in a versioned, additive manner."""
    try:
        cfg = get_alembic_config(target_url=target_url, base_dir=base_dir)
        logger.info("Running database migrations to head...")
        command.upgrade(cfg, "head")
        logger.info("Database migrations completed successfully.")
    except Exception as exc:
        logger.error("Failed executing database migrations: %s", redact_sensitive_text(str(exc)))
        raise

