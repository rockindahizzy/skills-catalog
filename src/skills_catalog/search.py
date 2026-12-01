"""Discovery (PRD FR-02), kept portable across databases.

SQLite's FTS5 is not used. Full-text search differs on every database (FTS5 on
SQLite, ``tsvector`` on Postgres, ``MATCH`` on MySQL), and binding to one would
undo the portability the rest of the package is built for.

Search sits behind the ``SearchIndex`` interface. The implementation here is
dialect-free: SQL narrows the candidate set with case-insensitive ``LIKE``, then
matching and ranking happen in Python on whole stemmed words. A dialect-specific
index can replace it later behind the same interface.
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

#: A skill matched only in its instruction body must cover more than this share
#: of the query's terms. One incidental word in a long body is not a match, and
#: an assistant would relay it to a developer as if it were.
MIN_BODY_ONLY_COVERAGE = 0.5

_TOKEN = re.compile(r"[A-Za-z0-9]+")
_VOWEL = re.compile(r"[aeiouy]")
#: Words that say nothing about which skill is wanted: function words, plus
#: "skill" itself, which every query in this domain contains. Words that could
#: describe or name a skill ("writing", "get", "how") are left out, because a
#: stopword can never match and listing one would make skills named after it
#: unfindable.
_STOPWORDS = frozenset(
    {"a", "an", "and", "are", "for", "is", "it", "me", "of", "or", "skill", "skills",
     "that", "the", "there", "to", "with", "any", "do", "i", "something"}
)


def stem(word: str) -> str:
    """Reduce a lowercase word to a crude root so inflections compare equal.

    "incidents" and "incident", "reviewing" and "review", "merged" and "merge"
    all meet at one stem. The stems are not words ("release" becomes "releas")
    and are never shown; all that matters is that the query and the skill text
    go through the same function. It handles plurals, -ing, -ed, a trailing e
    and a doubled final letter, which is much less than a full Porter stemmer.
    """
    if word.endswith("ies") and len(word) > 4:
        word = word[:-3] + "y"
    elif word.endswith(("sses", "shes", "ches", "xes", "zes")):
        word = word[:-2]
    elif word.endswith("s") and not word.endswith(("ss", "us", "is")) and len(word) > 2:
        word = word[:-1]

    for suffix in ("ing", "ed"):
        root = word[: -len(suffix)]
        if word.endswith(suffix) and len(root) >= 3 and _VOWEL.search(root):
            word = root
            break

    if word.endswith("e") and len(word) >= 5:
        word = word[:-1]
    if len(word) > 3 and word[-1] == word[-2]:
        word = word[:-1]
    return word


def _mentions(text: str, term: str) -> bool:
    """Whether lowercase ``text`` contains a whole word that stems to ``term``.

    Stemming every word of every candidate's body on every query would do far
    more work, so the regex engine finds only the words that start with the
    term's fragment, and just those few are stemmed and compared.
    """
    pattern = rf"(?<![a-z0-9]){re.escape(_like_fragment(term))}[a-z0-9]*"
    return any(stem(m.group()) == term for m in re.finditer(pattern, text))


def tokenize(query: str) -> list[str]:
    """Stemmed query terms, minus stopwords, each listed once.

    Stopwords are dropped so that "is there a skill for writing release notes?"
    searches for "writing release notes" and does not match every skill
    containing the word "the".

    A query consisting only of stopwords yields no terms, and the caller then
    reports no match. Searching for the stopwords themselves would match every
    skill in the catalog, and the assistant would relay those to a developer as
    real answers.
    """
    words = [t.lower() for t in _TOKEN.findall(query)]
    return list(dict.fromkeys(stem(w) for w in words if w not in _STOPWORDS))


class SearchIndex(Protocol):
    """The search interface. Implementations may use anything, including a
    separate engine.
    """

    def search(self, session: Session, query: str, limit: int = 10) -> list[SearchHit]:
        """Skills matching a described need, best first. Empty when nothing matches."""
        ...

    def list_all(self, session: Session, limit: int = 50) -> list[SearchHit]:
        """Every skill, newest first.

        Part of the interface because "what is in the catalog?" is a question
        any index has to answer.
        """
        ...


class LikeSearchIndex:
    """Portable whole-word search with weighted ranking.

    Query terms match whole words after light stemming, so "ci" does not match
    "incident" but "incidents" does. There are no synonyms and no typo
    tolerance. It answers the PRD's example query ("is there a skill for writing
    release notes?") and behaves identically on every supported database.
    """

    def search(self, session: Session, query: str, limit: int = 10) -> list[SearchHit]:
        terms = tokenize(query)
        if not terms:
            return []

        conditions = []
        for term in terms:
            pattern = f"%{_escape_like(_like_fragment(term))}%"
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
            score = _score(candidate, terms, query)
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


def _like_fragment(term: str) -> str:
    """The substring every word sharing this stem is guaranteed to contain.

    A stem is a prefix of the words it came from, except that "queries" stems to
    "query", so a trailing y is dropped. Looking for this fragment (with
    ``LIKE`` in SQL, or at the start of a word in ``_mentions``) never excludes
    a real match. It can over-select, and comparing stems sorts that out.
    """
    return term[:-1] if term.endswith("y") and len(term) > 3 else term


def _score(version: SkillVersion, terms: list[str], query: str) -> float:
    """Score one candidate, or 0.0 when it is not a credible match."""
    name = version.skill_name.lower()
    description = version.description.lower()
    body = version.body.lower()

    score = 0.0
    matched = 0
    strong = False  # a hit in the name or description, not just the body
    for term in terms:
        in_name = _mentions(name, term)
        in_description = _mentions(description, term)
        in_body = _mentions(body, term)
        if in_name:
            score += WEIGHT_NAME
        if in_description:
            score += WEIGHT_DESCRIPTION
        if in_body:
            score += WEIGHT_BODY
        matched += in_name or in_description or in_body
        strong = strong or in_name or in_description

    if not matched:
        return 0.0
    if not strong and matched / len(terms) <= MIN_BODY_ONLY_COVERAGE:
        return 0.0

    # Reward covering more of what was asked: a skill matching every term should
    # outrank one that matches a single term many times over.
    score *= 1.0 + (matched - 1) * 0.5
    # The query spelling out the skill's name is as unambiguous as it gets.
    # Compared on raw words, so stopwords and stemming cannot hide a name.
    if _TOKEN.findall(query.lower()) == _TOKEN.findall(version.skill_name.lower()):
        score += 10.0
    return score
