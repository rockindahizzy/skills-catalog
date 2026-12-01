"""The schema is managed, and the migrations match the models.

The database has to be swappable later, so the schema is managed and versioned
by Alembic. Two risks come with that and both are tested here: that the
migration does not actually reverse, and that the models drift away from the
migrations so a fresh database and a migrated one differ.
"""

from __future__ import annotations

import ast
from pathlib import Path

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect

from skills_catalog import db
from skills_catalog.db import alembic_config, create_db_engine, ensure_schema
from skills_catalog.models import Base

EXPECTED_TABLES = {"blobs", "skills", "skill_versions", "version_files"}


def test_upgrade_creates_every_table(db_url: str) -> None:
    engine = create_db_engine(db_url)
    ensure_schema(engine)

    assert EXPECTED_TABLES <= set(inspect(engine).get_table_names())
    engine.dispose()


def test_downgrade_removes_every_table(db_url: str) -> None:
    """The initial migration must downgrade cleanly."""
    engine = create_db_engine(db_url)
    ensure_schema(engine)

    with engine.begin() as connection:
        command.downgrade(alembic_config(db_url, connection=connection), "base")

    remaining = set(inspect(engine).get_table_names())
    assert not (EXPECTED_TABLES & remaining)
    engine.dispose()


def test_models_and_migrations_have_not_drifted(db_url: str) -> None:
    """Autogenerate against a migrated database must find nothing to do.

    If someone adds a column to ``models.py`` and forgets the migration, this
    fails.
    """
    engine = create_db_engine(db_url)
    ensure_schema(engine)

    with engine.connect() as connection:
        context = MigrationContext.configure(
            connection, opts={"compare_type": True, "render_as_batch": True}
        )
        diff = compare_metadata(context, Base.metadata)

    engine.dispose()
    assert diff == [], f"models.py and the migrations disagree: {diff}"


def test_schema_creation_is_idempotent(db_url: str) -> None:
    """A second run must not fail, since the CLI and MCP server both call it."""
    engine = create_db_engine(db_url)
    ensure_schema(engine)
    ensure_schema(engine)

    assert EXPECTED_TABLES <= set(inspect(engine).get_table_names())
    engine.dispose()


def _code_only(source: str) -> str:
    """Source with docstrings and comments removed, string literals kept.

    Prose has to be excluded or the module docstring explaining why FTS5 is
    avoided would itself trip the check. String literals must be kept, because
    raw SQL would hide in one.
    """
    tree = ast.parse(source)
    docstring_lines: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            continue
        body = getattr(node, "body", None)
        if not body:
            continue
        first = body[0]
        if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
            if isinstance(first.value.value, str):
                docstring_lines.update(range(first.lineno, (first.end_lineno or first.lineno) + 1))

    kept = []
    for lineno, line in enumerate(source.splitlines(), start=1):
        if lineno in docstring_lines:
            continue
        kept.append(line.split("#", 1)[0] if line.lstrip().startswith("#") else line)
    return "\n".join(kept)


def test_no_raw_sql_or_dialect_specific_constructs_in_the_package() -> None:
    """Nothing above the ORM layer uses SQLite-only features.

    FTS5 in particular would bind the catalog to one backend, so this check
    keeps the portability claim in DESIGN.md true.
    """
    package = Path(__file__).resolve().parent.parent / "src" / "skills_catalog"
    # SQLAlchemy's ``autoincrement=`` keyword is portable, so it is not listed.
    # Hand-written dialect DDL or SQL would not be.
    forbidden = ("fts5", "sqlite_master", "on conflict", "pragma ", "returning *")
    # db.py is the one module allowed to know which backend it is talking to, so
    # it is exempt from this check.
    allowed_to_know = {"db.py"}

    offenders = []
    for module in sorted(package.rglob("*.py")):
        if module.name in allowed_to_know:
            continue
        code = _code_only(module.read_text()).lower()
        offenders += [f"{module.name}: {token}" for token in forbidden if token in code]

    assert not offenders, f"dialect-specific constructs found: {offenders}"


def test_the_only_dialect_specific_code_is_guarded_by_a_dialect_check() -> None:
    """db.py may issue a SQLite PRAGMA, but only after checking the dialect.

    Unguarded, it would fail on every other backend.
    """
    source = Path(db.__file__).read_text()
    pragma_line = next(i for i, line in enumerate(source.splitlines()) if "PRAGMA" in line)
    preceding = "\n".join(source.splitlines()[:pragma_line])

    assert 'dialect.name != "sqlite"' in preceding


def test_processes_starting_on_a_new_database_together_all_succeed(tmp_path: Path) -> None:
    """Each assistant session starts its own server, so first runs can collide."""
    import os
    import subprocess
    import sys

    env = {**os.environ, "SKILLS_CATALOG_DB_URL": f"sqlite+pysqlite:///{tmp_path / 'new.db'}"}
    processes = [
        subprocess.Popen(
            [sys.executable, "-m", "skills_catalog.cli", "migrate"],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        for _ in range(6)
    ]

    failures = [p.communicate()[1].decode() for p in processes if p.wait() != 0]

    assert not failures, failures[0]
