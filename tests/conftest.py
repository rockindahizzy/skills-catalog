"""Shared fixtures.

Every test gets its own migrated SQLite file under ``tmp_path``, so the suite
exercises the same schema-creation path a reviewer's first run does -- Alembic,
not ``create_all``. If those two could diverge, the tests would be proving
something the application never does.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from skills_catalog.service import Catalog

MANIFEST = """\
---
name: release-note-draft
description: Draft release notes from a list of merged pull requests.
---

Group merged PRs by change type and fill in the template.
"""


@pytest.fixture
def db_url(tmp_path: Path) -> str:
    return f"sqlite+pysqlite:///{tmp_path / 'catalog.db'}"


@pytest.fixture
def catalog(db_url: str):
    with Catalog.open(db_url) as catalog:
        yield catalog


@pytest.fixture
def skill_dir(tmp_path: Path) -> Path:
    """A valid skill directory: a manifest plus one supporting file."""
    root = tmp_path / "src-skill" / "release-note-draft"
    (root / "templates").mkdir(parents=True)
    (root / "SKILL.md").write_text(MANIFEST)
    (root / "templates" / "release-note.md").write_text("# <product> <version>\n\n## Added\n")
    return root


def _write_manifest(
    root: Path, *, name: str | None = "x", description: str | None = "d", body: str | None = "b"
) -> Path:
    """Build a skill directory with controllable manifest fields.

    Passing ``None`` omits a frontmatter key entirely, which is how the
    missing-field rejections in FR-01 AC3 are exercised.
    """
    root.mkdir(parents=True, exist_ok=True)
    frontmatter = ["---"]
    if name is not None:
        frontmatter.append(f"name: {name}")
    if description is not None:
        frontmatter.append(f"description: {description}")
    frontmatter.append("---")
    (root / "SKILL.md").write_text("\n".join(frontmatter) + "\n\n" + (body or "") + "\n")
    return root


@pytest.fixture
def write_manifest():
    """The helper above, as a fixture so test modules need no sibling imports."""
    return _write_manifest
