# Skills Catalog — implementation plan

## Context

The attached PRD is a time-boxed
(~4 h) build exercise. The problem: a developer's reusable AI-assistant "skill"
lives only on their own machine, so every share is a hand-made copy that
immediately drifts. There is no single source of truth.

The exercise asks for one working loop: **Developer 1 publishes a skill once →
Developer 2's AI assistant discovers and retrieves the identical skill, with no
file or repo handoff → re-publishing creates a new version and keeps history
visible.** All technical choices are the builder's, and the brief states
explicitly that *thinking* is weighted above volume shipped.

Greenfield build in `/home/user` (currently empty, not a git repo).
Stack chosen by the user: Python + the official MCP SDK.

Environment verified: Python 3.13.18, `mcp` 2.3.0, SQLite 3.53.1 with FTS5,
pytest 9.1.1, `uv` available. Note `mcp` 2.x renamed `FastMCP` → `MCPServer`
(`from mcp.server.mcpserver import MCPServer`); code will be written against the
v2 API and the dependency pinned `mcp>=2,<3`.

## Design rationale (the part being graded)

Three decisions drive the whole build:

1. **The assistant is an access path, not the system.** §9 of the PRD says "if
   that isn't available, the access model changes" — so the domain core must not
   depend on MCP at all. Layering: `store` → `service` (use cases) → two
   adapters (`mcp_server`, `cli`). The MCP server is ~100 lines of tool
   signatures over the service; a future HTTP or web adapter is the same.
2. **"Complete and unchanged" should be checkable, not asserted.** Every file is
   stored content-addressed by SHA-256, and each version carries a
   `content_digest` over its sorted `(path, blob_sha)` set plus the manifest.
   NFR-Consistency's measurement method ("publish then retrieve; compare against
   the original") becomes a one-line equality assertion, and retrieval verifies
   the digest before handing anything back.
3. **Versions are immutable; publishing never overwrites.** Integer version per
   skill name, starting at 1. Re-publishing byte-identical content returns the
   *existing* version instead of creating a no-op version — retries and
   idempotent automation shouldn't inflate history. History shows each version's
   timestamp, digest, and a files-added/changed/removed summary against its
   predecessor, because Goal 2 asks for the change to be *visible*, not merely
   for old rows to survive.

Skill format: Claude Agent Skill convention — a `SKILL.md` with YAML
frontmatter (`name`, `description`) whose body is the instruction text, plus
optional supporting files at any depth. Using the real-world format means a
retrieved skill is immediately usable rather than needing translation.

## Files to create

```
/home/user/
  README.md                      short: install, run, 60-second demo, tests
  DESIGN.md                      decisions, trade-offs, answer to PRD Q1
  pyproject.toml                 deps: mcp>=2,<3; dev: pytest
  .gitignore
  src/skills_catalog/
    __init__.py
    errors.py                    ValidationError, SkillNotFound, VersionNotFound
    manifest.py                  SKILL.md frontmatter parse/serialise + validation
    model.py                     Skill, SkillVersion, SkillFile dataclasses
    store.py                     SQLite: schema, publish, get, search, versions
    service.py                   use cases: publish / search / get / history / install
    mcp_server.py                MCP tool surface (MCPServer, stdio)
    cli.py                       publish|search|get|history|install|serve
  examples/release-note-draft/   the PRD's own worked example
    SKILL.md
    templates/release-note.md
  tests/
    conftest.py                  tmp-path catalog fixture
    test_fr01_publish.py
    test_fr02_discover.py
    test_fr03_retrieve.py
    test_fr04_version.py
    test_nfr_consistency.py
    test_mcp_end_to_end.py       drives the real server over stdio via mcp client
```

## Implementation steps

1. **`manifest.py` + `errors.py`** — parse `SKILL.md`: `---` YAML frontmatter
   (hand-rolled minimal key/value parse, no PyYAML dependency), body after it.
   Validate: `name` present and slug-shaped (`^[a-z0-9][a-z0-9-]*$`),
   `description` non-empty, body non-empty. Each failure names the offending
   field (FR-01 AC3). Also reject unsafe supporting-file paths here — absolute,
   `..`, or null bytes — since the catalog's files get written to another
   developer's disk by `install`.

2. **`store.py`** — SQLite, one file (default `~/.skills-catalog/catalog.db`,
   overridable; tests use `tmp_path`). Schema:
   - `skills(name PK, created_at)`
   - `versions(skill_name, version, manifest_name, description, body,
     content_digest, published_at, PK(skill_name, version))`
   - `blobs(sha256 PK, bytes)`
   - `version_files(skill_name, version, path, sha256)`
   - `skills_fts` — FTS5 external-content over latest version's
     name/description/body, kept in sync on publish.
   All of publish runs in a single transaction so a rejected or failed publish
   stores nothing partial (UC-01/UC-04 exceptions).

3. **`service.py`** — the five use cases:
   - `publish(source_dir | manifest_text + files)` → `PublishResult(name,
     version, digest, created: bool)`
   - `search(query, limit)` → FTS5 match, plus a substring fallback on
     name/description so "release note" finds `release-note-draft`; returns
     name, description, latest version, published_at
   - `get(name, version=None)` → latest by default, specific version on request;
     verifies digest before returning
   - `history(name)` → every version with timestamp, digest, and change summary
     vs. predecessor
   - `install(name, dest_dir, version=None)` → writes manifest + files to disk,
     re-verifies digest, returns what it wrote

4. **`mcp_server.py`** — `MCPServer(name="skills-catalog", version=...)` with
   `@server.tool`:
   - `search_skills(query, limit=10)` — `readOnlyHint`; when empty, returns an
     explicit "no skill matches …" string, since FR-02 AC3 requires the
     assistant to say so clearly
   - `get_skill(name, version=None)` — `readOnlyHint`
   - `list_skill_versions(name)` — `readOnlyHint`
   - `install_skill(name, dest_dir, version=None)` — the step that makes FR-03's
     "ready to use" literally true
   - `publish_skill(source_dir=None, manifest=None, files=None)` — both a
     from-disk and an inline form, so the server works with or without shared
     disk
   Not-found paths return clear messages rather than raising opaque errors.
   Server `instructions` describe when to reach for the catalog.

5. **`cli.py`** — `argparse`; `skills-catalog publish ./examples/release-note-draft`,
   `search`, `get`, `history`, `install`, and `serve` (stdio). Developer 1's
   path needs no assistant; Developer 2's is the MCP server.

6. **Tests** — one module per FR, each test function named for the acceptance
   criterion it covers, so the mapping PRD → test is obvious to a reviewer.
   Beyond the ACs: atomic-rejection test, byte-exact round-trip test, idempotent
   re-publish test, earlier-version retrieval test, path-traversal rejection
   test, and an end-to-end test that launches the real MCP server as a
   subprocess over stdio and calls the tools through `mcp`'s client session.

7. **`README.md`** — what it is; `uv sync` / `pip install -e .`; seed the example
   skill; `claude mcp add skills-catalog -- <cmd>` snippet plus the raw
   `mcpServers` JSON; a 60-second two-terminal demo matching UC-01→UC-03;
   `pytest`. Short by design (§9 constraint).

8. **`DESIGN.md`** — the thinking: why the layering, the versioning/idempotence
   decisions, the integrity digest, what I deliberately didn't build and why, and
   an answer to the PRD's **Q1** (Phase 2 priorities with reasoning + ranking).

9. **`git init`** and a few coherent commits (core → adapters → tests → docs), no
   remote, nothing pushed — a reviewer gets a repo, and pushing anywhere is the
   user's call.

## Verification

- `pytest` — all FR/NFR tests green; I will report actual output, including any
  failures.
- `python -m skills_catalog.cli publish examples/release-note-draft` then
  `search "release notes"`, `get release-note-draft`, edit and re-publish,
  `history` — walks UC-01 → UC-04 from the command line.
- `install` into a temp dir and `diff -r` against `examples/release-note-draft`
  to demonstrate NFR-Consistency by hand, not just in a test.
- `test_mcp_end_to_end.py` proves the assistant-mediated path (NFR
  "Assistant-mediated access") against the real server process, not a mock.
- Optionally register the server in this session and drive it conversationally
  as Developer 2 would, if you want to see that live.

## Time budget (~4 h)

core + storage ~1 h · MCP + CLI ~1 h · tests ~45 m · docs ~45 m · buffer ~30 m.
If time runs short, the inline-publish form and the change-summary in `history`
are the first things to drop; publish/discover/retrieve/version and the docs are
not.
