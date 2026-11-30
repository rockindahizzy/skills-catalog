"""SQLAlchemy models: the single definition of the catalog's schema.

Portability is a design goal (see DESIGN.md), so this module sticks to types and
constructs every mainstream dialect supports -- ``String``, ``Text``,
``Integer``, ``LargeBinary``, ``DateTime(timezone=True)``. There is no
dialect-specific DDL, no SQLite full-text search, and no raw SQL anywhere in the
package. Pointing ``SKILLS_CATALOG_DB_URL`` at Postgres is therefore a
configuration change rather than a rewrite.

Alembic owns schema *evolution*; this module owns schema *shape*. A test asserts
the two agree (``tests/test_migrations.py``).
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

#: Skill names are slugs, and slugs are short. Bounding the column keeps the
#: schema valid on dialects that require a length for indexed varchars (MySQL).
NAME_LEN = 128
#: Supporting-file paths, relative to the skill root.
PATH_LEN = 512
#: Hex-encoded SHA-256.
SHA_LEN = 64


class Base(DeclarativeBase):
    pass


class Skill(Base):
    """A named skill. Identity only -- all content lives on its versions."""

    __tablename__ = "skills"

    name: Mapped[str] = mapped_column(String(NAME_LEN), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    versions: Mapped[list["SkillVersion"]] = relationship(
        back_populates="skill",
        cascade="all, delete-orphan",
        order_by="SkillVersion.version",
    )


class SkillVersion(Base):
    """An immutable point-in-time state of a skill (PRD glossary: Version).

    Nothing here is ever updated in place. Publishing an existing name inserts a
    new row with ``version + 1``; prior rows are retained, which is what makes
    PRD Goal 2 ("history is retained and inspectable") true by construction
    rather than by convention.
    """

    __tablename__ = "skill_versions"
    __table_args__ = (
        UniqueConstraint("skill_name", "version", name="uq_skill_versions_name_version"),
        # Retrieval defaults to "latest", which is a max(version) per name.
        Index("ix_skill_versions_name_version", "skill_name", "version"),
        Index("ix_skill_versions_digest", "content_digest"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    skill_name: Mapped[str] = mapped_column(
        String(NAME_LEN), ForeignKey("skills.name", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)

    # A *projection* of the manifest, kept for search and for showing a result
    # without reading blobs. The manifest's raw bytes are stored as a file like
    # any other (path "SKILL.md"), which is what keeps retrieval byte-exact and
    # preserves frontmatter keys this version of the code does not understand.
    description: Mapped[str] = mapped_column(Text, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)

    #: Hash over the manifest plus the sorted (path, blob sha) set. Two versions
    #: with the same digest are byte-identical skills.
    content_digest: Mapped[str] = mapped_column(String(SHA_LEN), nullable=False)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    skill: Mapped[Skill] = relationship(back_populates="versions")
    files: Mapped[list["VersionFile"]] = relationship(
        back_populates="skill_version",
        cascade="all, delete-orphan",
        order_by="VersionFile.path",
    )


class Blob(Base):
    """Content-addressed bytes of one supporting file.

    Keyed by SHA-256, so re-publishing a version whose template did not change
    stores no new bytes, and the key doubles as the integrity check. Blobs live
    in the database rather than on disk so the whole catalog stays one movable
    artifact -- see DESIGN.md for why that trade-off is right for this exercise
    and wrong at scale.
    """

    __tablename__ = "blobs"

    sha256: Mapped[str] = mapped_column(String(SHA_LEN), primary_key=True)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)


class VersionFile(Base):
    """A supporting file's path within one version, pointing at a blob."""

    __tablename__ = "version_files"
    __table_args__ = (
        UniqueConstraint("version_id", "path", name="uq_version_files_version_path"),
        ForeignKeyConstraint(
            ["blob_sha256"], ["blobs.sha256"], name="fk_version_files_blob"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    version_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("skill_versions.id", ondelete="CASCADE"), nullable=False
    )
    path: Mapped[str] = mapped_column(String(PATH_LEN), nullable=False)
    blob_sha256: Mapped[str] = mapped_column(String(SHA_LEN), nullable=False)

    skill_version: Mapped[SkillVersion] = relationship(back_populates="files")
    blob: Mapped[Blob] = relationship(lazy="joined")
