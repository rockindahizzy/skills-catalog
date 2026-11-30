"""Data access. The only module that writes SQL-shaped code.

Everything above this layer deals in domain objects and plain data, so swapping
the backing store means rewriting this file and nothing else. Queries use the
SQLAlchemy ORM exclusively -- no raw SQL, no dialect-specific constructs -- so
in practice the swap is a URL change rather than a rewrite.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from .models import Blob, Skill, SkillVersion, VersionFile


def now() -> datetime:
    """Timezone-aware UTC. Naive datetimes are a portability trap."""
    return datetime.now(timezone.utc)


def as_utc(value: datetime) -> datetime:
    """Normalise a timestamp read back from the database to UTC-aware.

    SQLite has no timezone-aware type, so a value stored as UTC-aware comes back
    naive; Postgres returns it aware. Normalising here means callers see the same
    thing on every backend instead of discovering the difference at the point
    where a timestamp gets formatted.
    """
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def get_skill(session: Session, name: str) -> Skill | None:
    return session.get(Skill, name)


def get_or_create_skill(session: Session, name: str) -> tuple[Skill, bool]:
    skill = session.get(Skill, name)
    if skill is not None:
        return skill, False
    skill = Skill(name=name, created_at=now())
    session.add(skill)
    session.flush()
    return skill, True


def _with_files(statement):
    return statement.options(
        selectinload(SkillVersion.files).joinedload(VersionFile.blob)
    )


def latest_version(session: Session, name: str, *, with_files: bool = False) -> SkillVersion | None:
    statement = (
        select(SkillVersion)
        .where(SkillVersion.skill_name == name)
        .order_by(SkillVersion.version.desc())
        .limit(1)
    )
    if with_files:
        statement = _with_files(statement)
    return session.execute(statement).scalars().first()


def latest_version_number(session: Session, name: str) -> int | None:
    return session.execute(
        select(func.max(SkillVersion.version)).where(SkillVersion.skill_name == name)
    ).scalar_one_or_none()


def get_version(
    session: Session, name: str, version: int, *, with_files: bool = False
) -> SkillVersion | None:
    statement = select(SkillVersion).where(
        SkillVersion.skill_name == name, SkillVersion.version == version
    )
    if with_files:
        statement = _with_files(statement)
    return session.execute(statement).scalars().first()


def list_versions(session: Session, name: str, *, with_files: bool = False) -> list[SkillVersion]:
    statement = (
        select(SkillVersion)
        .where(SkillVersion.skill_name == name)
        .order_by(SkillVersion.version)
    )
    if with_files:
        statement = _with_files(statement)
    return list(session.execute(statement).scalars())


def latest_versions(session: Session) -> list[SkillVersion]:
    """The newest version of every skill -- the set search looks at."""
    newest = (
        select(SkillVersion.skill_name, func.max(SkillVersion.version).label("version"))
        .group_by(SkillVersion.skill_name)
        .subquery()
    )
    statement = (
        select(SkillVersion)
        .join(
            newest,
            (SkillVersion.skill_name == newest.c.skill_name)
            & (SkillVersion.version == newest.c.version),
        )
        .order_by(SkillVersion.skill_name)
    )
    return list(session.execute(statement).scalars())


def count_skills(session: Session) -> int:
    return session.execute(select(func.count()).select_from(Skill)).scalar_one()


def store_blob(session: Session, data: bytes, sha: str) -> None:
    """Insert a blob unless its content is already stored.

    Content addressing means an unchanged supporting file costs nothing on
    re-publish, and that two skills shipping the same template share bytes.
    """
    if session.get(Blob, sha) is None:
        session.add(Blob(sha256=sha, size=len(data), data=data))


def add_version(
    session: Session,
    *,
    name: str,
    version: int,
    description: str,
    body: str,
    content_digest: str,
    files: dict[str, str],
    published_at: datetime | None = None,
) -> SkillVersion:
    """Insert one immutable version row plus its file references."""
    record = SkillVersion(
        skill_name=name,
        version=version,
        description=description,
        body=body,
        content_digest=content_digest,
        published_at=published_at or now(),
    )
    session.add(record)
    session.flush()
    for path, sha in sorted(files.items()):
        session.add(VersionFile(version_id=record.id, path=path, blob_sha256=sha))
    session.flush()
    return record


def file_shas(version: SkillVersion) -> dict[str, str]:
    return {f.path: f.blob_sha256 for f in version.files}


def file_bytes(version: SkillVersion) -> dict[str, bytes]:
    return {f.path: f.blob.data for f in version.files}
