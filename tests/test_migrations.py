"""The schema is managed, and the migrations match the models.

The user's requirement was that the database could be swapped later, which means
the schema has to be a managed, versioned thing rather than whatever
``create_all`` last produced. Two risks come with that, and both are tested
here: that the migration does not actually reverse, and that the models drift
away from the migrations so a fresh database and a migrated one differ.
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
    """A migration that cannot be reversed is a migration you cannot trust."""
    engine = create_db_engine(db_url)
    ensure_schema(engine)

    with engine.begin() as connection:
        command.downgrade(alembic_config(db_url, connection=connection), "base")

    remaining = set(inspect(engine).get_table_names())
    assert not (EXPECTED_TABLES & remaining)
    engine.dispose()


def test_models_and_migrations_have_not_drifted(db_url: str) -> None:
    """Autogenerate against a migrated database must find nothing to do.

    This is the test that keeps ``models.py`` honest as the single definition of
    the schema: if someone adds a column and forgets the migration, this fails.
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
    """A second run must not fail -- the CLI and MCP server both call it."""
    engine = create_db_engine(db_url)
    ensure_schema(engine)
    ensure_schema(engine)

    assert EXPECTED_TABLES <= set(inspect(engine).get_table_names())
    engine.dispose()


def _code_only(source: str) -> str:
    """Source with docstrings and comments removed, string literals kept.

    Prose has to be excluded or the module docstring explaining *why* FTS5 is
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
    """Portability, checked structurally rather than promised in a README.

    The point of the ORM layer is that nothing above it reaches for SQLite-only
    features. FTS5 in particular is the tempting one, and would silently bind
    the catalog to one backend. Checking this mechanically means the claim in
    DESIGN.md cannot quietly stop being true.
    """
    package = Path(__file__).resolve().parent.parent / "src" / "skills_catalog"
    # Note: SQLAlchemy's ``autoincrement=`` keyword is portable and deliberately not
    # listed; what would not be is hand-written dialect DDL or SQL.
    forbidden = ("fts5", "sqlite_master", "on conflict", "pragma ", "returning *")
    # db.py is the one module allowed to know which backend it is talking to --
    # that is its job. Confining dialect awareness to a single configuration
    # module is what the rest of this assertion protects.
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

    Unguarded, it would fail on every other backend -- which is exactly the kind
    of breakage a "portable" layer is supposed to prevent.
    """
    source = Path(db.__file__).read_text()
    pragma_line = next(i for i, line in enumerate(source.splitlines()) if "PRAGMA" in line)
    preceding = "\n".join(source.splitlines()[:pragma_line])

    assert 'dialect.name != "sqlite"' in preceding
