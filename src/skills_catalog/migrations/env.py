"""Alembic environment.

Supports two ways of running:

* standalone (``alembic upgrade head`` from the repo root), where the URL comes
  from ``alembic.ini`` or ``SKILLS_CATALOG_DB_URL``;
* embedded (``skills_catalog.db.ensure_schema``), where an already-open
  connection is handed in via ``config.attributes`` -- which is what lets
  migrations run against in-memory SQLite in the test suite.
"""

from __future__ import annotations

from alembic import context
from sqlalchemy import engine_from_config, pool

from skills_catalog.db import ENV_VAR, default_database_url
from skills_catalog.models import Base

config = context.config
target_metadata = Base.metadata


def _url() -> str:
    configured = config.get_main_option("sqlalchemy.url", None)
    if configured:
        return configured
    import os

    return os.environ.get(ENV_VAR) or default_database_url()


def run_migrations_offline() -> None:
    context.configure(
        url=_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def _run(connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        # Required for ALTER-style migrations on SQLite, which cannot drop or
        # alter columns in place. Harmless on other dialects.
        render_as_batch=True,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    existing = config.attributes.get("connection")
    if existing is not None:
        _run(existing)
        return

    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = _url()
    engine = engine_from_config(section, prefix="sqlalchemy.", poolclass=pool.NullPool)
    with engine.connect() as connection:
        _run(connection)
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
