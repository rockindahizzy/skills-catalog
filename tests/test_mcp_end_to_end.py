"""The assistant-mediated path, end to end.

PRD section 7 lists "Assistant-mediated access" as a non-functional requirement
and gives the measurement method as "exercise discover/retrieve via an AI
assistant". The rest of the suite calls the service layer directly, which would
leave that requirement untested.

This module launches the real server as a subprocess over stdio and speaks MCP
to it through the official client, standing in for Developer 2's assistant.
Nothing is mocked, so these tests fail if the tool schemas, the transport wiring
or the entry point are broken.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

TIMEOUT = 60

EXPECTED_TOOLS = {
    "search_skills",
    "list_skills",
    "get_skill",
    "list_skill_versions",
    "diff_skill_versions",
    "install_skill",
    "publish_skill",
}


class AssistantSession:
    """A minimal stand-in for Developer 2's AI assistant."""

    def __init__(self, db_url: str) -> None:
        self._params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "skills_catalog.cli", "serve"],
            env={**os.environ, "SKILLS_CATALOG_DB_URL": db_url},
        )

    async def _run(self, body):
        async with stdio_client(self._params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                return await body(session)

    def tools(self) -> set[str]:
        async def body(session: ClientSession):
            listing = await session.list_tools()
            return {tool.name for tool in listing.tools}

        return self.call_sync(body)

    def call(self, name: str, arguments: dict | None = None) -> str:
        async def body(session: ClientSession):
            result = await session.call_tool(name, arguments or {})
            return "\n".join(
                block.text for block in result.content if getattr(block, "text", None)
            )

        return self.call_sync(body)

    def call_sync(self, body):
        return asyncio.run(asyncio.wait_for(self._run(body), timeout=TIMEOUT))


@pytest.fixture
def assistant(db_url: str) -> AssistantSession:
    return AssistantSession(db_url)


@pytest.fixture
def published(assistant: AssistantSession, skill_dir: Path) -> AssistantSession:
    """UC-01 performed through the server, so later tests start from a real publish."""
    output = assistant.call("publish_skill", {"source_dir": str(skill_dir)})
    assert "Published release-note-draft v1" in output
    return assistant


def test_server_starts_and_advertises_its_tools(assistant: AssistantSession) -> None:
    """If this fails, no assistant can use the catalog at all."""
    assert EXPECTED_TOOLS <= assistant.tools()


def test_uc02_assistant_discovers_a_skill_in_natural_language(
    published: AssistantSession,
) -> None:
    """UC-02, using the PRD's own example phrasing."""
    output = published.call(
        "search_skills", {"query": "is there a skill for writing release notes?"}
    )

    assert "release-note-draft" in output
    assert "Draft release notes" in output  # AC2: name *and* description


def test_uc02_exception_assistant_is_told_clearly_when_nothing_matches(
    published: AssistantSession,
) -> None:
    """UC-02 exception: "Nothing matches: the assistant clearly says so."."""
    output = published.call("search_skills", {"query": "provision kubernetes helm charts"})

    assert output.startswith("No skills")
    # A small catalog is listed for the assistant to judge by description, but
    # it must be unmistakably labelled as not being a match.
    assert "NOT search results" in output
    assert output.index("NOT search results") < output.index("release-note-draft")


def test_no_match_in_a_large_catalog_does_not_dump_it(
    assistant: AssistantSession, db_url: str
) -> None:
    """Past the inline limit the reply points at list_skills instead of listing."""
    from skills_catalog.mcp_server import INLINE_LISTING_MAX
    from skills_catalog.service import Catalog

    with Catalog.open(db_url) as catalog:
        for i in range(INLINE_LISTING_MAX + 1):
            catalog.publish(
                manifest=f"---\nname: filler-{i}\ndescription: Filler number {i}.\n---\n\nbody\n"
            )

    output = assistant.call("search_skills", {"query": "provision kubernetes helm charts"})

    assert output.startswith("No skills")
    assert "list_skills" in output
    assert "filler-" not in output


def test_uc03_assistant_retrieves_the_skill_complete(
    published: AssistantSession, skill_dir: Path
) -> None:
    """UC-03: "Developer 2 has the same skill Developer 1 published."."""
    output = published.call("get_skill", {"name": "release-note-draft"})

    manifest = (skill_dir / "SKILL.md").read_text()
    template = (skill_dir / "templates" / "release-note.md").read_text()
    assert manifest.strip() in output
    assert template.strip() in output
    assert "templates/release-note.md" in output


def test_uc03_exception_assistant_gets_a_clear_not_found(published: AssistantSession) -> None:
    """UC-03 exception: "The skill doesn't exist: a clear 'not found'."."""
    output = published.call("get_skill", {"name": "no-such-skill"})

    assert "No skill named 'no-such-skill'" in output


def test_assistant_installs_a_skill_ready_to_use(
    published: AssistantSession, skill_dir: Path, tmp_path: Path
) -> None:
    destination = tmp_path / "assistant-install"

    output = published.call(
        "install_skill", {"name": "release-note-draft", "destination": str(destination)}
    )

    assert "Installed release-note-draft v1" in output
    installed = destination / "release-note-draft"
    assert (installed / "SKILL.md").read_bytes() == (skill_dir / "SKILL.md").read_bytes()
    assert (installed / "templates" / "release-note.md").exists()


def test_uc04_assistant_publishes_a_new_version_and_sees_the_history(
    published: AssistantSession, skill_dir: Path
) -> None:
    """UC-04: a new version is stored, the previous one remains, history shows both."""
    manifest = skill_dir / "SKILL.md"
    manifest.write_text(manifest.read_text() + "\nAlso link the full changelog.\n")

    republish = published.call("publish_skill", {"source_dir": str(skill_dir)})
    assert "v2" in republish
    assert "v1 remains available" in republish

    history = published.call("list_skill_versions", {"name": "release-note-draft"})
    assert "v1" in history and "v2" in history
    assert "changed SKILL.md" in history

    diff = published.call("diff_skill_versions", {"name": "release-note-draft"})
    assert "from v1 to v2" in diff
    assert "+Also link the full changelog." in diff

    latest = published.call("get_skill", {"name": "release-note-draft"})
    assert "Version: 2" in latest
    earlier = published.call("get_skill", {"name": "release-note-draft", "version": 1})
    assert "Version: 1" in earlier
    assert "Also link the full changelog." not in earlier


def test_uc01_exception_assistant_relays_why_a_publish_was_rejected(
    assistant: AssistantSession,
) -> None:
    """UC-01 exception: rejected with an explanation, nothing partial stored."""
    output = assistant.call(
        "publish_skill", {"manifest": "---\nname: no-description\n---\n\nA body.\n"}
    )

    assert "Rejected" in output
    assert "description" in output
    assert "The catalog is empty" in assistant.call("list_skills")


def test_assistant_can_publish_without_a_shared_filesystem(assistant: AssistantSession) -> None:
    """The inline form: the assistant holds the content, not a path."""
    output = assistant.call(
        "publish_skill",
        {
            "manifest": (
                "---\nname: inline-publish\ndescription: Published with no shared disk.\n"
                "---\n\nThe body.\n"
            ),
            "files": {"templates/t.md": "# template\n"},
        },
    )

    assert "Published inline-publish v1 with 2 file(s)" in output
    assert "inline-publish" in assistant.call("search_skills", {"query": "shared disk"})
