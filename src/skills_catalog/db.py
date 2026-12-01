"""Engine, session factory, and schema management.

The database is chosen by URL. ``SKILLS_CATALOG_DB_URL`` selects the backend and
the rest of the package is dialect-agnostic. SQLite is the default because it
needs no server on a reviewer's machine.

Alembic owns the schema. ``ensure_schema`` runs ``upgrade head``
programmatically, so the CLI and the MCP server both work on a first run with no
manual migration step. ``Base.metadata.create_all`` is not used anywhere, so
there is only one way a schema gets created.
"""

from __future__ import annotations

import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

ENV_VAR = "SKILLS_CATALOG_DB_URL"
#: How many times a first run retries the migration when another process is
#: creating the schema at the same moment (about three seconds in total).
SCHEMA_ATTEMPTS = 6
MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def default_database_url() -> str:
    """The configured URL, or a SQLite file under the user's home directory."""
    configured = os.environ.get(ENV_VAR)
    if configured:
        return configured
    return f"sqlite+pysqlite:///{Path.home() / '.skills-catalog' / 'catalog.db'}"


def create_db_engine(url: str | None = None, *, echo: bool = False) -> Engine:
    """Build an engine, creating the parent directory for SQLite files."""
    url = url or default_database_url()
    if url.startswith("sqlite") and ":memory:" not in url:
        path = url.split("///", 1)[-1]
        if path:
            Path(path).expanduser().parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(url, echo=echo, future=True)
    _enable_sqlite_foreign_keys(engine)
    return engine


def _enable_sqlite_foreign_keys(engine: Engine) -> None:
    """SQLite ignores foreign keys unless asked, and does so silently.

    Without this the referential integrity declared in ``models.py`` would be
    enforced on Postgres and not on the default backend.
    """
    if engine.dialect.name != "sqlite":
        return

    @event.listens_for(engine, "connect")
    def _set_pragma(dbapi_connection, _record):  # pragma: no cover - driver hook
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


def alembic_config(url: str, *, connection: Connection | None = None) -> Config:
    """An Alembic config pointed at the migrations shipped inside this package."""
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    # ConfigParser interpolates '%', which appears in URL-encoded passwords.
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    if connection is not None:
        # Lets migrations run on an already-open connection, which is what makes
        # in-memory SQLite usable in tests.
        cfg.attributes["connection"] = connection
    return cfg


def ensure_schema(engine: Engine) -> None:
    """Bring the database up to the latest migration.

    Every assistant session starts its own server, so two processes can reach a
    brand new database together and both try to create the tables. One of them
    fails with "already exists". It waits and runs the upgrade again, which
    does nothing once the other process has finished.
    """
    for attempt in range(SCHEMA_ATTEMPTS):
        try:
            with engine.begin() as connection:
                command.upgrade(alembic_config(str(engine.url), connection=connection), "head")
            return
        except DBAPIError:
            if attempt == SCHEMA_ATTEMPTS - 1:
                raise
            time.sleep(0.2 * (attempt + 1))


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


@contextmanager
def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    """A transaction that commits on success and rolls back on any exception.

    PRD UC-01/UC-04 require that a rejected publish leaves nothing partial
    behind, so each use case runs in a single enclosing transaction.
    """
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
