"""Discovery (PRD FR-02), kept deliberately portable.

The obvious implementation on the default backend would be SQLite's FTS5. It is
not used, because full-text search is the one place where dialects diverge
hardest -- FTS5 on SQLite, ``tsvector`` on Postgres, ``MATCH`` on MySQL -- and
binding to one would undo the portability the rest of the package is built for.

So search sits behind a port. The implementation shipped here is dialect-free:
SQL narrows the candidate set with case-insensitive ``LIKE``, then ranking
happens in Python, where it is readable and testable. A dialect-specific index
can be dropped in later behind the same interface without the service layer
noticing; see DESIGN.md for when that becomes worth doing.
"""

from __future__ import annotations

import re
from typing import Protocol

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .models import SkillVersion
from .repository import as_utc, latest_versions
from .results import SearchHit

#: Field weights. A query term hitting the name is a stronger signal than the
#: same term buried in the instruction body.
WEIGHT_NAME = 3.0
WEIGHT_DESCRIPTION = 2.0
WEIGHT_BODY = 0.5

_TOKEN = re.compile(r"[A-Za-z0-9]+")
#: Words too common in this domain to discriminate between skills.
_STOPWORDS = frozenset(
    {"a", "an", "and", "are", "for", "is", "it", "me", "of", "or", "skill", "skills",
     "that", "the", "there", "to", "with", "writing", "write", "get", "any", "do", "i",
     "need", "something", "how"}
)


def tokenize(query: str) -> list[str]:
    """Lowercase alphanumeric terms, minus stopwords.

    Stopwords are dropped so that "is there a skill for writing release notes?"
    searches for "release notes" rather than matching every skill containing the
    word "the".

    A query consisting only of stopwords yields no terms, and the caller then
    reports no match. That is deliberate: falling back to searching for the
    stopwords themselves would match every skill in the catalog, and reporting
    false matches to an assistant is worse than reporting none -- the assistant
    would relay them to a developer as real answers.
    """
    terms = [t.lower() for t in _TOKEN.findall(query)]
    return [t for t in terms if t not in _STOPWORDS]


class SearchIndex(Protocol):
    """The port. Implementations may use anything, including a separate engine."""

    def search(self, session: Session, query: str, limit: int = 10) -> list[SearchHit]:
        """Skills matching a described need, best first. Empty when nothing matches."""
        ...

    def list_all(self, session: Session, limit: int = 50) -> list[SearchHit]:
        """Every skill, newest first.

        Part of the port rather than an extra an implementation may happen to
        provide: "what is in the catalog?" is a question any index has to answer,
        and leaving it out meant the service layer had to feature-detect it.
        """
        ...


class LikeSearchIndex:
    """Portable substring search with weighted ranking.

    Honest about its limits: no stemming, no synonyms, no typo tolerance. It
    answers the PRD's own example query ("is there a skill for writing release
    notes?") correctly, and it behaves identically on every supported database.
    """

    def search(self, session: Session, query: str, limit: int = 10) -> list[SearchHit]:
        terms = tokenize(query)
        if not terms:
            return []

        conditions = []
        for term in terms:
            pattern = f"%{_escape_like(term)}%"
            conditions.append(SkillVersion.skill_name.ilike(pattern, escape="\\"))
            conditions.append(SkillVersion.description.ilike(pattern, escape="\\"))
            conditions.append(SkillVersion.body.ilike(pattern, escape="\\"))

        newest = (
            select(SkillVersion.skill_name, func.max(SkillVersion.version).label("version"))
            .group_by(SkillVersion.skill_name)
            .subquery()
        )
        candidates = list(
            session.execute(
                select(SkillVersion)
                .join(
                    newest,
                    (SkillVersion.skill_name == newest.c.skill_name)
                    & (SkillVersion.version == newest.c.version),
                )
                .where(or_(*conditions))
            ).scalars()
        )

        hits = []
        for candidate in candidates:
            score = _score(candidate, terms)
            if score <= 0:
                continue
            hits.append(
                SearchHit(
                    name=candidate.skill_name,
                    description=candidate.description,
                    latest_version=candidate.version,
                    published_at=as_utc(candidate.published_at),
                    score=round(score, 4),
                )
            )

        # Highest score first; ties broken by most recently published, then name,
        # so results are stable across runs.
        hits.sort(key=lambda h: (-h.score, -h.published_at.timestamp(), h.name))
        return hits[:limit]

    def list_all(self, session: Session, limit: int = 50) -> list[SearchHit]:
        """Every skill, newest first. Needs no query, so no ranking is applied."""
        versions = latest_versions(session)
        hits = [
            SearchHit(
                name=v.skill_name,
                description=v.description,
                latest_version=v.version,
                published_at=as_utc(v.published_at),
                score=0.0,
            )
            for v in versions
        ]
        hits.sort(key=lambda h: (-h.published_at.timestamp(), h.name))
        return hits[:limit]


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _score(version: SkillVersion, terms: list[str]) -> float:
    name = version.skill_name.lower()
    description = version.description.lower()
    body = version.body.lower()

    score = 0.0
    for term in terms:
        if term in name:
            score += WEIGHT_NAME
        if term in description:
            score += WEIGHT_DESCRIPTION
        if term in body:
            score += WEIGHT_BODY

    # Reward covering more of what was asked: a skill matching every term should
    # outrank one that matches a single term many times over.
    matched = sum(1 for term in terms if term in name or term in description or term in body)
    if matched:
        score *= 1.0 + (matched - 1) * 0.5
    # An exact name match is as unambiguous as it gets.
    if " ".join(terms) == name or "-".join(terms) == name:
        score += 10.0
    return score
