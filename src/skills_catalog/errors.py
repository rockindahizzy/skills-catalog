"""Domain errors.

These are deliberately plain exceptions carrying human-readable messages: the
MCP adapter turns them into text an assistant can relay to a developer verbatim,
so the message *is* the user interface.
"""

from __future__ import annotations


class CatalogError(Exception):
    """Base class for every error the catalog raises on purpose."""


class ValidationError(CatalogError):
    """A skill was rejected before anything was stored.

    PRD FR-01 AC3: a skill missing a name, description, or body is rejected with
    an explanation and nothing partial is stored. ``field`` names the offending
    part so the explanation can be specific.
    """

    def __init__(self, message: str, *, field: str | None = None) -> None:
        super().__init__(message)
        self.field = field


class SkillNotFound(CatalogError):
    """No skill with that name has been published (PRD FR-03 AC3)."""

    def __init__(self, name: str) -> None:
        super().__init__(f"No skill named {name!r} has been published to the catalog.")
        self.name = name


class VersionNotFound(CatalogError):
    """The skill exists, but not at the requested version."""

    def __init__(self, name: str, version: int, available: list[int]) -> None:
        super().__init__(
            f"Skill {name!r} has no version {version}. "
            f"Available versions: {', '.join(str(v) for v in available)}."
        )
        self.name = name
        self.version = version
        self.available = available


class PublishConflict(CatalogError):
    """Concurrent publishes kept taking the version number this one computed.

    Version numbers are read-then-incremented, so two publishes of the same
    skill can compute the same next number. The unique constraint on
    ``(skill_name, version)`` means the database rejects the loser rather than
    letting the history fork, and the loser retries. This is raised only when
    every retry lost, which in practice means sustained contention on one skill
    rather than an ordinary collision.
    """

    def __init__(self, name: str, attempts: int) -> None:
        super().__init__(
            f"Could not publish {name!r}: another publish took the next version number on "
            f"each of {attempts} attempts. Nothing was stored. Try again."
        )
        self.name = name
        self.attempts = attempts


class IntegrityError(CatalogError):
    """Stored content does not match the digest recorded when it was published.

    PRD NFR-Consistency promises "no silent loss or alteration". Verifying the
    digest on the way out is what makes that non-silent: we would rather fail
    loudly than hand a developer a skill that drifted in storage.
    """
