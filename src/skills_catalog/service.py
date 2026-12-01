"""The use cases, and the only class the adapters talk to.

This layer knows nothing about MCP. PRD section 9 assumes an AI assistant is the
primary access path but notes that "if that isn't available, the access model
changes", so the CLI and the MCP server are both thin adapters over the methods
below.
"""

from __future__ import annotations

import difflib
from collections.abc import Mapping
from pathlib import Path
from types import TracebackType

from sqlalchemy import Engine
from sqlalchemy.exc import IntegrityError as DatabaseIntegrityError

from . import repository as repo
from .db import create_db_engine, create_session_factory, ensure_schema, session_scope
from .digest import digest_files
from .errors import (
    IntegrityError,
    PublishConflict,
    SkillNotFound,
    ValidationError,
    VersionNotFound,
)
from .manifest import (
    MANIFEST_PATH,
    Manifest,
    parse_manifest,
    read_skill_directory,
    validate_relative_path,
)
from .results import (
    ChangeSummary,
    InstallResult,
    PublishResult,
    SearchHit,
    SkillPayload,
    VersionDiff,
    VersionInfo,
)
from .search import LikeSearchIndex, SearchIndex

#: How many times a publish retries when a concurrent publish takes the version
#: number it computed. Publishing is a manual act, so contention on a single
#: skill name should be rare and a small bound is enough.
PUBLISH_ATTEMPTS = 5


class Catalog:
    """The shared store developers publish to and retrieve from."""

    def __init__(
        self,
        engine: Engine,
        *,
        search_index: SearchIndex | None = None,
        migrate: bool = True,
    ) -> None:
        self._engine = engine
        if migrate:
            ensure_schema(engine)
        self._sessions = create_session_factory(engine)
        self._search_index = search_index or LikeSearchIndex()

    @classmethod
    def open(
        cls,
        url: str | None = None,
        *,
        search_index: SearchIndex | None = None,
        migrate: bool = True,
    ) -> "Catalog":
        """Open a catalog at a database URL (default: ``SKILLS_CATALOG_DB_URL``)."""
        return cls(create_db_engine(url), search_index=search_index, migrate=migrate)

    @property
    def engine(self) -> Engine:
        return self._engine

    def close(self) -> None:
        self._engine.dispose()

    def __enter__(self) -> "Catalog":
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    # ---------------------------------------------------------------- publish

    def publish(
        self,
        source_dir: str | Path | None = None,
        *,
        manifest: str | None = None,
        files: Mapping[str, bytes] | None = None,
    ) -> PublishResult:
        """PRD FR-01 and FR-04: add a skill, or a new version of one.

        There are two input shapes, so the catalog is usable whether or not the
        caller shares a filesystem with the skill:

        * ``source_dir``: a directory containing ``SKILL.md``;
        * ``manifest`` plus optional ``files``: the manifest text inline, with
          supporting files as a ``{path: bytes}`` mapping.

        Validation happens before anything is written, and the write is a single
        transaction, so a rejected publish leaves the catalog exactly as it was
        (PRD UC-01 and UC-04 exceptions).
        """
        payload_files = self._collect(source_dir, manifest, files)
        try:
            manifest_text = payload_files[MANIFEST_PATH].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValidationError(
                f"{MANIFEST_PATH} is not valid UTF-8 text ({exc.reason} at byte {exc.start}).",
                field="frontmatter",
            ) from exc
        parsed = parse_manifest(manifest_text)
        shas, digest = digest_files(payload_files)

        # Version numbers are read-then-incremented, so two concurrent publishes
        # of the same skill can compute the same next number. The unique
        # constraint on (skill_name, version) makes the database reject the
        # loser, and each retry opens a fresh transaction that re-reads the
        # latest version and takes the next free number. Retrying also re-runs
        # the identical-content check, so losing to a concurrent publish of the
        # same bytes becomes a no-op.
        conflict: DatabaseIntegrityError | None = None
        for _ in range(PUBLISH_ATTEMPTS):
            try:
                return self._publish_once(parsed, payload_files, shas, digest)
            except DatabaseIntegrityError as exc:
                conflict = exc
        raise PublishConflict(parsed.name, PUBLISH_ATTEMPTS) from conflict

    def _publish_once(
        self,
        parsed: Manifest,
        payload_files: dict[str, bytes],
        shas: dict[str, str],
        digest: str,
    ) -> PublishResult:
        """One attempt at the insert, in its own transaction.

        Raises ``sqlalchemy.exc.IntegrityError`` if a concurrent publish took the
        version number this attempt computed; the caller retries.
        """
        with session_scope(self._sessions) as session:
            latest = repo.latest_version(session, parsed.name)

            # Re-publishing byte-identical content is a no-op, so retries and
            # idempotent automation do not inflate the history a developer has
            # to read. This compares against the latest version only: reverting
            # to an older version's content is a real publishing event and does
            # get a new version number.
            if latest is not None and latest.content_digest == digest:
                return PublishResult(
                    name=parsed.name,
                    version=latest.version,
                    content_digest=digest,
                    created=False,
                    file_count=len(payload_files),
                    previous_version=latest.version,
                )

            repo.get_or_create_skill(session, parsed.name)
            next_version = 1 if latest is None else latest.version + 1

            for path, data in payload_files.items():
                repo.store_blob(session, data, shas[path])

            repo.add_version(
                session,
                name=parsed.name,
                version=next_version,
                description=parsed.description,
                body=parsed.body,
                content_digest=digest,
                files=shas,
            )

            return PublishResult(
                name=parsed.name,
                version=next_version,
                content_digest=digest,
                created=True,
                file_count=len(payload_files),
                previous_version=latest.version if latest is not None else None,
            )

    def _collect(
        self,
        source_dir: str | Path | None,
        manifest: str | None,
        files: Mapping[str, bytes] | None,
    ) -> dict[str, bytes]:
        if source_dir is not None and manifest is not None:
            raise ValidationError(
                "Pass either a source directory or an inline manifest, not both.",
                field="source_dir",
            )

        if source_dir is not None:
            collected = read_skill_directory(Path(source_dir))
            if files:
                raise ValidationError(
                    "Supporting files come from the source directory; do not pass them "
                    "separately as well.",
                    field="files",
                )
            return collected

        if manifest is None:
            raise ValidationError(
                "Nothing to publish: provide a source directory or the manifest text.",
                field="source_dir",
            )

        collected = {MANIFEST_PATH: manifest.encode("utf-8")}
        for raw_path, data in (files or {}).items():
            path = validate_relative_path(raw_path)
            if path == MANIFEST_PATH:
                raise ValidationError(
                    f"{MANIFEST_PATH} is supplied as the manifest; do not also pass it as a "
                    "supporting file.",
                    field="files",
                )
            if not isinstance(data, bytes):
                raise ValidationError(
                    f"Supporting file {path!r} must be bytes, got {type(data).__name__}.",
                    field="files",
                )
            collected[path] = data
        return collected

    # ----------------------------------------------------------------- search

    def search(self, query: str, limit: int = 10) -> list[SearchHit]:
        """PRD FR-02: find published skills matching a described need."""
        with session_scope(self._sessions) as session:
            return self._search_index.search(session, query, limit)

    def list_skills(self, limit: int = 50) -> list[SearchHit]:
        """Everything in the catalog, newest first."""
        with session_scope(self._sessions) as session:
            return self._search_index.list_all(session, limit)

    def count(self) -> int:
        with session_scope(self._sessions) as session:
            return repo.count_skills(session)

    # -------------------------------------------------------------- retrieval

    def get(self, name: str, version: int | None = None) -> SkillPayload:
        """PRD FR-03: retrieve a skill, latest version unless one is named.

        The digest recorded at publish time is re-checked against the bytes
        being returned, so content that changed in storage raises an error.
        """
        with session_scope(self._sessions) as session:
            latest_number = repo.latest_version_number(session, name)
            if latest_number is None:
                raise SkillNotFound(name)

            if version is None:
                record = repo.latest_version(session, name, with_files=True)
            else:
                record = repo.get_version(session, name, version, with_files=True)
                if record is None:
                    available = [v.version for v in repo.list_versions(session, name)]
                    raise VersionNotFound(name, version, available)

            assert record is not None  # latest_number proved the skill exists
            payload_files = repo.file_bytes(record)
            _, recomputed = digest_files(payload_files)
            if recomputed != record.content_digest:
                raise IntegrityError(
                    f"Stored content for {name!r} version {record.version} does not match the "
                    f"digest recorded when it was published "
                    f"(expected {record.content_digest}, found {recomputed}). "
                    "Refusing to return a skill that may have been altered."
                )

            try:
                manifest_text = payload_files[MANIFEST_PATH].decode("utf-8")
            except (KeyError, UnicodeDecodeError) as exc:
                raise IntegrityError(
                    f"Stored {MANIFEST_PATH} for {name!r} version {record.version} is missing or "
                    f"not valid UTF-8: {exc}"
                ) from exc

            return SkillPayload(
                name=record.skill_name,
                version=record.version,
                description=record.description,
                body=record.body,
                manifest_text=manifest_text,
                files=payload_files,
                content_digest=record.content_digest,
                published_at=repo.as_utc(record.published_at),
                latest_version=latest_number,
            )

    def manifest(self, name: str, version: int | None = None) -> Manifest:
        """The parsed manifest, for callers that only need the metadata."""
        return parse_manifest(self.get(name, version).manifest_text)

    # ---------------------------------------------------------------- history

    def history(self, name: str) -> list[VersionInfo]:
        """PRD FR-04 AC2: a skill's version history, with what changed."""
        with session_scope(self._sessions) as session:
            versions = repo.list_versions(session, name, with_files=True)
            if not versions:
                raise SkillNotFound(name)

            entries: list[VersionInfo] = []
            previous: dict[str, str] | None = None
            for record in versions:
                current = repo.file_shas(record)
                entries.append(
                    VersionInfo(
                        version=record.version,
                        published_at=repo.as_utc(record.published_at),
                        content_digest=record.content_digest,
                        description=record.description,
                        file_count=len(current),
                        changes=None if previous is None else _diff(previous, current),
                    )
                )
                previous = current
            return entries

    def diff(
        self, name: str, from_version: int | None = None, to_version: int | None = None
    ) -> VersionDiff:
        """What changed in a skill's content between two versions.

        The history says which files changed. This says what changed inside
        them, which is what PRD Goal 2 means by the change being visible. With
        no versions named it compares the latest with the one before it.
        """
        newer = self.get(name, to_version)
        if from_version is None:
            if newer.version == 1:
                raise ValidationError(
                    f"Version 1 is the first version of {name!r}, so there is nothing "
                    "earlier to compare it with.",
                    field="from_version",
                )
            from_version = newer.version - 1
        if from_version == newer.version:
            raise ValidationError(
                f"Both sides of the comparison are version {from_version}.",
                field="from_version",
            )
        older = self.get(name, from_version)

        sections: list[str] = []
        for path in sorted(set(older.files) | set(newer.files)):
            before, after = older.files.get(path), newer.files.get(path)
            if before == after:
                continue
            old_label = f"{path} (v{older.version})" if before is not None else "/dev/null"
            new_label = f"{path} (v{newer.version})" if after is not None else "/dev/null"
            try:
                old_lines = (before or b"").decode("utf-8").splitlines()
                new_lines = (after or b"").decode("utf-8").splitlines()
            except UnicodeDecodeError:
                state = "added" if before is None else "removed" if after is None else "changed"
                sections.append(f"Binary file {path} {state}.")
                continue
            lines = list(
                difflib.unified_diff(old_lines, new_lines, old_label, new_label, lineterm="")
            )
            if lines:
                sections.append("\n".join(lines))
            elif before is None or after is None:
                state = "added" if before is None else "removed"
                sections.append(f"Empty file {path} {state}.")
            else:
                sections.append(f"{path} differs only in line endings or a trailing newline.")

        return VersionDiff(
            name=newer.name,
            from_version=older.version,
            to_version=newer.version,
            text="\n".join(sections),
        )

    # ---------------------------------------------------------------- install

    def install(
        self,
        name: str,
        destination: str | Path,
        version: int | None = None,
        *,
        overwrite: bool = False,
        into_subdirectory: bool = True,
    ) -> InstallResult:
        """Write a retrieved skill to disk, then verify what landed there.

        FR-03 asks for the skill "ready to use", so the developer ends up with a
        skill directory. The digest is recomputed from the files as written, so
        a truncated or mangled write is caught here.
        """
        payload = self.get(name, version)

        root = Path(destination).expanduser()
        target = (root / payload.name) if into_subdirectory else root
        target = target.resolve()

        if target.is_dir() and any(target.iterdir()) and not overwrite:
            raise ValidationError(
                f"{target} already exists and is not empty. Pass overwrite=True to replace "
                "its contents.",
                field="destination",
            )

        if target.exists() and not target.is_dir():
            raise ValidationError(
                f"{target} is a file, not a directory to install into.", field="destination"
            )

        target.mkdir(parents=True, exist_ok=True)

        # A directory named after the skill belongs to the skill, so files left
        # over from another version are removed: otherwise the result is a mix
        # of two versions that matches neither. A --flat install shares its
        # directory with whatever else is there, so nothing is deleted and the
        # leftovers are reported.
        leftovers = sorted(
            p.relative_to(target).as_posix()
            for p in target.rglob("*")
            if (p.is_file() or p.is_symlink())
            and p.relative_to(target).as_posix() not in payload.files
        )
        removed: list[str] = []
        if into_subdirectory:
            for path in leftovers:
                (target / path).unlink()
            for directory in sorted((p for p in target.rglob("*") if p.is_dir()), reverse=True):
                if not any(directory.iterdir()):
                    directory.rmdir()
            removed, leftovers = leftovers, []

        written: list[str] = []
        for path, data in sorted(payload.files.items()):
            file_path = (target / path).resolve()
            # Defence in depth: paths are validated at publish time, but a write
            # that escapes the destination is severe enough to check twice.
            if not file_path.is_relative_to(target):
                raise IntegrityError(
                    f"Stored path {path!r} would write outside {target}. Refusing."
                )
            file_path.parent.mkdir(parents=True, exist_ok=True)
            file_path.write_bytes(data)
            written.append(path)

        # A skill-named directory is re-read whole, so the check covers extra
        # files as well as the ones just written.
        if into_subdirectory:
            on_disk = {
                p.relative_to(target).as_posix(): p.read_bytes()
                for p in target.rglob("*")
                if p.is_file()
            }
        else:
            on_disk = {path: (target / path).read_bytes() for path in written}
        _, recomputed = digest_files(on_disk)
        if recomputed != payload.content_digest:
            raise IntegrityError(
                f"Wrote {name!r} version {payload.version} to {target} but the files on disk "
                f"hash to {recomputed}, not the published {payload.content_digest}."
            )

        return InstallResult(
            name=payload.name,
            version=payload.version,
            destination=str(target),
            files=written,
            content_digest=payload.content_digest,
            removed=removed,
            unrelated=leftovers,
        )


def _diff(previous: Mapping[str, str], current: Mapping[str, str]) -> ChangeSummary:
    return ChangeSummary(
        added=sorted(set(current) - set(previous)),
        changed=sorted(p for p in set(current) & set(previous) if current[p] != previous[p]),
        removed=sorted(set(previous) - set(current)),
    )
