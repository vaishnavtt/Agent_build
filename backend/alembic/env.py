import os
import sys
from pathlib import Path
from logging.config import fileConfig
from sqlalchemy import create_engine, pool
from alembic import context

# Ensure backend directory is in sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core import config as app_config
from app.core.config import resolve_database_url, settings
from app.database.base import Base
import app.models  # Ensure all models are imported

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# Target metadata for autogenerate
target_metadata = Base.metadata


def _get_target_database_url() -> str:
    """Resolve database URL identically for Alembic CLI and programmatic runs."""
    attr_url = config.attributes.get("sqlalchemy_url")
    if attr_url:
        return resolve_database_url(attr_url)

    ini_url = config.get_main_option("sqlalchemy.url")
    if ini_url and ini_url.strip() and ini_url.strip() != "driver://user:pass@localhost/dbname":
        return resolve_database_url(ini_url, base_dir=app_config.PROJECT_ROOT)

    return resolve_database_url(settings.DATABASE_URL, base_dir=app_config.PROJECT_ROOT)


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""
    url = _get_target_database_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    url = _get_target_database_url()
    connectable = create_engine(
        url,
        poolclass=pool.NullPool,
    )

    is_sqlite = url.startswith("sqlite")
    with connectable.connect() as connection:
        # Disable SQLite FK enforcement during batch table rebuilds, then commit autobegin
        # so Alembic's context.begin_transaction() owns and commits the migration transaction.
        if is_sqlite:
            connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
            if connection.in_transaction():
                connection.commit()

        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,
        )

        with context.begin_transaction():
            context.run_migrations()

        if is_sqlite:
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
            violations = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
            if connection.in_transaction():
                connection.commit()
            if violations:
                raise RuntimeError(
                    f"SQLite foreign key integrity check failed after migration: {violations}"
                )


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

