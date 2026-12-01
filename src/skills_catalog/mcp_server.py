"""The MCP server: how a developer's AI assistant reaches the catalog.

PRD decision D1 makes an AI assistant the access path, and the dependency table
leaves the mechanism to the builder. MCP is used because assistants already
speak it, so registering this server is the only setup needed.

This module holds no logic. Every function below is a signature, an error
translation, and some formatting over ``skills_catalog.service.Catalog``. PRD
section 9 warns that if assistant access "isn't available, the access model
changes", so the catalog itself does not depend on MCP.

Tool results are formatted text, since the consumer is an assistant relaying to
a human. A "not found" has to read as a sentence the assistant can repeat (FR-02
AC3, FR-03 AC3).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

from .errors import CatalogError, PublishConflict
from .results import SkillPayload
from .service import Catalog

INSTRUCTIONS = """\
A shared catalog of reusable AI-assistant skills published by this team.

Use it when the user asks whether a skill exists for some task, asks you to
fetch or install a named skill, asks what skills are available, or asks you to
publish or update one.

Prefer `search_skills` to guessing a name. Use `install_skill` when the user
wants the skill on disk ready to use; use `get_skill` when they only want to read
it. Retrieval returns the latest version unless an earlier one is named, and
`list_skill_versions` shows the history. Use `diff_skill_versions` when the user
asks what changed in a skill.
"""

#: Text files are inlined in `get_skill` results up to this size. Beyond it the
#: assistant is told to use `install_skill`, so a large file does not crowd out
#: the conversation.
INLINE_LIMIT = 20_000


#: Up to this many skills, a search with no match also returns the whole
#: catalog so the assistant can judge the descriptions itself. Past it the
#: listing costs more context than it is worth, and the assistant is pointed at
#: list_skills instead.
INLINE_LISTING_MAX = 25


def create_server(catalog: Catalog | None = None) -> MCPServer:
    """Build the server. The catalog is injected so tests can supply their own."""
    owned = catalog is None
    cat = catalog or Catalog.open()

    server = MCPServer(
        name="skills-catalog",
        version="0.1.0",
        instructions=INSTRUCTIONS,
    )
    server._skills_catalog = cat  # type: ignore[attr-defined]  # for teardown in tests
    server._owns_catalog = owned  # type: ignore[attr-defined]

    read_only = ToolAnnotations(read_only_hint=True, open_world_hint=False)
    writes = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)

    @server.tool(
        description=(
            "Search the skills catalog for published skills matching a described need. "
            "Matching is on words, not meaning: a skill is found only if its name, "
            "description or instructions contain a word from the query. So pass the "
            "key words of the need plus likely synonyms (for an outage: 'incident "
            "outage postmortem downtime') rather than a full sentence. "
            "Use this before concluding that no skill exists."
        ),
        annotations=read_only,
    )
    def search_skills(
        query: Annotated[
            str,
            Field(description="Key words for what the user needs, with likely synonyms."),
        ],
        limit: Annotated[int, Field(description="Maximum results.", ge=1, le=50)] = 10,
    ) -> str:
        try:
            hits = cat.search(query, limit)
        except CatalogError as exc:
            return f"Search failed: {exc}"

        if not hits:
            # FR-02 AC3: when nothing matches, say so unambiguously, and say what
            # would help, so the assistant does not improvise a skill that exists
            # under a different name.
            total = cat.count()
            if total == 0:
                return (
                    f"No skills match {query!r}. The catalog is empty -- nothing has been "
                    "published yet."
                )
            if total > INLINE_LISTING_MAX:
                return (
                    f"No skills in the catalog match the words in {query!r}. "
                    f"There are {total} published skill(s). Before telling the user "
                    "nothing exists, retry with synonyms, or call list_skills and read "
                    "the descriptions for one that meets the need under different wording."
                )
            # Word matching cannot tell that "outage" means "incident", but the
            # assistant reading the descriptions can. While the catalog is small
            # enough to show whole, show it. The reply still opens by saying
            # nothing matched, and labels the listing as not being results, so
            # that an unrelated skill is not relayed to the developer as a find.
            lines = [
                f"No skills in the catalog match the words in {query!r}.",
                "",
                f"For reference, these are all {total} published skill(s). They are NOT "
                "search results. If one clearly meets the need under different wording, "
                "offer it and say it was not a direct match. Otherwise tell the user "
                "that no skill matches.",
                "",
            ]
            for hit in cat.list_skills(INLINE_LISTING_MAX):
                lines.append(f"- {hit.name} (v{hit.latest_version}) -- {hit.description}")
            return "\n".join(lines)

        lines = [f"{len(hits)} skill(s) match {query!r}:", ""]
        for hit in hits:
            lines.append(f"- {hit.name} (v{hit.latest_version}) -- {hit.description}")
        lines.append("")
        lines.append("Use get_skill to read one, or install_skill to write it to disk.")
        return "\n".join(lines)

    @server.tool(
        description="List every skill in the catalog, most recently published first.",
        annotations=read_only,
    )
    def list_skills(
        limit: Annotated[int, Field(description="Maximum results.", ge=1, le=200)] = 50,
    ) -> str:
        hits = cat.list_skills(limit)
        if not hits:
            return "The catalog is empty -- no skills have been published yet."
        lines = [f"{len(hits)} skill(s) in the catalog:", ""]
        for hit in hits:
            lines.append(f"- {hit.name} (v{hit.latest_version}) -- {hit.description}")
        return "\n".join(lines)

    @server.tool(
        description=(
            "Retrieve a published skill by name, complete and unchanged. Returns the latest "
            "version unless a version number is given."
        ),
        annotations=read_only,
    )
    def get_skill(
        name: Annotated[str, Field(description="The skill's name, e.g. 'release-note-draft'.")],
        version: Annotated[
            int | None, Field(description="An earlier version number; omit for the latest.")
        ] = None,
    ) -> str:
        try:
            payload = cat.get(name, version)
        except CatalogError as exc:
            return str(exc)
        return _render_skill(payload)

    @server.tool(
        description=(
            "Show a skill's version history: when each version was published and what changed."
        ),
        annotations=read_only,
    )
    def list_skill_versions(
        name: Annotated[str, Field(description="The skill's name.")],
    ) -> str:
        try:
            entries = cat.history(name)
        except CatalogError as exc:
            return str(exc)

        lines = [f"Skill {name!r} has {len(entries)} version(s), oldest first:", ""]
        for entry in entries:
            change = "initial version" if entry.changes is None else entry.changes.describe()
            lines.append(
                f"- v{entry.version}  {entry.published_at:%Y-%m-%d %H:%M:%S %Z}  "
                f"{entry.file_count} file(s)  digest {entry.content_digest[:12]}  ({change})"
            )
        lines.append("")
        lines.append(
            f"get_skill returns v{entries[-1].version} by default; pass version=N for an earlier one."
        )
        if len(entries) > 1:
            lines.append("Use diff_skill_versions to see what changed inside the files.")
        return "\n".join(lines)

    @server.tool(
        description=(
            "Show what changed in a skill's content between two versions, as a unified "
            "diff. With no versions given it compares the latest with the one before it."
        ),
        annotations=read_only,
    )
    def diff_skill_versions(
        name: Annotated[str, Field(description="The skill's name.")],
        from_version: Annotated[
            int | None,
            Field(description="The earlier version; omit for the one before to_version."),
        ] = None,
        to_version: Annotated[
            int | None, Field(description="The later version; omit for the latest.")
        ] = None,
    ) -> str:
        try:
            result = cat.diff(name, from_version, to_version)
        except CatalogError as exc:
            return str(exc)
        header = f"Changes in {result.name} from v{result.from_version} to v{result.to_version}:"
        if not result.text:
            return f"{header} none, the two versions have identical content."
        text = result.text
        if len(text) > INLINE_LIMIT:
            text = (
                text[:INLINE_LIMIT]
                + f"\n... diff truncated at {INLINE_LIMIT} characters; use get_skill on each "
                "version for the rest."
            )
        return f"{header}\n\n{text}"

    @server.tool(
        description=(
            "Write a published skill to a directory on disk so it is ready to use. Creates a "
            "subdirectory named after the skill and verifies what was written."
        ),
        annotations=writes,
    )
    def install_skill(
        name: Annotated[str, Field(description="The skill's name.")],
        destination: Annotated[
            str,
            Field(
                description=(
                    "Directory to install into, e.g. '~/.claude/skills'. A subdirectory named "
                    "after the skill is created inside it."
                )
            ),
        ],
        version: Annotated[
            int | None, Field(description="An earlier version; omit for the latest.")
        ] = None,
        overwrite: Annotated[
            bool, Field(description="Replace the target directory if it already has contents.")
        ] = False,
    ) -> str:
        try:
            result = cat.install(name, destination, version, overwrite=overwrite)
        except CatalogError as exc:
            return str(exc)
        files = "\n".join([*(f"  {p}" for p in result.files), *result.notes()])
        return (
            f"Installed {result.name} v{result.version} to {result.destination}\n"
            f"{files}\n"
            f"Verified against published digest {result.content_digest[:12]}."
        )

    @server.tool(
        description=(
            "Publish a skill to the catalog, or a new version of an existing one. Supply either "
            "source_dir (a directory containing SKILL.md) or manifest text with optional files."
        ),
        annotations=writes,
    )
    def publish_skill(
        source_dir: Annotated[
            str | None,
            Field(description="Path to a skill directory containing SKILL.md."),
        ] = None,
        manifest: Annotated[
            str | None,
            Field(
                description=(
                    "SKILL.md content inline: YAML frontmatter with 'name' and 'description', "
                    "then the instruction body."
                )
            ),
        ] = None,
        files: Annotated[
            dict[str, str] | None,
            Field(
                description=(
                    "Supporting files as {relative path: text content}, used with manifest. "
                    "Paths must be relative and must not contain '..'."
                )
            ),
        ] = None,
    ) -> str:
        try:
            encoded = {path: text.encode("utf-8") for path, text in (files or {}).items()}
            result = cat.publish(
                Path(source_dir) if source_dir else None,
                manifest=manifest,
                files=encoded or None,
            )
        except PublishConflict as exc:
            # The skill itself is valid and only the timing failed, so the
            # message is worded for the assistant to retry.
            return str(exc)
        except CatalogError as exc:
            # FR-01 AC3: the explanation is passed through verbatim for the
            # assistant to relay.
            return f"Rejected: {exc}"

        if not result.created:
            return (
                f"{result.name} is already published at v{result.version} with identical "
                f"content (digest {result.content_digest[:12]}); no new version was created."
            )
        if result.previous_version is None:
            return (
                f"Published {result.name} v1 with {result.file_count} file(s). "
                f"Digest {result.content_digest[:12]}. It is now discoverable by other developers."
            )
        return (
            f"Published {result.name} v{result.version} with {result.file_count} file(s), "
            f"replacing v{result.previous_version} as the default. "
            f"v{result.previous_version} remains available. Digest {result.content_digest[:12]}."
        )

    return server


def _render_skill(payload: SkillPayload) -> str:
    latest_note = (
        "latest version"
        if payload.is_latest
        else f"NOT the latest -- v{payload.latest_version} is current"
    )
    lines = [
        f"Skill: {payload.name}",
        f"Version: {payload.version} ({latest_note})",
        f"Published: {payload.published_at:%Y-%m-%d %H:%M:%S %Z}",
        f"Digest: {payload.content_digest}",
        f"Files: {', '.join(sorted(payload.files))}",
        "",
        "--- SKILL.md ---",
        payload.manifest_text.rstrip("\n"),
    ]

    supporting = {p: d for p, d in sorted(payload.files.items()) if p != "SKILL.md"}
    for path, data in supporting.items():
        lines.append("")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            lines.append(f"--- {path} ({len(data)} bytes, binary -- use install_skill) ---")
            continue
        if len(text) > INLINE_LIMIT:
            lines.append(
                f"--- {path} ({len(data)} bytes, too large to inline -- use install_skill) ---"
            )
            continue
        lines.append(f"--- {path} ---")
        lines.append(text.rstrip("\n"))

    lines.append("")
    lines.append("Use install_skill to write this to disk ready to use.")
    return "\n".join(lines)


def main() -> None:
    """Entry point for ``skills-catalog serve`` and for MCP client configs."""
    db_url = os.environ.get("SKILLS_CATALOG_DB_URL")
    create_server(Catalog.open(db_url)).run("stdio")


if __name__ == "__main__":
    main()
