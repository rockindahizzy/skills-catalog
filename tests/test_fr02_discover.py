"""FR-02: Discover skills through an AI assistant.

Acceptance criteria:
  AC1 In natural language, a developer can find published skills matching a
      described need.
  AC2 Each result identifies the skill (at least name and description).
  AC3 When nothing matches, the assistant clearly says so.

The assistant-facing half of AC1/AC3 is covered in test_mcp_end_to_end.py; here
the ranking and the empty case are tested directly.
"""

from __future__ import annotations

from pathlib import Path

from skills_catalog.service import Catalog


def _publish_a_few(catalog: Catalog) -> None:
    catalog.publish(
        manifest=(
            "---\nname: release-note-draft\n"
            "description: Draft release notes from merged pull requests.\n---\n\n"
            "Group PRs by change type.\n"
        )
    )
    catalog.publish(
        manifest=(
            "---\nname: sql-review\n"
            "description: Review SQL migrations for locking and index problems.\n---\n\n"
            "Check for table rewrites.\n"
        )
    )
    catalog.publish(
        manifest=(
            "---\nname: incident-timeline\n"
            "description: Build an incident timeline from chat logs and alerts.\n---\n\n"
            "Order events by timestamp.\n"
        )
    )


def test_ac1_natural_language_query_finds_the_right_skill(catalog: Catalog) -> None:
    """The PRD's own worked example: 'is there a skill for writing release notes?'"""
    _publish_a_few(catalog)

    hits = catalog.search("is there a skill for writing release notes?")

    assert hits, "expected a match for the PRD's example query"
    assert hits[0].name == "release-note-draft"


def test_ac1_matches_on_the_body_too_not_just_the_description(catalog: Catalog) -> None:
    _publish_a_few(catalog)

    hits = catalog.search("table rewrites")

    assert [h.name for h in hits] == ["sql-review"]


def test_ac2_each_result_identifies_the_skill(catalog: Catalog) -> None:
    _publish_a_few(catalog)

    hit = catalog.search("incident timeline")[0]

    assert hit.name == "incident-timeline"
    assert hit.description == "Build an incident timeline from chat logs and alerts."
    assert hit.latest_version == 1


def test_ac3_nothing_matches_returns_empty_not_everything(catalog: Catalog) -> None:
    _publish_a_few(catalog)

    assert catalog.search("kubernetes helm chart values") == []


def test_ac3_empty_catalog_returns_no_hits(catalog: Catalog) -> None:
    assert catalog.search("anything at all") == []


def test_a_query_of_only_stopwords_does_not_match_everything(catalog: Catalog) -> None:
    """Guards the stopword filter against the degenerate case of removing every term."""
    _publish_a_few(catalog)

    assert catalog.search("the a of is") == []


def test_search_ranks_name_matches_above_incidental_body_matches(catalog: Catalog) -> None:
    catalog.publish(
        manifest=(
            "---\nname: changelog\ndescription: Maintain the changelog file.\n---\n\n"
            "Keep entries terse.\n"
        )
    )
    catalog.publish(
        manifest=(
            "---\nname: pr-triage\ndescription: Triage incoming pull requests.\n---\n\n"
            "Mention the changelog if the PR needs one.\n"
        )
    )

    hits = catalog.search("changelog")

    assert [h.name for h in hits] == ["changelog", "pr-triage"]
    assert hits[0].score > hits[1].score


def test_search_only_looks_at_the_latest_version(catalog: Catalog, tmp_path: Path) -> None:
    """A term removed in a later version should stop matching."""
    catalog.publish(
        manifest=(
            "---\nname: drifty\ndescription: First description mentioning sasquatch.\n---\n\nbody\n"
        )
    )
    assert catalog.search("sasquatch")

    catalog.publish(
        manifest="---\nname: drifty\ndescription: Rewritten with no cryptids.\n---\n\nbody\n"
    )

    assert catalog.search("sasquatch") == []


def test_short_terms_match_whole_words_not_fragments(catalog: Catalog) -> None:
    """'ci' is inside 'incident' and 'pr' is inside 'problems'; neither is a match."""
    _publish_a_few(catalog)

    assert catalog.search("ci") == []
    # "Group PRs by change type." is a real mention; "problems" is not.
    assert [h.name for h in catalog.search("pr")] == ["release-note-draft"]


def test_inflected_words_find_the_skill(catalog: Catalog) -> None:
    _publish_a_few(catalog)

    assert catalog.search("incidents")[0].name == "incident-timeline"
    assert catalog.search("reviewing a migration")[0].name == "sql-review"
    assert catalog.search("drafted releases")[0].name == "release-note-draft"


def test_a_plural_ending_in_ies_matches_its_singular_both_ways(catalog: Catalog) -> None:
    """The stem of 'queries' is not a substring of it, which the SQL prefilter must survive."""
    catalog.publish(
        manifest="---\nname: slow-log\ndescription: Explain slow queries.\n---\n\nbody\n"
    )
    catalog.publish(
        manifest="---\nname: plan-reader\ndescription: Read a query plan.\n---\n\nbody\n"
    )

    assert {h.name for h in catalog.search("query")} == {"slow-log", "plan-reader"}
    assert {h.name for h in catalog.search("queries")} == {"slow-log", "plan-reader"}


def test_one_incidental_body_word_is_not_a_match(catalog: Catalog) -> None:
    """A long query that touches a skill only through one word of its body."""
    _publish_a_few(catalog)

    # "table" is in sql-review's body; nothing else in the query is anywhere.
    assert catalog.search("kubernetes helm chart table") == []
    # The same word still counts when the name or description backs it up.
    assert catalog.search("kubernetes sql table")[0].name == "sql-review"


def test_a_skill_named_after_a_common_verb_can_still_be_found(catalog: Catalog) -> None:
    """'writing', 'get' and 'how' describe skills, so they must not be stopwords."""
    _publish_a_few(catalog)
    catalog.publish(
        manifest=(
            "---\nname: writing-style\n"
            "description: Edit prose to match the team style.\n---\n\nbody\n"
        )
    )
    catalog.publish(
        manifest="---\nname: get-started\ndescription: Onboard a new developer.\n---\n\nbody\n"
    )

    assert [h.name for h in catalog.search("writing")] == ["writing-style"]
    assert catalog.search("how do I get started")[0].name == "get-started"
    # The PRD's example still lands on the right skill with "writing" searchable.
    assert catalog.search("is there a skill for writing release notes?")[0].name == (
        "release-note-draft"
    )


class RecordingIndex:
    """A SearchIndex implementation that is not the default one.

    Used to check that the service routes both questions through whatever index
    it was given, with no feature detection and no fallback to its own queries.
    """

    def __init__(self) -> None:
        self.searched: list[tuple[str, int]] = []
        self.listed: list[int] = []

    def search(self, session, query: str, limit: int = 10):
        self.searched.append((query, limit))
        return []

    def list_all(self, session, limit: int = 50):
        self.listed.append(limit)
        return []


def test_search_and_list_both_route_through_the_injected_index(db_url: str) -> None:
    index = RecordingIndex()

    with Catalog.open(db_url, search_index=index) as catalog:
        catalog.publish(
            manifest="---\nname: ignored\ndescription: Never searched directly.\n---\n\nbody\n"
        )
        assert catalog.search("anything", limit=3) == []
        assert catalog.list_skills(limit=7) == []

    assert index.searched == [("anything", 3)]
    assert index.listed == [7]


def test_the_default_index_satisfies_the_whole_protocol(db_url: str) -> None:
    """A stricter check than duck typing: both methods, callable, correct shape."""
    from skills_catalog.search import LikeSearchIndex, SearchIndex

    index: SearchIndex = LikeSearchIndex()

    with Catalog.open(db_url, search_index=index) as catalog:
        catalog.publish(
            manifest="---\nname: real\ndescription: A genuinely published skill.\n---\n\nbody\n"
        )

        assert [hit.name for hit in catalog.search("genuinely")] == ["real"]
        assert [hit.name for hit in catalog.list_skills()] == ["real"]
