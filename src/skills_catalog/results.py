"""Return types for the use cases.

These exist so the adapters (MCP server, CLI) depend on plain data rather than
on ORM objects bound to a live session. Keeping ORM instances out of the
adapters is what allows the storage layer to change -- including the database
itself -- without touching the assistant-facing surface.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass(frozen=True, slots=True)
class SearchHit:
    """One result of PRD FR-02: enough to identify a skill without fetching it."""

    name: str
    description: str
    latest_version: int
    published_at: datetime
    score: float


@dataclass(frozen=True, slots=True)
class SkillPayload:
    """A complete skill at one version (PRD FR-03).

    ``files`` holds every stored file including ``SKILL.md``, exactly as
    published, so writing them out reproduces the original directory.
    """

    name: str
    version: int
    description: str
    body: str
    manifest_text: str
    files: dict[str, bytes]
    content_digest: str
    published_at: datetime
    latest_version: int

    @property
    def is_latest(self) -> bool:
        return self.version == self.latest_version


@dataclass(frozen=True, slots=True)
class ChangeSummary:
    """What changed between a version and its predecessor.

    PRD Goal 2 wants the change to be *visible*, not merely for old rows to
    survive, so history reports this rather than only timestamps.
    """

    added: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not (self.added or self.changed or self.removed)

    def describe(self) -> str:
        if self.is_empty:
            return "no file changes"
        parts = []
        for label, paths in (("added", self.added), ("changed", self.changed), ("removed", self.removed)):
            if paths:
                parts.append(f"{label} {', '.join(paths)}")
        return "; ".join(parts)


@dataclass(frozen=True, slots=True)
class VersionInfo:
    """One entry of a skill's version history (PRD FR-04 AC2)."""

    version: int
    published_at: datetime
    content_digest: str
    description: str
    file_count: int
    changes: ChangeSummary | None


@dataclass(frozen=True, slots=True)
class PublishResult:
    """Outcome of PRD FR-01 / FR-04.

    ``created`` is False when the published content was byte-identical to the
    current version, in which case no new version was recorded -- see
    DESIGN.md on why re-publishing unchanged content is idempotent.
    """

    name: str
    version: int
    content_digest: str
    created: bool
    file_count: int
    previous_version: int | None = None


@dataclass(frozen=True, slots=True)
class InstallResult:
    """Outcome of writing a retrieved skill to disk."""

    name: str
    version: int
    destination: str
    files: list[str]
    content_digest: str
